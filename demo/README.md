# demo

The scenario runner `gtm demo` (plan ticket B4-3, COV-29). It runs the storyline through the real pipeline on the
staging stack and checks every checkpoint against `scenario.json`. A difference from the world's stated intent is
reported as a finding, not bent into a pass.

Two ways to run it. Against the **VPS staging stack** (COV-65) every step runs, the nightly and the sends included:

```bash
python -m gtm world --out out/world             # the world must be the one on the host: same world hash (below)
python -m gtm demo --world out/world --vps vps \
    --leadpipe-dir <LeadPipe clone at origin/main> --crm-ops-dir <crm-ops clone at origin/main>
```

Against the **local OrbStack stack** (COV-29) it stops after the handoff; the nightly and sends are reported blocked, because
they reach LeadPipe, Twenty and the mail host over ssh and the local stack has no ssh host:

```bash
staging/bin/bootstrap.sh                         # once (see staging/README.md)
python -m gtm demo --world out/world --leadpipe-dir <LeadPipe worktree with .venv> \
    --crm-ops-dir <crm-ops worktree> [--docker-context orbstack] [--state-dir ~/.local/state/gtm-staging]
```

The run writes `out/demo/<UTC stamp>/report.md` (the timeline, which is the evidence) and `report.json`. The exit
code is 0 when every checkpoint passed, 1 when one failed, and 2 when none failed but a step is still blocked.

| Step | What runs | State |
|---|---|---|
| reset | `staging/bin/reset.sh` | runs |
| board | `gtm board-check` | runs |
| collect | `leadpipe run --source <board>`, once for each of the world's twelve sources | runs |
| funnel | `leadpipe funnel backfill`, `funnel gates` | runs |
| classify | per tier: record fixtures from the real prompts, then `leadpipe classify --tier N --fixture` (no model call) | runs |
| review | `fixtures/reviews.json` posted to LeadPipe's review API as `taxman-bulk` (the runner starts that API on 127.0.0.1:8197 against `leadpipe_staging`, and stops it) | runs |
| research | promote each researched posting, dry-run start, `leadpipe research submit` of the fixture (the real validator), accept | runs |
| handoff | crm-ops's `sync.leadpipe_to_twenty` against the staging Twenty; the opportunities and companies are read back | runs with `--crm-ops-dir` |
| nightly | crm-ops `nightly/nightly.py` with `CRM_OPS_PROFILE=staging`, `CRM_OPS_FIXTURES` (the world's contact answers, staged under the engagement ids) and `CRM_OPS_NOW` = day 0 00:45 Central, from `--crm-ops-dir` on this machine, reaching the host over ssh | runs with `--vps` and `--crm-ops-dir` |
| sends | Ready (Taxman's approval, ticked by the runner for each researched contract role with a person's email and a Draft note), then crm-ops `nightly/sends.py` through Mailpit at each planned send time and once a day to day 21 (`CRM_OPS_NOW` stepped), with the two follow-ups crm-ops schedules itself and `fixtures/injections.json` delivered on their days; sixty messages, and every reply, auto-reply and bounce asserted on the timeline in `report.md` and in Twenty | runs with `--vps` and `--crm-ops-dir` |
| record | `gtm.record` writes the world's record into the staging database: 45 days of source runs, every row's date from `history/schedule.json`, and the outcome layer the pipeline keeps in Twenty (replies, auto-replies, bounces, the four calls booked, the follow-up schedule and the second contact at eighteen companies). Then it asserts the whole record against the world's counts | runs |

With `--vps` the runner reaches the host as `ssh <alias>`: LeadPipe's CLI from `/opt/leadpipe-staging/app` with `/etc/leadpipe-staging/env`,
`psql` in `gtm-staging-leadpipe-db`, `reset.sh` and the handoff from the sync root `/opt/twenty-sync-staging`, Twenty's REST API
with that root's env file (the key never reaches this machine), and the staging LeadPipe API and Mailpit through one `ssh -N -L`
tunnel on local ports 18090, 18197, 11025 and 18025 (the OrbStack stack's ports stay free). The host must be running
(`staging/vps/standup.sh start`; the runner starts it if it is down), carry the same world (`world_sha256` of `manifest.json`;
the runner refuses otherwise) and not be inside one of production's windows (collect, backup, the crm-ops nightly: the runner
refuses by the clock alone and never asks about production's units). It only ever names staging paths and refuses production's.
After `reset.sh` it restarts `leadpipe-staging-intel` (the reset dropped its database) and runs crm-ops's `setup_schema`
against the staging Twenty, because the baseline snapshot is as old as its day and the deployed handoff writes newer fields.

The nightly runs with the demo's one change to `nightly.toml` (`NIGHTLY_OVERRIDES`): nothing is picked fresh (`cap = 0`,
`call_pool = 0`). The sends job runs with two changes to `sends.toml` (`SENDS_OVERRIDES`): `follow_ups_auto` is on, so
the two follow-ups go out without a tick the demo has nobody to give, and `pause_bounce_min` is 0, because the world's three
bounces come from one bad day of addresses rather than a drifting list and would otherwise pause the rest of the week. The research step has already taken each researched posting through the real accept and the handoff, so the
nightly adds the contact and the drafts. (With production's `cap = 3` it picks Kilimani Mutual's role, which review corrected to
a salaried one, and finds no research answer for it: a finding, see the PR.) The contact step does five opportunities a run and
Twenty refuses an API key more than 100 requests a minute, so the runner repeats the night (an hour apart on the demo clock, 70 s
apart on the real one) until every handed-off opportunity has its contact. Not covered: follow-up and call
drafts (the fixtures are staged but a follow-up is due only after five business days and needs Taxman's tick) and the day-21
no-reply close (21 business days).

Needs, locally: `pip install -r requirements-intel.txt` in the LeadPipe worktree's venv (the API's fastapi and uvicorn); the
Twenty baseline snapshot `twenty-baseline.dump` (bootstrap writes it to `.state/staging` in the checkout it runs from, or to
`GTM_STATE_DIR` / `--state-dir`: keep it somewhere that belongs to no worktree, for example `~/.local/state/gtm-staging`;
the runner sets `GTM_REQUIRE_BASELINE=1`, so `reset.sh` refuses, before changing anything, when it is missing);
`GTM_STAGING_TWENTY_API_KEY` in `staging/.env`; `--crm-ops-dir` a crm-ops worktree, never the live checkout. The handoff runs
with LeadPipe's venv for `httpx`. With `--vps`: ssh to the host, and `--leadpipe-dir` only supplies
`scripts/record_funnel_fixtures.py` (the staging install ships no `scripts/`; the runner copies it to a scratch folder on the
host and removes it afterwards). The Twenty baseline is the host's own, `/opt/gtm-staging/gtm-platform/.state/staging/`.

If a step cannot start LeadPipe's API the report says why: the local API's output is kept in `leadpipe-api.log` in the run
folder, the host's is the unit's journal. The Twenty read-back follows every page (Twenty returns at most 200 a page).

Findings are reported, not hidden: for example, the two spellings of one company were two Company records in Twenty
until LeadPipe's COV-58 named the engagement after the canonical organization.

No step passes a model key to LeadPipe or crm-ops. The runner strips `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY` and
the others from their environment.
