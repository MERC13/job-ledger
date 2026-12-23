"""Drafted applications, and which postings wait for one."""

from __future__ import annotations

import psycopg
from psycopg.types.json import Jsonb

from job_ledger.applying.drafts import ApplicationRequest, ApplicationRow, RowRefused
from job_ledger.matching.rules import PostingText
from job_ledger.stages import DRAFTABLE
from job_ledger.storage.connection import PgConnection, row_fields

# Each posting's latest request, while its status is one of stages.DRAFTABLE,
# the oldest first (A100, A124). An earlier request that a later one replaced is
# never answered.
_APPLICATION_REQUESTS = """
select r.request_id, p.posting_id, p.content_hash, b.ats, b.token, p.external_id,
    p.status = 'open',
    p.title, p.employment_type, p.description_text, p.location, p.locations, p.workplace_type,
    r.questions,
    exists (
        select 1 from job_ledger.application_packets k where k.request_id = r.request_id
    )
from (
    select distinct on (posting_id) request_id, posting_id, questions
    from job_ledger.application_requests
    order by posting_id, request_id desc
) r
join job_ledger.current_owner_status s on s.posting_id = r.posting_id
join job_ledger.postings p on p.posting_id = r.posting_id
join job_ledger.boards b on b.board_id = p.board_id
where s.status = any(%s::text[])
order by r.request_id
"""

_INSERT_APPLICATION = """
insert into job_ledger.application_packets (
    request_id, posting_id, run_id, made_at, content_hash, profile_fp, apply_version, model,
    status, not_made_cause, calls, cost_usd, questions_from, questions_error, bullets, check_cause
)
values (
    %(request_id)s, %(posting_id)s, %(run_id)s, %(made_at)s, %(content_hash)s, %(profile_fp)s,
    %(apply_version)s, %(model)s, %(status)s, %(not_made_cause)s, %(calls)s, %(cost)s,
    %(questions_from)s, %(questions_error)s, %(bullets)s, %(check_cause)s
)
returning application_id
"""

_INSERT_QUESTION = """
insert into job_ledger.application_questions (
    application_id, position, label, required, field_type, options, category, outcome, sentences
)
values (
    %(application_id)s, %(position)s, %(label)s, %(required)s, %(field_type)s, %(options)s,
    %(category)s, %(outcome)s, %(sentences)s
)
"""


class PgApplications(PgConnection):
    """Drafted applications, and the owner's requests for them."""

    def application_requests(self) -> list[ApplicationRequest]:

        return [
            ApplicationRequest(
                request_id=int(row[0]),
                posting_id=row[1],
                content_hash=row[2],
                ats=row[3],
                token=row[4],
                external_id=row[5],
                is_open=row[6],
                text=PostingText(
                    title=row[7],
                    employment_type=row[8],
                    description=row[9],
                    location=row[10],
                    locations=tuple(row[11]),
                    workplace_type=row[12],
                ),
                pasted=None if row[13] is None else tuple(row[13]),
                is_finished=row[14],
            )
            for row in self._conn.execute(_APPLICATION_REQUESTS, (list(DRAFTABLE),)).fetchall()
        ]

    def record_application(self, run_id: int, application: ApplicationRow) -> int:

        try:
            return self._insert_application(run_id, application)
        except (psycopg.errors.IntegrityError, psycopg.errors.DataError) as error:
            # The message can hold the row, so only the error's kind is kept.
            raise RowRefused(type(error).__name__) from None

    def _insert_application(self, run_id: int, application: ApplicationRow) -> int:
        with self._conn.transaction(), self._conn.cursor() as cursor:
            row = cursor.execute(
                _INSERT_APPLICATION,
                {
                    **row_fields(application),
                    "run_id": run_id,
                    "status": application.status,
                    "bullets": (
                        None if application.bullets is None else Jsonb(list(application.bullets))
                    ),
                },
            ).fetchone()
            assert row is not None
            application_id = int(row[0])
            cursor.executemany(
                _INSERT_QUESTION,
                [
                    {
                        "application_id": application_id,
                        "position": item.position,
                        "label": item.question.label,
                        "required": item.question.required,
                        "field_type": item.question.field_type,
                        "options": Jsonb(list(item.question.options)),
                        "category": item.question.category,
                        "outcome": item.outcome,
                        "sentences": Jsonb(
                            [
                                {
                                    "text": sentence.text,
                                    "facts": list(sentence.facts),
                                    "rejected": sentence.rejected,
                                    "note": sentence.note,
                                }
                                for sentence in item.sentences
                            ]
                        ),
                    }
                    for item in application.questions
                ],
            )
        return application_id
