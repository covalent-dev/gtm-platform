# gtm-platform

Staging environment, synthetic data and the demo runner for the LeadPipe/Twenty GTM system. Read the README
and the one directory the task touches; do not preload the rest.

| Task | Source |
|---|---|
| Staging stack | `staging/compose.yaml`, `staging/README.md` |
| VPS stand-up (Taxman runs it; agents never write to the VPS) | `docs/vps-staging.md`, `staging/vps/standup.sh` |
| Synthetic world | `world/`, `src/gtm/` |
| Scenario runner | `demo/`, `src/gtm/` |
| Decisions | `docs/adr/` |
| Plan and tickets | `Tech Progression v4/program/engineering/gtm-proof-and-sdlc-plan.md` in the vault (Jira project COV) |

Rules:

- Everything is synthetic: invented companies and people, a deterministic seed, and nothing taken from
  production. The **public demo world** (COV-227) uses domains that look real — checked-unregistered
  `.com`/`.ng`/`.com.ng`/`.gh` names, recorded in `world/domains.tsv` with the day each was checked — and
  phone numbers in the Nigerian and Ghanaian mobile ranges. `python -m gtm world --fallback-example` puts the
  whole world back on `*.example` and the fictional ranges (`+1 555-01xx`), which is what the tests use where
  a real-looking domain would only add noise. A new domain is checked with `python -m gtm domains` before it
  ships. Never real names, addresses, numbers, mail or exports from production either way.
- Staging never touches production: the Compose project is `gtm-staging` with unique container and volume
  names, ports bind `127.0.0.1`, every container has a memory limit. No production env file, port, unit or
  database appears in this repo, and nothing here reads one.
- No secrets in the repo; `.env.example` lists names only. Never print credentials.
- No model calls or sends outside tests. The demo runs on fixtures.

Change flow: one Jira ticket (COV-<n>) is one git worktree (`git worktree add ~/covalent-dev/worktrees/gtm-platform/COV-<n> -b COV-<n>-slug origin/main`), one branch and one PR with green CI and a review. Never push to `main` (the Claude Code deny rules refuse it, and `.githooks/pre-push` does too once `git config core.hooksPath .githooks` is set in a clone), merge or deploy. Taxman merges. Stage only your changes; no model attribution or Co-Authored-By.
Technical decisions go in `docs/adr/`. Working agreement: `Tech Progression v4/program/engineering/working-agreement.md` in the vault.
