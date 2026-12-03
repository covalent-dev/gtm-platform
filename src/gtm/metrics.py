"""`python -m gtm metrics --out docs/metrics/<date>.md`: aggregated, read-only operating metrics.

Reads only counts and sums, from four places:

* LeadPipe's Postgres through one read-only transaction (`BEGIN READ ONLY ... ROLLBACK`) sent to
  `psql` over ssh (`--ssh-host`, opt-in), or a saved copy of its output (`--sql-result`);
* LeadPipe's committed evidence files (`evidence/collection`, `evidence/funnel`);
* the Mac's nightly reports and `collection-history.csv`;
* the Mac's send logs.

It never copies a line of text out of those files: every number is a count or a sum, and the rendered
page is checked for emails, URLs, IP addresses and hostnames before it is written. No outcome claims
(replies, revenue, clients) are read or reported; sends and bounces are process volumes. Funnel bucket
names are collapsed to rejected / review / classified inside the query so the private ones never leave
the database.
"""

from __future__ import annotations

import csv
import json
import re
import statistics
import subprocess
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

# One transaction, read-only, rolled back. Aggregates only: no row text leaves the database. The final
# 'end' row proves psql reached the last statement, so a truncated result is refused.
QUERY = """\
BEGIN READ ONLY;
\\pset format unaligned
\\pset tuples_only on
\\pset fieldsep '|'
select 'source_status', integration_status, count(*) from sources group by 2 order by 2;
select 'runs', count(*), count(distinct started_at::date), count(distinct source_id),
  min(started_at::date), max(started_at::date) from source_runs;
select 'run_status', status, count(*) from source_runs group by 2 order by 2;
select 'run_sums', coalesce(sum(fetched), 0), coalesce(sum(relevant), 0), coalesce(sum(new_canonical), 0),
  coalesce(sum(duplicates), 0) from source_runs;
select 'postings', (select count(*) from raw_postings), (select count(*) from canonical_postings),
  (select count(*) from posting_sightings);
select 'assess', assessor, tier, count(*), count(*) filter (where is_current and error is null),
  count(*) filter (where error is not null), coalesce(sum(cost_usd), 0), coalesce(sum(tokens_in), 0),
  coalesce(sum(tokens_out), 0) from opportunity_assessments group by 2, 3 order by 2, 3;
select 'bucket', tier,
  case when bucket = 'rejected' then 'rejected' when bucket = 'review' then 'review'
       else 'classified' end,
  count(*) from opportunity_assessments
  where is_current and error is null and bucket is not null group by 2, 3 order by 2, 3;
select 'model', coalesce(model, 'unknown'), count(*), coalesce(sum(cost_usd), 0)
  from opportunity_assessments where assessor = 'llm' and error is null group by 2 order by 2;
select 'research', status, count(*), count(accepted_at) from engagement_research group by 2 order by 2;
select 'engagements', count(*) from engagements;
select 'end', 1;
ROLLBACK;
"""

# Tags that must be present in any result (the others are empty on an empty database).
REQUIRED_TAGS = ("source_status", "runs", "run_sums", "postings", "engagements", "end")

# On the remote side the session is also read-only (PGOPTIONS), whatever the SQL says.
REMOTE = ("sudo docker exec -e PGOPTIONS='-c default_transaction_read_only=on' -i leadpipe-postgres "
          "psql -U leadpipe -d leadpipe -X -v ON_ERROR_STOP=1")

# Category labels (statuses, assessors, buckets, model names) come from the database as free text. A dot
# is allowed only between digits (a version), so a label can never look like a hostname.
_LABEL = re.compile(r"(?:[A-Za-z0-9_:-]|(?<=\d)\.(?=\d)){1,60}")

_OUTCOMES = ("classified", "rejected", "review")  # the only bucket outcomes the page will print

_PSET = re.compile(r"\\pset (?:format unaligned|tuples_only on|fieldsep '\|')")
_WRITES = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|grant|copy|into|set|vacuum|"
                     r"refresh|lock|merge|call|listen|notify|nextval|setval|set_config|lo_\w+|dblink\w*|"
                     r"pg_\w+)\b", re.I)

# Words that must never reach the page.
_FORBIDDEN = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "an email address"),
    (re.compile(r"https?://", re.I), "a URL"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "an IP address"),
    (re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|io|dev|app|ai|co|africa|example)\b", re.I),
     "a hostname"),
]

# The send logs: the same pattern crm-ops uses to count sends (first sends and follow-ups).
_SENT = re.compile(r": (follow-up )?sent [A-Z][a-z]{2} \d\d-\d\d ")
_STATS = re.compile(r"Stats: email (\d+) sent, \d+ mature, \d+ replies, \d+ positive \(mature\), (\d+) bounced")
_EVIDENCE_DATE = re.compile(r"classify-(\d{4})(\d{2})(\d{2})T")


@dataclass
class Metrics:
    sql: dict[str, list[list[str]]] = field(default_factory=dict)
    nightly: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)
    sends: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)


# -- database -------------------------------------------------------------------------------------

def parse_psql(text: str) -> dict[str, list[list[str]]]:
    """Group unaligned `tag|a|b` rows by tag; ignore psql chatter (BEGIN, ROLLBACK, settings echoes)."""
    rows: dict[str, list[list[str]]] = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) > 1 and re.fullmatch(r"[a-z_]+", parts[0]):
            rows.setdefault(parts[0], []).append(parts[1:])
    return rows


def check_result(rows: dict[str, list[list[str]]]) -> None:
    missing = [t for t in REQUIRED_TAGS if not rows.get(t)]
    if missing:
        raise ValueError("the metrics query result is incomplete, missing: " + ", ".join(missing))


def check_read_only(query: str) -> None:
    """Allow-list the query: BEGIN READ ONLY, `\\pset` lines, SELECT statements, ROLLBACK, nothing else."""
    lines = [ln for ln in query.strip().splitlines() if ln.strip()]
    for ln in lines:
        if ln.startswith("\\") and not _PSET.fullmatch(ln.strip()):
            raise ValueError(f"the metrics query may only use \\pset meta-commands, not {ln.split()[0]}")
    body = "\n".join(ln for ln in lines if not ln.startswith("\\"))
    if "\\" in body:  # psql runs a backslash command anywhere on a line (\!, \gexec, ...)
        raise ValueError("the metrics query may only use \\pset meta-commands")
    statements = [st.strip() for st in body.split(";") if st.strip()]
    if (len(statements) < 3 or statements[0].upper() != "BEGIN READ ONLY"
            or statements[-1].upper() != "ROLLBACK"):
        raise ValueError("the metrics query must be one read-only transaction rolled back")
    for st in statements[1:-1]:
        if not st.lower().startswith("select "):
            raise ValueError("the metrics query must only select")
        if _WRITES.search(st):
            raise ValueError("the metrics query must only read")


def run_query(ssh_host: str) -> str:
    if ssh_host.startswith("-") or not ssh_host.strip():
        raise ValueError("--ssh-host must be an ssh host alias")
    check_read_only(QUERY)
    done = subprocess.run(["ssh", ssh_host, REMOTE], input=QUERY, capture_output=True, text=True,
                          timeout=120, check=False)
    if done.returncode != 0:
        why = " ".join(done.stderr.strip().splitlines()[:1])[:200]
        raise RuntimeError(f"metrics query failed (exit {done.returncode}): {why}")
    return done.stdout


# -- Mac logs -------------------------------------------------------------------------------------

def _int(v: str) -> int:
    return int(v) if v.strip() else 0


def nightly_stats(nightly_dir: Path) -> dict:
    """Count nightly reports and the collect/stats lines in them; text is matched, never kept."""
    reports = sorted(p for p in nightly_dir.glob("20??-??-??.md"))
    collect_ok = collect_failed = 0
    last_stats = None
    for path in reports:
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith("Collect:"):
                if re.search(r"\bsuccess\b", line):
                    collect_ok += 1
                elif re.search(r"\bfailed\b", line):
                    collect_failed += 1
            m = _STATS.match(line)
            if m:
                last_stats = (int(m.group(1)), int(m.group(2)))
    if reports and last_stats is None:
        raise ValueError("no Stats line recognised in the nightly reports (did their format change?)")
    first = date.fromisoformat(reports[0].stem) if reports else None
    last = date.fromisoformat(reports[-1].stem) if reports else None
    return {
        "reports": len(reports),
        "first": reports[0].stem if reports else None,
        "last": reports[-1].stem if reports else None,
        "nights_without_report": (last - first).days + 1 - len(reports) if reports else 0,
        "collect_success": collect_ok,
        "collect_failed": collect_failed,
        "classify_logs": len(list(nightly_dir.glob("classify-*.log"))),
        # crm-ops counts one per opportunity record emailed (follow-ups are not added), not per email.
        "records_emailed": last_stats[0] if last_stats else None,
        "records_bounced": last_stats[1] if last_stats else None,
    }


def history_stats(csv_path: Path) -> dict:
    with csv_path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return {"nights": 0}
    num = lambda k: [_int(r[k]) for r in rows]  # noqa: E731
    sources = num("sources")
    return {
        "nights": len(rows),
        "first": rows[0]["night"],
        "last": rows[-1]["night"],
        "sources_median": int(statistics.median(sources)),
        "source_runs": sum(sources),
        "source_succeeded": sum(num("succeeded")),
        "source_failures": sum(num("failed")),
        "source_skipped": sum(num("skipped")),
        "relevant_median": int(statistics.median(num("relevant"))),
        "new_median": int(statistics.median(num("new"))),
        "tier2_median": int(statistics.median(num("tier2"))),
    }


def sends_stats(sends_dir: Path) -> dict:
    """Count send-log lines by kind (the lines themselves name people and companies and are not kept)."""
    days = sorted(p for p in sends_dir.glob("20??-??-??.md"))
    first_sends = follow_up_sends = planned = ssh_failures = 0
    for path in days:
        for line in path.read_text(errors="replace").splitlines():
            m = _SENT.search(line)
            if m:
                if m.group(1):
                    follow_up_sends += 1
                else:
                    first_sends += 1
            elif ": follow-up planned for " in line:
                planned += 1
            elif "ssh exited" in line:
                ssh_failures += 1
    return {"log_days": len(days), "first": days[0].stem if days else None,
            "last": days[-1].stem if days else None, "first_sends": first_sends,
            "follow_up_sends": follow_up_sends, "follow_ups_planned": planned,
            "ssh_failures": ssh_failures}


def evidence_stats(evidence_dir: Path) -> dict:
    """Totals over LeadPipe's committed classify evidence (real runs only: no dry runs or fixtures)."""
    runs = with_reports = assessed = failed = largest_gate = 0
    cost = 0.0
    gate = {"seen": 0, "gated": 0, "needs_review": 0, "rejected": 0}
    dates: list[str] = []
    for path in sorted((evidence_dir / "funnel").glob("classify-*.json")):
        doc = json.loads(path.read_text())
        if doc.get("dry_run") or doc.get("fixture"):
            continue
        runs += 1
        m = _EVIDENCE_DATE.match(path.name)
        if m:
            dates.append("-".join(m.groups()))
        reports = doc.get("reports", [])
        with_reports += bool(reports)
        for rep in reports:
            assessed += rep.get("assessed") or 0
            failed += rep.get("failed") or 0
            cost += rep.get("cost_usd") or 0.0
        for k in gate:
            gate[k] += (doc.get("gates") or {}).get(k) or 0
        largest_gate = max(largest_gate, (doc.get("gates") or {}).get("seen") or 0)
    summaries = len(list((evidence_dir / "collection").glob("run-summary-*.json")))
    return {"classify_runs": runs, "with_reports": with_reports, "assessed": assessed, "failed": failed,
            "cost_usd": cost, "gate": gate, "largest_gate": largest_gate,
            "first": min(dates) if dates else None, "last": max(dates) if dates else None,
            "collection_summaries": summaries}


# -- render ---------------------------------------------------------------------------------------

def _n(v) -> str:
    return f"{int(v):,}"


def _money(v) -> str:
    return f"${float(v):,.2f}"


def _label(v: str) -> str:
    """A category name from the database; anything that is not a plain token is refused, not printed."""
    if not _LABEL.fullmatch(v):
        raise ValueError("a category label from the database is not a plain token; refusing to print it")
    return v


def _pct(a, b) -> str:
    return f"{100 * a / b:.1f}%" if b else "n/a"


def render(m: Metrics, today: str) -> str:
    q = m.sql
    one = lambda tag: q[tag][0] if q.get(tag) else []  # noqa: E731
    runs, sums, posts = one("runs"), one("run_sums"), one("postings")
    out = [f"# Operating metrics, {today}", "",
           "Aggregated counts and sums only, read-only. Process volumes and reliability: no replies framed "
           "as results, no revenue, no names. Generated by `python -m gtm metrics`; see "
           "`src/gtm/metrics.py` for exactly what is read.", ""]

    out += ["## Collection", ""]
    registry = [(_label(st), int(n)) for st, n in q.get("source_status", [])]
    out += [f"- Registry: {_n(sum(n for _, n in registry))} sources ("
            + ", ".join(f"{_n(n)} {st}" for st, n in registry) + ").",
            f"- Source runs: {_n(runs[0])} over {_n(runs[1])} distinct days, {_n(runs[2])} distinct "
            f"sources" + (f", {runs[3]} to {runs[4]}." if runs[3] else ".")]
    status = {_label(r[0]): int(r[1]) for r in q.get("run_status", [])}
    total = sum(status.values())
    out.append("- Run outcomes: " + ", ".join(f"{_n(c)} {s}" for s, c in sorted(status.items()))
               + f" ({_pct(status.get('succeeded', 0), total)} of all runs succeeded; skipped and "
               "rate-limited runs do not count as succeeded).")
    out += [f"- Items fetched {_n(sums[0])}, of which relevant {_n(sums[1])}, new canonical "
            f"{_n(sums[2])}, duplicates {_n(sums[3])}.",
            f"- Stored: {_n(posts[0])} raw payloads, {_n(posts[1])} canonical postings, "
            f"{_n(posts[2])} sightings."]
    h = m.history
    if h.get("nights"):
        out += [f"- Nightly collection ({h['nights']} nights, {h['first']} to {h['last']}): median "
                f"{h['sources_median']} sources, {_n(h['relevant_median'])} relevant and "
                f"{h['new_median']} new postings, {h['tier2_median']} reaching tier 2; "
                f"{_pct(h['source_succeeded'], h['source_runs'])} of {_n(h['source_runs'])} source runs "
                f"succeeded, {h['source_failures']} failed, {h['source_skipped']} skipped."]
    out.append("")

    out += ["## Gates and classification", ""]
    rows = q.get("assess", [])
    if rows:
        out += ["| Assessor | Tier | Assessments | Current (no error) | Errors | Cost | Tokens in | Tokens out |",
                "|---|---|---|---|---|---|---|---|"]
        for a, t, n, cur, err, cost, tin, tout in rows:
            out.append(f"| {_label(a)} | {t} | {_n(n)} | {_n(cur)} | {_n(err)} | {_money(cost)} | "
                       f"{_n(tin)} | {_n(tout)} |")
        llm = [r for r in rows if r[0] == "llm"]
        calls = sum(int(r[2]) for r in llm)
        errors = sum(int(r[4]) for r in llm)
        current = sum(int(r[3]) for r in llm)
        judged = calls - errors
        out += ["", f"- Model calls: {_n(calls)}, of which {_n(errors)} failed (recorded as errors, not "
                f"judgments). Judgments: {_n(judged)}, of which {_n(current)} current and "
                f"{_n(judged - current)} superseded by a later run. Total model cost "
                f"{_money(sum(float(r[5]) for r in llm))}."]
    models = q.get("model", [])
    if models:
        out.append("- Judgments by model: " + "; ".join(f"{_label(name)} {_n(n)}, {_money(c)}"
                                                       for name, n, c in models) + ".")
    buckets = q.get("bucket", [])
    if buckets:
        if any(b not in _OUTCOMES for _, b, _ in buckets):
            raise ValueError("a bucket outcome other than classified, rejected or review; refusing to print it")
        current = {}
        for r in rows:
            current[r[1]] = current.get(r[1], 0) + int(r[3])
        carried = {}
        for t, _, n in buckets:
            carried[t] = carried.get(t, 0) + int(n)
        gaps = [f"tier {t} {_n(current.get(t, 0) - c)}" for t, c in carried.items()
                if current.get(t, 0) != c]
        out.append("- Current assessments that carry a bucket, by tier (bucket names are not published; "
                   "only rejected, review or classified): "
                   + "; ".join(f"tier {t} {b} {_n(n)}" for t, b, n in buckets) + "."
                   + (" Current assessments with no bucket: " + "; ".join(gaps) + "." if gaps else ""))
    ev = m.evidence
    if ev:
        g = ev["gate"]
        out.append("- Committed classification evidence"
                   + (f" ({ev['first']} to {ev['last']}, early sample runs)" if ev["first"] else "") + ": "
                   f"{ev['classify_runs']} runs ({ev['with_reports']} with per-assessor reports, "
                   f"{ev['classify_runs'] - ev['with_reports']} gate-only); {_n(ev['assessed'])} assessed, "
                   f"{ev['failed']} failed, {_money(ev['cost_usd'])}. Gate evaluations across the runs: saw "
                   f"{_n(g['seen'])} (largest single run {_n(ev['largest_gate'])}; repeat runs over the same "
                   f"sample count again, so this is not a count of distinct postings), gated "
                   f"{_n(g['gated'])}, flagged {_n(g['needs_review'])} for review, rejected "
                   f"{_n(g['rejected'])}. Collection summaries committed: {ev['collection_summaries']}.")
    out.append("")

    out += ["## Research and sends", ""]
    res = q.get("research", [])
    if res:
        out.append("- Research runs by status: " + ", ".join(f"{_n(c)} {_label(s)}" for s, c, _ in res)
                   + f"; {_n(sum(int(a) for _, _, a in res))} accepted by the operator for drafting (a "
                   "human decision, not a result).")
    out.append(f"- Pipeline records created to date, in any status including lost, done and abandoned (each "
               f"a company and role; not clients or contracts): {_n(one('engagements')[0])}.")
    s = m.sends
    n = m.nightly
    if s.get("log_days"):
        out.append(f"- Send logs ({s['log_days']} days, {s['first']} to {s['last']}): "
                   f"{_n(s['first_sends'] + s['follow_up_sends'])} sends logged "
                   f"({_n(s['first_sends'])} first sends, {_n(s['follow_up_sends'])} follow-ups), "
                   f"{_n(s['follow_ups_planned'])} follow-up plans logged.")
    if n.get("records_emailed") is not None:
        out.append(f"- Deliverability, from the latest cumulative stats line: {_n(n['records_emailed'])} "
                   f"opportunity records emailed (one per record; follow-ups are not added), "
                   f"{n['records_bounced']} bounced "
                   f"({_pct(n['records_bounced'], n['records_emailed'])} of records emailed). This counts "
                   "records from the first send, not log lines, so it is not comparable with the send-log "
                   "totals above.")
    out.append("")

    out += ["## Job reliability", ""]
    if n.get("reports"):
        out.append(f"- Nightly reports: {n['reports']} ({n['first']} to {n['last']}); "
                   f"nights in that span without a report: {n['nights_without_report']}; the collection "
                   f"job's status line read success on {n['collect_success']} and failed on "
                   f"{n['collect_failed']} of them.")
    if s.get("log_days"):
        out.append(f"- Send logs: {_n(s['ssh_failures'])} log lines report an ssh failure.")
    if n.get("classify_logs"):
        out.append(f"- Classification pass logs kept on the Mac (nightly, reruns and handbacks alike): "
                   f"{n['classify_logs']}.")
    out += ["", "## What this does not say", "",
            "Nothing here is a business outcome. Counts are of work done by the system, taken from its own "
            "tables and logs; the window of each source is stated where it applies. Costs are the per-call "
            "figure the system recorded: $0.00 means none was recorded, not that the work was free.", ""]
    return "\n".join(out)


def assert_clean(text: str) -> None:
    for pattern, what in _FORBIDDEN:
        m = pattern.search(text)
        if m:
            raise ValueError(f"metrics output contains {what}; refusing to write it")


def build(logs_dir: Path, sql_text: str, evidence_dir: Path | None, today: str) -> str:
    m = Metrics(sql=parse_psql(sql_text))
    check_result(m.sql)
    nightly_dir = logs_dir / "leadpipe-nightly"
    for needed in (nightly_dir / "collection-history.csv", logs_dir / "leadpipe-sends"):
        if not needed.exists():
            raise FileNotFoundError(f"metrics need {needed.name} under {logs_dir}")
    m.nightly = nightly_stats(nightly_dir)
    m.history = history_stats(nightly_dir / "collection-history.csv")
    m.sends = sends_stats(logs_dir / "leadpipe-sends")
    if evidence_dir:
        m.evidence = evidence_stats(evidence_dir)
    text = render(m, today)
    assert_clean(text)
    return text


def default_today() -> str:
    return date.today().isoformat()
