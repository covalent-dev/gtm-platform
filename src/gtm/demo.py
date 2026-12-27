"""`gtm demo`: run the storyline through the real pipeline on the staging stack and assert every checkpoint (COV-29).

    python -m gtm demo --world out/world --leadpipe-dir <LeadPipe worktree> --crm-ops-dir <crm-ops worktree> \
        [--docker-context orbstack] [--out out/demo]                    # the local OrbStack stack (COV-29)
    python -m gtm demo --world out/world --leadpipe-dir <LeadPipe worktree> --crm-ops-dir <crm-ops checkout> \
        --vps vps [--out out/demo]                                       # the VPS staging stack, every step (COV-65)

Steps, in order. Each one records checkpoints; a step whose prerequisites are not in place yet is recorded as
*blocked* with the reason, never skipped silently.

1. reset      staging/bin/reset.sh: a fresh LeadPipe database, Twenty from its snapshot, an empty Mailpit
2. board      the demo board serves the world byte for byte (`gtm board-check`)
3. collect    `leadpipe run --source demo-feed` and `demo-jsonld`
4. funnel     `leadpipe funnel backfill` and `funnel gates`
5. classify   record fixtures from the real prompts (`scripts/record_funnel_fixtures.py`), then
              `leadpipe classify --fixture`; no model is called
6. review     the scripted decisions in fixtures/reviews.json, posted to LeadPipe's review API as
              `taxman-bulk` (the runner starts that API on 127.0.0.1:8197 against leadpipe_staging)
7. research   promote each researched posting, dry-run start, fixture submit through the real validator, accept
8. handoff    crm-ops's `sync.leadpipe_to_twenty` hands the researched engagements to the staging Twenty
9. nightly    crm-ops under CRM_OPS_PROFILE=staging, CRM_OPS_FIXTURES and CRM_OPS_NOW=day 0 (needs --vps: it reaches
              LeadPipe, Twenty and the mail host over ssh)
10. sends     Ready (Taxman's approval, done by the runner), then crm-ops's sends job through Mailpit at planned times
              and once a day to day 21, with fixtures/injections.json delivered when its day comes (needs --vps)
11. observe   the staging Prometheus and Grafana (COV-87): after every step the runner pushed what the pipeline did and
              a heartbeat per job; this step asserts that Prometheus holds the pipeline's numbers, that every panel of
              the provisioned dashboard has data, and that the bounce and stopped-job alerts fired

The run writes `report.md` (the timeline: the evidence) and `report.json` to a timestamped folder under --out.
Exit 0 when every checkpoint passed, 1 when one failed, 2 when none failed but some step is blocked.

Every intent in scenario.json is a claim about what the pipeline will do with that posting; the checkpoints
compare it with what the pipeline actually did, so a difference is a finding, not a test to bend.
"""

from __future__ import annotations

import datetime as dt
import email.message
import email.utils
import json
import os
import shlex
import smtplib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import observe as obs
from .board import check as check_board
from .vps import (CENTRAL, env_problems, live_checkout, LOCAL_PORTS, UTC, Clock, Tick, Tunnel, Vps, day_number, demo_clock, override_toml,
                  quiet_window, slots_planned)

REPO_ROOT = Path(__file__).resolve().parents[2]
STAGING = REPO_ROOT / "staging"
LEADPIPE_DB_HOST = "127.0.0.1:5434"
LEADPIPE_DB_NAME = "leadpipe_staging"
MAILPIT_SMTP = ("127.0.0.1", 1025)
INTEL_PORT = 8197  # LeadPipe's staging API (leadpipe-staging-intel), the port crm-ops's staging env names
TWENTY_URL = "http://127.0.0.1:3010"
#: The world is dated by its own day 0; LeadPipe ages postings by the real clock, so the funnel's age cut-off is
#: lifted for the demo database (plan B4-1).
FUNNEL_MAX_AGE_DAYS = "3650"
#: The only variables of the runner's own environment a demo step inherits (everything else, model keys included,
#: stays behind); each step then adds what it needs.
INHERITED = ("PATH", "HOME", "USER", "LANG", "TMPDIR", "SHELL", "TERM", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG",
             "SSH_AUTH_SOCK")  # the agent that unlocks the ssh key the VPS steps use; no model key is among them


def base_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k in INHERITED or k.startswith("LC_")}

#: What the demo changes in the nightly's own settings, and why. Nothing is picked fresh (cap 0, call pool 0): the research
#: step has already taken every researched posting through the real accept and the handoff, and the funnel queue would
#: otherwise offer the nightly postings the world has no research answer for (Kilimani Mutual's corrected role: finding
#: in the PR). What the nightly does here is the contact step and the drafts for the handed-off opportunities.
NIGHTLY_OVERRIDES: dict[str, int] = {"cap": 0, "call_pool": 0}
#: The sends job's own rules for the demo: a follow-up does not wait for a tick (the demo has no owner at the keyboard
#: on day 12), and the three bounces the world injects come from one bad day of addresses rather than a drifting list,
#: so the pause rule is lifted. Everything else (working hours, slots, the per-mailbox pace) is crm-ops's own.
SENDS_OVERRIDES: dict[str, int] = {"follow_ups_auto": 1, "pause_bounce_min": 0}
#: The nightly does its contact step for five opportunities a run (`manual_contacts`), and Twenty refuses an API key more than
#: 100 requests in 60 s: a night is run again, an hour later on the demo clock and a minute and a bit later on the real one,
#: until every handed-off opportunity has its contact (at most this many runs). A contact a rate limit refuses is never retried.
NIGHTLY_RUNS = 6
NIGHTLY_PAUSE = 70  # seconds of real time between runs
PASS, FAIL, BLOCKED = "pass", "fail", "blocked"
STEPS = ("reset", "board", "collect", "funnel", "classify", "review", "research", "handoff", "nightly", "sends",
         "record", "observe")
#: The compose project's containers: Twenty (4), LeadPipe's database, Mailpit, the demo board, and the observability three.
STAGING_CONTAINERS = 10
#: What each step changes, so the runner refreshes only those sections of the observability snapshot after it.
SECTIONS_AFTER = {"collect": ("collect",), "funnel": ("collect", "funnel"), "classify": ("funnel",), "review": ("funnel",),
                  "research": ("funnel", "research"), "handoff": ("research", "handoff"), "nightly": ("handoff",),
                  "record": ("collect", "funnel", "research", "handoff", "sends"),
                  "sends": ("handoff", "mail")}
#: How long step_observe waits for an alert to fire: the bounce is already in Mailpit; the stalled job takes STALL_FACTOR
#: missed intervals of the sends job to be noticed, after the last tick.
BOUNCE_ALERT_WAIT = 120
STALLED_ALERT_WAIT = obs.STALL_FACTOR * obs.SENDS_INTERVAL_SECONDS + 120
#: LeadPipe's hard gate that fails security-clearance language (the on-site posting carries it: option a, 2026-11-19).
CLEARANCE_GATE = "onsite_or_clearance"


@dataclass
class Checkpoint:
    step: str
    name: str
    status: str
    detail: str = ""
    seconds: float = 0.0


@dataclass
class Report:
    started: str
    world: str
    checkpoints: list[Checkpoint] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    timeline: list[str] = field(default_factory=list)  # what happened on which day of the scenario (the sends step)

    def add(self, step: str, name: str, ok: bool | None, detail: str = "", seconds: float = 0.0) -> Checkpoint:
        status = BLOCKED if ok is None else PASS if ok else FAIL
        point = Checkpoint(step, name, status, detail, round(seconds, 1))
        self.checkpoints.append(point)
        return point

    @property
    def exit_code(self) -> int:
        statuses = {c.status for c in self.checkpoints}
        return 1 if FAIL in statuses else 2 if BLOCKED in statuses else 0


# --- what the pipeline did, judged against the world ---------------------------------------------------------


def postings_of(scenario: dict, kind: str) -> list[dict]:
    return [p for p in scenario["postings"] if p["kind"] == kind]


def uid(title: str, company: str | None) -> tuple[str, str]:
    """How a posting is matched to a database row: its title and the employer as the board printed it.

    A title alone is not enough in a world of ninety studios ("Data Engineer, fixed-term contract" is two
    different jobs at two different companies), and the canonical row holds exactly this pair."""

    return (title, (company or "").strip())


def uids_of(scenario: dict) -> dict[str, tuple[str, str]]:
    return {p["key"]: uid(p["title"], p["board_company_label"]) for p in scenario["postings"]}


def judge_collection(scenario: dict, rows: list[dict]) -> list[tuple[str, bool, str]]:
    """`rows`: canonical postings {title, company, company_domain}."""

    seen = [uid(r["title"], r.get("company")) for r in rows]
    dropped = len(postings_of(scenario, "non_tech")) + len(postings_of(scenario, "excluded_role"))
    expected = len(scenario["postings"]) - dropped
    out = [("every posting but the non-tech and excluded-role ones is collected, once", len(rows) == expected,
            f"{len(rows)} canonical postings; the world has {len(scenario['postings'])}, expected {expected}")]
    for p in postings_of(scenario, "cross_board_duplicate"):
        n = seen.count(uids_of(scenario)[p["key"]])
        out.append((f"the cross-board duplicate is one posting ({p['key']})", n == 1, f"{n} canonical row(s)"))
    for kind in ("non_tech", "excluded_role"):
        for p in postings_of(scenario, kind):
            n = seen.count(uids_of(scenario)[p["key"]])
            out.append((f"the {kind.replace('_', '-')} posting is dropped at collection ({p['key']})",
                        n == 0, f"{n} canonical row(s)"))
    host = scenario["origin"].split("//", 1)[-1].split(":")[0]
    on_host = [r["title"] for r in rows if host in {(r.get("company_domain") or ""), (r.get("company") or "")}]
    out.append(("no posting is filed under the board's own host", not on_host,
                ", ".join(on_host) or f"none under {host}"))
    return out


def judge_funnel(scenario: dict, rows: list[dict]) -> list[tuple[str, bool, str]]:
    """`rows`: opportunities {title, org, status, bucket, failed_gates}, after backfill and gates."""

    by_title = {uid(r["title"], r.get("company")): r for r in rows}
    keys = uids_of(scenario)
    out = []
    variants = postings_of(scenario, "org_variant")
    if variants:
        by_company: dict[str, list[dict]] = {}
        for p in variants:
            by_company.setdefault(p["company"], []).append(p)
        merged, details = True, []
        for company_key, mine in by_company.items():
            orgs = {by_title[keys[p["key"]]]["org"] for p in mine if keys[p["key"]] in by_title}
            labels = {p["board_company_label"] for p in mine}
            found = len([p for p in mine if keys[p["key"]] in by_title])
            if not (len(orgs) == 1 and orgs <= labels and found == len(mine)):
                merged = False
            details.append(" / ".join(sorted(labels)) + f" -> {sorted(orgs)}")
        out.append(("both spellings of one company are one organization, named by one of them", merged,
                    "; ".join(details)))
    for p in postings_of(scenario, "incomplete"):
        row = by_title.get(keys[p["key"]])
        out.append((f"the posting with no employer waits for review ({p['key']})",
                    bool(row) and row["status"] == "needs_review",
                    f"status {row['status']}, organization {row['org']!r}" if row else "not in the funnel"))
    for p in postings_of(scenario, "on_site"):
        row = by_title.get(keys[p["key"]])
        # rejected by that gate in particular: a rejection for some other reason is not what the world claims
        stopped = bool(row) and row["status"] == "rejected" and CLEARANCE_GATE in row["failed_gates"].split(",")
        out.append((f"the on-site role is stopped by the clearance gate ({p['key']})", stopped,
                    f"status {row['status']}, failed gates {row['failed_gates'] or 'none'}" if row else "not in the funnel"))
    return out


def judge_classification(scenario: dict, rows: list[dict], errors: list[str]) -> list[tuple[str, bool, str]]:
    """Judged on the latest current model assessment (`llm_bucket`: tier 2 where triage sent it deeper, else tier
    1), not `opportunities.bucket`, which tier 0 already writes: a classify that did nothing must not pass."""

    keys = uids_of(scenario)
    by_title = {uid(r["title"], r.get("company")): r for r in rows}
    survivors = [r for r in rows if r["status"] != "rejected" and not r["failed_gates"]]
    missing = [r["title"] for r in survivors if not r["llm_bucket"] or r["llm_error"]]
    out = [("every gate survivor has a model assessment from a recorded fixture, without error",
            bool(survivors) and not missing and not errors,
            (f"{len(missing)} of {len(survivors)} without one: {', '.join(missing[:3])}" if missing
             else f"{len(survivors)} assessed") + (f"; replay errors: {'; '.join(errors[:2])}" if errors else ""))]
    for p in postings_of(scenario, "salaried"):
        row = by_title.get(keys[p["key"]])
        out.append((f"the permanent role is not pitched as a contract ({p['key']})",
                    bool(row) and bool(row["llm_bucket"]) and row["llm_bucket"] != "explicit_contract",
                    f"model bucket {row['llm_bucket'] or 'none'}" if row else "missing"))
    for p in postings_of(scenario, "clean"):
        row = by_title.get(keys[p["key"]])
        out.append((f"a clean contract role is a contract ({p['key']})",
                    bool(row) and row["llm_bucket"] == "explicit_contract",
                    f"model bucket {row['llm_bucket'] or 'none'}" if row else "missing"))
    return out


# --- review, research and handoff ------------------------------------------------------------------------------


def judge_reviews(scenario: dict, planned: list[dict], rows: list[dict]) -> list[tuple[str, bool, str]]:
    """`planned`: fixtures/reviews.json. `rows`: opportunity_reviews {title, reviewer, verdict, corrected_bucket,
    is_gold} as stored."""

    keys = uids_of(scenario)
    out = []
    for item in planned:
        want = item["review"]
        mine = [r for r in rows if uid(r["title"], r.get("company")) == keys[item["posting"]]]
        ok = (len(mine) == 1 and mine[0]["reviewer"] == "taxman-bulk" and mine[0]["verdict"] == want["verdict"]
              and (mine[0]["corrected_bucket"] or None) == want.get("corrected_bucket"))
        out.append((f"review of {item['posting']}: {want['verdict']}"
                    + (f" to {want['corrected_bucket']}" if want.get("corrected_bucket") else ""), ok,
                    f"{len(mine)} stored" + (f", {mine[0]['verdict']}, bucket {mine[0]['corrected_bucket']}" if mine else "")))
    out.append(("bulk reviews are not gold: they do not teach the classifier",
                bool(rows) and not any(r["is_gold"] for r in rows), f"{sum(1 for r in rows if r['is_gold'])} gold of {len(rows)}"))
    return out


def judge_research(scenario: dict, researched: list[str], recommended: dict[str, str], rows: list[dict]) -> list[tuple[str, bool, str]]:
    """`researched`: keys with a research fixture. `recommended`: key -> the fixture's recommendation.
    `rows`: engagements {title, stage_key, status, recommendation, accepted}."""

    keys = uids_of(scenario)
    by_title: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        by_title.setdefault(uid(r["title"], r.get("company")), []).append(r)
    out = []
    for key in researched:
        mine = by_title.get(keys[key], [])
        ok = (len(mine) == 1 and mine[0]["stage_key"] == "lead.researched" and mine[0]["status"] == "active"
              and mine[0]["accepted"] and mine[0]["recommendation"] == recommended[key])
        out.append((f"{key} is researched, accepted and {recommended[key]}", ok,
                    f"{len(mine)} engagement(s)" + (f", {mine[0]['stage_key']}, {mine[0]['status']}, accepted {mine[0]['accepted']}, "
                                                    f"{mine[0]['recommendation']}" if mine else "")))
    stray = [p["key"] for p in scenario["postings"] if p["key"] not in researched and keys[p["key"]] in by_title]
    out.append(("no posting without a research fixture became an engagement (gated, corrected or rejected ones stay out)",
                not stray, ", ".join(stray) or "none"))
    return out


def judge_handoff(scenario: dict, researched: list[str], opportunities: list[dict],
                  companies: list[dict]) -> list[tuple[str, bool, str]]:
    """`opportunities`: staging Twenty opportunities {name, stage}; `companies`: {name, domain}."""

    titles = {p["key"]: p["title"] for p in scenario["postings"]}
    out = []
    names = [o["name"] for o in opportunities]
    missing = [k for k in researched if not any(titles[k] in n for n in names)]
    out.append(("every accepted engagement is one opportunity in the staging Twenty, and nothing else is",
                bool(researched) and not missing and len(opportunities) == len(researched),
                f"{len(opportunities)} opportunities for {len(researched)} engagements"
                + (f"; missing {', '.join(missing[:3])}" if missing else "")))
    stages = {o["stage"] for o in opportunities}
    out.append(("each one starts at Researched", stages == {"RESEARCHED"}, f"stages {sorted(stages)}"))
    domains = [c["domain"] for c in companies if c["domain"]]
    out.append(("a company that has a domain exists once, by domain", bool(domains) and len(domains) == len(set(domains)),
                f"{len(domains)} companies with a domain, {len(set(domains))} distinct"))
    # The two spellings are one organization in LeadPipe (the funnel step). The handoff matches by domain, else by
    # name, and the feed spelling carries no employer site, so whether Twenty ends with one Company is a finding.
    variants = {p["board_company_label"] for p in postings_of(scenario, "org_variant")}
    found = [c["name"] for c in companies if c["name"] in variants]
    if len(variants) > 1:
        out.append(("the two spellings of one company are one Company in Twenty", len(found) == 1,
                    f"{' / '.join(sorted(variants))} -> {len(found)} Company record(s): {', '.join(sorted(found))}"))
    return out

# --- the nightly and the sends (COV-65) -------------------------------------------------------------------------

#: Where a reply, an auto-reply and a bounce each leave the opportunity (sends.py): the stage, the Reply type (None:
#: not judged) and the note the job writes.
AFTER_INJECTION = {
    None: ("SENT", "NONE", "Sent:"),
    "reply": ("REPLIED", None, "Reply from"),
    "auto_reply": ("SENT", "NONE", "Auto-reply from"),
    "bounce": ("SENT", "BOUNCED", "Bounced:"),
}
INJECTION_HOUR = 10  # Central: when the demo's replies arrive on their day


def opportunity_view(row: dict) -> dict:
    """The fields of a Twenty opportunity (REST, depth 1) the nightly and sends checkpoints read."""

    contact = row.get("pointOfContact") or {}
    return {"id": row["id"], "name": row.get("name") or "", "stage": row.get("stage") or "",
            "reply_type": row.get("replyType") or "", "sent_on": (row.get("sentOn") or "")[:10],
            "contact_result": row.get("contactResult") or "", "engagement": row.get("leadpipeEngagementId"),
            "contact_email": ((contact.get("emails") or {}).get("primaryEmail") or "").lower()}


def posting_for(scenario: dict, name: str) -> dict | None:
    """The posting an opportunity is for: its title and its employer are both in the name.

    A title alone is ambiguous once ninety studios publish ("Data Engineer, fixed-term contract" is two jobs at
    two companies), so the employer in the name is what tells them apart; the longest title breaks a tie."""

    companies = {c["key"]: c["name"] for c in scenario["companies"]}
    found = [p for p in scenario["postings"] if p["title"] in name]
    named = [p for p in found if companies.get(p["company"], "") in name]
    return max(named or found, key=lambda p: len(p["title"]), default=None)


def company_of(scenario: dict, key: str) -> dict:
    return next(c for c in scenario["companies"] if c["key"] == key)


def judge_nightly(scenario: dict, researched: list[str], opps: list[dict], notes: dict[str, list[str]],
                  exit_code: int, detail: str) -> list[tuple[str, bool, str]]:
    """`opps`: opportunity views after the nightly. `notes`: opportunity id -> its note titles. Judged against what the
    world says each company's contact is: the nightly's contact step answered by the fixtures must record it."""

    by_key: dict[str, list[dict]] = {}
    for o in opps:
        posting = posting_for(scenario, o["name"])
        if posting:
            by_key.setdefault(posting["key"], []).append(o)
    out: list[tuple[str, bool, str]] = [("the nightly runs to the end under the staging profile, answered by fixtures, at day 0",
                                         exit_code == 0, detail or f"exit {exit_code}")]
    wrong, no_person, no_draft = [], [], []
    for key in researched:
        company = company_of(scenario, next(p["company"] for p in scenario["postings"] if p["key"] == key))
        for o in by_key.get(key, []):
            if o["contact_result"] != company["contact_result"]:
                wrong.append(f"{key}: {o['contact_result'] or 'none'}, the world says {company['contact_result']}")
            if company["contact_email"] and o["contact_email"] != company["contact_email"]:
                no_person.append(f"{key}: {o['contact_email'] or 'no Point of Contact'}")
            if not any(t.startswith("Draft:") for t in notes.get(o["id"], [])):
                no_draft.append(key)
    out.append(("every handed-off opportunity has the Contact result the world gives its company",
                bool(researched) and not wrong, f"{len(researched)} postings" + (f"; {'; '.join(wrong[:3])}" if wrong else "")))
    out.append(("a company with a person's email has that person as the Point of Contact", not no_person,
                "; ".join(no_person[:3]) or "the addresses match the world"))
    out.append(("each one has a Draft note to approve", bool(researched) and not no_draft,
                f"missing for {', '.join(no_draft[:4])}" if no_draft else "a Draft note on each"))
    moved = sorted({o["stage"] for os_ in by_key.values() for o in os_} - {"RESEARCHED"})
    out.append(("the nightly stops at Researched: Ready stays Taxman's", not moved,
                f"stages {moved}" if moved else "every opportunity still Researched"))
    return out


def approvals(scenario: dict, researched: list[str], opps: list[dict], notes: dict[str, list[str]]) -> list[dict]:
    """The opportunities Taxman would tick Ready: a clean contract posting, researched, whose contact is a person with an
    email address and whose Draft note is there. The runner does the tick (his approval is not the pipeline's)."""

    chosen = []
    for o in opps:
        posting = posting_for(scenario, o["name"])
        if (posting and posting["key"] in researched
                and posting["kind"] in ("clean", "cross_board_duplicate", "org_variant")
                and o["stage"] in ("RESEARCHED", "READY")
                and o["contact_result"] == "PERSON_EMAIL" and o["contact_email"]
                and any(t.startswith("Draft:") for t in notes.get(o["id"], []))):
            chosen.append({**o, "key": posting["key"], "company": posting["company"],
                           "kind": posting["kind"], "address": o["contact_email"]})
    return sorted(chosen, key=lambda c: c["key"])


def due_injections(injections: list[dict], sent_at: dict[str, dt.datetime], done: set[int],
                   now: dt.datetime) -> list[tuple[int, dict, dt.datetime]]:
    """The scripted replies whose day has come: `after_send_days` Central days after the company's send, at
    INJECTION_HOUR. A company that was not sent to gets none (the report says so)."""

    due = []
    for index, injection in enumerate(injections):
        sent = sent_at.get(injection["company"])
        if sent is None or index in done:
            continue
        day = sent.astimezone(CENTRAL).date() + dt.timedelta(days=injection["after_send_days"])
        at = dt.datetime.combine(day, dt.time(INJECTION_HOUR, 0), CENTRAL).astimezone(UTC)
        if at <= now:
            due.append((index, injection, at))
    return due


def reply_fixture(injection: dict, original: str) -> dict:
    """What `claude -p` would draft in answer to a reply (the sends job's reply.json). The world scripts no answers,
    so this stands in for the model: a plain acknowledgement, marked as the demo's."""

    return {"reply_type": "NEUTRAL", "why": f"demo stand-in for the model: {injection['from_name']} replied; the world "
            "scripts no answer", "subject": "Re: " + original.removeprefix("Re: "),
            "body": "Thanks for the reply. I will come back with a written scope.\n\nSamuel",
            "checklist": ["This is the demo's stand-in draft; read it against the reply."]}


def sendable_draft(entry: dict, research: dict | None) -> dict:
    """The contact entry with its Draft note in the shape the sends job reads. The world's contact answers carry the named
    draft as bare words (greeting, paragraphs); the handoff writes, and `sync/contact` replaces it by, a note with the
    Variant / Goes by / Subject block between two rules (nightly/sends.py `parse_draft`, nightly/contact.md). The block comes
    from the research answer's own email draft, the words from the contact answer: the contact agent's rewrite of the draft
    with the name filled in. A draft already in that shape is left as it is."""

    draft = entry.get("draft")
    if not draft or "\n---" in draft["markdown"]:
        return entry
    mail = next((d for d in (research or {}).get("drafts") or [] if d.get("channel") == "email"), None)
    if not mail:
        return entry
    to = (entry.get("person") or {}).get("email") or mail.get("to") or ""
    markdown = (f"**Variant:** `{mail['variant']}`  \n**Goes by:** Email: {to}  \n**Subject:** {mail['subject']}\n\n---\n\n"
                f"{draft['markdown'].strip()}\n\nSamuel Takata \u00b7 covalent-ai.dev\n\n---\n\n**Before sending**\n\n"
                + "\n".join(f"- {line}" for line in mail.get("before_sending") or ["Read it against the posting."]))
    return {**entry, "draft": {**draft, "markdown": markdown}}


def stage_agent_fixtures(world: Path, scenario: dict, opps: list[dict], dest: Path) -> list[str]:
    """Copy the world's agent answers to where crm-ops's fixture provider (nightly/fixtures.py) looks for them, now that the
    ids are known: contact answers by `contact-<LeadPipe engagement>` (their draft made sendable, see `sendable_draft`),
    follow-up and call answers by the first 8 characters of the opportunity's Twenty id. Returns what was staged."""

    staged = []
    for o in opps:
        posting = posting_for(scenario, o["name"])
        if not posting:
            continue
        for kind, name in (("contact", f"contact-{o['engagement']}"), ("followup", f"follow-up-{o['id'][:8]}"),
                           ("call", f"call-{o['id'][:8]}")):
            source = world / "fixtures/agent" / kind / f"{posting['company']}.json"
            if not source.is_file() or (kind == "contact" and o["engagement"] is None):
                continue
            answer = json.loads(source.read_text(encoding="utf-8"))
            if kind == "contact" and answer.get("entry"):
                research = world / "fixtures/research" / f"{posting['key']}.json"
                answer["entry"] = sendable_draft(answer["entry"], json.loads(research.read_text(encoding="utf-8"))
                                                 if research.is_file() else None)
            (dest / kind).mkdir(parents=True, exist_ok=True)
            (dest / kind / f"{name}.json").write_text(json.dumps(answer, indent=1), encoding="utf-8")
            staged.append(f"{kind}/{name}")
    return staged


def classify_inbound(sender: str, subject: str) -> str:
    low = sender.lower()
    if "mailer-daemon" in low or "postmaster" in low:
        return "bounce"
    if subject.lower().startswith(("automatic reply", "auto:", "out of office")):
        return "auto-reply"
    return "reply"


def mail_kind(sender: str, subject: str, inbound_from: set[str]) -> str:
    """What a message in Mailpit is: `sent` (ours, to a prospect) or what came back (reply, auto-reply, bounce).
    `inbound_from`: the addresses the world's injections write from; anything else was sent by the sends job."""

    if sender.lower() in inbound_from or "mailer-daemon" in sender.lower() or "postmaster" in sender.lower():
        return classify_inbound(sender, subject)
    return "sent"


def mail_counts(mail: list[dict], inbound_from: set[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for m in mail:
        kind = mail_kind(m["from"], m["subject"], inbound_from)
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def build_timeline(scenario: dict, day0: dt.date, addresses: dict[str, str], mail: list[dict]) -> list[dict]:
    """Events in order, from the messages Mailpit holds, each dated by its own Date header (the demo's calendar).
    `addresses`: company key -> the contact address the sends job writes to. `mail`: {from, to, subject, at}."""

    by_address = {a.lower(): c for c, a in addresses.items()}
    events = []
    for m in mail:
        if m["to"].lower() in by_address:  # to a prospect: ours, going out
            company, kind, text = by_address[m["to"].lower()], "sent", f"{m['subject']} -> {m['to']}"
        elif m["from"].lower() in by_address:
            company, kind = by_address[m["from"].lower()], classify_inbound(m["from"], m["subject"])
            text = f"from {m['from']}: {m['subject']}"
        else:  # a bounce comes from the mail system: the company is the address it names
            named = next((c for a, c in by_address.items() if a in (m.get("text") or "").lower()), None)
            if not named:
                continue
            company, kind, text = named, classify_inbound(m["from"], m["subject"]), f"from {m['from']}: {m['subject']}"
        events.append({"at": m["at"], "day": day_number(day0, m["at"]), "kind": kind, "company": company, "text": text})
    return sorted(events, key=lambda e: e["at"])


def timeline_lines(events: list[dict]) -> list[str]:
    return [f"day {e['day']:>2}  {e['at'].astimezone(CENTRAL):%Y-%m-%d %H:%M} CT  {e['kind']:<10} {e['company']:<22} {e['text']}"
            for e in events]


def judge_sends(approved: list[dict], injections: list[dict], day0: dt.date, opps: list[dict], notes: dict[str, list[str]],
                events: list[dict], problems: list[str]) -> list[tuple[str, bool, str]]:
    """The send and what came back, on the timeline and in Twenty. `approved`: approvals(); `opps`/`notes`: after the last
    day; `events`: build_timeline(); `problems`: the job's own FAILED lines."""

    by_id = {o["id"]: o for o in opps}
    by_company = {a["company"]: a for a in approved}
    out: list[tuple[str, bool, str]] = [
        ("the sends job ran every tick without a failure line", not problems, "; ".join(problems[:2]) or "no failure line")]
    for a in approved:
        sent = [e for e in events if e["company"] == a["company"] and e["kind"] == "sent"]
        o = by_id.get(a["id"], {})
        injection = next((i for i in injections if i["company"] == a["company"]), None)
        stage, reply_type, note_prefix = AFTER_INJECTION[injection["kind"] if injection else None]
        titles = notes.get(a["id"], [])
        out.append((f"the send to {a['company']} is on the timeline, once",
                    len(sent) == 1 and any(t.startswith("Sent:") for t in titles),
                    f"day {sent[0]['day']} {sent[0]['at'].astimezone(CENTRAL):%H:%M} CT, {len(sent)} message(s)"
                    if sent else "no message in Mailpit"))
        if injection is None:
            out.append((f"nothing came back for {a['company']}: still Sent, Reply type None",
                        o.get("stage") == stage and o.get("reply_type") == reply_type and not any(e["company"] == a["company"] and e["kind"] != "sent" for e in events),
                        f"stage {o.get('stage')}, Reply type {o.get('reply_type') or 'none'}"))
            continue
        kind = injection["kind"].replace("_", "-")
        came = [e for e in events if e["company"] == a["company"] and e["kind"] == kind]
        on_day = bool(sent and came) and came[0]["day"] - sent[0]["day"] == injection["after_send_days"]
        out.append((f"the {kind} from {a['company']} is on the timeline, {injection['after_send_days']} day(s) after the send",
                    on_day, f"day {came[0]['day']}" if came else "not in Mailpit"))
        ok = (o.get("stage") == stage and (reply_type is None or o.get("reply_type") == reply_type)
              and any(t.startswith(note_prefix) for t in titles))
        out.append((f"Twenty shows it: {a['company']} is {stage}"
                    + (f", Reply type {reply_type}" if reply_type else "") + f", with a '{note_prefix}' note", ok,
                    f"stage {o.get('stage')}, Reply type {o.get('reply_type') or 'none'}, notes {[t for t in titles if t.startswith(note_prefix)][:1]}"))
    unsent = [i["company"] for i in injections if i["company"] not in by_company]
    if unsent:
        out.append(("every scripted reply belongs to a company that was approved and sent to", False,
                    f"{', '.join(unsent)} not approved: its reply was never delivered"))
    return out


# --- injections (after the first send) -------------------------------------------------------------------------


def injection_message(injection: dict, to_address: str, original_subject: str, at: dt.datetime) -> email.message.EmailMessage:
    """One reply, auto-reply or bounce from fixtures/injections.json, dated `at` (the demo's day)."""

    message = email.message.EmailMessage()
    message["From"] = email.utils.formataddr((injection["from_name"], injection["from_address"]))
    message["To"] = to_address
    message["Subject"] = injection["subject_prefix"] + original_subject
    message["Date"] = email.utils.format_datetime(at)
    message["Message-ID"] = email.utils.make_msgid(domain=injection["from_address"].rsplit("@", 1)[-1])
    if injection["kind"] == "auto_reply":
        message["Auto-Submitted"] = "auto-replied"
    message.set_content(injection["body"])
    return message


def inject(message: email.message.EmailMessage, smtp: tuple[str, int] = MAILPIT_SMTP) -> None:
    with smtplib.SMTP(*smtp, timeout=30) as server:
        server.send_message(message)


def twenty_all(fetch: Callable[[str], dict], plural: str, query: str = "", limit: int = 200) -> list[dict]:
    """Every record of `plural`: `fetch(path)` returns one REST response, and a page that says `hasNextPage` is followed from
    its `endCursor` (the way crm-ops's nightly reads Twenty). One page of `limit` is all a single GET returns."""

    rows: list[dict] = []
    after = None
    while True:
        page = fetch(f"{plural}?limit={limit}{query}" + (f"&starting_after={urllib.parse.quote(after)}" if after else ""))
        rows += page["data"][plural]
        info = page.get("pageInfo") or {}
        if not info.get("hasNextPage") or not info.get("endCursor") or info["endCursor"] == after:
            return rows
        after = info["endCursor"]


# --- the run -------------------------------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


class Runner:
    def __init__(self, world: Path, leadpipe_dir: Path, out: Path, docker_context: str | None = None,
                 run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
                 crm_ops_dir: Path | None = None, vps: Vps | None = None, state_dir: Path | None = None,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen, now: Callable[[], dt.datetime] | None = None,
                 fetch: obs.Fetch = obs.http, steps: tuple[str, ...] | None = None) -> None:
        self.world, self.leadpipe_dir, self.docker_context, self._run = world.resolve(), leadpipe_dir.resolve(), docker_context, run
        self.crm_ops_dir = crm_ops_dir.resolve() if crm_ops_dir else None
        for label, path in (("--crm-ops-dir", crm_ops_dir), ("--leadpipe-dir", leadpipe_dir)):
            if path and (live := live_checkout(path)):  # the Mac's production jobs run from these, as reset.sh also refuses
                raise ValueError(f"{label} {path} is the live checkout {live}: use a worktree or a clone")
        self.vps = vps.check() if vps else None  # refuses a host that is production's before any command is built
        self.state_dir = state_dir.expanduser().resolve() if state_dir else None
        self._popen, self._now = popen, now or (lambda: dt.datetime.now(UTC))
        self.intel: subprocess.Popen | None = None
        self.tunnel: Tunnel | None = None
        self.scenario = json.loads((self.world / "scenario.json").read_text(encoding="utf-8"))
        stamp = self._now().strftime("%Y%m%dT%H%M%SZ")
        self.out = out.resolve() / stamp  # absolute: the nightly and sends run with the crm-ops checkout as their cwd
        self.report = Report(started=stamp, world=str(self.world))
        # staging/.env belongs to the local stack; a VPS run never reads the host's secrets (they stay in its env files)
        env_file = STAGING / ".env"
        self.secrets = read_env_file(env_file) if env_file.exists() or not self.vps else {}
        self.remote_tmp = f"/tmp/gtm-demo-{stamp}"
        self.intel_port = LOCAL_PORTS["intel"][0] if self.vps else INTEL_PORT
        self.smtp = ("127.0.0.1", LOCAL_PORTS["smtp"][0]) if self.vps else MAILPIT_SMTP
        self.mailpit = f"http://127.0.0.1:{LOCAL_PORTS['mailpit'][0] if self.vps else 8025}"
        self.mail_cache: dict[str, dict] = {}
        self.scratch = False  # set once this run has made its folder on the host
        self.day0 = dt.date.fromisoformat(self.scenario["day0"])
        self.steps = tuple(steps) if steps else STEPS
        if bad := [name for name in self.steps if name not in STEPS]:
            raise ValueError(f"unknown step(s) {', '.join(bad)}; the steps are {', '.join(STEPS)}")
        # The staging observability stack (COV-87): the Pushgateway the runner pushes to, Prometheus and Grafana it asks.
        def port(name: str, local: int) -> int:
            return LOCAL_PORTS[name][0] if self.vps else local

        self.obs = obs.Observer(fetch, f"http://127.0.0.1:{port('push', 9191)}")
        self.stack = obs.Stack(fetch, f"http://127.0.0.1:{port('prom', 9190)}", f"http://127.0.0.1:{port('grafana', 3110)}")
        self.approved_count: int | None = None  # how many sends the sends step approved
        self.sends_day: int | None = None

    # helpers

    def sh(self, args: list[str], env: dict[str, str] | None = None, cwd: Path | None = None,
           timeout: int = 900, log: bool = True, input: str | None = None) -> subprocess.CompletedProcess:
        if log:
            self.report.log.append("$ " + " ".join(shlex.quote(a) for a in args))
        kwargs = {"input": input} if input is not None else {}
        p = self._run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, **kwargs)
        if log:
            tail = (p.stdout + p.stderr).strip().splitlines()[-6:]
            self.report.log.extend("  " + line for line in tail)
        return p

    def remote(self, command: str, timeout: int = 900, log: bool = True, input: str | None = None) -> subprocess.CompletedProcess:
        """A shell command on the staging host. Never carries a secret: env files are sourced there."""

        assert self.vps
        return self.sh(self.vps.ssh_args(command), env=base_env(), timeout=timeout, log=log, input=input)

    def leadpipe_env(self) -> dict[str, str]:
        env = base_env()
        password = self.secrets["GTM_STAGING_LEADPIPE_DB_PASSWORD"]
        env.update(
            PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1", LEADPIPE_FUNNEL_MAX_AGE_DAYS=FUNNEL_MAX_AGE_DAYS,
            LEADPIPE_DATABASE_URL=f"postgresql+psycopg://leadpipe_staging:{password}@{LEADPIPE_DB_HOST}/{LEADPIPE_DB_NAME}",
            LEADPIPE_REGISTRY_DIR=str(self.world / "registry"),
        )
        return env

    def leadpipe(self, *args: str, timeout: int = 900) -> subprocess.CompletedProcess:
        if self.vps:  # the host's own install and env file; the funnel's age cut-off is lifted for the demo database
            return self.remote(self.vps.leadpipe_cli(list(args), {"LEADPIPE_FUNNEL_MAX_AGE_DAYS": FUNNEL_MAX_AGE_DAYS}),
                               timeout=timeout)
        return self.sh([str(self.leadpipe_dir / ".venv/bin/python"), "-m", "leadpipe", *args],
                       env=self.leadpipe_env(), cwd=self.leadpipe_dir, timeout=timeout)

    def sql(self, query: str) -> list[dict]:
        """Rows as dicts, through json_agg: a tab or newline in a title cannot shift a column."""

        wrapped = f"select coalesce(json_agg(t), '[]') from ({query}) t"
        if self.vps:
            p = self.remote(f"docker exec {shlex.quote(self.vps.db_container)} psql -U leadpipe_staging -d {LEADPIPE_DB_NAME} "
                            f"-At -c {shlex.quote(wrapped)}", log=False)
        else:
            docker = ["docker", *(["--context", self.docker_context] if self.docker_context else [])]
            p = self.sh([*docker, "exec", "gtm-staging-leadpipe-db", "psql", "-U", "leadpipe_staging", "-d", LEADPIPE_DB_NAME,
                         "-At", "-c", wrapped])
        if p.returncode:
            raise RuntimeError(f"psql failed: {p.stderr.strip()[-200:]}")
        return json.loads(p.stdout)

    def record(self, step: str, judged: list[tuple[str, bool | None, str]], seconds: float) -> None:
        for name, ok, detail in judged:
            self.report.add(step, name, ok, detail, seconds)

    # steps

    def step_reset(self) -> bool:
        started = time.monotonic()
        if self.vps:
            return self.reset_vps(started)
        env = dict(base_env(), GTM_WORLD_DIR=str(self.world), GTM_LEADPIPE_DIR=str(self.leadpipe_dir), GTM_REQUIRE_BASELINE="1")
        if self.crm_ops_dir:  # reset.sh's guard refuses a live checkout, and the run stops at a failed reset
            env["GTM_CRM_OPS_DIR"] = str(self.crm_ops_dir)
        if self.state_dir:  # where bootstrap.sh wrote the Twenty baseline, when not in this checkout's .state
            env["GTM_STATE_DIR"] = str(self.state_dir)
        if self.docker_context:
            env["GTM_DOCKER_CONTEXT"] = self.docker_context
        p = self.sh(["bash", str(STAGING / "bin/reset.sh")], env=env)
        self.report.add("reset", "the stack is back at its bootstrapped state", p.returncode == 0,
                        "reset.sh exit 0" if p.returncode == 0 else p.stderr.strip()[-200:], time.monotonic() - started)
        if p.returncode == 0:
            self.obs.clear()  # a new run starts with an empty dashboard
        return p.returncode == 0

    # --- the VPS staging host ---

    def host_ready(self) -> str | None:
        """None when the VPS staging stack can take a run, else why not. Staging is started with standup.sh (COV-25),
        never systemctl; nothing of production's is read or asked."""

        assert self.vps
        why = quiet_window(self._now())
        if why:
            return f"a run now would overlap {why}; staging is stopped then (docs/vps-staging.md)"
        if self.remote("true", log=False).returncode:
            return f"ssh {self.vps.ssh} does not answer"
        read = self.remote(self.vps.env_command(), log=False)
        try:
            problems = env_problems(json.loads(read.stdout), self.vps.intel_port) if read.returncode == 0 else ["the env files could not be read"]
        except ValueError:
            problems = ["the env files could not be read"]
        if problems:
            return "the host's env files do not point at staging, so nothing was run: " + "; ".join(problems)
        manifest = self.remote(f"cat {shlex.quote(self.vps.world)}/manifest.json", log=False)
        try:
            theirs = json.loads(manifest.stdout)["world_sha256"]
        except (ValueError, KeyError):
            return f"{self.vps.world}/manifest.json is not on the host: copy the repo and the world there (docs/vps-staging.md, step 1)"
        mine = json.loads((self.world / "manifest.json").read_text(encoding="utf-8"))["world_sha256"]
        if theirs != mine:
            return f"the host's world ({theirs[:12]}) is not this one ({mine[:12]}): regenerate and copy it (docs/vps-staging.md, step 1)"
        up = self.remote("docker ps --filter name=gtm-staging- --format '{{.Names}}'; "
                         f"systemctl is-active {shlex.quote(self.vps.leadpipe_unit)}", log=False).stdout.split()
        containers = [n for n in up if n.startswith("gtm-staging-")]
        if len(containers) < STAGING_CONTAINERS or "active" not in up:
            started = self.remote(f"{shlex.quote(self.vps.repo)}/staging/vps/standup.sh start", timeout=900)
            if started.returncode:
                return f"staging is down ({len(containers)} containers) and standup.sh start refused: {started.stderr.strip()[-200:]}"
        if self.remote(f"test -f {shlex.quote(self.vps.baseline)}", log=False).returncode:
            return f"no Twenty baseline at {self.vps.baseline} on the host (standup.sh finish writes it)"
        self.tunnel = Tunnel(self.vps.ssh, popen=self._popen)
        return self.tunnel.start()

    def intel_ready(self, wait: float = 90) -> bool:
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            status, _ = self.api_once("GET", "/api/research/0")
            if status:
                return True
            time.sleep(1)
        return False

    def reset_vps(self, started: float) -> bool:
        assert self.vps
        why = self.host_ready()
        self.report.add("reset", "the VPS staging stack is ready for a run", why is None,
                        why or f"quiet window clear, world matches, {STAGING_CONTAINERS} containers and {self.vps.leadpipe_unit} up, tunnel open",
                        time.monotonic() - started)
        if why:
            return False
        self.obs.clear()  # a new run starts with an empty dashboard (the group is deleted; the series end)
        p = self.remote(self.vps.reset_command(), timeout=1800)
        ok = p.returncode == 0
        if ok:  # the staging API held connections to the database reset.sh dropped: a fresh process, then wait for it
            self.remote(f"systemctl restart {shlex.quote(self.vps.leadpipe_unit)}", log=False)
            ok = self.intel_ready()
        self.report.add("reset", "the stack is back at its bootstrapped state", ok,
                        "reset.sh exit 0, the staging LeadPipe API restarted and answering" if ok
                        else (p.stderr.strip()[-200:] or "the staging LeadPipe API did not answer after the reset"),
                        time.monotonic() - started)
        if not ok:
            return False
        schema = self.remote(self.vps.schema_command(), timeout=600)  # the baseline may predate fields the deployed handoff writes
        self.report.add("reset", "Twenty's schema is current with the deployed sync root", schema.returncode == 0,
                        (schema.stdout.strip().splitlines() or ["setup_schema exit 0"])[-1][:160] if schema.returncode == 0
                        else (schema.stderr or schema.stdout).strip()[-200:], time.monotonic() - started)
        return schema.returncode == 0

    def step_board(self) -> bool:
        started = time.monotonic()
        result = check_board(self.world, f"http://127.0.0.1:{LOCAL_PORTS['board'][0]}" if self.vps else None)
        self.report.add("board", "the demo board serves the world byte for byte", result.ok,
                        f"{result.fetched} pages, {result.feed_items} feed items, {result.postings} JSON-LD postings"
                        + (f"; {result.problems[:3]}" if result.problems else ""), time.monotonic() - started)
        return result.ok

    def step_collect(self) -> bool:
        started = time.monotonic()
        boards = [b["key"] for b in self.scenario["boards"]]
        ran = [self.leadpipe("run", "--source", source).returncode == 0 for source in boards]
        rows = self.sql("select title, coalesce(company, '') as company, coalesce(company_domain, '') as company_domain "
                        "from canonical_postings")
        self.record("collect", [(f"all {len(boards)} boards run", all(ran),
                                 f"{sum(ran)} of {len(boards)} succeeded")]
                    + judge_collection(self.scenario, rows), time.monotonic() - started)
        return all(ran)

    def funnel_rows(self) -> list[dict]:
        return self.sql(
            "select c.title, coalesce(c.company, '') as company, coalesce(org.name, '') as org, o.status, "
            "coalesce(o.bucket, '') as bucket, "
            "array_to_string(o.failed_gates, ',') as failed_gates, coalesce(a.bucket, '') as llm_bucket, "
            "coalesce(a.error, '') as llm_error "
            "from opportunities o join canonical_postings c on c.canonical_id = o.canonical_id "
            "left join organizations org on org.org_id = o.org_id "
            # the final model verdict: tier 2 where the triage sent it deeper, else tier 1
            "left join lateral (select bucket, error from opportunity_assessments x where x.opportunity_id = "
            "o.opportunity_id and x.assessor = 'llm' and x.is_current order by x.tier desc limit 1) a on true")

    def step_funnel(self) -> bool:
        started = time.monotonic()
        ok = all(self.leadpipe("funnel", step).returncode == 0 for step in ("backfill", "gates"))
        rows = self.funnel_rows()
        canonical = int(self.sql("select count(*) as n from canonical_postings")[0]["n"])
        self.record("funnel", [("backfill and gates run", ok, ""),
                               ("every canonical posting is an opportunity", len(rows) == canonical,
                                f"{len(rows)} opportunities for {canonical} postings")]
                    + judge_funnel(self.scenario, rows), time.monotonic() - started)
        return ok

    def record_fixtures(self, tier: str) -> subprocess.CompletedProcess:
        """LeadPipe's recorder for one tier, into a folder `leadpipe classify --fixture` can read: here, or on the host."""

        skip = ["--skip-gates"] if tier == "2" else []
        if not self.vps:
            fixtures = self.out / f"funnel-fixtures-tier{tier}"
            fixtures.mkdir(parents=True, exist_ok=True)
            return self.sh([str(self.leadpipe_dir / ".venv/bin/python"), "scripts/record_funnel_fixtures.py",
                            "--out", str(fixtures), *skip], env=self.leadpipe_env(), cwd=self.leadpipe_dir)
        # The staging install ships no scripts/: copy the recorder from the LeadPipe worktree next to a `src` link to the
        # install's own, which is where the script looks for the package.
        tmp = shlex.quote(self.remote_tmp)
        self.scratch = True
        made = self.remote(f"mkdir -p {tmp}/scripts && ln -sfn {shlex.quote(self.vps.leadpipe_app)}/src {tmp}/src", log=False)
        if made.returncode:
            return made
        copied = self.sh(["scp", "-q", "-o", "BatchMode=yes", str(self.leadpipe_dir / "scripts/record_funnel_fixtures.py"),
                          f"{self.vps.ssh}:{self.remote_tmp}/scripts/"], env=base_env())
        if copied.returncode:
            return copied
        out = f"{self.remote_tmp}/funnel-fixtures-tier{tier}"
        return self.remote(self.vps.python([f"{self.remote_tmp}/scripts/record_funnel_fixtures.py", "--out", out, *skip],
                                           {"LEADPIPE_FUNNEL_MAX_AGE_DAYS": FUNNEL_MAX_AGE_DAYS}, pythonpath=f"{self.remote_tmp}/src"))

    def fixture_dir(self, tier: str) -> str:
        return (f"{self.remote_tmp}/funnel-fixtures-tier{tier}" if self.vps else str(self.out / f"funnel-fixtures-tier{tier}"))

    def step_classify(self) -> bool:
        started = time.monotonic()
        # Tier 2's prompts exist only once tier 1 has run, so each tier is recorded right before it is replayed.
        recorded, errors, ran_ok = [], [], True
        for tier in ("1", "2"):
            record = self.record_fixtures(tier)
            recorded.append((record.returncode == 0, (record.stdout.strip().splitlines() or [""])[-1]))
            evidence = f"{self.remote_tmp}/classify-evidence" if self.vps else str(self.out / "classify-evidence")
            ran = self.leadpipe("classify", "--tier", tier, "--fixture", self.fixture_dir(tier), "--evidence-dir", evidence)
            ran_ok = ran_ok and ran.returncode == 0
            errors += [line.strip() for line in (ran.stdout + ran.stderr).splitlines() if line.strip().startswith("error:")]
        self.record("classify", [("fixtures are recorded from the real prompts, with no model call",
                                  all(ok for ok, _ in recorded), " / ".join(line for _, line in recorded)),
                                 ("classify runs for tiers 1 and 2", ran_ok, "")]
                    + judge_classification(self.scenario, self.funnel_rows(), errors), time.monotonic() - started)
        return ran_ok

    # --- LeadPipe's API (the review, research and handoff steps talk to it) ---

    def intel_start(self) -> str | None:
        """LeadPipe's API against the staging database. None when it is up, else why not, with what it printed.

        Local: the runner starts it on 127.0.0.1:INTEL_PORT and keeps its output in the run folder (`leadpipe-api.log`).
        VPS: it is the host's own `leadpipe-staging-intel` unit, reached through the tunnel; its journal is the output."""

        if self.vps:
            if self.intel_ready(wait=10):
                return None
            journal = self.remote(f"journalctl -u {shlex.quote(self.vps.leadpipe_unit)} -n 15 --no-pager", log=False).stdout
            return f"LeadPipe's staging API did not answer: {' | '.join(journal.strip().splitlines()[-4:])[-400:] or 'no journal'}"
        if self.intel:
            return None
        python = self.leadpipe_dir / ".venv/bin/python"
        if self.sh([str(python), "-c", "import fastapi, uvicorn"], env=base_env(), cwd=self.leadpipe_dir).returncode:
            return f"fastapi and uvicorn are not installed in {python.parent.parent} (pip install -r requirements-intel.txt there)"
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", INTEL_PORT)) == 0:
                return f"something already listens on 127.0.0.1:{INTEL_PORT}; stop it, the demo starts its own API"
        env = dict(self.leadpipe_env(), PYTHONPATH="src:.", LEADPIPE_INTEL_BASE_PATH="")
        self.report.log.append(f"$ {python.name} -m uvicorn intel.api.main:app --port {INTEL_PORT}  (LeadPipe API, staging database)")
        log_path = self.out / "leadpipe-api.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("w", encoding="utf-8") as log_file:  # the child keeps its own descriptor once started
            self.intel = self._popen([str(python), "-m", "uvicorn", "intel.api.main:app", "--host", "127.0.0.1",
                                      "--port", str(INTEL_PORT), "--log-level", "warning"], cwd=self.leadpipe_dir,
                                     env=env, stdout=log_file, stderr=subprocess.STDOUT)
        for _ in range(60):
            if self.intel.poll() is not None:
                break
            status, _ = self.api("GET", "/api/research/0")
            if status:
                return None
            time.sleep(0.5)
        exited = self.intel.poll()
        self.intel_stop()
        output = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        return ("LeadPipe's API " + (f"exited with {exited}" if exited is not None else "did not come up in 30 s")
                + f"; its output is in {log_path}: " + (" | ".join(output[-4:])[-400:] or "empty"))

    def intel_stop(self) -> None:
        if self.intel:
            self.intel.terminate()
            try:
                self.intel.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.intel.kill()
            self.intel = None

    def api(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:
        """(status, JSON) from LeadPipe's API; status 0 when nothing answers. The API commits a request's transaction
        after the response has gone out (FastAPI's yield dependencies), so a call that names the row the previous call
        made can meet a 404 for a moment: a POST is retried for up to two seconds on a 404."""

        for attempt in range(10):
            status, answer = self.api_once(method, path, body)
            if status != 404 or method == "GET" or attempt == 9:
                return status, answer
            time.sleep(0.2)
        return status, answer

    def api_once(self, method: str, path: str, body: dict | None = None) -> tuple[int, object]:

        request = urllib.request.Request(f"http://127.0.0.1:{self.intel_port}{path}", method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"content-type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read())
            except ValueError:
                return error.code, None
        except OSError:
            return 0, None

    def step_review(self) -> bool:
        started = time.monotonic()
        why = self.intel_start()
        if why:
            self.report.add("review", "LeadPipe's API is running against leadpipe_staging", False, why)
            return False
        planned = json.loads((self.world / "fixtures/reviews.json").read_text(encoding="utf-8"))
        keys = uids_of(self.scenario)
        opportunity = {uid(r["title"], r["company"]): r["opportunity_id"] for r in self.sql(
            "select c.title, coalesce(c.company, '') as company, o.opportunity_id from opportunities o "
            "join canonical_postings c on c.canonical_id = o.canonical_id")}
        refused = []
        for item in planned:
            status, answer = self.api("POST", f"/api/opportunities/{opportunity[keys[item['posting']]]}/reviews", item["review"])
            if status != 201:
                refused.append(f"{item['posting']}: {status} {answer}")
        rows = self.sql("select c.title, coalesce(c.company, '') as company, r.reviewer, r.verdict, "
                        "r.corrected_bucket, r.is_gold from opportunity_reviews r "
                        "join opportunities o on o.opportunity_id = r.opportunity_id "
                        "join canonical_postings c on c.canonical_id = o.canonical_id")
        self.record("review", [("every scripted review is accepted by the review API", bool(planned) and not refused,
                                f"{len(planned) - len(refused)} of {len(planned)} posted" + (f"; {refused[0]}" if refused else ""))]
                    + judge_reviews(self.scenario, planned, rows), time.monotonic() - started)
        return not refused

    def researched_keys(self) -> list[str]:
        return [p["key"] for p in self.scenario["postings"] if (self.world / "fixtures/research" / f"{p['key']}.json").exists()]

    def step_research(self) -> bool:
        started = time.monotonic()
        if (why := self.intel_start()):
            self.report.add("research", "LeadPipe's API is running against leadpipe_staging", False, why)
            return False
        keys_map = uids_of(self.scenario)
        canonical = {uid(r["title"], r["company"]): r["canonical_id"] for r in self.sql(
            "select title, coalesce(company, '') as company, canonical_id from canonical_postings")}
        keys, recommended, failures = self.researched_keys(), {}, []
        for key in keys:
            fixture = self.world / "fixtures/research" / f"{key}.json"
            recommended[key] = json.loads(fixture.read_text(encoding="utf-8"))["recommendation"]
            if keys_map[key] not in canonical:
                failures.append(f"{key}: not collected")
                continue
            status, promoted = self.api("POST", f"/api/postings/{canonical[keys_map[key]]}/promote", {})
            engagement = (promoted or {}).get("engagement", {}).get("engagement_id") if status == 201 else None
            if engagement is None:
                failures.append(f"{key}: promote {status}")
                continue
            status, started_run = self.api("POST", f"/api/engagements/{engagement}/research", {"provider": "dry_run"})
            research_id = (started_run or {}).get("research", {}).get("research_id") if status == 201 else None
            if research_id is None:
                failures.append(f"{key}: start {status}")
                continue
            where = f"{self.vps.world}/fixtures/research/{key}.json" if self.vps else str(fixture)  # the host's copy of the same world
            submitted = self.leadpipe("research", "submit", str(research_id), "--file", where, "--by", "claude")
            status, _ = self.api("POST", f"/api/research/{research_id}/accept", {"use_summary": True})
            if submitted.returncode or status != 200:
                failures.append(f"{key}: submit exit {submitted.returncode}, accept {status}")
        rows = self.sql(
            "select e.title, coalesce(c.company, e.company_name, '') as company, e.stage_key, e.status, "
            "r.research_id is not null as accepted, "
            "coalesce(r.result->>'recommendation', '') as recommendation from engagements e "
            "left join canonical_postings c on c.canonical_id = e.canonical_id "
            "left join lateral (select * from engagement_research x where x.engagement_id = e.engagement_id "
            "and x.accepted_at is not null order by x.research_id desc limit 1) r on true")
        self.record("research", [("each posting is promoted, researched by a fixture through the real validator, and accepted",
                                  not failures and bool(keys), f"{len(keys) - len(failures)} of {len(keys)}"
                                  + (f"; {failures[0]}" if failures else ""))]
                    + judge_research(self.scenario, keys, recommended, rows), time.monotonic() - started)
        return not failures

    def twenty(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        """(status, JSON) from the staging Twenty's REST API. On the VPS the call is made on the host with the sync root's
        env file, so the key never reaches this machine; locally it is the key in staging/.env. A 429 is waited out."""

        for attempt in range(6):
            if self.vps:
                p = self.remote(self.vps.twenty_curl(method, path, body), log=False,
                                input=json.dumps(body) if body is not None else None)
                text, _, code = p.stdout.rpartition("\n")
                status = int(code.strip() or 0) if code.strip().isdigit() else 0
            else:
                request = urllib.request.Request(
                    f"{TWENTY_URL}/rest/{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                    headers={"Authorization": f"Bearer {self.secrets['GTM_STAGING_TWENTY_API_KEY']}",
                             "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(request, timeout=30) as response:
                        status, text = response.status, response.read().decode()
                except urllib.error.HTTPError as error:
                    status, text = error.code, error.read().decode()
            if status == 429:
                time.sleep(5 * (attempt + 1))
                continue
            try:
                return status, json.loads(text) if text.strip() else {}
            except ValueError:
                return status, {}
        return 429, {}

    def twenty_rows(self, kind: str, query: str = "") -> list[dict]:
        """Every record of a kind, page after page: Twenty's REST API caps a page at 200 and says where the next starts."""

        def fetch(path: str) -> dict:
            status, answer = self.twenty("GET", path)
            if status != 200:
                raise RuntimeError(f"Twenty GET {path.split('?')[0]}: HTTP {status}")
            return answer

        return twenty_all(fetch, kind, query)

    def step_handoff(self) -> bool:
        started = time.monotonic()
        if self.vps:  # the host's own sync root: the deployed code, the sync env file, the host's sync state
            ran = self.remote(f"{shlex.quote(self.vps.sync_root)}/sync/handoff", timeout=900)
        else:
            if not self.crm_ops_dir:
                self.report.add("handoff", "handoff: not run", None, "pass --crm-ops-dir (a crm-ops worktree)")
                return True
            if not self.secrets.get("GTM_STAGING_TWENTY_API_KEY"):
                self.report.add("handoff", "handoff: not run", None, "GTM_STAGING_TWENTY_API_KEY is not set in staging/.env")
                return True
            env = dict(base_env(), PYTHONPATH=str(self.crm_ops_dir), PYTHONDONTWRITEBYTECODE="1",
                       TWENTY_API_URL=TWENTY_URL, TWENTY_API_KEY=self.secrets["GTM_STAGING_TWENTY_API_KEY"],
                       LEADPIPE_API_URL=f"http://127.0.0.1:{INTEL_PORT}", LEADPIPE_UI_URL=f"http://127.0.0.1:{INTEL_PORT}",
                       TWENTY_SYNC_STATE=str(self.out / "twenty-sync-state.json"))
            # LeadPipe's venv has httpx, which the handoff needs; crm-ops's code is on PYTHONPATH.
            ran = self.sh([str(self.leadpipe_dir / ".venv/bin/python"), "-m", "sync.leadpipe_to_twenty"], env=env, cwd=self.crm_ops_dir)
        keys = self.researched_keys()
        opportunities = [{"name": o["name"], "stage": o["stage"]} for o in self.twenty_rows("opportunities")]
        companies = [{"name": c["name"], "domain": ((c.get("domainName") or {}).get("primaryLinkUrl") or "")
                      .removeprefix("https://").removeprefix("http://").removeprefix("www.").rstrip("/")}
                     for c in self.twenty_rows("companies")]
        self.record("handoff", [("the handoff runs against the staging Twenty", ran.returncode == 0,
                                 (ran.stdout.strip().splitlines() or [""])[-1])]
                    + judge_handoff(self.scenario, keys, opportunities, companies), time.monotonic() - started)
        return ran.returncode == 0

    # --- crm-ops's nightly and sends job, on the host's staging stack (COV-65) ---

    def crm_ready(self, step: str) -> str | None:
        """Why the crm-ops steps cannot run, or None. They reach LeadPipe, Twenty and the mail host over ssh."""

        if not self.vps:
            return ("the nightly and the sends job reach LeadPipe, Twenty and the mail host over ssh; the local stack has no "
                    "ssh host: run with --vps (the VPS staging stack, COV-25)")
        if not self.crm_ops_dir:
            return "pass --crm-ops-dir (a crm-ops checkout at origin/main; never the live ~/covalent-dev/crm-ops)"
        if (live := live_checkout(self.crm_ops_dir)):
            return f"--crm-ops-dir is the live checkout {live}"
        if not (self.crm_ops_dir / "nightly" / f"{step}.py").is_file():
            return f"{self.crm_ops_dir}/nightly/{step}.py does not exist"
        return None

    def window_closed(self, step: str, minutes: int) -> bool:
        """A run's steps are long: before the nightly and the sends, look at the clock again. True (and a failed checkpoint)
        when `minutes` from now would reach one of production's windows on the host."""

        why = quiet_window(self._now(), dt.timedelta(minutes=minutes))
        if why:
            self.report.add(step, f"the {step} step starts clear of production's windows", False,
                            f"it would overlap {why}; staging is stopped then (docs/vps-staging.md)")
        return bool(why)

    def crm_env(self, now: dt.datetime) -> dict[str, str]:
        """The staging profile (nightly/profiles.py) for the host, the fixtures and the demo clock. Staging takes no value
        from production's defaults, and the profile's guard refuses any that is production's."""

        assert self.vps
        root = self.out / "crm-ops-staging"
        v = self.vps
        return dict(base_env(), PYTHONDONTWRITEBYTECODE="1", CRM_OPS_PROFILE="staging", CRM_OPS_STAGING_ROOT=str(root),
                    CRM_OPS_STAGING_SSH_HOST=v.ssh, CRM_OPS_STAGING_LEADPIPE_ROOT=v.leadpipe_app,
                    CRM_OPS_STAGING_LEADPIPE_ENV=v.leadpipe_env, CRM_OPS_STAGING_SYNC_ROOT=v.sync_root,
                    CRM_OPS_STAGING_LEADPIPE_URL=f"http://127.0.0.1:{v.intel_port}", CRM_OPS_STAGING_TWENTY_URL=v.twenty_url,
                    CRM_OPS_STAGING_NIGHTLY_TOML=str(root / "nightly.toml"), CRM_OPS_STAGING_SENDS_TOML=str(root / "sends.toml"),
                    CRM_OPS_STAGING_MX_FIXTURES=str(root / "mx.json"),
                    CRM_OPS_STAGING_SMTP=f"127.0.0.1:{LOCAL_PORTS['smtp'][0]}", CRM_OPS_STAGING_MAILPIT_URL=self.mailpit,
                    CRM_OPS_FIXTURES=str(self.out / "crm-ops-fixtures"), CRM_OPS_NOW=now.astimezone(CENTRAL).isoformat())

    def write_crm_config(self) -> None:
        """The two config files the staging profile reads, as copies of crm-ops's own (the guard refuses production's
        file itself), with the nightly set to give every handed-off opportunity its contact in one night."""

        assert self.crm_ops_dir
        root = self.out / "crm-ops-staging"
        root.mkdir(parents=True, exist_ok=True)
        (self.out / "crm-ops-fixtures").mkdir(exist_ok=True)
        nightly = (self.crm_ops_dir / "nightly/nightly.toml").read_text(encoding="utf-8")
        (root / "nightly.toml").write_text(override_toml(nightly, NIGHTLY_OVERRIDES), encoding="utf-8")
        sends = (self.crm_ops_dir / "nightly/sends.toml").read_text(encoding="utf-8")
        (root / "sends.toml").write_text(override_toml(sends, SENDS_OVERRIDES), encoding="utf-8")
        domains = {c["domain"]: "valid" for c in self.scenario["companies"]}
        (root / "mx.json").write_text(json.dumps(domains, indent=1), encoding="utf-8")  # the contact step's mail-server check

    def note_titles(self, opps: list[dict]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {o["id"]: [] for o in opps}
        for start in range(0, len(opps), 40):
            chunk = ",".join(f'"{o["id"]}"' for o in opps[start:start + 40])
            for target in self.twenty_rows("noteTargets", f"&depth=1&filter=targetOpportunityId[in]:[{chunk}]"):
                if target.get("note") and target.get("targetOpportunityId") in found:
                    found[target["targetOpportunityId"]].append(target["note"].get("title") or "")
        return found

    def opportunities(self) -> list[dict]:
        return [opportunity_view(r) for r in self.twenty_rows("opportunities", "&depth=1")]

    def step_nightly(self) -> bool:
        started = time.monotonic()
        why = self.crm_ready("nightly")
        if why:
            self.report.add("nightly", "nightly: not run", None, why)
            return True
        if self.window_closed("nightly", 30):
            return False
        self.write_crm_config()
        before = self.opportunities()
        staged = stage_agent_fixtures(self.world, self.scenario, before, self.out / "crm-ops-fixtures")
        report, code, runs, failure = [], 0, 0, ""
        for run in range(NIGHTLY_RUNS):
            if run:
                time.sleep(NIGHTLY_PAUSE)
            now = demo_clock(self.day0, run, 45)  # launchd's 00:45 Central, then each hour after it, on the scenario's day 0
            p = self.sh([sys.executable, "nightly/nightly.py"], env=self.crm_env(dt.datetime.fromisoformat(now)),
                        cwd=self.crm_ops_dir, timeout=3600, log=False)
            runs += 1
            report.append(f"== run {run + 1}, CRM_OPS_NOW={now}\n{p.stdout}{p.stderr}")
            self.report.log.append(f"$ nightly/nightly.py  (CRM_OPS_PROFILE=staging, CRM_OPS_NOW={now}, {len(staged)} fixtures staged): exit {p.returncode}")
            self.report.log.extend("  " + line for line in (p.stdout + p.stderr).strip().splitlines()[-3:])
            if p.returncode and not code:
                code, failure = p.returncode, ((p.stderr or p.stdout).strip().splitlines() or [""])[-1][:200]
            if p.returncode or all(o["contact_result"] for o in self.opportunities()):
                break
        (self.out / "nightly-output.txt").write_text("\n".join(report), encoding="utf-8")
        opps = self.opportunities()
        self.record("nightly", judge_nightly(self.scenario, self.researched_keys(), opps, self.note_titles(opps), code,
                                             f"exit 0 in {runs} run(s), {len(staged)} fixtures staged" if code == 0
                                             else f"exit {code} in run {runs}: {failure}"),
                    time.monotonic() - started)
        return code == 0

    def mailpit_get(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.mailpit}/api/v1/{path}", timeout=30) as response:
            return json.loads(response.read())

    def mail_messages(self) -> list[dict]:
        """Every message Mailpit holds, each dated by its own Date header (the demo's calendar, not the real one)."""

        out = []
        for listed in self.mailpit_get("messages?limit=500").get("messages") or []:
            if listed["ID"] not in self.mail_cache:
                self.mail_cache[listed["ID"]] = self.mailpit_get(f"message/{listed['ID']}")
            m = self.mail_cache[listed["ID"]]
            out.append({"id": m["ID"], "from": (m.get("From") or {}).get("Address") or "",
                        "to": ((m.get("To") or [{}])[0]).get("Address") or "", "subject": m.get("Subject") or "",
                        "at": dt.datetime.fromisoformat(str(m["Date"]).replace("Z", "+00:00")).astimezone(UTC),
                        "text": m.get("Text") or ""})
        return sorted(out, key=lambda m: m["at"])

    def deliver_due(self, injections: list[dict], done: set[int], now: dt.datetime, approved: list[dict]) -> list[str]:
        """Put into Mailpit the scripted replies whose day has come, dated on that day, and stage the model's answer to a real
        reply. Returns a line for each, for the run log."""

        mail = self.mail_messages()
        by_address = {a["address"].lower(): a for a in approved}
        sent_at = {}
        for m in mail:
            if m["to"].lower() in by_address:
                sent_at.setdefault(by_address[m["to"].lower()]["company"], m["at"])
        lines = []
        for index, injection, at in due_injections(injections, sent_at, done, now):
            original = next(m for m in mail if m["to"].lower() in by_address and by_address[m["to"].lower()]["company"] == injection["company"])
            inject(injection_message(injection, original["from"], original["subject"], at), self.smtp)
            done.add(index)
            if injection["kind"] == "reply":
                a = by_address[original["to"].lower()]
                fixture = self.out / "crm-ops-fixtures/reply" / f"{at.astimezone(CENTRAL):%Y-%m-%d}-{a['id'][:8]}.json"
                fixture.parent.mkdir(parents=True, exist_ok=True)
                fixture.write_text(json.dumps(reply_fixture(injection, original["subject"])), encoding="utf-8")
            lines.append(f"delivered the {injection['kind']} from {injection['company']} dated {at.astimezone(CENTRAL):%Y-%m-%d %H:%M} CT")
        return lines

    def run_sends(self, tick: Tick, problems: list[str]) -> Tick:
        p = self.sh([sys.executable, "nightly/sends.py"], env=self.crm_env(tick.at), cwd=self.crm_ops_dir, timeout=900, log=False)
        tick.exit_code, tick.output = p.returncode, p.stdout + p.stderr
        if p.returncode:
            problems.append(f"sends exit {p.returncode} at day {day_number(self.day0, tick.at)}: {tick.output.strip()[-120:]}")
        problems += [line.strip()[:160] for line in tick.output.splitlines()
                     if any(word in line for word in ("FAILED", "Run failed", "not drafted", "Traceback"))]
        return tick

    def step_sends(self) -> bool:
        started = time.monotonic()
        why = self.crm_ready("sends")
        if why:
            self.report.add("sends", "sends: not run", None, why)
            return True
        if self.window_closed("sends", 30):
            return False
        mail_port = self.remote(self.vps.mailpit_port_command(), log=False)
        if mail_port.returncode or "127.0.0.1:1025" not in mail_port.stdout:  # the SMTP the sends job talks to is staging's
            self.report.add("sends", "the host's port 1025 is the staging Mailpit", False,
                            "gtm-staging-mailpit does not publish 127.0.0.1:1025: no mail was sent")
            return False
        self.write_crm_config()
        opps = self.opportunities()
        notes = self.note_titles(opps)
        chosen = approvals(self.scenario, self.researched_keys(), opps, notes)
        refused = [a["key"] for a in chosen
                   if self.twenty("PATCH", f"opportunities/{a['id']}", {"stage": "READY"})[0] != 200]
        # The demo emails where the product's calls-first rule would hold a P1 or P2 until a call: the operator's
        # decision is to email these, so they are marked P3 (no call first) as well as Ready. Everything else —
        # the working hours, the slot, the follow-ups — is the sends job's own rule.
        for a in chosen:
            self.twenty("PATCH", f"opportunities/{a['id']}", {"priority": "P3"})
        self.report.add("sends", "Ready is Taxman's approval; the demo ticks it for each clean contract role with a person's email",
                        bool(chosen) and not refused,
                        f"{len(chosen)} approved: {', '.join(a['company'] for a in chosen)}" + (f"; refused {refused}" if refused else ""),
                        time.monotonic() - started)
        if not chosen or refused:
            return False
        self.approved_count = len(chosen)
        injections = json.loads((self.world / "fixtures/injections.json").read_text(encoding="utf-8"))
        clock = Clock(self.day0)
        tick: Tick | None = Tick(clock.start(dt.datetime.fromisoformat(demo_clock(self.day0, 9, 0))),
                                 "the first run after Ready: plans each draft's slot")
        done: set[int] = set()
        problems: list[str] = []
        ticks = 0
        while tick:
            for line in self.deliver_due(injections, done, tick.at, chosen):
                self.report.log.append("  " + line)
            self.run_sends(tick, problems)
            ticks += 1
            self.observe_tick(tick)
            clock.learn(slots_planned(tick.output, tick.at.year))
            self.report.log.append(f"  sends tick {ticks}: day {day_number(self.day0, tick.at)} "
                                   f"{tick.at.astimezone(CENTRAL):%H:%M} CT ({tick.why}): exit {tick.exit_code}"
                                   + (f", {tick.output.strip().splitlines()[-1][:110]}" if tick.output.strip() else ""))
            with (self.out / "sends-output.txt").open("a", encoding="utf-8") as record:
                record.write(f"== day {day_number(self.day0, tick.at)} {tick.at.isoformat()} ({tick.why})\n{tick.output}\n")
            tick = clock.next()
        after = self.opportunities()
        events = build_timeline(self.scenario, self.day0, {a["company"]: a["address"] for a in chosen}, self.mail_messages())
        self.report.timeline = timeline_lines(events)
        judged = [(f"{ticks} sends runs, day 0 to day {clock.days}: at each planned send and once a day", ticks > 1 and not problems,
                   f"{ticks} runs" + (f"; {problems[0]}" if problems else ""))]
        self.record("sends", judged + judge_sends(chosen, injections, self.day0, after, self.note_titles(after), events, problems[:3]),
                    time.monotonic() - started)
        return not problems

    # --- the record (COV-227): the dates, the outcomes and the incidents ------------------------------------------

    def run_sql(self, script: str) -> None:
        """A SQL script with `ON_ERROR_STOP`, into the staging database the pipeline just wrote.

        Not `sql()`: that wraps a query in json_agg to get rows back, and this is a script of statements.
        The transaction is psql's own: a script is one transaction, so a bad statement leaves nothing half-done."""

        if self.vps:
            command = (f"docker exec -i {shlex.quote(self.vps.db_container)} psql -U leadpipe_staging "
                       f"-d {LEADPIPE_DB_NAME} -v ON_ERROR_STOP=1 -q -f -")
            p = self.remote(command, input=script, log=False)
        else:
            docker = ["docker", *(["--context", self.docker_context] if self.docker_context else [])]
            p = self.sh([*docker, "exec", "-i", "gtm-staging-leadpipe-db", "psql", "-U", "leadpipe_staging",
                         "-d", LEADPIPE_DB_NAME, "-v", "ON_ERROR_STOP=1", "-q", "-f", "-"], input=script)
        if p.returncode:
            raise RuntimeError(f"psql failed: {(p.stderr or p.stdout).strip()[-300:]}")

    def step_record(self) -> bool:
        """Put the world's record into the database: forty five days of dates, and what came back.

        The pipeline has just produced this record in an afternoon. This step dates it where the world says it
        happened, replaces the day's own run rows with the forty five days of runs, and writes the outcome layer
        the pipeline keeps in Twenty rather than in LeadPipe (replies, auto-replies, bounces, the calls booked,
        the follow-up schedule and the second person found at eighteen companies). Then it asserts the record
        against the world, which is the only place the two are ever compared in the database itself."""

        started = time.monotonic()
        from .record import Recorder

        day0 = self.day0  # a date already, parsed from the scenario at start-up
        try:
            Recorder(self.world, day0, self.sql, self.run_sql).apply()
        except Exception as error:
            self.report.add("record", "the world's record is written into the staging database", False,
                            f"{type(error).__name__}: {error}", time.monotonic() - started)
            return False

        world = json.loads((self.world / "scenario.json").read_text(encoding="utf-8"))["counts"]
        runs = self.sql(
            "select count(*) as n, count(distinct source_id) as sources, count(distinct started_at::date) as days, "
            "min(started_at)::date as first, max(started_at)::date as last, "
            "count(*) filter (where status = 'failed') as failed, "
            "count(distinct source_id) filter (where status = 'failed') as failing_sources from source_runs")[0]
        canonical = self.sql(
            "select count(*) as n, count(distinct first_seen_at::date) as days, "
            "count(*) filter (where salary_usd_min is not null) as salaried, "
            "count(*) filter (where salary_usd_min is null) as unpaid, "
            "count(*) filter (where sighting_count > 1) as multi from canonical_postings")[0]
        reviews = self.sql(
            "select count(*) as n, count(*) filter (where verdict = 'correct') as corrections, "
            "count(*) filter (where is_gold) as gold from opportunity_reviews")[0]
        engagements = self.sql(
            "select count(*) as n, count(distinct stage_key) as stages, "
            "count(*) filter (where status = 'lost') as lost from engagements")[0]
        events = {row["kind"]: row["n"] for row in self.sql(
            "select kind, count(*) as n from engagement_events group by 1")}
        tasks = self.sql("select count(*) as n, count(*) filter (where bucket = 'next') as open from engagement_tasks")[0]
        incidents = json.loads((self.world / "history/incidents.json").read_text(encoding="utf-8"))
        judged = [
            (f"{world['runs']} source runs over 45 days from 12 sources, three of them failing at some point",
             runs["n"] == world["runs"] and runs["days"] == 45 and runs["sources"] == world["boards"]
             and runs["failing_sources"] == 3,
             f"{runs['n']} runs, {runs['sources']} sources, {runs['days']} days "
             f"({runs['first']} to {runs['last']}), {runs['failed']} failed at {runs['failing_sources']} sources"),
            ("the postings were first seen across the whole window, not all on one day",
             canonical["days"] >= 40 and canonical["n"] == 240 - 34,
             f"{canonical['n']} postings first seen on {canonical['days']} different days"),
            ("the funnel shows a salary stated and a salary absent",
             canonical["salaried"] > 0 and canonical["unpaid"] > 0,
             f"{canonical['salaried']} with a salary, {canonical['unpaid']} without"),
            ("the cross-board duplicate is one posting with two sightings",
             canonical["multi"] >= 12,
             f"{canonical['multi']} postings seen on more than one board"),
            (f"{world['reviews']} review verdicts with {world['corrections']} corrections, none of them gold",
             reviews["n"] == world["reviews"] and reviews["corrections"] == world["corrections"] and reviews["gold"] == 0,
             f"{reviews['n']} verdicts, {reviews['corrections']} corrections, {reviews['gold']} gold"),
            (f"{world['researched']} engagements carried to an outcome",
             engagements["n"] == world["researched"],
             f"{engagements['n']} engagements at {engagements['stages']} stages, {engagements['lost']} lost"),
            (f"{world['replies']} replies, {world['auto_replies']} auto-replies and {world['bounces']} bounces on the record",
             events.get("reply") == world["replies"] and events.get("auto-reply") == world["auto_replies"]
             and events.get("bounce") == world["bounces"],
             ", ".join(f"{kind}: {n}" for kind, n in sorted(events.items()))),
            (f"{world['calls_booked']} calls booked, and the follow-up schedule with its close still due",
             events.get("call") == world["calls_booked"] and tasks["open"] > 0,
             f"{events.get('call', 0)} call events; {tasks['n']} tasks, {tasks['open']} still next"),
            (f"{world['incidents']} incidents written up with a cause and a fix",
             len(incidents) == world["incidents"] and all(i["fix"] and i["cause"] for i in incidents),
             f"{len(incidents)} incidents, {sum(i['minutes'] for i in incidents)} minutes of impact"),
        ]
        self.record("record", judged, time.monotonic() - started)
        return all(ok for _name, ok, _detail in judged)

    # --- observability (COV-87): what the runner pushes while it works, and the step that checks it ---

    def inbound_from(self) -> set[str]:
        injections = json.loads((self.world / "fixtures/injections.json").read_text(encoding="utf-8"))
        return {i["from_address"].lower() for i in injections}

    def observe_section(self, name: str) -> None:
        """Recompute one section of the snapshot from the pipeline. One that cannot be read is recorded as an error and left
        as it was: watching the pipeline must never stop it."""

        try:
            if name == "collect":
                runs = self.sql("select distinct on (source_id) source_id, status, fetched, relevant, filtered_out, new_canonical, "
                                "duplicates from source_runs order by source_id, run_id desc")
                canonical = int(self.sql("select count(*) as n from canonical_postings")[0]["n"])
                self.obs.set(name, obs.collection_samples(runs, canonical))
            elif name == "funnel":
                self.obs.set(name, obs.funnel_samples(self.sql(
                    "select status, coalesce(bucket, 'none') as bucket, count(*) as n from opportunities group by 1, 2")))
            elif name == "research":
                stages = self.sql("select stage_key, count(*) as n from engagements group by 1")
                accepted = int(self.sql("select count(*) as n from engagement_research where accepted_at is not null")[0]["n"])
                self.obs.set(name, obs.research_samples(stages, accepted))
            elif name == "handoff":
                counts: dict[str, int] = {}
                for row in self.twenty_rows("opportunities"):
                    counts[row.get("stage") or "none"] = counts.get(row.get("stage") or "none", 0) + 1
                self.obs.set(name, obs.handoff_samples(counts))
            elif name == "mail":
                self.obs.set(name, obs.mail_samples(mail_counts(self.mail_messages(), self.inbound_from())))
        except Exception as error:  # noqa: BLE001 - any failure reading one section is reported, not raised
            self.obs.errors.append(f"{name}: {type(error).__name__}: {str(error)[:120]}")

    def observe_progress(self) -> None:
        counts = {PASS: 0, FAIL: 0, BLOCKED: 0}
        for c in self.report.checkpoints:
            counts[c.status] += 1
        self.obs.set("progress", obs.progress_samples(self.obs.clock(), counts, self.sends_day))

    def observe_after(self, step: str, ok: bool, interval: int | None = None) -> None:
        """A job's heartbeat, and a refresh of what the step changed, pushed."""

        self.obs.beat(step, ok, interval)
        for section in SECTIONS_AFTER.get(step, ()):
            self.observe_section(section)
        self.observe_progress()
        self.obs.push()

    def observe_tick(self, tick: Tick) -> None:
        """After each run of the sends job: its heartbeat, the scenario day and the mail Mailpit holds."""

        self.sends_day = day_number(self.day0, tick.at)
        self.obs.beat("sends", tick.exit_code == 0, obs.SENDS_INTERVAL_SECONDS)
        self.observe_section("mail")
        self.observe_progress()
        self.obs.push()

    def storyline_series(self, injections: list[dict]) -> dict[str, float]:
        """What the dashboard must show if the pipeline did what the world claims."""

        want: dict[str, float] = {}
        if "collect" in self.steps:
            dropped = len(postings_of(self.scenario, "non_tech")) + len(postings_of(self.scenario, "excluded_role"))
            want["gtm_collect_canonical_postings"] = float(len(self.scenario["postings"]) - dropped)
        if self.approved_count is None and self.steps != ("observe",):
            return want  # the sends step did not run (a local stack): nothing was sent, nothing came back
        want.update({f'gtm_mail_messages{{kind="{kind}"}}': float(sum(1 for i in injections if i["kind"].replace("_", "-") == kind))
                     for kind in ("reply", "auto-reply", "bounce")})
        if self.approved_count is not None:
            want['gtm_mail_messages{kind="sent"}'] = float(self.approved_count)
        return want

    def step_observe(self) -> bool:
        started = time.monotonic()

        def elapsed() -> float:
            return time.monotonic() - started

        ready, detail = self.stack.ready()
        self.report.add("observe", "the observability stack is up: Prometheus ready, Grafana healthy", ready, detail, elapsed())
        if not ready:
            return False
        # A fresh snapshot of the pipeline, read now and pushed; what Prometheus holds must equal it.
        for section in ("collect", "funnel", "research", "handoff", "mail"):
            self.observe_section(section)
        self.observe_progress()
        pushed = next(s.value for s in self.obs.sections["progress"] if s.name == "gtm_demo_snapshot_timestamp_seconds")
        sent = self.obs.push()
        scraped = sent and self.stack.wait_for(lambda: any(abs(v - pushed) < 0.01 for _, v in
                                                          self.stack.query("gtm_demo_snapshot_timestamp_seconds")), 60, every=2)
        self.report.add("observe", "the snapshot is pushed and Prometheus scrapes it", scraped,
                        "pushed, and held by Prometheus within its scrape interval" if scraped else
                        "; ".join(self.obs.errors[-1:]) or "Prometheus did not hold the pushed snapshot within 60 s", elapsed())
        if not scraped:
            return False
        self.report.add("observe", "every section of the pipeline could be read for the dashboard", not self.obs.errors,
                        "no read or push error all run" if not self.obs.errors else self.obs.errors[0], elapsed())
        expected = obs.pushed_values(self.obs.samples())
        held: dict[str, float | None] = {}
        for name in sorted({k.split("{")[0] for k in expected}):
            for labels, value in self.stack.query(name):
                held[obs.series_key(name, labels)] = value
        injections = json.loads((self.world / "fixtures/injections.json").read_text(encoding="utf-8"))
        self.record("observe", obs.judge_values("Prometheus holds what the pipeline holds: collection, funnel, handoff, mail",
                                                expected, held)
                    + obs.judge_values("the dashboard shows the storyline: postings collected, sends, replies, auto-reply, bounce",
                                       self.storyline_series(injections), held), elapsed())
        dashboard = self.stack.dashboard()
        answers = {(title, expr): len(self.stack.query_via_grafana(expr)) for title, expr in obs.panel_queries(dashboard or {})}
        self.record("observe", obs.judge_dashboard(dashboard, answers), elapsed())
        # The alerts are judged where the pipeline gave them something to fire on: a bounce in Mailpit, a sends job that beat.
        bounced = (held.get('gtm_mail_messages{kind="bounce"}') or 0) > 0
        scheduled = bool(self.stack.query("gtm_job_expected_interval_seconds"))
        wanted = tuple(a for a, applies in ((obs.ALERT_BOUNCE, bounced), (obs.ALERT_STALLED, scheduled)) if applies)
        for uid, wait, every in ((obs.ALERT_BOUNCE, BOUNCE_ALERT_WAIT, 5), (obs.ALERT_STALLED, STALLED_ALERT_WAIT, 10)):
            if uid in wanted:
                self.stack.wait_for(lambda uid=uid: self.stack.rules().get(obs.alert_title(uid)) == "firing", wait, every=every)
        states = self.stack.rules()
        self.record("observe", obs.judge_alerts(states, wanted), elapsed())
        for uid in (obs.ALERT_BOUNCE, obs.ALERT_STALLED):
            if uid not in wanted:
                self.report.add("observe", f"the alert '{obs.alert_title(uid)}' is firing", None,
                                "nothing to fire on: the sends step did not run (it needs --vps)", elapsed())
        return not any(c.status == FAIL for c in self.report.checkpoints if c.step == "observe")

    def connect(self) -> str | None:
        """A run of only some steps does not reset (host_ready, where the quiet-window check lives, is part of reset), so it
        checks the windows itself and opens its own tunnel to the host. None when it is open."""

        assert self.vps
        if why := quiet_window(self._now()):
            return f"a run now would overlap {why}; staging is not used then (docs/vps-staging.md)"
        if self.remote("true", log=False).returncode:
            return f"ssh {self.vps.ssh} does not answer"
        self.tunnel = Tunnel(self.vps.ssh, popen=self._popen)
        return self.tunnel.start()

    def blocked(self) -> None:
        """Every step that was asked for and did not run is in the timeline, with why: none drops out of the report."""

        ran = {c.step for c in self.report.checkpoints}
        for step in self.steps:
            if step not in ran:
                self.report.add(step, f"{step}: not run yet", None, "a step before it failed")

    def run(self) -> Report:
        self.out.mkdir(parents=True, exist_ok=True)
        try:
            unreachable = bool(self.vps and "reset" not in self.steps and (why := self.connect()))
            if unreachable:
                self.report.add("connect", "the staging host is reachable", False, why)
            for name in () if unreachable else self.steps:
                step = getattr(self, f"step_{name}")
                try:
                    ok = step()
                except Exception as error:  # a step that crashes is a failed checkpoint, and the run stops there
                    self.report.add(name, "the step ran", False, f"{type(error).__name__}: {error}")
                    ok = False
                self.observe_after(name, ok, obs.SENDS_INTERVAL_SECONDS if name == "sends" else None)
                if not ok:
                    break
        finally:
            self.intel_stop()
            self.cleanup_host()
        self.blocked()
        self.scrub()
        self.write()
        return self.report

    def cleanup_host(self) -> None:
        """Close the tunnel and remove this run's scratch folder on the host (only ever /tmp/gtm-demo-<stamp>)."""

        if self.tunnel:
            self.tunnel.stop()
            self.tunnel = None
        if self.vps and self.scratch and self.remote_tmp.startswith("/tmp/gtm-demo-") and "/" not in self.remote_tmp[5:]:
            try:
                self.remote(f"rm -rf {shlex.quote(self.remote_tmp)}", log=False, timeout=60)
            except (subprocess.SubprocessError, OSError):
                pass

    def scrub(self) -> None:
        """No value from staging/.env reaches the report or the console, whatever a step printed."""

        values = sorted((v for v in self.secrets.values() if len(v) >= 6), key=len, reverse=True)

        def clean(text: str) -> str:
            for value in values:
                text = text.replace(value, "<redacted>")
            return text

        self.report.log = [clean(line) for line in self.report.log]
        self.report.timeline = [clean(line) for line in self.report.timeline]
        for c in self.report.checkpoints:
            c.name, c.detail = clean(c.name), clean(c.detail)

    def write(self) -> None:
        (self.out / "report.json").write_text(json.dumps(asdict(self.report), indent=1), encoding="utf-8")
        (self.out / "report.md").write_text(render(self.report, self.scenario), encoding="utf-8")


def render(report: Report, scenario: dict) -> str:
    mark = {PASS: "PASS", FAIL: "FAIL", BLOCKED: "BLOCKED"}
    counts = {s: sum(1 for c in report.checkpoints if c.status == s) for s in (PASS, FAIL, BLOCKED)}
    step_seconds = {c.step: c.seconds for c in report.checkpoints}
    lines = [
        f"# gtm demo {report.started}",
        "",
        f"World: seed {scenario['seed']}, day 0 {scenario['day0']}, {len(scenario['postings'])} postings, "
        f"board {scenario['origin']}.",
        f"Checkpoints: {counts[PASS]} passed, {counts[FAIL]} failed, {counts[BLOCKED]} blocked, "
        f"in {round(sum(step_seconds.values()), 1)} s.",
        "",
        "| Step | Checkpoint | Result | Detail | Step s |",
        "|---|---|---|---|---|",
    ]
    def cell(text: str) -> str:
        return text.replace("|", "/").replace("\n", " ")

    previous = None
    for c in report.checkpoints:
        seconds = c.seconds if c.step != previous else ""  # the step's time, shown once
        previous = c.step
        lines.append(f"| {cell(c.step)} | {cell(c.name)} | {mark[c.status]} | {cell(c.detail)} | {seconds} |")
    if report.timeline:
        lines += ["", "## Timeline", "", "What the sends job and the mail it met did, by the demo's calendar (day 0 is "
                  f"{scenario['day0']}; each time is the message's own Date header, in Central time):", "", "~~~~text",
                  *(line.replace("~~~~", "~ ~ ~ ~") for line in report.timeline), "~~~~"]
    lines += ["", "## Commands", "", "~~~~text", *(line.replace("~~~~", "~ ~ ~ ~") for line in report.log), "~~~~", ""]
    return "\n".join(lines)
