#!/usr/bin/env bash
# By hand only: replaces what the platform's database holds with one dump, all or nothing.
# Run in the pod of reader.yaml with the dump's name (deploy/README.md, "Restoring a backup").
set -euo pipefail
umask 077
export LC_ALL=C

dump=${1:?name the dump: a file of /backups}
dir=${BACKUP_DIR:-/backups}
sql=(psql --no-psqlrc --no-password --quiet --tuples-only --no-align --set ON_ERROR_STOP=1)

(cd "$dir" && sha256sum --check --quiet "$dump.sha256")
others=$("${sql[@]}" --command "select count(*) from pg_stat_activity
  where usename = current_user and pid <> pg_backend_pid()")
if [ "$others" -ne 0 ]; then
  echo "$others connections of the platform are open: stop its services first"
  exit 1
fi

# Written out first: a dump that cannot be read to its end must not reach the database.
{
  # Everything the platform owns, tables a newer version added included.
  echo "drop owned by current_user cascade;"
  pg_restore --file=- "$dir/$dump"
} > /tmp/restore.sql
echo "restoring $dump"
"${sql[@]}" --single-transaction --file=/tmp/restore.sql > /dev/null
rm -f /tmp/restore.sql

"${sql[@]}" << 'SQL' | sort > /tmp/restored.rows
select format('select %L || ''|'' || count(*) from public.%I;', tablename, tablename)
from pg_tables where schemaname = 'public' order by tablename \gexec
SQL
diff "$dir/$dump.rows" /tmp/restored.rows
echo "restored $dump: $(wc -l < /tmp/restored.rows) tables," \
  "$(awk -F'|' '{ n += $2 } END { print n }' /tmp/restored.rows) rows"
