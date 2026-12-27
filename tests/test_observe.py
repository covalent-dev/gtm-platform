"""Staging observability (COV-87): the metrics the runner pushes, the dashboard and rules built from code, and the observe step.

Everything runs against fakes: the live run on the staging stack is the PR's evidence."""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse
from pathlib import Path

import pytest

from gtm import dashboard, demo, observe as obs, vps
from gtm.world import build_world, emit_world

ROOT = Path(__file__).resolve().parents[1]
UTC = vps.UTC


# --- the text format and the sections ----------------------------------------------------------------------------


def test_the_text_format_has_one_header_per_metric_and_escapes_labels():
    text = obs.render([obs.sample("gtm_x", 3, "help", source='a"b\\c'), obs.sample("gtm_x", 1.5, source="d"), obs.sample("gtm_y", 0)])
    assert text.count("# TYPE gtm_x gauge") == 1 and text.count("# HELP gtm_x help") == 1
    assert 'gtm_x{source="a\\"b\\\\c"} 3' in text and 'gtm_x{source="d"} 1.5' in text and "\ngtm_y 0\n" in text


def test_collection_funnel_research_and_handoff_samples():
    runs = [{"source_id": "demo-feed", "status": "succeeded", "fetched": 8, "relevant": 7, "filtered_out": 1, "new_canonical": 7, "duplicates": 0},
            {"source_id": "demo-jsonld", "status": "failed", "fetched": 10, "relevant": 10, "filtered_out": 0, "new_canonical": 9, "duplicates": 1}]
    got = obs.pushed_values(obs.collection_samples(runs, 16))
    assert got['gtm_collect_new_postings{source="demo-feed"}'] == 7 and got["gtm_collect_canonical_postings"] == 16
    assert got['gtm_collect_run_ok{source="demo-jsonld"}'] == 0 and got['gtm_collect_duplicates{source="demo-jsonld"}'] == 1
    assert obs.pushed_values(obs.funnel_samples([{"status": "classified", "bucket": None, "n": 3}])) == {
        'gtm_funnel_opportunities{bucket="none",status="classified"}': 3}
    research = obs.pushed_values(obs.research_samples([{"stage_key": "lead.researched", "n": 12}], 12))
    assert research == {'gtm_research_engagements{stage="lead.researched"}': 12, "gtm_research_accepted": 12}
    assert obs.pushed_values(obs.handoff_samples({"SENT": 4, "NEW": 8}))["gtm_handoff_opportunities_total"] == 12


def test_every_mail_kind_is_always_a_number_not_a_gap():
    got = obs.pushed_values(obs.mail_samples({"sent": 4, "bounce": 1}))
    assert got == {'gtm_mail_messages{kind="sent"}': 4, 'gtm_mail_messages{kind="reply"}': 0,
                   'gtm_mail_messages{kind="auto-reply"}': 0, 'gtm_mail_messages{kind="bounce"}': 1}


def test_only_a_scheduled_job_has_an_expected_interval():
    out = obs.job_samples({"sends": obs.Job(100.0, True, 60), "collect": obs.Job(90.0, False)})
    names = [(s.name, s.labels["task"]) for s in out]
    assert ("gtm_job_expected_interval_seconds", "sends") in names
    assert ("gtm_job_expected_interval_seconds", "collect") not in names
    assert [s.value for s in out if s.name == "gtm_job_last_run_ok" and s.labels["task"] == "collect"] == [0]
    assert all("job" not in s.labels for s in out)  # the Pushgateway refuses a pushed `job` label: its group is the job


def test_mail_is_classified_by_who_it_came_from():
    inbound = {"yaa.moyo@cowrie-pay.example", "mailer-daemon@acacia-learning.example", "tendai.sithole@savanna-dispatch.example"}
    mail = [{"from": "sender@staging.example", "subject": "Backend: a bounded way to start"},
            {"from": "sender@staging.example", "subject": "DevOps: a bounded way to start"},
            {"from": "yaa.moyo@cowrie-pay.example", "subject": "Re: Payments"},
            {"from": "tendai.sithole@savanna-dispatch.example", "subject": "Automatic reply: DevOps"},
            {"from": "mailer-daemon@acacia-learning.example", "subject": "Undelivered Mail Returned to Sender: Go"},
            {"from": "Postmaster@elsewhere.example", "subject": "Delivery Status Notification"}]
    assert demo.mail_counts(mail, inbound) == {"sent": 2, "reply": 1, "auto-reply": 1, "bounce": 2}


# --- the Pushgateway ------------------------------------------------------------------------------------------------


class Calls:
    def __init__(self, answers: dict | None = None) -> None:
        self.calls: list[tuple[str, str, bytes | None]] = []
        self.answers = answers or {}

    def __call__(self, method: str, url: str, data: bytes | None = None, **_: object) -> tuple[int, bytes]:
        self.calls.append((method, url, data))
        for needle, answer in self.answers.items():
            if needle in url:
                return answer(method, url) if callable(answer) else answer
        return 200, b""


def test_a_push_posts_the_sections_and_each_beaten_job_to_its_own_group_and_a_clear_wipes_them():
    fetch = Calls()
    ob = obs.Observer(fetch, "http://127.0.0.1:19191/", clock=lambda: 1000.0)
    ob.set("mail", obs.mail_samples({"sent": 2}))
    ob.beat("sends", True, 60)
    assert ob.push()
    assert [c[:2] for c in fetch.calls] == [("POST", "http://127.0.0.1:19191/metrics/job/gtm_demo"),
                                            ("POST", "http://127.0.0.1:19191/metrics/job/gtm_demo/task/sends")]
    assert 'gtm_mail_messages{kind="sent"} 2' in fetch.calls[0][2].decode() and "gtm_job" not in fetch.calls[0][2].decode()
    heartbeat = fetch.calls[1][2].decode()
    assert "gtm_job_last_run_timestamp_seconds 1000" in heartbeat and "task=" not in heartbeat  # the group's key names the task
    ob.push()  # nothing beat since: the job is not pushed again
    assert len(fetch.calls) == 3
    ob.clear()
    assert fetch.calls[-1][:2] == ("PUT", "http://127.0.0.1:19191/api/v1/admin/wipe") and not ob.samples()


def test_a_refused_push_is_recorded_not_raised():
    ob = obs.Observer(Calls({"/metrics/job": (400, b"pushed metrics are invalid")}), "http://127.0.0.1:9191")
    assert ob.push() is False and "HTTP 400" in ob.errors[0]
    assert obs.Observer(lambda *a, **k: (0, b""), "http://127.0.0.1:9191").push() is False  # nothing listening


# --- Prometheus and Grafana --------------------------------------------------------------------------------------


def vector(*rows: tuple[dict, float]) -> bytes:
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": m, "value": [1, str(v)]} for m, v in rows]}}).encode()


def test_a_vector_is_parsed_and_anything_else_is_empty():
    assert obs.parse_vector(vector(({"kind": "bounce"}, 1))) == [({"kind": "bounce"}, 1.0)]
    assert obs.parse_vector(b"") == [] and obs.parse_vector(b'{"status": "error"}') == []
    assert obs.series_key("gtm_mail_messages", {"__name__": "gtm_mail_messages", "job": "gtm_demo", "instance": "", "kind": "bounce"}) == \
        'gtm_mail_messages{kind="bounce"}'


def test_the_stack_is_asked_through_its_own_urls():
    fetch = Calls({"/-/ready": (200, b""), "/api/health": (200, b'{"database": "ok"}'), "/api/dashboards/uid/gtm-demo": (
        200, b'{"dashboard": {"title": "T", "panels": []}}'), "/api/prometheus/grafana/api/v1/rules": (200, json.dumps({"data": {"groups": [
            {"rules": [{"name": "A send bounced", "state": "firing"}, {"name": "Other", "state": "inactive"}]}]}}).encode())})
    stack = obs.Stack(fetch, "http://127.0.0.1:19190", "http://127.0.0.1:13110")
    assert stack.ready()[0] and stack.dashboard() == {"title": "T", "panels": []}
    assert stack.rules() == {"A send bounced": "firing", "Other": "inactive"}
    stack.query_via_grafana('sum(x{a="b"})')
    assert fetch.calls[-1][1].startswith("http://127.0.0.1:13110/status/api/datasources/proxy/uid/prom/api/v1/query?query=sum")
    assert not obs.Stack(Calls({"/api/health": (200, b'{"database": "failing"}')}), "http://p", "http://g").ready()[0]
    assert obs.Stack(lambda *a, **k: (0, b""), "http://p", "http://g").rules() == {}


def test_wait_for_polls_until_true_or_time_runs_out():
    now = [0.0]
    stack = obs.Stack(Calls(), "http://p", "http://g", sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
    polls = []
    assert stack.wait_for(lambda: polls.append(1) or len(polls) == 3, 60, every=5) and now[0] == 10
    assert not stack.wait_for(lambda: False, 12, every=5) and now[0] >= 22


def test_the_dashboard_is_judged_panel_by_panel():
    board = {"title": "T", "panels": [{"title": "Sends", "targets": [{"expr": "a"}]}, {"title": "Bounces", "targets": [{"expr": "b"}]},
                                       {"title": "Row", "panels": [{"title": "Nested", "targets": [{"expr": "c"}]}]}]}
    assert [t for t, _ in obs.panel_queries(board)] == ["Sends", "Bounces", "Nested"]
    ok = obs.judge_dashboard(board, {("Sends", "a"): 1, ("Bounces", "b"): 2, ("Nested", "c"): 1})
    assert [r[1] for r in ok] == [True, True] and "3 of 3" in ok[1][2]
    empty = obs.judge_dashboard(board, {("Sends", "a"): 1, ("Bounces", "b"): 0})
    assert empty[1][1] is False and "Bounces" in empty[1][2] and "Nested" in empty[1][2]
    assert obs.judge_dashboard(None, {})[0][1] is False


def test_values_and_alerts_are_judged():
    assert obs.judge_values("w", {"a": 1.0, "b": 2.0}, {"a": 1.0, "b": 2.0})[0][1] is True
    wrong = obs.judge_values("w", {"a": 1.0, "b": 2.0}, {"a": 1.0, "b": 3.0})[0]
    assert wrong[1] is False and "b: expected 2, Prometheus 3" in wrong[2]
    assert obs.judge_values("w", {"a": 1.0}, {})[0][1] is False and obs.judge_values("w", {}, {})[0][1] is False
    states = {"A send bounced": "firing", "A scheduled job stopped checking in": "pending"}
    assert [(r[0].split("'")[1], r[1]) for r in obs.judge_alerts(states)] == [("A send bounced", True),
                                                                            ("A scheduled job stopped checking in", False)]


# --- the dashboard and the rules, built from code ---------------------------------------------------------------------


def test_the_committed_files_are_what_the_code_builds():
    assert dashboard.main(["--check"]) == 0, "run: python -m gtm.dashboard"


def test_every_panel_reads_a_metric_the_runner_pushes():
    produced = {s.name for s in (
        obs.collection_samples([{"source_id": "s", "status": "succeeded", "fetched": 1, "relevant": 1, "filtered_out": 0, "new_canonical": 1,
                                 "duplicates": 0}], 1)
        + obs.funnel_samples([{"status": "a", "bucket": "b", "n": 1}]) + obs.research_samples([{"stage_key": "x", "n": 1}], 1)
        + obs.handoff_samples({"SENT": 1}) + obs.mail_samples({}) + obs.progress_samples(1.0, {"pass": 1}, 1)
        + obs.job_samples({"sends": obs.Job(1.0, True, 60)}))} | {"up"}
    queries = obs.panel_queries(dashboard.build_dashboard())
    assert len(queries) >= 20
    for title, expr in queries:
        used = set(re.findall(r"\b(gtm_[a-z_]+|up)\b", expr))
        assert used and used <= produced, f"{title}: {used - produced}"


def test_the_dashboard_has_the_five_bands_and_a_stable_identity():
    board = dashboard.build_dashboard()
    assert board["uid"] == obs.DASHBOARD_UID and board["editable"] is False
    assert [p["title"] for p in board["panels"] if p["type"] == "row"] == [
        "1  Is it running", "2  Collection", "3  Funnel", "4  Research and handoff", "5  Outreach, caught by Mailpit"]
    assert len({p["id"] for p in board["panels"]}) == len(board["panels"])
    assert all(p["gridPos"]["x"] + p["gridPos"]["w"] <= 24 for p in board["panels"])
    assert "alertlist" in {p["type"] for p in board["panels"]}


def test_the_alert_rules_fire_on_a_bounce_and_on_a_stopped_job():
    group = dashboard.build_rules()["groups"][0]
    rules = {r["uid"]: r for r in group["rules"]}
    assert set(rules) == {obs.ALERT_BOUNCE, obs.ALERT_STALLED}
    assert {r["title"] for r in rules.values()} == {obs.alert_title(u) for u in rules}
    assert "kind=\"bounce\"" in rules[obs.ALERT_BOUNCE]["data"][0]["model"]["expr"]
    stalled = rules[obs.ALERT_STALLED]["data"][0]["model"]["expr"]
    assert f"{obs.STALL_FACTOR} * gtm_job_expected_interval_seconds" in stalled and "on(task)" in stalled
    for r in rules.values():  # firing at once, nothing pushed is healthy, and the threshold is above zero
        assert r["for"] == "0s" and r["noDataState"] == "OK" and r["data"][2]["model"]["conditions"][0]["evaluator"] == {"type": "gt", "params": [0]}
    assert group["interval"] == "10s"


def test_the_sends_job_interval_is_the_one_the_heartbeat_panel_and_alert_share():
    text = json.dumps(dashboard.build_dashboard())
    assert str(obs.SENDS_INTERVAL_SECONDS * obs.STALL_FACTOR) in text


def test_nothing_in_the_observability_files_names_production_or_a_person():
    files = [p for p in (ROOT / "staging" / "observability").rglob("*") if p.is_file()]
    files += [ROOT / "src/gtm/observe.py", ROOT / "src/gtm/dashboard.py", ROOT / "docs/staging-observability.md",
              ROOT / "staging/vps/nginx/staging.covalent-ai.dev"]
    assert len(files) > 8
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"obs-prometheus|obs-grafana|node-exporter|\.htpasswd-intel|gmail|@[a-z0-9.-]+\.(com|dev|org)", text, re.I), path
        for host in re.findall(r"[a-z0-9.-]+covalent-ai\.dev", text):
            assert host.startswith(("staging.", "crm-staging.")), f"{path}: {host}"
        assert not re.search(r"\b(3100|9090:|9100)\b", text.replace("0.0.0.0:9090", "").replace("localhost:9090", "").replace(":9090", "")) or path.suffix == ".json", path


# --- the runner ---------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("world")
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), out)
    return out


class Gateway:
    """A Pushgateway, Prometheus and Grafana in one fake: a push is what Prometheus then answers with."""

    def __init__(self, bounce_alert="firing", stalled_alert="firing", dashboard_empty=False, ready=True) -> None:
        self.pushed: dict[str, list[tuple[dict, float]]] = {}
        self.alerts = {"A send bounced": bounce_alert, "A scheduled job stopped checking in": stalled_alert}
        self.dashboard_empty, self.ready = dashboard_empty, ready
        self.calls: list[tuple[str, str]] = []

    def __call__(self, method: str, url: str, data: bytes | None = None, **_: object) -> tuple[int, bytes]:
        self.calls.append((method, url))
        if url.endswith("/api/v1/admin/wipe"):
            self.pushed.clear()
            return 200, b""
        if "/metrics/job/" in url:
            if method == "POST":
                key = dict(re.findall(r"/(\w+)/(\w+)", url.split("/metrics/job/gtm_demo", 1)[1]))  # the group's labels
                for line in (data or b"").decode().splitlines():
                    m = re.match(r"(\w+)(?:\{(.*)\})? (\S+)$", line)
                    if m:
                        labels = {**dict(re.findall(r'(\w+)="([^"]*)"', m.group(2) or "")), **key}
                        rows = [r for r in self.pushed.get(m.group(1), []) if r[0] != labels]
                        self.pushed[m.group(1)] = rows + [(labels, float(m.group(3)))]
            return 200, b""
        if url.endswith("/-/ready"):
            return (200 if self.ready else 503), b""
        if url.endswith("/api/health"):
            return 200, b'{"database": "ok"}'
        if "/api/dashboards/uid/" in url:
            return 200, json.dumps({"dashboard": dashboard.build_dashboard()}).encode()
        if "/api/prometheus/grafana/api/v1/rules" in url:
            return 200, json.dumps({"data": {"groups": [{"rules": [{"name": n, "state": s} for n, s in self.alerts.items()]}]}}).encode()
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["query"][0]
        if "/datasources/proxy/" in url:  # a panel's own query: any expression has an answer unless the dashboard is empty
            return 200, vector() if self.dashboard_empty else vector(({}, 1))
        return 200, vector(*[({"__name__": query, "job": "gtm_demo", "instance": "", **labels}, v) for labels, v in self.pushed.get(query, [])])


def make_runner(world, tmp_path, gateway, **kw):
    run = demo.Runner(world, tmp_path, tmp_path / "out", vps=vps.Vps(), fetch=gateway, now=lambda: dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC), **kw)
    clock = [0.0]  # a fake clock the waits advance, so a wait that never succeeds ends at once
    run.stack.sleep = lambda s: clock.__setitem__(0, clock[0] + s)
    run.stack.clock = lambda: clock[0]
    return run


def feed(runner, scenario, bounced=True):
    """What the pipeline holds: the sql, Twenty and Mailpit answers the sections read."""

    dropped = len([p for p in scenario["postings"] if p["kind"] in ("non_tech", "excluded_role")])
    postings = len(scenario["postings"]) - dropped
    injections = json.loads((runner.world / "fixtures/injections.json").read_text())
    mail = [{"from": "sender@staging.example", "subject": f"s{i}"} for i in range(runner.approved_count or 4)]
    mail += [{"from": i["from_address"], "subject": i["subject_prefix"]} for i in injections if bounced or i["kind"] != "bounce"]

    def sql(query):
        if "from source_runs" in query:
            return [{"source_id": "demo-feed", "status": "succeeded", "fetched": 8, "relevant": 7, "filtered_out": 1, "new_canonical": 7,
                     "duplicates": 0}]
        if "count(*) as n from canonical_postings" in query:
            return [{"n": postings}]
        if "from opportunities group by" in query:
            return [{"status": "classified", "bucket": "explicit_contract", "n": postings}]
        if "from engagements group by" in query:
            return [{"stage_key": "lead.researched", "n": 12}]
        return [{"n": 12}]

    runner.sql = sql
    runner.twenty_rows = lambda kind, query="": [{"stage": "SENT"}] * 4 + [{"stage": "NEW"}] * 8
    runner.mail_messages = lambda: mail


def test_a_step_refreshes_its_sections_and_pushes_with_a_heartbeat(world, tmp_path):
    scenario = json.loads((world / "scenario.json").read_text())
    gateway = Gateway()
    runner = make_runner(world, tmp_path, gateway)
    feed(runner, scenario)
    runner.observe_after("funnel", True)
    assert "gtm_collect_canonical_postings" in gateway.pushed and "gtm_funnel_opportunities" in gateway.pushed
    assert "gtm_mail_messages" not in gateway.pushed  # the mail section is refreshed by the sends step
    assert gateway.pushed["gtm_job_last_run_ok"] == [({"task": "funnel"}, 1.0)]
    runner.observe_after("sends", True, obs.SENDS_INTERVAL_SECONDS)
    assert gateway.pushed["gtm_job_expected_interval_seconds"] == [({"task": "sends"}, 60.0)]
    assert {labels["kind"] for labels, _ in gateway.pushed["gtm_mail_messages"]} == set(obs.MAIL_KINDS)


def test_a_section_that_cannot_be_read_is_an_error_and_never_stops_the_run(world, tmp_path):
    runner = make_runner(world, tmp_path, Gateway())

    def broken(query):
        raise RuntimeError("psql failed: no route")

    runner.sql = broken
    runner.observe_after("collect", True)
    assert runner.obs.errors and "collect: RuntimeError" in runner.obs.errors[0]


def test_a_sends_tick_beats_and_reports_the_day(world, tmp_path):
    scenario = json.loads((world / "scenario.json").read_text())
    gateway = Gateway()
    runner = make_runner(world, tmp_path, gateway)
    feed(runner, scenario)
    runner.observe_tick(demo.Tick(dt.datetime(2026, 11, 5, 18, 0, tzinfo=UTC), "a tick", exit_code=1))
    assert gateway.pushed["gtm_job_last_run_ok"] == [({"task": "sends"}, 0.0)]
    assert gateway.pushed["gtm_demo_scenario_day"] == [({}, 3.0)]


def run_observe(world, tmp_path, gateway, **kw):
    scenario = json.loads((world / "scenario.json").read_text())
    runner = make_runner(world, tmp_path, gateway, **kw)
    runner.approved_count = 4
    feed(runner, scenario)
    runner.observe_after("sends", True, obs.SENDS_INTERVAL_SECONDS)
    assert runner.step_observe() in (True, False)
    return runner.report.checkpoints


def test_the_observe_step_passes_when_the_numbers_the_panels_and_the_alerts_are_there(world, tmp_path):
    points = run_observe(world, tmp_path, Gateway())
    assert [c.status for c in points] == ["pass"] * len(points) and len(points) == 9, [(c.name, c.detail) for c in points]
    names = " | ".join(c.name for c in points)
    for part in ("stack is up", "Prometheus scrapes", "Prometheus holds what the pipeline holds", "storyline",
                 "provisioned dashboard", "every panel", "'A send bounced' is firing"):
        assert part in names


def test_the_observe_step_fails_on_a_missing_alert_an_empty_panel_or_a_wrong_number(world, tmp_path):
    quiet = {c.name: c for c in run_observe(world, tmp_path / "a", Gateway(bounce_alert="inactive"))}
    assert quiet["the alert 'A send bounced' is firing"].status == "fail"
    empty = {c.name: c for c in run_observe(world, tmp_path / "b", Gateway(dashboard_empty=True))}
    assert empty["every panel of the dashboard has data"].status == "fail"
    down = run_observe(world, tmp_path / "c", Gateway(ready=False))
    assert [c.status for c in down] == ["fail"]
    scenario = json.loads((world / "scenario.json").read_text())
    runner = make_runner(world, tmp_path / "d", Gateway())
    runner.approved_count = 3  # the storyline says four sends; the pipeline held three
    feed(runner, scenario)
    runner.approved_count = 4
    runner.mail_messages = lambda: [{"from": "sender@staging.example", "subject": "s"}] * 3 + [
        {"from": i["from_address"], "subject": i["subject_prefix"]} for i in json.loads((world / "fixtures/injections.json").read_text())]
    runner.observe_after("sends", True, obs.SENDS_INTERVAL_SECONDS)
    runner.step_observe()
    wrong = [c for c in runner.report.checkpoints if "storyline" in c.name][0]
    assert wrong.status == "fail" and 'kind="sent"' in wrong.detail


def test_a_stack_without_a_bounce_or_a_scheduled_job_has_nothing_to_fire_on(world, tmp_path):
    scenario = json.loads((world / "scenario.json").read_text())
    gateway = Gateway()
    runner = make_runner(world, tmp_path, gateway, steps=("collect", "observe"))  # no sends step: a local stack
    feed(runner, scenario, bounced=False)
    runner.obs.sections.clear()
    runner.step_observe()
    alerts = [c for c in runner.report.checkpoints if "is firing" in c.name]
    assert [c.status for c in alerts] == ["blocked", "blocked"]
    assert not [c for c in runner.report.checkpoints if c.status == "fail"], [(c.name, c.detail) for c in runner.report.checkpoints]


def test_reset_starts_the_dashboard_empty_and_unknown_steps_are_refused(world, tmp_path):
    gateway = Gateway()
    runner = make_runner(world, tmp_path, gateway)
    runner.obs.set("mail", obs.mail_samples({"sent": 1}))
    runner.obs.push()
    runner.obs.clear()
    assert not gateway.pushed and ("PUT", "http://127.0.0.1:19191/api/v1/admin/wipe") in gateway.calls
    with pytest.raises(ValueError, match="unknown step"):
        make_runner(world, tmp_path, gateway, steps=("observe", "launch"))


def test_the_runner_reaches_the_stack_through_the_tunnel_on_the_host_and_directly_on_the_local_stack(world, tmp_path, monkeypatch):
    (tmp_path / "staging").mkdir()
    (tmp_path / "staging" / ".env").write_text("GTM_STAGING_LEADPIPE_DB_PASSWORD=placeholder\n")
    monkeypatch.setattr(demo, "STAGING", tmp_path / "staging")
    assert vps.LOCAL_PORTS["push"] == (19191, 9191) and vps.LOCAL_PORTS["prom"] == (19190, 9190) and vps.LOCAL_PORTS["grafana"] == (13110, 3110)
    on_host = make_runner(world, tmp_path, Gateway())
    assert on_host.obs.url.endswith(":19191") and on_host.stack.prometheus.endswith(":19190") and on_host.stack.grafana.endswith(":13110")
    local = demo.Runner(world, tmp_path, tmp_path / "o", fetch=Gateway())
    assert local.obs.url.endswith(":9191") and local.stack.prometheus.endswith(":9190") and local.stack.grafana.endswith(":3110")
    assert local.mailpit == "http://127.0.0.1:8025"


def test_the_run_pushes_after_every_step_and_stops_at_a_failed_one(world, tmp_path):
    gateway = Gateway()
    runner = make_runner(world, tmp_path, gateway, steps=("board", "collect"))
    runner.connect = lambda: None  # a run without a reset opens a tunnel to the host; this one must not
    runner.step_board = lambda: True
    runner.step_collect = lambda: False
    runner.sql = lambda q: [{"n": 0}]
    runner.run()
    assert gateway.pushed["gtm_job_last_run_ok"] == [({"task": "board"}, 1.0), ({"task": "collect"}, 0.0)]
    assert gateway.calls.count(("POST", "http://127.0.0.1:19191/metrics/job/gtm_demo")) == 2


def test_a_run_of_some_steps_opens_its_own_tunnel_and_stops_if_the_host_is_silent(world, tmp_path):
    seen = []
    runner = demo.Runner(world, tmp_path, tmp_path / "o", vps=vps.Vps(), steps=("observe",), fetch=Gateway(),
                         now=lambda: dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC), run=lambda args, **kw: seen.append(args) or type("P", (), {"returncode": 255, "stdout": "", "stderr": ""})())
    report = runner.run()
    assert [(c.step, c.status) for c in report.checkpoints] == [("connect", "fail"), ("observe", "blocked")] and "does not answer" in report.checkpoints[0].detail
    assert seen and seen[0][0] == "ssh"  # the only thing it did was ask the host


def test_a_run_of_some_steps_obeys_production_s_windows_before_it_touches_the_host(world, tmp_path):
    for steps in (("observe",), ("sends", "nightly")):
        seen = []
        inside = dt.datetime(2026, 11, 27, 4, 20, tzinfo=UTC)  # production's collect timer
        runner = demo.Runner(world, tmp_path, tmp_path / "o", vps=vps.Vps(), steps=steps, fetch=Gateway(), now=lambda: inside,
                             run=lambda args, **kw: seen.append(args))
        report = runner.run()
        assert not seen, "no command may reach the host inside a window"
        assert report.checkpoints[0].status == "fail" and "overlap" in report.checkpoints[0].detail
        assert {c.status for c in report.checkpoints[1:]} == {"blocked"}
