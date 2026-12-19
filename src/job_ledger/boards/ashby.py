"""Ashby public job postings API.

Documented at https://developers.ashbyhq.com/docs/public-job-posting-api

One request returns the whole board. The feed also holds postings the company
has chosen not to list on its board; they are kept and flagged, not dropped.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from job_ledger.boards.common import (
    FetchResult,
    JsonClient,
    as_dict,
    as_list,
    external_id,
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


def api_host(board: BoardConfig) -> str:
    return API_HOST


def fetch(client: JsonClient, board: BoardConfig) -> FetchResult:
    url = f"https://{API_HOST}/posting-api/job-board/{path_part(board.token)}"
    data = as_dict(client.get_json(url, {"includeCompensation": "true"}), "the response")
    jobs = as_list(data.get("jobs"), "the list of jobs")
    return FetchResult(postings=tuple(_posting(board, as_dict(job, "a job")) for job in jobs))


def _posting(board: BoardConfig, job: dict[str, Any]) -> Posting:
    job_url = text_or_none(job.get("jobUrl"))
    location = text_or_none(job.get("location"))
    secondary = job.get("secondaryLocations")
    places = unique(
        [
            location,
            *(
                text_or_none(entry.get("location"))
                for entry in (secondary if isinstance(secondary, list) else [])
                if isinstance(entry, dict)
            ),
        ]
    )
    workplace = job.get("workplaceType")
    plain = job.get("descriptionPlain")
    markup = job.get("descriptionHtml")
    if isinstance(plain, str) and plain.strip():
        description = clean_text(plain)
    else:
        description = html_to_text(markup) if isinstance(markup, str) else ""
    return make_posting(
        board,
        external_id=external_id(_job_id(job, job_url)),
        title=required_text(job.get("title"), "title"),
        url=job_url,
        apply_url=text_or_none(job.get("applyUrl")),
        location=location,
        locations=places,
        country=_country(job),
        workplace_type=_WORKPLACE.get(workplace.lower()) if isinstance(workplace, str) else None,
        employment_type=text_or_none(job.get("employmentType")),
        department=text_or_none(job.get("department")),
        team=text_or_none(job.get("team")),
        compensation=_compensation(job),
        description_text=description,
        is_listed=job.get("isListed") is not False,
        # The vendor documents this as the date the job was last published.
        vendor_date=parse_iso(job.get("publishedAt")),
    )


def _job_id(job: dict[str, Any], job_url: str | None) -> Any:
    """Return the job's ID: its ``id`` field, else the last part of its link.

    ``id`` is present in live responses but missing from the documented field
    table, so the documented link is the fallback.
    """
    if job.get("id") is not None:
        return job["id"]
    if job_url:
        return urlsplit(job_url).path.rstrip("/").rpartition("/")[2]
    return None


def _country(job: dict[str, Any]) -> str | None:
    address = job.get("address")
    postal = address.get("postalAddress") if isinstance(address, dict) else None
    return text_or_none(postal.get("addressCountry")) if isinstance(postal, dict) else None


def _compensation(job: dict[str, Any]) -> str | None:
    """Return the compensation summary, unless the company chose not to show it."""
    if job.get("shouldDisplayCompensationOnJobPostings") is False:
        return None
    compensation = job.get("compensation")
    if not isinstance(compensation, dict):
        return None
    return text_or_none(compensation.get("compensationTierSummary")) or text_or_none(
        compensation.get("scrapeableCompensationSalarySummary")
    )
