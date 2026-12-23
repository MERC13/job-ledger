"""Reading the questions of a posting's public application form (SPEC.md 2.5, A27, A103).

Only Greenhouse publishes them. One GET per application, with the same
politeness as discovery: robots.txt first, a pause between requests, no
cookies and no login. The client can send nothing but a GET, so nothing here
can submit a form.
"""

from __future__ import annotations

from typing import Any, Protocol

from job_ledger.applying.questions import (
    FILE,
    FORM_TYPES,
    HIDDEN,
    LONG_TEXT,
    MAX_QUESTIONS,
    SECTION,
    SENSITIVE,
    TEXT,
    Question,
    make_question,
)
from job_ledger.boards.common import (
    JsonClient,
    as_dict,
    as_list,
    invalid,
    list_or_empty,
    path_part,
    required_text,
)
from job_ledger.boards.greenhouse import API_HOST
from job_ledger.models import FetchError
from job_ledger.text import html_to_text
from job_ledger.web.host_rules import host_rules
from job_ledger.web.http import Limits, PoliteClient
from job_ledger.web.robots import product_token

MAX_FORM_BYTES = 5 * 1024 * 1024
MAX_REQUESTS = 40


def form_path(token: str, job_id: str) -> str:
    return f"/v1/boards/{path_part(token)}/jobs/{path_part(job_id)}"


# Parts of a form that are the owner's as a whole (A26). Greenhouse documents
# no structure for the first, so only its presence is read.
_OWNERS_PARTS = (
    ("compliance", "Equal-opportunity questions (the form's own section)"),
    ("demographic_questions", "Demographic questions (the form's own section)"),
    ("data_compliance", "Consent to data processing (the form's own section)"),
)


def fetch_form(client: JsonClient, token: str, job_id: str) -> tuple[Question, ...]:
    """The questions of one posting's public application form, in the form's order.

    One GET with ``questions=true``. An answer that does not say what the
    form asks raises: a form read wrongly could hide a question.
    """
    page = client.get_page(f"https://{API_HOST}{form_path(token, job_id)}", {"questions": "true"})
    data = as_dict(page.data, "the response")
    if "questions" not in data:
        raise invalid("the response has no questions")
    items = [
        *as_list(data["questions"], "the form's questions"),
        *list_or_empty(data.get("location_questions"), "the form's location questions"),
    ]
    if len(items) > MAX_QUESTIONS:
        raise invalid("the form has more questions than are read")
    found = []
    for item in items:
        question = _question(as_dict(item, "a question"))
        if question is not None:
            found.append(question)
    for key, label in _OWNERS_PARTS:
        if data.get(key):
            found.append(Question(label, required=False, field_type=SECTION, category=SENSITIVE))
    return tuple(found)


def _question(item: dict[str, Any]) -> Question | None:
    """One question, or None when every field of it is hidden."""
    label = html_to_text(required_text(item.get("label"), "question"))
    fields = [
        as_dict(entry, "a question's field") for entry in as_list(item.get("fields"), "fields")
    ]
    shown = [entry for entry in fields if entry.get("type") != HIDDEN]
    if not shown:
        return None
    kinds = [entry.get("type") for entry in shown]
    if any(not isinstance(kind, str) or kind not in FORM_TYPES for kind in kinds):
        raise invalid("a question has a field of a kind that is not documented")
    detail = item.get("description")
    # "Resume" offers a file and a text box: the file says what it is.
    kind = next((each for each in (FILE, LONG_TEXT, TEXT) if each in kinds), kinds[0])
    options = [
        str(as_dict(value, "an option").get("label"))
        for entry in shown
        for value in list_or_empty(entry.get("values"), "a field's options")
    ]
    return make_question(
        label,
        str(kind),
        required=item.get("required") is True,
        names=[str(entry.get("name")) for entry in shown],
        options=options,
        # Greenhouse documents no help text for a question, but one that is
        # there may say what the question is really about.
        detail=html_to_text(detail) if isinstance(detail, str) else "",
    )


class FormSource(Protocol):
    """Reads a posting's public application form (``FormReader``)."""

    def read(self, token: str, job_id: str) -> tuple[Question, ...]:
        """The form's questions, or raise ``FetchError``."""
        ...

    def close(self) -> None: ...


class FormReader:
    """Reads Greenhouse's public form data, politely, with GET requests only."""

    def __init__(self, *, user_agent: str, client: PoliteClient | None = None) -> None:
        self._token = product_token(user_agent)
        self._client = client or PoliteClient(
            user_agent=user_agent,
            limits=Limits(max_requests=MAX_REQUESTS, max_response_bytes=MAX_FORM_BYTES),
            allowed_hosts=frozenset({API_HOST}),
        )
        self._rules_read = False
        self._refusal: FetchError | None = None

    def read(self, token: str, job_id: str) -> tuple[Question, ...]:
        if not self._rules_read:
            # The host's robots.txt, as in discovery; the client then checks
            # every address against it.
            self._refusal = host_rules(API_HOST, self._client, self._token).refusal
            self._rules_read = True
        if self._refusal is not None:
            raise self._refusal
        return fetch_form(self._client, token, job_id)

    def close(self) -> None:
        self._client.close()
