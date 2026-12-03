# Shared by bootstrap.sh, reset.sh and teardown.sh. Sourced, not run.
set -euo pipefail

STAGING_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$STAGING_DIR/.." && pwd)"
ENV_FILE="$STAGING_DIR/.env"
# Where bootstrap.sh keeps the Twenty baseline dump that reset.sh restores. GTM_STATE_DIR moves it out of the checkout
# (a worktree has its own, empty .state), for example to ~/.local/state/gtm-staging; the VPS keeps the default.
STATE_DIR="${GTM_STATE_DIR:-$REPO_ROOT/.state/staging}"
PROJECT=gtm-staging
DOCKER=(docker ${GTM_DOCKER_CONTEXT:+--context "$GTM_DOCKER_CONTEXT"})
COMPOSE=("${DOCKER[@]}" compose -p "$PROJECT" -f "$STAGING_DIR/compose.yaml" --env-file "$ENV_FILE")
TWENTY_URL=http://127.0.0.1:3010
MAILPIT_URL=http://127.0.0.1:8025
LEADPIPE_DB_URL_BASE=postgresql+psycopg://leadpipe_staging
# What production owns on the VPS. Nothing here may name it.
PROD_PROJECTS=(twenty deploy)
# The VPS install and env files, and the Mac's two live checkouts that launchd runs from. systemd runs units without HOME
# (COV-88: the scheduled start failed here with "HOME: unbound variable"), so it has a default; a login shell sets it.
PROD_PATHS=(/opt/leadpipe /etc/leadpipe /opt/twenty-sync /etc/twenty-sync
            "${HOME:-/root}/covalent-dev/crm-ops" "${HOME:-/root}/covalent-dev/job-search-automation-agent")

say() { printf '==> %s\n' "$*"; }
die() { printf 'staging: %s\n' "$*" >&2; exit 1; }

guard() {
  # The project name is fixed in compose.yaml; refuse to run if anything says otherwise.
  local name
  name="$("${DOCKER[@]}" compose -f "$STAGING_DIR/compose.yaml" --env-file "$ENV_FILE" config --format json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
  [ "$name" = "$PROJECT" ] || die "compose project is '$name', not $PROJECT"
  for p in "${PROD_PROJECTS[@]}"; do [ "$name" != "$p" ] || die "refusing production's compose project $p"; done
  for v in GTM_LEADPIPE_DIR GTM_CRM_OPS_DIR GTM_WORLD_DIR; do
    local value="${!v:-}"
    [ -n "$value" ] || continue
    # resolved, so a symlink or a .. spelling cannot slip past
    value="$(cd "$value" 2>/dev/null && pwd -P || printf '%s' "$value")"
    for p in "${PROD_PATHS[@]}"; do
      local real
      real="$(cd "$p" 2>/dev/null && pwd -P || printf '%s' "$p")"
      case "$value" in "$real"|"$real"/*) die "$v=${!v} is production's $p" ;; esac
    done
  done
}

load_env() {
  [ -f "$ENV_FILE" ] || die "no $ENV_FILE: run staging/bin/bootstrap.sh"
  set -a; . "$ENV_FILE"; set +a
}

leadpipe() {
  # LeadPipe's CLI from a checkout (a worktree, not the live clone), against the staging database only.
  : "${GTM_LEADPIPE_DIR:?set GTM_LEADPIPE_DIR to a LeadPipe checkout (a worktree) with a .venv}"
  ( cd "$GTM_LEADPIPE_DIR" && env -u DEEPSEEK_API_KEY -u ANTHROPIC_API_KEY PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src \
      LEADPIPE_DATABASE_URL="$LEADPIPE_DB_URL_BASE:${GTM_STAGING_LEADPIPE_DB_PASSWORD}@127.0.0.1:5434/leadpipe_staging" \
      LEADPIPE_REGISTRY_DIR="${GTM_WORLD_DIR:-$REPO_ROOT/out/world}/registry" \
      .venv/bin/python -m leadpipe "$@" )
}

crm_ops_schema() {
  # crm-ops's schema scripts against the staging Twenty only.
  : "${GTM_CRM_OPS_DIR:?set GTM_CRM_OPS_DIR to a crm-ops checkout (a worktree) with httpx installed}"
  ( cd "$GTM_CRM_OPS_DIR" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. TWENTY_API_URL="$TWENTY_URL" \
      TWENTY_API_KEY="$GTM_STAGING_TWENTY_API_KEY" "${GTM_CRM_OPS_PYTHON:-python3}" -m "schema.$1" "${@:2}" )
}

twenty_psql() {
  "${DOCKER[@]}" exec -i gtm-staging-twenty-db psql -v ON_ERROR_STOP=1 -U twenty -d postgres -q "$@"
}
