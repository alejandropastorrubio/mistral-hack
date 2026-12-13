#!/usr/bin/env bash
# Container entrypoint for the single-tenant pilot (Render disk or VPS volume).
#
# Checks that /app/_local is a real persistent mount for this client (ARCO_CLIENT) and that the
# port matches the data file names, then drops root and runs the command as the "arco" user.
# The server holds an flock on $DATA/.arco-server.lock for its whole life (fd 9, inherited through
# exec), so `arco-data restore|wipe` refuse to run next to it, from any container on the disk.
# ARCO_MAINTENANCE=1 replaces the server with a 503 placeholder on the same port (Render needs a
# bound port): no client data is served and the disk is free for restore/wipe over SSH.
set -euo pipefail

# Root's own commands never come from the arco-owned venv on the image PATH; the app gets it back.
APP_PATH="$PATH"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
DATA=/app/_local
[[ "${ARCO_DATA_DIR:-$DATA}" == "$DATA" ]] || { echo "Pilot storage must be mounted at $DATA" >&2; exit 64; }
MARKER="$DATA/.arco-pilot-data"
APP_USER=arco
die() { echo "entrypoint: $*" >&2; exit 64; }

client="${ARCO_CLIENT:-}"
[[ "$client" =~ ^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$ ]] \
  || die "ARCO_CLIENT must be the client's subdomain slug (lowercase letters, digits, hyphens), got '${client}'"

# The archive DB and hub log are named after the port (_local/live/archive-10000.db): a different
# port starts an empty archive next to the real one, which looks like data loss.
[[ "${DESPATCH_PORT:-10000}" == "10000" ]] || die "DESPATCH_PORT must stay 10000 (the data file names include it)"

if [[ "${ARCO_REQUIRE_PERSISTENT_DISK:-1}" == "1" ]]; then
  awk -v d="$DATA" '$5 == d { found = 1 } END { exit !found }' /proc/self/mountinfo 2>/dev/null \
    || die "$DATA is not a mounted disk/volume, so every restart would erase client data. Attach a persistent disk at $DATA (or set ARCO_REQUIRE_PERSISTENT_DISK=0 for a throwaway test)."
fi
[[ -d "$DATA" && ! -L "$DATA" ]] || die "$DATA must be a directory"

# Lock files are created once and never replaced (restore and wipe keep them): same inode for all.
for f in .arco-server.lock .arco-ops.lock; do
  [[ -L "$DATA/$f" ]] && die "$DATA/$f is a symlink"
  : >> "$DATA/$f"
done

as_app() {
  if [[ "$(id -u)" == "0" ]]; then
    exec setpriv --reuid="$APP_USER" --regid="$APP_USER" --init-groups -- env HOME=/home/arco PATH="$APP_PATH" "$@"
  fi
  exec env PATH="$APP_PATH" "$@"
}
fix_owner() {   # a fresh Render disk or host bind mount may be root-owned; only touch what is not ours
  [[ "$(id -u)" == "0" ]] && find "$DATA" -xdev \( ! -user "$APP_USER" -o ! -group "$APP_USER" \) -exec chown -h "$APP_USER:$APP_USER" {} +
  return 0
}

is_server=0
[[ "${1:-}" == "python" && "${2:-}" == "-m" && "${3:-}" == "despatch.live" ]] && is_server=1

if [[ "$is_server" == "1" && "${ARCO_MAINTENANCE:-0}" == "1" ]]; then
  fix_owner
  echo "entrypoint: client=$client MAINTENANCE: the server is NOT running; port 10000 answers 503 to everything. Unset ARCO_MAINTENANCE and redeploy to bring the app back." >&2
  as_app python -I -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    server_version, sys_version = "arco", ""
    def reply(self):
        body = b"Arco is down for maintenance.\n"
        self.send_response(503)
        for k, v in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("Retry-After", "900")):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = reply
    def log_message(self, *args): pass
http.server.ThreadingHTTPServer(("0.0.0.0", 10000), H).serve_forever()'
fi

if [[ "$is_server" == "1" ]]; then
  exec 9<"$DATA/.arco-server.lock"
  flock -n 9 || die "another Arco server, restore or wipe is using $DATA; refusing to start a second writer"
  [[ -e "$DATA/.arco-wiped" ]] && die "$DATA was wiped at offboarding (.arco-wiped); attach a new disk"
  [[ -e "$DATA/.arco-restore-in-progress" ]] && die "a restore was interrupted (see $DATA/.arco-restore-in-progress); run it again first"
  [[ -e "$DATA/.arco-purge-in-progress" ]] && die "an interrupted purge must finish before startup"
  if [[ -f "$MARKER" ]]; then
    owner="$(sed -n 's/^client=//p' "$MARKER")"
    [[ "$owner" == "$client" ]] || die "this disk belongs to client '$owner', not '$client'. Refusing to start on another client's data."
  else
    # Only an empty disk is stamped: files without a marker are someone's data of unknown owner.
    other="$(find "$DATA" -mindepth 1 -maxdepth 1 ! -name 'lost+found' ! -name '.arco-*' ! -name backups -print -quit)"
    [[ -z "$other" ]] || die "$DATA has files (e.g. $other) but no .arco-pilot-data marker; refusing to adopt them for '$client'"
    printf 'client=%s\ncreated=%s\n' "$client" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$MARKER"
  fi
  mkdir -p "$DATA"/{live,sessions,video,thumbs,faces,voices,docs,backups}
  chmod 700 "$DATA/backups"
  [[ -n "${MISTRAL_API_KEY:-}" ]] || die "MISTRAL_API_KEY is not set"
  case "${DESPATCH_INDIVIDUAL_ACCESS:-0}" in
    1) ;;
    0) key="${DESPATCH_ACCESS_KEY:-}"
       (( ${#key} >= 24 )) || die "Shared access requires a DESPATCH_ACCESS_KEY of at least 24 characters" ;;
    *) die "DESPATCH_INDIVIDUAL_ACCESS must be 0 or 1" ;;
  esac
  # Optional: the public demo sitting, for a sales pilot. Off for client data deployments.
  if [[ "${ARCO_SEED_DEMO:-0}" == "1" ]] && ! grep -q '^purge_epoch=' "$MARKER"; then
    cp -n /app/deploy/render/sessions/*.json "$DATA/sessions/" 2>/dev/null || true
    find /app/deploy/render/media -type f ! -name .gitkeep -exec cp -n {} "$DATA/video/" \;
  fi
  echo "entrypoint: client=$client data=$DATA verify_mode=${DESPATCH_VERIFY_MODE:-auto} checks/sitting=${DESPATCH_MAX_CHECKS_PER_SESSION:-0} searches/claim=${DESPATCH_MAX_SEARCHES_PER_CLAIM:-2} corpus_first=${DESPATCH_VERIFY_CORPUS_FIRST:-1} deep_fallback=${DESPATCH_DEEP_FALLBACK:-1} source_cache_mb=${DESPATCH_SOURCE_CACHE_MB:-24}" >&2
fi

fix_owner
as_app "$@"
