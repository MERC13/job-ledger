-- Milestone 7: prep packets for the postings the owner shortlists (SPEC.md,
-- sections 2.4 and 6.4, A22, A23 and A90 to A99).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing (the end of this
-- file repeats that for the objects made here). Every table here is
-- append-only. A packet, its sources and its claims are written together, in
-- one transaction, once the packet is finished; its Claude calls are in
-- api_calls with the purpose 'prep'.

-- Addresses the owner adds for a posting (A23, A92): an owner action, like
-- owner_status. The owner's role may add rows and nothing else.
create table job_ledger.owner_sources (
    owner_source_id bigint generated always as identity primary key,
    posting_id      text not null references job_ledger.postings,
    url             text not null
                    check (char_length(url) between 12 and 2000 and url ~ '^https://'
                        and url !~ '[[:space:][:cntrl:]]'),
    recorded_at     timestamptz not null default now(),
    unique (posting_id, url)
);

-- One row per packet the pipeline finished, made or not made (A22, A93). A
-- packet answers one request: the posting's latest shortlist (shortlist_id,
-- the owner_status row), its content then, and the owner's addresses then
-- (sources_key). A packet that waits for a limit is not stored: the run's
-- report counts it.
create table job_ledger.prep_packets (
    packet_id         bigint generated always as identity primary key,
    posting_id        text not null references job_ledger.postings,
    run_id            bigint not null references job_ledger.runs,
    made_at           timestamptz not null,
    shortlist_id      bigint not null references job_ledger.owner_status,
    content_hash      text not null,
    sources_key       text not null,
    prep_version      text not null,
    model             text not null,
    status            text not null check (status in ('made', 'not_made')),
    not_made_cause    text check (not_made_cause in ('no_sources', 'cap_reached',
                          'sources_too_long', 'model_refused', 'output_cut_off',
                          'output_invalid')),
    -- The packet's Claude calls and what they cost, as section 6.4 shows them.
    calls             integer not null check (calls >= 0),
    cost_usd          numeric(12, 6) not null check (cost_usd >= 0),
    -- The "not source-checked" suggestions: a list of strings, or empty with
    -- the cause when the answer could not be used.
    suggestions       jsonb check (suggestions is null or jsonb_typeof(suggestions) = 'array'),
    suggestions_cause text check (suggestions_cause in ('model_refused', 'output_cut_off',
                          'output_invalid')),
    check ((status = 'not_made') = (not_made_cause is not null)),
    check (status = 'made' or (suggestions is null and suggestions_cause is null)),
    check (suggestions is null or suggestions_cause is null)
);

create index prep_packets_posting_idx on job_ledger.prep_packets (posting_id, packet_id);

-- Each source a packet tried: the posting's own text or an address the owner
-- added, with the pipeline's own copy when it was fetched (section 2.4,
-- step 1). position is the source's place in the packet, and for a fetched
-- source also its document's place in the request that extracted claims.
create table job_ledger.sources (
    source_id    bigint generated always as identity primary key,
    packet_id    bigint not null references job_ledger.prep_packets,
    position     integer not null check (position >= 0),
    kind         text not null check (kind in ('posting', 'owner')),
    url          text check (char_length(url) <= 2000),
    title        text check (char_length(title) <= 300),
    fetched_at   timestamptz not null,
    outcome      text not null check (outcome in ('fetched', 'blocked', 'failed')),
    error_kind   text check (error_kind in ('robots', 'blocked', 'not_found', 'redirect',
                     'http_error', 'network', 'timeout', 'rate_limited', 'too_large',
                     'invalid_response', 'request_cap', 'host_paused', 'unsupported_type',
                     'empty', 'url_refused', 'no_text')),
    error_detail text check (char_length(error_detail) <= 300),
    http_status  integer,
    redirect_to  text check (char_length(redirect_to) <= 2000),
    text         text check (char_length(text) <= 100000),
    sha256       text check (sha256 ~ '^[0-9a-f]{64}$'),
    truncated    boolean not null default false,
    unique (packet_id, position),
    check ((outcome = 'fetched') = (text is not null)),
    check ((text is null) = (sha256 is null)),
    check ((outcome = 'fetched') = (error_kind is null))
);

-- Each line the extraction wrote, cited or not, and what the checks found
-- (section 2.4, steps 2 to 5). quotes holds the line's citations: for each,
-- the source's position, the quoted text, where the API placed it and whether
-- code found it in the stored copy.
create table job_ledger.claims (
    claim_id          bigint generated always as identity primary key,
    packet_id         bigint not null references job_ledger.prep_packets,
    position          integer not null check (position >= 0),
    text              text not null check (char_length(text) between 1 and 1000),
    quotes            jsonb not null default '[]'::jsonb check (jsonb_typeof(quotes) = 'array'),
    verdict           text check (verdict in ('supported', 'partly_supported', 'not_supported',
                          'not_checkable')),
    verdict_note      text check (char_length(verdict_note) < 300 and verdict_note !~ '[\n\r]'),
    status            text not null check (status in ('shown', 'flagged', 'dropped')),
    drop_reason       text check (drop_reason in ('no_citation', 'quote_not_found',
                          'not_supported', 'not_checkable', 'not_checked', 'over_limit')),
    not_checked_cause text check (not_checked_cause in ('model_refused', 'output_cut_off',
                          'output_invalid')),
    api_call_id       bigint references job_ledger.api_calls,
    unique (packet_id, position),
    check ((status = 'dropped') = (drop_reason is not null)),
    -- "is not distinct from", because "=" with no verdict is null, and a
    -- check that comes out null passes.
    check (status <> 'shown' or verdict is not distinct from 'supported'),
    check (status <> 'flagged' or verdict is not distinct from 'partly_supported'),
    check ((drop_reason is not distinct from 'not_checked') = (not_checked_cause is not null))
);

-- Rows are added and never changed or removed.
create trigger owner_sources_append_only
    before update or delete on job_ledger.owner_sources
    for each row execute function job_ledger.reject_change();
create trigger owner_sources_no_truncate
    before truncate on job_ledger.owner_sources
    for each statement execute function job_ledger.reject_change();
create trigger prep_packets_append_only
    before update or delete on job_ledger.prep_packets
    for each row execute function job_ledger.reject_change();
create trigger prep_packets_no_truncate
    before truncate on job_ledger.prep_packets
    for each statement execute function job_ledger.reject_change();
create trigger sources_append_only
    before update or delete on job_ledger.sources
    for each row execute function job_ledger.reject_change();
create trigger sources_no_truncate
    before truncate on job_ledger.sources
    for each statement execute function job_ledger.reject_change();
create trigger claims_append_only
    before update or delete on job_ledger.claims
    for each row execute function job_ledger.reject_change();
create trigger claims_no_truncate
    before truncate on job_ledger.claims
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.owner_sources enable row level security;
alter table job_ledger.prep_packets enable row level security;
alter table job_ledger.sources enable row level security;
alter table job_ledger.claims enable row level security;

-- As 0006 made it, with the owner's role also reading the packets and adding
-- addresses (A72, A92). The dashboard's role reads every table, these four
-- included, once the function runs again below.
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
        job_ledger.owner_sources, job_ledger.prep_packets, job_ledger.sources, job_ledger.claims
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
    grant insert (posting_id, url) on job_ledger.owner_sources to job_ledger_owner;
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
