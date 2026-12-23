-- How good each match is for the owner: the experience it would give and the
-- chance of an interview, each from 1 to 5, as Claude estimates them (SPEC.md,
-- 2.7 and A126 to A129). The dashboard orders the matches by them.
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Append-only. The profile and
-- the preferences appear only as part of a fingerprint.

-- Each rating's call has a row in api_calls with the purpose 'rating'.
alter table job_ledger.api_calls
    drop constraint api_calls_purpose_check,
    add constraint api_calls_purpose_check
        check (purpose in ('matching', 'prep', 'applying', 'quality_check', 'rating'));

-- One row per answer. A posting is rated again when its content or the rater
-- (model, instructions, profile or preferences) changes. An answer that could
-- not be used is stored with its cause, so it is not paid for again each day.
create table job_ledger.ratings (
    rating_id         bigint generated always as identity primary key,
    posting_id        text not null references job_ledger.postings,
    run_id            bigint not null references job_ledger.runs,
    rated_at          timestamptz not null,
    content_hash      text not null,
    rater_version     text not null,
    model             text not null,
    experience        smallint check (experience between 1 and 5),
    experience_reason text check (char_length(experience_reason) between 1 and 199
                          and experience_reason !~ '[\n\r]'),
    chance            smallint check (chance between 1 and 5),
    chance_reason     text check (char_length(chance_reason) between 1 and 199
                          and chance_reason !~ '[\n\r]'),
    not_rated_cause   text check (not_rated_cause in
                          ('model_refused', 'output_cut_off', 'output_invalid')),
    api_call_id       bigint not null references job_ledger.api_calls,
    check ((not_rated_cause is null) = (experience is not null)),
    check ((not_rated_cause is null) = (experience_reason is not null)),
    check ((not_rated_cause is null) = (chance is not null)),
    check ((not_rated_cause is null) = (chance_reason is not null))
);

create index ratings_posting_idx on job_ledger.ratings (posting_id, rating_id);
create index ratings_run_idx on job_ledger.ratings (run_id);

create trigger ratings_append_only
    before update or delete on job_ledger.ratings
    for each row execute function job_ledger.reject_change();
create trigger ratings_no_truncate
    before truncate on job_ledger.ratings
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.ratings enable row level security;

-- Each posting's latest usable rating.
create view job_ledger.current_ratings
    with (security_invoker = true)
as
select distinct on (r.posting_id) r.*
from job_ledger.ratings r
where r.not_rated_cause is null
order by r.posting_id, r.rating_id desc;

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
