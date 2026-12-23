"""Reading a posting's public application form (SPEC.md A27 and A103).

The form is invented, in the shape Greenhouse documents. Nothing reaches the network.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from fakes import ScriptedClient
from job_ledger.applying import forms
from job_ledger.applying.forms import MAX_REQUESTS, FormReader, fetch_form
from job_ledger.models import ErrorKind, FetchError
from job_ledger.web.http import DEFAULT_USER_AGENT, Limits, PolicyError
from test_http import make_client

URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/7"


def ask(label: str, *types: str, required: bool = False, names: Any = None, **more: Any) -> Any:
    names = names or [f"question_{n}" for n, _ in enumerate(types)]
    fields = [{"name": name, "type": kind, **more} for name, kind in zip(names, types, strict=True)]
    return {"required": required, "label": label, "fields": fields}


FORM = {
    "id": 7,
    "questions": [
        ask("First Name", "input_text", required=True, names=["first_name"]),
        ask("Resume", "input_file", "textarea", required=True, names=["resume", "resume_text"]),
        ask("Tell us about a &amp; b <b>you</b> built", "textarea", required=True),
        ask("Tracking", "input_hidden"),
        ask(
            "Which office?",
            "multi_value_single_select",
            values=[{"value": 1, "label": "Harbor City"}, {"value": 2, "label": "Springfield"}],
        ),
        ask("What salary do you expect?", "input_text"),
    ],
    "location_questions": [
        ask("Location", "input_text", required=True, names=["location"]),
        ask("Latitude", "input_hidden", names=["latitude"]),
    ],
    "compliance": [{"type": "eeoc", "anything": "SENTINEL"}],
    "demographic_questions": {"header": "SENTINEL", "questions": [{"label": "SENTINEL"}]},
    "data_compliance": [],
}


def test_a_form_is_read_in_its_order_without_hidden_fields() -> None:
    client = ScriptedClient({URL: FORM})
    found = fetch_form(client, "exampleco", "7")
    assert client.calls == [(URL, {"questions": "true"})]
    assert [(item.label, item.category, item.required) for item in found] == [
        ("First Name", "contact", True),
        ("Resume", "upload", True),
        ("Tell us about a & b you built", "draft", True),
        ("Which office?", "choice", False),
        ("What salary do you expect?", "sensitive", False),
        ("Location", "contact", True),
        ("Equal-opportunity questions (the form's own section)", "sensitive", False),
        ("Demographic questions (the form's own section)", "sensitive", False),
    ]
    assert found[1].field_type == "input_file"
    assert found[3].options == ("Harbor City", "Springfield")


def test_help_text_that_a_form_shows_is_sorted_with_its_label() -> None:
    form = {
        "questions": [
            {**ask("Anything else?", "textarea"), "description": "<p>State your <b>salary</b></p>"},
            {**ask("Anything else?", "textarea"), "description": None},
            ask("\x01", "textarea"),
        ]
    }
    found = fetch_form(ScriptedClient({URL: form}), "exampleco", "7")
    assert [(item.label, item.category) for item in found] == [
        ("Anything else? (State your salary)", "sensitive"),
        ("Anything else?", "draft"),
        ("(no label)", "sensitive"),
    ]


def test_the_address_is_quoted() -> None:
    assert forms.form_path("a/b", "7?x") == "/v1/boards/a%2Fb/jobs/7%3Fx"


@pytest.mark.parametrize(
    "form",
    [
        [],
        {"id": 7},
        {"questions": None},
        {"questions": ["Why?"]},
        {"questions": [{"label": "Why?"}]},
        {"questions": [{"fields": []}]},
        {"questions": [ask("Why?", "signature_pad")]},
        {"questions": [ask("Why?", "pasted")]},
        {"questions": [ask("Why?", "section")]},
        {"questions": [ask("Why?", "input_text")] * 61},
        {"questions": [], "location_questions": {}},
        {"questions": [ask("Which?", "multi_value_single_select", values={"a": 1})]},
    ],
)
def test_a_form_that_is_not_as_documented_is_an_error_not_a_guess(form: Any) -> None:
    with pytest.raises(FetchError) as caught:
        fetch_form(ScriptedClient({URL: form}), "exampleco", "7")
    assert caught.value.kind is ErrorKind.INVALID_RESPONSE


# --- politeness --------------------------------------------------------------------------


def reader(robots: httpx.Response) -> tuple[FormReader, list[httpx.Request]]:
    def handler(request: httpx.Request) -> httpx.Response:
        return robots if request.url.path == "/robots.txt" else httpx.Response(200, json=FORM)

    client, _, seen = make_client(handler, limits=Limits(max_requests=5))
    return FormReader(user_agent=DEFAULT_USER_AGENT, client=client), seen


def test_robots_txt_is_read_once_and_every_request_is_a_get() -> None:
    source, seen = reader(httpx.Response(200, text="User-agent: *\nDisallow: /private\n"))
    source.read("exampleco", "7")
    source.read("exampleco", "8")
    assert [(request.method, request.url.path) for request in seen] == [
        ("GET", "/robots.txt"),
        ("GET", "/v1/boards/exampleco/jobs/7"),
        ("GET", "/v1/boards/exampleco/jobs/8"),
    ]
    assert all("cookie" not in request.headers for request in seen)
    source.close()


@pytest.mark.parametrize(
    "robots",
    [httpx.Response(200, text="User-agent: *\nDisallow: /v1/boards/\n"), httpx.Response(500)],
)
def test_a_form_that_robots_txt_does_not_allow_is_not_asked_for(robots: httpx.Response) -> None:
    source, seen = reader(robots)
    for _ in range(2):
        with pytest.raises(FetchError) as caught:
            source.read("exampleco", "7")
        assert caught.value.kind is ErrorKind.ROBOTS
    assert {request.url.path for request in seen} == {"/robots.txt"}


def test_the_client_can_send_nothing_but_a_get_to_the_form_host() -> None:
    source = FormReader(user_agent=DEFAULT_USER_AGENT)
    client = source._client
    assert client.limits.max_requests == MAX_REQUESTS
    assert client._allowed_hosts == {"boards-api.greenhouse.io"}
    for method, url in (
        ("POST", URL),
        ("PUT", URL),
        ("GET", "https://boards.greenhouse.io/exampleco/jobs/7"),
        ("GET", "https://api.lever.co/v0/postings/exampleco"),
    ):
        with pytest.raises(PolicyError):
            client._client.request(method, url)
    source.close()
