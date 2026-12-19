-- Milestone 2: companies and their coverage, conditional reads, the 6-hour floor.
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here).

-- One row per company in the owner's list, including companies whose boards
-- are on systems with no adapter.
create table job_ledger.companies (
    company_id bigint generated always as identity primary key,
    -- The owner's name for the company, exactly as the company list writes it.
    name       text not null unique,
    created_at timestamptz not null default now()
);

alter table job_ledger.companies enable row level security;

insert into job_ledger.companies (name)
select distinct company_name from job_ledger.boards;

alter table job_ledger.boards
    add column company_id   bigint references job_ledger.companies,
    -- The ETag of the first response of the latest complete read, sent back
    -- next time so that an unchanged board costs an empty HTTP 304.
    add column etag         text,
    -- How many postings that response held, where a system needs it to
    -- prove a read complete (Lever).
    add column etag_items   integer check (etag_items >= 0),
    -- The adapters' read version when it was stored: an ETag from an older
    -- way of reading is never sent back.
    add column etag_version text,
    add constraint boards_etag_check check ((etag is null) = (etag_version is null));

update job_ledger.boards b
set company_id = c.company_id
from job_ledger.companies c
where c.name = b.company_name;

alter table job_ledger.boards alter column company_id set not null;

alter table job_ledger.board_fetches
    -- The company the board belonged to at the time of this run.
    add column company_id   bigint references job_ledger.companies,
    -- True when the server said the board had not changed (HTTP 304).
    add column not_modified boolean not null default false;

update job_ledger.board_fetches f
set company_id = b.company_id
from job_ledger.boards b
where b.board_id = f.board_id;

alter table job_ledger.board_fetches alter column company_id set not null;

-- 'recent': not requested, because a run requested the board less than
-- 6 hours earlier. Its postings stand as that run left them.
alter table job_ledger.board_fetches drop constraint board_fetches_outcome_check;
alter table job_ledger.board_fetches add constraint board_fetches_outcome_check
    check (outcome in ('ok', 'ok_empty', 'recent', 'not_found', 'error', 'skipped', 'unsupported'));
alter table job_ledger.board_fetches add constraint board_fetches_not_modified_check
    check (not not_modified or outcome in ('ok', 'ok_empty'));

-- For the floor: when was a board last sent a request?
create index board_fetches_board_requested_idx on job_ledger.board_fetches (board_id, fetched_at)
    where requests_sent > 0;
create index board_fetches_company_idx on job_ledger.board_fetches (run_id, company_id);

-- The totals view gains the new outcome and the 304 count. A column cannot
-- be added in the middle of a view, so it is made again.
drop view job_ledger.run_totals;

create view job_ledger.run_totals
    with (security_invoker = true)
as
select
    r.run_id,
    r.started_at,
    r.finished_at,
    r.status,
    r.triggered_by,
    r.requests_sent,
    r.boards_listed,
    count(f.board_id)                                                as boards_recorded,
    count(*) filter (where f.outcome in ('ok', 'ok_empty'))          as boards_checked,
    count(*) filter (where f.not_modified)                           as boards_not_modified,
    count(*) filter (where f.outcome = 'recent')                     as boards_recent,
    count(*) filter (where f.outcome in ('not_found', 'error'))      as boards_failed,
    count(*) filter (where f.outcome = 'skipped')                    as boards_skipped,
    count(*) filter (where f.outcome = 'unsupported')                as boards_not_covered,
    coalesce(sum(f.postings_seen), 0)                                as postings_seen,
    coalesce(sum(f.postings_new), 0)                                 as postings_new,
    coalesce(sum(f.postings_backlog), 0)                             as postings_backlog,
    coalesce(sum(f.postings_changed), 0)                             as postings_changed,
    coalesce(sum(f.postings_closed), 0)                              as postings_closed,
    coalesce(sum(f.postings_reopened), 0)                            as postings_reopened
from job_ledger.runs r
left join job_ledger.board_fetches f on f.run_id = r.run_id
group by r.run_id;

-- One coverage state per company per run, from its boards' outcomes:
--   covered      every board read this run, or recently enough (the floor)
--   partial      some boards read, others failed, skipped or not covered
--   not_read     boards on supported systems, none of them read
--   not_covered  every board is on a system that is not read yet
-- discovery.company_coverage applies the same rules to a report.
create view job_ledger.company_coverage
    with (security_invoker = true)
as
select
    f.run_id,
    f.company_id,
    c.name                                                                   as company_name,
    count(*)                                                                 as boards_listed,
    count(*) filter (where f.outcome in ('ok', 'ok_empty'))                  as boards_checked,
    count(*) filter (where f.outcome = 'recent')                             as boards_recent,
    count(*) filter (where f.outcome in ('not_found', 'error'))              as boards_failed,
    count(*) filter (where f.outcome = 'skipped')                            as boards_skipped,
    count(*) filter (where f.outcome = 'unsupported')                        as boards_not_covered,
    case
        when count(*) filter (where f.outcome = 'unsupported') = count(*) then 'not_covered'
        when count(*) filter (where f.outcome in ('ok', 'ok_empty', 'recent')) = count(*)
            then 'covered'
        when count(*) filter (where f.outcome in ('ok', 'ok_empty', 'recent')) > 0 then 'partial'
        else 'not_read'
    end                                                                      as coverage
from job_ledger.board_fetches f
join job_ledger.companies c on c.company_id = f.company_id
group by f.run_id, f.company_id, c.name;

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
