#!/usr/bin/env bash
# First VPS stand-up of the staging stack (COV-25). Runs on the VPS, as root (Taxman or an agent).
# Runbook: docs/vps-staging.md. The VPS also runs production; this script only adds staging beside it.
#
#   standup.sh [--dry-run] <command> [args]
#
#   preflight        read-only checks; changes nothing
#   up               preflight, 4 GiB swapfile if absent, directories, root-only env files, systemd units, the
#                    gtm-staging compose project (127.0.0.1 only), then checks production is untouched
#   set-api-key      reads the staging Twenty API key from the terminal (not echoed) into the two env files
#   sync-root        builds the venv of the crm-ops sync root (after its files were rsynced)
#   finish           runs staging/bin/bootstrap.sh against the deployed LeadPipe and the sync root:
#                    LeadPipe init, then Twenty schema, views, dashboard and the reset snapshot
#   start / stop     bring the stack back / stop it by hand (data kept). Staging is always on: nothing stops it
#                    on a schedule (COV-88), so stop it only to free memory or before a reset
#   retire-schedule  removes the COV-26 gtm-staging-start/stop timers and services (they failed every run); safe to
#                    run again, a no-op once they are gone
#   status           memory, swap, containers, units, ports
#   headroom [N] [S] N samples S seconds apart of memory headroom; stops staging below the floor
#   profile          prints the CRM_OPS_STAGING_* values the crm-ops staging profile needs (COV-65)
#   teardown [--volumes] [--purge] [--swap]
#                    stop and remove staging only. --volumes deletes its data, --purge also its directories, env
#                    files and units, --swap removes the swapfile. Never an image, network or volume it did not
#                    create, and never anything of production's.
#
# --dry-run prints every command that would change something and runs only the read-only checks.
# Staging never starts while production's collect or backup runs, within 30 minutes of either timer, in the collect
# window (04:00-05:30 UTC) or in the crm-ops nightly window (00:15-03:00 America/Chicago).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../bin/lib.sh
. "$HERE/../bin/lib.sh"

# ---- where staging lives on the VPS: nothing here is production's --------------------------------------------
OPT=/opt/gtm-staging
REPO_CANON="$OPT/gtm-platform"
WORLD="$OPT/world"
LP_DIR=/opt/leadpipe-staging            # LeadPipe's deploy-staging.sh installs here; the app is $LP_DIR/app
LP_APP="$LP_DIR/app"
LP_ENV_DIR=/etc/leadpipe-staging
LP_ENV="$LP_ENV_DIR/env"
LP_UNIT=leadpipe-staging-intel
SYNC_ROOT=/opt/twenty-sync-staging      # crm-ops's sync/ and schema/; /etc/<this name>/env is its env file
SYNC_ENV_DIR=/etc/twenty-sync-staging
SYNC_ENV="$SYNC_ENV_DIR/env"
SYNC_STATE_DIR=/var/lib/twenty-sync-staging
SWAPFILE=/swapfile
SWAP_GIB=4
STAGING_PORTS=(3010 5434 8025 1025 8090 8197 3110 9190 9191)
# Twenty is served publicly at this hostname through nginx (COV-26; the container still binds 127.0.0.1:3010).
export GTM_STAGING_SERVER_URL="${GTM_STAGING_SERVER_URL:-https://crm-staging.covalent-ai.dev}"
UNIT_DIR=/etc/systemd/system

# ---- thresholds (the VPS had 6.2 GiB available on 2026-11-20 and 1.1 GiB on 11-14) -----------------------------
MIN_AVAIL_MB="${GTM_STANDUP_MIN_AVAILABLE_MB:-2560}"   # typical stack ~2.1 GiB, plus margin for production
MIN_DISK_MB="${GTM_STANDUP_MIN_DISK_MB:-16384}"        # 4 GiB swap, ~4 GiB images, data, headroom
FLOOR_MB="${GTM_STANDUP_FLOOR_MB:-800}"                # headroom: stop staging when available RAM drops below
TIMER_GUARD_S=1800                                     # 30 minutes either side of production's collect and backup
# production's timers on the VPS (systemctl list-timers): the collect is OnCalendar 04:11 UTC, the backup 03:20 UTC (+0-2 min)
PROD_TIMERS=("leadpipe-collect.timer|collect" "twenty-backup.timer|backup")
COLLECT_START_MIN=240                                  # 04:00 UTC: the collect window (22:00 CST / 23:00 CDT) ...
COLLECT_END_MIN=330                                    # ... to 05:30 UTC; the timer is in UTC, so this is too
# The crm-ops nightly runs from launchd on the Mac at 00:45 local time (America/Chicago) and works on the VPS (LeadPipe
# CLI, Twenty, the VPS Chrome for the contact step) until 03:00 CT (plan risks). Kept in Chicago time, so it follows DST.
NIGHTLY_TZ=America/Chicago
NIGHTLY_START_MIN=15                                   # 00:15 CT: 30 minutes before the 00:45 CT start ...
NIGHTLY_END_MIN=180                                    # ... to 03:00 CT
MEMINFO="${GTM_MEMINFO:-/proc/meminfo}"

DRY=0
problems=0

dry() { [ "$DRY" = 1 ]; }
run() { printf '+'; printf ' %q' "$@"; printf '\n'; dry || "$@"; }
note() { printf '    %s\n' "$*"; }
warn() { printf 'WARN: %s\n' "$*" >&2; }
refuse() { printf 'REFUSED: %s\n' "$*" >&2; problems=$((problems + 1)); }
# A fact about the host that a dry run on another machine cannot establish is a warning there, a refusal on the VPS.
host_fact() { if dry; then warn "$* (dry run: not established here)"; else refuse "$*"; fi; }

compose_dummy() {
  # `compose config` without staging/.env: stand-in secrets, never used for anything but validating names.
  env GTM_STAGING_TWENTY_DB_PASSWORD=x GTM_STAGING_TWENTY_ENCRYPTION_KEY=x GTM_STAGING_LEADPIPE_DB_PASSWORD=x \
    GTM_WORLD_DIR="$WORLD" "${DOCKER[@]}" compose -f "$STAGING_DIR/compose.yaml" --env-file /dev/null "$@"
}

# ---- preflight -------------------------------------------------------------------------------------------------
check_tools() {
  local t
  for t in docker python3 openssl curl ss systemctl swapon rsync; do
    command -v "$t" >/dev/null 2>&1 || host_fact "$t is not installed"
  done
  if command -v docker >/dev/null 2>&1 && ! "${DOCKER[@]}" compose version >/dev/null 2>&1; then
    host_fact "docker compose is not available"
  fi
  if [ "$(id -u)" != 0 ]; then host_fact "run as root"; fi
  if ! dry && [ "$REPO_ROOT" != "$REPO_CANON" ]; then
    refuse "this checkout is $REPO_ROOT; staging runs from its own directory, $REPO_CANON"
  fi
}

# check_timer TIMER LABEL NOW: refuses within TIMER_GUARD_S before its next run or after its last one. A next run that
# cannot be read is a refusal on the VPS (fail closed).
check_timer() {
  local timer="$1" label="$2" now="$3" next last next_s last_s
  next="$(systemctl show "$timer" -p NextElapseUSecRealtime --value 2>/dev/null || true)"
  last="$(systemctl show "$timer" -p LastTriggerUSec --value 2>/dev/null || true)"
  if [ -n "$next" ] && next_s="$(date -d "$next" +%s 2>/dev/null)"; then
    if [ $((next_s - now)) -lt "$TIMER_GUARD_S" ]; then
      refuse "production's $label timer fires in $(( (next_s - now) / 60 )) min ($next); the guard is $((TIMER_GUARD_S / 60)) min"
    else
      note "next production $label: $next (in $(( (next_s - now) / 60 )) min)"
    fi
  else
    host_fact "cannot read $timer's next run, so the 30-minute guard cannot be applied"
  fi
  if [ -n "$last" ] && last_s="$(date -d "$last" +%s 2>/dev/null)"; then
    if [ $((now - last_s)) -ge 0 ] && [ $((now - last_s)) -lt "$TIMER_GUARD_S" ]; then
      refuse "production's $label timer fired $(( (now - last_s) / 60 )) min ago ($last); the guard is $((TIMER_GUARD_S / 60)) min"
    fi
  fi
}

minute_of_day() { local hm; hm="$(TZ="$1" date -d "@$2" +%H:%M)"; echo $(( 10#${hm%:*} * 60 + 10#${hm#*:} )); }

check_production_busy() {
  local now t mins offset
  now="${GTM_STANDUP_NOW:-$(date -u +%s)}"   # the override is for the tests
  if systemctl is-active --quiet leadpipe-collect.service 2>/dev/null; then
    refuse "production's leadpipe-collect.service is running"
  fi
  if systemctl is-active --quiet twenty-backup.service 2>/dev/null; then
    refuse "production's twenty-backup.service is running"
  fi
  for t in "${PROD_TIMERS[@]}"; do check_timer "${t%%|*}" "${t#*|}" "$now"; done
  mins="$(minute_of_day UTC "$now")"
  if [ "$mins" -ge "$COLLECT_START_MIN" ] && [ "$mins" -lt "$COLLECT_END_MIN" ]; then
    refuse "it is $(date -u -d "@$now" +%H:%M) UTC, inside production's collect window 04:00-05:30 UTC: no staging work"
  fi
  # Without tzdata, TZ=America/Chicago silently means UTC; only a Central offset proves the zone was read.
  offset="$(TZ="$NIGHTLY_TZ" date -d "@$now" +%z 2>/dev/null || true)"
  case "$offset" in
    -0600|-0500)
      mins="$(minute_of_day "$NIGHTLY_TZ" "$now")"
      if [ "$mins" -ge "$NIGHTLY_START_MIN" ] && [ "$mins" -lt "$NIGHTLY_END_MIN" ]; then
        refuse "it is $(TZ="$NIGHTLY_TZ" date -d "@$now" +%H:%M) CT, inside the crm-ops nightly window 00:15-03:00 CT (it starts 00:45 CT and works on this host): no staging work"
      fi ;;
    *) host_fact "cannot read the time in $NIGHTLY_TZ (tzdata), so the crm-ops nightly guard cannot be applied" ;;
  esac
}

meminfo_mb() { awk -v k="$1:" '$1 == k {printf "%d", $2 / 1024}' "$MEMINFO"; }

check_memory() {
  local avail total swap_total swap_free
  if [ ! -r "$MEMINFO" ]; then host_fact "cannot read $MEMINFO"; return; fi
  avail="$(meminfo_mb MemAvailable)"; total="$(meminfo_mb MemTotal)"
  swap_total="$(meminfo_mb SwapTotal)"; swap_free="$(meminfo_mb SwapFree)"
  case "$avail" in ''|*[!0-9]*) host_fact "cannot read MemAvailable from $MEMINFO"; return ;; esac
  note "memory: ${avail} MiB available of ${total} MiB; swap ${swap_free}/${swap_total} MiB free"
  if [ "$avail" -lt "$MIN_AVAIL_MB" ]; then
    refuse "only ${avail} MiB of memory is available; the stack needs ${MIN_AVAIL_MB} MiB (typical ~2.1 GiB, plus margin)"
  fi
}

check_disk() {
  local avail
  avail="$(df -Pm / | awk 'NR == 2 {print $4}')"
  note "disk: ${avail} MiB free on /"
  [ "${avail:-0}" -ge "$MIN_DISK_MB" ] || refuse "only ${avail} MiB free on /; need ${MIN_DISK_MB} MiB"
}

port_owned_by_staging() {
  local port="$1" owners
  if [ "$port" = 8197 ] && systemctl is-active --quiet "$LP_UNIT.service" 2>/dev/null; then return 0; fi
  owners="$("${DOCKER[@]}" ps --filter "publish=$port" --format '{{.Names}}' 2>/dev/null || true)"
  [ -n "$owners" ] && ! printf '%s\n' "$owners" | grep -qv '^gtm-staging-'
}

check_ports() {
  local p busy=""
  command -v ss >/dev/null 2>&1 || return 0
  for p in "${STAGING_PORTS[@]}"; do
    if [ -n "$(ss -Hltn "sport = :$p" 2>/dev/null)" ]; then
      if port_owned_by_staging "$p"; then note "port $p: already staging's"; else busy="$busy $p"; fi
    fi
  done
  if [ -n "$busy" ]; then refuse "port(s)$busy are in use by something that is not staging"; else note "ports ${STAGING_PORTS[*]} are free or staging's"; fi
}

# Everything named gtm-staging* must carry the gtm-staging compose label, or it is somebody else's.
check_clashes() {
  local kind other ours all
  command -v docker >/dev/null 2>&1 || return 0
  for kind in container network volume; do
    case "$kind" in
      container) all="$("${DOCKER[@]}" ps -a --filter name=gtm-staging --format '{{.Names}}' 2>/dev/null || true)"
                 ours="$("${DOCKER[@]}" ps -a --filter name=gtm-staging --filter label=com.docker.compose.project=gtm-staging --format '{{.Names}}' 2>/dev/null || true)" ;;
      network)   all="$("${DOCKER[@]}" network ls --filter name=gtm-staging --format '{{.Name}}' 2>/dev/null || true)"
                 ours="$("${DOCKER[@]}" network ls --filter name=gtm-staging --filter label=com.docker.compose.project=gtm-staging --format '{{.Name}}' 2>/dev/null || true)" ;;
      volume)    all="$("${DOCKER[@]}" volume ls --filter name=gtm-staging --format '{{.Name}}' 2>/dev/null || true)"
                 ours="$("${DOCKER[@]}" volume ls --filter name=gtm-staging --filter label=com.docker.compose.project=gtm-staging --format '{{.Name}}' 2>/dev/null || true)" ;;
    esac
    other="$(comm -23 <(printf '%s\n' "$all" | sort -u | sed '/^$/d') <(printf '%s\n' "$ours" | sort -u | sed '/^$/d'))"
    if [ -n "$other" ]; then refuse "$kind name(s) already taken by something that is not the gtm-staging project: $(printf '%s' "$other" | tr '\n' ' ')"; fi
  done
  note "no clash with production's containers, networks or volumes"
}

# The compose file is the contract: names, loopback binds, memory limits. Checked on the resolved config.
check_compose_contract() {
  command -v docker >/dev/null 2>&1 || return 0
  local json
  if ! json="$(compose_dummy config --format json 2>&1)"; then refuse "docker compose config failed: $(printf '%s' "$json" | head -3)"; return; fi
  printf '%s' "$json" | python3 -c '
import json, sys
cfg = json.load(sys.stdin)
allowed = {int(p) for p in sys.argv[1:]}
bad, total = [], 0
if cfg.get("name") != "gtm-staging":
    bad.append("project is %r, not gtm-staging" % cfg.get("name"))
for name, s in cfg["services"].items():
    if not s.get("container_name", "").startswith("gtm-staging-"):
        bad.append("%s: container name %r" % (name, s.get("container_name")))
    if int(s.get("mem_limit") or 0) <= 0:
        bad.append("%s: no memory limit" % name)
    total += int(s.get("mem_limit") or 0)
    if s.get("network_mode") == "host" or s.get("privileged"):
        bad.append("%s: host network or privileged" % name)
    # The Twenty, postgres:16/17 and redis:8 tags are the images production runs; re-pulling one would move the tag
    # under production, whose next compose up would then recreate its containers on a different image.
    if s.get("pull_policy") not in (None, "missing", "if_not_present"):
        bad.append("%s: pull_policy %r (only missing: the image tags are shared with production)" % (name, s.get("pull_policy")))
    for p in s.get("ports", []):
        if p.get("host_ip") != "127.0.0.1":
            bad.append("%s: port %s is not bound to 127.0.0.1" % (name, p.get("published")))
        if int(p["published"]) not in allowed:
            bad.append("%s: port %s is not one of staging ports" % (name, p["published"]))
for key, v in (cfg.get("volumes") or {}).items():
    if not str(v.get("name", key)).startswith("gtm-staging-"):
        bad.append("volume %s" % v.get("name", key))
if bad:
    print("; ".join(bad)); sys.exit(1)
print("compose contract ok: %d services, memory limits total %d MiB" % (len(cfg["services"]), total // 2**20))
' "${STAGING_PORTS[@]}" > >(sed 's/^/    /') || refuse "the compose file breaks the staging contract (see above)"
}

preflight() {
  say "preflight (read-only)"
  check_tools
  check_production_busy
  check_memory
  check_disk
  check_ports
  check_clashes
  check_compose_contract
  if [ "$problems" -gt 0 ]; then
    printf 'preflight: %d problem(s); nothing was changed\n' "$problems" >&2
    return 1
  fi
  say "preflight passed"
}

# ---- steps -----------------------------------------------------------------------------------------------------
ensure_swap() {
  local active fstype
  active="$(swapon --show --noheadings 2>/dev/null || true)"
  if [ -n "$active" ]; then say "swap is already active: not creating a swapfile"; note "$active"; return 0; fi
  if [ -e "$SWAPFILE" ]; then
    die "$SWAPFILE exists but is not active swap; look at it by hand rather than overwrite it"
  fi
  say "creating a ${SWAP_GIB} GiB swapfile at $SWAPFILE (Taxman's OK 2026-11-19)"
  fstype="$(stat -f -c %T / 2>/dev/null || echo unknown)"
  case "$fstype" in
    btrfs|zfs) die "$fstype cannot hold a swapfile this way; make it by hand" ;;
  esac
  # ext4 on the VPS; dd if fallocate is refused (the file did not exist a moment ago, so removing it is safe)
  if ! run fallocate -l "${SWAP_GIB}G" "$SWAPFILE"; then
    run /bin/rm -f -- "$SWAPFILE"
    run dd if=/dev/zero of="$SWAPFILE" bs=1M count=$((SWAP_GIB * 1024)) status=none
  fi
  run chmod 600 "$SWAPFILE"
  run mkswap "$SWAPFILE"
  run swapon "$SWAPFILE"
  dry || grep -q "^$SWAPFILE " <<<"$(swapon --show --noheadings)" || die "swapon did not activate $SWAPFILE"
  if ! grep -qs "^$SWAPFILE " /etc/fstab; then
    printf '+ append to /etc/fstab: %s none swap sw 0 0\n' "$SWAPFILE"
    if ! dry; then
      # a last line without its newline would otherwise be joined to ours (the root mount, say)
      [ ! -s /etc/fstab ] || [ -z "$(tail -c1 /etc/fstab)" ] || printf '\n' >> /etc/fstab
      printf '%s none swap sw 0 0\n' "$SWAPFILE" >> /etc/fstab
    fi
  fi
}

# put_secret_file PATH : content on stdin. Written once, mode 600, never overwritten, values never printed.
put_secret_file() {
  local path="$1" content
  content="$(cat)"
  if [ -e "$path" ]; then note "keep $path (exists)"; return 0; fi
  printf '+ write %s (root, mode 600; names: %s)\n' "$path" "$(printf '%s\n' "$content" | grep -v '^#' | cut -d= -f1 | tr '\n' ' ')"
  dry && return 0
  ( umask 077; printf '%s\n' "$content" > "$path.tmp" )
  chmod 600 "$path.tmp"   # a leftover .tmp would have kept its own mode
  mv "$path.tmp" "$path"
}

write_env_files() {
  local lp_pw intel_pw
  run install -d -m 755 "$OPT"
  run install -d -m 700 "$LP_ENV_DIR" "$SYNC_ENV_DIR"
  run install -d -m 700 "$SYNC_STATE_DIR"
  # staging/.env: the same names and generators as staging/bin/bootstrap.sh, so it finds the file and keeps it.
  put_secret_file "$ENV_FILE" <<EOF
# staging only; written by staging/vps/standup.sh $(date -u +%FT%TZ)
GTM_STAGING_TWENTY_DB_PASSWORD=$(openssl rand -hex 24)
GTM_STAGING_TWENTY_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr -d '\n')
GTM_STAGING_LEADPIPE_DB_PASSWORD=$(openssl rand -hex 24)
GTM_STAGING_TWENTY_API_KEY=
EOF
  if [ -f "$ENV_FILE" ]; then
    lp_pw="$(sed -n 's/^GTM_STAGING_LEADPIPE_DB_PASSWORD=//p' "$ENV_FILE")"
  else
    lp_pw=dry-run-placeholder
  fi
  intel_pw="$(openssl rand -hex 24)"
  # LeadPipe's staging environment (deploy-staging.sh refuses it unless it names the staging database and role).
  put_secret_file "$LP_ENV" <<EOF
LEADPIPE_DATABASE_URL=postgresql+psycopg://leadpipe_staging:${lp_pw}@127.0.0.1:5434/leadpipe_staging
LEADPIPE_INTEL_DATABASE_URL=postgresql+psycopg://leadpipe_staging_intel:${intel_pw}@127.0.0.1:5434/leadpipe_staging
LEADPIPE_INTEL_PASSWORD=${intel_pw}
LEADPIPE_REGISTRY_DIR=$LP_DIR/registry
EOF
  # The crm-ops sync scripts' environment (crm-ops sync/environment.py); the key is added by `set-api-key`.
  put_secret_file "$SYNC_ENV" <<EOF
TWENTY_API_URL=http://127.0.0.1:3010
TWENTY_API_KEY=
LEADPIPE_API_URL=http://127.0.0.1:8197
LEADPIPE_UI_URL=http://127.0.0.1:8197/intel
TWENTY_SYNC_STATE=$SYNC_STATE_DIR/state.json
EOF
}

install_units() {
  local unit
  for unit in gtm-staging twenty-sync-staging; do
    printf '+ sed ... %s/staging/systemd/%s.service.in > %s/%s.service\n' "$REPO_CANON" "$unit" "$UNIT_DIR" "$unit"
    dry || sed -e "s#@REPO@#$REPO_CANON#g" -e "s#@WORLD@#$WORLD#g" -e "s#@ROOT@#$SYNC_ROOT#g" \
      "$STAGING_DIR/systemd/$unit.service.in" > "$UNIT_DIR/$unit.service"
  done
  run systemctl daemon-reload
}

source_env() {
  set -a
  # shellcheck source=/dev/null
  . "$ENV_FILE"
  set +a
}

prod_containers() { "${DOCKER[@]}" ps --format '{{.Names}}' | grep -v '^gtm-staging-' | sort; }

postcheck() {
  local before="$1" after p line bad=0
  say "checking staging is on loopback only and production is untouched"
  for p in "${STAGING_PORTS[@]}"; do
    [ "$p" = 8197 ] && continue   # LeadPipe's API is started by its own deploy
    line="$(ss -Hltn "sport = :$p" | awk '{print $4}')"
    case "$line" in 127.0.0.1:"$p") ;; *) warn "port $p listens on '${line:-nothing}', not 127.0.0.1"; bad=1 ;; esac
  done
  after="$(prod_containers)"
  [ "$before" = "$after" ] || { warn "the production container set changed:"; diff <(printf '%s\n' "$before") <(printf '%s\n' "$after") >&2 || true; bad=1; }
  for line in "Twenty|http://127.0.0.1:3010/healthz" "Mailpit|http://127.0.0.1:8025/readyz" "demo board|http://127.0.0.1:8090/robots.txt"; do
    if curl -fsS -o /dev/null "${line#*|}"; then note "${line%%|*} answers"; else warn "${line%%|*} does not answer"; bad=1; fi
  done
  [ "$bad" = 0 ] || die "post-checks failed; run: $0 stop"
  say "memory now"; free -m
}

cmd_up() {
  preflight
  ensure_swap
  write_env_files
  install_units
  if [ ! -f "$WORLD/manifest.json" ]; then
    say "generating the synthetic world in $WORLD"
    run env -C "$REPO_ROOT" PYTHONPATH=src python3 -m gtm world --out "$WORLD"
  fi
  local before=""
  dry || before="$(prod_containers)"
  say "starting $PROJECT"
  if dry; then
    printf '+ GTM_WORLD_DIR=%s docker compose -p %s -f %s --env-file %s up -d --wait\n' "$WORLD" "$PROJECT" "$STAGING_DIR/compose.yaml" "$ENV_FILE"
    note "(dry run: skipping the post-checks)"
  else
    load_env; guard
    export GTM_WORLD_DIR="$WORLD"
    "${COMPOSE[@]}" up -d --wait
    sleep 20  # a container that dies after --wait returns (the Twenty worker once did)
    local stopped
    stopped="$("${COMPOSE[@]}" ps --all --status exited --format '{{.Name}}')"
    [ -z "$stopped" ] || die "exited after start: $stopped (docker logs <name>)"
    postcheck "$before"
  fi
  cat <<NEXT

==> staging containers are up. Next, from the runbook (docs/vps-staging.md): deploy LeadPipe (step 4), create the
    Twenty workspace and API key over an ssh tunnel (step 5), then: $0 set-api-key, sync-root, finish.
NEXT
}

cmd_start() {
  preflight
  dry || { load_env; guard; export GTM_WORLD_DIR="$WORLD"; }
  say "starting $PROJECT"
  run "${COMPOSE[@]}" up -d --wait
  if [ -f "$UNIT_DIR/$LP_UNIT.service" ]; then run systemctl start "$LP_UNIT.service"; fi
}

# The COV-26 schedule (start 03:05 and stop 20:40 America/Chicago) was installed by hand on the VPS, never by `up`. It failed
# every run from 2026-11-26 (HOME unbound under systemd) and it took the demo down through European and African mornings,
# so staging is now always on (COV-88). Idempotent: units that are already gone are skipped.
cmd_retire_schedule() {
  local unit found=0
  say "retiring the gtm-staging start/stop timers (staging stays as it is: up or down, by hand)"
  for unit in gtm-staging-start.timer gtm-staging-stop.timer; do
    if [ -f "$UNIT_DIR/$unit" ] || systemctl cat "$unit" >/dev/null 2>&1; then
      found=1
      run systemctl disable --now "$unit"
    fi
  done
  for unit in gtm-staging-start.timer gtm-staging-start.service gtm-staging-stop.timer gtm-staging-stop.service; do
    if [ -f "$UNIT_DIR/$unit" ]; then found=1; run /bin/rm -f -- "$UNIT_DIR/$unit"; fi
  done
  if [ "$found" = 0 ] && ! systemctl is-failed --quiet gtm-staging-start.service gtm-staging-stop.service 2>/dev/null; then
    note "already retired: no gtm-staging-start/stop units"
    return 0
  fi
  run systemctl daemon-reload
  run systemctl reset-failed gtm-staging-start.service gtm-staging-stop.service gtm-staging-start.timer gtm-staging-stop.timer || true
  dry || systemctl list-timers --all --no-pager | grep -E 'gtm-staging-(start|stop)' || note "no gtm-staging timers left"
}

cmd_stop() {
  say "stopping staging (data kept)"
  if [ -f "$UNIT_DIR/$LP_UNIT.service" ]; then
    run systemctl disable --now "$LP_UNIT.service"   # LeadPipe's deploy enables it; staging must not start at boot
  fi
  if systemctl is-active --quiet gtm-staging.service 2>/dev/null; then run systemctl stop gtm-staging.service; fi
  if [ -f "$ENV_FILE" ]; then
    export GTM_WORLD_DIR="$WORLD"
    source_env
    run "${COMPOSE[@]}" stop
  else
    note "no $ENV_FILE: no stack to stop"
  fi
  dry || free -m
}

cmd_set_api_key() {
  if [ ! -f "$ENV_FILE" ] || [ ! -f "$SYNC_ENV" ]; then
    if dry; then note "needs $ENV_FILE and $SYNC_ENV from 'up'"; else die "run 'up' first"; fi
  fi
  printf '+ read the key (hidden) and set GTM_STAGING_TWENTY_API_KEY in %s and TWENTY_API_KEY in %s\n' "$ENV_FILE" "$SYNC_ENV"
  dry && return 0
  local key
  printf 'Staging Twenty API key (input hidden): '
  read -rs key; printf '\n'
  [ -n "$key" ] || die "empty key"
  GTM_KEY="$key" python3 - "$ENV_FILE" GTM_STAGING_TWENTY_API_KEY "$SYNC_ENV" TWENTY_API_KEY <<'PY'
import os, sys
key = os.environ["GTM_KEY"]
for path, name in ((sys.argv[1], sys.argv[2]), (sys.argv[3], sys.argv[4])):
    lines = open(path).read().splitlines()
    out, seen = [], False
    for line in lines:
        if line.startswith(name + "="):
            out.append(name + "=" + key); seen = True
        else:
            out.append(line)
    if not seen:
        out.append(name + "=" + key)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
PY
  chmod 600 "$ENV_FILE" "$SYNC_ENV"
  say "key stored in the two root-only env files (not shown)"
}

cmd_sync_root() {
  run install -d -m 755 "$SYNC_ROOT"
  if ! dry; then
    [ -d "$SYNC_ROOT/sync" ] && [ -d "$SYNC_ROOT/schema" ] && [ -f "$SYNC_ROOT/requirements.txt" ] \
      || die "$SYNC_ROOT needs crm-ops's sync/, schema/ and requirements.txt (runbook step 6: rsync from a crm-ops worktree)"
  fi
  [ -d "$SYNC_ROOT/.venv" ] || { run python3 -m venv "$SYNC_ROOT/.venv"; run "$SYNC_ROOT/.venv/bin/pip" install --quiet -r "$SYNC_ROOT/requirements.txt"; }
}

cmd_finish() {
  preflight
  if ! dry; then
    [ -x "$LP_APP/.venv/bin/python" ] || die "LeadPipe is not deployed ($LP_APP/.venv): run its deploy/deploy-staging.sh first (runbook step 4)"
    [ -x "$SYNC_ROOT/.venv/bin/python" ] || die "run '$0 sync-root' first"
  fi
  say "bootstrap: LeadPipe init; Twenty schema, views, dashboard and snapshot once the API key is set"
  if dry; then
    printf '+ GTM_LEADPIPE_DIR=%s GTM_CRM_OPS_DIR=%s GTM_CRM_OPS_PYTHON=%s GTM_WORLD_DIR=%s %s/bin/bootstrap.sh\n' \
      "$LP_APP" "$SYNC_ROOT" "$SYNC_ROOT/.venv/bin/python" "$WORLD" "$STAGING_DIR"
  else
    GTM_LEADPIPE_DIR="$LP_APP" GTM_CRM_OPS_DIR="$SYNC_ROOT" GTM_CRM_OPS_PYTHON="$SYNC_ROOT/.venv/bin/python" \
      GTM_WORLD_DIR="$WORLD" "$STAGING_DIR/bin/bootstrap.sh"
  fi
  if [ -f "$UNIT_DIR/$LP_UNIT.service" ]; then
    run systemctl disable "$LP_UNIT.service"   # on demand only: the deploy enabled it
  fi
}

cmd_status() {
  free -m; swapon --show || true
  "${DOCKER[@]}" ps --filter name=gtm-staging- --format '{{.Names}} {{.Status}}' || true
  local ids
  mapfile -t ids < <("${DOCKER[@]}" ps -q --filter name=gtm-staging- 2>/dev/null)
  [ "${#ids[@]}" -eq 0 ] || "${DOCKER[@]}" stats --no-stream --format '{{.Name}} {{.MemUsage}}' "${ids[@]}" || true
  systemctl is-active "$LP_UNIT.service" gtm-staging.service 2>/dev/null || true
  ss -Hltn | awk '{print $4}' | grep -E ':(3010|5434|8025|1025|8090|8197)$' || true
}

# Samples memory while staging works (a collection, a demo run). Stops staging if available RAM falls below the floor.
cmd_headroom() {
  local n="${1:-40}" every="${2:-15}" i avail st sf swap_used stage min=999999 ids
  printf 'sampling %s x %ss; staging stops below %s MiB available\n' "$n" "$every" "$FLOOR_MB"
  for ((i = 1; i <= n; i++)); do
    avail="$(meminfo_mb MemAvailable)"
    case "$avail" in ''|*[!0-9]*) avail=0 ;; esac   # unreadable counts as no headroom: staging stops
    st="$(meminfo_mb SwapTotal)"; sf="$(meminfo_mb SwapFree)"; swap_used=$(( ${st:-0} - ${sf:-0} ))
    mapfile -t ids < <("${DOCKER[@]}" ps -q --filter name=gtm-staging- 2>/dev/null)
    stage="$([ "${#ids[@]}" -eq 0 ] || "${DOCKER[@]}" stats --no-stream --format '{{.MemUsage}}' "${ids[@]}" 2>/dev/null | awk '{v=$1; u=v; gsub(/[0-9.]/,"",u); gsub(/[A-Za-z]/,"",v); s+= (u=="GiB"? v*1024 : (u=="MiB"? v : v/1024))} END {printf "%d", s}')"
    [ "$avail" -ge "$min" ] || min="$avail"
    printf '%s available=%sMiB swap_used=%sMiB staging_containers=%sMiB min_available=%sMiB\n' "$(date -u +%T)" "$avail" "$swap_used" "${stage:-0}" "$min"
    if [ "$avail" -lt "$FLOOR_MB" ]; then
      warn "available memory ${avail} MiB is below ${FLOOR_MB} MiB: stopping staging"
      cmd_stop
      exit 2
    fi
    sleep "$every"
  done
  printf 'lowest available during the run: %s MiB (floor %s MiB)\n' "$min" "$FLOOR_MB"
}

# What the crm-ops staging profile (nightly/profiles.py) needs, so COV-65 can run the nightly and sends against this host.
cmd_profile() {
  cat <<EOF
# crm-ops staging profile for the VPS stack (set on the Mac that runs the nightly; no secrets here).
export CRM_OPS_PROFILE=staging
export CRM_OPS_STAGING_SSH_HOST=vps
export CRM_OPS_STAGING_LEADPIPE_ROOT=$LP_APP
export CRM_OPS_STAGING_LEADPIPE_ENV=$LP_ENV
export CRM_OPS_STAGING_SYNC_ROOT=$SYNC_ROOT
export CRM_OPS_STAGING_LEADPIPE_URL=http://127.0.0.1:8197
export CRM_OPS_STAGING_TWENTY_URL=http://127.0.0.1:3010
# Mailpit is on the VPS loopback; the sends step talks to it through this tunnel (local ports differ from the
# OrbStack stack's 1025/8025 so both can coexist):  ssh -N -L 11025:127.0.0.1:1025 -L 18025:127.0.0.1:8025 vps
export CRM_OPS_STAGING_SMTP=127.0.0.1:11025
export CRM_OPS_STAGING_MAILPIT_URL=http://127.0.0.1:18025
# Mac-local, chosen by COV-65 (not on the VPS):
#   CRM_OPS_STAGING_ROOT  CRM_OPS_STAGING_NIGHTLY_TOML  CRM_OPS_STAGING_SENDS_TOML  CRM_OPS_STAGING_MX_FIXTURES
# The jobs read $SYNC_ENV (derived: /etc/<sync root name>/env) over ssh and curl 127.0.0.1:8197 and :3010 on the VPS.
EOF
}

cmd_teardown() {
  local volumes=0 purge=0 swap=0 a
  for a in "$@"; do
    case "$a" in
      --volumes) volumes=1 ;;
      --purge) volumes=1; purge=1 ;;
      --swap) swap=1 ;;
      *) die "usage: teardown [--volumes] [--purge] [--swap]" ;;
    esac
  done
  say "teardown: staging only"
  if [ -f "$UNIT_DIR/$LP_UNIT.service" ]; then run systemctl disable --now "$LP_UNIT.service"; fi
  if systemctl is-active --quiet gtm-staging.service 2>/dev/null; then run systemctl stop gtm-staging.service; fi
  if [ -f "$ENV_FILE" ]; then
    export GTM_WORLD_DIR="$WORLD"
    source_env
    if [ "$volumes" = 1 ]; then
      run "${COMPOSE[@]}" down --remove-orphans --volumes
      run /bin/rm -f "$STATE_DIR/twenty-baseline.dump"
    else
      run "${COMPOSE[@]}" down --remove-orphans
    fi
  else
    note "no $ENV_FILE: no compose project to remove"
  fi
  if [ "$purge" = 1 ]; then
    # An allowlist of staging's own paths; each must be one of these exactly, never a production one.
    local path
    for path in "$UNIT_DIR/$LP_UNIT.service" "$UNIT_DIR/gtm-staging.service" "$UNIT_DIR/twenty-sync-staging.service" \
                "$LP_DIR" "$SYNC_ROOT" "$LP_ENV_DIR" "$SYNC_ENV_DIR" "$SYNC_STATE_DIR" "$OPT"; do
      case "$path" in
        /etc/systemd/system/leadpipe-staging-intel.service|/etc/systemd/system/gtm-staging.service|/etc/systemd/system/twenty-sync-staging.service) ;;
        /opt/leadpipe-staging|/opt/twenty-sync-staging|/etc/leadpipe-staging|/etc/twenty-sync-staging|/var/lib/twenty-sync-staging|/opt/gtm-staging) ;;
        *) die "refusing to remove $path: not on staging's allowlist" ;;
      esac
      run /bin/rm -rf -- "$path"
    done
    run systemctl daemon-reload
    note "$OPT included this checkout: rerun the rsync (runbook step 1) before another 'up'"
  fi
  if [ "$swap" = 1 ]; then
    if grep -q "^$SWAPFILE " <<<"$(swapon --show --noheadings 2>/dev/null || true)"; then run swapoff "$SWAPFILE"; fi
    run /bin/rm -f "$SWAPFILE"
    printf '+ remove the "%s none swap" line from /etc/fstab\n' "$SWAPFILE"
    dry || sed -i "\\#^$SWAPFILE none swap #d" /etc/fstab
  else
    note "swapfile kept (teardown --swap removes it)"
  fi
  say "production containers still running:"
  dry || "${DOCKER[@]}" ps --format '  {{.Names}} {{.Status}}' | grep -v ' gtm-staging-' | head -20
}

main() {
  local args=() a
  for a in "$@"; do if [ "$a" = --dry-run ]; then DRY=1; else args+=("$a"); fi; done
  set -- "${args[@]+"${args[@]}"}"
  local cmd="${1:-}"; shift || true
  if dry; then
    say "DRY RUN: every change is printed, none is made"
    SWAPFILE="${GTM_STANDUP_SWAPFILE:-$SWAPFILE}"   # dry runs only (the tests); a real run always uses /swapfile
  fi
  case "$cmd" in
    preflight) preflight ;;
    up) cmd_up ;;
    set-api-key) cmd_set_api_key ;;
    sync-root) cmd_sync_root ;;
    finish) cmd_finish ;;
    start) cmd_start ;;
    stop) cmd_stop ;;
    retire-schedule) cmd_retire_schedule ;;
    status) cmd_status ;;
    headroom) cmd_headroom "$@" ;;
    profile) cmd_profile ;;
    teardown) cmd_teardown "$@" ;;
    *) awk 'NR > 1 && /^#/ {sub(/^# ?/, ""); print} /^set -euo/ {exit}' "${BASH_SOURCE[0]}" >&2; exit 64 ;;
  esac
}

main "$@"
