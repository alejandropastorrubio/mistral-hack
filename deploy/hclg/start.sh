#!/bin/sh
set -eu
: "${MARX_DATABASE_URL:?}" "${MARX_INVITE_TOKEN:?}" "${MARX_INVITE_EXPIRES:?}" "${MISTRAL_API_KEY:?}"
DESPATCH_PG_HUB=1 python -m despatch.live &
backend=$!
trap 'kill "$backend" 2>/dev/null || true' EXIT
python - <<'PY'
import time, urllib.request
for _ in range(60):
    try:
        urllib.request.urlopen('http://127.0.0.1:8080/live/sessions', timeout=2).close()
        break
    except OSError:
        time.sleep(1)
else:
    raise SystemExit("Internal backend did not start")
PY
python -m despatch.live.invitation
