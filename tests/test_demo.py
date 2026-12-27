"""The demo runner's judgements and report (COV-29), without a stack: the real runs are in the PR."""

from __future__ import annotations

import datetime as dt
import email.utils
import json
from pathlib import Path

import pytest

from gtm import demo
from gtm.world import build_world, emit_world


@pytest.fixture(scope="module")
def scenario(tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("world")
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), out)
    return json.loads((out / "scenario.json").read_text())


def canonical(scenario, drop=("non_tech", "excluded_role"), extra=()):
    rows = [{"title": p["title"], "company": p.get("board_company_label") or "", "company_domain": ""}
            for p in scenario["postings"] if p["kind"] not in drop]
    return rows + list(extra)


def test_a_faithful_collection_passes(scenario):
    judged = demo.judge_collection(scenario, canonical(scenario))
    assert all(ok for _, ok, _ in judged), judged


def test_collection_findings(scenario):
    dup = next(p for p in scenario["postings"] if p["kind"] == "cross_board_duplicate")
    rows = canonical(scenario, drop=()) + [{"title": dup["title"], "company": dup["board_company_label"] or "",
                                            "company_domain": "127.0.0.1"}]
    failed = {name for name, ok, _ in demo.judge_collection(scenario, rows) if not ok}
    expected = {
        "every posting but the non-tech and excluded-role ones is collected, once",
        f"the cross-board duplicate is one posting ({dup['key']})",
        "no posting is filed under the board's own host",
    } | {f"the {p['kind'].replace('_', '-')} posting is dropped at collection ({p['key']})"
         for p in scenario["postings"] if p["kind"] in ("non_tech", "excluded_role")}
    assert failed == expected


def funnel(scenario, **override):
    rows = []
    for p in scenario["postings"]:
        if p["kind"] == "non_tech":
            continue
        row = {"title": p["title"], "company": p.get("board_company_label") or "",
               "org": p.get("board_company_label") or "", "status": "gated",
               "bucket": "explicit_contract", "failed_gates": "", "llm_bucket": "explicit_contract", "llm_error": ""}
        if p["kind"] == "org_variant":
            # folded: one organization per company, under one of its own spellings
            row["org"] = demo.company_of(scenario, p["company"])["name"]
        if p["kind"] == "incomplete":
            row.update(status="needs_review", org="Company not stated")
        if p["kind"] == "on_site":
            row.update(status="rejected", failed_gates="onsite_or_clearance")
        row.update(override.get(p["kind"], {}))
        rows.append(row)
    return rows


def test_the_funnel_judgement(scenario):
    assert all(ok for _, ok, _ in demo.judge_funnel(scenario, funnel(scenario)))
    on_site = next(p for p in scenario["postings"] if p["kind"] == "on_site")
    split = funnel(scenario, on_site={"failed_gates": ""})
    failed = {name for name, ok, _ in demo.judge_funnel(scenario, split) if not ok}
    assert failed == {"the on-site role is stopped by the clearance gate (%s)" % p["key"]
                      for p in scenario["postings"] if p["kind"] == "on_site"}
    # rejected, but by another gate: not what the checkpoint claims
    other = funnel(scenario, on_site={"failed_gates": "remote"})
    judged = {n: ok for n, ok, _ in demo.judge_funnel(scenario, other)}
    assert judged["the on-site role is stopped by the clearance gate (%s)" % on_site["key"]] is False


def test_the_variant_folded_under_the_wrong_name_fails(scenario):
    rows = funnel(scenario)
    for row in rows:
        if "Kestrel" in row["org"]:
            row["org"] = "Company not stated"
    judged = {n: ok for n, ok, _ in demo.judge_funnel(scenario, rows)}
    assert judged["both spellings of one company are one organization, named by one of them"] is False


def test_the_classification_judgement(scenario):
    rows = funnel(scenario, salaried={"llm_bucket": "salaried_oe"})
    assert all(ok for _, ok, _ in demo.judge_classification(scenario, rows, []))
    survivors = "every gate survivor has a model assessment from a recorded fixture, without error"
    judged = dict((n, ok) for n, ok, _ in demo.judge_classification(scenario, funnel(scenario), ["error: 14: no fixture"]))
    assert judged[survivors] is False
    # tier 0 wrote the bucket but classify did nothing: no pass
    idle = funnel(scenario, clean={"llm_bucket": ""}, salaried={"llm_bucket": ""})
    judged = dict((n, ok) for n, ok, _ in demo.judge_classification(scenario, idle, []))
    assert judged[survivors] is False
    clean = next(p for p in scenario["postings"] if p["kind"] == "clean")
    salaried = next(p for p in scenario["postings"] if p["kind"] == "salaried")
    assert judged["a clean contract role is a contract (%s)" % clean["key"]] is False
    assert judged["the permanent role is not pitched as a contract (%s)" % salaried["key"]] is False


def test_an_injection_is_dated_on_the_demo_day_and_marked_when_automatic():
    at = dt.datetime(2026, 11, 4, 9, 0, tzinfo=dt.UTC)
    auto = {"kind": "auto_reply", "from_name": "Tendai Sithole", "from_address": "tendai@savanna-dispatch.example",
            "subject_prefix": "Automatic reply: ", "body": "Out until Monday."}
    m = demo.injection_message(auto, "sam@covalent.example", "Your DevOps posting", at)
    assert m["Subject"] == "Automatic reply: Your DevOps posting" and m["Auto-Submitted"] == "auto-replied"
    assert email.utils.parsedate_to_datetime(m["Date"]) == at
    m = demo.injection_message(dict(auto, kind="reply"), "sam@covalent.example", "S", at)
    assert m["Auto-Submitted"] is None


def test_the_report_and_exit_code():
    report = demo.Report(started="20261118T000000Z", world="w")
    report.add("collect", "a", True, "fine")
    assert report.exit_code == 0
    report.add("nightly", "b", None, "needs | COV-20")
    assert report.exit_code == 2
    report.add("funnel", "c", False, "split")
    assert report.exit_code == 1
    text = demo.render(report, {"seed": 7, "day0": "2026-11-02", "postings": [], "origin": "http://127.0.0.1:8090"})
    assert "1 passed, 1 failed, 1 blocked" in text and "needs / COV-20" in text
    report = demo.Report(started="20261118T000000Z", world="w")
    report.add("research", "a", True, "", 7.4)
    report.add("research", "b", True, "", 7.4)
    text = demo.render(report, {"seed": 7, "day0": "2026-11-02", "postings": [], "origin": "http://127.0.0.1:8090"})
    assert text.count("7.4") == 2  # the step's time once in the table, once in the total, not on every row


class FakeProcess:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


def test_a_failed_classify_fails_the_run(monkeypatch, tmp_path):
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), world)
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": "pw"})

    def fake(args, **kw):
        if "classify" in args:
            return FakeProcess(1, "", "boom")
        if "psql" in args:
            return FakeProcess(0, "[]")
        return FakeProcess(0, "recorded 0 response(s)")

    runner = demo.Runner(world, tmp_path, tmp_path / "out", run=fake)
    assert runner.step_classify() is False
    failed = [c.name for c in runner.report.checkpoints if c.status == demo.FAIL]
    assert "classify runs for tiers 1 and 2" in failed and runner.report.exit_code == 1


def test_no_model_key_reaches_a_demo_step(monkeypatch, tmp_path, scenario):
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), world)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "should-not-pass")
    monkeypatch.setenv("SOME_OTHER_TOKEN", "should-not-pass")
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": "pw"})
    runner = demo.Runner(world, tmp_path, tmp_path / "out")
    env = runner.leadpipe_env()
    assert "DEEPSEEK_API_KEY" not in env and "SOME_OTHER_TOKEN" not in env and env["LEADPIPE_REGISTRY_DIR"] == str(world.resolve() / "registry")
    assert "leadpipe_staging" in env["LEADPIPE_DATABASE_URL"] and "127.0.0.1:5434" in env["LEADPIPE_DATABASE_URL"]


def test_reviews_are_judged_on_what_the_api_stored(scenario):
    posting = next(p for p in scenario["postings"] if p["kind"] == "wrong_employment_type")
    planned = [{"posting": posting["key"],
                "review": {"verdict": "correct", "corrected_bucket": "salaried_oe", "reason": "x", "reviewer": "taxman-bulk"}}]
    stored = [{"title": posting["title"], "company": posting["board_company_label"], "reviewer": "taxman-bulk",
               "verdict": "correct", "corrected_bucket": "salaried_oe", "is_gold": False}]
    assert all(ok for _, ok, _ in demo.judge_reviews(scenario, planned, stored))
    wrong = [dict(stored[0], corrected_bucket="rejected", is_gold=True)]
    assert [ok for _, ok, _ in demo.judge_reviews(scenario, planned, wrong)] == [False, False]
    assert [ok for _, ok, _ in demo.judge_reviews(scenario, planned, [])] == [False, False]  # nothing stored: no pass


def test_research_must_be_accepted_and_only_for_researched_postings(scenario):
    keys = [p["key"] for p in scenario["postings"] if p["researched"]]
    by_key = {p["key"]: p for p in scenario["postings"]}
    good = [{"title": by_key[k]["title"], "company": by_key[k]["board_company_label"],
             "stage_key": "lead.researched", "status": "active", "accepted": True,
             "recommendation": "pursue"} for k in keys]
    recommended = {k: "pursue" for k in keys}
    assert all(ok for _, ok, _ in demo.judge_research(scenario, keys, recommended, good))
    on_site = next(p for p in scenario["postings"] if p["kind"] == "on_site")
    stray = good + [{"title": on_site["title"], "company": on_site["board_company_label"],
                     "stage_key": "lead.identified", "status": "active", "accepted": False, "recommendation": ""}]
    assert not demo.judge_research(scenario, keys, recommended, stray)[-1][1]
    unaccepted = [dict(good[0], accepted=False)] + good[1:]
    assert not demo.judge_research(scenario, keys, recommended, unaccepted)[0][1]


def test_the_handoff_reports_a_split_company(scenario):
    keys = [p["key"] for p in scenario["postings"] if p["researched"]]
    titles = {p["key"]: p["title"] for p in scenario["postings"]}
    opportunities = [{"name": f"Co: {titles[k]}", "stage": "RESEARCHED"} for k in keys]
    labels = sorted({p["board_company_label"] for p in scenario["postings"] if p["kind"] == "org_variant"})
    split = [{"name": n, "domain": ""} for n in labels]
    every = "every accepted engagement is one opportunity in the staging Twenty, and nothing else is"
    judged = {name: ok for name, ok, _ in demo.judge_handoff(scenario, keys, opportunities, split)}
    assert judged[every]
    judged = {name: ok for name, ok, _ in demo.judge_handoff(scenario, keys, opportunities + opportunities[:1], split)}
    assert not judged[every]  # a second opportunity for one engagement
    judged = {name: ok for name, ok, _ in demo.judge_handoff(scenario, keys, [], [])}
    assert not any(judged.values())  # an empty Twenty passes nothing
    assert not judged["the two spellings of one company are one Company in Twenty"]
    judged = {name: ok for name, ok, _ in demo.judge_handoff(scenario, keys, opportunities, split[:1])}
    assert judged["the two spellings of one company are one Company in Twenty"]
    twice = [{"name": "A", "domain": "a.example"}, {"name": "B", "domain": "a.example"}]
    assert not dict((n, ok) for n, ok, _ in demo.judge_handoff(scenario, keys, opportunities, twice))[
        "a company that has a domain exists once, by domain"]


def test_a_failed_reset_stops_the_run_and_every_other_step_is_in_the_report(monkeypatch, tmp_path):
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), world)
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": "pw"})
    seen = []

    def fake(args, **kw):
        seen.append(kw.get("env") or {})
        return FakeProcess(1, "", "staging: GTM_CRM_OPS_DIR=... is production's ...")

    live = tmp_path / "crm-ops"
    live.mkdir()
    runner = demo.Runner(world, tmp_path, tmp_path / "out", run=fake, crm_ops_dir=live)
    report = runner.run()
    assert seen[0]["GTM_CRM_OPS_DIR"] == str(live.resolve())  # reset.sh's guard sees the crm-ops checkout
    assert [c.step for c in report.checkpoints] == list(demo.STEPS)
    assert [c.status for c in report.checkpoints] == [demo.FAIL] + [demo.BLOCKED] * (len(demo.STEPS) - 1)
    assert report.exit_code == 1


def test_no_staging_secret_reaches_the_report(monkeypatch, tmp_path):
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), world)
    secret = "s3cret-staging-value"
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": secret})
    runner = demo.Runner(world, tmp_path, tmp_path / "out",
                         run=lambda args, **kw: FakeProcess(1, "", f"could not connect to leadpipe_staging:{secret}@db"))
    report = runner.run()
    written = (runner.out / "report.md").read_text() + (runner.out / "report.json").read_text()
    assert secret not in written and "<redacted>" in written
    assert all(secret not in c.detail for c in report.checkpoints)


def test_a_relative_report_folder_becomes_absolute_for_jobs_run_in_another_checkout(monkeypatch, tmp_path, scenario):
    # gtm demo's default --out is out/demo; the nightly and sends run with the crm-ops checkout as cwd (COV-87 live run)
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), world)
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": "pw"})
    monkeypatch.chdir(tmp_path)
    runner = demo.Runner(world, tmp_path, Path("out/demo"))
    assert runner.out.is_absolute() and runner.out.parent == tmp_path / "out" / "demo"
