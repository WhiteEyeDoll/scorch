import pytest

from scorch.errors import ProviderError
from scorch.providers.models import Identity
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.validation import USER_CONTENT_SUBTYPES
from scorch.providers.values import REDACTION_TEXT
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    FIRST,
    api_error,
    auth_test,
    message,
    mock_client,
    redaction_blocks,
    redaction_request,
    sdk_response,
)

SOURCE = "private source content <@U999> https://example.com/"


def updated_response(**changes):
    return sdk_response(
        {
            "ok": True,
            "channel": "C123",
            "ts": FIRST,
            "text": REDACTION_TEXT,
            "message": {"text": REDACTION_TEXT, "user": "U123"},
            **changes,
        }
    )


@pytest.mark.parametrize(
    ("channel", "user"), [("C123", "U123"), ("G123", "W123"), ("D123", "U123")]
)
async def test_redaction_clears_blocks_and_attachments_with_exact_target(channel, user):
    timestamp = "0001700000000.000001"
    client = mock_client()
    # The message is the signed-in user's, whatever form their ID takes.
    client.auth_test.return_value = auth_test(
        Identity(user_id=user, workspace_id="T123")
    )
    result = await SlackProvider(client).redact_message(
        message(timestamp, channel_id=channel, author_id=user, text=SOURCE)
    )
    assert result == "redacted"
    client.chat_update.assert_awaited_once_with(**redaction_request(channel, timestamp))
    assert SOURCE not in str(client.chat_update.await_args)
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize(
    "nested",
    [
        {},
        {"user": "U123"},
        {"text": REDACTION_TEXT},
        {
            "text": REDACTION_TEXT,
            "user": "U123",
            "ts": FIRST,
            "channel": "C123",
            "type": "message",
            "subtype": "me_message",
            "hidden": False,
            "blocks": [],
            "attachments": [],
        },
    ],
)
async def test_standard_success_can_omit_optional_nested_fields(nested):
    client = mock_client()
    client.chat_update.side_effect = None
    client.chat_update.return_value = updated_response(message=nested)

    assert await SlackProvider(client).redact_message(message()) == "redacted"


@pytest.mark.parametrize("location", ["top", "nested", "both"])
@pytest.mark.parametrize("block_id", [False, True])
async def test_marker_only_rich_text_is_a_confirmed_redaction(location, block_id):
    blocks = redaction_blocks()
    if not block_id:
        del blocks[0]["block_id"]
    data = updated_response().data
    if location in ("top", "both"):
        data["blocks"] = blocks
    if location in ("nested", "both"):
        data["message"]["blocks"] = blocks
    client = mock_client()
    client.chat_update.side_effect = None
    client.chat_update.return_value = sdk_response(data)
    assert (
        await SlackProvider(client).redact_message(message(text=SOURCE)) == "redacted"
    )
    client.chat_update.assert_awaited_once()
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize("location", ["top", "nested"])
@pytest.mark.parametrize(
    "blocks",
    [
        None,
        "",
        {},
        [None],
        redaction_blocks() * 2,
        redaction_blocks(SOURCE),
        redaction_blocks(REDACTION_TEXT + SOURCE),
        redaction_blocks(type="section"),
        redaction_blocks(extra_content=SOURCE),
        redaction_blocks(elements=[]),
        redaction_blocks(elements=[{"type": "rich_text_section", "elements": []}]),
        redaction_blocks(elements=[{"type": "image", "image_url": SOURCE}]),
        redaction_blocks(
            elements=[
                {
                    "type": "rich_text_section",
                    "elements": [
                        {"type": "text", "text": REDACTION_TEXT},
                        {"type": "text", "text": SOURCE},
                    ],
                }
            ]
        ),
        *[
            redaction_blocks(block_id=value)
            for value in (None, 123, "", "x" * 256, "bad\nblock")
        ],
    ],
)
async def test_unverified_or_retained_rich_text_still_stops_without_replay(
    location, blocks
):
    data = updated_response().data
    data["blocks"] = redaction_blocks()
    data["message"]["blocks"] = redaction_blocks()
    target = data if location == "top" else data["message"]
    target["blocks"] = blocks
    client = mock_client()
    client.chat_update.side_effect = None
    client.chat_update.return_value = sdk_response(data)
    with pytest.raises(ProviderError, match="invalid_update_response") as caught:
        await SlackProvider(client).redact_message(message(text=SOURCE))
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    assert SOURCE not in str(caught.value)
    client.chat_update.assert_awaited_once()
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize(
    "changes",
    [
        {"channel": "C999"},
        {"channel": None},
        {"ts": FIRST + "0"},
        {"ts": float(FIRST)},
        {"text": SOURCE},
        {"text": None},
        {"user": "U999"},
        {"user": "W123"},
        {"message": None},
        {"message": []},
        {"message": {"ts": FIRST + "0"}},
        {"message": {"channel": "C999"}},
        {"message": {"user": "U999"}},
        {"message": {"user": "B123"}},
        {"message": {"text": SOURCE}},
        {"message": {"type": "im"}},
        {"message": {"subtype": "bot_message"}},
        {"message": {"subtype": "future_type"}},
        {"message": {"subtype": 5}},
        {"message": {"subtype": []}},
        {"message": {"hidden": True}},
        {"message": {"hidden": 0}},
        {"message": {"hidden": None}},
        {"message": {"bot_id": "B123"}},
        {"message": {"bot_id": 0}},
        {"user": None},
        {"message": {"blocks": [{"text": SOURCE}]}},
        {"message": {"attachments": [SOURCE]}},
        {"blocks": [SOURCE]},
        {"attachments": [SOURCE]},
        {"ok": 1},
        {"ok": False, "error": "message_not_found"},
    ],
)
async def test_inconsistent_update_is_ambiguous_and_cannot_continue(changes):
    client = mock_client()
    client.chat_update.side_effect = None
    client.chat_update.return_value = updated_response(**changes)

    with pytest.raises(ProviderError) as caught:
        await SlackProvider(client).redact_message(message(text=SOURCE))
    assert caught.value.outcome != "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)
    assert SOURCE not in str(caught.value)
    client.chat_update.assert_awaited_once()
    client.chat_delete.assert_not_awaited()


@pytest.mark.parametrize("field", ["channel", "ts", "text"])
async def test_missing_top_level_confirmation_is_ambiguous(field):
    client = mock_client()
    data = updated_response().data
    assert isinstance(data, dict)
    del data[field]
    client.chat_update.side_effect = None
    client.chat_update.return_value = sdk_response(data)

    with pytest.raises(ProviderError) as caught:
        await SlackProvider(client).redact_message(message())
    assert caught.value.outcome != "refused"


@pytest.mark.parametrize(
    "code", ["cant_update_message", "edit_window_closed", "is_inactive"]
)
async def test_explicit_edit_refusal_is_safe_item_failure(code):
    client = mock_client()
    client.chat_update.side_effect = api_error(code)

    with pytest.raises(ProviderError) as caught:
        await SlackProvider(client).redact_message(message())
    assert caught.value.code == code
    assert caught.value.outcome == "refused"
    assert caught.value.fallback != "redact"
    assert_sanitized(caught.value)


@pytest.mark.parametrize(
    "subtype", sorted(subtype for subtype in USER_CONTENT_SUBTYPES if subtype)
)
async def test_eligible_subtypes_echoed_by_the_update_are_accepted(subtype):
    # Discovery marks these subtypes eligible, so a successful edit that echoes
    # one of them is a confirmed redaction, not an ambiguous response.
    client = mock_client()
    client.chat_update.side_effect = None
    client.chat_update.return_value = updated_response(message={"subtype": subtype})
    assert await SlackProvider(client).redact_message(message()) == "redacted"
    client.chat_update.assert_awaited_once()
