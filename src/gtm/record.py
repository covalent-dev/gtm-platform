"""Write the world's record into the staging database: the dates, the outcomes and the incidents.

A demo run happens in an afternoon. The world it demonstrates is forty five days of collection, then
three weeks of sends, and a demo cannot wait for the clock. So after the pipeline has produced the
record for real, this module puts the *dates* where the world says they were, and writes the parts of
the record the pipeline keeps in Twenty rather than in LeadPipe: what came back from each send, the
calls that were booked, the follow-ups scheduled and the second person found at eighteen companies.

Nothing here invents a row the run did not produce. Every statement is keyed by the title of a
posting the pipeline collected, so a title that is not in the database is a loud failure, not a silent
skip.

The whole thing is deterministic: the dates come from `history/schedule.json`, the outcomes from
`fixtures/engagements.json`, and the run history from `history/runs.json`.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable


def _q(value: str | None) -> str:
    if value is None:
        return "null"
    return "'" + str(value).replace("'", "''") + "'"


def _ts(day0: date, days_before: int, hour: int = 2, minute: int = 15) -> str:
    moment = datetime.combine(day0 - timedelta(days=days_before), time(hour, minute))
    return _q(moment.strftime("%Y-%m-%d %H:%M:00+00")) + "::timestamptz"


def _d(day0: date, days_before: int) -> str:
    return _q((day0 - timedelta(days=days_before)).isoformat()) + "::date"


class Recorder:
    """Applies the world's record to a staging database.

    `query(sql)` returns rows as dicts; `execute(sql)` runs a statement and raises on failure. Both
    are bound to the demo's own psql connection, local or over ssh.
    """

    def __init__(self, world_dir: Path, day0: date, query: Callable[[str], list[dict]],
                 execute: Callable[[str], None]):
        self.world = Path(world_dir)
        self.day0 = day0
        self.query = query
        self.execute = execute
        self.scenario = json.loads((self.world / "scenario.json").read_text(encoding="utf-8"))
        self.schedule = json.loads((self.world / "history/schedule.json").read_text(encoding="utf-8"))
        self.runs = json.loads((self.world / "history/runs.json").read_text(encoding="utf-8"))
        self.engagements = json.loads((self.world / "fixtures/engagements.json").read_text(encoding="utf-8"))
        self.incidents = json.loads((self.world / "history/incidents.json").read_text(encoding="utf-8"))
        self.titles = {p["key"]: p["title"] for p in self.scenario["postings"]}
        self.postings = {p["key"]: p for p in self.scenario["postings"]}

    # --- the ids the pipeline chose ---------------------------------------------------------------

    def ids(self) -> dict[str, Any]:
        """Two postings can share a title (a "Data Engineer, fixed-term contract" at two studios), so the key
        is the title and the employer as the board prints it, which is what the canonical row holds."""

        canonical = {(row["title"], row["company"] or ""): row["canonical_id"] for row in self.query(
            "select title, company, canonical_id from canonical_postings")}
        opportunities = {row["canonical_id"]: row["opportunity_id"] for row in self.query(
            "select canonical_id, opportunity_id from opportunities where canonical_id is not null")}
        engagements = {row["canonical_id"]: row["engagement_id"] for row in self.query(
            "select canonical_id, engagement_id from engagements where canonical_id is not null")}
        # Not every posting on a board becomes a canonical row: the collection filter drops the ones that are
        # not software work or are outside the route. Those are expected to be absent; anything else is a world
        # the stack did not collect.
        dropped = {"non_tech", "excluded_role"}
        missing = [p["key"] for p in self.scenario["postings"]
                   if p["kind"] not in dropped and self._key(p["key"]) not in canonical]
        return {"canonical": canonical, "opportunities": opportunities, "engagements": engagements,
                "missing": missing}

    def _key(self, posting_key: str) -> tuple[str, str]:
        posting = self.postings[posting_key]
        return (posting["title"], posting["board_company_label"] or "")

    # --- the record -------------------------------------------------------------------------------

    def apply(self) -> dict[str, int]:
        ids = self.ids()
        if ids["missing"]:
            raise RuntimeError(
                f"{len(ids['missing'])} of the world's postings are not in the database "
                f"(is this the world the stack collected?): {', '.join(ids['missing'][:3])}")
        counts: dict[str, int] = {}
        self.execute(self._runs())
        counts["runs"] = len(self.runs)
        self.execute(self._posting_dates(ids))
        counts["postings"] = len(ids["canonical"])
        self.execute(self._opportunity_dates(ids))
        self.execute(self._review_dates(ids))
        self.execute(self._engagement_dates(ids))
        counts["engagements"] = len(ids["engagements"])
        self.execute(self._outcomes(ids))
        counts["events"] = self._event_count(ids)
        counts["tasks"] = self._task_count(ids)
        return counts

    def _runs(self) -> str:
        """Forty five days of source runs, replacing the demo's own day-0 rows with the world's."""

        sources = sorted({run["source_id"] for run in self.runs})
        rows = []
        for run in self.runs:
            started = _ts(self.day0, run["day"], hour=run["started_hour"], minute=5)
            finished = _ts(self.day0, run["day"], hour=run["started_hour"],
                           minute=5 + 1)  # a run takes about a minute on the demo board
            rows.append(
                f"({_q(run['source_id'])}, {started}, {finished}, {_q(run['status'])}, 'schedule', "
                f"{run['fetched']}, {run['relevant']}, {max(0, run['fetched'] - run['relevant'])}, "
                f"{run['new_canonical']}, {run['new_canonical']}, {run['duplicates']}, {_q(run['error'])})")
        return (
            f"delete from source_runs where source_id in ({', '.join(_q(s) for s in sources)});\n"
            "insert into source_runs (source_id, started_at, finished_at, status, trigger, fetched, "
            "relevant, filtered_out, new_canonical, new_sightings, duplicates, error) values\n"
            + ",\n".join(rows) + ";\n")

    def _posting_dates(self, ids) -> str:
        """When each posting was first and last seen: seen the night after it was published, and
        last listed on the board for twenty one days."""

        rows = []
        for key, posting in self.postings.items():
            canonical = ids["canonical"].get(self._key(key))
            if not canonical:
                continue
            first = _ts(self.day0, self.schedule["postings"][key]["seen_on"])
            rows.append(f"({_q(canonical)}, {first}, {_ts(self.day0, self._last_seen(key))})")
        return (
            "update canonical_postings as c set first_seen_at = v.first_seen, last_seen_at = v.last_seen\n"
            "from (values " + ", ".join(rows) + ") as v(canonical_id, first_seen, last_seen)\n"
            "where c.canonical_id = v.canonical_id;\n"
            "update posting_sightings as s set seen_at = c.first_seen_at\n"
            "from canonical_postings as c where c.canonical_id = s.canonical_id;\n")

    def _last_seen(self, key: str) -> int:
        """The board lists a posting for twenty one days, so an old one was last seen when it dropped."""

        seen = self.schedule["postings"][key]["seen_on"]
        published = self.schedule["postings"][key]["days_before_day0"]
        dropped = max(0, published - 21)
        return min(seen, dropped) if published > 21 else 0

    def _opportunity_dates(self, ids) -> str:
        rows = []
        for key, posting in self.postings.items():
            canonical = ids["canonical"].get(self._key(key))
            if not canonical:
                continue
            seen = self.schedule["postings"][key]["seen_on"]
            when = _ts(self.day0, seen, hour=2, minute=40)
            review = self.schedule["review_days"].get(key)
            reviewed = _ts(self.day0, review, hour=9, minute=10) if review is not None else "null"
            rows.append(f"({_q(canonical)}, {when}, {when}, {reviewed})")
        return (
            "update opportunities as o set first_seen_at = v.first_seen, classified_at = v.classified,\n"
            "  reviewed_at = v.reviewed\n"
            "from (values " + ", ".join(rows) + ") as v(canonical_id, first_seen, classified, reviewed)\n"
            "where o.canonical_id = v.canonical_id;\n"
            "update opportunity_assessments as a set ran_at = o.classified_at\n"
            "from opportunities as o where o.opportunity_id = a.opportunity_id;\n")

    def _review_dates(self, ids) -> str:
        rows = []
        for key, day in self.schedule["review_days"].items():
            canonical = ids["canonical"].get(self._key(key))
            if not canonical:
                continue
            rows.append(f"({_q(canonical)}, {_ts(self.day0, day, hour=9, minute=10)})")
        if not rows:
            return "select 1;"
        return (
            "update opportunity_reviews as r set reviewed_at = v.reviewed\n"
            "from (values " + ", ".join(rows) + ") as v(canonical_id, reviewed)\n"
            "join opportunities as o on o.canonical_id = v.canonical_id\n"
            "where r.opportunity_id = o.opportunity_id;\n")

    def _engagement_dates(self, ids) -> str:
        research = self.schedule["research_days"]
        rows = []
        for key, day in research.items():
            canonical = ids["canonical"].get(self._key(key))
            engagement = ids["engagements"].get(canonical) if canonical else None
            if not engagement:
                continue
            when = _ts(self.day0, day, hour=18, minute=20)
            rows.append(f"({engagement}, {when})")
        if not rows:
            return "select 1;"
        values = ", ".join(rows)
        return (
            "update engagements as e set created_at = v.at_ts, phase_entered_at = v.at_ts,\n"
            "  stage_entered_at = v.at_ts, last_activity_at = v.at_ts\n"
            f"from (values {values}) as v(engagement_id, at_ts)\n"
            "where e.engagement_id = v.engagement_id;\n"
            "update engagement_research as r set created_at = v.at_ts, completed_at = v.at_ts,\n"
            "  accepted_at = v.at_ts, page_fetched_at = v.at_ts\n"
            f"from (values {values}) as v(engagement_id, at_ts)\n"
            "where r.engagement_id = v.engagement_id;\n"
            "update engagement_transitions as t set occurred_at = v.at_ts\n"
            f"from (values {values}) as v(engagement_id, at_ts)\n"
            "where t.engagement_id = v.engagement_id;\n")

    # --- the outcome layer ------------------------------------------------------------------------

    def _outcomes(self, ids) -> str:
        """The outcome layer, rewritten from scratch: a second run of this step replaces what the first wrote
        rather than stacking another copy on top of it."""

        statements: list[str] = [
            "delete from engagement_events where ref_kind in "
            "('send', 'reply', 'auto-reply', 'bounce', 'call', 'person');",
            "delete from engagement_tasks where title like 'Follow-up:%' or title = 'Close if no reply';",
            "delete from engagement_transitions where reason like 'the pipeline carried it to %';",
        ]
        events: list[str] = []
        tasks: list[str] = []
        transitions: list[str] = []
        routes: list[str] = []

        for engagement in self.engagements:
            key = engagement["posting"]
            canonical = ids["canonical"].get(self._key(key))
            engagement_id = ids["engagements"].get(canonical) if canonical else None
            opportunity_id = ids["opportunities"].get(canonical) if canonical else None
            if not engagement_id or not opportunity_id:
                continue
            primary = next((c for c in engagement["contacts"] if c["primary"]), None)
            sends = sorted(engagement["sends"], key=lambda s: -s["day"])
            first = next((s for s in sends if s["kind"] == "first"), None)
            replied = next((s for s in sends if s["outcome"] == "reply"), None)
            bounced = next((s for s in sends if s["outcome"] == "bounce"), None)
            auto = next((s for s in sends if s["outcome"] == "auto_reply"), None)

            for contact in engagement["contacts"]:
                if contact["primary"]:
                    continue
                events.append(
                    f"({engagement_id}, 'contact', "
                    f"{_q('Second contact found: ' + contact['name'] + ', ' + (contact['role'] or 'unnamed role') + ' (' + contact['route'] + ', ' + contact['confidence'] + ' confidence)')}, "
                    f"{_ts(self.day0, self.schedule['research_days'].get(key, 0), hour=18, minute=40)}, "
                    "'nightly', 'person', null, null)")

            for send in sends:
                events.append(
                    f"({engagement_id}, 'email', {_q('Sent: ' + send['subject'] + ' to ' + send['to'])}, "
                    f"{_ts(self.day0, send['day'], hour=8, minute=15)}, 'sends', 'send', null, null)")
            if first:
                routes.append((engagement_id, opportunity_id, first))
            if replied:
                events.append(
                    f"({engagement_id}, 'reply', "
                    f"{_q('Reply from ' + (primary['name'] if primary else 'the buyer') + ': interested, asked for a call')}, "
                    f"{_ts(self.day0, max(0, replied['day'] - 1), hour=10, minute=5)}, 'inbound', 'reply', null, null)")
            if auto:
                events.append(
                    f"({engagement_id}, 'auto-reply', "
                    f"{_q('Auto-reply from ' + (primary['name'] if primary else 'the buyer') + ': out of office until next week')}, "
                    f"{_ts(self.day0, max(0, auto['day'] - 1), hour=9, minute=30)}, 'inbound', 'auto-reply', null, null)")
            if bounced:
                events.append(
                    f"({engagement_id}, 'bounce', {_q('Bounced: ' + bounced['to'] + ' (550 5.1.1 user unknown)')}, "
                    f"{_ts(self.day0, max(0, bounced['day'] - 1), hour=8, minute=25)}, 'inbound', 'bounce', null, null)")
            if engagement["outcome"] == "call_booked":
                events.append(
                    f"({engagement_id}, 'call', {_q('Call held with ' + (primary['name'] if primary else 'the buyer') + ', 20 minutes; next step agreed')}, "
                    f"{_ts(self.day0, 3, hour=14, minute=0)}, 'taxman', 'call', null, null)")

            # the follow-up schedule, as tasks: what was sent is done, the close is still due
            for send in sends:
                if send["kind"] == "first":
                    continue
                due = _d(self.day0, send["day"])
                done = _ts(self.day0, send["day"], hour=8, minute=15)
                tasks.append(
                    f"({engagement_id}, {_q('Follow-up: ' + send['subject'])}, "
                    f"{_q('Second touch on ' + (primary['name'] if primary else 'the buyer') + ' if nothing came back.')}, "
                    f"'done', 0, 'taxman', {due}, 'contact', 'contact.approached', "
                    f"{done}, {done})")
            if engagement["outcome"] in ("no_reply", "auto_reply"):
                tasks.append(
                    f"({engagement_id}, 'Close if no reply', "
                    f"'The no-reply close: mark it lost and note why, unless something has changed.', "
                    f"'next', 0, 'taxman', {_d(self.day0, 0)}, 'contact', 'contact.approached', null, null)")

            stage = engagement["stage_key"]
            phase = stage.split(".")[0]
            last_send = max((s["day"] for s in sends), default=0)
            transitions.append(
                f"({engagement_id}, {_ts(self.day0, last_send, hour=8, minute=15)}, 'sends', "
                f"'lead_generation', 'lead.ready', null, {_q(phase)}, {_q(stage)}, null, "
                f"'active', {_q(engagement['status'])}, null, "
                f"{_q('the pipeline carried it to ' + stage)})")

        if events:
            statements.append(
                "insert into engagement_events (engagement_id, kind, body, occurred_at, actor, "
                "ref_kind, ref_id, detail) values\n" + ",\n".join(events) + ";\n")
        if tasks:
            statements.append(
                "insert into engagement_tasks (engagement_id, title, detail, bucket, position, owner, "
                "due_date, phase_key, stage_key, started_at, completed_at) values\n"
                + ",\n".join(tasks) + ";\n")
        if transitions:
            statements.append(
                "insert into engagement_transitions (engagement_id, occurred_at, actor, from_phase_key, "
                "from_stage_key, from_substage_key, to_phase_key, to_stage_key, to_substage_key, "
                "from_status, to_status, seconds_in_previous_stage, reason) values\n"
                + ",\n".join(transitions) + ";\n")
        statements.append(self._stages(ids))
        statements.append(self._routes(ids))
        return "\n".join(statements)

    def _stages(self, ids) -> str:
        """Each engagement ends on the stage its outcome earned."""

        rows = []
        for engagement in self.engagements:
            canonical = ids["canonical"].get(self._key(engagement["posting"]))
            engagement_id = ids["engagements"].get(canonical) if canonical else None
            if not engagement_id:
                continue
            stage = engagement["stage_key"]
            rows.append(f"({engagement_id}, {_q(stage.split('.')[0])}, {_q(stage)}, "
                        f"{_q(engagement['status'])})")
        return (
            "update engagements as e set phase_key = v.phase, stage_key = v.stage, status = v.status\n"
            "from (values " + ", ".join(rows) + ") as v(engagement_id, phase, stage, status)\n"
            "where e.engagement_id = v.engagement_id;\n")

    def _routes(self, ids) -> str:
        """The route on the opportunity: what was sent, what came back and when the next touch is due."""

        rows = []
        for engagement in self.engagements:
            canonical = ids["canonical"].get(self._key(engagement["posting"]))
            engagement_id = ids["engagements"].get(canonical) if canonical else None
            opportunity_id = ids["opportunities"].get(canonical) if canonical else None
            if not engagement_id or not opportunity_id:
                continue
            sends = sorted(engagement["sends"], key=lambda s: -s["day"])
            first = next((s for s in sends if s["kind"] == "first"), None)
            if not first:
                continue
            regroup = [s for s in sends if s["outcome"] != "none"]
            replied = next((s for s in regroup if s["outcome"] == "reply"), None)
            bounced = next((s for s in regroup if s["outcome"] == "bounce"), None)
            status = "replied" if replied else "declined" if bounced else "sent"
            outcome = "'no_reply'" if bounced else "null"
            follow_up = _d(self.day0, max(0, first["day"] - 5)) if first else "null"
            rows.append(
                f"({opportunity_id}, {engagement_id}, {_ts(self.day0, first['day'], hour=8, minute=15)}, "
                f"{( _ts(self.day0, max(0, replied['day'] - 1), hour=10, minute=5) if replied else 'null')}, "
                f"{follow_up}, {_q(status)}, {outcome})")
        return (
            "update opportunity_routes as r set sent_at = v.sent_at, first_reply_at = v.replied_at,\n"
            "  follow_up_due = v.follow_up_due, status = v.status, outcome = coalesce(v.outcome, r.outcome)\n"
            "from (values " + ", ".join(rows) + ") as v(opportunity_id, engagement_id, sent_at, replied_at, "
            "follow_up_due, status, outcome)\n"
            "where r.opportunity_id = v.opportunity_id and r.engagement_id = v.engagement_id;\n"
            "insert into opportunity_routes (opportunity_id, org_id, motion, status, opened_at, sent_at, "
            "first_reply_at, follow_up_due, engagement_id, channel)\n"
            "select o.opportunity_id, o.org_id, 'posting_to_contract_conversion', 'sent', v.sent_at, "
            "v.sent_at, v.replied_at, v.follow_up_due, v.engagement_id, 'approved-email'\n"
            "from opportunities as o join (values " + ", ".join(rows) + ") as v(opportunity_id, "
            "engagement_id, sent_at, replied_at, follow_up_due, status, outcome) on v.opportunity_id = "
            "o.opportunity_id\n"
            "where not exists (select 1 from opportunity_routes as r where r.opportunity_id = o.opportunity_id);\n")

    def _event_count(self, ids) -> int:
        return self.query("select count(*) as n from engagement_events")[0]["n"]

    def _task_count(self, ids) -> int:
        return self.query("select count(*) as n from engagement_tasks")[0]["n"]


def incidents(world_dir: Path) -> list[dict[str, Any]]:
    return json.loads((Path(world_dir) / "history/incidents.json").read_text(encoding="utf-8"))
