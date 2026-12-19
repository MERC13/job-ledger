-- Milestone 1: boards, runs, per-board fetch results, postings and their events.
--
-- Everything lives in the job_ledger schema, which Supabase's HTTP API does
-- not expose. Row-level security is on for every table and no policy exists,
-- so a role that is subject to it sees no rows. Supabase's API roles also get
-- no privileges here (the end of this file), service_role included, since it
-- bypasses row-level security. That leaves the owning role, which the
-- pipeline connects as, and superusers.
-- The migration runner creates the schema and job_ledger.schema_migrations.

revoke all on schema job_ledger from public;

create table job_ledger.boards (
    board_id            bigint generated always as identity primary key,
    ats                 text not null,
    -- The vendor's region; 'global' unless the company list names another.
    region              text not null,
    token               text not null,
    token_key           text not null,
    -- Where the board is read. Empty for a system that has no adapter yet.
    -- Not part of the key: a board keeps its postings if the address moves.
    api_host            text not null,
    -- The owner's name for the company, from the company list.
    company_name        text not null,
    -- The company's name as the vendor reports it, where the feed has one.
    vendor_company_name text,
    -- How the board became known: 'list' is the owner's company list.
    origin              text not null default 'list',
    created_at          timestamptz not null default now(),
    -- The first and the latest complete read. Null until the board is read.
    first_read_at       timestamptz,
    last_read_at        timestamptz,
    -- The same parts as the stable ID of the board's postings.
    unique (ats, region, token_key)
);

create table job_ledger.runs (
    run_id        bigint generated always as identity primary key,
    started_at    timestamptz not null,
    finished_at   timestamptz,
    status        text not null
                  check (status in ('running', 'complete', 'complete_with_errors', 'failed')),
    triggered_by  text not null,
    code_version  text not null,
    boards_listed integer not null check (boards_listed >= 0),
    requests_sent integer not null default 0 check (requests_sent >= 0)
);

-- Exactly one row for every listed board in every run.
create table job_ledger.board_fetches (
    run_id            bigint not null references job_ledger.runs,
    board_id          bigint not null references job_ledger.boards,
    fetched_at        timestamptz not null,
    outcome           text not null
                      check (outcome in ('ok', 'ok_empty', 'not_found', 'error', 'skipped', 'unsupported')),
    error_kind        text,
    error_detail      text,
    http_status       integer,
    -- True when this was the board's first complete read.
    first_read        boolean not null default false,
    requests_sent     integer not null default 0 check (requests_sent >= 0),
    -- Null when the board was not read completely.
    postings_seen     integer,
    postings_new      integer,
    postings_backlog  integer,
    postings_changed  integer,
    postings_closed   integer,
    postings_reopened integer,
    warnings          jsonb not null default '[]'::jsonb,
    primary key (run_id, board_id),
    check ((outcome in ('ok', 'ok_empty')) = (postings_seen is not null))
);

create table job_ledger.postings (
    -- The stable ID: <system>:<board token in lower case>:<vendor posting ID>.
    posting_id        text primary key,
    board_id          bigint not null references job_ledger.boards,
    external_id       text not null,
    -- Groups copies of one job on a board (Greenhouse internal job ID).
    group_key         text,
    title             text not null,
    url               text,
    apply_url         text,
    location          text,
    locations         jsonb not null default '[]'::jsonb,
    country           text,
    workplace_type    text check (workplace_type in ('onsite', 'remote', 'hybrid')),
    -- As the vendor words it.
    employment_type   text,
    department        text,
    team              text,
    compensation      text,
    description_text  text not null default '',
    -- False when the company keeps the posting off its public list.
    is_listed         boolean not null default true,
    -- The vendor's own date. Never used to decide what is new.
    vendor_date       timestamptz,
    -- Fingerprint of the content that matters for a decision, with a version prefix.
    content_hash      text not null,
    -- Fingerprint of links and labels that may change without the role changing.
    meta_hash         text not null,
    -- 'closed' means no longer listed on a complete read. It never means filled.
    status            text not null check (status in ('open', 'closed')),
    first_seen_at     timestamptz not null,
    last_seen_at      timestamptz not null,
    closed_at         timestamptz,
    first_seen_run_id bigint not null references job_ledger.runs,
    last_seen_run_id  bigint not null references job_ledger.runs,
    unique (board_id, external_id),
    check ((status = 'closed') = (closed_at is not null))
);

create index postings_board_status_idx on job_ledger.postings (board_id, status);
create index postings_group_key_idx on job_ledger.postings (board_id, group_key)
    where group_key is not null;

create table job_ledger.posting_events (
    event_id    bigint generated always as identity primary key,
    posting_id  text not null references job_ledger.postings,
    run_id      bigint not null references job_ledger.runs,
    event_type  text not null check (event_type in ('first_seen', 'changed', 'closed', 'reopened')),
    occurred_at timestamptz not null,
    detail      jsonb not null default '{}'::jsonb
);

create index posting_events_posting_idx on job_ledger.posting_events (posting_id, event_id);
create index posting_events_run_idx on job_ledger.posting_events (run_id);

-- Events are a log: rows are added and never changed or removed.
create function job_ledger.reject_change() returns trigger
    language plpgsql
    set search_path = ''
as $$
begin
    raise exception 'job_ledger.% is append-only', tg_table_name
        using errcode = 'restrict_violation';
end
$$;

revoke all on function job_ledger.reject_change() from public;

create trigger posting_events_append_only
    before update or delete on job_ledger.posting_events
    for each row execute function job_ledger.reject_change();

create trigger posting_events_no_truncate
    before truncate on job_ledger.posting_events
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.boards enable row level security;
alter table job_ledger.runs enable row level security;
alter table job_ledger.board_fetches enable row level security;
alter table job_ledger.postings enable row level security;
alter table job_ledger.posting_events enable row level security;

-- One source for a run's totals. security_invoker makes the view obey the
-- reader's own row-level security instead of the view owner's.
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

-- Supabase's API roles get nothing here, whatever default privileges a
-- project has. The roles do not exist on a plain PostgreSQL server.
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
