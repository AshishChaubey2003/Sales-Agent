#!/usr/bin/env bash
# `docker compose` for the production stack, always with the right files.
#   bash scripts/prod/compose.sh ps
#   bash scripts/prod/compose.sh logs --tail=100 api
# It refuses commands that delete volumes: the volumes ARE the customer data.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env.production}"

verb=""
for arg in "$@"; do
  case "$arg" in
    down | rm | volume) verb="${verb:-$arg}" ;;
    exec | run | logs | up | build | ps | config | restart | stop | start) verb="${verb:-$arg}" ;;
  esac
done
case "$verb" in
  volume) echo "STOPPED: volume commands are not allowed here." >&2; exit 1 ;;
  down | rm)
    for arg in "$@"; do
      case "$arg" in
        --volumes* | --volume* | -[!-]*v* | -v*)
          echo "STOPPED: '$verb $arg' would delete the databases. Not allowed here." >&2
          exit 1
          ;;
      esac
    done
    ;;
esac

[ -r "$ENV_FILE" ] || { echo "STOPPED: $ENV_FILE is missing. Run scripts/prod/init_secrets.py first." >&2; exit 1; }

# Images are tagged with the commit they were built from, so an older version can be
# started again: check out the old commit and run deploy.sh.
if [ -z "${IMAGE_TAG:-}" ]; then
  IMAGE_TAG="$(git -C "$ROOT" rev-parse --short=12 HEAD 2>/dev/null || echo local)"
fi
export IMAGE_TAG
exec docker compose --env-file "$ENV_FILE" -f "$ROOT/compose.prod.yaml" "$@"
