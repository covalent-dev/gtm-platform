"""Staging observability: what the demo pushes to Prometheus, and how it checks the dashboard and the alerts (COV-87).

The staging stack runs a Pushgateway, Prometheus and Grafana beside the pipeline (staging/compose.yaml). The demo runner
stands in for the scheduler: it pushes what the pipeline did (collection counts, the funnel, research and handoff,
the mail Mailpit caught) and a heartbeat per job, and at the end asserts that Prometheus holds the numbers, that every
panel of the provisioned dashboard has data, and that the alerts fired. Nothing here touches a host: the runner passes
in the HTTP calls, so the tests run it all with fakes. Everything is synthetic; there is no production endpoint, name or
credential anywhere in this module.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

#: The Pushgateway group every demo metric lives in; a push to it replaces only the metric names it carries.
PUSH_GROUP = "gtm_demo"
#: Prometheus scrapes the Pushgateway this often (staging/observability/prometheus/prometheus.yml).
SCRAPE_SECONDS = 5
#: How long a job may stay silent, in multiples of its expected interval, before the alert fires.
STALL_FACTOR = 3
#: The sends job is run again at every planned send and once a day to day 21: in the demo that is at least this often.
SENDS_INTERVAL_SECONDS = 60
#: The Grafana alert rules' uids (staging/observability/grafana/provisioning/alerting).
ALERT_BOUNCE, ALERT_STALLED = "gtm-send-bounced", "gtm-job-stalled"
DASHBOARD_UID = "gtm-demo"
#: Grafana serves from this sub path (nginx publishes it as /status/, open and read-only since COV-114).
GRAFANA_PATH = "/status"

Fetch = Callable[..., "tuple[int, bytes]"]


def http(method: str, url: str, data: bytes | None = None, timeout: float = 20.0,
         headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    """(status, body); status 0 when nothing answers. Loopback only: the runner reaches the stack through its tunnel."""

    request = urllib.request.Request(url, method=method, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, b""


# --- the text format ---------------------------------------------------------------------------------------------


def esc(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:200]


@dataclass
class Sample:
    name: str
    value: float
    labels: dict[str, str] = field(default_factory=dict)
    help: str = ""


def render(samples: list[Sample]) -> str:
    """Prometheus text exposition, one HELP/TYPE header per metric name, every metric a gauge."""

    families: dict[str, list[Sample]] = {}
    for s in samples:
        families.setdefault(s.name, []).append(s)
    lines: list[str] = []
    for name, group in families.items():
        lines += [f"# HELP {name} {group[0].help or name}", f"# TYPE {name} gauge"]
        for s in group:
            tag = "{" + ",".join(f'{k}="{esc(v)}"' for k, v in sorted(s.labels.items())) + "}" if s.labels else ""
            number = int(s.value) if float(s.value).is_integer() else round(s.value, 3)
            lines.append(f"{name}{tag} {number}")
    return "\n".join(lines) + "\n"


def sample(name: str, value: float, help: str = "", **labels: str) -> Sample:
    return Sample(name, value, {k: str(v) for k, v in labels.items()}, help)


# --- the sections of a snapshot, from what the pipeline holds ------------------------------------------------------


def collection_samples(runs: list[dict], canonical: int) -> list[Sample]:
    """`runs`: each source's latest run {source_id, status, fetched, relevant, filtered_out, new_canonical, duplicates}."""

    out = [sample("gtm_collect_canonical_postings", canonical, "canonical postings after de-duplication")]
    for r in runs:
        src = r["source_id"]
        out += [
            sample("gtm_collect_fetched", r["fetched"], "postings the source offered in its latest run", source=src),
            sample("gtm_collect_relevant", r["relevant"], "of those, kept as relevant", source=src),
            sample("gtm_collect_filtered_out", r["filtered_out"], "of those, dropped at collection", source=src),
            sample("gtm_collect_new_postings", r["new_canonical"], "new canonical postings from the latest run", source=src),
            sample("gtm_collect_duplicates", r["duplicates"], "duplicates of a posting already held", source=src),
            sample("gtm_collect_run_ok", int(r["status"] == "succeeded"), "1 when the source's latest run succeeded", source=src),
        ]
    return out


def funnel_samples(rows: list[dict]) -> list[Sample]:
    """`rows`: {status, bucket, n}, the funnel's opportunities grouped."""

    return [sample("gtm_funnel_opportunities", r["n"], "opportunities by funnel status and bucket", status=r["status"],
                   bucket=r["bucket"] or "none") for r in rows]


def research_samples(stages: list[dict], accepted: int) -> list[Sample]:
    """`stages`: {stage_key, n}, engagements grouped; `accepted`: research runs accepted."""

    return ([sample("gtm_research_engagements", r["n"], "engagements by pipeline stage", stage=r["stage_key"]) for r in stages]
            + [sample("gtm_research_accepted", accepted, "research results accepted")])


def handoff_samples(stage_counts: dict[str, int]) -> list[Sample]:
    """`stage_counts`: Twenty opportunities by stage after the handoff, the nightly and the sends."""

    return ([sample("gtm_handoff_opportunities", n, "opportunities in the CRM by stage", stage=stage) for stage, n in sorted(stage_counts.items())]
            + [sample("gtm_handoff_opportunities_total", sum(stage_counts.values()), "opportunities in the CRM")])


MAIL_KINDS = ("sent", "reply", "auto-reply", "bounce")


def mail_samples(counts: dict[str, int]) -> list[Sample]:
    """`counts`: messages Mailpit holds by kind; every kind is always present, so a zero is a number and not a gap."""

    return [sample("gtm_mail_messages", counts.get(kind, 0), "messages Mailpit caught, by kind", kind=kind) for kind in MAIL_KINDS]


@dataclass
class Job:
    ran_at: float
    ok: bool
    #: Set for a job that is meant to keep running; the alert fires when it falls silent for STALL_FACTOR intervals.
    interval: int | None = None


def job_samples(jobs: dict[str, Job]) -> list[Sample]:
    out: list[Sample] = []
    for name, job in sorted(jobs.items()):
        out += [sample("gtm_job_last_run_timestamp_seconds", job.ran_at, "when the job last ran (heartbeat)", task=name),
                sample("gtm_job_last_run_ok", int(job.ok), "1 when its last run succeeded", task=name)]
        if job.interval:
            out.append(sample("gtm_job_expected_interval_seconds", job.interval, "how often it should run", task=name))
    return out


def progress_samples(now: float, checkpoints: dict[str, int], day: int | None) -> list[Sample]:
    out = [sample("gtm_demo_snapshot_timestamp_seconds", now, "when the runner last pushed")]
    out += [sample("gtm_demo_checkpoints", n, "checkpoints so far, by result", result=status) for status, n in sorted(checkpoints.items())]
    out.append(sample("gtm_demo_scenario_day", day or 0, "the scenario day the sends job has reached (0 before it runs)"))
    return out


class Observer:
    """The sections of the last snapshot and the job heartbeats; `push` sends them to the Pushgateway.

    A section is replaced as a whole, so a stage that empties disappears instead of lingering. Each job is its own group
    (`/metrics/job/gtm_demo/task/<job>`), so a heartbeat is replaced only by that job's next one: a run of a single step
    does not erase the others' heartbeats. The snapshot's own group is a POST: it replaces only the metric names it carries."""

    def __init__(self, fetch: Fetch, url: str, clock: Callable[[], float] = time.time) -> None:
        self.fetch, self.url, self.clock = fetch, url.rstrip("/"), clock
        self.sections: dict[str, list[Sample]] = {}
        self.jobs: dict[str, Job] = {}
        self.unsent: set[str] = set()  # jobs that have beaten since the last push
        self.errors: list[str] = []

    @property
    def group(self) -> str:
        return f"{self.url}/metrics/job/{PUSH_GROUP}"

    def set(self, section: str, samples: list[Sample]) -> None:
        self.sections[section] = samples

    def beat(self, job: str, ok: bool, interval: int | None = None) -> None:
        self.jobs[job] = Job(self.clock(), ok, interval)
        self.unsent.add(job)

    def samples(self) -> list[Sample]:
        out = [s for section in self.sections.values() for s in section]
        return out + job_samples(self.jobs)

    def _post(self, url: str, samples: list[Sample]) -> bool:
        status, body = self.fetch("POST", url, render(samples).encode())
        if status not in (200, 202):
            self.errors.append(f"push: HTTP {status} {body.decode(errors='replace')[:120]}")
        return status in (200, 202)

    def push(self) -> bool:
        ok = self._post(self.group, [s for section in self.sections.values() for s in section])
        for task in sorted(self.unsent):
            # the group's key carries the task; a pushed `task` label of its own would be a second, equal claim
            mine = [Sample(s.name, s.value, {k: v for k, v in s.labels.items() if k != "task"}, s.help)
                    for s in job_samples({task: self.jobs[task]})]
            ok = self._post(f"{self.group}/task/{urllib.parse.quote(task, safe='')}", mine) and ok
        self.unsent.clear()
        return ok

    def clear(self) -> None:
        """A new run starts from nothing: every group is wiped (the Pushgateway is the demo's own), and Prometheus sees the
        series end."""

        self.sections, self.jobs, self.unsent = {}, {}, set()
        self.fetch("PUT", f"{self.url}/api/v1/admin/wipe")


# --- asking Prometheus and Grafana ------------------------------------------------------------------------------------


def parse_vector(body: bytes) -> list[tuple[dict[str, str], float]]:
    """The series of an instant-query answer as (labels, value); empty when the answer is not a successful vector."""

    try:
        answer = json.loads(body)
    except ValueError:
        return []
    if answer.get("status") != "success" or answer.get("data", {}).get("resultType") != "vector":
        return []
    return [(row.get("metric", {}), float(row["value"][1])) for row in answer["data"]["result"]]


class Stack:
    """Prometheus and Grafana as the runner reaches them: a base URL each, and the HTTP call to make."""

    def __init__(self, fetch: Fetch, prometheus: str, grafana: str, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.fetch, self.prometheus, self.grafana = fetch, prometheus.rstrip("/"), grafana.rstrip("/")
        self.sleep, self.clock = sleep, clock

    def get_json(self, url: str) -> tuple[int, dict]:
        status, body = self.fetch("GET", url)
        try:
            return status, json.loads(body) if body else {}
        except ValueError:
            return status, {}

    def query(self, expr: str) -> list[tuple[dict[str, str], float]]:
        return parse_vector(self.fetch("GET", f"{self.prometheus}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))[1])

    def query_via_grafana(self, expr: str) -> list[tuple[dict[str, str], float]]:
        """The panel's own path: Grafana's datasource proxy to Prometheus."""

        url = f"{self.grafana}{GRAFANA_PATH}/api/datasources/proxy/uid/prom/api/v1/query?" + urllib.parse.urlencode({"query": expr})
        return parse_vector(self.fetch("GET", url)[1])

    def ready(self) -> tuple[bool, str]:
        prom, _ = self.fetch("GET", f"{self.prometheus}/-/ready")
        status, health = self.get_json(f"{self.grafana}{GRAFANA_PATH}/api/health")
        ok = prom == 200 and status == 200 and health.get("database") == "ok"
        return ok, f"Prometheus HTTP {prom}, Grafana HTTP {status} database {health.get('database', '?')}"

    def dashboard(self) -> dict | None:
        status, body = self.get_json(f"{self.grafana}{GRAFANA_PATH}/api/dashboards/uid/{DASHBOARD_UID}")
        return body.get("dashboard") if status == 200 else None

    def rules(self) -> dict[str, str]:
        """Grafana alert rule title -> state (`firing`, `pending`, `inactive`), from its Prometheus-style rules API."""

        status, body = self.get_json(f"{self.grafana}{GRAFANA_PATH}/api/prometheus/grafana/api/v1/rules")
        if status != 200:
            return {}
        return {rule["name"]: rule.get("state", "?") for group in body.get("data", {}).get("groups", []) for rule in group.get("rules", [])}

    def wait_for(self, done: Callable[[], bool], seconds: float, every: float = 5.0) -> bool:
        end = self.clock() + seconds
        while True:
            if done():
                return True
            if self.clock() >= end:
                return False
            self.sleep(every)


# --- the judgements ------------------------------------------------------------------------------------------------------


def panel_queries(dashboard: dict) -> list[tuple[str, str]]:
    """(panel title, expression) for every query of every panel, rows and text panels left out."""

    out = []

    def walk(panels: list[dict]) -> None:
        for p in panels:
            walk(p.get("panels", []))
            for t in p.get("targets", []):
                if t.get("expr"):
                    out.append((p.get("title", "?"), t["expr"]))

    walk(dashboard.get("panels", []))
    return out


def judge_dashboard(dashboard: dict | None, answers: dict[tuple[str, str], int]) -> list[tuple[str, bool, str]]:
    """`answers`: (panel, expression) -> how many series Grafana's proxy to Prometheus returned."""

    if dashboard is None:
        return [("the provisioned dashboard is served by Grafana", False, f"no dashboard {DASHBOARD_UID}")]
    queries = panel_queries(dashboard)
    empty = [f"{title}" for title, expr in queries if not answers.get((title, expr))]
    return [
        ("the provisioned dashboard is served by Grafana", True, f"{dashboard.get('title')}: {len(dashboard.get('panels', []))} panels, "
                                                              f"{len(queries)} queries"),
        ("every panel of the dashboard has data", bool(queries) and not empty,
         f"{len(queries) - len(empty)} of {len(queries)} queries answered" + (f"; empty: {', '.join(sorted(set(empty))[:4])}" if empty else "")),
    ]


def series_key(name: str, labels: dict[str, str]) -> str:
    """`gtm_mail_messages{kind="bounce"}`: a series as the judgements name it. The labels Prometheus adds are left out."""

    own = {k: v for k, v in labels.items() if k not in ("__name__", "job", "instance")}
    return name + ("{" + ",".join(f'{k}="{v}"' for k, v in sorted(own.items())) + "}" if own else "")


def pushed_values(samples: list[Sample], skip: tuple[str, ...] = ("gtm_demo_", "gtm_job_")) -> dict[str, float]:
    """What was pushed from the pipeline's own state: the metrics the runner reads from the pipeline, not its progress."""

    return {series_key(s.name, s.labels): s.value for s in samples if not s.name.startswith(skip)}


def judge_values(what: str, expected: dict[str, float], held: dict[str, float | None]) -> list[tuple[str, bool, str]]:
    """`expected` against what Prometheus holds, by series key."""

    wrong = [f"{k}: expected {expected[k]:g}, Prometheus {'nothing' if held.get(k) is None else format(held[k], 'g')}"
             for k in expected if held.get(k) is None or abs(held[k] - expected[k]) > 1e-9]
    return [(what, bool(expected) and not wrong,
             f"{len(expected) - len(wrong)} of {len(expected)} series equal" + (f"; {wrong[0]}" if wrong else ""))]


def alert_title(uid: str) -> str:
    return {ALERT_BOUNCE: "A send bounced", ALERT_STALLED: "A scheduled job stopped checking in"}[uid]


def judge_alerts(states: dict[str, str], want: tuple[str, ...] = (ALERT_BOUNCE, ALERT_STALLED)) -> list[tuple[str, bool, str]]:
    return [(f"the alert '{alert_title(uid)}' is firing", states.get(alert_title(uid)) == "firing",
             f"state {states.get(alert_title(uid), 'not provisioned')}") for uid in want]
