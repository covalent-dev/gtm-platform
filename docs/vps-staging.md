# First VPS stand-up of staging (COV-25)

Taxman or an agent runs this (agents may work on the VPS since 2026-11-23). The script is `staging/vps/standup.sh`; it runs on the
VPS as root and every command takes `--dry-run`, which prints each change and makes none.

Staging goes on the production VPS beside production (decision 2026-11-19: 4 GiB swapfile and the memory headroom
check are approved). It is isolated by name, port, directory and env file, and it stays up (always on, COV-88) and is started and stopped by hand.

## What lands where

| Thing | Staging | Production (never touched) |
|---|---|---|
| Compose project, containers, volumes | `gtm-staging`, `gtm-staging-*` | `twenty`, `deploy`, `app`, `observability` |
| Repo and world | `/opt/gtm-staging/{gtm-platform,world}` | |
| Ports (all `127.0.0.1`) | 3010 Twenty, 5434 LeadPipe DB, 1025/8025 Mailpit, 8090 board, 8197 LeadPipe API | 3000, 3100, 5433, 8000, 8096-8098, 8191, 9090, 9100, 9222, 11434 |
| Images | pulled only if missing: `twentycrm/twenty:v2.46.0`, `postgres:16`, `postgres:17` and `redis:8` are production's own | never `docker compose pull` staging, never removed by teardown |
| LeadPipe | `/opt/leadpipe-staging/app`, `/etc/leadpipe-staging/env`, unit `leadpipe-staging-intel`, DB `leadpipe_staging`, role `leadpipe_staging_intel` | `/opt/leadpipe`, `/etc/leadpipe/env`, `leadpipe-intel` |
| crm-ops sync root | `/opt/twenty-sync-staging`, `/etc/twenty-sync-staging/env`, `/var/lib/twenty-sync-staging` | `/opt/twenty-sync`, `/etc/twenty-sync/env` |
| Swap | `/swapfile`, 4 GiB, only if no swap is active | |

Env files are created by the script as root, mode 600, in directories mode 700, from random values. They are never
in the repo, never printed and never overwritten.

## Capacity (read-only check, 2026-11-20 17:50 UTC)

`free -m`: 11 960 MiB total, 5 738 used, 3 182 buff/cache, **6 221 MiB available**, swap 0. `/`: 193 GiB, 151 GiB
free. 6 vCPU. Production containers sum to about 3.25 GiB (Twenty server 897 MiB, worker 843, LeadPipe Postgres 627,
FlareSolverr 423, the rest under 120 each); the other ~2.4 GiB of "used" is host processes (LeadPipe API workers,
Chrome under XFCE/VNC, Grafana, Ollama).

Staging, measured locally (`docker stats`, OrbStack, after bootstrap): Twenty server 605 MiB, worker 692, LeadPipe DB
38, Twenty DB 51, Redis 26, Mailpit 10, board 6, about 1.43 GiB for the containers; the README's 1.8 GB is after the worker's queues
start (it settles near 820 MiB). Add the LeadPipe API (one gunicorn worker, `MemoryMax=1G`, about 250 MiB
resident) and the typical total is **about 2.0 GiB**. The ceiling is the sum of the limits: 4 160 MiB for the
containers (server 1 536, worker 1 280, three databases and Redis 512+512+128, Mailpit 128, board 64) plus 1 024 for
the API, **5.06 GiB**.

Verdict: **fits.** Typical 2.0 GiB against 6.2 GiB available leaves about 4.2 GiB. The ceiling leaves about
1.1 GiB, the level production alone reached on 11-14 (COV-36), so the 4 GiB swapfile is the backstop for that case and
staging must never overlap the collect. Disk is not a constraint (about 4 GiB of images, the swapfile, small data).

Gates the script enforces before it changes anything: at least 2 560 MiB available and 16 GiB free, none of the six
ports in use by anything but staging, no existing container, network or volume called `gtm-staging*` that is not the
`gtm-staging` compose project's, the resolved compose file still loopback-only with a limit on every container, and:

- it refuses while `leadpipe-collect.service` or `twenty-backup.service` runs;
- it refuses within 30 minutes before or after either timer: the collect (`OnCalendar=*-*-* 04:11:00 UTC`) and the
  backup (03:20 UTC plus up to 2 minutes), read from systemd each run; a timer it cannot read is a refusal;
- it refuses 04:00-05:30 UTC, the collect window (22:00-23:30 CST, 23:00-00:30 CDT). The timer is in UTC, so this
  window does not move with daylight time;
- it refuses 00:15-03:00 America/Chicago, the crm-ops nightly (launchd on the Mac at 00:45 local time; it runs the
  LeadPipe CLI, Twenty and the VPS Chrome here until 03:00 CT). Computed in Chicago time, so it follows daylight time:
  06:15-09:00 UTC in winter, 05:15-08:00 UTC in summer. Without tzdata it refuses.

These gates apply when staging is started by hand (`up`, `start`). Once it is up it stays up through the collect, the backup and the
nightly: the memory it takes (about 1.7 GB, a cap on every container) is watched by the `vps-memory-low` Grafana alert
(crm-ops COV-88: under 1.5 GB available for 10 minutes), and `headroom` stops it below 800 MiB.

## Steps

All on the Mac unless the line starts with `ssh vps`. After this PR is merged, work from a clean worktree of main:

```bash
G=~/covalent-dev/worktrees/gtm-platform/vps-standup
git -C ~/covalent-dev/gtm-platform fetch origin
git -C ~/covalent-dev/gtm-platform worktree add --detach "$G" origin/main
```

**1. Generate the world and copy the repo.** The world is deterministic; the VPS regenerates it if absent, but the
registry LeadPipe deploys must come from the same generator commit.

```bash
cd "$G" && PYTHONPATH=src python3 -m gtm world --out out/world
ssh vps 'install -d -m 755 /opt/gtm-staging'
rsync -a --delete --exclude .git --exclude .venv --exclude out --exclude .state --exclude staging/.env \
  "$G"/ vps:/opt/gtm-staging/gtm-platform/
```

**1b. Refreshing the world later (after a generator change).** The host's world is data, not code: it is copied,
and the board serves it read-only. Three things go stale together, and the first one fails loudly, the second quietly.

```bash
cd "$G" && PYTHONPATH=src python3 -m gtm world --out out/world --day0 "$(date -u +%F)"   # a new day 0 per build
rsync -a --delete out/world/ vps:/opt/gtm-staging/world/
ssh vps 'install -m 444 /opt/gtm-staging/world/registry/sources.json \
  /opt/gtm-staging/world/registry/coverage.json /opt/leadpipe-staging/registry/'
ssh vps 'docker restart gtm-staging-demo-board'
```

- **The world** must be the one the runner checks: `gtm demo --vps` refuses a host whose `manifest.json` hash is not
  the Mac's.
- **The registry** LeadPipe reads is a *copy* at `/opt/leadpipe-staging/registry`, made from the Mac's world at step 4.
  A new source set that is not copied there fails as `error: 'unknown source ids: <board>'` on every collect. (Or point
  `LEADPIPE_REGISTRY_DIR` at `/opt/gtm-staging/world/registry` in `/etc/leadpipe-staging/env` and skip the copy.)
- **The board container** must be restarted: `rsync --delete` replaces the directory a bind mount points at, and a
  running nginx keeps serving the deleted one, so every page 404s until it is restarted.

**2. Dry run, then the real preflight.** Read-only; fix anything it refuses.

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh --dry-run up'
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh preflight'
```

**3. Stand up.** Creates the swapfile if absent, directories, env files, units, and starts the six containers.

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh up'
```

It ends by checking that staging answers on loopback only and that the set of production containers is unchanged.
The first start pulls the Mailpit and nginx images (the others are already there, production's) and migrates Twenty's
database; allow 5-10 minutes. The `gtm world: ... world <hash>` line it prints must show the same hash as step 1 on
the Mac, because LeadPipe's registry (step 4) comes from the Mac's copy.

**4. Deploy LeadPipe to staging** from a LeadPipe worktree (never the live clone). It installs
`/opt/leadpipe-staging`, builds the venv, runs `leadpipe init` with the demo registry and installs and starts
`leadpipe-staging-intel` on 8197.

```bash
LP=~/covalent-dev/worktrees/job-search-automation-agent/staging-deploy
git -C ~/covalent-dev/job-search-automation-agent fetch origin
git -C ~/covalent-dev/job-search-automation-agent worktree add --detach "$LP" origin/main
cd "$LP"
export STAGING_HOST=vps STAGING_REMOTE_DIR=/opt/leadpipe-staging STAGING_ENV_FILE=/etc/leadpipe-staging/env \
  STAGING_UNIT=leadpipe-staging-intel STAGING_PORT=8197 STAGING_ROLE=leadpipe_staging_intel \
  STAGING_DB=leadpipe_staging STAGING_CRM_URL=https://crm-staging.covalent-ai.dev STAGING_REGISTRY_DIR="$G/out/world/registry"
STAGING_DRY_RUN=1 deploy/deploy-staging.sh      # prints the plan
deploy/deploy-staging.sh
```

**5. Twenty workspace and API key (by hand, over an ssh tunnel).** The tunnel must use local port 3010, because
Twenty's `SERVER_URL` is `http://127.0.0.1:3010` and its page calls that address. The local OrbStack staging stack
also uses 3010 (and the demo runner uses it): stop it first, or `ssh -L` fails with "address already in use", which
is the safe outcome. `compose -p` needs no checkout and keeps its data.

```bash
docker --context orbstack compose -p gtm-staging stop      # the local stack; data kept
ssh -N -L 3010:127.0.0.1:3010 vps                          # leave running; Ctrl-C when done
docker --context orbstack compose -p gtm-staging start     # afterwards, when the tunnel is closed
```

In the browser (labels may differ slightly in Twenty v2.46):

1. Open `http://127.0.0.1:3010`, choose **Continue with Email**, sign up with a test account (any made-up address,
   and a throwaway password, not a real one) and create the workspace, for example "GTM Staging". Skip invitations
   and onboarding extras.
2. **Settings** (bottom of the left menu) > **APIs & Webhooks** > **+ Create API key**. Name it `gtm-staging`, set a
   long expiry, **Save**, and copy the key from the dialog (it is shown once).
3. Close the tunnel.

Then store the key on the VPS; the prompt hides it and it goes only into the two root-only env files:

```bash
ssh -t vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh set-api-key'
```

**6. crm-ops sync root.** From a crm-ops worktree (never `~/covalent-dev/crm-ops`):

```bash
C=~/covalent-dev/worktrees/crm-ops/staging-sync
git -C ~/covalent-dev/crm-ops fetch origin
git -C ~/covalent-dev/crm-ops worktree add --detach "$C" origin/main
ssh vps 'install -d -m 755 /opt/twenty-sync-staging'
rsync -a --delete --exclude __pycache__ "$C"/sync "$C"/schema "$C"/requirements.txt vps:/opt/twenty-sync-staging/
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh sync-root'
```

**7. Finish.** Runs `staging/bin/bootstrap.sh` on the VPS: LeadPipe init, then Twenty `clear_demo`, `setup_schema`,
`setup_views`, `setup_dashboard` and the snapshot `reset.sh` restores. Disables the LeadPipe API's boot start (it is
started on demand).

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh finish'
```

**8. Memory headroom during a collection.** Two terminals. The sampler stops staging by itself if available RAM falls
below 800 MiB.

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh headroom 40 15'     # 10 minutes
ssh vps 'set -a; . /etc/leadpipe-staging/env; set +a; cd /opt/leadpipe-staging/app && for s in demo-feed demo-jsonld; do PYTHONPATH=src .venv/bin/python -m leadpipe run --source $s; done'
```

Record the "lowest available" line in COV-25.

**9. Always on; stop and start by hand.** Staging is not stopped on a schedule (COV-88): the demo is open for prospects in other
time zones around the clock. Stop it only to free memory (the `vps-memory-low` alert) or before a reset. Data is kept; units
and the swapfile stay. The containers have `restart: "no"`, so after a VPS reboot staging stays down until `start`.

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh stop'
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh start'     # later, outside the gates above
```

**10. Retire the COV-26 start/stop timers (once, COV-88).** `gtm-staging-start.timer` (03:05 CT) and `gtm-staging-stop.timer`
(20:40 CT) were installed by hand, not by `up`, and failed on every run from 2026-11-26 (`lib.sh` read an unset `HOME` under
systemd; fixed by a `${HOME:-/root}` default). This disables and removes both timers and their services, reloads systemd and
clears the failed state. It is safe to run again and leaves the stack as it is. Equivalent by hand:
`systemctl disable --now gtm-staging-start.timer gtm-staging-stop.timer`, `rm /etc/systemd/system/gtm-staging-{start,stop}.{timer,service}`,
`systemctl daemon-reload`, `systemctl reset-failed 'gtm-staging-*'`.

```bash
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh --dry-run retire-schedule'   # read the plan
ssh vps '/opt/gtm-staging/gtm-platform/staging/vps/standup.sh retire-schedule'
ssh vps 'systemctl list-timers --all | grep gtm-staging; systemctl list-units "gtm-staging-*" --all'   # nothing left
```

## Public hostnames for the hosted demo (COV-26)

Prospects open the demo through nginx on the same host; every staging port still binds 127.0.0.1.

| Hostname | Proxies to | Server block |
|---|---|---|
| `https://crm-staging.covalent-ai.dev` | staging Twenty, 127.0.0.1:3010 | `/etc/nginx/sites-available/crm-staging.covalent-ai.dev` |
| `https://staging.covalent-ai.dev` | `/intel/` staging LeadPipe 127.0.0.1:8197 (prefix stripped, as production does); `/` the demo board 127.0.0.1:8090 | `/etc/nginx/sites-available/staging.covalent-ai.dev` |

Mailpit (8025) stays private: it shows every staged email, so it is reached only over `ssh -L 8025:127.0.0.1:8025 vps`.

- **`staging.covalent-ai.dev` is open and read-only (COV-114, 12-03):** the public GTM demo the case study links to
  (Taxman 12-03: an open read-only demo, like CIRA's `/cira/`). No basic auth. `gtm-demo-public.conf` (installed to
  `/etc/nginx/conf.d/`) refuses every method but GET and HEAD with a JSON 403 the LeadPipe UI shows as its error
  text; the one exception is Grafana's panel query (`POST /status/api/ds/query`, read-only against the staging
  Prometheus). Per-IP rate limits: 10 requests/s (burst 60), CSV exports 6/min. Everything it shows is synthetic. The
  demo runner is unaffected: it reaches LeadPipe through the ssh tunnel, not nginx.
- `crm-staging.covalent-ai.dev` (Twenty) stays behind basic auth, user `demo`, file `/etc/nginx/.htpasswd-staging`: Twenty
  has sign-up and write paths no proxy rule can make safe. The plaintext password is in `/root/staging-demo-credentials`
  (root, mode 600). Read it on the VPS; never paste it into the repo or a ticket.
- The server blocks are copied in `staging/vps/nginx/` (installed by hand to `/etc/nginx/sites-available/`, linked into
  `sites-enabled`, `nginx -t` before every reload).
- TLS: certbot webroot, one certificate per hostname (like production's `crm.covalent-ai.dev`), webroot
  `/var/www/acme-staging`, `renew_hook = systemctl reload nginx`. The ACME path is served without auth on port 80.
- Twenty's `SERVER_URL` is `https://crm-staging.covalent-ai.dev` on the VPS (`standup.sh` exports
  `GTM_STAGING_SERVER_URL`; the local Mac stack keeps `http://127.0.0.1:3010`). Logins through an `ssh -L 3010` tunnel
  may now redirect to the public hostname; use the public hostname.
- When staging is stopped both hostnames answer 502; production server blocks are not touched.

## For COV-65 (the demo's nightly and sends steps)

The crm-ops staging profile reaches the VPS over `ssh vps`, runs the LeadPipe CLI from `/opt/leadpipe-staging/app`
with `/etc/leadpipe-staging/env`, loads `/etc/twenty-sync-staging/env` (derived from the sync root's directory name)
and curls `127.0.0.1:8197` and `:3010` on the VPS. `standup.sh profile` prints the values:

```
CRM_OPS_PROFILE=staging
CRM_OPS_STAGING_SSH_HOST=vps
CRM_OPS_STAGING_LEADPIPE_ROOT=/opt/leadpipe-staging/app
CRM_OPS_STAGING_LEADPIPE_ENV=/etc/leadpipe-staging/env
CRM_OPS_STAGING_SYNC_ROOT=/opt/twenty-sync-staging
CRM_OPS_STAGING_LEADPIPE_URL=http://127.0.0.1:8197
CRM_OPS_STAGING_TWENTY_URL=http://127.0.0.1:3010
CRM_OPS_STAGING_SMTP=127.0.0.1:11025              # through: ssh -N -L 11025:127.0.0.1:1025 -L 18025:127.0.0.1:8025 vps
CRM_OPS_STAGING_MAILPIT_URL=http://127.0.0.1:18025
```

`CRM_OPS_STAGING_ROOT`, `_NIGHTLY_TOML`, `_SENDS_TOML` and `_MX_FIXTURES` are Mac-side; `gtm demo --vps vps` chooses them
(a folder in the run's output, copies of crm-ops's two config files, a map of every world domain to `valid`) and opens the
tunnel itself. The run needs the VPS stack up (`start`; the runner starts it if it is down) and LeadPipe's API running.
See `demo/README.md` for the invocation.

## Teardown (staging only)

```bash
standup.sh teardown                    # remove containers, keep data
standup.sh teardown --volumes          # also delete the gtm-staging-* volumes and the snapshot
standup.sh teardown --purge            # also staging's directories, env files and units (including /opt/gtm-staging)
standup.sh teardown --swap             # also swapoff and delete /swapfile and its fstab line
```

Each removal is on an allowlist of the paths in the table above; the script never removes an image (Twenty's image is
production's too), a network or a volume that is not the project's, or any production path.

## Rollback if a step goes wrong

`standup.sh stop` first. If memory is the problem, `teardown`. Production is not modified by any step; if a
production container is ever affected, `up` and `finish` report it, and `teardown --purge` returns the host to its
previous state apart from the swapfile (kept until `--swap`).
