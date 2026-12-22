#!/usr/bin/env bash
# Start, stop or check an existing local Podman setup (separate from docker compose).
# It only drives containers that already exist: PREFIX-db, -redis, -web, -worker, -beat.
# Usage: scripts/local-podman.sh start|stop|status      (make start / stop / status)
# Settings: BDZ_PREFIX (container prefix), BDZ_URL (app address), BDZ_NOTE (text file shown after start)
set -euo pipefail

PREFIX="${BDZ_PREFIX:-backdeezup-dev}"
URL="${BDZ_URL:-http://127.0.0.1:8844}"
NOTE="${BDZ_NOTE:-$HOME/.local/share/backdeezup/open-from-windows.txt}"
# Jobs that change or delete mail or files. celery.backend_cleanup only tidies task results.
UNSAFE='cleanup_rules|protected_senders|trash|delete|purge|import_media'

die() { echo "STOPPED: $*" >&2; exit 1; }
running() { [ "$(podman inspect -f '{{.State.Running}}' "$PREFIX-$1" 2>/dev/null)" = true ]; }
sql() { podman exec "$PREFIX-db" psql -U backdeezup -d backdeezup -Atc "$1"; }
wait_for() { # LABEL SECONDS CMD...
  local label=$1 left=$2; shift 2
  until "$@" >/dev/null 2>&1; do
    left=$((left - 1)); [ "$left" -gt 0 ] || die "$label did not become ready"
    sleep 1
  done
}
up() { if running "$1"; then echo "  $1: already running"; else podman start "$PREFIX-$1" >/dev/null; echo "  $1: started"; fi; }
unsafe_jobs() { sql "select name from django_celery_beat_periodictask where enabled and task ~ '$UNSAFE'"; }
unsafe_queued() {
  local q
  for q in default celery; do podman exec "$PREFIX-redis" redis-cli lrange "$q" 0 -1; done | grep -oE "tasks\.[a-z_]*($UNSAFE)[a-z_]*" | sort -u || true
}
cleanup_paused() { podman inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$PREFIX-worker" | grep -qiE '^CLEANUP_PAUSED=(1|true|yes|on)$'; }

start() {
  local c bad
  for c in db redis web worker beat; do
    podman container exists "$PREFIX-$c" || die "container $PREFIX-$c does not exist; this command only starts an existing setup"
  done
  echo "Starting $PREFIX"
  up db;    wait_for "the database" 60 podman exec "$PREFIX-db" pg_isready -U backdeezup -d backdeezup
  up redis; wait_for "redis" 30 podman exec "$PREFIX-redis" redis-cli ping
  up web;   wait_for "the app at $URL" 90 curl -fsS -o /dev/null "$URL/"
  # The worker and scheduler start only when nothing that alters mail or files can run.
  cleanup_paused || die "CLEANUP_PAUSED is not on in $PREFIX-worker; worker and scheduler left as they were"
  bad=$(unsafe_jobs); [ -z "$bad" ] || die "these jobs can change or delete data and are turned on: ${bad//$'\n'/, }. Turn them off first; worker and scheduler left as they were"
  bad=$(unsafe_queued); [ -z "$bad" ] || die "the queue holds jobs that can change or delete data: ${bad//$'\n'/, }; worker and scheduler left as they were"
  up worker; up beat
  sleep 2; running worker && running beat || die "the worker or scheduler exited; see: podman logs $PREFIX-worker"
  echo; status
}

stop() { # scheduler first, then let the worker finish its current job
  local c
  for c in beat worker web redis db; do
    if running "$c"; then
      if [ "$c" = worker ]; then podman stop -t 300 "$PREFIX-$c" >/dev/null; else podman stop -t 30 "$PREFIX-$c" >/dev/null; fi
      echo "  $c: stopped"
    else echo "  $c: not running"; fi
  done
}

status() {
  local c bad rc=0
  for c in db redis web worker beat; do
    if running "$c"; then printf '  %-7s running\n' "$c"; else printf '  %-7s NOT RUNNING\n' "$c"; rc=1; fi
  done
  if curl -fsS -m 5 -o /dev/null "$URL/" 2>/dev/null; then echo "  app     $URL"; else echo "  app     not answering at $URL"; rc=1; fi
  if running db; then
    echo "  jobs on: $(sql "select coalesce(string_agg(name, ', ' order by name), 'none') from django_celery_beat_periodictask where enabled")"
    bad=$(unsafe_jobs); if [ -n "$bad" ]; then echo "  WARNING: can change or delete data: ${bad//$'\n'/, }"; rc=1; fi
    sql "select '  mail:    ' || count(*) filter (where raw_path <> '') || ' saved, ' || count(*) filter (where state = 'DISCOVERED') || ' waiting' from google_gmail_backup_gmailmessage"
    sql "select '  synced:  ' || coalesce(to_char(max(last_incremental_at), 'YYYY-MM-DD HH24:MI TZ'), 'never') from google_gmail_backup_gmailsyncstate"
  fi
  if podman container exists "$PREFIX-worker"; then
    if cleanup_paused; then echo "  cleanup: paused"; else echo "  WARNING: cleanup is NOT paused"; rc=1; fi
  fi
  if [ -f "$NOTE" ]; then echo; cat "$NOTE"; fi
  return $rc
}

case "${1:-}" in start) start ;; stop) stop ;; status) status ;; *) die "usage: $0 start|stop|status" ;; esac
