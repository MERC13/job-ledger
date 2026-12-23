-- The owner's tool reads what each matcher version was made of: fingerprints
-- and the model's name, never the resume or the preferences themselves. A new
-- resume leaves decisions standing (SPEC.md, A139), so a sample to label also
-- draws on decisions whose version differs only in the resume.
--
-- The function is 0014's with that one table added. Nothing else changes:
-- no table, no row, and no right to write.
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
    -- The dashboard reads, and adds stages and jobs from elsewhere (A123,
    -- A130). Its sessions start read-only, so only a transaction that asks to
    -- write can add one, and a grant given by mistake still writes nothing by
    -- accident.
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
        job_ledger.label_sets, job_ledger.label_items, job_ledger.labels,
        job_ledger.matcher_versions
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_owner;
    grant insert (posting_id, status, applied_on, reason) on job_ledger.owner_status
        to job_ledger_dashboard;
    grant insert (source, source_key, company, title, location, url, note, posting_id)
        on job_ledger.outside_jobs to job_ledger_dashboard;
    grant insert (outside_job_id, status, applied_on) on job_ledger.outside_status
        to job_ledger_dashboard;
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
