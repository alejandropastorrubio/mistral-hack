#!/bin/sh
# VPS operator entry point. Use arco-data directly in a Render shell.
set -eu
cd "$(dirname "$0")"
case "${1:-snapshot}" in
    snapshot|backup)
        if [ "$#" -gt 0 ]; then shift; fi
        exec docker compose exec -T arco arco-data backup "$@"
        ;;
    wipe)
        shift
        exec docker compose run --rm --no-deps -T arco arco-data wipe "$@"
        ;;
    *)
        echo 'Usage: backup.sh [snapshot | wipe --confirm CLIENT [--yes] [--no-backup-check]]' >&2
        exit 2
        ;;
esac
