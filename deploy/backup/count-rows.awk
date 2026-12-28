# Reads a dump as text (pg_restore --file=-) and prints "table|rows" for every table.
/^COPY public\./ { name = $2; sub(/^public\./, "", name); gsub(/"/, "", name); inside = 1; rows = 0; next }
inside && /^\\\.$/ { print name "|" rows; inside = 0; next }
inside { rows++ }
