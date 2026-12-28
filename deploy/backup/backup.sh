#!/usr/bin/env bash
# One dump of the platform's database: written under a temporary name, read back in full,
# and given its name only then. A dump that has its name is complete. Older ones are
# deleted only after a new one is.
set -euo pipefail
umask 077
export LC_ALL=C

dir=${BACKUP_DIR:-/backups}
keep_newest=${KEEP_NEWEST:-14}
keep_months=${KEEP_MONTHS:-6}
here=$(cd "$(dirname "$0")" && pwd)

name=engineering_control-$(date -u +%Y%m%dT%H%M%SZ).dump
partial=$dir/.$name.partial
# What a run that was killed left behind.
find "$dir" -maxdepth 1 -name '.engineering_control-*.partial*' -delete
trap 'rm -f "$partial" "$partial.rows"' EXIT

for attempt in $(seq 1 "${CONNECT_ATTEMPTS:-24}"); do
  psql --no-psqlrc --no-password --quiet --command 'select 1' > /dev/null && break
  [ "$attempt" -lt "${CONNECT_ATTEMPTS:-24}" ] || { echo "the database does not answer"; exit 1; }
  sleep 5
done

echo "dumping to $name"
pg_dump --no-password --format=custom --file="$partial"

echo "reading it back"
pg_restore --file=- "$partial" | awk -f "$here/count-rows.awk" | sort > "$partial.rows"
tables=$(wc -l < "$partial.rows")
expected=$(psql --no-psqlrc --no-password --tuples-only --no-align --command \
  "select count(*) from pg_tables where schemaname = 'public'")
if [ "$tables" -eq 0 ] || [ "$tables" -ne "$expected" ]; then
  echo "the dump holds $tables tables, the database $expected"
  exit 1
fi

sum=$(sha256sum "$partial" | cut -d' ' -f1)
echo "$sum  $name" > "$dir/$name.sha256"
mv "$partial.rows" "$dir/$name.rows"
sync "$partial"
mv "$partial" "$dir/$name"
echo "kept $name: $tables tables, $(awk -F'|' '{ n += $2 } END { print n }' "$dir/$name.rows") rows," \
  "$(stat -c %s "$dir/$name") bytes"

# Keep the newest ones, and the first one of each of the last months.
mapfile -t dumps < <(find "$dir" -maxdepth 1 -name 'engineering_control-????????T??????Z.dump' \
  -printf '%f\n' | sort)
declare -A keep=() first=()
for dump in "${dumps[@]: -$((keep_newest < ${#dumps[@]} ? keep_newest : ${#dumps[@]}))}"; do
  keep[$dump]=1
done
for dump in "${dumps[@]}"; do
  month=${dump:20:6}
  [ -n "${first[$month]:-}" ] || first[$month]=$dump
done
while read -r month; do
  keep[${first[$month]}]=1
done < <(printf '%s\n' "${!first[@]}" | sort -r | head -n "$keep_months")
for dump in "${dumps[@]}"; do
  if [ -z "${keep[$dump]:-}" ]; then
    rm -f "$dir/$dump" "$dir/$dump.rows" "$dir/$dump.sha256"
    echo "deleted $dump"
  fi
done
echo "${#keep[@]} dumps kept"
