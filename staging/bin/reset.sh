#!/usr/bin/env bash
# Put the running staging stack back to its bootstrapped state, for a fresh demo run:
#   LeadPipe: drop and recreate leadpipe_staging, then `leadpipe init` with the demo registry;
#   Twenty:   restore the snapshot bootstrap.sh took after the schema setup (workspace and API key included), from
#             $GTM_STATE_DIR/twenty-baseline.dump (default .state/staging in this checkout; GTM_REQUIRE_BASELINE=1 makes
#             a missing snapshot an error raised before anything is changed);
#   Mailpit:  delete every message;
#   the staging sync state (GTM_STAGING_SYNC_STATE, if that file exists): removed, so the next handoff starts clean.
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
guard
export GTM_WORLD_DIR="${GTM_WORLD_DIR:-$REPO_ROOT/out/world}"
if [ -n "${GTM_REQUIRE_BASELINE:-}" ] && [ ! -f "$STATE_DIR/twenty-baseline.dump" ]; then
  die "no Twenty baseline at $STATE_DIR/twenty-baseline.dump (bootstrap.sh writes it; GTM_STATE_DIR moves it): nothing was reset"
fi

say "LeadPipe: recreate leadpipe_staging"
"${DOCKER[@]}" exec -i gtm-staging-leadpipe-db psql -v ON_ERROR_STOP=1 -U leadpipe_staging -d postgres -q <<SQL
DROP DATABASE IF EXISTS leadpipe_staging WITH (FORCE);
CREATE DATABASE leadpipe_staging OWNER leadpipe_staging;
SQL
leadpipe init

# A dropped database loses its grants. If the staging API's role exists (LeadPipe's deploy-staging.sh creates it),
# give it back what create-intel-role.sh grants, so leadpipe-staging-intel can read the new tables.
INTEL_ROLE="${GTM_STAGING_INTEL_ROLE:-leadpipe_staging_intel}"
if [ "$("${DOCKER[@]}" exec gtm-staging-leadpipe-db psql -U leadpipe_staging -d leadpipe_staging -Atc \
      "select 1 from pg_roles where rolname = '$INTEL_ROLE'")" = "1" ]; then
  say "LeadPipe: grants for $INTEL_ROLE"
  "${DOCKER[@]}" exec -i gtm-staging-leadpipe-db psql -v ON_ERROR_STOP=1 -U leadpipe_staging -d leadpipe_staging -q <<SQL
GRANT CONNECT ON DATABASE leadpipe_staging TO $INTEL_ROLE;
GRANT USAGE ON SCHEMA public TO $INTEL_ROLE;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO $INTEL_ROLE;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO $INTEL_ROLE;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO $INTEL_ROLE;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO $INTEL_ROLE;
REVOKE CREATE ON SCHEMA public FROM $INTEL_ROLE;
SQL
fi

if [ -f "$STATE_DIR/twenty-baseline.dump" ]; then
  say "Twenty: restore the baseline"
  "${COMPOSE[@]}" stop twenty-worker twenty-server
  # Whatever happens below, Twenty comes back up rather than staying stopped.
  trap '"${COMPOSE[@]}" up -d twenty-server twenty-worker >/dev/null 2>&1 || true' EXIT
  twenty_psql <<SQL
DROP DATABASE IF EXISTS twenty_staging WITH (FORCE);
CREATE DATABASE twenty_staging OWNER twenty;
SQL
  "${DOCKER[@]}" exec -i gtm-staging-twenty-db pg_restore -U twenty -d twenty_staging --no-owner --exit-on-error \
    --single-transaction < "$STATE_DIR/twenty-baseline.dump"
  "${DOCKER[@]}" exec gtm-staging-twenty-redis redis-cli FLUSHALL >/dev/null
  "${COMPOSE[@]}" up -d --wait twenty-server twenty-worker
  trap - EXIT
else
  say "Twenty: no baseline yet (bootstrap.sh takes it once the API key is set); left as it is"
fi

SYNC_STATE="${GTM_STAGING_SYNC_STATE:-/var/lib/twenty-sync-staging/state.json}"
if [ -f "$SYNC_STATE" ]; then
  say "removing the staging sync state $SYNC_STATE"
  case "$SYNC_STATE" in *twenty-sync-staging*|"$REPO_ROOT"/*) rm -f "$SYNC_STATE" ;; *) die "refusing to remove $SYNC_STATE" ;; esac
fi

say "Mailpit: delete every message"
curl -fsS -X DELETE "$MAILPIT_URL/api/v1/messages" >/dev/null
say "reset done"
