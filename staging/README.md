# staging

The isolated stack that runs the whole pipeline on synthetic data (plan ticket B3-2, COV-24).

Rules the definition must keep:

- Compose project `gtm-staging`, with unique container and volume names.
- Every published port binds `127.0.0.1` (Docker bypasses `ufw`).
- A memory limit on every container.
- Never the production database, ports, env files or units. Staging refuses them rather than trusting a default.

## The stack (COV-24)

| Service | Container | Where | Memory limit |
|---|---|---|---|
| Twenty server (v2.46.0, production's version) | `gtm-staging-twenty-server` | `127.0.0.1:3010` | 1.5 GB |
| Twenty worker | `gtm-staging-twenty-worker` | none | 1.25 GB (heap 896 MB) |
| Twenty Postgres 16, Redis 8 | `gtm-staging-twenty-db`, `-twenty-redis` | internal | 512 MB, 128 MB |
| LeadPipe Postgres 17, database `leadpipe_staging` | `gtm-staging-leadpipe-db` | `127.0.0.1:5434` | 512 MB |
| Mailpit (crm-ops's staging mail transport) | `gtm-staging-mailpit` | SMTP `127.0.0.1:1025`, API/UI `:8025` | 128 MB |
| Demo board | `gtm-staging-demo-board` | `127.0.0.1:8090` | 64 MB |
| Observability (COV-87): Pushgateway, Prometheus, Grafana | `gtm-staging-pushgateway`, `-prometheus`, `-grafana` | `127.0.0.1:9191`, `:9190`, `:3110` (`/status/`) | 32, 160, 256 MB |

The observability three add 448 MB of limit and 160 to 235 MB at rest ([docs/staging-observability.md](../docs/staging-observability.md)).

Measured in OrbStack after a bootstrap: about 1.8 GB resident in all, roughly 800 MB for the Twenty server and
900 MB for the worker. On the VPS that needs headroom checked first (COV-25, with Taxman's OK on swap). The Twenty
worker syncs Twenty's app marketplace catalog over the internet on start, as production's does.

The scripts in `staging/bin` (bash; `GTM_DOCKER_CONTEXT=orbstack` locally) refuse to run unless the project is
`gtm-staging`, and refuse production's paths:

- **`bootstrap.sh`** stands the stack up from nothing (79 s in OrbStack) and is safe to rerun.
  - First run: writes `staging/.env` with random secrets (mode 600) and generates `out/world`.
  - Brings every container up and fails if one exits after start.
  - Runs `leadpipe init` with the demo registry from `GTM_LEADPIPE_DIR`, a LeadPipe worktree with a `.venv`.
  - Twenty needs one manual step: sign up in the staging Twenty with a test account, create an API key, and put
    it in `staging/.env` as `GTM_STAGING_TWENTY_API_KEY`. The next bootstrap then runs crm-ops `clear_demo`,
    `setup_schema`, `setup_views` and `setup_dashboard` from `GTM_CRM_OPS_DIR`, and snapshots Twenty's
    database.
- **`reset.sh`** (`GTM_STATE_DIR` moves the baseline dump out of the checkout; `GTM_REQUIRE_BASELINE=1` refuses without one) returns a running stack to that state: it recreates `leadpipe_staging` and runs init, restores
  the Twenty snapshot, and empties Mailpit.
- **`teardown.sh`** stops the stack and keeps the data; `--volumes` also deletes the `gtm-staging-*` volumes and
  the snapshot.

`staging/systemd/` has the units for a host:

- `gtm-staging.service.in` starts the stack on demand. It has no `[Install]` section and no timer: on the VPS staging is always on
  and started and stopped by hand (`standup.sh start|stop`; COV-88 retired the start/stop schedule).
- `twenty-sync-staging.service.in` runs crm-ops's handoff and closes against staging. It has no timer.
- The LeadPipe API unit, `leadpipe-staging-intel`, is LeadPipe's own `deploy/systemd/leadpipe-staging-intel.service.in`
  (8197, one worker, `MemoryMax=1G`), installed by LeadPipe's `deploy/deploy-staging.sh`.

The first VPS stand-up (COV-25) is `staging/vps/standup.sh` and `docs/vps-staging.md`: Taxman runs it, with a `--dry-run`,
preflight refusals (memory, disk, ports, name clashes, production's collect) and a staging-only teardown.

## The demo board (COV-28)

`demo-board` is nginx serving a generated world's `site/` read-only on `127.0.0.1:8090`, the origin the
generator writes into every link. The twelve sources in the world's `registry/` — eight job boards, two company
careers pages and two feeds — read it.

```bash
python -m gtm world --out out/world                        # or GTM_WORLD_DIR=<another world>
docker compose -f staging/compose.yaml up -d --wait demo-board
python -m gtm board-check --world out/world                # every page, byte-for-byte against the world
```

Changing the world on the host later — a new day 0, a new set of sources — is `docs/vps-staging.md` step 1b: copy the
world, copy its registry, restart the board container. Skipping either of the last two is a silent stale registry or a
board serving a deleted directory.

To collect it with LeadPipe, point `LEADPIPE_REGISTRY_DIR` at the world's `registry/` so the board host is
registered. COV-22 then refuses any database whose name does not contain `staging`, so use one like
`leadpipe_staging`:

```bash
LEADPIPE_DATABASE_URL=postgresql+psycopg://leadpipe:leadpipe@127.0.0.1:<port>/leadpipe_staging \
LEADPIPE_REGISTRY_DIR=$PWD/out/world/registry leadpipe init
for source in $(python -c 'import json,sys; print(" ".join(s["source_id"] for s in json.load(open(sys.argv[1]))["sources"]))' out/world/registry/sources.json); do
  leadpipe run --source "$source"
done
```

Seed 7 gives 226 canonical postings: 240 on the boards minus the fourteen `non_tech` ones, with each cross-board
duplicate counted once. No posting is filed under the board's own host.
