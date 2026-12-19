"""Ashby public job postings API.

Documented at https://developers.ashbyhq.com/docs/public-job-posting-api

One request returns the whole board. The feed also holds postings the company
has chosen not to list on its board; they are kept and flagged, not dropped.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from job_ledger.boards.common import (
    FetchResult,
    JsonClient,
    Validator,
    as_dict,
    as_list,
    bool_or_none,
    dict_or_none,
    etag_of,
    external_id,
    invalid,
    list_or_empty,
    parse_iso,
    path_part,
    required_text,
    text_or_none,
    unique,
)
from job_ledger.models import BoardConfig, Posting, make_posting
from job_ledger.text import clean_text, html_to_text

API_HOST = "api.ashbyhq.com"

# "isRemote" is true for hybrid jobs too, so only "workplaceType" is used.
_WORKPLACE = {"onsite": "onsite", "remote": "remote", "hybrid": "hybrid"}

# Ashby's job IDs are UUIDs; the last part of a job's link is one too.
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

# The plain-text description writes an inline image as "[data:image/png;base64,...]".
_INLINE_IMAGE = re.compile(r"\[data:[^\]\s]*\]")


def api_host(board: BoardConfig) -> str:
    return API_HOST


def board_path(board: BoardConfig) -> str:
    return f"/posting-api/job-board/{path_part(board.token)}?includeCompensation=true"


def fetch(
    client: JsonClient, board: BoardConfig, validator: Validator | None = None
) -> FetchResult:
    url = f"https://{API_HOST}/posting-api/job-board/{path_part(board.token)}"
    page = client.get_page(url, {"includeCompensation": "true"}, etag=etag_of(validator))
    if page.not_modified:
        # The whole board is one response, so an unchanged response is an unchanged board.
        return FetchResult(postings=(), not_modified=True, validator=validator)
    data = as_dict(page.data, "the response")
    jobs = as_list(data.get("jobs"), "the list of jobs")
    return FetchResult(
        postings=tuple(_posting(board, as_dict(job, "a job")) for job in jobs),
        validator=Validator(page.etag) if page.etag else None,
    )


def _posting(board: BoardConfig, job: dict[str, Any]) -> Posting:
    job_url = text_or_none(job.get("jobUrl"), "a job's link")
    location = text_or_none(job.get("location"), "a job's location")
    places = unique(
        [
            location,
            *(
                text_or_none(as_dict(entry, "a secondary location").get("location"), "a location")
                for entry in list_or_empty(
                    job.get("secondaryLocations"), "a job's secondary locations"
                )
            ),
        ]
    )
    workplace = text_or_none(job.get("workplaceType"), "a job's workplace type")
    return make_posting(
        board,
        external_id=external_id(_job_id(job, job_url)),
        title=required_text(job.get("title"), "title"),
        url=job_url,
        apply_url=text_or_none(job.get("applyUrl"), "a job's application link"),
        location=location,
        locations=places,
        country=_country(job),
        workplace_type=_WORKPLACE.get(workplace.lower()) if workplace else None,
        employment_type=text_or_none(job.get("employmentType"), "a job's employment type"),
        department=text_or_none(job.get("department"), "a job's department"),
        team=text_or_none(job.get("team"), "a job's team"),
        compensation=_compensation(job),
        description_text=_description(job),
        is_listed=bool_or_none(job.get("isListed"), "a job's listed flag") is not False,
        # The vendor documents this as the date the job was last published.
        vendor_date=parse_iso(job.get("publishedAt"), "a job's publication date"),
    )


def _description(job: dict[str, Any]) -> str:
    """Return the description's text, taken from its HTML.

    The plain-text version holds every inline image in full as base64 text, and
    every link's address after its words, so it is only the fallback.
    """
    if "descriptionHtml" not in job and "descriptionPlain" not in job:
        # Reading it as an empty description would wipe every stored one.
        raise invalid("a job has no description field")
    if text_or_none(job.get("descriptionHtml"), "a job's description"):
        text = html_to_text(job["descriptionHtml"])
        if text:
            return text
    if text_or_none(job.get("descriptionPlain"), "a job's plain description"):
        return clean_text(_INLINE_IMAGE.sub("", job["descriptionPlain"]))
    return ""


def _job_id(job: dict[str, Any], job_url: str | None) -> Any:
    """Return the job's ID: its ``id`` field, else the last part of its link.

    ``id`` is present in live responses but missing from the documented field
    table, so the documented link is the fallback. The link is used only when
    its last part is a UUID: anything else could give every job the same ID.
    """
    if job.get("id") is not None:
        return job["id"]
    if job_url:
        last = urlsplit(job_url).path.rstrip("/").rpartition("/")[2]
        return last if _UUID.match(last) else None
    return None


def _country(job: dict[str, Any]) -> str | None:
    address = dict_or_none(job.get("address"), "a job's address") or {}
    postal = dict_or_none(address.get("postalAddress"), "a job's postal address") or {}
    return text_or_none(postal.get("addressCountry"), "a job's country")


def _compensation(job: dict[str, Any]) -> str | None:
    """Return the compensation summary, only where the company shows it.

    The flag is undocumented. Any value but true counts as not shown
    (SPEC.md, assumption A37).
    """
    shown = job.get("shouldDisplayCompensationOnJobPostings") is True
    compensation = dict_or_none(job.get("compensation"), "a job's compensation")
    if not shown or compensation is None:
        return None
    return text_or_none(
        compensation.get("compensationTierSummary"), "a compensation summary"
    ) or text_or_none(compensation.get("scrapeableCompensationSalarySummary"), "a salary summary")
