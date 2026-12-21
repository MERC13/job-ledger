-- Milestone 4 part 1: what the owner does with a posting, kept apart from the
-- agent's decision, and two database roles of the project's own, one for the
-- dashboard and one for the owner's command-line tool (SPEC.md, A28 and A68
-- to A74).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). The two roles read past
-- row-level security through BYPASSRLS on the role itself, and reach only
-- what grant_app_roles() grants them. A dump restored with --no-privileges
-- keeps none of those grants and names neither role, so it restores into a
-- database without the roles; the owner then runs grant_app_roles() there.

-- One row per owner action; the latest row per posting is its current status
-- (A69). Append-only: "unmark" adds a 'cleared' row. recorded_at is the
-- database's clock, which the owner role may not set.
create table job_ledger.owner_status (
    owner_status_id bigint generated always as identity primary key,
    posting_id      text not null references job_ledger.postings,
    status          text not null
                    check (status in ('shortlisted', 'applied', 'dismissed', 'cleared')),
    -- The day the owner applied, by the laptop's calendar (A70).
    applied_on      date,
    -- Why the owner dismissed it: one line under 200 characters (A70).
    reason          text check (char_length(reason) between 1 and 199 and reason !~ '[\n\r]'),
    recorded_at     timestamptz not null default now(),
    check ((status = 'applied') = (applied_on is not null)),
    check ((status = 'dismissed') = (reason is not null))
);

create index owner_status_posting_idx on job_ledger.owner_status (posting_id, owner_status_id);

create trigger owner_status_append_only
    before update or delete on job_ledger.owner_status
    for each row execute function job_ledger.reject_change();
create trigger owner_status_no_truncate
    before truncate on job_ledger.owner_status
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.owner_status enable row level security;

create view job_ledger.current_owner_status
    with (security_invoker = true)
as
select distinct on (s.posting_id) s.*
from job_ledger.owner_status s
order by s.posting_id, s.owner_status_id desc;

-- Shortlisted and applied postings keep their text at any age (A62, A71).
-- Dismissing or unmarking one releases it at once. The view keeps its one
-- column, posting_id text, which the removal and its trigger read.
create or replace view job_ledger.text_holds
    with (security_invoker = true)
as
select s.posting_id
from job_ledger.current_owner_status s
where s.status in ('shortlisted', 'applied');

-- The two roles of A72 and everything they may do. Each is made without
-- LOGIN; the owner gives it a password and LOGIN later (A73). Roles belong
-- to the whole server, so an existing one is kept, with its LOGIN and
-- password, unless it holds a right beyond these or belongs to another role,
-- whose rights SET ROLE would reach. A migration that adds tables redefines
-- this function and runs it again; after a restore, which keeps no grant, the
-- owner runs `select job_ledger.grant_app_roles();` (NEXT_STEPS.md, item 3).
create function job_ledger.grant_app_roles() returns void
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
    -- The dashboard only reads. Its sessions start read-only as well, so a
    -- grant given by mistake still writes nothing.
    alter role job_ledger_dashboard set default_transaction_read_only = on;

    grant usage on schema job_ledger to job_ledger_dashboard, job_ledger_owner;
    -- Every table and view, and nothing else.
    grant select on all tables in schema job_ledger to job_ledger_dashboard;
    -- What the owner's tool reads, and the four columns it writes.
    grant select on job_ledger.schema_migrations, job_ledger.boards, job_ledger.postings,
        job_ledger.open_postings, job_ledger.decisions, job_ledger.current_decisions,
        job_ledger.owner_status, job_ledger.current_owner_status
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
end
$$;

revoke all on function job_ledger.grant_app_roles() from public;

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
