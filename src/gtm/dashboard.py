"""The staging dashboard and its alert rules, built from code (COV-87).

    python -m gtm.dashboard            # rewrites the two provisioned files under staging/observability/grafana
    python -m gtm.dashboard --check    # exits 1 when the committed files differ from what this builds (CI runs it as a test)

One page, "the system watching itself": did it run (heartbeats, alerts), collection, the funnel, research and handoff, and
the mail Mailpit caught. Every panel reads a metric the demo runner pushes (src/gtm/observe.py); colour carries the verdict
and the number beside it is the evidence. The alert rules are built here too, so their thresholds and the dashboard's
agree. Public-safe: synthetic data, no production endpoint or credential.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .observe import ALERT_BOUNCE, ALERT_STALLED, DASHBOARD_UID, SENDS_INTERVAL_SECONDS, STALL_FACTOR

GRAFANA = Path(__file__).resolve().parents[2] / "staging" / "observability" / "grafana"
DASHBOARD_FILE = GRAFANA / "dashboards" / "gtm-demo.json"
RULES_FILE = GRAFANA / "provisioning" / "alerting" / "gtm-demo-rules.yaml"  # JSON, which is YAML
DS = {"type": "prometheus", "uid": "prom"}
GREEN, YELLOW, ORANGE, RED, BLUE = "green", "yellow", "orange", "red", "blue"

#: The expression behind the stalled-job alert and the heartbeat panel: tasks silent for STALL_FACTOR intervals.
STALLED = (f"count(((time() - gtm_job_last_run_timestamp_seconds) > on(task) ({STALL_FACTOR} * gtm_job_expected_interval_seconds)))"
           " or vector(0)")
BOUNCES = 'sum(gtm_mail_messages{kind="bounce"}) or vector(0)'


class Ids:
    def __init__(self) -> None:
        self.n = 0

    def next(self) -> int:
        self.n += 1
        return self.n


def steps(*pairs: tuple[float | None, str]) -> dict:
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in pairs]}


def target(expr: str, ref: str = "A", legend: str = "", table: bool = False, range_: bool = False) -> dict:
    t: dict = {"datasource": DS, "expr": expr, "refId": ref, "instant": not range_, "range": range_}
    if legend:
        t["legendFormat"] = legend
    if table:
        t["format"] = "table"
    return t


def stat(ids: Ids, title: str, expr: str, x: int, y: int, w: int = 4, h: int = 4, unit: str = "none", th: dict | None = None,
         maps: list | None = None, desc: str = "") -> dict:
    return {"id": ids.next(), "type": "stat", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(expr)],
            "fieldConfig": {"defaults": {"unit": unit, "thresholds": th or steps((None, BLUE)), "mappings": maps or [],
                                         "color": {"mode": "thresholds"}, "noValue": "no data"}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "background",
                        "graphMode": "none", "textMode": "value", "justifyMode": "center"}}


def bars(ids: Ids, title: str, expr: str, legend: str, x: int, y: int, w: int, h: int, desc: str = "") -> dict:
    return {"id": ids.next(), "type": "bargauge", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(expr, legend=legend)],
            "fieldConfig": {"defaults": {"unit": "none", "min": 0, "decimals": 0, "color": {"mode": "palette-classic"},
                                         "thresholds": steps((None, GREEN)), "noValue": "none"}, "overrides": []},
            "options": {"orientation": "horizontal", "displayMode": "gradient", "showUnfilled": True, "maxVizHeight": 56,
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}}


def series(ids: Ids, title: str, expr: str, legend: str, x: int, y: int, w: int, h: int, unit: str = "none",
           th: dict | None = None, desc: str = "") -> dict:
    return {"id": ids.next(), "type": "timeseries", "title": title, "description": desc, "datasource": DS,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(expr, legend=legend, range_=True)],
            "fieldConfig": {"defaults": {"unit": unit, "min": 0, "color": {"mode": "palette-classic"},
                                         "custom": {"lineWidth": 2, "fillOpacity": 12, "showPoints": "never", "spanNulls": True,
                                                    "thresholdsStyle": {"mode": "line" if th else "off"}},
                                         "thresholds": th or steps((None, GREEN)), "noValue": "none"}, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}}


def row(ids: Ids, title: str, y: int) -> dict:
    return {"id": ids.next(), "type": "row", "title": title, "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
            "panels": []}


def heartbeat_table(ids: Ids, x: int, y: int, w: int, h: int) -> dict:
    """One row per job: how long since it last ran, and whether that run succeeded."""

    def column(name: str, **props: object) -> dict:
        return {"matcher": {"id": "byName", "options": name},
                "properties": [{"id": k, "value": v} for k, v in props.items()]}

    return {"id": ids.next(), "type": "table", "title": "Job heartbeat", "datasource": DS,
            "description": "Seconds since each job last ran, and whether the run succeeded. The sends job is expected every "
                           f"{SENDS_INTERVAL_SECONDS} s; the alert fires after {STALL_FACTOR} missed intervals.",
            "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "targets": [target("time() - gtm_job_last_run_timestamp_seconds", "A", table=True),
                        target("gtm_job_last_run_ok", "B", table=True)],
            "transformations": [{"id": "joinByField", "options": {"byField": "task", "mode": "outer"}},
                                {"id": "filterFieldsByName", "options": {"include": {"pattern": "^(task|Value #.*)$"}}},
                                {"id": "organize", "options": {"renameByName": {"task": "Job", "Value #A": "Last run (ago)",
                                                                                 "Value #B": "Last run"}}}],
            "fieldConfig": {"defaults": {"custom": {"align": "auto", "cellOptions": {"type": "auto"}}, "noValue": "none",
                                         "thresholds": steps((None, GREEN))},
                            "overrides": [
                                column("Last run (ago)", unit="s", decimals=0, **{"custom.cellOptions": {"type": "color-text"}},
                                       thresholds=steps((None, GREEN), (SENDS_INTERVAL_SECONDS * STALL_FACTOR, RED)),
                                       color={"mode": "thresholds"}),
                                column("Last run", mappings=[{"type": "value", "options": {
                                    "0": {"text": "FAILED", "color": RED, "index": 0},
                                    "1": {"text": "ok", "color": GREEN, "index": 1}}}],
                                       **{"custom.cellOptions": {"type": "color-text"}})]},
            "options": {"showHeader": True, "cellHeight": "sm", "sortBy": [{"displayName": "Job", "desc": False}]}}


def alerts_panel(ids: Ids, x: int, y: int, w: int, h: int) -> dict:
    return {"id": ids.next(), "type": "alertlist", "title": "Alerts", "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "description": "Grafana's alert rules and their state: provisioned from code, evaluated every 10 s.",
            "options": {"viewMode": "list", "groupMode": "default", "groupBy": [], "maxItems": 10, "sortOrder": 1,
                        "dashboardAlerts": False, "alertName": "", "showInstances": False,
                        "stateFilter": {"firing": True, "pending": True, "noData": True, "normal": True, "error": True},
                        "alertInstanceLabelFilter": "", "datasource": "-- Grafana --", "folder": None}}


def build_dashboard() -> dict:
    ids = Ids()
    up = [{"type": "value", "options": {"0": {"text": "DOWN", "color": RED, "index": 0}, "1": {"text": "up", "color": GREEN, "index": 1}}}]
    zero_good = steps((None, GREEN), (1, RED))
    panels = [
        row(ids, "1  Is it running", 0),
        stat(ids, "Metrics scrape", 'up{job="pushgateway"}', 0, 1, 3, 5, th=steps((None, RED), (1, GREEN)), maps=up,
             desc="Prometheus scraping the Pushgateway the pipeline pushes to."),
        stat(ids, "Last push", "time() - gtm_demo_snapshot_timestamp_seconds", 3, 1, 3, 5, unit="s",
             th=steps((None, GREEN), (120, ORANGE), (600, RED)), desc="Seconds since the demo runner last pushed a snapshot."),
        stat(ids, "Checkpoints passed", 'gtm_demo_checkpoints{result="pass"}', 6, 1, 3, 5, th=steps((None, BLUE), (1, GREEN))),
        stat(ids, "Checkpoints failed", 'gtm_demo_checkpoints{result="fail"}', 9, 1, 3, 5, th=zero_good),
        heartbeat_table(ids, 12, 1, 12, 5),
        alerts_panel(ids, 0, 6, 12, 5),
        stat(ids, "Stalled jobs", STALLED, 12, 6, 4, 5, th=zero_good,
             desc=f"Jobs with an expected interval that have been silent for {STALL_FACTOR} intervals. This drives the stalled-job alert."),
        stat(ids, "Bounces", BOUNCES, 16, 6, 4, 5, th=zero_good, desc="Bounces Mailpit caught. This drives the bounce alert."),
        stat(ids, "Scenario day", "gtm_demo_scenario_day", 20, 6, 4, 5, desc="The day of the storyline the sends job has reached."),
        row(ids, "2  Collection", 11),
        stat(ids, "Canonical postings", "gtm_collect_canonical_postings", 0, 12, 4, 7, th=steps((None, BLUE))),
        bars(ids, "New postings, latest run", "gtm_collect_new_postings", "{{source}}", 4, 12, 8, 7),
        bars(ids, "Duplicates found, latest run", "gtm_collect_duplicates", "{{source}}", 12, 12, 6, 7),
        bars(ids, "Dropped at collection", "gtm_collect_filtered_out", "{{source}}", 18, 12, 6, 7),
        row(ids, "3  Funnel", 19),
        bars(ids, "Opportunities by status", "sum by (status) (gtm_funnel_opportunities)", "{{status}}", 0, 20, 8, 7),
        bars(ids, "Opportunities by bucket", "sum by (bucket) (gtm_funnel_opportunities)", "{{bucket}}", 8, 20, 16, 7),
        row(ids, "4  Research and handoff", 27),
        stat(ids, "Research accepted", "gtm_research_accepted", 0, 28, 4, 7, th=steps((None, BLUE))),
        bars(ids, "Engagements by stage", "gtm_research_engagements", "{{stage}}", 4, 28, 8, 7),
        stat(ids, "In the CRM", "gtm_handoff_opportunities_total", 12, 28, 4, 7, th=steps((None, BLUE))),
        bars(ids, "CRM opportunities by stage", "gtm_handoff_opportunities", "{{stage}}", 16, 28, 8, 7),
        row(ids, "5  Outreach, caught by Mailpit", 35),
        stat(ids, "Sends", 'gtm_mail_messages{kind="sent"}', 0, 36, 4, 5, th=steps((None, BLUE))),
        stat(ids, "Replies", 'gtm_mail_messages{kind="reply"}', 4, 36, 4, 5, th=steps((None, BLUE), (1, GREEN))),
        stat(ids, "Auto-replies", 'gtm_mail_messages{kind="auto-reply"}', 8, 36, 4, 5, th=steps((None, BLUE))),
        stat(ids, "Bounces", 'gtm_mail_messages{kind="bounce"}', 12, 36, 4, 5, th=zero_good),
        series(ids, "Mail over time", "gtm_mail_messages", "{{kind}}", 16, 36, 8, 10, desc="Messages Mailpit holds, by kind."),
        series(ids, "Sends job: seconds since its last run",
               'time() - gtm_job_last_run_timestamp_seconds{task="sends"}', "sends", 0, 41, 16, 5, unit="s",
               th=steps((None, GREEN), (SENDS_INTERVAL_SECONDS * STALL_FACTOR, RED)),
               desc=f"The red line is the stalled-job alert's threshold ({STALL_FACTOR} x {SENDS_INTERVAL_SECONDS} s)."),
    ]
    return {"uid": DASHBOARD_UID, "title": "Covalent GTM demo: the system watching itself", "tags": ["gtm", "staging", "demo"],
            "timezone": "browser", "schemaVersion": 39, "version": 1, "editable": False, "graphTooltip": 1,
            "refresh": "5s", "time": {"from": "now-30m", "to": "now"},
            "description": "Synthetic data on the staging stack: what the pipeline did, and whether the system noticed.",
            "panels": panels}


def rule(uid: str, title: str, expr: str, threshold: float, summary: str, severity: str) -> dict:
    """A Grafana-managed alert: the query, its last value, and a threshold on it. No data is healthy: the queries end in
    `or vector(0)` so a stack with nothing pushed yet does not alert."""

    return {"uid": uid, "title": title, "condition": "C", "for": "0s", "noDataState": "OK", "execErrState": "Error",
            "isPaused": False, "annotations": {"summary": summary}, "labels": {"severity": severity},
            "data": [
                {"refId": "A", "relativeTimeRange": {"from": 600, "to": 0}, "datasourceUid": "prom",
                 "model": {"expr": expr, "instant": True, "intervalMs": 1000, "maxDataPoints": 43200, "refId": "A"}},
                {"refId": "B", "datasourceUid": "__expr__",
                 "model": {"type": "reduce", "expression": "A", "reducer": "last", "refId": "B",
                           "settings": {"mode": "replaceNN", "replaceWithValue": 0}}},
                {"refId": "C", "datasourceUid": "__expr__",
                 "model": {"type": "threshold", "expression": "B", "refId": "C",
                           "conditions": [{"evaluator": {"type": "gt", "params": [threshold]}}]}}]}


def build_rules() -> dict:
    return {"apiVersion": 1, "groups": [{
        "orgId": 1, "name": "gtm-demo", "folder": "GTM demo alerts", "interval": "10s",
        "rules": [
            rule(ALERT_BOUNCE, "A send bounced", BOUNCES, 0,
                 "Mailpit caught a bounce: a send did not reach its recipient. Look at the Outreach row.", "critical"),
            rule(ALERT_STALLED, "A scheduled job stopped checking in", STALLED, 0,
                 f"A job with an expected interval has been silent for {STALL_FACTOR} intervals: it has stopped. "
                 "See the Job heartbeat table.", "warning"),
        ]}]}


def render(obj: dict) -> str:
    return json.dumps(obj, indent=2, sort_keys=False) + "\n"


def files() -> dict[Path, str]:
    return {DASHBOARD_FILE: render(build_dashboard()), RULES_FILE: render(build_rules())}


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    wanted = files()
    if "--check" in args:
        stale = [str(p) for p, text in wanted.items() if not p.exists() or p.read_text(encoding="utf-8") != text]
        for path in stale:
            print(f"{path} is out of date: run python -m gtm.dashboard")
        return 1 if stale else 0
    for path, text in wanted.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
