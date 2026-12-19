"""Lever Postings API. Documented at https://github.com/lever/postings-api

The list has no total count and no documented page size. A request without
``limit`` has been seen to return a whole board, so completeness is proved by
asking again with ``skip`` set to the number received until nothing comes back.
"""

from __future__ import annotations

from typing import Any

from job_ledger.boards.common import (
    FetchResult,
    JsonClient,
    as_dict,
    as_list,
    external_id,
    parse_epoch_ms,
    path_part,
    required_text,
    text_or_none,
    unique,
)
from job_ledger.models import BoardConfig, ErrorKind, FetchError, Posting, make_posting
from job_ledger.text import clean_text, html_to_text

API_HOSTS = {"global": "api.lever.co", "eu": "api.eu.lever.co"}
MAX_FOLLOW_UPS = 20

# The documentation says "on-site"; live responses say "onsite".
_WORKPLACE = {"onsite": "onsite", "on-site": "onsite", "remote": "remote", "hybrid": "hybrid"}


def api_host(board: BoardConfig) -> str:
    return API_HOSTS[board.region]


def fetch(client: JsonClient, board: BoardConfig) -> FetchResult:
    # Site names are case-sensitive, so the token is used exactly as listed.
    url = f"https://{api_host(board)}/v0/postings/{path_part(board.token)}"
    items = as_list(client.get_json(url, {"mode": "json"}), "the response")
    if items:
        for _ in range(MAX_FOLLOW_UPS):
            more = as_list(
                client.get_json(url, {"mode": "json", "skip": str(len(items))}), "the response"
            )
            if not more:
                break
            items.extend(more)
        else:
            raise FetchError(
                ErrorKind.INCOMPLETE,
                f"the board kept returning postings after {MAX_FOLLOW_UPS} follow-up requests",
                http_status=200,
            )
    return FetchResult(
        postings=tuple(_posting(board, as_dict(item, "a posting")) for item in items)
    )


def _posting(board: BoardConfig, item: dict[str, Any]) -> Posting:
    categories = item.get("categories")
    categories = categories if isinstance(categories, dict) else {}
    location = text_or_none(categories.get("location"))
    all_locations = categories.get("allLocations")
    places = unique(
        [
            location,
            *(text_or_none(p) for p in (all_locations if isinstance(all_locations, list) else [])),
        ]
    )
    workplace = item.get("workplaceType")
    return make_posting(
        board,
        external_id=external_id(item.get("id")),
        title=required_text(item.get("text"), "title"),
        url=text_or_none(item.get("hostedUrl")),
        apply_url=text_or_none(item.get("applyUrl")),
        location=location,
        locations=places,
        country=text_or_none(item.get("country")),
        workplace_type=_WORKPLACE.get(workplace.lower()) if isinstance(workplace, str) else None,
        employment_type=text_or_none(categories.get("commitment")),
        department=text_or_none(categories.get("department")),
        team=text_or_none(categories.get("team")),
        compensation=_compensation(item),
        description_text=_description(item),
        # "createdAt" is present but undocumented, so it is kept only as the vendor's date.
        vendor_date=parse_epoch_ms(item.get("createdAt")),
    )


def _plain(item: dict[str, Any], plain_key: str, html_key: str) -> str:
    plain = item.get(plain_key)
    if isinstance(plain, str) and plain.strip():
        return clean_text(plain)
    markup = item.get(html_key)
    return html_to_text(markup) if isinstance(markup, str) else ""


def _description(item: dict[str, Any]) -> str:
    """Join the opening and body, the bulleted lists and the closing text."""
    parts = [_plain(item, "descriptionPlain", "description")]
    lists = item.get("lists")
    for entry in lists if isinstance(lists, list) else []:
        if not isinstance(entry, dict):
            continue
        heading = text_or_none(entry.get("text"))
        content = entry.get("content")
        body = html_to_text(content) if isinstance(content, str) else ""
        parts.append("\n".join(part for part in (heading, body) if part))
    parts.append(_plain(item, "additionalPlain", "additional"))
    return "\n\n".join(part for part in parts if part)


def _compensation(item: dict[str, Any]) -> str | None:
    """Summarize the optional salary range and its optional description."""
    parts: list[str] = []
    salary = item.get("salaryRange")
    if isinstance(salary, dict):
        low, high = salary.get("min"), salary.get("max")
        amounts = [
            str(amount)
            for amount in (low, high)
            if isinstance(amount, int | float) and not isinstance(amount, bool)
        ]
        if amounts:
            amount_text = " to ".join(dict.fromkeys(amounts))
            extras = [
                text_or_none(salary.get("currency")),
                amount_text,
                text_or_none(salary.get("interval")),
            ]
            parts.append(" ".join(extra for extra in extras if extra))
    description = _plain(item, "salaryDescriptionPlain", "salaryDescription")
    if description:
        parts.append(" ".join(description.split()))
    return "; ".join(parts) or None
