-- Milestone 8: tailored resumes and drafted answers for the postings the
-- owner asks about (SPEC.md, sections 2.5 and 6.6, A24 to A27 and A100 to
-- A107). Nothing here submits anything: the owner does.
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Every table here is
-- append-only. An application and its questions are written together, in one
-- transaction, once it is finished; its Claude calls are in api_calls with
-- the purpose 'applying'.

-- The owner asks for an application (A100): an owner action, like
-- owner_status. questions holds the ones the owner pasted, a list of texts,
-- or null to use the posting's public form where there is one (A27).
create table job_ledger.application_requests (
    request_id   bigint generated always as identity primary key,
    posting_id   text not null references job_ledger.postings,
    questions    jsonb check (questions is null or (jsonb_typeof(questions) = 'array'
                     and jsonb_array_length(questions) between 1 and 30
                     and not jsonb_path_exists(questions, '$[*] ? (@.type() != "string")')
                     and char_length(questions::text) <= 100000)),
    requested_at timestamptz not null default now()
);

create index application_requests_posting_idx
    on job_ledger.application_requests (posting_id, request_id);

-- One row per request the pipeline finished, made or not made. bullets holds
-- the numbers of the profile lines the tailored resume keeps, in order, and is
-- empty when none was chosen: the resume is then kept whole;
-- profile_fp says which profile text those numbers belong to. The lines
-- themselves are not stored: the laptop copies them from resume.yaml (A101).
create table job_ledger.application_packets (
    application_id   bigint generated always as identity primary key,
    request_id       bigint not null unique references job_ledger.application_requests,
    posting_id       text not null references job_ledger.postings,
    run_id           bigint not null references job_ledger.runs,
    made_at          timestamptz not null,
    content_hash     text not null,
    profile_fp       text not null,
    apply_version    text not null,
    model            text not null,
    status           text not null check (status in ('made', 'not_made')),
    not_made_cause   text check (not_made_cause in ('posting_closed', 'no_posting_text',
                         'cap_reached', 'model_refused', 'output_cut_off', 'output_invalid')),
    calls            integer not null check (calls >= 0),
    cost_usd         numeric(12, 6) not null check (cost_usd >= 0),
    -- Where the questions came from, and why the form could not be read.
    questions_from   text not null check (questions_from in ('greenhouse', 'owner', 'none')),
    questions_error  text check (questions_error in ('no_public_form', 'robots', 'blocked',
                         'not_found', 'redirect', 'http_error', 'network', 'timeout',
                         'rate_limited', 'too_large', 'invalid_response', 'request_cap',
                         'host_paused')),
    bullets          jsonb check (bullets is null or (jsonb_typeof(bullets) = 'array'
                         and jsonb_array_length(bullets) <= 16)),
    -- Why the second pass gave no usable answer; its sentences are rejected.
    check_cause      text check (check_cause in ('model_refused', 'output_cut_off',
                         'output_invalid')),
    check ((status = 'not_made') = (not_made_cause is not null)),
    check ((status = 'made') = (bullets is not null)),
    check (status = 'made' or check_cause is null),
    check ((questions_from = 'none') = (questions_error is not null) or status = 'not_made')
);

create index application_packets_posting_idx
    on job_ledger.application_packets (posting_id, application_id);

-- Each question of an application, in the form's order. sentences holds what
-- the model wrote for it: for each, the text, the profile lines it names, and
-- why it was rejected if it was. Only a question of the category 'draft' may
-- have any: the database refuses an answer to a sensitive one (A26).
create table job_ledger.application_questions (
    question_id    bigint generated always as identity primary key,
    application_id bigint not null references job_ledger.application_packets,
    position       integer not null check (position >= 1),
    label          text not null check (char_length(label) between 1 and 1000),
    required       boolean not null,
    field_type     text not null check (field_type in ('input_text', 'textarea', 'input_file',
                       'multi_value_single_select', 'multi_value_multi_select', 'pasted',
                       'section')),
    options        jsonb not null default '[]'::jsonb check (jsonb_typeof(options) = 'array'),
    category       text not null check (category in ('draft', 'work_authorization', 'sensitive',
                       'contact', 'upload', 'choice')),
    outcome        text not null check (outcome in ('drafted', 'rejected', 'no_fact',
                       'sensitive', 'left')),
    sentences      jsonb not null default '[]'::jsonb check (jsonb_typeof(sentences) = 'array'),
    unique (application_id, position),
    check ((category = 'draft') = (outcome <> 'left')),
    check ((outcome in ('drafted', 'rejected')) = (jsonb_array_length(sentences) > 0))
);

-- The owner approves the exact files (A106): their SHA-256, never their text.
create table job_ledger.application_approvals (
    approval_id    bigint generated always as identity primary key,
    application_id bigint not null references job_ledger.application_packets,
    sha256         text not null check (sha256 ~ '^[0-9a-f]{64}$'),
    approved_at    timestamptz not null default now(),
    unique (application_id, sha256)
);

-- Rows are added and never changed or removed.
create trigger application_requests_append_only
    before update or delete on job_ledger.application_requests
    for each row execute function job_ledger.reject_change();
create trigger application_requests_no_truncate
    before truncate on job_ledger.application_requests
    for each statement execute function job_ledger.reject_change();
create trigger application_packets_append_only
    before update or delete on job_ledger.application_packets
    for each row execute function job_ledger.reject_change();
create trigger application_packets_no_truncate
    before truncate on job_ledger.application_packets
    for each statement execute function job_ledger.reject_change();
create trigger application_questions_append_only
    before update or delete on job_ledger.application_questions
    for each row execute function job_ledger.reject_change();
create trigger application_questions_no_truncate
    before truncate on job_ledger.application_questions
    for each statement execute function job_ledger.reject_change();
create trigger application_approvals_append_only
    before update or delete on job_ledger.application_approvals
    for each row execute function job_ledger.reject_change();
create trigger application_approvals_no_truncate
    before truncate on job_ledger.application_approvals
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.application_requests enable row level security;
alter table job_ledger.application_packets enable row level security;
alter table job_ledger.application_questions enable row level security;
alter table job_ledger.application_approvals enable row level security;

-- As 0007 made it, with the owner's role also asking for applications,
-- reading them and approving them (A72, A100, A106). The dashboard's role
-- reads every table, these four included, once the function runs again below.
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
    -- The dashboard only reads. Its sessions start read-only as well, so a
    -- grant given by mistake still writes nothing.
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
        job_ledger.application_questions, job_ledger.application_approvals
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
    grant insert (posting_id, url) on job_ledger.owner_sources to job_ledger_owner;
    grant insert (posting_id, questions) on job_ledger.application_requests to job_ledger_owner;
    grant insert (application_id, sha256) on job_ledger.application_approvals to job_ledger_owner;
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
