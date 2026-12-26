"""The VPS host, the nightly and sends judgements and the runner's new plumbing (COV-65), with fakes: the live run is the PR's evidence."""

from __future__ import annotations

import datetime as dt
import json
import shlex

import pytest

from gtm import demo, vps
from gtm.world import build_world, emit_world

UTC, CENTRAL = vps.UTC, vps.CENTRAL


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    out = tmp_path_factory.mktemp("world")
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:8090"), out)
    return out


@pytest.fixture(scope="module")
def scenario(world) -> dict:
    return json.loads((world / "scenario.json").read_text())


class Proc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


# --- the host ---------------------------------------------------------------------------------------------------


def test_the_staging_host_is_accepted_and_production_is_refused():
    assert vps.Vps().check().twenty_env == "/etc/twenty-sync-staging/env"
    for bad in ({"leadpipe_app": "/opt/leadpipe/app"}, {"leadpipe_env": "/etc/leadpipe/env"}, {"sync_root": "/opt/twenty-sync"},
                {"world": "/opt/world"}, {"twenty_url": "http://127.0.0.1:3000"}, {"intel_port": 8097},
                {"db_container": "leadpipe-postgres"}, {"leadpipe_unit": "leadpipe-intel"}):
        with pytest.raises(ValueError, match="not staging"):
            vps.Vps(**bad).check()
    with pytest.raises(ValueError):  # a staging-looking name under production's directory is still production's
        vps.Vps(leadpipe_app="/opt/leadpipe/staging-app").check()


def test_a_runner_refuses_a_production_host_before_any_command(tmp_path, world):
    ran = []
    with pytest.raises(ValueError):
        demo.Runner(world, tmp_path, tmp_path / "o", run=lambda *a, **k: ran.append(a), vps=vps.Vps(sync_root="/opt/twenty-sync"))
    assert not ran


def test_commands_run_the_staging_install_with_the_staging_env_file():
    host = vps.Vps()
    cli = host.leadpipe_cli(["run", "--source", "demo-feed"], {"LEADPIPE_FUNNEL_MAX_AGE_DAYS": "3650"})
    assert ". /etc/leadpipe-staging/env" in cli and "cd /opt/leadpipe-staging/app" in cli
    assert "LEADPIPE_FUNNEL_MAX_AGE_DAYS=3650" in cli and cli.endswith("-m leadpipe run --source demo-feed")
    curl = host.twenty_curl("PATCH", "opportunities/abc", {"stage": "READY"})
    assert "/etc/twenty-sync-staging/env" in curl and "$TWENTY_API_KEY" in curl and "--data-binary @-" in curl
    assert "127.0.0.1:3010/rest/opportunities/abc" in curl
    reset = host.reset_command()
    assert "GTM_REQUIRE_BASELINE=1" in reset and "/opt/twenty-sync-staging" in reset and "/opt/leadpipe/" not in reset
    assert host.baseline == "/opt/gtm-staging/gtm-platform/.state/staging/twenty-baseline.dump"
    assert host.ssh_args("true") == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "vps", "true"]


def test_the_tunnel_forwards_only_distinct_loopback_ports_and_stops_when_ssh_fails():
    command = vps.Tunnel("vps").command()
    assert command[:2] == ["ssh", "-N"] and "ExitOnForwardFailure=yes" in command and command[-1] == "vps"
    forwards = [a for a in command if a.count(":") == 2]
    assert sorted(forwards) == sorted(f"{a}:127.0.0.1:{b}" for a, b in vps.LOCAL_PORTS.values())
    assert {a for a, _ in vps.LOCAL_PORTS.values()}.isdisjoint({1025, 8025, 8090, 8197, 3010, 5434, 3110, 9190, 9191})  # the OrbStack stack's ports

    class Dead:
        stderr = type("E", (), {"read": staticmethod(lambda: "bind: Address already in use")})()

        def poll(self):
            return 255

    why = vps.Tunnel("vps", popen=lambda *a, **k: Dead()).start(wait=2)
    assert "ended at once" in why and "Address already in use" in why


# --- the quiet windows ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("hour,minute,blocked", [(18, 0, False), (10, 0, False), (3, 0, True), (4, 20, True), (5, 0, True),
                                                 (7, 0, True), (1, 30, False), (9, 5, False)])
def test_a_run_is_refused_when_it_would_overlap_production_jobs(hour, minute, blocked):
    now = dt.datetime(2026, 11, 27, hour, minute, tzinfo=UTC)  # winter: the nightly is 06:15-09:00 UTC
    assert bool(vps.quiet_window(now, dt.timedelta(minutes=30))) is blocked


def test_a_long_run_that_would_reach_a_window_is_refused():
    start = dt.datetime(2026, 11, 27, 2, 0, tzinfo=UTC)
    assert vps.quiet_window(start, dt.timedelta(minutes=30)) is None
    assert "backup" in vps.quiet_window(start, dt.timedelta(minutes=90))


# --- the clock and the config -----------------------------------------------------------------------------------


def test_the_demo_clock_carries_the_central_offset():
    assert vps.demo_clock(dt.date(2026, 11, 2), 0, 45) == "2026-11-02T00:45:00-06:00"
    assert vps.demo_clock(dt.date(2026, 7, 6), 9, 0) == "2026-07-06T09:00:00-05:00"


def test_override_toml_changes_the_value_and_keeps_the_comment():
    text = "paused = false          # stop\ncap = 3                 # fresh picks\nmanual_contacts = 5     # step 4\n[models]\nresearch = \"x\"\n"
    out = vps.override_toml(text, {"manual_contacts": 20, "paused": True})
    assert "manual_contacts = 20     # step 4" in out and "paused = true          # stop" in out and "cap = 3" in out
    with pytest.raises(KeyError):
        vps.override_toml(text, {"nope": 1})


def test_planned_slots_are_read_from_the_jobs_own_lines():
    out = "- 09:00 X: planned for Tue 11-03 08:15 CT from a@b to c@d (v)\n- 09:00 Y: moved to Wed 11-04 08:40 CT from a\nother"
    assert vps.slots_planned(out, 2026) == [dt.datetime(2026, 11, 3, 14, 15, tzinfo=UTC), dt.datetime(2026, 11, 4, 14, 40, tzinfo=UTC)]


def test_the_clock_steps_through_planned_sends_and_every_day_to_day_21():
    clock = vps.Clock(dt.date(2026, 11, 2))
    clock.start(dt.datetime.fromisoformat(vps.demo_clock(dt.date(2026, 11, 2), 9, 0)))
    clock.learn(vps.slots_planned("planned for Tue 11-03 08:15 CT", 2026))
    seen = []
    while (tick := clock.next()):
        seen.append(tick)
    local = [t.at.astimezone(CENTRAL) for t in seen]
    assert local[0] == dt.datetime(2026, 11, 2, 12, 0, tzinfo=CENTRAL)  # day 0's own read first
    assert dt.datetime(2026, 11, 3, 8, 16, tzinfo=CENTRAL) in local  # one minute after the slot
    assert local[-1] == dt.datetime(2026, 11, 23, 12, 0, tzinfo=CENTRAL)  # day 21, then it stops
    assert len([t for t in seen if t.why.startswith("the day")]) == 22 and local == sorted(local)


# --- Twenty reads -----------------------------------------------------------------------------------------------


def test_twenty_reads_follow_every_page():
    pages = {
        "opportunities?limit=200": {"data": {"opportunities": [{"id": i} for i in range(200)]},
                                    "pageInfo": {"hasNextPage": True, "endCursor": "c1"}},
        "opportunities?limit=200&starting_after=c1": {"data": {"opportunities": [{"id": 200}, {"id": 201}]},
                                                      "pageInfo": {"hasNextPage": False, "endCursor": "c2"}},
    }
    asked = []

    def fetch(path):
        asked.append(path)
        return pages[path]

    assert len(demo.twenty_all(fetch, "opportunities")) == 202 and len(asked) == 2


def test_a_cursor_that_does_not_move_ends_the_read():
    page = {"data": {"companies": [{"id": 1}]}, "pageInfo": {"hasNextPage": True, "endCursor": "same"}}
    assert len(demo.twenty_all(lambda path: page, "companies")) == 2  # one repeat, then the stuck cursor stops it


def test_the_handoff_read_back_is_paginated_through_the_runner(world, tmp_path, monkeypatch):
    runner = demo.Runner(world, tmp_path, tmp_path / "o", vps=vps.Vps(), now=lambda: dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC))
    calls = []

    def twenty(method, path, body=None):
        calls.append(path)
        more = "starting_after" not in path
        return 200, {"data": {"opportunities": [{"id": len(calls)}]}, "pageInfo": {"hasNextPage": more, "endCursor": "x"}}

    monkeypatch.setattr(runner, "twenty", twenty)
    assert len(runner.twenty_rows("opportunities")) == 2 and calls[1].endswith("starting_after=x")


# --- what the nightly did, and what the sends did ---------------------------------------------------------------


def opportunities(scenario, stage="RESEARCHED", **override):
    rows = []
    for i, p in enumerate(p for p in scenario["postings"] if p["key"] in researched(scenario)):
        c = demo.company_of(scenario, p["company"])
        row = {"id": f"id{i:02d}xxxxxxxx", "name": f"{c['name']}: {p['title']}", "stage": stage, "reply_type": "",
               "sent_on": "", "contact_result": c["contact_result"], "engagement": i + 1,
               "contact_email": (c["contact_email"] or "").lower()}
        row.update(override.get(p["key"], {}))
        rows.append(row)
    return rows


def researched(scenario):
    return [p["key"] for p in scenario["postings"] if p["researched"]]


def drafts(rows):
    return {o["id"]: ["Contact: x", "Draft: conversion-v1"] for o in rows}


def test_a_faithful_nightly_passes(scenario):
    rows = opportunities(scenario)
    judged = demo.judge_nightly(scenario, researched(scenario), rows, drafts(rows), 0, "exit 0")
    assert all(ok for _, ok, _ in judged), judged


def test_nightly_findings(scenario):
    rows = opportunities(scenario, **{"p001-marula-ledger-backend-python": {"contact_result": "FORM_ONLY", "contact_email": ""},
                                      "p002-savanna-dispatch-devops": {"stage": "READY"}})
    notes = drafts(rows)
    notes[rows[2]["id"]] = ["Contact: x"]
    failed = {n for n, ok, _ in demo.judge_nightly(scenario, researched(scenario), rows, notes, 1, "boom") if not ok}
    assert failed == {"the nightly runs to the end under the staging profile, answered by fixtures, at day 0",
                      "every handed-off opportunity has the Contact result the world gives its company",
                      "a company with a person's email has that person as the Point of Contact",
                      "each one has a Draft note to approve",
                      "the nightly stops at Researched: Ready stays Taxman's"}


def test_only_clean_roles_with_a_person_and_a_draft_are_approved(scenario):
    rows = opportunities(scenario)
    chosen = demo.approvals(scenario, researched(scenario), rows, drafts(rows))
    eligible = {p["company"] for p in scenario["postings"]
                if p["key"] in researched(scenario) and p["kind"] in ("clean", "cross_board_duplicate", "org_variant")
                and demo.company_of(scenario, p["company"])["contact_email"]}
    assert {c["company"] for c in chosen} == eligible and len(chosen) == len(eligible)
    assert demo.approvals(scenario, researched(scenario), rows, {}) == []  # no Draft note, nothing to approve


def test_injections_are_due_on_their_own_day_and_only_once(scenario, world):
    injections = json.loads((world / "fixtures/injections.json").read_text())
    mine = sorted(injections, key=lambda i: (i["after_send_days"], i["company"]))[0]
    company = mine["company"]
    sent = {company: dt.datetime(2026, 11, 3, 14, 16, tzinfo=UTC)}
    day = lambda d, h: dt.datetime(2026, 11, d, h, 0, tzinfo=CENTRAL)  # noqa: E731
    assert demo.due_injections(injections, sent, set(), day(3, 12)) == []
    due = demo.due_injections(injections, sent, set(), day(3 + mine["after_send_days"] + 1, 12))
    assert [i["company"] for _, i, _ in due] == [company]
    assert [at.astimezone(CENTRAL).hour for _, _, at in due] == [demo.INJECTION_HOUR]
    index = due[0][0]
    assert demo.due_injections(injections, sent, {index}, day(3 + mine["after_send_days"] + 1, 12)) == []
    assert demo.due_injections(injections, sent, {index}, day(30, 12)) == []


def other_researched(scenario):
    """A researched company other than the ones the timeline names, for the fifth send."""

    named = {"marula-ledger", "savanna-dispatch", "cowrie-pay", "acacia-learning"}
    return next(p["company"] for p in scenario["postings"] if p["researched"] and p["company"] not in named)


def address(scenario, company_key):
    """The address the sends job writes to for a company: the person the world gives it."""

    company = demo.company_of(scenario, company_key)
    return (company["contact_email"] or company["inbox"] or f"hello@{company['domain']}").lower()


def mailbox(scenario, chosen, cast, injections):
    """What Mailpit holds after the demo's sends and its scripted replies: a send to every company the demo
    approved, then one inbound message for every injection the world scripts at one of them."""

    def at(d, h, m=0):
        return dt.datetime(2026, 11, d, h, m, tzinfo=CENTRAL).astimezone(UTC)

    box = "samuel.takata@covalent-ai.dev"
    approved = [c["company"] for c in chosen]
    out = []
    for index, company in enumerate(approved):
        out.append({"from": box, "to": address(scenario, company), "subject": f"Role {index}",
                    "at": at(3, 8, 16 + index), "text": ""})
    for injection in injections:
        company = injection["company"]
        if company not in approved:
            continue
        target = address(scenario, company)
        moment = at(3 + injection["after_send_days"], 10)
        if injection["kind"] == "bounce":
            out.append({"from": "mailer-daemon@" + target.split("@")[1], "to": box,
                        "subject": injection["subject_prefix"] + "Role", "at": moment,
                        "text": f"The recipient address {target} could not be found"})
        else:
            out.append({"from": target, "to": box, "subject": injection["subject_prefix"] + "Role",
                        "at": moment, "text": ""})
    return out


def cast_of(scenario, world):
    """Four companies the demo emails, one per outcome the world scripted: reply, auto-reply, reply, bounce."""

    rows = opportunities(scenario)
    chosen = demo.approvals(scenario, researched(scenario), rows, drafts(rows))
    injections = [i for i in json.loads((world / "fixtures/injections.json").read_text())]
    approved = [c["company"] for c in chosen]
    cast, used = [], set()
    for kind in ("reply", "auto_reply", "reply", "bounce"):
        company = next((i["company"] for i in injections
                        if i["kind"] == kind and i["company"] in approved and i["company"] not in used), None)
        assert company, f"no approved company gets a {kind}"
        used.add(company)
        cast.append((company, kind))
    return rows, chosen, cast, injections


def timeline(scenario, world):
    rows, chosen, cast, injections = cast_of(scenario, world)
    events = demo.build_timeline(scenario, dt.date(2026, 11, 2), {c["company"]: c["address"] for c in chosen},
                                 mailbox(scenario, chosen, cast, injections))
    return rows, chosen, events, cast, injections


def test_the_timeline_names_the_send_and_the_reply_by_day(scenario, world):
    _, chosen, events, cast, _ = timeline(scenario, world)
    replied = cast[0][0]
    assert [(e["kind"], e["company"], e["day"]) for e in events if e["company"] == replied] == [
        ("sent", replied, 1), ("reply", replied, 2)]
    kinds = {(e["company"], e["kind"]) for e in events}
    assert (cast[3][0], "bounce") in kinds and (cast[1][0], "auto-reply") in kinds
    assert kinds >= {(c["company"], "sent") for c in chosen}
    lines = demo.timeline_lines(events)
    assert lines[0].startswith("day  1  2026-11-03 08:16 CT") and all("CT" in line for line in lines)


def final_state(scenario, rows, chosen, injections):
    """The state the sends job leaves behind: every opportunity Sent, and each injection's own mark on it."""

    by_company = {c["company"]: c["id"] for c in chosen}
    later = {r["id"]: dict(r) for r in rows}
    notes = {r["id"]: ["Draft: conversion-v1"] for r in rows}
    for company, opportunity_id in by_company.items():
        later[opportunity_id].update(stage="SENT", reply_type="NONE")
        notes[opportunity_id].append("Sent: email to X, 2026-11-03")
    for injection in injections:
        opportunity_id = by_company.get(injection["company"])
        if not opportunity_id:
            continue
        if injection["kind"] == "reply":
            later[opportunity_id].update(stage="REPLIED", reply_type="NONE")
            notes[opportunity_id].append("Reply from A, 2026-11-04")
        elif injection["kind"] == "auto_reply":
            notes[opportunity_id].append("Auto-reply from T, 2026-11-04")
        elif injection["kind"] == "bounce":
            later[opportunity_id].update(reply_type="BOUNCED")
            notes[opportunity_id].append(f"Bounced: {address(scenario, injection['company'])}")
    return list(later.values()), notes


def test_the_send_and_every_reply_are_judged_on_the_timeline_and_in_twenty(scenario, world):
    rows, chosen, events, cast, injections = timeline(scenario, world)
    after, notes = final_state(scenario, rows, chosen, injections)
    judged = demo.judge_sends(chosen, injections, dt.date(2026, 11, 2), after, notes, events, [])
    assert all(ok for _, ok, _ in judged), [j for j in judged if not j[1]]
    names = [n for n, _, _ in judged]
    assert f"the send to {cast[0][0]} is on the timeline, once" in names
    assert f"the reply from {cast[0][0]} is on the timeline, 1 day(s) after the send" in names


def test_a_missing_reply_a_double_send_and_a_wrong_stage_are_findings(scenario, world):
    rows, chosen, events, cast, injections = timeline(scenario, world)
    after, notes = final_state(scenario, rows, chosen, injections)
    replied = cast[0][0]
    events = [e for e in events if not (e["company"] == replied and e["kind"] == "reply")]
    events.append(dict(next(e for e in events if e["company"] == cast[3][0]), day=4))  # sent twice
    replied_injection = next(i for i in injections if i["kind"] == "reply")
    wrong = next(o for o in after if o["id"] == next(c["id"] for c in chosen
                                                     if c["company"] == replied_injection["company"]))
    wrong["stage"] = "SENT"
    failed = {n for n, ok, _ in demo.judge_sends(chosen, injections, dt.date(2026, 11, 2), after, notes, events, ["Run failed: x"]) if not ok}
    assert failed == {"the sends job ran every tick without a failure line",
                      f"the reply from {replied} is on the timeline, 1 day(s) after the send",
                      f"the send to {cast[3][0]} is on the timeline, once",
                      f"Twenty shows it: {replied_injection['company']} is REPLIED, with a 'Reply from' note"}


def test_agent_fixtures_are_staged_under_the_names_crm_ops_looks_for(scenario, world, tmp_path):
    rows = opportunities(scenario)
    staged = demo.stage_agent_fixtures(world, scenario, rows, tmp_path)
    marula = next(o for o in rows if "Marula" in o["name"])
    assert f"contact/contact-{marula['engagement']}" in staged and f"followup/follow-up-{marula['id'][:8]}" in staged
    entry = json.loads((tmp_path / "contact" / f"contact-{marula['engagement']}.json").read_text())["entry"]
    first = demo.company_of(scenario, "marula-ledger")["contact_email"].split("@")[0].split(".")[0].title()
    assert entry["person"]["first"] == first and entry["draft"]["title"] == f"Draft: conversion-v1 (to {first})"
    with_phone = next(o for o in rows if demo.company_of(scenario, demo.posting_for(scenario, o["name"])["company"])["phone"])
    assert (tmp_path / "call" / f"call-{with_phone['id'][:8]}.json").is_file()


def test_the_reply_stand_in_follows_the_sends_jobs_contract():
    got = demo.reply_fixture({"from_name": "Adaeze"}, "Re: Python contract")
    assert got["reply_type"] in ("POSITIVE", "NEUTRAL", "NEGATIVE", "OPTED_OUT") and got["subject"] == "Re: Python contract"
    assert got["body"].strip() and got["checklist"]


# --- the runner on a host, with fakes ---------------------------------------------------------------------------


def runner(world, tmp_path, run, **kw):
    return demo.Runner(world, tmp_path, tmp_path / "out", run=run, vps=vps.Vps(), now=lambda: dt.datetime(2026, 11, 27, 18, 0, tzinfo=UTC), **kw)


def test_leadpipe_and_sql_run_on_the_host(world, tmp_path):
    seen = []

    def fake(args, **kw):
        seen.append(args)
        return Proc(0, "[]")

    r = runner(world, tmp_path, fake)
    r.leadpipe("funnel", "gates")
    r.sql("select 1 as n")
    assert seen[0][:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"] and seen[0][5] == "vps"
    assert "-m leadpipe funnel gates" in seen[0][6] and "LEADPIPE_FUNNEL_MAX_AGE_DAYS=3650" in seen[0][6]
    assert "docker exec gtm-staging-leadpipe-db psql" in seen[1][6] and "json_agg" in seen[1][6]
    assert all("ANTHROPIC_API_KEY" not in (k.get("env") or {}) for k in [{}])


def test_a_run_that_would_overlap_production_stops_before_touching_the_host(world, tmp_path):
    seen = []
    r = demo.Runner(world, tmp_path, tmp_path / "out", run=lambda args, **kw: seen.append(args) or Proc(0), vps=vps.Vps(),
                    now=lambda: dt.datetime(2026, 11, 27, 4, 30, tzinfo=UTC))
    report = r.run()
    assert not seen and report.checkpoints[0].status == demo.FAIL and "collect" in report.checkpoints[0].detail
    assert report.exit_code == 1 and [c.step for c in report.checkpoints] == list(demo.STEPS)


def test_a_failed_api_start_says_why_from_its_own_output(world, tmp_path, monkeypatch):
    lp = tmp_path / "lp"
    (lp / ".venv/bin").mkdir(parents=True)
    monkeypatch.setattr(demo, "read_env_file", lambda path: {"GTM_STAGING_LEADPIPE_DB_PASSWORD": "pw"})

    class Dies:
        def __init__(self, args, stdout=None, **kw):
            stdout.write("ModuleNotFoundError: No module named 'psycopg_pool'\n")
            stdout.flush()

        def poll(self):
            return 3

        def terminate(self):
            pass

        def wait(self, timeout=None):
            pass

    r = demo.Runner(world, lp, tmp_path / "out", run=lambda *a, **k: Proc(0), popen=Dies)
    monkeypatch.setattr(demo.socket.socket, "connect_ex", lambda self, addr: 1)
    why = r.intel_start()
    assert "exited with 3" in why and "psycopg_pool" in why and "leadpipe-api.log" in why
    assert "psycopg_pool" in (r.out / "leadpipe-api.log").read_text()


def test_a_staging_api_that_does_not_answer_reports_its_journal(world, tmp_path, monkeypatch):
    def fake(args, **kw):
        return Proc(0, "Nov 27 gunicorn: Worker failed to boot\n")

    r = runner(world, tmp_path, fake)
    monkeypatch.setattr(r, "intel_ready", lambda wait=90: False)
    assert "Worker failed to boot" in r.intel_start()


def test_without_a_crm_ops_checkout_the_nightly_and_sends_are_blocked_with_the_reason(world, tmp_path, monkeypatch):
    monkeypatch.setattr(demo, "read_env_file", lambda path: {})
    r = runner(world, tmp_path, lambda *a, **k: Proc(0))
    assert r.step_nightly() is True and r.step_sends() is True
    assert [c.status for c in r.report.checkpoints] == [demo.BLOCKED, demo.BLOCKED]
    assert "--crm-ops-dir" in r.report.checkpoints[0].detail and r.report.exit_code == 2
    local = demo.Runner(world, tmp_path, tmp_path / "o2", run=lambda *a, **k: Proc(0), crm_ops_dir=tmp_path)
    assert "--vps" in local.crm_ready("nightly")


def test_the_staging_profile_is_built_from_the_host_and_never_from_production(world, tmp_path):
    crm = tmp_path / "crm"
    (crm / "nightly").mkdir(parents=True)
    (crm / "nightly/nightly.toml").write_text("cap = 3  # x\ncall_pool = 3\nmanual_contacts = 5\n")
    (crm / "nightly/sends.toml").write_text("paused = false\nfollow_ups_auto = true\npause_bounce_min = 3\n")
    r = runner(world, tmp_path, lambda *a, **k: Proc(0), crm_ops_dir=crm)
    r.out.mkdir(parents=True)
    r.write_crm_config()
    env = r.crm_env(dt.datetime.fromisoformat(vps.demo_clock(dt.date(2026, 11, 2), 0, 45)))
    assert env["CRM_OPS_PROFILE"] == "staging" and env["CRM_OPS_NOW"] == "2026-11-02T00:45:00-06:00"
    assert env["CRM_OPS_STAGING_LEADPIPE_ROOT"] == "/opt/leadpipe-staging/app" and env["CRM_OPS_STAGING_SYNC_ROOT"] == "/opt/twenty-sync-staging"
    assert env["CRM_OPS_STAGING_SMTP"] == "127.0.0.1:11025" and env["CRM_OPS_STAGING_MAILPIT_URL"] == "http://127.0.0.1:18025"
    assert not any(k.startswith(("CRM_OPS_MAIL", "ANTHROPIC", "DEEPSEEK")) for k in env)
    assert "cap = 0  # x" in (r.out / "crm-ops-staging/nightly.toml").read_text()
    assert set(json.loads((r.out / "crm-ops-staging/mx.json").read_text()).values()) == {"valid"}


def test_remote_scratch_is_removed_only_when_it_is_this_runs_folder(world, tmp_path):
    seen = []
    r = runner(world, tmp_path, lambda args, **kw: seen.append(args[-1]) or Proc(0))
    r.cleanup_host()
    assert seen == []  # nothing was made on the host, nothing is removed
    r.scratch = True
    r.cleanup_host()
    assert seen == [f"rm -rf {shlex.quote(r.remote_tmp)}"] and r.remote_tmp.startswith("/tmp/gtm-demo-")
    seen.clear()
    r.remote_tmp = "/tmp/gtm-demo-x/../../etc"
    r.cleanup_host()
    assert seen == []


def test_the_night_is_run_again_until_every_opportunity_has_its_contact(world, scenario, tmp_path, monkeypatch):
    crm = tmp_path / "crm"
    (crm / "nightly").mkdir(parents=True)
    (crm / "nightly/nightly.py").write_text("")
    (crm / "nightly/nightly.toml").write_text("cap = 3\ncall_pool = 3\n")
    (crm / "nightly/sends.toml").write_text("paused = false\nfollow_ups_auto = true\npause_bounce_min = 3\n")
    clocks = []

    def fake(args, **kw):
        clocks.append(kw["env"]["CRM_OPS_NOW"])
        return Proc(0, "# LeadPipe nightly")

    r = runner(world, tmp_path, fake, crm_ops_dir=crm)
    r.out.mkdir(parents=True)
    blank = opportunities(scenario, **{k: {"contact_result": ""} for k in researched(scenario)})
    states = iter([blank, opportunities(scenario, **{"p001-marula-ledger-backend-python": {"contact_result": ""}}), opportunities(scenario)])
    seen = {"now": opportunities(scenario, **{k: {"contact_result": ""} for k in researched(scenario)})}

    def read():
        seen["now"] = next(states, seen["now"])
        return seen["now"]

    sleeps = []
    monkeypatch.setattr(r, "opportunities", read)
    monkeypatch.setattr(r, "note_titles", lambda opps: drafts(opps))
    monkeypatch.setattr(demo.time, "sleep", sleeps.append)
    assert r.step_nightly() is True
    assert clocks == ["2026-11-02T00:45:00-06:00", "2026-11-02T01:45:00-06:00"] and sleeps == [demo.NIGHTLY_PAUSE]
    assert (r.out / "nightly-output.txt").read_text().count("== run") == 2
    assert all(c.status == demo.PASS for c in r.report.checkpoints), [c for c in r.report.checkpoints if c.status != demo.PASS]


def test_the_contact_draft_is_made_sendable_by_the_sends_jobs_own_parser(scenario, world, tmp_path):
    """nightly/sends.py `parse_draft`, reimplemented here in outline: two rules, a Variant, a Goes by naming the address and
    a Subject above the first, the words between them, a person's greeting and no placeholder."""

    rows = opportunities(scenario)
    demo.stage_agent_fixtures(world, scenario, rows, tmp_path)
    marula = next(o for o in rows if "Marula" in o["name"])
    text = json.loads((tmp_path / "contact" / f"contact-{marula['engagement']}.json").read_text())["entry"]["draft"]["markdown"]
    head, body, tail = text.split("\n---\n", 2)
    posting = demo.posting_for(scenario, marula["name"])
    assert "**Variant:** `conversion-v1`" in head and f"**Goes by:** Email: {address(scenario, 'marula-ledger')}" in head
    assert f"**Subject:** {posting['title']}: a bounded way to start" in head
    greeting = demo.company_of(scenario, "marula-ledger")["contact_email"].split("@")[0].split(".")[0].title()
    assert body.strip().startswith(f"Hi {greeting},") and "<name>" not in body and "Before sending" in tail
    already = {"draft": {"title": "Draft: x", "markdown": "**Variant:** `a`\n\n---\n\nHi\n\n---\n\nlater"}}
    assert demo.sendable_draft(already, {"drafts": [{"channel": "email", "variant": "b", "subject": "s"}]}) == already


# --- what the host's env files point at (review of PR #15) -------------------------------------------------------

STAGING_URLS = {"TWENTY_API_URL": {"scheme": "http", "host": "127.0.0.1", "port": 3010, "path": ""},
                "LEADPIPE_API_URL": {"scheme": "http", "host": "127.0.0.1", "port": 8197, "path": ""},
                "LEADPIPE_DATABASE_URL": {"scheme": "postgresql+psycopg", "host": "127.0.0.1", "port": 5434, "path": "/leadpipe_staging"},
                "LEADPIPE_INTEL_DATABASE_URL": {"scheme": "postgresql+psycopg", "host": "127.0.0.1", "port": 5434, "path": "/leadpipe_staging"}}


def test_staging_urls_pass_and_every_production_one_is_refused():
    assert vps.env_problems(STAGING_URLS) == []
    for key, change, why in (("TWENTY_API_URL", {"port": 3000}, "TWENTY_API_URL is not on port 3010"),
                             ("LEADPIPE_API_URL", {"port": 8097}, "LEADPIPE_API_URL is not on port 8197"),
                             ("LEADPIPE_DATABASE_URL", {"port": 5433}, "LEADPIPE_DATABASE_URL is not on port 5434"),
                             ("LEADPIPE_DATABASE_URL", {"path": "/leadpipe"}, "LEADPIPE_DATABASE_URL does not name the leadpipe_staging database"),
                             ("LEADPIPE_INTEL_DATABASE_URL", {"host": "10.0.0.5"}, "LEADPIPE_INTEL_DATABASE_URL is not on the host's loopback"),
                             ("TWENTY_API_URL", {"host": "crm.covalent-ai.dev"}, "TWENTY_API_URL is not on the host's loopback")):
        urls = {**STAGING_URLS, key: {**STAGING_URLS[key], **change}}
        assert why in vps.env_problems(urls), (key, change)
    assert vps.env_problems({k: v for k, v in STAGING_URLS.items() if k != "TWENTY_API_URL"}) == ["TWENTY_API_URL is not set"]


def test_the_host_side_reader_prints_places_and_never_a_secret(tmp_path):
    import subprocess
    import sys

    sync, lp = tmp_path / "sync", tmp_path / "lp"
    sync.write_text("TWENTY_API_KEY=key-s3cret\nTWENTY_API_URL=http://127.0.0.1:3010\nLEADPIPE_API_URL=http://127.0.0.1:8197\n")
    lp.write_text("LEADPIPE_DATABASE_URL=postgresql+psycopg://leadpipe_staging:pw-s3cret@127.0.0.1:5434/leadpipe_staging\nOTHER=x-s3cret\n")
    out = subprocess.run([sys.executable, "-c", vps.READ_URLS, str(sync), str(lp)], capture_output=True, text=True, check=True).stdout
    assert "s3cret" not in out and "leadpipe_staging:" not in out
    assert vps.env_problems(json.loads(out)) == []


def test_a_host_whose_env_points_at_production_is_refused_before_anything_runs(world, tmp_path):
    seen = []
    prod = {**STAGING_URLS, "TWENTY_API_URL": {"scheme": "http", "host": "127.0.0.1", "port": 3000, "path": ""}}

    def fake(args, **kw):
        seen.append(args[-1])
        return Proc(0, json.dumps(prod) if "urlsplit" in args[-1] else "")

    r = runner(world, tmp_path, fake)
    why = r.host_ready()
    assert "TWENTY_API_URL is not on port 3010" in why and "do not point at staging" in why
    assert not any("standup.sh" in c or "reset.sh" in c for c in seen) and r.tunnel is None


def test_the_live_checkouts_are_refused_as_directories(world, tmp_path):
    home = tmp_path / "home"
    (home / "covalent-dev/crm-ops/nightly").mkdir(parents=True)
    (home / "covalent-dev/job-search-automation-agent").mkdir(parents=True)
    (home / "covalent-dev/worktrees/crm-ops/COV-1").mkdir(parents=True)
    assert vps.live_checkout(home / "covalent-dev/crm-ops", home) and vps.live_checkout(home / "covalent-dev/crm-ops/nightly", home)
    assert vps.live_checkout(home / "covalent-dev/job-search-automation-agent", home)
    assert vps.live_checkout(home / "covalent-dev/worktrees/crm-ops/COV-1", home) is None
    link = tmp_path / "link"
    link.symlink_to(home / "covalent-dev/crm-ops")
    assert vps.live_checkout(link, home)  # a symlink does not hide it


def test_a_runner_refuses_the_live_crm_ops_checkout_on_a_vps_run_too(world, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "covalent-dev/crm-ops").mkdir(parents=True)
    monkeypatch.setattr(vps.Path, "home", staticmethod(lambda: home))
    with pytest.raises(ValueError, match="live checkout"):
        demo.Runner(world, tmp_path, tmp_path / "o", vps=vps.Vps(), crm_ops_dir=home / "covalent-dev/crm-ops")
    with pytest.raises(ValueError, match="live checkout"):
        demo.Runner(world, home / "covalent-dev/job-search-automation-agent", tmp_path / "o", vps=vps.Vps())
    r = demo.Runner(world, tmp_path, tmp_path / "o", vps=vps.Vps(), crm_ops_dir=tmp_path)  # a clone elsewhere is fine
    assert r.crm_ready("nightly")  # (the step file is missing, but not for being live)
    assert "live checkout" not in r.crm_ready("nightly")


def test_the_quiet_window_is_looked_at_again_before_the_nightly_and_the_sends(world, tmp_path):
    crm = tmp_path / "crm"
    (crm / "nightly").mkdir(parents=True)
    for name in ("nightly", "sends"):
        (crm / f"nightly/{name}.py").write_text("")
    seen = []
    r = demo.Runner(world, tmp_path, tmp_path / "o", run=lambda args, **kw: seen.append(args) or Proc(0), vps=vps.Vps(), crm_ops_dir=crm,
                    now=lambda: dt.datetime(2026, 11, 27, 3, 40, tzinfo=UTC))
    assert r.step_nightly() is False and r.step_sends() is False
    assert [c.status for c in r.report.checkpoints] == [demo.FAIL, demo.FAIL] and "collect timer" in r.report.checkpoints[0].detail
    assert not seen


def test_the_sends_need_the_staging_mailpit_on_the_hosts_smtp_port(world, tmp_path):
    crm = tmp_path / "crm"
    (crm / "nightly").mkdir(parents=True)
    (crm / "nightly/sends.py").write_text("")
    seen = []

    def fake(args, **kw):
        seen.append(args[-1])
        return Proc(0, "0.0.0.0:1025\n")  # published on every interface, or by something else

    r = runner(world, tmp_path, fake, crm_ops_dir=crm)
    assert r.step_sends() is False
    assert seen == ["docker port gtm-staging-mailpit 1025/tcp"] and "no mail was sent" in r.report.checkpoints[-1].detail


def test_a_failed_nightly_reports_its_own_failure(world, scenario, tmp_path, monkeypatch):
    crm = tmp_path / "crm"
    (crm / "nightly").mkdir(parents=True)
    (crm / "nightly/nightly.py").write_text("")
    (crm / "nightly/nightly.toml").write_text("cap = 3\ncall_pool = 3\n")
    (crm / "nightly/sends.toml").write_text("paused = false\nfollow_ups_auto = true\npause_bounce_min = 3\n")
    r = runner(world, tmp_path, lambda args, **kw: Proc(1, "", "Traceback\nProfileError: the staging profile refused: x"), crm_ops_dir=crm)
    r.out.mkdir(parents=True)
    monkeypatch.setattr(r, "opportunities", lambda: opportunities(scenario))
    monkeypatch.setattr(r, "note_titles", lambda opps: drafts(opps))
    assert r.step_nightly() is False
    assert "exit 1 in run 1: ProfileError: the staging profile refused: x" in r.report.checkpoints[0].detail
