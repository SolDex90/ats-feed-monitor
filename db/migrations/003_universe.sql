-- 003: company universe + board resolver bookkeeping (idempotent)
set client_min_messages = warning;

alter table career.companies add column if not exists website text;
alter table career.companies add column if not exists filer_category text;
alter table career.companies add column if not exists sic_description text;
alter table career.companies add column if not exists resolve_status text;      -- 'resolved','unresolved','blocked','no_site'
alter table career.companies add column if not exists resolve_attempted_at timestamptz;
alter table career.companies add column if not exists resolve_notes text;
alter table career.companies add column if not exists must_include boolean not null default false;
create unique index if not exists companies_cik_uidx on career.companies (cik) where cik is not null;
create unique index if not exists companies_name_nodomain_uidx on career.companies (lower(name)) where domain is null and cik is null;

alter table career.boards add column if not exists board_name text;
alter table career.boards add column if not exists confidence text;              -- 'linked_from_site','name_match','token_match'
alter table career.boards add column if not exists verified_at timestamptz;
alter table career.boards add column if not exists careers_url text;

insert into career.schema_migrations (version, name) values (3, '003_universe')
  on conflict (version) do nothing;
