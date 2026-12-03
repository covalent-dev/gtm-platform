# Reliability lessons

Nine things that went wrong in the production system, what each one showed, the change that was made, and how the change
is checked today. Seven are operating incidents; two (B1-1 and B1-2) are defects found and fixed as the first ticketed
pull requests.

This document is written for a technical reviewer. Every lesson has the same four parts: what happened (dated), what it
showed, the change (a commit hash in the repository it was made in) and how it is checked now. Where the record is thin,
the lesson says so under **Not shown by the record**; it does not fill the gap. No client, contact or employer names, no
addresses and no money figures appear here.

## 0. How to read it

**Citations.** `repo:hash` is a commit, `repo:path` a file; both resolve with `git show <hash>` or `git show
origin/main:<path>` in that repository. The abbreviations are the ones used in [the system definition](system-definition.md).

| Abbreviation | Repository | Checked at (`origin/main`) |
|---|---|---|
| `lp:` | `job-search-automation-agent` (LeadPipe) | `419e5d8` |
| `crm:` | `crm-ops` | `6ff4fb5` |
| `gtm:` | `gtm-platform` | `d871641` |

**Evidence.** Four kinds of source, in this order of weight: the code and tests on `main`; the commit message and diff of
the change; the pull-request text for the two ticketed fixes (B1-1, B1-2); and the operator's decision log, observability
plan and daily handovers, which are kept outside the repositories and are cited by date. A date is the date the source
gives; commit times are Central Time.

**Scope.** The lessons describe engineering judgement, not results. They say nothing about outreach outcomes, and a
figure appears only where a commit, a pull-request text or a decision-log entry states it (for instance a count of
judgments).

**At a glance.**

| # | Lesson | When | Change | Checked by |
|---|---|---|---|---|
| 1 | A stopped Tailscale cut the Mac off and nothing said so → dead-man's switch | 2026-11-08 | `crm:00d74ad`, `crm:1a8e263` | `crm:tests/test_sends.py`; the alert rule is configuration with no test |
| 2 | 4,796 re-judgments in one day → reuse a current judgment | 2026-11-12 | `lp:aed7e7f` | `lp:tests/test_funnel_offline_postgres.py` |
| 3 | DeepSeek credit ran out → stop on an account error, then a fallback | 2026-11-06 | `lp:bd02d95`, `lp:9f343ec`, `crm:6e5cd92` | `lp:tests/test_funnel_classify.py` |
| 4 | The same contact searched twice → a done-marker for every path | listed 2026-11-12; counted 2026-11-13 | `crm:c85f5a1` | none (gap) |
| 5 | Weekend false alarms → compare like with like | from 2026-11-02; fixed 2026-11-09 | `crm:1a8e263` | `crm:tests/test_health.py` |
| 6 | Docker publishes past ufw → bind to loopback | 2026-10-12 (design time, no incident) | `crm:6df7d95` | `gtm:tests/test_compose.py`; no test in the production repositories |
| 7 | Twenty answers bursts with 429 → wait and retry | 2026-10-31 | `crm:10bd991`, `crm:9ac7966`, `crm:95747f3` | `crm:tests/test_leadpipe_to_twenty.py` for one of three |
| 8 | B1-1: call drafts ran before the stats that give them a due date | listed 2026-11-12; fixed 2026-11-17 | `crm:42a01ba` | `crm:tests/test_nightly.py` |
| 9 | B1-2: one company under two spellings became two organizations | listed 2026-11-12; fixed 2026-11-17 | `lp:a3c08e1` | `lp:tests/test_org_aliases_postgres.py` |

## 1. A stopped Tailscale: the Mac cannot report that the Mac is cut off

**What happened.** On Sunday 2026-11-08 Tailscale on the operator's Mac was stopped, twice. The sends job, which runs
every 15 minutes on the Mac and reaches the VPS over ssh, failed with `ssh ... port 22 timed out`. The only trace was one
line in a log nobody reads (observability plan, 2026-11-09/10).

**What it showed.**

- Anything that runs on the Mac cannot report that the Mac is off, asleep or cut off. The alarm has to be raised from the
  other side, the VPS, on the absence of a signal.
- A job that fails the same way every 15 minutes needs one alert per outage, not one per run.
- The page that shows the state cannot depend on what it reports on. The decision (2026-11-09) was to serve the status
  page behind the review UI's basic auth rather than over Tailscale: "a page that needs Tailscale fails exactly when
  Tailscale is the thing that broke".

**Change.**

- `crm:00d74ad` (2026-11-09, 09:40): a sends run that cannot reach the VPS alerts once per outage and again every four
  hours (`outage_alert`, `OUTAGE_REMIND` in `crm:nightly/sends.py`). Only a lost connection counts as an outage (ssh exit
  255 or a connection timeout); any other failure is not suppressed.
- `crm:1a8e263` (2026-11-09, 21:40): a Mac job (`crm:nightly/observe.py --fast`, every five minutes under launchd) pushes
  `auto_mac_heartbeat_timestamp_seconds` to the VPS together with the state of what the Mac depends on (Mail, Tailscale,
  Brave, the awake guard). Prometheus and Grafana run on the VPS. The rule `mac-silent`
  (`crm:observability/grafana/provisioning/alerting/rules.yml`) fires when the heartbeat is more than 30 minutes old, and
  treats a missing metric (`noDataState: Alerting`) as firing, so a heartbeat that never arrives is an alert, not silence.

**How it is checked now.** `crm:tests/test_sends.py::test_an_outage_alerts_once_then_every_four_hours` and
`::test_only_a_lost_connection_counts_as_an_outage` cover the sends alert. `crm:tests/test_observe.py` covers how the
metrics are formed. The heartbeat rule itself is provisioned configuration and no test fires it.

**Not shown by the record.**

- The alert mail. The observability plan (2026-11-10) records the sending mailbox's login as not yet placed on the VPS and
  an alert email as not verified end to end, and the plan for this proof (items A10 and C6) still lists finishing it. The
  rule exists; mail delivery is the unfinished part.
- A live test of the switch (stopping the Mac's job and watching the rule fire) is not recorded.
- How long either 11-08 interruption lasted.

## 2. The 4,796-judgment re-judge storm

**What happened.** Classification asks a model for a judgment of each posting. Until 2026-11-12 a posting was skipped only
when the hash of its whole prompt (text, prompt key, version, model) equalled the hash of its current judgment. Since
2026-10-18 (`lp:55705b7`) each prompt carries the operator's review decisions on the most similar postings, and the
rubric's prompt version has been part of the hash since the classifier was added (`lp:7a6308b`, 2026-09-25). So a decision
made anywhere in the Review queue, and every rubric bump, changed prompts. On 2026-11-12 the rule re-judged most of the
Review queue every night and all of it after the rubric moved to v5: 4,796 judgments that day, which timed out unapplied
(`lp:aed7e7f`, commit message; the 2026-11-12 handover adds that the run published no classifications after the
three-hour fallback timeout). The work was running on the Claude fallback because DeepSeek was out (lesson 3), so it
spent the operator's Claude plan allowance; the decision log for the same day records that week's usage spike as the
classification fallback.

**What it showed.**

- A reuse key that includes inputs which move for reasons unrelated to the row (a review elsewhere in the queue, a rubric
  bump) turns each of those moves into a full re-run. The 2026-10-18 change had bounded the churn to similar postings but
  a rubric bump still touched everything.
- The cost lands at the worst moment: a re-run of the whole Review queue on the Claude plan fallback, and a timeout that
  throws the work away.

**Change.** `lp:aed7e7f` (2026-11-12, 10:16): a row with a current successful judgment at that tier is not judged again.
`LEADPIPE_REJUDGE=1` restores the exact-prompt rule for a single run. Two earlier pieces make the reuse safe: a failed
judgment is never reused (`current_input_sha` requires `error IS NULL`, `lp:bd02d95`), and a judgment made by one
provider is reused by another, so a fallback handback does not redo finished work (`reuse_models`, `lp:bd02d95`).

**The trade-off the change takes.** A judgment is no longer refreshed when the review decisions or the rubric move, unless
a run sets `LEADPIPE_REJUDGE=1` or passes `classify --reclassify`. The commit chooses cost over freshness; nothing
schedules either.

**How it is checked now.** `lp:tests/test_funnel_offline_postgres.py::test_judged_rows_are_not_rejudged_when_their_prompt_drifts`
changes a posting after it is judged and asserts that no request is made, then sets `LEADPIPE_REJUDGE=1` and asserts that
a request is made. `::test_error_assessment_is_not_reused` asserts that a failed judgment is retried.

**Not shown by the record.**

- What the storm cost, in tokens or plan percentage: the repository holds no such figure. The number 4,796 comes from the
  commit message and the docstring of the same commit. The decision log (2026-11-12) gives 3,479 tier-2 rows that day for
  the same spike; the record does not break the 4,796 down further or reconcile the two.
- The all-or-nothing publish that lost the work. The 2026-11-12 handover lists it among the incident defects still to
  check. `lp:aed7e7f` shrinks what is re-run but does not change how a run publishes; the plan defers a chunked publish
  (B1-3, epic C).

## 3. DeepSeek credit exhaustion: stop on an account error, then fall back

**What happened.** By 2026-11-06 the DeepSeek balance had run out. Requests came back with HTTP 402 and classification was
killed that day (decision log, 2026-11-07). The classifier treated every HTTP error as a failure of one row, to be retried with
waits, so an empty balance was retried for every row of the pass, inside the collect unit's time budget. Collection alone
took 110 minutes that day against a 7,200-second limit (`lp:bd02d95`, comment on the unit file).

**What it showed.**

- An account-wide error (no credit, key refused) is not a property of the row. Retrying it per row multiplies the failure
  and spends a time budget the rest of the run needs.
- A failure must never be stored as a judgment under the input hash, or it is reused as one.
- A fallback has to exist before it is needed, and it has its own cost: the one chosen here ran straight into lesson 2.

**Change.**

- `lp:bd02d95` (2026-11-06, 11:20): HTTP 401, 402 and 403 raise `ProviderAccountError` on the first request, and the error
  is re-raised instead of being handled as a row error. Classification and its Moves snapshot already ran in one
  transaction, so the error rolls both back; the command prints a diagnostic without the response, the URL or the headers
  and exits 1. Transient errors (429, 500, 503) still retry. The collect unit's
  timeout goes from 7,200 seconds to four hours. The same commit adds a workstation fallback runner and a systemd drop-in
  that keeps collection, report and backfill running while classification is logged as pending.
- `lp:9f343ec` (2026-11-06): the fallback becomes Claude Haiku by default instead of Codex. `lp:d33d86f` (2026-11-06) retries a
  failed classification batch once. `lp:4677811` (2026-11-07) sends a batch's shared rubric once, not once per row.
- `crm:6e5cd92` (2026-11-07) adds a nightly step that judges that night's rows on Haiku after collection while DeepSeek is
  out. `crm:2cc0869` (2026-11-07; its title also places the step before the health check) changes `crm:nightly/health.py`
  so that no `act` alarm is raised while classification is pending; the test
  `crm:tests/test_health.py::test_no_act_while_classification_has_not_run_is_not_an_alarm` holds that.
- Handback: the runner hands back to DeepSeek by itself once credit returns (decision log, 2026-11-07). The operator topped
  the account up and classification ran on DeepSeek again from the night of 2026-11-13 (decision log, 2026-11-13).
  Top-ups stay the operator's decision (decision log, 2026-11-15).

**How it is checked now.** `lp:tests/test_funnel_classify.py::test_account_errors_stop_after_one_request_without_exposing_response`
runs for 401, 402 and 403: one request, no sleep, and a secret placed in the response and URL is absent from the message.
`::test_transient_http_errors_still_retry` runs for 429, 500 and 503. `lp:tests/test_funnel_offline_postgres.py` covers the
replay of judgments made elsewhere.

**Not shown by the record.** How many requests the old behaviour made before it was killed, and how long classification
had been failing before 2026-11-06. The dates of the outage are the ones in the decision log (balance out on or before
2026-11-06, handback 2026-11-13).

## 4. Duplicate contact searches

**What happened.** The 2026-11-12 handover already lists "duplicate contact searches" among the incident defects still to
check, without saying what caused them. The one quantified occurrence is the nightly that ran at 00:45 on 2026-11-13:
records that the nightly had itself accepted went to contact finding twice: once in the step for tonight's accepts, and again in the step that picks up accepts the operator
made by hand. The second step reads an opportunity list fetched before the contact write, and the file of engagements
already tried had not been updated by the first step. The result was five repeat contact sessions (`crm:c85f5a1`, code
comment: "11-13: five repeat Sonnet sessions"). The decision log (2026-11-13) counts them among the sessions behind that
night's rise in plan usage, together with nine Opus research runs, and records the repeat as a bug.

**What it showed.** A step that spends model sessions needs a done-marker written by every path that does the work. Two
passes over overlapping sets, with a shared record that only one of them updates, repeat work silently. In the record the
repeat surfaces as a line in a handover and as a rise in a usage meter, not as an error.

**Change.** `crm:c85f5a1` (2026-11-13, 09:49): the engagements handled in the accepts-tonight step (accepted and not
skipped) are written into `contact_tries.json` before the manual-accept step reads it, so that step skips them. The same
commit tells contact sessions to run one shell command per call, because a refused compound command wastes the session.

**How it is checked now.** It is not. The commit changed `crm:nightly/nightly.py` and `crm:nightly/contact.md` and added
no test; the existing tests (`crm:tests/test_nightly.py`) cover `manual_accepts`, which picks engagements given a tried
set, not the step that fills the set. No alarm covers a repeat either.

**Not shown by the record.** How many nights repeated and how it was first noticed (the handover line above is the
earliest record, and it gives no count), and the share of the 2026-11-13 night's usage that the five sessions account for
(the decision log gives the night's total, not theirs).

## 5. Weekend false alarms: compare like with like

**What happened.** On 2026-11-02 (`crm:8405055`) the nightly gained a collection-health check, after the Funnel had gone
two nights without an `act` posting and nothing said so. It compared last night with the median of the seven nights before
at several levels (sources run, relevant and new postings, `act` rows). It alarmed when a level fell well under that
median (sources under 90% of it, relevant or new postings under half) or when no `act` posting appeared two nights
running. Collection starts at 04:10
UTC, which is 22:10 the evening before in Central Time, so the rows dated Sunday and Monday are the Saturday-evening and
Sunday-evening runs. Those always dip: new postings 36–90 against 115–300 on other nights, `act` 0–3 (docstring of
`crm:nightly/health.py`, the operator 2026-11-09). Against a seven-night median that is a drop, so the alarm fired on the
weekend (`crm:1a8e263`, commit message).

**What it showed.** An alarm that fires on a normal pattern teaches its reader to ignore it, and the one that matters
arrives unread. The baseline needs the same seasonality as the thing it judges. The opposite error is as real: the day
after the check went live, `crm:dd09b14` (2026-11-03) had to add an alarm for a source that had read pages as a visitor
since at least 2026-10-31 while every run still counted as succeeded, so the check never saw it.

**Change.** `crm:1a8e263` (2026-11-09): `health.baseline` judges a weekend-evening run against the last four
weekend-evening runs, and every other run against the last seven of its own kind. With fewer than three like nights (a
new history) it falls back to all the recent nights. Two quiet weekend nights in a row no longer count as "no `act`
postings two nights running". Neighbouring noise controls: sources the operator decided to leave broken are listed but
raise no alarm (`crm:00d74ad`, `crm:97649d3`); one throttled or broken source is listed in the report instead of being
pushed, while a spread of them still alarms (`crm:9c346c5`, 2026-11-11).

**How it is checked now.** `crm:tests/test_health.py`: `test_which_rows_are_weekend_evening_runs`,
`test_a_normal_weekend_dip_raises_nothing`, `test_the_same_dip_on_a_weekday_row_is_an_alarm`,
`test_a_weekend_run_far_below_its_own_kind_is_still_an_alarm`,
`test_with_too_little_history_every_recent_night_is_the_baseline` and
`test_weekday_rows_use_the_last_seven_weekday_nights`. The third and fourth are the ones that keep the new baseline from
hiding a real fault. The status page's collection band uses the same function (`crm:README.md`).

**Not shown by the record.** A count of the false alarms that actually fired. The check went live on 2026-11-02, so the
record cannot show more than one weekend of them before the change; the "every Sunday and Monday" of the commit message
describes the pattern in the backfilled history.

## 6. Docker publishes past ufw: bind to loopback

**What happened.** Nothing went wrong in production, and the record shows no exposure. The lesson was applied when the
stack was first written. Twenty's upstream compose file publishes its server on `3000:3000`. As the header of the
compose file puts it, "Docker publishes ports past ufw", so that mapping would serve plain HTTP on the public address
whatever ufw says (`crm:6df7d95`, 2026-10-12).

**What it showed.** A container's published port is governed by Docker, not by the firewall the operator configured. The
safe default is to publish nothing beyond loopback and let one terminating reverse proxy be the only way in.

**Change.**

- `crm:6df7d95` (2026-10-12): Twenty's server is published as `127.0.0.1:3000:3000` and nginx terminates TLS in front of
  it. The difference from upstream is the first item in the file's list of differences. `crm:19e9d2e` (same day) states the
  rule in the README.
- It was already the practice for LeadPipe's database: `lp:ab7edd7` (2026-09-14) publishes it on `127.0.0.1:5433` and the
  compose file says "it publishes no port beyond loopback".
- The status stack repeats it (`crm:1a8e263`): Prometheus listens on `127.0.0.1:9090`, Grafana on `127.0.0.1:3100` and
  node-exporter on `127.0.0.1:9100`, with nginx the only way in.
- The staging stack keeps it as a rule (`gtm:23e1796`, `gtm:AGENTS.md`) and as tests (below).

**How it is checked now.** In this repository `gtm:tests/test_compose.py::test_every_service_is_isolated` (added in
`gtm:0784804`) fails if any staging service publishes a port whose host address is not `127.0.0.1`, and
`gtm:staging/vps/standup.sh` makes the same check on the resolved compose configuration before it brings the stack up
(`check_compose_contract`, `gtm:7a9ce34`, tested in `gtm:tests/test_standup.py`). A search of the tests of both production repositories finds no equivalent: their compose
files carry the rule in a comment.

**Not shown by the record.** Any external port check of the production host, and any incident in which a port was
exposed. The mechanism is the one the compose file states; this document does not add to it.

## 7. Twenty answers bursts of writes with 429: wait and retry

**What happened.** Twenty rate-limits bursts and answers HTTP 429. Three clients got a wait-and-retry on the same day,
2026-10-31, in the three commits that added the nightly research runner, the new outreach measure fields and the
backfill that fills them: the nightly's
`twenty()` (`crm:10bd991`: up to six tries, waits of 15, 30, 45… seconds), the handoff client
(`crm:9ac7966`: five retries, the wait doubling from 2 seconds, `Retry-After` honoured, each wait capped at 60 seconds),
and schema setup (`crm:95747f3`: five retries, doubling from 2 seconds).

**What it showed.** A 429 is the service asking for less speed, not a failure of the request. A client that treats it as
an error turns a burst into a failed step. The wait must grow, must be bounded, and must end in a clear error instead of an
endless loop (the nightly raises "still HTTP 429 after 6 tries").

**Change.** The three commits above. The handoff client is the careful one: it takes the larger of the server's
`Retry-After` and its own doubling wait, and it stops after `RETRIES`.

**How it is checked now.** For the handoff client only: `crm:tests/test_leadpipe_to_twenty.py::TestRateLimit` asserts the
waits `[3.0, 4.0]` for a 429 with `Retry-After: 3` followed by a 429 without one, and asserts that it gives up after the
last retry. The nightly's and the schema setup's retries have no test.

**Not shown by the record.** The first 429, its date, or which step failed because of it. The commits do not say a failure
prompted them; the timing (a new overnight runner, and new fields with a backfill that write many records) is consistent
with a burst but is not recorded as the cause. The three implementations differ: the nightly's wait is linear and ignores `Retry-After`.

## 8. B1-1: call drafts ran before the stats that give them a due date

**What happened.** The nightly picks the opportunities to draft calls for by `callDue <= next business day`. The step
that writes `callDue` and the call window into Twenty is stats. Stats had been moved to the end of the night on
2026-11-01 so that new call-pool records get their Call due (`crm:724e948`). The call-draft step arrived on 2026-11-06
(`crm:d374c92`) and, as COV-15 found, ran before `report()` called `stats_line()`. A record that entered the call pool
that night therefore had no `callDue` when the drafts were chosen, and got no draft and no window on its first call day
(`crm:42a01ba`, PR text). Nothing failed; the draft was simply missing.

**What it showed.** An ordering dependency between two steps that nothing enforces breaks silently when a step that
depends on the first is added ahead of it. The symptom was an absence, which is the hardest kind to notice.

**Change.** `crm:42a01ba` (COV-15, merged 2026-11-17): a new `stats_then_call_drafts` runs `stats_line()` once, keeps the
result and then runs the call drafts; `report(stats_result=...)` reuses that result instead of running stats a second
time. A side effect is recorded in the PR: a stats exception (for instance the 600-second ssh timeout) used to fail
`report()` and send no push; now it degrades to "stats unavailable", the drafts still run and the push still goes out.

**How it is checked now.** `crm:tests/test_nightly.py::TestStatsBeforeCallDrafts` (five tests): stats runs before the
drafts; a stats failure still drafts; a `Stop` inside the drafts keeps the stats result; `report(stats_result=...)` does
not call `stats_line` (it fails the test if it does); `report()` without a result still runs stats. The Opus review of the
PR found no defect, and noted that no test drives `main()` itself, so the wiring is checked by reading.

**Not shown by the record.** How many records were hit. The earliest record of the defect is the 2026-11-12 handover,
which lists "call drafts generated before new call dates" among the incident defects still to check. The change is on the
Mac checkout (as of 2026-11-21 the live checkout is at `crm:01f0cef`, which contains it), but the check the PR asks for
after deploy (a "Call draft" section on the first call day of a new call-pool record, and one Stats line) is not recorded
as done in the handovers. The by-hand mode `nightly.py --call-drafts` still runs without stats, as the PR says.

## 9. B1-2: one company under two spellings became two organizations

**What happened.** An organization's id is a hash of its domain, or of its normalized name when there is no domain. The
normalized name kept its spaces, so the same company under two spellings became two organizations, each carrying its own
engagement. Merging the two rows by hand did not hold: the nightly backfill derived the id from each posting again, found
no row under the retired id and inserted it back (`lp:docs/adr/0001-organization-aliases.md`, accepted 2026-11-17).

**What it showed.** An identity key that depends on how a string happens to be spelled will split one entity into two,
and a merge that only edits rows will be undone by the next job that re-derives the key. A merge has to leave a record that
the deriving code consults.

**Change.** `lp:a3c08e1` (COV-16, merged 2026-11-17).

- Migration `0020_organization_aliases.sql`: `organization_aliases(alias_org_id → org_id)`, with the foreign key
  `ON UPDATE CASCADE`, and an index on the space-less name.
- `OrganizationDirectory.resolve` (`lp:src/leadpipe/funnel/organizations.py`) is the one place a company is mapped to an
  organization, used by the backfill and by the API's company-lead creation. Order: the derived id exists (existing ids
  never move); an alias; the organization that holds the posting's domain; the single organization with the same name apart
  from spaces; otherwise a new organization. Two domains under one name are two companies and never match; several
  candidates are ambiguous and match nothing.
- `refine_organizations` groups by the space-less name and folds a group that carries at most one domain. The survivor
  keeps its own id, the retired id becomes an alias, and routes, opportunities, an opt-out and notes move with it.
  `plan_organization_merges` is the read-only form of the same rule.
- Before the deploy, the real planner ran on a read-only copy of the production organizations in a throwaway database and
  produced a report: of 3,296 organizations, seven groups would fold, and a second run folded none. Seventeen more groups
  share a name apart from spaces but carry different domains and were left alone by design. Nothing was written to
  production.

**How it is checked now.** `lp:tests/test_organizations.py` (the resolver, no database) and
`lp:tests/test_org_aliases_postgres.py` (fold, survivor id, aliases, a rerun is a no-op, opt-out and routes follow, alias
chains, dry run, domain uniqueness across posting orders, name stability) run in CI against Postgres. The PR records a
negative control: with the resolver reduced to the old derivation, three of the new database tests fail. The Opus review
ran twice and its real findings (a domain-less match that created a second row for a domain; a board's name overwriting
an organization's name and moving the match key; a fold that kept only one side's notes) were fixed.

**Not shown by the record.**

- The date of the first duplicate or of the first failed manual merge. The earliest record is the 2026-11-12 handover,
  which lists the duplicate accepted entries for one company under two spellings among the defects still to check.
- Production verification. The change was deployed on 2026-11-20 as part of `lp:419e5d8` (handover, 2026-11-20), and the
  check that a nightly backfill after the deploy recreates no duplicate was still to be made at the 2026-11-21 standup.
  This document does not claim it.
- The two Twenty company records for that pair: the 2026-11-20 handover leaves them for the operator to merge by hand.
  Which of the two engagements to close also stays the operator's decision.
- Review coverage. The PR says its last change (the name guard and the notes join) had not had a third review.
- Folding organizations that differ only by a `www.` or a careers subdomain was left out as a separate follow-up
  (`lp:docs/adr/0001-organization-aliases.md`).

## 10. What carries over

- **Put the alarm where the failure cannot take it down** (lesson 1): a signal that stops arriving is evidence; a status
  page behind the thing it watches is not.
- **Key reuse on what changes the answer, nothing more** (lesson 2): a prompt that includes moving context makes every move
  a re-run. Decide explicitly when a stored answer is allowed to go stale.
- **Separate account errors from row errors** (lesson 3): stop the run on the first, retry the second, and never store a
  failure as a result.
- **A fallback is a system with its own cost and its own end** (lessons 2 and 3): it needs a handback and a meter.
- **Every path that does costly work writes the done-marker** (lesson 4).
- **Compare like with like, and test the opposite error too** (lesson 5): a baseline that stops a false alarm must still
  fire on a real drop.
- **Publish nothing beyond loopback by default** (lesson 6): treat the container runtime's port publishing as outside the
  firewall.
- **Treat a rate limit as a normal reply** (lesson 7): bounded, growing waits, honour the server's hint, fail clearly.
- **Write down the order of dependent steps and test it** (lesson 8; the wiring through `main()` is still checked by
  reading) and **make a merge survive the next derivation** (lesson 9).

## 11. Open items the record shows

These are observations from writing this document, not tickets.

1. The Grafana alert mail is unfinished (plan items A10 and C6); no recorded test fires the heartbeat rule.
2. The duplicate contact search fix has no regression test and no alarm.
3. The 429 policy exists three times and is tested once; the nightly's retry is linear and ignores `Retry-After`.
4. No test asserts loopback binding in the production compose files.
5. The post-deploy checks for B1-1 and B1-2 are not recorded as done in the sources read.
6. A reused judgment is never refreshed unless a run sets `LEADPIPE_REJUDGE=1` or passes `--reclassify`; nothing schedules
   either.
7. `nightly.py --call-drafts` by hand still runs without stats.
8. Classification still publishes all or nothing: the 2026-11-12 handover lists it as a defect, and the plan defers a
   chunked publish (B1-3, epic C).
