"""The three adapters, against invented responses shaped like the documented ones."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from fakes import NOT_MODIFIED, ScriptedClient, board, not_found
from job_ledger.boards import ADAPTERS, READ_VERSION, Validator, ashby, greenhouse, lever
from job_ledger.models import ErrorKind, FetchError
from job_ledger.web.http import Page

GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs"
LEVER_URL = "https://api.lever.co/v0/postings/exampleco"
LEVER_EU_URL = "https://api.eu.lever.co/v0/postings/exampleco"
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/ExampleCo"


def greenhouse_job(job_id: int = 4000001, **changes: Any) -> dict[str, Any]:
    job = {
        "id": job_id,
        "internal_job_id": 7000001,
        "title": "Software Engineer",
        "updated_at": "2026-01-04T09:00:00-05:00",
        "first_published": "2025-12-01T10:30:00-05:00",
        "requisition_id": "R-1",
        "location": {"name": "Springfield; Shelbyville"},
        "absolute_url": f"https://careers.example.com/jobs?gh_jid={job_id}",
        "company_name": "Example Co",
        "content": "&lt;h3&gt;About&lt;/h3&gt;&lt;p&gt;Build &amp;amp; run things.&lt;/p&gt;",
        "departments": [{"id": 1, "name": "Engineering", "child_ids": [], "parent_id": None}],
        "offices": [{"id": 2, "name": "Springfield", "location": None, "child_ids": []}],
        "metadata": None,
    }
    job.update(changes)
    return job


def greenhouse_board(*jobs: dict[str, Any], total: Any = None) -> dict[str, Any]:
    return {"jobs": list(jobs), "meta": {"total": len(jobs) if total is None else total}}


def lever_posting(
    posting_id: str = "11111111-aaaa-4bbb-8ccc-000000000001", **changes: Any
) -> dict[str, Any]:
    item = {
        "id": posting_id,
        "text": "Data Analyst",
        "categories": {
            "commitment": "Full-time",
            "location": "Springfield",
            "team": "Analytics",
            "department": "Data",
            "allLocations": ["Springfield", "Shelbyville"],
        },
        "country": "US",
        "createdAt": 1767225600000,
        "workplaceType": "onsite",
        "descriptionPlain": "We count things.\n\nYou will count them too.",
        "description": "<div>We count things.</div><div>You will count them too.</div>",
        "lists": [{"text": "What you will do", "content": "<li>Count</li><li>Report</li>"}],
        "additionalPlain": "We welcome everyone.",
        "additional": "<div>We welcome everyone.</div>",
        "hostedUrl": f"https://jobs.lever.co/exampleco/{posting_id}",
        "applyUrl": f"https://jobs.lever.co/exampleco/{posting_id}/apply",
    }
    item.update(changes)
    return item


def ashby_job(
    job_id: str | None = "22222222-aaaa-4bbb-8ccc-000000000001", **changes: Any
) -> dict[str, Any]:
    link_id = job_id or "22222222-aaaa-4bbb-8ccc-00000000ffff"
    job = {
        "id": job_id,
        "title": "Research Engineer",
        "location": "Springfield",
        "secondaryLocations": [
            {
                "location": "Shelbyville",
                "address": {"postalAddress": {"addressCountry": "Freedonia"}},
            }
        ],
        "department": "Research",
        "team": "Models",
        "isListed": True,
        "isRemote": True,
        "workplaceType": "Hybrid",
        "employmentType": "FullTime",
        "descriptionHtml": "<p>Study things.</p>",
        "descriptionPlain": "Study things.",
        "publishedAt": "2026-01-02T08:00:00.000+00:00",
        "jobUrl": f"https://jobs.ashbyhq.com/ExampleCo/{link_id}",
        "applyUrl": f"https://jobs.ashbyhq.com/ExampleCo/{link_id}/application",
        "address": {
            "postalAddress": {"addressLocality": "Springfield", "addressCountry": "Freedonia"}
        },
        "shouldDisplayCompensationOnJobPostings": True,
        "compensation": {
            "compensationTierSummary": "F$40 to F$50 per hour",
            "scrapeableCompensationSalarySummary": "F$40 - F$50",
            "compensationTiers": [],
            "summaryComponents": [],
        },
    }
    if job_id is None:
        del job["id"]
    job.update(changes)
    return job


# --- Greenhouse ---------------------------------------------------------------


def test_greenhouse_reads_the_board_in_one_request() -> None:
    client = ScriptedClient({GREENHOUSE_URL: greenhouse_board(greenhouse_job())})
    result = greenhouse.fetch(client, board("greenhouse", "exampleco"))
    assert client.calls == [(GREENHOUSE_URL, {"content": "true"})]
    assert result.company_name == "Example Co"
    (posting,) = result.postings
    assert posting.posting_id == "greenhouse:exampleco:4000001"
    assert posting.external_id == "4000001"
    assert posting.title == "Software Engineer"
    assert posting.url == "https://careers.example.com/jobs?gh_jid=4000001"
    assert posting.apply_url is None
    assert posting.location == "Springfield; Shelbyville"
    assert posting.locations == ("Springfield", "Shelbyville")
    assert posting.department == "Engineering"
    assert posting.group_key == "7000001"
    assert posting.description_text == "About\n\nBuild & run things."
    assert posting.vendor_date == datetime.fromisoformat("2025-12-01T10:30:00-05:00")
    assert posting.is_listed is True
    assert posting.workplace_type is None


def test_greenhouse_copies_of_one_job_stay_separate_but_share_a_group() -> None:
    jobs = [greenhouse_job(4000001), greenhouse_job(4000002)]
    client = ScriptedClient({GREENHOUSE_URL: greenhouse_board(*jobs)})
    first, second = greenhouse.fetch(client, board()).postings
    assert first.posting_id != second.posting_id
    assert first.group_key == second.group_key == "7000001"


def test_greenhouse_empty_board_is_a_complete_read() -> None:
    client = ScriptedClient({GREENHOUSE_URL: greenhouse_board()})
    assert greenhouse.fetch(client, board()).postings == ()


def test_greenhouse_count_mismatch_is_incomplete() -> None:
    client = ScriptedClient({GREENHOUSE_URL: greenhouse_board(greenhouse_job(), total=2)})
    with pytest.raises(FetchError) as caught:
        greenhouse.fetch(client, board())
    assert caught.value.kind is ErrorKind.INCOMPLETE
    assert caught.value.detail == "received 1 of 2 postings"


@pytest.mark.parametrize(
    "response",
    [
        [],
        {"jobs": []},
        {"jobs": [], "meta": {}},
        {"jobs": [], "meta": {"total": "0"}},
        {"jobs": {}, "meta": {"total": 0}},
        greenhouse_board("not a job"),
        greenhouse_board(greenhouse_job(id=None)),
        greenhouse_board(greenhouse_job(id=True)),
        greenhouse_board(greenhouse_job(title="  ")),
        greenhouse_board(greenhouse_job(title=None)),
        # IDs that cannot be stored or compared.
        greenhouse_board(greenhouse_job(id="12\x00")),
        greenhouse_board(greenhouse_job(id="12\ud800")),
        # The content was asked for, so a job without it means the response changed.
        greenhouse_board({"id": 5, "title": "Analyst"}),
        # A field of the wrong type means the same.
        greenhouse_board(greenhouse_job(content=5)),
        greenhouse_board(greenhouse_job(location="Springfield")),
        greenhouse_board(greenhouse_job(departments={"name": "Engineering"})),
        greenhouse_board(greenhouse_job(departments=["Engineering"])),
        greenhouse_board(greenhouse_job(absolute_url=["https://careers.example.com"])),
        greenhouse_board(greenhouse_job(company_name={"name": "Example Co"})),
    ],
)
def test_greenhouse_malformed_response_fails_the_whole_read(response: Any) -> None:
    # Skipping one odd posting would make it look closed.
    client = ScriptedClient({GREENHOUSE_URL: response})
    with pytest.raises(FetchError) as caught:
        greenhouse.fetch(client, board())
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


def test_an_undocumented_field_of_another_type_is_left_out() -> None:
    # Optional extras never decide whether a board can be read (SPEC.md, 2.1).
    client = ScriptedClient(
        {GREENHOUSE_URL: greenhouse_board(greenhouse_job(first_published=1767225600))}
    )
    (posting,) = greenhouse.fetch(client, board()).postings
    assert posting.vendor_date == datetime(2026, 1, 4, 14, tzinfo=UTC), "update date instead"

    for created in ("2026-01-01", True, ["1767225600000"]):
        client = ScriptedClient(
            {LEVER_URL: [lever_posting(createdAt=created)], f"{LEVER_URL}?skip=1": []}
        )
        (posting,) = lever.fetch(client, board("lever", "exampleco")).postings
        assert posting.vendor_date is None


def test_greenhouse_optional_fields_may_be_missing() -> None:
    bare = {"id": 5, "title": "Analyst", "content": None}
    client = ScriptedClient({GREENHOUSE_URL: greenhouse_board(bare)})
    (posting,) = greenhouse.fetch(client, board()).postings
    assert posting.posting_id == "greenhouse:exampleco:5"
    assert posting.description_text == ""
    assert posting.locations == ()
    assert posting.group_key is None
    assert posting.vendor_date is None


def test_greenhouse_not_found_is_passed_on() -> None:
    client = ScriptedClient({GREENHOUSE_URL: not_found()})
    with pytest.raises(FetchError) as caught:
        greenhouse.fetch(client, board())
    assert caught.value.kind is ErrorKind.NOT_FOUND


def test_a_token_is_quoted_into_one_path_segment() -> None:
    url = "https://boards-api.greenhouse.io/v1/boards/Example%20Co.%20Ltd/jobs"
    client = ScriptedClient({url: greenhouse_board()})
    greenhouse.fetch(client, board("greenhouse", "Example Co. Ltd"))
    assert client.calls[0][0] == url


# --- Lever --------------------------------------------------------------------


def test_lever_proves_completeness_with_a_follow_up_request() -> None:
    client = ScriptedClient({LEVER_URL: [lever_posting()], f"{LEVER_URL}?skip=1": []})
    result = lever.fetch(client, board("lever", "exampleco"))
    assert client.calls == [
        (LEVER_URL, {"mode": "json"}),
        (LEVER_URL, {"mode": "json", "skip": "1"}),
    ]
    (posting,) = result.postings
    assert posting.posting_id == "lever:exampleco:11111111-aaaa-4bbb-8ccc-000000000001"
    assert posting.title == "Data Analyst"
    assert posting.url == "https://jobs.lever.co/exampleco/11111111-aaaa-4bbb-8ccc-000000000001"
    assert posting.apply_url == posting.url + "/apply"
    assert posting.location == "Springfield"
    assert posting.locations == ("Springfield", "Shelbyville")
    assert posting.country == "US"
    assert posting.workplace_type == "onsite"
    assert posting.employment_type == "Full-time"
    assert posting.department == "Data"
    assert posting.team == "Analytics"
    assert posting.vendor_date == datetime(2026, 1, 1, tzinfo=UTC)
    assert posting.description_text == (
        "We count things.\n\nYou will count them too.\n\n"
        "What you will do\n- Count\n\n- Report\n\n"
        "We welcome everyone."
    )


def test_lever_keeps_asking_until_a_page_is_empty() -> None:
    first = [lever_posting(f"id-{n}") for n in range(3)]
    second = [lever_posting(f"id-{n}") for n in range(3, 5)]
    client = ScriptedClient(
        {LEVER_URL: first, f"{LEVER_URL}?skip=3": second, f"{LEVER_URL}?skip=5": []}
    )
    result = lever.fetch(client, board("lever", "exampleco"))
    assert [posting.external_id for posting in result.postings] == [f"id-{n}" for n in range(5)]
    assert len(client.calls) == 3


def test_lever_empty_board_needs_no_follow_up() -> None:
    client = ScriptedClient({LEVER_URL: []})
    assert lever.fetch(client, board("lever", "exampleco")).postings == ()
    assert len(client.calls) == 1


def test_lever_a_failed_follow_up_fails_the_read() -> None:
    failure = FetchError(ErrorKind.HTTP_ERROR, "HTTP 503 after every attempt", 503)
    client = ScriptedClient({LEVER_URL: [lever_posting()], f"{LEVER_URL}?skip=1": failure})
    with pytest.raises(FetchError) as caught:
        lever.fetch(client, board("lever", "exampleco"))
    assert caught.value.kind is ErrorKind.HTTP_ERROR


def test_lever_a_board_that_never_ends_is_incomplete() -> None:
    class Endless(ScriptedClient):
        def get_page(self, url: str, params: Any = None, *, etag: str | None = None) -> Page:
            self.calls.append((url, dict(params or {})))
            return Page([lever_posting(f"id-{len(self.calls)}")])

    client = Endless()
    with pytest.raises(FetchError) as caught:
        lever.fetch(client, board("lever", "exampleco"))
    assert caught.value.kind is ErrorKind.INCOMPLETE
    assert len(client.calls) == 1 + lever.MAX_FOLLOW_UPS


def test_lever_a_board_that_ignores_skip_is_incomplete_at_once() -> None:
    # The same postings again: the follow-up proves nothing about the end of the board.
    page = [lever_posting("id-1"), lever_posting("id-2")]
    client = ScriptedClient({LEVER_URL: page, f"{LEVER_URL}?skip=2": page})
    with pytest.raises(FetchError) as caught:
        lever.fetch(client, board("lever", "exampleco"))
    assert caught.value.kind is ErrorKind.INCOMPLETE
    assert "already sent" in caught.value.detail
    assert len(client.calls) == 2


def test_lever_one_short_page_of_repeats_is_allowed() -> None:
    # A posting added between two requests pushes the last one into the next page.
    first = [lever_posting(f"id-{n}") for n in range(3)]
    client = ScriptedClient(
        {LEVER_URL: first, f"{LEVER_URL}?skip=3": [first[-1]], f"{LEVER_URL}?skip=4": []}
    )
    result = lever.fetch(client, board("lever", "exampleco"))
    # The repeat is the same posting, not a duplicate in the feed, so it is
    # dropped here and no duplicate warning follows. Paging counts every
    # posting received, the repeat included.
    assert [posting.external_id for posting in result.postings] == ["id-0", "id-1", "id-2"]
    assert [call[1].get("skip") for call in client.calls] == [None, "3", "4"]


def test_lever_duplicates_within_a_page_are_kept_for_the_warning() -> None:
    page = [lever_posting("id-0"), lever_posting("id-0"), lever_posting("id-1")]
    client = ScriptedClient({LEVER_URL: page, f"{LEVER_URL}?skip=3": []})
    result = lever.fetch(client, board("lever", "exampleco"))
    assert [posting.external_id for posting in result.postings] == ["id-0", "id-0", "id-1"]


def test_lever_a_second_page_of_repeats_is_incomplete() -> None:
    first = [lever_posting(f"id-{n}") for n in range(4)]
    client = ScriptedClient(
        {
            LEVER_URL: first,
            f"{LEVER_URL}?skip=4": [first[3]],
            f"{LEVER_URL}?skip=5": [first[2]],
        }
    )
    with pytest.raises(FetchError) as caught:
        lever.fetch(client, board("lever", "exampleco"))
    assert caught.value.kind is ErrorKind.INCOMPLETE


def test_lever_eu_boards_use_the_eu_host_and_their_own_ids() -> None:
    client = ScriptedClient({LEVER_EU_URL: [lever_posting("abc")], f"{LEVER_EU_URL}?skip=1": []})
    of = board("lever", "exampleco", region="eu")
    assert lever.api_host(of) == "api.eu.lever.co"
    (posting,) = lever.fetch(client, of).postings
    assert posting.posting_id == "lever.eu:exampleco:abc"


def test_lever_site_names_keep_their_case_in_the_address() -> None:
    url = "https://api.lever.co/v0/postings/ExampleCo"
    client = ScriptedClient({url: []})
    lever.fetch(client, board("lever", "ExampleCo"))
    assert client.calls[0][0] == url


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("on-site", "onsite"),
        ("onsite", "onsite"),
        ("Remote", "remote"),
        ("hybrid", "hybrid"),
        ("unspecified", None),
        (None, None),
    ],
)
def test_lever_workplace_types(value: Any, expected: str | None) -> None:
    item = lever_posting(workplaceType=value)
    client = ScriptedClient({LEVER_URL: [item], f"{LEVER_URL}?skip=1": []})
    (posting,) = lever.fetch(client, board("lever", "exampleco")).postings
    assert posting.workplace_type == expected


def test_lever_falls_back_to_html_and_summarizes_salary() -> None:
    item = lever_posting(
        descriptionPlain="",
        additionalPlain=None,
        salaryRange={"currency": "FRD", "interval": "per-hour-wage", "min": 40, "max": 50},
        salaryDescriptionPlain="Plus  a\nbonus.",
    )
    client = ScriptedClient({LEVER_URL: [item], f"{LEVER_URL}?skip=1": []})
    (posting,) = lever.fetch(client, board("lever", "exampleco")).postings
    assert posting.description_text.startswith("We count things.\n\nYou will count them too.")
    assert posting.description_text.endswith("We welcome everyone.")
    assert posting.compensation == "FRD 40 to 50 per-hour-wage; Plus a bonus."


@pytest.mark.parametrize(
    "response",
    [
        {"ok": False, "error": "Document not found"},
        ["not a posting"],
        [lever_posting(id=None)],
        [lever_posting(text="")],
        [{"id": "x", "text": "Analyst"}],
        [lever_posting(categories="Data")],
        [lever_posting(categories={"allLocations": "Springfield"})],
        [lever_posting(categories={"location": ["Springfield"]})],
        [lever_posting(lists={"text": "What you will do"})],
        [lever_posting(lists=["What you will do"])],
        [lever_posting(descriptionPlain=["We count things."])],
        [lever_posting(workplaceType=True)],
        [lever_posting(salaryRange={"min": "40", "max": 50})],
    ],
)
def test_lever_malformed_response_fails_the_whole_read(response: Any) -> None:
    client = ScriptedClient({LEVER_URL: response, f"{LEVER_URL}?skip=1": []})
    with pytest.raises(FetchError) as caught:
        lever.fetch(client, board("lever", "exampleco"))
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


# --- Ashby --------------------------------------------------------------------


def test_ashby_reads_the_board_in_one_request() -> None:
    client = ScriptedClient({ASHBY_URL: {"apiVersion": "1", "jobs": [ashby_job()]}})
    result = ashby.fetch(client, board("ashby", "ExampleCo"))
    assert client.calls == [(ASHBY_URL, {"includeCompensation": "true"})]
    (posting,) = result.postings
    assert posting.posting_id == "ashby:exampleco:22222222-aaaa-4bbb-8ccc-000000000001"
    assert posting.title == "Research Engineer"
    assert posting.location == "Springfield"
    assert posting.locations == ("Springfield", "Shelbyville")
    assert posting.country == "Freedonia"
    assert posting.workplace_type == "hybrid"
    assert posting.employment_type == "FullTime"
    assert posting.department == "Research"
    assert posting.team == "Models"
    assert posting.compensation == "F$40 to F$50 per hour"
    assert posting.description_text == "Study things."
    assert posting.is_listed is True
    assert posting.vendor_date == datetime(2026, 1, 2, 8, tzinfo=UTC)
    assert posting.apply_url == posting.url + "/application"


def test_ashby_falls_back_to_the_link_when_the_id_field_is_missing() -> None:
    client = ScriptedClient({ASHBY_URL: {"jobs": [ashby_job(None)]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.external_id == "22222222-aaaa-4bbb-8ccc-00000000ffff"


def test_ashby_unlisted_postings_are_kept_and_flagged() -> None:
    jobs = [ashby_job("a"), ashby_job("b", isListed=False)]
    client = ScriptedClient({ASHBY_URL: {"jobs": jobs}})
    listed, unlisted = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert (listed.is_listed, unlisted.is_listed) == (True, False)


def test_ashby_hybrid_is_not_mistaken_for_remote() -> None:
    # "isRemote" is true for hybrid jobs too, so it is never used.
    job = ashby_job(workplaceType=None, isRemote=True)
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.workplace_type is None


def test_ashby_falls_back_to_the_link_only_when_it_ends_in_an_id() -> None:
    job = ashby_job(None, jobUrl="https://jobs.ashbyhq.com/ExampleCo/apply")
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    with pytest.raises(FetchError) as caught:
        ashby.fetch(client, board("ashby", "ExampleCo"))
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


@pytest.mark.parametrize(
    ("shown", "expected"),
    [
        (True, "F$40 to F$50 per hour"),
        (False, None),
        (None, None),
        ("missing", None),
        # Another type is not a yes, and does not fail the read either.
        ("true", None),
        ("", None),
        (1, None),
    ],
)
def test_ashby_shows_compensation_only_where_the_company_does(
    shown: Any, expected: str | None
) -> None:
    # The flag is undocumented; without it, compensation counts as not shown
    # (SPEC.md, assumption A37).
    job = ashby_job(shouldDisplayCompensationOnJobPostings=shown)
    if shown == "missing":
        del job["shouldDisplayCompensationOnJobPostings"]
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.compensation == expected


def test_ashby_uses_html_when_plain_text_is_missing() -> None:
    job = ashby_job(descriptionPlain=None, descriptionHtml="<p>Study <i>hard</i> things.</p>")
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.description_text == "Study hard things."


def test_ashby_reads_the_html_so_inline_images_stay_out() -> None:
    # The plain text holds each inline image in full, as base64 text.
    image = "data:image/png;base64," + "A" * 4000
    job = ashby_job(
        descriptionHtml=f'<p>Study things.</p><p><img src="{image}"></p>',
        descriptionPlain=f"Study things.\n\n[{image}]",
    )
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.description_text == "Study things."


def test_ashby_reads_the_html_before_the_plain_text() -> None:
    # The plain text spells out each link's address; the HTML keeps it out.
    job = ashby_job(
        descriptionHtml='<p>Apply <a href="https://jobs.example.com/x">here</a>.</p>',
        descriptionPlain="Apply here (https://jobs.example.com/x).",
    )
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.description_text == "Apply here."


def test_ashby_plain_text_fallback_drops_inline_images() -> None:
    job = ashby_job(
        descriptionHtml=None,
        descriptionPlain="Study [data:image/png;base64,AAAA] things.",
    )
    client = ScriptedClient({ASHBY_URL: {"jobs": [job]}})
    (posting,) = ashby.fetch(client, board("ashby", "ExampleCo")).postings
    assert posting.description_text == "Study things."


@pytest.mark.parametrize(
    "response",
    [
        [],
        {"apiVersion": "1"},
        {"jobs": "none"},
        {"jobs": ["not a job"]},
        {"jobs": [{"title": "No ID and no link"}]},
        {"jobs": [ashby_job(title=None)]},
        {"jobs": [{"id": "x", "title": "No description field"}]},
        {"jobs": [ashby_job(descriptionHtml=7)]},
        {"jobs": [ashby_job(isListed="no")]},
        {"jobs": [ashby_job(secondaryLocations={"location": "Shelbyville"})]},
        {"jobs": [ashby_job(secondaryLocations=["Shelbyville"])]},
        {"jobs": [ashby_job(address="Springfield")]},
        {"jobs": [ashby_job(compensation="F$40 to F$50")]},
        {"jobs": [ashby_job(publishedAt=1767225600)]},
    ],
)
def test_ashby_malformed_response_fails_the_whole_read(response: Any) -> None:
    client = ScriptedClient({ASHBY_URL: response})
    with pytest.raises(FetchError) as caught:
        ashby.fetch(client, board("ashby", "ExampleCo"))
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


# --- All three ----------------------------------------------------------------


def test_every_adapter_reads_from_an_allowed_host() -> None:
    from job_ledger.web.http import ALLOWED_HOSTS

    hosts = {
        ADAPTERS["greenhouse"].api_host(board("greenhouse")),
        ADAPTERS["lever"].api_host(board("lever")),
        ADAPTERS["lever"].api_host(board("lever", region="eu")),
        ADAPTERS["ashby"].api_host(board("ashby")),
    }
    assert hosts == set(ALLOWED_HOSTS)


def test_adapters_only_ask_the_client_to_read() -> None:
    # Adapters depend on a client that has nothing but get_json.
    for client, module, of in (
        (ScriptedClient({GREENHOUSE_URL: greenhouse_board()}), greenhouse, board()),
        (ScriptedClient({LEVER_URL: []}), lever, board("lever", "exampleco")),
        (ScriptedClient({ASHBY_URL: {"jobs": []}}), ashby, board("ashby", "ExampleCo")),
    ):
        module.fetch(client, of)
        assert all(url.startswith("https://") for url, _ in client.calls)


# --- Conditional reads (HTTP 304) ------------------------------------------------

STORED = Validator('W/"v1"', items=1)


@pytest.mark.parametrize(
    ("adapter", "url", "answer"),
    [
        (greenhouse, GREENHOUSE_URL, greenhouse_board(greenhouse_job())),
        (ashby, ASHBY_URL, {"jobs": [ashby_job()]}),
    ],
)
def test_a_complete_read_hands_back_its_etag(adapter: Any, url: str, answer: Any) -> None:
    token = url.rsplit("/", 2)[-2] if adapter is greenhouse else url.rsplit("/", 1)[-1]
    client = ScriptedClient({url: answer}, etags={url: 'W/"v1"'})
    result = adapter.fetch(client, board(adapter.__name__.rsplit(".", 1)[-1], token))
    assert result.validator == Validator('W/"v1"')
    assert not result.not_modified
    assert client.sent_etags == [None]


@pytest.mark.parametrize(
    ("adapter", "url"),
    [(greenhouse, GREENHOUSE_URL), (ashby, ASHBY_URL)],
)
def test_an_unchanged_board_costs_one_empty_answer(adapter: Any, url: str) -> None:
    token = url.rsplit("/", 2)[-2] if adapter is greenhouse else url.rsplit("/", 1)[-1]
    client = ScriptedClient({url: NOT_MODIFIED})
    stored = Validator('W/"v1"')
    result = adapter.fetch(client, board(adapter.__name__.rsplit(".", 1)[-1], token), stored)
    assert (result.not_modified, result.postings, result.validator) == (True, (), stored)
    assert client.sent_etags == ['W/"v1"']


@pytest.mark.parametrize("adapter", [greenhouse, ashby, lever])
def test_an_etag_from_an_older_way_of_reading_is_not_sent(adapter: Any) -> None:
    name = adapter.__name__.rsplit(".", 1)[-1]
    url = {"greenhouse": GREENHOUSE_URL, "ashby": ASHBY_URL, "lever": LEVER_URL}[name]
    token = {"greenhouse": "exampleco", "ashby": "ExampleCo", "lever": "exampleco"}[name]
    answer = {
        "greenhouse": greenhouse_board(),
        "ashby": {"jobs": []},
        "lever": [],
    }[name]
    client = ScriptedClient({url: answer})
    old = Validator('W/"v1"', items=0, version=READ_VERSION + ".old")
    result = adapter.fetch(client, board(name, token), old)
    assert client.sent_etags == [None]
    assert not result.not_modified


def test_lever_keeps_the_size_of_its_first_response() -> None:
    second = "11111111-aaaa-4bbb-8ccc-000000000002"
    client = ScriptedClient(
        {
            LEVER_URL: [lever_posting(), lever_posting(second)],
            f"{LEVER_URL}?skip=2": [],
        },
        etags={LEVER_URL: '"v1"'},
    )
    result = lever.fetch(client, board("lever", "exampleco"))
    assert result.validator == Validator('"v1"', items=2)


def test_lever_proves_an_unchanged_board_complete_with_one_follow_up() -> None:
    client = ScriptedClient({LEVER_URL: NOT_MODIFIED, f"{LEVER_URL}?skip=1": []})
    result = lever.fetch(client, board("lever", "exampleco"), STORED)
    assert (result.not_modified, result.validator) == (True, STORED)
    assert [call[1].get("skip") for call in client.calls] == [None, "1"]
    assert client.sent_etags == ['W/"v1"', None]


def test_lever_reads_a_board_again_when_more_follows_an_unchanged_first_page() -> None:
    second = "11111111-aaaa-4bbb-8ccc-000000000002"

    class Changed(ScriptedClient):
        def get_page(self, url: str, params: Any = None, *, etag: str | None = None) -> Page:
            if etag is not None and "skip" not in (params or {}):
                self.calls.append((url, dict(params or {})))
                self.sent_etags.append(etag)
                self.requests_sent += 1
                return Page(None, etag, not_modified=True)
            return super().get_page(url, params, etag=etag)

    client = Changed(
        {
            LEVER_URL: [lever_posting(), lever_posting(second)],
            f"{LEVER_URL}?skip=1": [lever_posting(second)],
            f"{LEVER_URL}?skip=2": [],
        },
        etags={LEVER_URL: '"v2"'},
    )
    result = lever.fetch(client, board("lever", "exampleco"), STORED)
    assert not result.not_modified
    assert len(result.postings) == 2
    assert result.validator == Validator('"v2"', items=2)
    assert client.sent_etags == ['W/"v1"', None, None, None]


def test_lever_sends_no_etag_without_the_size_of_the_first_response() -> None:
    client = ScriptedClient({LEVER_URL: []})
    lever.fetch(client, board("lever", "exampleco"), Validator('"v1"'))
    assert client.sent_etags == [None]


@pytest.mark.parametrize("name", sorted(ADAPTERS))
def test_every_adapter_names_the_path_robots_txt_is_checked_against(name: str) -> None:
    adapter = ADAPTERS[name]
    path = adapter.board_path(board(name, "Example Co/1"))
    assert path.startswith("/")
    assert "Example%20Co%2F1" in path, "the token is escaped as in the request"


def test_lever_keeps_no_etag_when_the_board_ran_past_its_first_response() -> None:
    # A later 304 would vouch only for the first response, so postings on the
    # later pages could never be closed.
    second = "11111111-aaaa-4bbb-8ccc-000000000002"
    client = ScriptedClient(
        {
            LEVER_URL: [lever_posting()],
            f"{LEVER_URL}?skip=1": [lever_posting(second)],
            f"{LEVER_URL}?skip=2": [],
        },
        etags={LEVER_URL: '"v1"'},
    )
    result = lever.fetch(client, board("lever", "exampleco"))
    assert len(result.postings) == 2
    assert result.validator is None
