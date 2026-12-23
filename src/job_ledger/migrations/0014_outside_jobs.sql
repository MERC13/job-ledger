-- Jobs the owner applied to or saved elsewhere, and their stages (SPEC.md,
-- A130 to A133). Most of the owner's applications start in Simplify, at
-- employers whose job boards this tool cannot read.
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Both tables are append-only: a
-- new stage is a new row, and the latest row per job is its current stage.

-- One row per job in the owner's own lists. source_key names it there, so the
-- same list can be read again without storing a job twice. When the tool holds
-- the same job, posting_id names it, and its stages are in owner_status.
create table job_ledger.outside_jobs (
    outside_job_id bigint generated always as identity primary key,
    source         text not null check (source in ('simplify', 'spreadsheet')),
    source_key     text not null check (char_length(source_key) between 1 and 600),
    company        text not null check (char_length(company) between 1 and 200
                       and company !~ '[\n\r]'),
    title          text not null check (char_length(title) between 1 and 300
                       and title !~ '[\n\r]'),
    location       text check (char_length(location) between 1 and 400 and location !~ '[\n\r]'),
    url            text check (char_length(url) <= 2000 and url ~ '^https?://'),
    -- The owner's own words for the stage, when the menu has none that say it.
    note           text check (char_length(note) between 1 and 199 and note !~ '[\n\r]'),
    posting_id     text references job_ledger.postings,
    added_at       timestamptz not null default now(),
    unique (source, source_key)
);

create index outside_jobs_posting_idx on job_ledger.outside_jobs (posting_id);

create table job_ledger.outside_status (
    outside_status_id bigint generated always as identity primary key,
    outside_job_id    bigint not null references job_ledger.outside_jobs,
    -- As owner_status, but for 'shortlisted': no prep packet is made for these.
    status            text not null check (status in (
                          'interested', 'applied', 'oa_todo', 'oa_done', 'interview_upcoming',
                          'interview_1_done', 'interview_2_done', 'interview_3_done',
                          'offer_waiting', 'offer_given', 'offer_accepted', 'offer_declined',
                          'rejected', 'withdrawn', 'dismissed', 'cleared')),
    -- Null when the owner's list does not say the day.
    applied_on        date,
    recorded_at       timestamptz not null default now(),
    check (applied_on is null or status = 'applied')
);

create index outside_status_job_idx
    on job_ledger.outside_status (outside_job_id, outside_status_id);

create trigger outside_jobs_append_only
    before update or delete on job_ledger.outside_jobs
    for each row execute function job_ledger.reject_change();
create trigger outside_jobs_no_truncate
    before truncate on job_ledger.outside_jobs
    for each statement execute function job_ledger.reject_change();
create trigger outside_status_append_only
    before update or delete on job_ledger.outside_status
    for each row execute function job_ledger.reject_change();
create trigger outside_status_no_truncate
    before truncate on job_ledger.outside_status
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.outside_jobs enable row level security;
alter table job_ledger.outside_status enable row level security;

create view job_ledger.current_outside_status
    with (security_invoker = true)
as
select distinct on (s.outside_job_id) s.*
from job_ledger.outside_status s
order by s.outside_job_id, s.outside_status_id desc;

-- A posting may be marked applied without a day too: the owner's lists do not
-- always say one, and none is made up.
alter table job_ledger.owner_status
    drop constraint owner_status_check,
    add constraint owner_status_applied_on_only_applied
        check (applied_on is null or status = 'applied');

-- The two roles of 0006. The dashboard may now also add jobs from elsewhere
-- and their stages, and nothing else.
create or replace function job_ledger.grant_app_roles() returns void
    language plpgsql
    set search_path = ''
as $$
declare
    app_role text;
begin
    foreach app_role in array array['job_ledger_dashboard', 'job_ledger_owner'] loop
        if not exists (select 1 from pg_catalog.pg_roles r where r.rolname = app_role) then
            execute format('create role %I nologin noinherit bypassrls', app_role);
        elsif exists (
            select 1 from pg_catalog.pg_roles r
            where r.rolname = app_role
                and (r.rolsuper or r.rolcreaterole or r.rolcreatedb or r.rolreplication
                    or exists (select 1 from pg_catalog.pg_auth_members m where m.member = r.oid))
        ) then
            raise exception 'job_ledger: the role % already exists with rights beyond reading', app_role;
        end if;
        execute format('alter role %I noinherit bypassrls', app_role);
        execute format('alter role %I set statement_timeout = %L', app_role, '20s');
        -- A session left inside an open transaction would hold its locks and
        -- stall a later migration or the daily run's text removal (A72).
        execute format('alter role %I set idle_in_transaction_session_timeout = %L', app_role, '60s');
    end loop;
    -- The dashboard reads, and adds stages and jobs from elsewhere (A123,
    -- A130). Its sessions start read-only, so only a transaction that asks to
    -- write can add one, and a grant given by mistake still writes nothing by
    -- accident.
    alter role job_ledger_dashboard set default_transaction_read_only = on;

    grant usage on schema job_ledger to job_ledger_dashboard, job_ledger_owner;
    -- Every table and view, and nothing else.
    grant select on all tables in schema job_ledger to job_ledger_dashboard;
    -- What the owner's tool reads, and the columns it writes.
    grant select on job_ledger.schema_migrations, job_ledger.boards, job_ledger.postings,
        job_ledger.open_postings, job_ledger.decisions, job_ledger.current_decisions,
        job_ledger.owner_status, job_ledger.current_owner_status,
        job_ledger.owner_sources, job_ledger.prep_packets, job_ledger.sources, job_ledger.claims,
        job_ledger.application_requests, job_ledger.application_packets,
        job_ledger.application_questions, job_ledger.application_approvals,
        job_ledger.label_sets, job_ledger.label_items, job_ledger.labels
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_dashboard;
    grant insert (source, source_key, company, title, location, url, note, posting_id)
        on job_ledger.outside_jobs to job_ledger_dashboard;
    grant insert (outside_job_id, status, applied_on) on job_ledger.outside_status
        to job_ledger_dashboard;
    grant insert (posting_id, url) on job_ledger.owner_sources to job_ledger_owner;
    grant insert (posting_id, questions) on job_ledger.application_requests to job_ledger_owner;
    grant insert (application_id, sha256) on job_ledger.application_approvals to job_ledger_owner;
    grant insert (matcher_version, matches, model_rejects, rule_rejects, not_decided)
        on job_ledger.label_sets to job_ledger_owner;
    grant insert (label_set_id, position, posting_id, decision_id, stratum, shown)
        on job_ledger.label_items to job_ledger_owner;
    grant insert (label_item_id, is_match, unsure, rubric_fp) on job_ledger.labels
        to job_ledger_owner;
end
$$;

select job_ledger.grant_app_roles();

-- As in 0001: Supabase's API roles get nothing, whatever default privileges
-- a project has. The roles do not exist on a plain PostgreSQL server.
do $$
declare
    api_role text;
begin
    foreach api_role in array array['anon', 'authenticated', 'service_role'] loop
        if exists (select 1 from pg_roles where rolname = api_role) then
            execute format('revoke all on schema job_ledger from %I', api_role);
            execute format('revoke all on all tables in schema job_ledger from %I', api_role);
            execute format('revoke all on all sequences in schema job_ledger from %I', api_role);
            execute format('revoke all on all functions in schema job_ledger from %I', api_role);
        end if;
    end loop;
end
$$;
