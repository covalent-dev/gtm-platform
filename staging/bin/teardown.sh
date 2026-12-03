#!/usr/bin/env bash
# Stop the staging stack. With --volumes, also delete its data (the gtm-staging-* volumes and the Twenty
# snapshot); staging/.env stays, so a later bootstrap keeps the same secrets.
#
#   staging/bin/teardown.sh             stop and remove the containers; keep the data
#   staging/bin/teardown.sh --volumes   remove the data as well
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
load_env
guard
case "${1:-}" in
  "") say "stopping $PROJECT (data kept)"; "${COMPOSE[@]}" down --remove-orphans ;;
  --volumes)
    say "stopping $PROJECT and deleting its volumes"
    "${COMPOSE[@]}" down --remove-orphans --volumes
    rm -f "$STATE_DIR/twenty-baseline.dump"
    ;;
  *) die "usage: teardown.sh [--volumes]" ;;
esac
