#!/usr/bin/env bash
# Stand the staging stack up from nothing, or bring a stopped one back. Safe to rerun.
#
#   GTM_LEADPIPE_DIR=<LeadPipe worktree> GTM_CRM_OPS_DIR=<crm-ops worktree> staging/bin/bootstrap.sh
#
# 1. staging/.env with random secrets (first run only).
# 2. A synthetic world in out/world unless GTM_WORLD_DIR names one.
# 3. Every container up and healthy.
# 4. LeadPipe: `leadpipe init` into leadpipe_staging with the world's demo registry.
# 5. Twenty: once GTM_STAGING_TWENTY_API_KEY is in staging/.env (the workspace and its API key are made by hand
#    in the staging Twenty), crm-ops clear_demo, setup_schema, setup_views and setup_dashboard. Then a snapshot
#    of the Twenty database that reset.sh restores.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

if [ ! -f "$ENV_FILE" ]; then
  say "writing $ENV_FILE with random secrets"
  umask 077
  {
    echo "# staging only; written by bootstrap.sh $(date -u +%FT%TZ)"
    echo "GTM_STAGING_TWENTY_DB_PASSWORD=$(openssl rand -hex 24)"
    echo "GTM_STAGING_TWENTY_ENCRYPTION_KEY=$(openssl rand -base64 32 | tr -d '\n')"
    echo "GTM_STAGING_LEADPIPE_DB_PASSWORD=$(openssl rand -hex 24)"
    echo "GTM_STAGING_TWENTY_API_KEY="
  } > "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"
load_env
guard

WORLD="${GTM_WORLD_DIR:-$REPO_ROOT/out/world}"
if [ ! -f "$WORLD/manifest.json" ]; then
  say "generating the synthetic world in $WORLD"
  ( cd "$REPO_ROOT" && PYTHONPATH=src python3 -m gtm world --out "$WORLD" )
fi
export GTM_WORLD_DIR="$WORLD"

say "starting $PROJECT"
"${COMPOSE[@]}" up -d --wait
sleep 20  # a container that dies on start (the Twenty worker out of heap, once) does so after --wait returns
stopped="$("${COMPOSE[@]}" ps --all --status exited --format '{{.Name}}')"
[ -z "$stopped" ] || die "exited after start: $stopped (see: docker logs <name>)"

say "LeadPipe: init with the demo registry"
leadpipe init

if [ -z "${GTM_STAGING_TWENTY_API_KEY:-}" ]; then
  cat <<NEXT
==> Twenty is up at $TWENTY_URL with no workspace yet. Once:
    1. open $TWENTY_URL, sign up with a test account and create the staging workspace;
    2. Settings > APIs & Webhooks: create an API key;
    3. put it in $ENV_FILE as GTM_STAGING_TWENTY_API_KEY=... and rerun this script.
NEXT
  exit 0
fi

mkdir -p "$STATE_DIR"
if [ ! -f "$STATE_DIR/twenty-baseline.dump" ]; then
  say "Twenty: clear the sample records, then schema, views and dashboard (crm-ops)"
  crm_ops_schema clear_demo --apply
  crm_ops_schema setup_schema
  crm_ops_schema setup_views
  crm_ops_schema setup_dashboard
  say "Twenty: snapshot for reset.sh"
  "${DOCKER[@]}" exec gtm-staging-twenty-db pg_dump -U twenty -d twenty_staging -Fc > "$STATE_DIR/twenty-baseline.dump.tmp"
  mv "$STATE_DIR/twenty-baseline.dump.tmp" "$STATE_DIR/twenty-baseline.dump"  # never a half-written baseline
fi
say "staging is up: Twenty $TWENTY_URL, LeadPipe DB 127.0.0.1:5434, Mailpit $MAILPIT_URL, board http://127.0.0.1:8090"
