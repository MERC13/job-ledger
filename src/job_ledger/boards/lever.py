"""Lever Postings API. Documented at https://github.com/lever/postings-api

The list has no total count and no documented page size. A request without
``limit`` has been seen to return a whole board, so completeness is proved by
asking again with ``skip`` set to the number received until nothing comes back.
A board that answers a follow-up with postings it has already sent is not
paging, and the read stops there as incomplete.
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


def board_path(board: BoardConfig) -> str:
    return f"/v0/postings/{path_part(board.token)}?mode=json"


def fetch(
    client: JsonClient, board: BoardConfig, validator: Validator | None = None
) -> FetchResult:
    # Site names are case-sensitive, so the token is used exactly as listed.
    url = f"https://{api_host(board)}/v0/postings/{path_part(board.token)}"
    etag = etag_of(validator) if validator is not None and validator.items is not None else None
    page = client.get_page(url, {"mode": "json"}, etag=etag)
    if page.not_modified:
        assert validator is not None and validator.items is not None
        # The first response is as it was. Completeness is proved the usual
        # way: nothing may follow it. If something does, the board is read
        # again in full.
        more = as_list(
            client.get_json(url, {"mode": "json", "skip": str(validator.items)}), "the response"
        )
        if not more:
            return FetchResult(postings=(), not_modified=True, validator=validator)
        page = client.get_page(url, {"mode": "json"})
    items = as_list(page.data, "the response")
    first_response = len(items)
    if items:
        known = {_key(item) for item in items}
        received = len(items)
        repeats = 0
        for _ in range(MAX_FOLLOW_UPS):
            more = as_list(
                client.get_json(url, {"mode": "json", "skip": str(received)}), "the response"
            )
            if not more:
                break
            fresh = [item for item in more if _key(item) not in known]
            if not fresh:
                # One page of repeats can happen when a posting is added
                # between two requests. A second one, or a page as long as
                # everything received, means the board ignores "skip".
                repeats += 1
                if repeats > 1 or len(more) >= received:
                    raise FetchError(
                        ErrorKind.INCOMPLETE,
                        "the board answered a follow-up request with postings it had already sent",
                        http_status=200,
                    )
            # A posting received again because the pages shifted is the same
            # posting, not a duplicate in the feed. Duplicates within a page
            # are kept, so that discovery reports them.
            known.update(_key(item) for item in more)
            items.extend(fresh)
            received += len(more)
        else:
            raise FetchError(
                ErrorKind.INCOMPLETE,
                f"the board kept returning postings after {MAX_FOLLOW_UPS} follow-up requests",
                http_status=200,
            )
    # A 304 vouches for the first response only. The follow-up after it
    # proves nothing was added after that response, but not that later pages
    # are unchanged, so an ETag is kept only when the first response held the
    # whole board.
    whole = len(items) == first_response
    return FetchResult(
        postings=tuple(_posting(board, as_dict(item, "a posting")) for item in items),
        validator=Validator(page.etag, items=first_response) if page.etag and whole else None,
    )


def _key(item: Any) -> str:
    """What identifies a posting while pages are compared; checked properly later."""
    return str(item.get("id")) if isinstance(item, dict) else ""


def _posting(board: BoardConfig, item: dict[str, Any]) -> Posting:
    categories = dict_or_none(item.get("categories"), "a posting's categories") or {}
    location = text_or_none(categories.get("location"), "a posting's location")
    places = unique(
        [
            location,
            *(
                text_or_none(place, "one of a posting's locations")
                for place in list_or_empty(categories.get("allLocations"), "a posting's locations")
            ),
        ]
    )
    workplace = text_or_none(item.get("workplaceType"), "a posting's workplace type")
    if "descriptionPlain" not in item and "description" not in item:
        # Reading it as an empty description would wipe every stored one.
        raise invalid("a posting has no description field")
    return make_posting(
        board,
        external_id=external_id(item.get("id")),
        title=required_text(item.get("text"), "title"),
        url=text_or_none(item.get("hostedUrl"), "a posting's link"),
        apply_url=text_or_none(item.get("applyUrl"), "a posting's application link"),
        location=location,
        locations=places,
        country=text_or_none(item.get("country"), "a posting's country"),
        workplace_type=_WORKPLACE.get(workplace.lower()) if workplace else None,
        employment_type=text_or_none(categories.get("commitment"), "a posting's commitment"),
        department=text_or_none(categories.get("department"), "a posting's department"),
        team=text_or_none(categories.get("team"), "a posting's team"),
        compensation=_compensation(item),
        description_text=_description(item),
        # "createdAt" is present but undocumented, so it is kept only as the vendor's date.
        vendor_date=parse_epoch_ms(
            extra(item.get("createdAt"), int, float), "a posting's creation date"
        ),
    )


def _plain(item: dict[str, Any], plain_key: str, html_key: str) -> str:
    plain = item.get(plain_key)
    if text_or_none(plain, f"a posting's {plain_key}"):
        return clean_text(plain)
    markup = text_or_none(item.get(html_key), f"a posting's {html_key}")
    return html_to_text(item[html_key]) if markup else ""


def _description(item: dict[str, Any]) -> str:
    """Join the opening and body, the bulleted lists and the closing text."""
    parts = [_plain(item, "descriptionPlain", "description")]
    for entry in list_or_empty(item.get("lists"), "a posting's lists"):
        entry = as_dict(entry, "a posting's list")
        heading = text_or_none(entry.get("text"), "a list's heading")
        content = entry.get("content")
        body = html_to_text(content) if text_or_none(content, "a list's content") else ""
        parts.append("\n".join(part for part in (heading, body) if part))
    parts.append(_plain(item, "additionalPlain", "additional"))
    return "\n\n".join(part for part in parts if part)


def _amount(value: Any, what: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise invalid(f"{what} is not a number")
    return str(value)


def _compensation(item: dict[str, Any]) -> str | None:
    """Summarize the optional salary range and its optional description."""
    parts: list[str] = []
    salary = dict_or_none(item.get("salaryRange"), "a posting's salary range")
    if salary is not None:
        amounts = [
            amount
            for key in ("min", "max")
            if (amount := _amount(salary.get(key), f"a salary range's {key}")) is not None
        ]
        if amounts:
            amount_text = " to ".join(dict.fromkeys(amounts))
            extras = [
                text_or_none(salary.get("currency"), "a salary range's currency"),
                amount_text,
                text_or_none(salary.get("interval"), "a salary range's interval"),
            ]
            parts.append(" ".join(extra for extra in extras if extra))
    description = _plain(item, "salaryDescriptionPlain", "salaryDescription")
    if description:
        parts.append(" ".join(description.split()))
    return "; ".join(parts) or None
