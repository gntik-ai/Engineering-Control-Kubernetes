#!/usr/bin/env bash
# Proves that the newest dump can be restored: into an empty PostgreSQL that lives in this
# pod and is thrown away with it. It reaches no network, and the dumps are read-only here.
set -euo pipefail
umask 077
export LC_ALL=C

dir=${BACKUP_DIR:-/backups}
work=${WORK_DIR:-/work}
max_age_hours=${MAX_AGE_HOURS:-36}
here=$(cd "$(dirname "$0")" && pwd)
binaries=(/usr/lib/postgresql/*/bin)
PATH=${binaries[0]}:$PATH

newest=$(find "$dir" -maxdepth 1 -name 'engineering_control-????????T??????Z.dump' -printf '%f\n' |
  sort | tail -n 1)
[ -n "$newest" ] || { echo "there is no dump"; exit 1; }
stamp=${newest:20:15}
taken=$(date -u -d "${stamp:0:8} ${stamp:9:2}:${stamp:11:2}:${stamp:13:2}" +%s)
age=$((($(date -u +%s) - taken) / 3600))
echo "newest dump: $newest, $age hours old"
[ "$age" -le "$max_age_hours" ] || { echo "it is older than $max_age_hours hours"; exit 1; }
(cd "$dir" && sha256sum --check --quiet "$newest.sha256")

data=$work/data
initdb --pgdata="$data" --username=postgres --auth=trust --encoding=UTF8 --locale=C.UTF-8 \
  > "$work/initdb.log"
stop() { pg_ctl --pgdata="$data" --mode=immediate --silent stop || true; }
trap stop EXIT
# No listener: only this pod's own socket. Nothing here has to survive a power cut.
pg_ctl --pgdata="$data" --log="$work/server.log" --silent --wait --options \
  "-c listen_addresses='' -c unix_socket_directories=$work -c fsync=off -c max_wal_size=4GB" start
export PGHOST=$work PGUSER=postgres
psql --no-psqlrc --quiet --set ON_ERROR_STOP=1 --dbname postgres \
  --command 'create role engineering_control' \
  --command 'create database restored owner engineering_control'

started=$(date +%s)
pg_restore --exit-on-error --jobs=2 --dbname=restored "$dir/$newest"
echo "restored in $(($(date +%s) - started)) s"

psql --no-psqlrc --quiet --tuples-only --no-align --set ON_ERROR_STOP=1 --dbname restored \
  < "$here/count-rows.sql" | sort > "$work/restored.rows"
if ! diff "$dir/$newest.rows" "$work/restored.rows"; then
  echo "the restored database does not have the rows of the dump"
  exit 1
fi
psql --no-psqlrc --quiet --tuples-only --no-align --set ON_ERROR_STOP=1 --dbname restored --command \
  "select 'migration ' || version_num from alembic_version"
echo "restore test passed: $(wc -l < "$work/restored.rows") tables," \
  "$(awk -F'|' '{ n += $2 } END { print n }' "$work/restored.rows") rows"
