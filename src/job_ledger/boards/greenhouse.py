"""Greenhouse Job Board API. Documented at https://docs.greenhouse.io/job-board.html

One request returns the whole board, with a count to check it against. The
path of a single job doubles as the application endpoint for POST requests,
which this project never sends.
"""

from __future__ import annotations

from typing import Any

from job_ledger.boards.common import (
    FetchResult,
    JsonClient,
    as_dict,
    as_list,
    external_id,
    invalid,
    optional_id,
    parse_iso,
    path_part,
    required_text,
    text_or_none,
    unique,
)
from job_ledger.models import BoardConfig, ErrorKind, FetchError, Posting, make_posting
from job_ledger.text import escaped_html_to_text

API_HOST = "boards-api.greenhouse.io"


def api_host(board: BoardConfig) -> str:
    return API_HOST


def fetch(client: JsonClient, board: BoardConfig) -> FetchResult:
    url = f"https://{API_HOST}/v1/boards/{path_part(board.token)}/jobs"
    data = as_dict(client.get_json(url, {"content": "true"}), "the response")
    jobs = as_list(data.get("jobs"), "the list of jobs")
    meta = data.get("meta")
    total = meta.get("total") if isinstance(meta, dict) else None
    if isinstance(total, bool) or not isinstance(total, int):
        raise invalid("the response does not say how many jobs the board has")
    if len(jobs) != total:
        raise FetchError(
            ErrorKind.INCOMPLETE, f"received {len(jobs)} of {total} postings", http_status=200
        )
    postings = tuple(_posting(board, as_dict(job, "a job")) for job in jobs)
    company = next((text_or_none(job.get("company_name")) for job in jobs), None)
    return FetchResult(postings=postings, company_name=company)


def _posting(board: BoardConfig, job: dict[str, Any]) -> Posting:
    location_field = job.get("location")
    location = (
        text_or_none(location_field.get("name")) if isinstance(location_field, dict) else None
    )
    # The location is free text and may hold several places separated by ";".
    places = unique([text_or_none(part) for part in (location or "").split(";")])
    departments = job.get("departments")
    department = next(
        (
            name
            for entry in (departments if isinstance(departments, list) else [])
            if isinstance(entry, dict) and (name := text_or_none(entry.get("name")))
        ),
        None,
    )
    content = job.get("content")
    return make_posting(
        board,
        external_id=external_id(job.get("id")),
        title=required_text(job.get("title"), "title"),
        url=text_or_none(job.get("absolute_url")),
        location=location,
        locations=places,
        department=department,
        description_text=escaped_html_to_text(content) if isinstance(content, str) else "",
        # Copies of one job posted several times share this ID.
        group_key=optional_id(job.get("internal_job_id")),
        # "first_published" is the vendor's own date and is present but undocumented.
        vendor_date=parse_iso(job.get("first_published")) or parse_iso(job.get("updated_at")),
    )
