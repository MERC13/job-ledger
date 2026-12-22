-- Milestone 5, part 2: the boards the public list reveals join the daily sweep
-- (SPEC.md, section 6.2, A5, A117 to A121).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing. No new table.

alter table job_ledger.boards
    -- When the public list revealed the board; null for a board that the
    -- owner's list named first. Kept when the owner lists the board later:
    -- it says from when the board counts as a way of finding postings that
    -- does not depend on the public list.
    add column revealed_at timestamptz,
    -- Which postings of the board are stored: null means all of them, as for
    -- the owner's list. For a revealed board, the fingerprint of the free
    -- rules and the preferences that chose them at its latest complete read.
    add column stored_by   text,
    -- 'list' is the owner's company list, 'public_list' the list it is
    -- checked against. A board on both is the owner's.
    add constraint boards_origin_check check (origin in ('list', 'public_list')),
    add constraint boards_revealed_check check (origin = 'list' or revealed_at is not null);

alter table job_ledger.runs
    -- Revealed boards the run set out to read, beside boards_listed, which
    -- stays the length of the owner's list.
    add column boards_revealed integer not null default 0 check (boards_revealed >= 0);

alter table job_ledger.board_fetches
    -- Read because the public list revealed it, not because the owner lists it.
    add column revealed            boolean not null default false,
    -- Postings the read held that were not stored, because the free rules
    -- reject them. Null when the board was not read in full.
    add column postings_not_stored integer check (postings_not_stored >= 0),
    add constraint board_fetches_not_stored_check
        check (postings_not_stored is null or (revealed and outcome in ('ok', 'ok_empty')));

-- A run's totals stay those of the owner's list, so that a board nobody
-- listed never makes the list look better covered.
create or replace view job_ledger.run_totals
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
left join job_ledger.board_fetches f on f.run_id = r.run_id and not f.revealed
group by r.run_id;

-- The same totals for the revealed boards. "Seen" counts the postings that
-- are stored; the rest of what the boards held is "not stored".
create view job_ledger.revealed_totals
    with (security_invoker = true)
as
select
    r.run_id,
    r.boards_revealed,
    count(f.board_id)                                                as boards_recorded,
    count(*) filter (where f.outcome in ('ok', 'ok_empty'))          as boards_checked,
    count(*) filter (where f.not_modified)                           as boards_not_modified,
    count(*) filter (where f.outcome = 'recent')                     as boards_recent,
    count(*) filter (where f.outcome in ('not_found', 'error'))      as boards_failed,
    count(*) filter (where f.outcome = 'skipped')                    as boards_skipped,
    coalesce(sum(f.postings_seen), 0)                                as postings_seen,
    coalesce(sum(f.postings_new), 0)                                 as postings_new,
    coalesce(sum(f.postings_backlog), 0)                             as postings_backlog,
    coalesce(sum(f.postings_changed), 0)                             as postings_changed,
    coalesce(sum(f.postings_closed), 0)                              as postings_closed,
    coalesce(sum(f.postings_reopened), 0)                            as postings_reopened,
    coalesce(sum(f.postings_not_stored), 0)                          as postings_not_stored
from job_ledger.runs r
left join job_ledger.board_fetches f on f.run_id = r.run_id and f.revealed
group by r.run_id;

-- Coverage too is about the companies the owner listed.
create or replace view job_ledger.company_coverage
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
where not f.revealed
group by f.run_id, f.company_id, c.name;

-- The dashboard's role reads the new view; the owner's tool does not need it.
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
