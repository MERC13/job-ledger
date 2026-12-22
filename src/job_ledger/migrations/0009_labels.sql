-- Milestone 6: the owner's hand labels, which the matcher's precision and
-- recall are measured against (SPEC.md, sections 5 and 6.3, A20, A108 to A111).
--
-- Same rules as 0001: everything in the job_ledger schema, row-level security
-- on with no policy, and Supabase's API roles get nothing. All three tables
-- are append-only and are written by the owner's tool alone.

-- One row per sample drawn. The newest counts. The sizes are those of the
-- groups it was drawn from, at that moment, among the open postings.
create table job_ledger.label_sets (
    label_set_id    bigint generated always as identity primary key,
    drawn_at        timestamptz not null default clock_timestamp(),
    -- The version that made every decision in the sample.
    matcher_version text not null references job_ledger.matcher_versions,
    matches         integer not null check (matches >= 0),
    model_rejects   integer not null check (model_rejects >= 0),
    rule_rejects    integer not null check (rule_rejects >= 0),
    -- Open postings with no current decision of that version: in no group.
    not_decided     integer not null check (not_decided >= 0)
);

-- One row per sampled posting, in the shuffled order it is shown in. "shown"
-- is a copy of what the matcher read, with the company's name, so a later
-- edit or the removal of old text changes nothing.
create table job_ledger.label_items (
    label_item_id bigint generated always as identity primary key,
    label_set_id  bigint not null references job_ledger.label_sets,
    position      integer not null check (position > 0),
    posting_id    text not null references job_ledger.postings,
    decision_id   bigint not null references job_ledger.decisions,
    stratum       text not null check (stratum in ('match', 'model_reject', 'rule_reject')),
    shown         jsonb not null check (jsonb_typeof(shown) = 'object'),
    unique (label_set_id, position),
    unique (label_set_id, posting_id)
);

-- One row per answer; the latest row per item counts, so going back to
-- correct one adds a row. rubric_fp is the SHA-256 of the labeling rules shown.
create table job_ledger.labels (
    label_id      bigint generated always as identity primary key,
    label_item_id bigint not null references job_ledger.label_items,
    is_match      boolean not null,
    unsure        boolean not null,
    rubric_fp     text not null check (rubric_fp ~ '^[0-9a-f]{64}$'),
    labeled_at    timestamptz not null default clock_timestamp()
);

create index labels_item_idx on job_ledger.labels (label_item_id, label_id);

create trigger label_sets_append_only
    before update or delete on job_ledger.label_sets
    for each row execute function job_ledger.reject_change();
create trigger label_sets_no_truncate
    before truncate on job_ledger.label_sets
    for each statement execute function job_ledger.reject_change();
create trigger label_items_append_only
    before update or delete on job_ledger.label_items
    for each row execute function job_ledger.reject_change();
create trigger label_items_no_truncate
    before truncate on job_ledger.label_items
    for each statement execute function job_ledger.reject_change();
create trigger labels_append_only
    before update or delete on job_ledger.labels
    for each row execute function job_ledger.reject_change();
create trigger labels_no_truncate
    before truncate on job_ledger.labels
    for each statement execute function job_ledger.reject_change();

alter table job_ledger.label_sets enable row level security;
alter table job_ledger.label_items enable row level security;
alter table job_ledger.labels enable row level security;

-- The two roles of 0006, with what the owner's tool reads and writes here.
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
        job_ledger.application_questions, job_ledger.application_approvals,
        job_ledger.label_sets, job_ledger.label_items, job_ledger.labels
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
    grant insert (posting_id, url) on job_ledger.owner_sources to job_ledger_owner;
    grant insert (posting_id, questions) on job_ledger.application_requests to job_ledger_owner;
    grant insert (application_id, sha256) on job_ledger.application_approvals to job_ledger_owner;
    grant insert (matcher_version, matches, model_rejects, rule_rejects, not_decided)
        on job_ledger.label_sets to job_ledger_owner;
    grant insert (label_set_id, position, posting_id, decision_id, stratum, shown)
        on job_ledger.label_items to job_ledger_owner;
    grant insert (label_item_id, is_match, unsure, rubric_fp) on job_ledger.labels
        to job_ledger_owner;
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
