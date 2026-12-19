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
    Validator,
    as_dict,
    as_list,
    dict_or_none,
    etag_of,
    external_id,
    extra,
    invalid,
    list_or_empty,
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


def board_path(board: BoardConfig) -> str:
    return f"/v1/boards/{path_part(board.token)}/jobs?content=true"


def fetch(
    client: JsonClient, board: BoardConfig, validator: Validator | None = None
) -> FetchResult:
    url = f"https://{API_HOST}/v1/boards/{path_part(board.token)}/jobs"
    page = client.get_page(url, {"content": "true"}, etag=etag_of(validator))
    if page.not_modified:
        # The whole board is one response, so an unchanged response is an unchanged board.
        return FetchResult(postings=(), not_modified=True, validator=validator)
    data = as_dict(page.data, "the response")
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
    company = next(
        (text_or_none(job.get("company_name"), "a job's company name") for job in jobs), None
    )
    return FetchResult(
        postings=postings,
        company_name=company,
        validator=Validator(page.etag) if page.etag else None,
    )


def _posting(board: BoardConfig, job: dict[str, Any]) -> Posting:
    location_field = dict_or_none(job.get("location"), "a job's location")
    location = (
        text_or_none(location_field.get("name"), "a job's location name")
        if location_field is not None
        else None
    )
    # The location is free text and may hold several places separated by ";".
    places = unique([part.strip() for part in (location or "").split(";")])
    departments = [
        as_dict(entry, "a job's department")
        for entry in list_or_empty(job.get("departments"), "a job's departments")
    ]
    department = next(
        (
            name
            for entry in departments
            if (name := text_or_none(entry.get("name"), "a department's name"))
        ),
        None,
    )
    # The request asks for content, so every job has it. A job without it
    # means the response has changed, and reading it as an empty description
    # would wipe every stored one.
    if "content" not in job:
        raise invalid("a job has no content field")
    content = text_or_none(job.get("content"), "a job's content")
    return make_posting(
        board,
        external_id=external_id(job.get("id")),
        title=required_text(job.get("title"), "title"),
        url=text_or_none(job.get("absolute_url"), "a job's link"),
        location=location,
        locations=places,
        department=department,
        description_text=escaped_html_to_text(job["content"]) if content else "",
        # Copies of one job posted several times share this ID.
        group_key=optional_id(job.get("internal_job_id")),
        # "first_published" is the vendor's own date and is present but undocumented.
        vendor_date=parse_iso(
            extra(job.get("first_published"), str), "a job's first publication date"
        )
        or parse_iso(job.get("updated_at"), "a job's update date"),
    )
