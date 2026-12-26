# System definition

What the system is made of, where each part runs, which parts are custom engineering and which are third-party,
how data moves between them, and what the staging demo executes against what it only illustrates.

This document is written for a technical reviewer. Every claim about behaviour is tied to a file in one of the four
repositories; a claim that could not be checked against code is listed in [section 9](#9-claims-not-verified-against-code),
not stated as fact. The prose is deliberately free of business results, client names, hostnames and addresses.

## 0. How to read it

**Paths.** A citation is `repo:path`, with the repository abbreviated and the path relative to its root.

| Abbreviation | Repository | Checked at (`origin/main`) |
|---|---|---|
| `lp:` | `job-search-automation-agent` (LeadPipe) | `68e6dc4` |
| `crm:` | `crm-ops` | `0d1614b` |
| `gtm:` | `gtm-platform` | `03ca688` |

**Since written (2026-12-03):** the nightly and the sends job moved from the operator's Mac (launchd) to the VPS
(systemd) in COV-43, COV-44 and COV-46, and mail goes over SMTP/IMAP (COV-42) instead of Apple Mail. Sections 1 and
3.2-3.3 still describe the Mac; the steps and code paths are otherwise the same.

The code was read from those commits, not from the working checkouts. Where a README and the code disagree the code
wins and the disagreement is recorded in [section 8](#8-documentation-that-disagrees-with-the-code).

**Classification.** Every component carries one of three labels.

| Label | Meaning |
|---|---|
| **Custom** | Written for this system. This is the engineering being shown. |
| **Third-party** | Used as shipped or configured, and credited as such. Not claimed as part of the product. |
| **Supporting** | Infrastructure the system sits on. Described so the picture is complete, not claimed as the product. |

**Demo status.** Each part is tagged with how the staging demo treats it (the meaning of the tags is in
[section 7](#7-what-the-demo-executes-and-what-it-illustrates)): **Executed** (real code, synthetic data), **Fixture**
(real interface, canned input) or **Illustrated** (shown from production in aggregated or redacted form only).

## 1. The system in one page

Four pieces. Three run in production; the fourth builds and drives a copy of them on synthetic data.

The same picture, colour-coded by custom vs third-party and overlaid with the demo treatment, is
[`docs/diagrams/architecture.svg`](diagrams/architecture.svg) (source: `docs/diagrams/architecture.excalidraw`).

```
 job boards and feeds                                      the operator
        │                                                       │
        ▼                                                       │ review, accept, ready, approve
 ┌──────────────────────── LeadPipe (VPS) ───────────────┐      │
 │ connectors → raw + canonical postings (Postgres)      │      │
 │   → funnel backfill → tier-0 gates → tier-1/2 model   │◄─────┤  intel UI (React) over the API
 │   classification → review loop → research → engagement│      │
 └───────────────┬──────────────────────▲────────────────┘      │
                 │ research / engagement│ withdraw closes       │
                 │ read (HTTP, loopback)│ + feedback (HTTP)     │
                 ▼                      │                       ▼
 ┌──────────── crm-ops, VPS part ───────┴───┐        ┌──── Twenty CRM (VPS, Docker) ────┐
 │ handoff · closes · stats · recorders     │◄──────►│ companies, people, opportunities, │
 │ (systemd timers, Python)                 │ REST / │ notes, custom fields, views       │
 └──────────────────────────────────────────┘ GraphQL└──────────────────▲───────────────┘
                                                                         │ REST over ssh
 ┌──────────── crm-ops, Mac part (launchd) ────────────────────────────┐ │
 │ nightly: pick → claude -p research → submit → accept → handoff →    ├─┘
 │          contact → call and follow-up drafts → report                │
 │ sends: plan slots → send through Apple Mail → record → bounces,     │
 │        replies, follow-ups     observe: metrics push to the VPS     │
 └─────────────────────────────────────────────────────────────────────┘

 gtm-platform: synthetic world generator → demo board (nginx) → collected by LeadPipe;
               staging Compose stack (Twenty, Postgres, Mailpit) that crm-ops's staging profile drives
```

| Component | Label | Where it runs | Main repo location |
|---|---|---|---|
| LeadPipe collection, funnel, research, API and UI | Custom | VPS, systemd | `lp:src/leadpipe/`, `lp:intel/` |
| crm-ops, VPS side: handoff, closes, stats, recorders, schema scripts | Custom | VPS, systemd timers | `crm:sync/`, `crm:schema/`, `crm:systemd/` |
| crm-ops, Mac side: nightly orchestration, sends, status push | Custom | Operator's Mac, launchd | `crm:nightly/` |
| Observability stack configuration and dashboard generator | Custom (configuration of third-party tools) | VPS | `crm:observability/` |
| gtm-platform: world generator, board check, staging definition | Custom | Developer machine or VPS, on demand | `gtm:src/gtm/`, `gtm:staging/` |
| Twenty CRM | Third-party | VPS, Docker Compose | `crm:docker-compose.yml` (image `twentycrm/twenty`) |

### 1.1 Data flow, stage by stage

Each stage names who writes, where the record lives, and the evidence.

| # | Stage | Writer | Record | Evidence |
|---|---|---|---|---|
| 1 | Collect | LeadPipe connectors via the pipeline | Raw payloads, canonical postings, sightings, `source_runs` (Postgres) | `lp:src/leadpipe/pipeline.py`, `lp:src/leadpipe/storage.py` |
| 2 | Backfill | `leadpipe funnel backfill` | `organizations`, `opportunities` | `lp:src/leadpipe/funnel/backfill.py` |
| 3 | Gate and classify | Tier 0 gates, then the classifier (DeepSeek or a fixture) | Gate rows, assessment rows, bucket and status on the opportunity, a Moves snapshot | `lp:src/leadpipe/funnel/gates.py`, `lp:src/leadpipe/funnel/classify.py` |
| 4 | Human review | The operator, through the UI and API | Review rows that feed later prompts; placements and moves | `lp:intel/api/main.py`, `lp:src/leadpipe/funnel/moves.py` |
| 5 | Route and research | The nightly (Mac) through the API and CLI, or an agent or DeepSeek | A route and engagement; an `engagement_research` row with a schema-validated result | `lp:src/leadpipe/research.py`, `crm:nightly/nightly.py` |
| 6 | Accept | The nightly or the operator | Engagement moves to `lead.researched` with history and an event | `lp:intel/api/research.py` |
| 7 | Handoff | crm-ops sync (VPS) | Twenty Company, Opportunity (Researched), research Note, draft Notes; a state file records what was handed off | `crm:sync/leadpipe_to_twenty.py` |
| 8 | Contact | A second agent session, then the recorder | Person as Point of Contact, Contact result, named draft | `crm:nightly/contact.md`, `crm:sync/record_contact.py` |
| 9 | Schedule | Stats, then the nightly | Call due, call window, call drafts; follow-up drafts | `crm:sync/stats.py`, `crm:nightly/nightly.py` |
| 10 | Approve | The operator in Twenty | Stage Ready; ticks on Send reply and Send follow-up | `crm:nightly/sends.py` |
| 11 | Send | Sends job (Mac) through the mail transport | A sent message; stage Sent, send date, follow-up due, a "Sent:" note | `crm:nightly/sends.py`, `crm:nightly/transport.py` |
| 12 | Observe replies and bounces | Sends job | Replied stage and note, Bounced reply type, a send pause after repeated bounces | `crm:nightly/sends.py` |
| 13 | Close | Stats (no reply 21 business days after the send; a call-pool record after three unanswered dials, unless an email draft has an address); closes job (Withdrew) | Closed stage; for Withdrew, a route action or a feedback row in LeadPipe | `crm:sync/stats.py`, `crm:sync/twenty_closes.py` |

Control flows one way except step 13's write-back and the research feedback it feeds, which is why a handed-off record is
owned by Twenty and never rewritten by the scheduled handoff (only a manual `--refresh` pushes one again).

## 2. LeadPipe

A collection funnel and engagement-research service: it collects job postings into one deduplicated store, sorts them
with deterministic rules and a model, lets a human review the sort, researches the postings that are worth acting on,
and carries each through an engagement lifecycle. Language is Python 3.11+ (`lp:.github/workflows/ci.yml`), storage is
PostgreSQL via SQLAlchemy and `psycopg` (`lp:requirements.txt`), and the UI is React (`lp:intel/web/package.json`).

### 2.1 Source registry and connectors (Custom)

- **Sources are data.** `lp:registry/sources.json` lists each platform with its type, acquisition method, cost model and
  integration status; `lp:src/leadpipe/registry.py` loads it and mirrors it into Postgres, so the code carries no source
  list. Acquisition methods are `existing-platform`, `official-api`, `connector`, `custom-scraper` and `research-only`;
  integration statuses are `integrated`, `planned`, `blocked` and `retired` (`lp:src/leadpipe/registry.py`).
- **One contract.** A connector declares an identity, fetches batches and maps each posting to a `RawPosting` that keeps
  the source's original payload verbatim; it never touches the database (`lp:src/leadpipe/connectors/base.py`,
  `lp:docs/stack/connector-contract.md`). Three kinds exist: registry-configured mechanics (`feed`, `jsonld`, `html`,
  `public-board`, `workable-marketplace`; `lp:src/leadpipe/connectors/configured.py`) and the ATS APIs, dedicated classes
  in `lp:src/leadpipe/connectors/`, and `research-only` entries with no connector at all.
- **Compliance gates the method.** A `research-only` source is refused when its connector is built rather than skipped
  quietly (`lp:src/leadpipe/connectors/__init__.py`). Connector choice is gated on the source's `robots.txt`: the check is
  made when a source is added and recorded per source in the registry's `api_terms`, not fetched at run time
  (`lp:docs/stack/connector-contract.md`, section "Compliance is part of the contract").
- **Third-party libraries and services used by connectors.** `httpx` for HTTP (`lp:src/leadpipe/http.py`), FlareSolverr
  for sources behind a JavaScript challenge (`lp:src/leadpipe/http.py`, a client of a separately run service), Playwright
  for pages that need rendering (`lp:src/leadpipe/connectors/public_board.py`) and `python-jobspy` for two search surfaces
  (`lp:src/leadpipe/connectors/jobspy_boards.py`, pinned in `lp:requirements.txt`).
- **The demo's two sources** are a `jsonld` source and a `feed` source whose entries live in a generated demo registry
  (`gtm:world/README.md`); the connector code is the same code production runs.

### 2.2 Collection, normalization and deduplication (Custom)

- `lp:src/leadpipe/pipeline.py` runs each integrated source (a thread pool, `DEFAULT_MAX_WORKERS = 4`), applies the
  registry's rate-limit and proxy settings, streams batches into storage and writes one `source_runs` row per source with
  fetched, relevant, filtered, new and duplicate counts and any error. A source that cannot run is recorded `skipped`
  with the reason.
- `lp:src/leadpipe/normalization.py` turns a source's shape into canonical fields. It records facts, never judgments;
  an unstated field stays null. A relevance filter drops postings whose title and description carry none of its terms.
- `lp:src/leadpipe/storage.py` writes raw payloads, canonical postings and sightings. **Cross-source and cross-country
  deduplication** key on `identity_key` (normalized company plus normalized title); the country and source lists
  accumulate on one canonical row and every sighting is still recorded.
- Schema is numbered SQL in `lp:src/leadpipe/migrations/` applied by `leadpipe migrate`/`init`; `lp:src/leadpipe/read_views.sql`
  is the read interface the next stage uses.

### 2.3 The funnel: backfill, gates, classification (Custom, with one third-party model API)

1. **Backfill** (`lp:src/leadpipe/funnel/backfill.py`). Reads canonical postings through `v_canonical_postings`, writes
   one `organizations` row per company and one `opportunities` row per posting. It is idempotent: its upserts update facts
   only, never a bucket, status or gate result. Organization identity is `sha256(lower(coalesce(domain, name_normalized)))`
   with alias, domain and space-insensitive-name resolution before a new row is made
   (`lp:src/leadpipe/funnel/organizations.py`).
2. **Tier 0, deterministic gates** (`lp:src/leadpipe/funnel/gates.py`). Pure functions over a posting. Eleven gates run in
   a fixed order (`GATE_ORDER`): `data_complete`, `duplicate`, `excluded_role`, `noise_rule`, `workplace`,
   `onsite_or_clearance`, `geography`, `regulated_data`, `employment_type`, `posting_age`, `compensation_floor`. Each
   returns `pass`, `fail` or `unknown`. An `unknown` on a hard gate sends the opportunity to review; it never passes and
   is never silently rejected. Some failures route rather than reject: explicit contract wording files the posting as an
   explicit contract, and regulated data sends it to review. The last two, `posting_age` and `compensation_floor`, are
   signals: their outcome changes a score and never a status. Noise
   rules are rows in `funnel_noise_rules`, and a rule that fails to compile stops the run loudly
   (`lp:src/leadpipe/funnel/backfill.py`, `NoiseRuleError`).
3. **Tier 1 triage and tier 2 assessment** (`lp:src/leadpipe/funnel/classify.py`, `lp:src/leadpipe/funnel/rubrics.py`).
   Tier 1 decides from the title, company, country, employment and workplace type and the first 1,800 characters of the
   description (`TRIAGE_DESCRIPTION_CHARS`) whether a gate survivor merits a deep pass; tier 2 sees up to 24,000
   characters and emits atomic categorical judgments only, with composites computed in SQL. A
   response that fails to parse becomes an assessment row with `error` set, not a dropped opportunity, and no regex
   salvage is attempted.
4. **Model providers** (`lp:src/leadpipe/funnel/providers.py`). Two implementations and no third: `FixtureClassifier`
   replays recorded responses keyed by the sha256 of the prompt text alone (`fixture_key`; the assessment row separately
   carries `input_sha256`, a hash of prompt key, prompt version, model and prompt that decides whether a posting is
   re-judged), and `DeepSeekClassifier`
   calls DeepSeek's chat-completions API over HTTPS (default model `deepseek-chat`, key from `DEEPSEEK_API_KEY`). An unset
   key skips classification with a recorded reason instead of failing the run. HTTP 401, 402 or 403 stops the pass with a
   nonzero exit and rolls the transaction back.
5. **The review loop** (`lp:intel/api/main.py` `POST /api/opportunities/{id}/reviews`,
   `lp:intel/web/src/views/Review.tsx`, `lp:src/leadpipe/funnel/rubrics.py` `ExamplePool`). A human verdict is stored as a
   review row; later classification prompts carry the most similar past corrections. A deterministic fifth of opportunities
   (`sha256(opportunity_id) % 5 == 0`, `lp:src/leadpipe/funnel/classify.py`) is a holdout that never reaches a prompt;
   `unsure` verdicts are dropped. Where each opportunity sits, and every move between tabs, is recorded
   (`lp:src/leadpipe/funnel/moves.py`).
6. **Offline path.** `lp:src/leadpipe/funnel/offline.py` prepares prompts and applies externally produced answers
   atomically; it exists beside the DeepSeek path and is not part of the demo.

### 2.4 Research and the engagement pipeline (Custom)

- **Engagements and routes.** A route opens a motion on an opportunity and creates an engagement
  (`lp:src/leadpipe/funnel/routing.py`; `POST /api/opportunities/{id}/routes`). The lifecycle taxonomy (phases, stages)
  is seeded data in `pipeline_stages` (`lp:src/leadpipe/migrations/0003_engagement_pipeline.sql`). Nothing in routing
  sends anything: a route is a database row.
- **Research** (`lp:src/leadpipe/research.py`, prompt version `research-v3`). Starting a run fetches the posting page,
  assembles one prompt and stores an `engagement_research` row. Two providers: `dry_run` (the default; the row waits at
  `awaiting_agent` and **no model is called**) and `deepseek` (run on a background thread, offered only where the key is
  set). A result, from either path or from an agent via `submit`, is validated against the same JSON schema
  (`check_schema`); `POST /api/research/{id}/result` and the CLI `leadpipe research submit` use the same validator.
- **Accept.** `POST /api/research/{id}/accept` (`lp:intel/api/research.py`) moves the engagement to `lead.researched`
  (forward only) through the ordinary transition, which writes a history row and an event.
- **Feedback.** Accept and withdraw decisions are stored in `research_feedback`; the ones where the operator overrode the
  research are fed to later research prompts, agreements are not (`lp:src/leadpipe/feedback.py`).
- **Client policy** (`lp:src/leadpipe/client_policy.py`). Schemas for the evidence a research result must carry when the
  advertiser is an intermediary.

### 2.5 API and UI (Custom, with third-party frameworks)

- `lp:intel/api/main.py` is a FastAPI application (76 route handlers, one of them the single-page-app fallback) covering overview, coverage, sources, runs,
  postings, the funnel (`/api/opportunities`, `/api/funnel/*`), the engagement pipeline (`/api/engagements/*`,
  `/api/research/*`) and CSV exports. It runs under gunicorn with uvicorn workers on a loopback address behind the proxy
  (`lp:deploy/systemd/leadpipe-intel.service`).
- It connects as a dedicated Postgres role, not the collector's: it holds SELECT, INSERT, UPDATE and DELETE on the
  schema's tables (it reads the collection and writes the pipeline tables) and cannot create objects, so schema changes
  stay with `leadpipe migrate` (`lp:deploy/create-intel-role.sh`, `lp:docs/stack/intel-role.md`).
- The UI is a React single-page app built with Vite/TypeScript (`lp:intel/web/`); its views include Funnel, Review, Moves,
  Calibration, Coverage, Sources, Runs, Engagements and Documents (`lp:intel/web/src/views/`).

### 2.6 Runtime (Supporting)

- **Collection** is a systemd timer firing daily at 04:11 UTC (`lp:deploy/systemd/leadpipe-collect.timer`). The oneshot
  service runs `leadpipe init`, then `leadpipe run --trigger schedule`, then a coverage report, `leadpipe funnel backfill`
  and `leadpipe classify --tier all --cause nightly` (`lp:deploy/systemd/leadpipe-collect.service`), under a four-hour
  start timeout.
- **API and UI** is a second, independent systemd service (`lp:deploy/systemd/leadpipe-intel.service`).
- **Database**: PostgreSQL in Docker on the VPS; `lp:deploy/postgres-compose.yaml` defines a dedicated `postgres:17`
  container. See [section 9](#9-claims-not-verified-against-code) for the one fact about it that the repository states two
  ways.
- **Deploy** is a script that rsyncs the tracked files to the host (`lp:deploy/sync-to-vps.sh`); there is no in-process
  scheduler.
- **Staging seams.** `LEADPIPE_REGISTRY_DIR` points the registry at a demo directory; with it set the code refuses to
  connect to, or mirror a registry into, a database whose name does not contain `staging`
  (`lp:src/leadpipe/db.py`, `lp:src/leadpipe/registry.py`). `lp:deploy/deploy-staging.sh` and
  `lp:deploy/staging-guard.sh` refuse production's directory, environment file, units, port, role, database and CRM URL.
  Neither has been run on the VPS as of these commits (`lp:README.md`, "A staging copy").

## 3. crm-ops

Operations around Twenty: the handoff from LeadPipe, the nightly research and contact sessions, the sends scheduler, the
outreach measures and the status page. It has two halves that run on different machines, and the split is a design fact
of the system.

### 3.1 VPS half: sync (Custom, systemd, Python 3.12)

| Job | What it does | Evidence |
|---|---|---|
| Handoff | Reads LeadPipe's API (read-only) and, for each active engagement past `lead.identified`, creates **once** the Company, an Opportunity at Researched, a research Note and a "Draft:" Note per draft. After that Twenty owns the record; a state file stops the job from updating or recreating an opportunity, and only a manual `--refresh N` pushes one engagement again. LeadPipe is only read. | `crm:sync/leadpipe_to_twenty.py` |
| Closes | Reads Twenty opportunities at Closed with reason Withdrew and writes back to LeadPipe: closes each open route as withdrawn with the Close note, or, when no route is open, records the decision directly; either way LeadPipe keeps it in `research_feedback`. These are the only two LeadPipe writes the job makes. | `crm:sync/twenty_closes.py` |
| Timer | Handoff then closes, every five minutes after a two-minute boot delay; skipped while `leadpipe-collect.service` is active. | `crm:systemd/twenty-sync.service`, `crm:systemd/twenty-sync.timer` |
| Stats | Computes, never types, the outreach measures (mature sends, replied, posting age bands, call due and call window) and closes what the runbook closes (an email sent 21 business days ago with no reply and no call that got through; a call-pool record after three unanswered dials, which moves to an email first touch instead when an email draft has an address). Prints the milestone table. Daily at 06:00 UTC. | `crm:sync/stats.py`, `crm:systemd/twenty-stats.timer` |
| Recorders | `record_contact` writes a found contact (Person as Point of Contact, a Contact result, a note and the named draft); `record_call` records a call the operator reports. Both validate first and write only with `--apply`. | `crm:sync/record_contact.py`, `crm:sync/record_call.py` |
| Schema as code | `schema/model.py` is the stage list and custom fields; `setup_schema`, `setup_views`, `setup_dashboard` apply them idempotently through Twenty's API and never remove a field. | `crm:schema/` |
| Environment | Every endpoint and path comes from the environment; a missing variable stops the job and names it. No production fallback. | `crm:sync/environment.py` |
| Backups | `pg_dump` plus the uploads volume nightly, 14 days kept; a restore test loads the newest dump into a throwaway container; the operator's Mac pulls copies. | `crm:backup/`, `crm:systemd/twenty-backup.timer` |

The VPS half talks to Twenty over its REST and GraphQL APIs (`crm:sync/leadpipe_to_twenty.py`, `crm:schema/setup_schema.py`)
and to LeadPipe over its HTTP API on the same host. Neither crosses the public network.

### 3.2 Mac half: nightly orchestration (Custom, launchd, Python 3)

`crm:nightly/nightly.py`, started by launchd at 00:45 local time (the `*.leadpipe-nightly.plist` job in `crm:nightly/`),
settings in `crm:nightly/nightly.toml`.

1. **Gate and size.** Waits for LeadPipe's collect unit to finish (up to three hours), checks collection health against
   the median of comparable nights (`crm:nightly/health.py`), then sizes the night from the configured send pace, backlog
   target and cap.
2. **Pick.** `act` rows from LeadPipe's funnel within a freshness window, one per company, skipping do-not-contact
   companies and companies with an open opportunity; plus a bounded number of older rows for the call pool.
3. **Research.** For each pick: open a route, start a LeadPipe research run, then one fresh, time-boxed `claude -p`
   session researches and writes drafts (`crm:nightly/research.md`). If LeadPipe's validator refuses the result, up to
   `repair_passes` re-runs use `crm:nightly/repair.md`. The result is submitted and, if it qualifies, accepted, and the
   handoff creates the Twenty records.
4. **Contact.** A second session finds the contact (`crm:nightly/contact.md`); the result is written with `sync/contact`.
5. **Drafts.** Follow-up drafts for sent emails that are due (`crm:nightly/followup.md`) and call drafts for call-pool
   records (`crm:nightly/call.md`). Each draft is a Note the operator edits and approves in Twenty.
6. **Report and alert.** A dated log, and a reminder in the Reminders app that iCloud carries to a phone.

How the sessions are contained (`crm:nightly/nightly.py`, `_claude`):

- Each session is `claude -p` with `--permission-mode dontAsk`, user settings not loaded, an explicit tool list
  (`WebSearch`, `WebFetch`, `Read`, `Write`; Bash is added only for the contact step and for research on a posting
  sourced from LinkedIn, and is then limited to `dig` and two named scripts), file access restricted to the session's own
  folder, a strict MCP configuration and no session persistence. Two Playwright tools are explicitly disallowed.
- Each session has its own minute limit from `nightly.toml`. A plan limit stops the night cleanly.
- **Per-step model routing.** `nightly.toml` maps research, contact, follow-up, call and form to models. A `deepseek-*`
  model routes the Claude Code client through DeepSeek's Anthropic-compatible endpoint with a separate config directory
  and with the shell's Anthropic variables removed; if that session errors, it is re-run once on the default account model
  and the report says so (`crm:nightly/nightly.py`, `claude`).
- The Mac reaches both LeadPipe and Twenty by running `curl` over ssh on the VPS, so the Twenty API key never leaves the
  VPS (`crm:nightly/nightly.py`, `ssh`, `_curl`). Twenty's HTTP 429 is retried with a growing wait.

### 3.3 Mac half: sends (Custom, launchd every 15 minutes)

`crm:nightly/sends.py`, settings in `crm:nightly/sends.toml`. The operator's move of an opportunity to Ready is the
approval; everything after it runs unattended.

- **Plan.** Each email draft gets a slot at 08:15 on the next business day in the recipient's local time (inferred from
  the company phone's country, the address's country domain or the posting's region), staggered between sends from one
  mailbox, within a per-mailbox daily cap (`plan_slot`). The mailbox follows the recipient's mail host, found by an MX
  lookup with an SPF check behind filtering gateways. One held draft holds its set.
- **Pre-send guards.** A placeholder left in a draft, a greeting to a name that is not the contact, an attachment the job
  cannot honour, or a missing address becomes a "Not sent:" note and an alert; the send waits until the draft is edited.
  Moving the opportunity out of Ready before its slot cancels it. The attempt is written to a state file before the mail
  client is called, so a crash cannot send twice.
- **Send and record.** The message goes through the mail client (AppleScript against Apple Mail, in the background), is
  found in the account's sent folder, and recorded on the opportunity: stage Sent, send date, follow-up due, a "Sent:"
  note holding the words.
- **Bounce handling.** Delivery failures in the sending accounts are recorded hourly; `pause_bounces` of them within seven
  days pause all sending until the operator looks.
- **Reply detection.** Each run reads the sending accounts' inboxes for mail from the recipient. An auto-reply is a note;
  a real reply sets stage Replied, writes the text, alerts, and one `claude -p` session drafts an answer
  (`crm:nightly/reply.md`). The answer goes only after the operator ticks Send reply.
- **Follow-ups.** The nightly drafts them; they go only after the operator ticks Send follow-up, as a reply in the first
  message's thread. The day-21 no-reply close is `stats` (above).
- **Transport seam.** `sends.Run` sends and reads mail through a transport. Production's is Apple Mail; staging's is SMTP
  to Mailpit with a Mailpit-API reader (`crm:nightly/transport.py`, `crm:nightly/sends.py`).

### 3.4 Observability (Custom configuration of third-party tools)

- **Mac to VPS.** `crm:nightly/observe.py` runs every five minutes (`--fast`: heartbeat, mail client, VPN, launchd jobs,
  last runs) and every thirty (`--slow`: collection against baseline, source states, outreach funnel, next sends,
  credits) and pushes Prometheus text files to node-exporter's textfile directory (the two `*.automation-status*.plist`
  jobs in `crm:nightly/`).
- **VPS.** `crm:observability/vps-collect.py` on a one-minute timer; node-exporter bound to loopback with a unit allow-list
  (`crm:observability/remote-setup.sh`); Prometheus and Grafana as containers on loopback
  (`crm:observability/docker-compose.yml`); nginx maps a path to Grafana behind the same basic auth as the LeadPipe UI.
- **Dead-man's switch.** The fast job writes a heartbeat; Grafana alerts when it is stale for 30 minutes, because anything
  on the Mac cannot report that the Mac is off. Further alert rules cover a stalled sends job, a missed nightly report, a
  missed collection start and failed units (`crm:observability/grafana/provisioning/alerting/rules.yml`).
- **Dashboard as code.** `crm:observability/build_dashboard.py` generates the dashboard JSON; sources left broken on
  purpose are listed with reasons in `crm:nightly/known-broken.toml` and shown grey.

### 3.5 Profiles, the clock and fixtures (Custom; the demo's seams)

- `CRM_OPS_PROFILE=staging` swaps the ssh host, roots, URLs, env files, state and log directories, and config files, and
  takes none from production: each comes from a `CRM_OPS_STAGING_*` variable and a missing one stops the job. A hard guard
  refuses a staging profile that points at production's paths or ports (`crm:nightly/profiles.py`).
- A staging profile also turns off reminders (written to a file), the metrics push, the collect-unit wait, the
  classification catch-up, DeepSeek and every model call, the Chrome tunnel, and Apple Mail
  (`crm:nightly/profiles.py`, `crm:nightly/nightly.py`).
- `CRM_OPS_NOW` pins the clock for the nightly, sends, standup, observe and health code, so a demo can step through days
  (`crm:nightly/clock.py`).
- `CRM_OPS_FIXTURES=<dir>` answers every `claude -p` session from a JSON file instead; the nightly then validates and
  submits it exactly as it would a model's answer. A production run with it set is refused
  (`crm:nightly/fixtures.py`, `crm:nightly/nightly.py`).

## 4. Twenty (Third-party)

Twenty is an open-source CRM, self-hosted and used as shipped. The system adds configuration around it, not code inside
it.

- **Deployment.** The production Compose file runs the Twenty server, a worker, PostgreSQL 16 and Redis 8, with the server
  published on loopback only because Docker publishes ports around the host firewall (`crm:docker-compose.yml`). The image
  tag comes from an environment file that is not in the repository.
- **What the system configures.** A custom data model (opportunity stages and fields), views, tables and an outreach
  dashboard, all applied by scripts in `crm:schema/`.
- **What the system adds beside it.** Handoff, closes, stats and recorders (section 3.1) talk to its API; they do not run
  inside it. Twenty's own mail-account sync is configured by hand in its settings and is separate from the sends job
  (`crm:README.md`, "Mail").
- **Staging.** `gtm:staging/compose.yaml` runs Twenty v2.46.0 with its own PostgreSQL 16 and Redis 8 as the `gtm-staging`
  Compose project.

## 5. gtm-platform (Custom)

The staging stack, the synthetic world and the demo scaffolding. What exists on `main` today:

| Piece | What it is | Evidence |
|---|---|---|
| World generator | `python -m gtm world` writes a deterministic synthetic world from a seed: one workspace's ninety days across twelve boards, with ninety companies, 240 postings over 45 days, 40 contacts, 22 research runs, 24 review verdicts, 60 sends with their outcomes, 45 days of source runs and eleven incidents. Every domain is a checked-unregistered `.com`/`.ng`/`.com.ng`/`.gh` name (`world/domains.tsv`); `--fallback-example` puts the world back on `*.example`. | `gtm:src/gtm/world/`, `gtm:world/README.md`. Counts re-derived by `tests/test_world.py` (COV-227). |
| Demo board | nginx serving the world's `site/` read-only on loopback; `python -m gtm board-check` fetches every page and compares it byte-for-byte with the world, and refuses a non-loopback origin. | `gtm:staging/board/nginx.conf`, `gtm:src/gtm/board.py` |
| Staging stack | Compose project `gtm-staging`: Twenty server and worker, Twenty's PostgreSQL 16 and Redis 8, LeadPipe's PostgreSQL 17 (database `leadpipe_staging`), Mailpit, the board. Unique container and volume names, every published port on loopback, a memory limit on every container. | `gtm:staging/compose.yaml` |
| Bootstrap, reset, teardown | Scripts that refuse to run unless the project is `gtm-staging` and refuse production's paths; bootstrap writes secrets to a mode-600 file and initialises LeadPipe and the Twenty schema; reset restores a snapshot and empties Mailpit. | `gtm:staging/bin/` |
| On-demand units | A systemd unit that starts the stack only on demand and not while production collection is running, and a sibling of the sync unit pointed at staging. Neither has a timer. | `gtm:staging/systemd/` |
| CI | Lint, tests, Compose validation, and a job that generates the world, starts the board and checks it. | `gtm:.github/workflows/ci.yml` |

**Not on `main` at the checked commit:** the scenario runner `gtm demo`, which resets, seeds, collects, steps the days and
asserts each checkpoint (`gtm:demo/README.md` is a placeholder naming it, `gtm:src/gtm/__main__.py` has no `demo`
command), and any installation of the staging stack on the VPS (`gtm:staging/README.md`: "Nothing here has been installed
on the VPS"). Section 7 describes the demo as planned; it is not a claim that the runner exists yet.

## 6. Boundaries and interfaces

| # | From | To | Mechanism | Direction and effect |
|---|---|---|---|---|
| 1 | LeadPipe connectors | Job boards, feeds, ATS APIs | HTTPS; FlareSolverr or Playwright where a source needs it | Read-only collection. |
| 2 | LeadPipe | DeepSeek chat API | HTTPS, key from environment | Classification, and research when a run asks for the `deepseek` provider. |
| 3 | Operator | LeadPipe UI/API | Browser through the reverse proxy; the API binds loopback | Reviews, routes, accepts, engagement edits. |
| 4 | crm-ops handoff (VPS) | LeadPipe API | HTTP on the same host | Read only (`crm:sync/leadpipe_to_twenty.py`). |
| 5 | crm-ops closes (VPS) | LeadPipe API | HTTP | Writes a route action and a feedback row. No message is sent. |
| 6 | crm-ops sync, stats, recorders (VPS) | Twenty | REST and GraphQL, bearer key from the environment file | Creates and updates CRM records. |
| 7 | crm-ops nightly (Mac) | LeadPipe and Twenty | `ssh` then `curl` on the VPS; the CLI for research start and submit | The Twenty key stays on the VPS. |
| 8 | crm-ops nightly (Mac) | Model sessions | `claude -p` subprocess; optionally DeepSeek's Anthropic-compatible endpoint | One answer file per session, validated before use. |
| 9 | crm-ops nightly (Mac) | Contact finders and the web | The sessions' own tools, the VPS browser through an ssh tunnel, a local browser through a debugging port, a small local script for one finder and one for MX checks | The only network the sessions have beyond web search and fetch. |
| 10 | crm-ops sends (Mac) | Mail accounts | AppleScript against Apple Mail (production); SMTP and Mailpit API (staging) | The only place a message leaves the system. |
| 11 | crm-ops observe (Mac) | VPS metrics | `ssh` writing Prometheus text files | One-way; absence is the alarm. |
| 12 | Grafana | Operator | Alert email | Dead-man's switch and unit alerts. |

Boundary properties that the code enforces, rather than convention:

- **Nothing sends except the sends job.** LeadPipe's routing module states it has no path to send
  (`lp:src/leadpipe/funnel/routing.py`); the nightly stops at Researched, and the sends job acts only on what the operator
  moved to Ready or ticked.
- **Staging cannot reach production.** The LeadPipe database guard, the crm-ops profile guard and the compose and script
  guards each refuse production's names independently (sections 2.6, 3.5 and 5).
- **Secrets are not in the repositories.** Environment files are host-local; `.env.example` files name variables only
  (`crm:.env.example`, `lp:deploy/env.example`, `gtm:staging/.env.example`).

## 7. What the demo executes and what it illustrates

The demo shows the pipeline from collection to a recorded send and a day-21 close, on a synthetic world, in the staging
stack. Three treatments:

| Treatment | Meaning |
|---|---|
| **Executed** | The real code runs against synthetic data. |
| **Fixture** | The real interface runs; its input is canned. |
| **Illustrated** | Shown from production in aggregated or redacted form. Not run in the demo. |

| Stage | Component | Demo treatment | How |
|---|---|---|---|
| Collection from two synthetic boards (JSON-LD and RSS) | LeadPipe connectors, storage | Executed | Real `leadpipe run` against the demo board with the demo registry. |
| Dedupe, organization variants, backfill, gates | LeadPipe | Executed | Same code path as production. |
| Classification | LeadPipe | Fixture (or live) | `leadpipe classify --fixture` replays recorded answers; a live DeepSeek call only if a staging key is supplied. |
| Review decision | LeadPipe UI/API | Executed | A scripted review (under a bulk reviewer identity whose reviews do not teach the classifier) or a human in the UI. |
| Research | LeadPipe research | Fixture | Dry-run start, then a fixture submitted through the real validator, then accept. |
| Handoff to Twenty, stats, call-due windows, close rules | crm-ops sync, Twenty | Executed | Real code against staging Twenty. |
| Contacts | crm-ops recorders | Fixture | Fixture entries through `sync/contact`. |
| Agent drafts (follow-up, call, reply) | crm-ops nightly | Fixture | Answered from files by the profile's fixture provider; the rest of the step is real. |
| Send planning, pre-send guards, send | crm-ops sends | Executed | To Mailpit through the SMTP transport; no Apple Mail. |
| Sent record, reply, auto-reply and bounce detection, follow-ups, day-21 close | crm-ops sends, stats | Executed | Injected messages, a pinned clock stepping days 0 to 21, every checkpoint asserted. |
| Scale: nightly source count and relevant-posting volume | LeadPipe | Illustrated | Aggregated production figures, in the metrics document (B5-3), not here. |
| Real finders, signed-in sources, browser-driven steps | crm-ops, LeadPipe | Illustrated | Not run in staging; the staging profile switches them off. |
| Deliverability and warm-up | Mail hosts | Illustrated | Not reproducible on synthetic data. |
| Status page and reliability history | Observability | Illustrated | Production panels, redacted. |

Everything in the demo uses synthetic identifiers: `.example` domains, fictional phone ranges and a deterministic seed
(`gtm:docs/adr/0002-synthetic-data-and-isolation.md`, `gtm:world/README.md`). The scenario's storyline (twelve to fifteen
companies; a cross-board duplicate, an organization-name variant, an on-site role, a wrong employment type, a stale
posting for the call pool, incomplete data) is what `gtm:world/README.md` lists as the world's "kinds". The generator
exists on `main`; the runner that asserts what the pipeline does with each kind is pending (section 5).

## 8. Documentation that disagrees with the code

Found while checking. None changes what the system does; each would mislead a reviewer who read only the document.

| Document | Says | Code says |
|---|---|---|
| `lp:docs/ARCHITECTURE.md` | The repository is a monorepo of per-board Playwright scrapers with an Ollama-based scorer. | That describes the legacy `boards/` and `shared/` trees. The current system is `src/leadpipe/` and `intel/` (`lp:README.md` says the legacy collectors remain). |
| `lp:docs/stack/deployment.md` (section "The market-intelligence UI") | The UI's database role is SELECT-only. | The role has INSERT, UPDATE and DELETE on tables and cannot create objects (`lp:deploy/create-intel-role.sh`, `lp:docs/stack/intel-role.md`). The API writes engagements, reviews and research. |
| `lp:README.md` | Scoring and ranking are "deliberately not here". | The funnel's gates and classifier (`lp:src/leadpipe/funnel/`) now do that sorting. |
| `crm:systemd/twenty-stats.timer`, `crm:systemd/twenty-backup.timer` (comments) | LeadPipe's collection runs at 04:10. | The timer fires at 04:11 UTC (`lp:deploy/systemd/leadpipe-collect.timer`). |
| `lp:src/leadpipe/funnel/classify.py` (module docstring) | Tier 1 reads the first 600 characters of the body. | `TRIAGE_DESCRIPTION_CHARS = 1800` (`lp:src/leadpipe/funnel/rubrics.py`, raised from 600). |
| `lp:src/leadpipe/funnel/providers.py` (module docstring) | The fixture provider replays a response keyed by `input_sha256`. | `FixtureClassifier.complete` looks recordings up by `fixture_key`, the sha256 of the prompt text alone. |
| `gtm:README.md` | "Status: scaffold. Nothing here runs the pipeline yet." | The generator, board check and staging stack are on `main`; what is still missing is the runner (section 5). |

## 9. Claims not verified against code

- **Which Postgres container holds LeadPipe's database in production.** `lp:docs/stack/deployment.md` says it is a
  database inside an existing Postgres deployment, while `lp:deploy/postgres-compose.yaml` defines a dedicated container.
  Which is live is a runtime fact, and this document does not read production.
- **Twenty's production version.** The production Compose file takes its tag from an environment file outside the
  repository. `gtm:staging/README.md` calls v2.46.0 "production's version"; that was not checked here.
- **The proxy and TLS front end.** The reverse proxy configuration files in `crm:nginx/` and the LeadPipe documents were
  read, but what is deployed on the VPS was not inspected.
- **Third-party services named in the plan without code in these checkouts.** TrulyInbox (inbox warm-up) has no reference
  in `crm-ops` at the checked commit. Tailscale appears only as a monitored dependency (`crm:nightly/observe.py` and the
  unit allow-list, dashboard and alert text in `crm:observability/`); the Syncthing, Tailscale and tunnel arrangements are
  infrastructure, not code in these repositories.
- **What a given production night does**, including source counts and volumes. Those figures belong to the metrics
  document and come from read-only queries, not from this document.

## 10. Third-party inventory

Credited as such; the system integrates them, it does not build them.

| Name | Used for | Where it appears |
|---|---|---|
| Twenty | CRM | `crm:docker-compose.yml`, `gtm:staging/compose.yaml` |
| PostgreSQL 16 and 17, Redis 8 | Datastores | `crm:docker-compose.yml`, `lp:deploy/postgres-compose.yaml`, `gtm:staging/compose.yaml` |
| Grafana, Prometheus, node-exporter | Status page, metrics, alerting | `crm:observability/` |
| Mailpit | Staging mail capture | `gtm:staging/compose.yaml`, `crm:nightly/transport.py` |
| nginx | Reverse proxy; demo board | `crm:nginx/`, `gtm:staging/board/nginx.conf` |
| Claude Code (`claude -p`) | Agent sessions | `crm:nightly/nightly.py` |
| DeepSeek | Classification; research sessions routed through the Claude Code client | `lp:src/leadpipe/funnel/providers.py`, `crm:nightly/nightly.py` |
| Playwright, FlareSolverr, python-jobspy | Collection from boards that need them | `lp:src/leadpipe/http.py`, `lp:src/leadpipe/connectors/` |
| FastAPI, uvicorn, gunicorn, SQLAlchemy, React, Vite | LeadPipe API and UI | `lp:requirements*.txt`, `lp:intel/web/package.json` |
| Contact finders (Hunter, Apollo, Seamless, Snov, Tomba) | Finding a contact address | `crm:nightly/contact.md`, `crm:nightly/tomba.py` |
| Apple Mail, Reminders | Sending and alerts on the operator's Mac | `crm:nightly/sends.py`, `crm:nightly/nightly.py` |
| Docker, systemd, launchd | Process supervision | throughout |

## 11. Out of scope

Excluded from the system as presented, and from this document except where noted: personal automations outside the
outreach pipeline; application-form filling (present in code, switched off by configuration); signed-in LinkedIn
collection and outreach; the workstation fallback for classification and research; browser-session-driven finders beyond
the one-line mention in section 6; and any real figure, name or correspondence.
