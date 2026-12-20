-- Which boards the company list still holds (SPEC.md, A47).

-- False once a run that recorded every board of its list did not hold this
-- board, a board of the owner's list. Its postings are no longer read, so
-- their status is no longer kept up to date. True again once the board is
-- back in the list and a read of it is applied (or, on a system that is not
-- read, once it is recorded), so stale postings never count as open.
alter table job_ledger.boards
    add column listed boolean not null default true;

-- The open postings that the daily run still keeps up to date: open, and on
-- a board the company list holds. Later milestones read postings from here.
create view job_ledger.open_postings
    with (security_invoker = true)
as
select p.*
from job_ledger.postings p
join job_ledger.boards b on b.board_id = p.board_id
where p.status = 'open' and b.listed;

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
