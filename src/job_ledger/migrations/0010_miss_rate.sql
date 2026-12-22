-- Milestone 5: the public list that discovery is checked against, and the
-- estimated miss rate (SPEC.md, sections 5 and 6.2, A18, A19, A112 to A116).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing. Only the daily run
-- writes here.

-- One row per entry of the public list that names a posting on a system the
-- agent reads. Entries on other systems are only counted. The row is updated
-- by every run that finds the entry listed.
create table job_ledger.second_source_entries (
    -- The list's own ID of the entry.
    entry_id        text primary key,
    url             text not null,
    company_name    text not null,
    title           text not null,
    locations       jsonb not null check (jsonb_typeof(locations) = 'array'),
    ats             text not null check (ats in ('greenhouse', 'lever', 'ashby')),
    region          text not null,
    -- Null when the link shows the posting's ID but not whose board it is on.
    token           text,
    external_id     text not null,
    -- The list's own date. Shown, never used to decide what counts.
    posted_at       timestamptz,
    first_listed_at timestamptz not null,
    last_listed_at  timestamptz not null,
    last_run_id     bigint not null references job_ledger.runs,
    -- The stored posting with the same ID, once there is one.
    posting_id      text references job_ledger.postings,
    -- What the last estimate that looked at the entry made of it.
    state           text check (state in (
        'found', 'missed', 'out_of_scope', 'not_on_board', 'closed_before')),
    check (last_listed_at >= first_listed_at),
    check (state is distinct from 'found' or posting_id is not null),
    check (state is distinct from 'missed' or posting_id is null)
);

create index second_source_entries_listed_idx
    on job_ledger.second_source_entries (last_listed_at);

-- One row per run that tried to read the list: what it held, and the estimate.
create table job_ledger.miss_rate_snapshots (
    run_id                bigint primary key references job_ledger.runs,
    computed_at           timestamptz not null,
    -- Why the list could not be read; null when it was. Then nothing else is set.
    list_error            text,
    -- The entries listed now: on the systems read, elsewhere, and on a system
    -- read but with a link that shows no posting.
    entries_listed        integer check (entries_listed >= 0),
    entries_in_reach      integer check (entries_in_reach >= 0),
    entries_outside       integer check (entries_outside >= 0),
    -- Of those outside, the ones that pass the scope rule.
    outside_in_scope      integer check (outside_in_scope >= 0),
    entries_unlinked      integer check (entries_unlinked >= 0),
    entries_malformed     integer check (entries_malformed >= 0),
    window_start          timestamptz,
    -- In-scope jobs: found by the feeds, by the list, and by both.
    n1                    integer check (n1 >= 0),
    n2                    integer check (n2 >= 0),
    m                     integer check (m >= 0),
    -- In-scope entries left out of n2: their board was read and did not have them.
    not_on_board          integer check (not_on_board >= 0),
    -- In-scope jobs of the list that are stored nowhere, and the boards they name.
    missed                integer check (missed >= 0),
    missed_boards         integer check (missed_boards >= 0),
    status                text check (status in ('estimated', 'not_enough_data', 'not_estimable')),
    total                 double precision,
    total_low             double precision,
    total_high            double precision,
    -- Shares from 0 to 1.
    missed_by_feeds       double precision check (missed_by_feeds between 0 and 1),
    missed_by_feeds_low   double precision check (missed_by_feeds_low between 0 and 1),
    missed_by_feeds_high  double precision check (missed_by_feeds_high between 0 and 1),
    missed_by_both        double precision check (missed_by_both between 0 and 1),
    -- The scope rule used: the preferences and the rules it was applied with.
    preferences_fingerprint text,
    rules_hash              text,
    check ((list_error is null) = (status is not null)),
    check (list_error is null or num_nonnulls(entries_listed, n1, n2, m) = 0),
    check (status is null or num_nulls(
        entries_listed, entries_in_reach, entries_outside, outside_in_scope, entries_unlinked,
        entries_malformed, window_start, n1, n2, m, not_on_board, missed, missed_boards,
        preferences_fingerprint, rules_hash) = 0),
    check (m <= n1 and m <= n2),
    -- A figure only where there is enough to say one (A19).
    check ((status is not distinct from 'estimated') = (missed_by_feeds is not null)),
    check (num_nulls(total, total_low, total_high, missed_by_feeds, missed_by_feeds_low,
                     missed_by_feeds_high, missed_by_both) in (0, 7))
);

create trigger miss_rate_snapshots_append_only
    before update or delete on job_ledger.miss_rate_snapshots
    for each row execute function job_ledger.reject_change();
create trigger miss_rate_snapshots_no_truncate
    before truncate on job_ledger.miss_rate_snapshots
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.second_source_entries enable row level security;
alter table job_ledger.miss_rate_snapshots enable row level security;

-- The concrete misses, for the owner: postings of the wanted kind that the
-- list held at its last read and that no board read so far has.
create view job_ledger.missed_postings
    with (security_invoker = true)
as
select e.posted_at::date as posted_on, e.company_name, e.title, e.locations, e.url,
    e.ats, e.token, e.first_listed_at
from job_ledger.second_source_entries e
where e.state = 'missed'
    and e.last_run_id = (
        select max(s.run_id) from job_ledger.miss_rate_snapshots s where s.list_error is null
    )
order by e.posted_at desc nulls last, e.company_name, e.title;

-- The dashboard's role reads the two tables and the view; the owner's tool
-- needs none of them.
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
