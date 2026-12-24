-- A rough score for each job of the public list, from its company and title
-- alone, so that the dashboard's one list can hold those jobs beside the
-- matches (SPEC.md, 2.8 and A140 to A143).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Append-only. The profile and
-- the preferences appear only as part of a fingerprint.

-- Each call that scores such jobs has a row in api_calls with this purpose.
alter table job_ledger.api_calls
    drop constraint api_calls_purpose_check,
    add constraint api_calls_purpose_check
        check (purpose in (
            'matching', 'prep', 'applying', 'quality_check', 'rating', 'rough_rating'));

-- One row per answer. A score belongs to a company and a title, not to an entry
-- of the list, which often has one role several times. It is made again only
-- when the rater changes in more than the resume. An answer that could not be
-- used is stored with its cause, so it is not paid for again each day.
create table job_ledger.rough_ratings (
    rough_rating_id bigint generated always as identity primary key,
    run_id          bigint not null references job_ledger.runs,
    rated_at        timestamptz not null,
    -- As listed_jobs has them, letter for letter.
    company_name    text not null,
    title           text not null,
    rater_version   text not null,
    model           text not null,
    -- Whether the title is one of the owner's kinds of role.
    fits            boolean,
    experience      smallint check (experience between 1 and 5),
    chance          smallint check (chance between 1 and 5),
    reason          text check (char_length(reason) between 1 and 199 and reason !~ '[\n\r]'),
    not_rated_cause text check (not_rated_cause in
                        ('model_refused', 'output_cut_off', 'output_invalid')),
    api_call_id     bigint not null references job_ledger.api_calls,
    check ((not_rated_cause is null) = (fits is not null)),
    check ((not_rated_cause is null) = (experience is not null)),
    check ((not_rated_cause is null) = (chance is not null)),
    check ((not_rated_cause is null) = (reason is not null))
);

-- None on the company and title: a title may be longer than an index row holds,
-- and the table stays small enough to read whole.
create index rough_ratings_run_idx on job_ledger.rough_ratings (run_id);

create trigger rough_ratings_append_only
    before update or delete on job_ledger.rough_ratings
    for each row execute function job_ledger.reject_change();
create trigger rough_ratings_no_truncate
    before truncate on job_ledger.rough_ratings
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.rough_ratings enable row level security;

-- The latest usable score of each company and title.
create view job_ledger.current_rough_ratings
    with (security_invoker = true)
as
select distinct on (r.company_name, r.title) r.*
from job_ledger.rough_ratings r
where r.not_rated_cause is null
order by r.company_name, r.title, r.rough_rating_id desc;

-- The dashboard's role reads both; the owner's tool needs neither.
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
