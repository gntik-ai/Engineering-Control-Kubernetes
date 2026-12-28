-- Prints "table|rows" for every table, counted one by one.
select format('select %L || ''|'' || count(*) from public.%I;', tablename, tablename)
from pg_tables where schemaname = 'public' order by tablename \gexec
