# gtm-platform

> Public copy of a private repository, taken at `5bf9eac` (2026-12-03) with its history squashed. The private repository
> keeps the full ticket-by-ticket history; production deploy tooling is left out of this copy. Case study:
> https://covalent-ai.dev/work/gtm/ · open read-only demo: https://staging.covalent-ai.dev/

The staging environment, synthetic data, demo runner and system docs for a custom go-to-market system: a
job-posting collector and funnel ([LeadPipe](https://github.com/covalent-ai-dev/job-search-automation-agent)),
a CRM handoff and outreach scheduler ([crm-ops](https://github.com/covalent-ai-dev/crm-ops)) and a self-hosted
CRM (Twenty). This repo holds what is needed to run that whole pipeline end to end **without touching
production and without a single real name, address or number**.

Status (2026-12-26): working. The staging stack runs on the VPS beside production, always on, and `gtm demo` takes
the synthetic world through the whole pipeline (collect from twelve boards, gates, classification, review, research,
handoff to Twenty, the nightly's contact step, and 60 sends through Mailpit over three weeks with replies,
auto-replies and bounces), then writes the world's record into the database — 45 days of runs and the dates each
posting, verdict and send happened on — and asserts every checkpoint; the timeline report is the evidence. The public demo is open and read-only at
`https://staging.covalent-ai.dev` (COV-114). The docs are in `docs/`: system definition, architecture diagram,
operating metrics and reliability lessons.

## What is here

| Path | What | Ticket |
|---|---|---|
| `staging/` | The `gtm-staging` Compose project: Twenty, LeadPipe's Postgres, Mailpit, the demo board's port, and Prometheus and Grafana for the demo ([docs](docs/staging-observability.md)) | B3-2 (COV-24); the board's content B4-2 (COV-28); observability COV-87 |
| `world/` | The synthetic world generator and its domain register: twelve boards, ninety companies, 240 postings, contacts, correspondence, outcomes, incidents, edge cases | B4-1 (COV-27); realism COV-227 |
| `demo/` | The scenario runner `gtm demo` with asserted checkpoints and a timeline report | B4-3 (COV-29) |
| `src/gtm/` | The Python package behind the generator and the runner | B4-1 and later |
| `docs/` | System definition, diagram, metrics and reliability notes; `docs/adr/` holds decisions | B5 |

## Rules the data and the stack keep

- **Synthetic identifiers only.** `*.example` domains, fictional phone ranges (+1 555-01xx, +44 7700 900xxx),
  invented company and person names, and a deterministic seed, so a run is reproducible.
- **Isolated from production.** Unique Compose project, container and volume names; ports bound to
  `127.0.0.1`; a memory limit on every container; crm-ops's staging profile (plan ticket B2-2) will refuse production endpoints.
- **No secrets in the repo.** Keys live in root-only env files on the host. `.env.example` files name the
  variables and never hold values.

The repo is built so it can be made public later: no private data, no production endpoint, nothing that needs
explaining away. A licence has not been chosen yet.

## Working in it

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/ruff check .
.venv/bin/python -m pytest -q
docker compose -f staging/compose.yaml config --quiet
```

Operating metrics (aggregated and read-only, no outcome claims): `python -m gtm metrics --out
docs/metrics/<date>.md` reads the Mac's nightly and send logs, an exported copy of LeadPipe's `evidence/`
(`--evidence-dir`) and one read-only SQL transaction: `--sql-result FILE` for a saved copy of its output, or
`--ssh-host ALIAS` to run it over ssh (opt-in; there is no default host, and the session is read-only on the
server side too). It refuses to write a page containing an email, URL, IP address or hostname. Snapshots live
in `docs/metrics/`.

Every change is a pull request from a `COV-<n>-slug` branch with green CI (`lint`, `test`, `compose`);
see `AGENTS.md` and the working agreement in the vault. Turn on the push guard in a clone with
`git config core.hooksPath .githooks`.
