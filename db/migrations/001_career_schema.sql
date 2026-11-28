-- 001: career schema (idempotent: safe to run any number of times)
set client_min_messages = warning;
create schema if not exists career;

do $$ begin
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='size_band') then
    create type career.size_band as enum ('large','mid','small','micro','private','unknown'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='co_status') then
    create type career.co_status as enum ('active','paused','review','rejected'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='board_status') then
    create type career.board_status as enum ('ok','empty','broken','blocked','robots_disallow','unverified'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='remote_type') then
    create type career.remote_type as enum ('remote_us','remote_restricted','remote_non_us','hybrid','onsite','unknown'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='job_status') then
    create type career.job_status as enum ('open','closed'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='event_kind') then
    create type career.event_kind as enum ('new','changed','closed','reopened','reposted','link_dead'); end if;
  if not exists (select 1 from pg_type t join pg_namespace n on n.oid=t.typnamespace where n.nspname='career' and t.typname='app_stage') then
    create type career.app_stage as enum ('saved','applied','screening','interviewing','offer','closed_won','closed_lost','withdrawn'); end if;
end $$;

create table if not exists career.schema_migrations (
  version int primary key, name text not null, applied_at timestamptz not null default now());

create table if not exists career.settings (
  id int primary key default 1 check (id = 1),
  version int not null, value jsonb not null,
  updated_at timestamptz not null default now(), updated_by text not null);
create table if not exists career.settings_history (
  version int primary key, value jsonb not null, updated_at timestamptz not null, updated_by text not null);

create table if not exists career.resume (
  id int primary key default 1 check (id = 1),
  text text not null, summary jsonb, updated_at timestamptz not null default now());

create table if not exists career.companies (
  id bigserial primary key, name text not null, domain text unique,
  cik text, ticker text, exchange text, sic text,
  size_band career.size_band not null default 'unknown', public_float_usd numeric,
  industries text[] not null default '{}', hq_city text, hq_state text,
  status career.co_status not null default 'active', source text not null,
  added_at timestamptz not null default now(), notes text);

create table if not exists career.boards (
  id bigserial primary key, company_id bigint not null references career.companies(id),
  ats text not null, token text not null, region text,
  status career.board_status not null default 'unverified',
  robots_ok boolean, robots_checked_at timestamptz,
  last_crawled_at timestamptz, last_success_at timestamptz,
  last_http_status int, consecutive_failures int not null default 0,
  last_job_count int, discovered_via text, unique (ats, token));

create table if not exists career.jobs (
  id bigserial primary key,
  company_id bigint not null references career.companies(id),
  board_id bigint not null references career.boards(id),
  ats_job_id text not null, title text not null, title_norm text not null,
  role_family text, department text, location_raw text,
  city text, state text, country text, lat double precision, lon double precision,
  remote_type career.remote_type not null default 'unknown', distance_mi numeric,
  apply_url text not null, posting_url text,
  posted_at timestamptz, posted_raw text, valid_through timestamptz,
  first_seen_at timestamptz not null default now(), last_seen_at timestamptz not null default now(),
  closed_at timestamptz, close_reason text,
  status career.job_status not null default 'open', missed_runs smallint not null default 0,
  content_hash text not null, fingerprint text not null,
  repost_of bigint references career.jobs(id),
  comp_min numeric, comp_max numeric, comp_currency text, comp_period text,
  comp_type text, comp_source text,
  comp_ote_est_min numeric, comp_ote_est_max numeric, comp_is_estimate boolean default false,
  degree text, outside_sales boolean not null default false, travel_pct int,
  is_candidate boolean not null default false, rule_score int,
  unique (board_id, ats_job_id));
create index if not exists jobs_status_candidate_idx on career.jobs (status, is_candidate);
create index if not exists jobs_company_status_idx on career.jobs (company_id, status);
create index if not exists jobs_fingerprint_idx on career.jobs (fingerprint);
create index if not exists jobs_closed_at_idx on career.jobs (closed_at) where status = 'closed';

create table if not exists career.job_descriptions (
  job_id bigint primary key references career.jobs(id) on delete cascade,
  text text not null, fetched_at timestamptz not null default now());

create table if not exists career.job_events (
  id bigserial primary key, job_id bigint not null references career.jobs(id),
  at timestamptz not null default now(), kind career.event_kind not null, changes jsonb);
create index if not exists job_events_at_idx on career.job_events (at);

create table if not exists career.company_daily_stats (
  company_id bigint not null references career.companies(id), day date not null,
  open_jobs int not null, open_sales_jobs int not null,
  new_jobs int not null, closed_jobs int not null, open_candidates int not null,
  primary key (company_id, day));

create table if not exists career.scores (
  job_id bigint not null references career.jobs(id), scorer text not null,
  score numeric not null, reasons text, flags text[], settings_version int not null,
  scored_at timestamptz not null default now(), primary key (job_id, scorer));

create table if not exists career.crawl_runs (
  id bigserial primary key, kind text not null,
  started_at timestamptz not null default now(), finished_at timestamptz,
  boards_attempted int, boards_ok int, boards_failed int, boards_skipped_robots int,
  jobs_seen int, jobs_new int, jobs_changed int, jobs_closed int,
  db_size_mb numeric, notes text);
create table if not exists career.crawl_errors (
  id bigserial primary key, run_id bigint references career.crawl_runs(id),
  board_id bigint references career.boards(id), at timestamptz not null default now(),
  http_status int, error text);

create table if not exists career.company_intel (
  company_id bigint not null references career.companies(id), as_of date not null,
  financials jsonb, restructuring jsonb, warn jsonb, momentum jsonb, funding jsonb,
  summary text, sources jsonb, primary key (company_id, as_of));

create table if not exists career.people_hints (
  id bigserial primary key, company_id bigint not null references career.companies(id),
  job_id bigint references career.jobs(id), kind text not null,
  name text, title text, source_url text, linkedin_search_url text,
  created_at timestamptz not null default now());

create table if not exists career.applications (
  id bigserial primary key, job_id bigint references career.jobs(id),
  company_id bigint not null references career.companies(id),
  stage career.app_stage not null default 'saved', applied_at date, source text,
  next_step text, next_step_due date, contact_notes text, notes text,
  updated_at timestamptz not null default now());
create table if not exists career.application_events (
  id bigserial primary key, application_id bigint not null references career.applications(id),
  at timestamptz not null default now(), kind text not null, note text);

create table if not exists career.discovery_candidates (
  id bigserial primary key, domain text not null unique, name text,
  source text not null, evidence text, status text not null default 'pending',
  created_at timestamptz not null default now());

create table if not exists career.archive_manifest (
  id bigserial primary key, kind text not null, period text not null,
  path text not null, rows bigint not null, sha256 text not null,
  created_at timestamptz not null default now());

-- Row level security on every career table (no policies: only the owner connection is used)
do $$ declare r record; begin
  for r in select tablename from pg_tables where schemaname='career' loop
    execute format('alter table career.%I enable row level security', r.tablename);
  end loop;
end $$;
revoke all on schema career from public;

insert into career.schema_migrations (version, name) values (1, '001_career_schema')
  on conflict (version) do nothing;
