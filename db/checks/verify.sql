-- Read-only verification. Prints counts only, never data.
\echo '--- server'
select split_part(version(), ' ', 2) as postgres_version, current_database() as db;
\echo '--- schemas (non-system)'
select nspname from pg_namespace where nspname not like 'pg\_%' and nspname <> 'information_schema' order by 1;
\echo '--- career objects'
select (select count(*) from pg_tables where schemaname='career') as tables,
       (select count(*) from pg_tables where schemaname='career' and rowsecurity) as tables_with_rls,
       (select count(*) from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typtype='e') as enum_types,
       (select count(*) from pg_indexes where schemaname='career') as indexes,
       (select count(*) from career.schema_migrations) as migrations_recorded;
\echo '--- tables in other schemas (should be none we created)'
select schemaname, count(*) from pg_tables where schemaname not in ('career','pg_catalog','information_schema') group by 1;
\echo '--- database size MB'
select round(pg_database_size(current_database())/1048576.0, 1) as db_size_mb;
