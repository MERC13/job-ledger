"""Decisions, and the calls to Claude of every purpose with what each cost."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from job_ledger.claude.budget import SpendTotals
from job_ledger.claude.messages import Usage
from job_ledger.matching.decide import Candidate, CurrentDecision, DecisionRow, OpenOutcomes
from job_ledger.matching.matcher import MatcherVersion
from job_ledger.matching.rules import PostingText
from job_ledger.storage.connection import PgConnection


class RemovedTextError(Exception):
    """An open posting to be decided has no text because it was removed (SPEC.md, A32).

    A fault in this program: decided on an emptied description, a posting would
    get a false no-match. The message names no posting.
    """

    def __init__(self) -> None:
        super().__init__(
            "an open posting to be decided has had its description removed (SPEC.md A32); "
            "nothing was decided from it"
        )


_ENSURE_MATCHER_VERSION = """
insert into job_ledger.matcher_versions (
    matcher_version, model, effort, instructions_hash, rules_hash, schema_hash,
    profile_fingerprint, preferences_fingerprint, first_used_at
)
values (
    %(id)s, %(model)s, %(effort)s, %(instructions_hash)s, %(rules_hash)s, %(schema_hash)s,
    %(profile_fingerprint)s, %(preferences_fingerprint)s, %(at)s
)
on conflict (matcher_version) do nothing
"""

# The versions that judge as %(version)s does: equal to it in all but the
# resume. A match rests on the preferences, which hold the degree and the
# graduation date, so a decision made with another resume still stands (A139).
# Each decision keeps its own version, which says what resume it was made with.
JUDGES_ALIKE = """
select v.matcher_version
from job_ledger.matcher_versions v
join job_ledger.matcher_versions this on this.matcher_version = %(version)s
where v.model = this.model
    and v.effort = this.effort
    and v.instructions_hash = this.instructions_hash
    and v.rules_hash = this.rules_hash
    and v.schema_hash = this.schema_hash
    and v.preferences_fingerprint = this.preferences_fingerprint
"""

# The open postings that need a decision (plan 3.5), in the order they are
# decided: an event in this run first, with postings a run found new that nobody
# has judged yet (A122); then the rest; then postings whose last answer from the
# model failed under a version that judges alike and the same content. Within
# each, the postings that the public list's newest read names come first (A143):
# the dashboard already shows them by a guess from the title, and a decision
# replaces it. Then the boards of the owner's list come before revealed ones
# (A119), and the newest first; a backlog posting counts from the vendor's date
# when it is earlier. An edited posting is known by its events, never by comparing
# fingerprints. The C collation makes the order the same as Python's.
_CANDIDATES = f"""
with alike as ({JUDGES_ALIKE}),
events as (
    select
        e.posting_id,
        max(e.event_id) as last_event_id,
        max(e.event_id) filter (where e.event_type in ('changed', 'reopened')) as last_edit_id,
        bool_or(
            e.run_id = %(run_id)s
            and (
                e.event_type in ('changed', 'reopened')
                or (
                    e.event_type = 'first_seen'
                    and not coalesce((e.detail ->> 'backlog')::boolean, false)
                )
            )
        ) as event_this_run,
        bool_or(
            e.event_type = 'first_seen' and coalesce((e.detail ->> 'backlog')::boolean, false)
        ) as backlog
    from job_ledger.posting_events e
    where e.posting_id in (select posting_id from job_ledger.open_postings)
    group by e.posting_id
),
on_public_list as (
    select e.posting_id
    from job_ledger.listed_jobs j
    join job_ledger.second_source_entries e on e.entry_id = j.entry_id
    where j.last_run_id = (select max(newest.last_run_id) from job_ledger.listed_jobs newest)
        and e.posting_id is not null
),
candidates as (
    select
        p.posting_id,
        ev.last_event_id,
        case
            when ev.event_this_run then 1
            when d.outcome = 'not_decided'
                and d.not_decided_cause in ('model_refused', 'output_cut_off', 'output_invalid')
                and d.matcher_version in (select matcher_version from alike)
                and coalesce(ev.last_edit_id, 0) <= d.seen_event_id
                then 3
            when not ev.backlog and coalesce(d.outcome, 'not_decided') = 'not_decided' then 1
            else 2
        end as priority,
        case
            when ev.backlog then least(p.vendor_date, p.first_seen_at)
            else p.first_seen_at
        end as recency,
        p.posting_id in (select posting_id from on_public_list) as on_public_list,
        b.origin = 'public_list' as revealed,
        d.outcome,
        d.not_decided_cause,
        d.matcher_version in (select matcher_version from alike) as judged_alike,
        d.content_hash,
        d.seen_event_id
    from job_ledger.open_postings p
    join job_ledger.boards b on b.board_id = p.board_id
    join events ev on ev.posting_id = p.posting_id
    left join job_ledger.current_decisions d on d.posting_id = p.posting_id
    where d.posting_id is null
        or d.matcher_version not in (select matcher_version from alike)
        or d.outcome = 'not_decided'
        or ev.last_edit_id > d.seen_event_id
)
select
    posting_id, last_event_id, priority, outcome, not_decided_cause, judged_alike,
    content_hash, seen_event_id
from candidates
order by
    priority, on_public_list desc, revealed, recency desc nulls last, posting_id collate "C"
"""

# The text of a batch of candidates, fetched as they are decided, so a long
# queue is never held in memory at once.
_CANDIDATE_TEXTS = """
select
    posting_id, title, employment_type, description_text, location, locations, workplace_type,
    content_hash, text_cleared_at is not null
from job_ledger.postings
where posting_id = any(%s::text[])
"""
_TEXT_BATCH = 500

# Each call counts at its cost, or at its reserve while it is open (A48).
_SPENDING = """
select
    coalesce(sum(coalesce(cost_usd, reserved_usd)) filter (where started_at > %(since)s), 0),
    coalesce(
        sum(coalesce(cost_usd, reserved_usd))
            filter (where started_at > %(since)s and purpose = 'matching'),
        0
    ),
    count(*) filter (where started_at > %(since)s),
    coalesce(
        sum(coalesce(cost_usd, reserved_usd)) filter (where started_at >= %(month_start)s), 0
    )
from job_ledger.api_calls
where started_at > %(since)s or started_at >= %(month_start)s
"""

_FINISH_API_CALL = """
update job_ledger.api_calls set
    finished_at = %(finished_at)s,
    cost_usd = %(cost_usd)s,
    input_tokens = %(input_tokens)s,
    output_tokens = %(output_tokens)s,
    cache_write_tokens = %(cache_write_tokens)s,
    cache_read_tokens = %(cache_read_tokens)s,
    stop_reason = %(stop_reason)s,
    refusal_category = %(refusal_category)s,
    error_kind = %(error_kind)s,
    http_status = %(http_status)s,
    request_id = %(request_id)s
where api_call_id = %(api_call_id)s and finished_at is null
"""

_INSERT_DECISIONS = """
insert into job_ledger.decisions (
    posting_id, run_id, decided_at, content_hash, seen_event_id, matcher_version, outcome,
    decided_by, rule_name, reason_category, reason, not_decided_cause, tags, api_call_id
)
select
    t.posting_id, %(run_id)s::bigint, %(decided_at)s::timestamptz, t.content_hash,
    t.seen_event_id, %(matcher_version)s::text, t.outcome, t.decided_by, t.rule_name,
    t.reason_category, t.reason, t.cause, t.tags::jsonb, t.api_call_id
from unnest(
    %(posting_id)s::text[], %(content_hash)s::text[], %(seen_event_id)s::bigint[],
    %(outcome)s::text[], %(decided_by)s::text[], %(rule_name)s::text[],
    %(reason_category)s::text[], %(reason)s::text[], %(cause)s::text[], %(tags)s::text[],
    %(api_call_id)s::bigint[]
) as t(
    posting_id, content_hash, seen_event_id, outcome, decided_by, rule_name, reason_category,
    reason, cause, tags, api_call_id
)
"""
_DECISION_BATCH = 1_000

_OPEN_TOTALS = """
select count(*), count(d.posting_id)
from job_ledger.open_postings p
left join job_ledger.current_decisions d on d.posting_id = p.posting_id
"""

_WAITING = """
select d.not_decided_cause, count(*)
from job_ledger.open_postings p
join job_ledger.current_decisions d on d.posting_id = p.posting_id
where d.outcome = 'not_decided'
group by d.not_decided_cause
"""


def _decision_arrays(rows: Sequence[DecisionRow]) -> dict[str, list[Any]]:
    return {
        "posting_id": [row.posting_id for row in rows],
        "content_hash": [row.content_hash for row in rows],
        "seen_event_id": [row.seen_event_id for row in rows],
        "outcome": [row.outcome for row in rows],
        "decided_by": [row.decided_by for row in rows],
        "rule_name": [row.rule_name for row in rows],
        "reason_category": [row.reason_category for row in rows],
        "reason": [row.reason for row in rows],
        "cause": [row.cause for row in rows],
        "tags": [json.dumps(list(row.tags)) for row in rows],
        "api_call_id": [row.api_call_id for row in rows],
    }


class PgDecisions(PgConnection):
    """Decisions, and the calls to Claude of every purpose, each stored before it is sent."""

    def ensure_matcher_version(self, version: MatcherVersion, at: datetime) -> None:
        self._conn.execute(
            _ENSURE_MATCHER_VERSION,
            {
                "id": version.id,
                "model": version.model,
                "effort": version.effort,
                "instructions_hash": version.instructions_hash,
                "rules_hash": version.rules_hash,
                "schema_hash": version.schema_hash,
                "profile_fingerprint": version.profile_fingerprint,
                "preferences_fingerprint": version.preferences_fingerprint,
                "at": at,
            },
        )

    def decision_candidates(self, run_id: int, matcher_version: str) -> Iterator[Candidate]:

        rows = self._conn.execute(
            _CANDIDATES, {"run_id": run_id, "version": matcher_version}
        ).fetchall()
        for start in range(0, len(rows), _TEXT_BATCH):
            batch = rows[start : start + _TEXT_BATCH]
            texts = {
                found[0]: found[1:]
                for found in self._conn.execute(_CANDIDATE_TEXTS, ([row[0] for row in batch],))
            }
            for posting_id, last_event_id, priority, outcome, cause, alike, hash_, seen in batch:
                (
                    title,
                    employment_type,
                    description,
                    location,
                    locations,
                    workplace,
                    content,
                    removed,
                ) = texts[posting_id]
                if removed:
                    raise RemovedTextError
                yield Candidate(
                    posting_id=posting_id,
                    text=PostingText(
                        title=title,
                        employment_type=employment_type,
                        description=description,
                        location=location,
                        locations=tuple(locations),
                        workplace_type=workplace,
                    ),
                    content_hash=content,
                    seen_event_id=int(last_event_id),
                    priority=int(priority),
                    current=(
                        CurrentDecision(outcome, cause, alike, hash_, int(seen))
                        if outcome is not None
                        else None
                    ),
                )

    def spending(self, *, since: datetime, month_start: datetime) -> SpendTotals:

        row = self._conn.execute(_SPENDING, {"since": since, "month_start": month_start}).fetchone()
        assert row is not None
        window_all, window_matching, window_calls, month_all = row
        return SpendTotals(
            window_all=Decimal(window_all),
            window_matching=Decimal(window_matching),
            window_calls=int(window_calls),
            month_all=Decimal(month_all),
        )

    def start_api_call(
        self,
        run_id: int,
        *,
        purpose: str,
        model: str,
        started_at: datetime,
        reserved_usd: Decimal,
    ) -> int:
        row = self._conn.execute(
            "insert into job_ledger.api_calls (run_id, purpose, model, started_at, reserved_usd)"
            " values (%s, %s, %s, %s, %s) returning api_call_id",
            (run_id, purpose, model, started_at, reserved_usd),
        ).fetchone()
        assert row is not None
        return int(row[0])

    def finish_api_call(
        self,
        api_call_id: int,
        *,
        finished_at: datetime,
        cost_usd: Decimal,
        usage: Usage | None,
        stop_reason: str | None,
        refusal_category: str | None,
        error_kind: str | None,
        http_status: int | None,
        request_id: str | None,
        decision: DecisionRow | None,
        matcher_version: str,
        run_id: int,
    ) -> None:
        with self._conn.transaction():
            finished = self._conn.execute(
                _FINISH_API_CALL,
                {
                    "api_call_id": api_call_id,
                    "finished_at": finished_at,
                    "cost_usd": cost_usd,
                    "input_tokens": usage.input_tokens if usage else 0,
                    "output_tokens": usage.output_tokens if usage else 0,
                    "cache_write_tokens": usage.cache_write if usage else 0,
                    "cache_read_tokens": usage.cache_read if usage else 0,
                    "stop_reason": stop_reason,
                    "refusal_category": refusal_category,
                    "error_kind": error_kind,
                    "http_status": http_status,
                    "request_id": request_id,
                },
            )
            if finished.rowcount != 1:
                raise ValueError("an API call was finished that is not open")
            if decision is not None:
                self._insert_decisions(run_id, finished_at, matcher_version, [decision])

    def record_decisions(
        self, run_id: int, decided_at: datetime, matcher_version: str, rows: Sequence[DecisionRow]
    ) -> None:
        for start in range(0, len(rows), _DECISION_BATCH):
            self._insert_decisions(
                run_id, decided_at, matcher_version, rows[start : start + _DECISION_BATCH]
            )

    def open_outcomes(self) -> OpenOutcomes:

        totals = self._conn.execute(_OPEN_TOTALS).fetchone()
        assert totals is not None
        waiting = {cause: int(count) for cause, count in self._conn.execute(_WAITING)}
        return OpenOutcomes(
            open_total=int(totals[0]), open_with_outcome=int(totals[1]), waiting=waiting
        )

    def _insert_decisions(
        self,
        run_id: int,
        decided_at: datetime,
        matcher_version: str,
        rows: Sequence[DecisionRow],
    ) -> None:
        self._conn.execute(
            _INSERT_DECISIONS,
            {
                "run_id": run_id,
                "decided_at": decided_at,
                "matcher_version": matcher_version,
                **_decision_arrays(rows),
            },
        )
