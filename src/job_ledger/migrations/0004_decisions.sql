-- Milestone 3: decisions, the matcher versions they were made with, and every
-- Claude API call (SPEC.md, sections 2.2, 5 and 6.5).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Decisions and matcher versions
-- are append-only. The profile, the preferences and the instructions appear
-- only as fingerprints.

-- What a decision was made with (A10, A17). matcher_version is a hash of the
-- other columns except first_used_at.
create table job_ledger.matcher_versions (
    matcher_version         text primary key,
    model                   text not null,
    effort                  text not null,
    instructions_hash       text not null,
    rules_hash              text not null,
    schema_hash             text not null,
    profile_fingerprint     text not null,
    preferences_fingerprint text not null,
    first_used_at           timestamptz not null
);

-- One row per Claude API request. Written before the request with its reserve
-- and completed from the response's usage, so a run that dies mid-request
-- still counts it, at its reserve (A48).
create table job_ledger.api_calls (
    api_call_id        bigint generated always as identity primary key,
    run_id             bigint not null references job_ledger.runs,
    purpose            text not null
                       check (purpose in ('matching', 'prep', 'applying', 'quality_check')),
    model              text not null,
    started_at         timestamptz not null,
    finished_at        timestamptz,
    reserved_usd       numeric(12, 6) not null check (reserved_usd >= 0),
    -- Null while the request is open; the spending window counts
    -- coalesce(cost_usd, reserved_usd).
    cost_usd           numeric(12, 6) check (cost_usd >= 0),
    input_tokens       integer not null default 0 check (input_tokens >= 0),
    -- Thinking included.
    output_tokens      integer not null default 0 check (output_tokens >= 0),
    cache_write_tokens integer not null default 0 check (cache_write_tokens >= 0),
    cache_read_tokens  integer not null default 0 check (cache_read_tokens >= 0),
    stop_reason        text,
    refusal_category   text,
    -- Why the API refused the request. Never the API's own message text.
    error_kind         text check (error_kind in ('no_api_credit', 'console_limit_reached',
                           'key_refused', 'request_rejected', 'unavailable')),
    http_status        integer,
    request_id         text,
    check ((finished_at is null) = (cost_usd is null)),
    check (error_kind is null or stop_reason is null)
);

create index api_calls_started_idx on job_ledger.api_calls (started_at);
create index api_calls_run_idx on job_ledger.api_calls (run_id);

-- One row per decision; the latest row per posting is its current outcome.
-- seen_event_id is the posting's latest event when it was decided, so an
-- edit after it (a changed or reopened event) asks for a new decision.
create table job_ledger.decisions (
    decision_id       bigint generated always as identity primary key,
    posting_id        text not null references job_ledger.postings,
    run_id            bigint not null references job_ledger.runs,
    decided_at        timestamptz not null,
    content_hash      text not null,
    seen_event_id     bigint not null,
    matcher_version   text not null references job_ledger.matcher_versions,
    outcome           text not null check (outcome in ('match', 'no_match', 'not_decided')),
    decided_by        text check (decided_by in ('rule', 'model')),
    rule_name         text check (rule_name in
                          ('not_a_student_role', 'title_outside_roles', 'outside_country')),
    reason_category   text check (reason_category in
                          ('fits', 'role_type', 'level', 'location', 'term', 'eligibility', 'other')),
    reason            text check (char_length(reason) < 200 and reason !~ '[\n\r]'),
    not_decided_cause text check (not_decided_cause in ('cap_reached', 'monthly_budget_reached',
                          'matching_share_reached', 'console_limit_reached', 'no_api_credit',
                          'model_refused', 'output_cut_off', 'output_invalid', 'no_description',
                          'api_unavailable', 'time_limit_reached')),
    tags              jsonb not null default '[]'::jsonb,
    api_call_id       bigint references job_ledger.api_calls,
    check ((outcome = 'not_decided') = (not_decided_cause is not null)),
    check ((outcome = 'not_decided') = (decided_by is null)),
    check ((outcome = 'not_decided') = (reason is null)),
    check ((outcome = 'not_decided') = (reason_category is null)),
    check ((decided_by is not distinct from 'rule') = (rule_name is not null)),
    check (decided_by is distinct from 'model' or api_call_id is not null)
);

create index decisions_posting_idx on job_ledger.decisions (posting_id, decision_id);
create index decisions_run_idx on job_ledger.decisions (run_id);

create trigger decisions_append_only
    before update or delete on job_ledger.decisions
    for each row execute function job_ledger.reject_change();
create trigger decisions_no_truncate
    before truncate on job_ledger.decisions
    for each statement execute function job_ledger.reject_change();
create trigger matcher_versions_append_only
    before update or delete on job_ledger.matcher_versions
    for each row execute function job_ledger.reject_change();
create trigger matcher_versions_no_truncate
    before truncate on job_ledger.matcher_versions
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.matcher_versions enable row level security;
alter table job_ledger.api_calls enable row level security;
alter table job_ledger.decisions enable row level security;

create view job_ledger.current_decisions
    with (security_invoker = true)
as
select distinct on (d.posting_id) d.*
from job_ledger.decisions d
order by d.posting_id, d.decision_id desc;

-- What the owner reads until the dashboard exists (A12, A36, A48): matches,
-- and postings that passed the rules but were not judged, listed apart.
create view job_ledger.daily_list
    with (security_invoker = true)
as
select
    case when d.outcome = 'match' then 'match' else 'passed the rules, not judged' end as list,
    b.company_name, p.title, p.location, p.url, p.apply_url,
    d.tags ? 'preferred_location' as preferred_location,
    d.tags ? 'term_not_stated' as term_not_stated,
    not p.is_listed as not_publicly_listed,
    d.not_decided_cause, d.reason, p.first_seen_at, d.decided_at, p.posting_id
from job_ledger.open_postings p
join job_ledger.current_decisions d on d.posting_id = p.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where d.outcome in ('match', 'not_decided');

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
