"""The Claude API transport, against the real SDK and a fake HTTP layer.

Every answer here is invented and comes from ``httpx2.MockTransport``: no
request leaves this machine, and conftest.py fails any test that tries.
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import pytest

from job_ledger.claude.client import API_BASE_URL, AnthropicTransport, classify
from job_ledger.claude.messages import (
    ApiFailure,
    ApiFailureKind,
    Citation,
    ModelReply,
    ModelRequest,
    TextPiece,
    Usage,
    check_api_key,
    check_sdk_environment,
)
from job_ledger.errors import ConfigError
from job_ledger.matching.matcher import OUTPUT_SCHEMA, build_request, prompt_prefix
from job_ledger.matching.preferences import parse_preferences
from job_ledger.matching.rules import PostingText

KEY = "sk-ant-test-" + "x" * 12
PROFILE = "# Profile for matching\n\n- Invented profile line SENTINEL-PROFILE\n"
PREFERENCES = parse_preferences(
    '[search]\nemployment_types = ["internship"]\nseasons = ["Summer 2027"]\n'
    '[roles]\nfamilies = ["Software engineering"]\n'
    '[locations]\ncountry = "US"\n'
)
POSTING = PostingText(
    title="Software Engineering Intern",
    location="Springfield",
    locations=("Springfield",),
    description="Build the example service. SENTINEL-POSTING",
)
API_TEXT = "SENTINEL-API-TEXT"
NOT_SENT = (
    "temperature",
    "top_p",
    "top_k",
    "thinking",
    "fallbacks",
    "tool_choice",
    "inference_geo",
)

Handler = Callable[[httpx2.Request], httpx2.Response]


def request() -> ModelRequest:
    return build_request("claude-opus-5-5", prompt_prefix(PROFILE, PREFERENCES), POSTING)


class Recorder:
    """A fake HTTP layer: records each request and answers with ``answer``."""

    def __init__(self, answer: Handler) -> None:
        self.answer = answer
        self.seen: list[httpx2.Request] = []

    def __call__(self, sent: httpx2.Request) -> httpx2.Response:
        self.seen.append(sent)
        return self.answer(sent)

    def body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.seen[index].content)


def transport_for(
    handler: Handler, api_key: str = KEY, *, count_retries: int = 0
) -> AnthropicTransport:
    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return AnthropicTransport(api_key, count_retries=count_retries, http_client=client)


def message(
    content: list[dict[str, Any]] | None = None,
    *,
    stop_reason: str | None = "end_turn",
    stop_details: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
) -> Handler:
    def answer(sent: httpx2.Request) -> httpx2.Response:
        if sent.url.path.endswith("/count_tokens"):
            return httpx2.Response(200, json={"input_tokens": 5_000})
        body = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": '{"outcome": "match"}'}]
            if content is None
            else content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "stop_details": stop_details,
            "usage": usage or {"input_tokens": 10, "output_tokens": 20},
        }
        return httpx2.Response(200, json=body, headers={"request-id": "req_test_ok"})

    return answer


def error(status: int, kind: str, text: str, code: str | None = None) -> Handler:
    def answer(sent: httpx2.Request) -> httpx2.Response:
        detail: dict[str, Any] = {"type": kind, "message": f"{text} {API_TEXT}"}
        if code:
            detail["details"] = {"error_code": code}
        return httpx2.Response(
            status,
            json={"type": "error", "error": detail, "request_id": "req_test_error"},
            headers={"request-id": "req_test_error"},
        )

    return answer


def test_the_request_body_holds_only_what_the_plan_names() -> None:
    recorder = Recorder(message())
    transport_for(recorder).create(request())
    sent = recorder.seen[0]
    assert (sent.method, sent.url.scheme, sent.url.host, sent.url.path) == (
        "POST",
        "https",
        "api.anthropic.com",
        "/v1/messages",
    )
    body = recorder.body()
    assert set(body) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert not set(NOT_SENT) & set(body)
    assert body["model"] == "claude-opus-5-5"
    assert body["max_tokens"] == 4_000
    assert body["output_config"] == {
        "effort": "low",
        "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
    }
    # The cache marker is on the last system block only.
    assert ["cache_control" in block for block in body["system"]] == [False, False, True]
    assert body["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "SENTINEL-PROFILE" in body["system"][-1]["text"]
    assert body["messages"] == [{"role": "user", "content": request().messages[0]["content"]}]
    assert "anthropic-version" in sent.headers


def sent_keys(sent: httpx2.Request) -> list[str]:
    """Every credential a request carries. SDK 2.x sends an API key as a bearer token."""
    return [*sent.headers.get_list("authorization"), *sent.headers.get_list("x-api-key")]


def test_the_key_is_sent_once_in_the_authorization_header() -> None:
    recorder = Recorder(message())
    transport_for(recorder).create(request())
    assert sent_keys(recorder.seen[0]) == [f"Bearer {KEY}"]
    assert KEY not in recorder.seen[0].content.decode("utf-8")


def test_the_environment_cannot_redirect_the_key_or_swap_the_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://other.example.com")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-other-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "other-token")
    monkeypatch.setenv("ANTHROPIC_PROFILE", "other-profile")
    recorder = Recorder(message())
    transport_for(recorder).create(request())
    sent = recorder.seen[0]
    assert sent.url.host == "api.anthropic.com"
    assert API_BASE_URL == "https://api.anthropic.com"
    assert sent_keys(sent) == [f"Bearer {KEY}"]


def test_custom_headers_from_the_environment_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer sk-ant-other-key")
    with pytest.raises(ConfigError, match="ANTHROPIC_CUSTOM_HEADERS") as caught:
        transport_for(message())
    assert "sk-ant-other-key" not in str(caught.value)
    with pytest.raises(ConfigError, match="ANTHROPIC_CUSTOM_HEADERS"):
        check_sdk_environment()
    with pytest.raises(ConfigError, match="ANTHROPIC_CUSTOM_HEADERS"):
        check_sdk_environment({"ANTHROPIC_CUSTOM_HEADERS": "X-Api-Key: other"})
    check_sdk_environment({"ANTHROPIC_CUSTOM_HEADERS": ""})
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "  ")
    check_sdk_environment()
    recorder = Recorder(message())
    transport_for(recorder).create(request())
    assert sent_keys(recorder.seen[0]) == [f"Bearer {KEY}"]


def test_count_tokens_sends_the_same_body_without_max_tokens() -> None:
    recorder = Recorder(message())
    transport = transport_for(recorder)
    assert transport.count_tokens(request()) == 5_000
    transport.create(request())
    counted, created = recorder.body(0), recorder.body(1)
    assert recorder.seen[0].url.path == "/v1/messages/count_tokens"
    assert sent_keys(recorder.seen[0]) == [f"Bearer {KEY}"]
    assert counted == {key: value for key, value in created.items() if key != "max_tokens"}


def test_thinking_blocks_are_skipped_and_every_usage_field_is_read() -> None:
    usage = {
        "input_tokens": 1_800,
        "output_tokens": 600,
        "cache_creation_input_tokens": 3_500,
        "cache_read_input_tokens": 250,
        "cache_creation": {"ephemeral_5m_input_tokens": 3_000, "ephemeral_1h_input_tokens": 400},
    }
    content = [
        {"type": "thinking", "thinking": "", "signature": "invented"},
        {"type": "text", "text": '{"outcome": '},
        {"type": "text", "text": '"match"}'},
    ]
    reply = transport_for(message(content, usage=usage)).create(request())
    assert reply == ModelReply(
        stop_reason="end_turn",
        text='{"outcome": "match"}',
        usage=Usage(
            input_tokens=1_800,
            output_tokens=600,
            cache_write_5m=3_000,
            cache_write_1h=400,
            cache_write_unsplit=100,
            cache_read=250,
        ),
        request_id="req_test_ok",
        refusal_category=None,
        pieces=(TextPiece('{"outcome": '), TextPiece('"match"}')),
    )
    assert reply.usage.cache_write == 3_500


def test_citations_come_back_with_the_text_block_they_support() -> None:
    place = {"document_index": 1, "document_title": "Invented", "file_id": None}
    cited = {
        "type": "char_location",
        "cited_text": "It builds maps.",
        "start_char_index": 5,
        "end_char_index": 20,
        **place,
    }
    page = {
        "type": "page_location",
        "cited_text": "Another kind.",
        "start_page_number": 1,
        "end_page_number": 2,
        **place,
    }
    content = [
        {"type": "text", "text": "- "},
        {"type": "text", "text": "The company builds maps.", "citations": [cited, page]},
        {"type": "text", "text": "\n", "citations": None},
    ]
    reply = transport_for(message(content)).create(request())
    assert reply.text == "- The company builds maps.\n"
    assert reply.pieces == (
        TextPiece("- "),
        # A kind of citation this program does not ask for is left out.
        TextPiece("The company builds maps.", (Citation(1, "It builds maps.", 5, 20),)),
        TextPiece("\n"),
    )
    assert "maps" not in repr(reply)


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        # A cache write with no split by lifetime.
        (
            {"input_tokens": 5, "output_tokens": 6, "cache_creation_input_tokens": 500},
            Usage(input_tokens=5, output_tokens=6, cache_write_unsplit=500),
        ),
        # No cache fields at all.
        ({"input_tokens": 5, "output_tokens": 6}, Usage(input_tokens=5, output_tokens=6)),
        (
            {
                "input_tokens": 5,
                "output_tokens": 6,
                "cache_creation_input_tokens": None,
                "cache_read_input_tokens": None,
                "cache_creation": None,
            },
            Usage(input_tokens=5, output_tokens=6),
        ),
    ],
)
def test_usage_without_a_split(usage: dict[str, Any], expected: Usage) -> None:
    assert transport_for(message(usage=usage)).create(request()).usage == expected


def test_the_region_the_usage_reports_is_kept() -> None:
    usage = {"input_tokens": 5, "output_tokens": 6, "inference_geo": "us"}
    reply = transport_for(message(usage=usage)).create(request())
    assert reply.usage == Usage(input_tokens=5, output_tokens=6, inference_geo="us")


def overloaded_then(answer: Handler) -> Recorder:
    """Answer 529 to the first request, then as ``answer`` does."""

    def respond(sent: httpx2.Request) -> httpx2.Response:
        if len(recorder.seen) == 1:
            # retry-after-ms keeps the SDK's wait before a retry to 1 ms.
            return httpx2.Response(
                529,
                json={"type": "error", "error": {"type": "overloaded_error", "message": API_TEXT}},
                headers={"retry-after-ms": "1"},
            )
        return answer(sent)

    recorder = Recorder(respond)
    return recorder


@pytest.mark.parametrize(
    "failure",
    [
        lambda sent: httpx2.Response(529, headers={"retry-after-ms": "1"}),
        lambda sent: httpx2.Response(429, headers={"retry-after-ms": "1"}),
        lambda sent: httpx2.Response(500, headers={"retry-after-ms": "1"}),
    ],
)
def test_a_model_call_is_sent_once_even_when_the_sdk_would_retry(
    failure: Handler,
) -> None:
    # Each attempt could be billed, but the run records one call: no resend.
    recorder = Recorder(failure)
    with pytest.raises(ApiFailure) as caught:
        transport_for(recorder, count_retries=2).create(request())
    assert caught.value.kind is ApiFailureKind.UNAVAILABLE
    assert len(recorder.seen) == 1


def test_a_model_call_that_times_out_is_not_sent_again() -> None:
    def slow(sent: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=sent)

    recorder = Recorder(slow)
    with pytest.raises(ApiFailure) as caught:
        transport_for(recorder, count_retries=2).create(request())
    assert caught.value.kind is ApiFailureKind.UNAVAILABLE
    assert caught.value.http_status is None
    assert len(recorder.seen) == 1


def test_a_token_count_is_free_so_it_is_retried() -> None:
    recorder = overloaded_then(message())
    assert transport_for(recorder, count_retries=2).count_tokens(request()) == 5_000
    assert [sent.url.path for sent in recorder.seen] == ["/v1/messages/count_tokens"] * 2


def test_the_production_transport_never_retries_a_model_call() -> None:
    # Built as wiring.make_transport builds it, with the default settings.
    recorder = overloaded_then(message())
    client = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(recorder))
    transport = AnthropicTransport(KEY, http_client=client)
    with pytest.raises(ApiFailure):
        transport.create(request())
    assert len(recorder.seen) == 1
    # A count on the same transport still retries.
    assert transport.count_tokens(request()) == 5_000
    assert len(recorder.seen) == 2


def test_a_refusal_has_its_category_and_no_text() -> None:
    reply = transport_for(
        message(
            [],
            stop_reason="refusal",
            stop_details={"type": "refusal", "category": "cyber", "explanation": API_TEXT},
        )
    ).create(request())
    assert (reply.stop_reason, reply.text, reply.refusal_category) == ("refusal", None, "cyber")
    assert API_TEXT not in repr(reply)


def test_a_refusal_without_a_category_and_a_category_on_another_stop_reason() -> None:
    unnamed = transport_for(
        message([], stop_reason="refusal", stop_details={"type": "refusal", "category": None})
    ).create(request())
    assert unnamed.refusal_category is None
    other = transport_for(
        message(stop_reason="end_turn", stop_details={"type": "refusal", "category": "bio"})
    ).create(request())
    assert other.refusal_category is None


def test_empty_content_has_no_text() -> None:
    reply = transport_for(message([], stop_reason="end_turn")).create(request())
    assert reply.text is None


@pytest.mark.parametrize(
    ("handler", "kind", "status", "sdk_error"),
    [
        (error(402, "billing_error", "Payment required."), "NO_API_CREDIT", 402, "PaymentRequiredError"),
        (
            error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or purchase credits."),
            "NO_API_CREDIT", 400, "BadRequestError",
        ),
        (error(403, "billing_error", "Billing problem."), "NO_API_CREDIT", 403, "PermissionDeniedError"),
        (
            error(400, "invalid_request_error", "You have reached your specified workspace API usage limits. You will regain access on 2027-01-01 at 00:00 UTC."),
            "CONSOLE_LIMIT_REACHED", 400, "BadRequestError",
        ),
        (
            error(400, "invalid_request_error", "You have reached your specified API usage limits. You will regain access on 2027-01-01 at 00:00 UTC."),
            "CONSOLE_LIMIT_REACHED", 400, "BadRequestError",
        ),
        (
            error(429, "rate_limit_error", "Spend limit.", "enforced_spend_limit_reached"),
            "CONSOLE_LIMIT_REACHED", 429, "EnforcedSpendLimitReachedError",
        ),
        (
            error(429, "rate_limit_error", "Spend limit.", "contract_spend_limit_reached"),
            "CONSOLE_LIMIT_REACHED", 429, "ContractSpendLimitReachedError",
        ),
        (error(401, "authentication_error", "invalid x-api-key"), "KEY_REFUSED", 401, "AuthenticationError"),
        (error(403, "permission_error", "Not allowed."), "KEY_REFUSED", 403, "PermissionDeniedError"),
        (error(429, "rate_limit_error", "Slow down."), "UNAVAILABLE", 429, "RateLimitError"),
        (
            error(429, "rate_limit_error", "Ramp.", "ramp_limit_exceeded"),
            "UNAVAILABLE", 429, "RampLimitExceededError",
        ),
        (error(408, "timeout_error", "Timed out."), "UNAVAILABLE", 408, "RequestTimeoutError"),
        (error(409, "conflict_error", "Conflict."), "UNAVAILABLE", 409, "ConflictError"),
        (error(500, "api_error", "Internal."), "UNAVAILABLE", 500, "InternalServerError"),
        (error(503, "overloaded_error", "Busy."), "UNAVAILABLE", 503, "ServiceUnavailableError"),
        (error(504, "timeout_error", "Gateway."), "UNAVAILABLE", 504, "GatewayTimeoutError"),
        (error(529, "overloaded_error", "Overloaded"), "UNAVAILABLE", 529, "OverloadedError"),
        (error(400, "invalid_request_error", "max_tokens: bad"), "REQUEST_REJECTED", 400, "BadRequestError"),
        (error(404, "not_found_error", "No such model."), "REQUEST_REJECTED", 404, "NotFoundError"),
        (error(413, "request_too_large", "Too large."), "REQUEST_REJECTED", 413, "ContentTooLargeError"),
        (error(422, "invalid_request_error", "Bad."), "REQUEST_REJECTED", 422, "UnprocessableEntityError"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("call", ["create", "count_tokens"])
def test_every_answer_in_the_table_is_classified(
    handler: Handler, kind: str, status: int, sdk_error: str, call: str
) -> None:
    transport = transport_for(handler)
    with pytest.raises(ApiFailure) as caught:
        getattr(transport, call)(request())
    failure = caught.value
    assert failure.kind is ApiFailureKind[kind]
    assert (failure.http_status, failure.request_id, failure.error_type) == (
        status,
        "req_test_error",
        sdk_error,
    )
    # Neither the failure nor its printed traceback quotes the API's message.
    assert API_TEXT not in str(failure)
    assert API_TEXT not in "".join(traceback.format_exception(failure))
    assert KEY not in "".join(traceback.format_exception(failure))


@pytest.mark.parametrize(
    "raised",
    [
        lambda sent: httpx2.ConnectError("refused", request=sent),
        lambda sent: httpx2.ReadTimeout("slow", request=sent),
        lambda sent: httpx2.RemoteProtocolError("dropped", request=sent),
    ],
)
def test_connection_failures_and_timeouts_are_unavailable(
    raised: Callable[[httpx2.Request], Exception],
) -> None:
    def answer(sent: httpx2.Request) -> httpx2.Response:
        raise raised(sent)

    with pytest.raises(ApiFailure) as caught:
        transport_for(answer).create(request())
    assert caught.value.kind is ApiFailureKind.UNAVAILABLE
    assert caught.value.http_status is None
    assert caught.value.error_type in ("APIConnectionError", "APITimeoutError")


def test_anything_else_is_a_rejected_request() -> None:
    failure = classify(ValueError(API_TEXT))
    assert failure.kind is ApiFailureKind.REQUEST_REJECTED
    assert failure.error_type == "ValueError"
    assert API_TEXT not in str(failure)
    assert classify(failure) is failure
    assert classify(httpx2.ReadError("lost")).kind is ApiFailureKind.UNAVAILABLE


def test_the_failure_text_names_the_kind_and_status_only() -> None:
    failure = ApiFailure(
        ApiFailureKind.NO_API_CREDIT, http_status=402, request_id="req_x", error_type="E"
    )
    assert str(failure) == "the Claude API request failed: no_api_credit (HTTP 402, E)"
    assert str(ApiFailure(ApiFailureKind.UNAVAILABLE)) == (
        "the Claude API request failed: unavailable"
    )


@pytest.mark.parametrize(
    "key", ["", "   ", "sk-ant-te st", "sk-ant-line\nbreak", "sk-ant-caf\u00e9"]
)
def test_an_unusable_key_is_refused_before_a_client_exists(key: str) -> None:
    with pytest.raises(ConfigError, match="ANTHROPIC_API_KEY") as caught:
        AnthropicTransport(key)
    if key.strip():
        assert key.strip() not in str(caught.value)


def test_a_key_with_surrounding_whitespace_is_trimmed() -> None:
    assert check_api_key(f"  {KEY}\n") == KEY
    recorder = Recorder(message())
    transport_for(recorder, api_key=f"{KEY}\n").create(request())
    assert sent_keys(recorder.seen[0]) == [f"Bearer {KEY}"]


def test_the_sdk_loggers_are_kept_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("anthropic", "httpx2", "httpcore2"):
        monkeypatch.setattr(logging.getLogger(name), "level", logging.DEBUG)
    transport_for(message())
    for name in ("anthropic", "httpx2", "httpcore2"):
        assert logging.getLogger(name).level == logging.WARNING


def test_tracing_is_off_whatever_the_environment_says(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    transport = transport_for(message())
    assert transport._client.open_telemetry["traces"]["enabled"] is False


def test_the_prompt_stays_out_of_reprs() -> None:
    sent = request()
    assert "SENTINEL-PROFILE" not in repr(sent)
    assert "SENTINEL-POSTING" not in repr(sent)
    reply = transport_for(message([{"type": "text", "text": API_TEXT}])).create(sent)
    assert reply.text == API_TEXT
    assert API_TEXT not in repr(reply)


def test_the_crawlers_httpx_is_still_the_real_0_29_module() -> None:
    # The SDK brings httpx2. Nothing may alias it over httpx, which the
    # polite job-board client uses.
    import httpx

    assert sys.modules["httpx"] is not sys.modules.get("httpx2")
    assert httpx.__name__ == "httpx"
    assert httpx.__version__.startswith("0.29.")
    assert httpx2.__name__ == "httpx2"
