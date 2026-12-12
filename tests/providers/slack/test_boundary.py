"""The request boundary: how a read or a change ends, judged by Slack's answer."""

import pytest
from pydantic import StrictStr

from scorch.errors import AuthenticationError, ProviderError
from scorch.providers.slack.boundary import (
    Echo,
    change,
    definitive,
    ok_response,
    read,
)
from scorch.providers.slack.payloads import SlackPayload
from scorch.providers.slack.scopes import Scope
from tests.support.secrets import assert_sanitized
from tests.support.slack import COOKIE, TOKEN, api_error, sdk_response


async def answered(value):
    """A request that returns ``value``, or raises it when it is an exception."""
    if isinstance(value, BaseException):
        raise value
    return value


class _Named(SlackPayload):
    name: StrictStr


# Reads


async def test_a_read_returns_slacks_definitive_ok_answer():
    answer = sdk_response({"ok": True, "name": "general"})
    assert await ok_response(answered(answer)) is answer
    assert (await read(answered(answer), _Named, "invalid_channel")).name == "general"


@pytest.mark.parametrize(
    "data",
    [None, [], b"private", "private", {}, {"ok": 1}, {"ok": "true"}, {"ok": None}],
)
async def test_a_read_without_a_definitive_ok_answer_is_invalid_response(data):
    with pytest.raises(ProviderError, match="invalid_response") as caught:
        await ok_response(answered(sdk_response(data)))
    assert caught.value.outcome != "refused"
    assert "private" not in str(caught.value)


@pytest.mark.parametrize("status", [201, 500, True])
async def test_a_read_answered_with_another_status_is_invalid_response(status):
    with pytest.raises(ProviderError, match="invalid_response"):
        await ok_response(answered(sdk_response({"ok": True}, status=status)))


async def test_a_malformed_answer_is_refused_with_the_models_code():
    with pytest.raises(ProviderError, match="invalid_channel") as caught:
        await read(
            answered(sdk_response({"ok": True, "name": 1})), _Named, "invalid_channel"
        )
    assert caught.value.outcome != "refused"


@pytest.mark.parametrize(
    "code",
    ["channel_not_found", "not_in_channel", "thread_not_found", "future_slack_error"],
)
async def test_a_refused_read_keeps_slacks_code_and_stops(code):
    with pytest.raises(ProviderError) as caught:
        await ok_response(answered(api_error(code)))
    assert caught.value.code == code
    # Described or not, the message names Slack's own code.
    assert code in str(caught.value)
    assert caught.value.outcome == "stopped"
    assert caught.value.fallback is None
    assert not isinstance(caught.value, AuthenticationError)
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "code", [TOKEN, COOKIE, "private-text", None, [], {}, "", "bad\ncode", "A_CODE"]
)
async def test_a_refusal_code_that_is_not_a_plain_identifier_is_unknown_error(code):
    with pytest.raises(ProviderError) as caught:
        await ok_response(answered(api_error(code)))
    assert caught.value.code == "unknown_error"
    assert_sanitized(caught.value)


async def test_a_refusal_without_a_code_is_unknown_error():
    error = api_error()
    assert isinstance(error.response.data, dict)
    error.response.data.pop("error")
    with pytest.raises(ProviderError, match="unknown_error"):
        await ok_response(answered(error))


@pytest.mark.parametrize(
    "code", ["invalid_auth", "not_authed", "token_revoked", "token_expired"]
)
async def test_refused_credentials_are_authentication_errors(code):
    with pytest.raises(AuthenticationError) as caught:
        await ok_response(answered(api_error(code)))
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("status", "code"), [(500, "http_error"), (503, "http_error"), (429, "ratelimited")]
)
async def test_a_failed_http_answer_is_named_by_scorch_not_by_its_body(status, code):
    with pytest.raises(ProviderError) as caught:
        await ok_response(answered(api_error("cant_delete_message", status=status)))
    assert caught.value.code == code


@pytest.mark.parametrize(
    "error", [TimeoutError(TOKEN), RuntimeError(COOKIE), ValueError(TOKEN)]
)
async def test_a_request_that_failed_without_an_answer_is_request_failed(error):
    with pytest.raises(ProviderError) as caught:
        await ok_response(answered(error))
    assert caught.value.code == "request_failed"
    assert caught.value.outcome != "refused"
    assert type(error).__name__ in str(caught.value)
    assert_sanitized(caught.value)


async def test_a_missing_scope_names_the_scope_the_read_needs():
    scope = Scope(scopes=("search:read",), purpose="message search")
    with pytest.raises(ProviderError) as caught:
        await ok_response(answered(api_error("missing_scope")), scope=scope)
    assert caught.value.code == "missing_scope"
    assert caught.value.outcome != "refused"
    assert "search:read" in str(caught.value)
    assert "message search" in str(caught.value)


async def test_only_the_request_is_inside_the_boundary():
    # Scorch's own failure after the answer is a bug, not a Slack failure: it
    # is not translated into a Slack error code.
    def broken(answer: _Named) -> bool:
        raise KeyError(answer.name)

    with pytest.raises(KeyError):
        await change(
            answered(sdk_response({"ok": True, "name": "general"})),
            "message_delete",
            echo=Echo(model=_Named, confirms=broken, code="invalid_delete_response"),
        )


# Changes


@pytest.mark.parametrize(
    ("capability", "code", "fallback"),
    [
        ("message_delete", "cant_delete_message", "redact"),
        ("message_delete", "message_too_old", "redact"),
        ("message_delete", "compliance_exports_prevent_deletion", "redact"),
        ("message_delete", "edit_window_closed", None),
        ("message_redact", "edit_window_closed", "delete"),
        ("message_redact", "cant_update_message", "delete"),
        ("message_redact", "is_inactive", "delete"),
        ("file_delete", "cant_delete_file", None),
    ],
)
async def test_a_definitive_refusal_continues_with_the_fallback_it_permits(
    capability, code, fallback
):
    with pytest.raises(ProviderError) as caught:
        await change(answered(api_error(code)), capability)
    assert caught.value.outcome == "refused"
    assert caught.value.fallback == fallback


@pytest.mark.parametrize(
    ("capability", "code", "reason"),
    [
        (
            "message_delete",
            "message_too_old",
            "The workspace's time limit for changing",
        ),
        (
            "message_delete",
            "edit_window_closed",
            "The workspace's time limit for changing",
        ),
        (
            "message_redact",
            "edit_window_closed",
            "The workspace's time limit for changing",
        ),
        (
            "message_delete",
            "cant_delete_message",
            "Slack refused to delete this message",
        ),
        (
            "message_redact",
            "is_inactive",
            "The channel is archived, frozen, or deleted",
        ),
    ],
)
async def test_a_refusal_explains_itself_for_the_result(capability, code, reason):
    with pytest.raises(ProviderError) as caught:
        await change(answered(api_error(code)), capability)
    assert caught.value.reason is not None
    assert caught.value.reason.startswith(reason)


@pytest.mark.parametrize(
    ("capability", "code"),
    [
        ("message_delete", "is_inactive"),
        ("message_delete", "cant_update_message"),
        ("message_redact", "cant_delete_message"),
        ("message_redact", "compliance_exports_prevent_deletion"),
        ("reaction_delete", "cant_delete_message"),
        ("file_delete", "cant_delete_message"),
    ],
)
async def test_another_changes_refusal_stops(capability, code):
    with pytest.raises(ProviderError) as caught:
        await change(answered(api_error(code)), capability)
    assert caught.value.outcome != "refused"
    assert caught.value.fallback is None


# The definitive-answer check


@pytest.mark.parametrize("ok", [True, False])
def test_definitive_returns_an_answer_with_the_expected_ok(ok):
    answer = sdk_response({"ok": ok, "error": "channel_not_found"})
    assert definitive(answer, ok=ok) is answer
    assert definitive(answer, ok=not ok) is None


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"ok": False, "error": "channel_not_found"},
        sdk_response({"ok": False, "error": "channel_not_found"}, status=500),
        sdk_response({"ok": False, "error": "ratelimited"}, status=429),
        sdk_response(b"binary"),
        sdk_response({"ok": 0, "error": "channel_not_found"}),
        sdk_response({"error": "channel_not_found"}),
    ],
)
def test_definitive_refuses_anything_but_a_definitive_answer(answer):
    assert definitive(answer, ok=False) is None
