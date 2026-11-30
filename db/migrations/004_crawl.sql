-- 004: daily collection bookkeeping (idempotent)
set client_min_messages = warning;
create index if not exists jobs_board_status_idx on career.jobs (board_id, status);
create index if not exists jobs_company_status_idx on career.jobs (company_id, status);
create index if not exists jobs_fingerprint_idx on career.jobs (fingerprint);
create index if not exists job_events_job_idx on career.job_events (job_id);
alter table career.crawl_runs add column if not exists boards_suspicious int;
alter table career.crawl_runs add column if not exists open_jobs_total int;
alter table career.crawl_runs add column if not exists duration_s int;
insert into career.schema_migrations (version, name) values (4, '004_crawl') on conflict (version) do nothing;
