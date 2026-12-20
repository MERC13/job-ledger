-- Storage milestone: posting text is kept while a posting is listed and for
-- 90 days after (SPEC.md, A32).
--
-- Only postings.description_text is ever removed. Its row, both fingerprints,
-- the title, location, links, compensation, the dates, every event and every
-- decision stay. Same rules as 0001: everything in the job_ledger schema,
-- row-level security on with no policy, and Supabase's API roles get nothing
-- (the end of this file repeats that for the objects made here).

-- When the company list stopped holding the board (A47): null while it is
-- listed. A board already unlisted counts from now, the later and safer date,
-- because the run that unlisted it was not recorded.
alter table job_ledger.boards
    add column unlisted_at timestamptz;

update job_ledger.boards set unlisted_at = now() where not listed;

alter table job_ledger.boards
    add constraint boards_unlisted_check check (listed = (unlisted_at is null));

-- When the description was removed. A posting read again in full gets its
-- text back and this goes back to null. '' is also a real empty description,
-- so this column, not the text, says whether the text was removed.
alter table job_ledger.postings
    add column text_cleared_at timestamptz,
    add constraint postings_text_cleared_check
        check (text_cleared_at is null or description_text = '');

-- Postings that keep their text at any age. Empty for now: milestone 6
-- redefines it to add the labeled and sampled postings, and the milestones
-- that add shortlisting, applying and prep packets add theirs.
create view job_ledger.text_holds
    with (security_invoker = true)
as
select null::text as posting_id
where false;

-- The database refuses any marked removal (one that sets text_cleared_at)
-- that A32 forbids, whatever the code asks, judged on the dates the row and
-- its board hold. A removal empties the description, records when, and
-- changes no other column, so the checks read the row as it was. Emptying a
-- description without setting text_cleared_at cannot be told apart from a
-- real empty description, and is not checked. The 90 days are also written in
-- retention.TEXT_KEPT_FOR; a test shows that the two agree. Only the moment
-- text is removed is checked: the daily touch of every open posting and a
-- refresh that brings text back are not. The days are counted in UTC, where
-- they are always 24 hours, whatever time zone the session uses.
create function job_ledger.check_text_removal() returns trigger
    language plpgsql
    set search_path = ''
    set timezone = 'UTC'
as $$
begin
    if new.text_cleared_at > now() then
        raise exception 'job_ledger.postings: text_cleared_at is in the future'
            using errcode = 'check_violation';
    end if;
    if (to_jsonb(new) - 'description_text' - 'text_cleared_at')
        is distinct from (to_jsonb(old) - 'description_text' - 'text_cleared_at') then
        raise exception 'job_ledger.postings: removing text must change nothing else'
            using errcode = 'check_violation';
    end if;
    if old.status = 'closed' then
        if old.closed_at > new.text_cleared_at - interval '90 days' then
            raise exception 'job_ledger.postings: the posting closed less than 90 days ago'
                using errcode = 'check_violation';
        end if;
    elsif not exists (
        select 1 from job_ledger.boards b
        where b.board_id = old.board_id
            and not b.listed
            and b.unlisted_at <= new.text_cleared_at - interval '90 days'
    ) then
        raise exception 'job_ledger.postings: the open posting is on a board listed less than 90 days ago'
            using errcode = 'check_violation';
    end if;
    if exists (select 1 from job_ledger.text_holds h where h.posting_id = old.posting_id) then
        raise exception 'job_ledger.postings: a hold keeps this posting''s text'
            using errcode = 'check_violation';
    end if;
    return new;
end
$$;

revoke all on function job_ledger.check_text_removal() from public;

create trigger postings_text_removal
    before update on job_ledger.postings
    for each row
    when (old.text_cleared_at is null and new.text_cleared_at is not null)
    execute function job_ledger.check_text_removal();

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
