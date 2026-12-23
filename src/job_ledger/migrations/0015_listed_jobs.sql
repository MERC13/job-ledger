-- The public list's jobs for the owner to read on the site, and jobs the owner
-- adds by hand (SPEC.md, A134 to A137), so that neither the list's own page
-- nor a spreadsheet has to be kept open beside the site.
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing. Only the daily run
-- writes listed_jobs.

-- One row per entry of the public list that suits the preferences, on any
-- system, updated by every run that finds it listed. The entries of the newest
-- run that read the list are the ones listed now. second_source_entries keeps
-- what the miss rate needs; an entry on a system that is read is in both.
create table job_ledger.listed_jobs (
    -- The list's own ID, which Simplify's tracker uses for the same job.
    entry_id           text primary key check (char_length(entry_id) between 1 and 300),
    url                text not null check (url ~* '^https?://'),
    company_name       text not null,
    title              text not null,
    locations          jsonb not null check (jsonb_typeof(locations) = 'array'),
    -- The list's own section for the job.
    kind               text not null check (kind in (
                           'software', 'data', 'quant', 'hardware', 'product', 'other')),
    preferred_location boolean not null,
    -- The list's own date.
    posted_at          timestamptz,
    first_listed_at    timestamptz not null,
    last_listed_at     timestamptz not null,
    last_run_id        bigint not null references job_ledger.runs,
    check (last_listed_at >= first_listed_at)
);

create index listed_jobs_run_idx on job_ledger.listed_jobs (last_run_id, kind);

alter table job_ledger.listed_jobs enable row level security;

-- 'added': typed in on the site by the owner.
alter table job_ledger.outside_jobs
    drop constraint outside_jobs_source_check,
    add constraint outside_jobs_source_check
        check (source in ('simplify', 'spreadsheet', 'added'));

-- The dashboard's role reads the new table; nobody's right to write changes.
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
