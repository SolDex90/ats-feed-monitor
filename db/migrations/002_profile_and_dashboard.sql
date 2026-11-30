-- 002: editable profile, dashboard fields, AI analysis (idempotent)
set client_min_messages = warning;

-- Profile: structured + versioned (career.resume keeps the plain-text rendering)
alter table career.resume add column if not exists version int;
alter table career.resume add column if not exists profile jsonb;
create table if not exists career.profile_history (
  version int primary key, profile jsonb not null, updated_at timestamptz not null default now());

-- Company overview (sourced, never invented)
alter table career.companies add column if not exists overview text;
alter table career.companies add column if not exists overview_source text;
alter table career.companies add column if not exists overview_as_of date;

-- Confirmed pay components exactly as the posting states them (estimates stay in comp_ote_est_*)
alter table career.jobs add column if not exists base_min numeric;
alter table career.jobs add column if not exists base_max numeric;
alter table career.jobs add column if not exists ote_min numeric;
alter table career.jobs add column if not exists ote_max numeric;
alter table career.jobs add column if not exists commission_text text;
alter table career.jobs add column if not exists travel_text text;

-- AI analysis per job: one row per scorer, latest wins
create table if not exists career.job_analysis (
  job_id bigint not null references career.jobs(id),
  scorer text not null,                         -- 'claude_plan', 'haiku_api'
  match_score int not null check (match_score between 0 and 100),
  fit_summary text,                             -- why the owner is a good fit
  responsibilities_summary text,                -- day-to-day, from the posting only
  qualifications_required jsonb,                -- ["..."] from the posting
  qualifications_preferred jsonb,
  gaps jsonb,                                   -- qualification gaps vs profile
  red_flags jsonb,                              -- e.g. hidden location limits, heavy travel, outside sales
  unknowns jsonb,                               -- facts the posting does not state
  estimates jsonb,                              -- [{field, value, basis}] clearly marked estimates
  profile_version int not null,
  settings_version int not null,
  analyzed_at timestamptz not null default now(),
  primary key (job_id, scorer));
alter table career.job_analysis enable row level security;
alter table career.profile_history enable row level security;

-- One row per job with every dashboard field; NULL means "not stated" (never filled with guesses)
create or replace view career.job_dashboard as
select j.id as job_id, c.name as company, j.title,
       j.base_min, j.base_max, j.commission_text, j.ote_min, j.ote_max,
       j.comp_ote_est_min, j.comp_ote_est_max, j.comp_is_estimate,
       j.location_raw, j.city, j.state, j.remote_type, j.distance_mi,
       d.text as description, a.responsibilities_summary,
       a.qualifications_required, a.qualifications_preferred,
       coalesce(j.travel_text, case when j.travel_pct is not null then j.travel_pct || '%' end) as travel,
       a.match_score, a.fit_summary, a.gaps, a.red_flags, a.unknowns, a.estimates,
       j.posted_at, j.posted_raw, j.first_seen_at,
       c.overview as company_overview, c.overview_source,
       ci.financials, ci.restructuring, ci.warn, ci.momentum,
       ci.summary as company_health_summary, ci.sources as company_sources,
       j.apply_url, j.status, j.rule_score, j.is_candidate
from career.jobs j
join career.companies c on c.id = j.company_id
left join career.job_descriptions d on d.job_id = j.id
left join lateral (select * from career.job_analysis x where x.job_id = j.id order by analyzed_at desc limit 1) a on true
left join lateral (select * from career.company_intel y where y.company_id = j.company_id order by as_of desc limit 1) ci on true;

insert into career.schema_migrations (version, name) values (2, '002_profile_and_dashboard')
  on conflict (version) do nothing;
