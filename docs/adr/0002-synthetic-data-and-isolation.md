# 2. Synthetic data only, and staging is isolated from production

Status: accepted 2026-11-17 (COV-23)

## Context
The demo has to run the real pipeline code. The real system holds real correspondence, and its defaults point
at production (a Twenty URL, a database, mail through Apple Mail). Docker also publishes ports around `ufw`,
and a shared Compose project name would make `docker compose down` hit production.

## Decision
- All data is generated from a seed: `*.example` domains, fictional phone ranges, invented names.
- The staging stack is its own Compose project (`gtm-staging`) with unique container and volume names, binds
  `127.0.0.1` only and limits memory on every container.
- Production endpoints, paths and env files are refused by the staging profile, not trusted to a default.

## Consequences
The repo can be made public without a review of what it contains. Anything that needs a real value (a model key,
a mail credential) is supplied by the host at run time and never stored here.
