"""Deleting and redacting one own message, confirmed by Slack's exact echo."""

from pydantic import MISSING, JsonValue, StrictBool, StrictStr
from slack_sdk.web.async_client import AsyncWebClient

from scorch.providers.models import DeleteOutcome, Message, RedactionOutcome
from scorch.providers.resolution import OwnerCheck
from scorch.providers.slack.boundary import DELETED, REDACTED, Echo, change
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.payloads import SlackPayload, differs
from scorch.providers.slack.validation import (
    CHANNEL_ID,
    check_target,
    user_content,
)
from scorch.providers.values import REDACTION_TEXT

# The longest block_id Slack accepts.
_BLOCK_ID_LENGTH = 255


def _check_target(message: Message, *, edit: bool) -> None:
    """Refuse, before any request, a message Scorch did not find it may
    delete, or with ``edit``, edit, and a scheduled one, which Slack's
    provider never lists."""
    check_target(
        CHANNEL_ID, message.channel_id, message.author_id, message_id=message.id
    )
    allowed = message.can_edit if edit else message.deletable
    if allowed is not True or message.scheduled:
        raise adapter_error("message_not_changeable")


def _redacted_blocks(blocks: JsonValue) -> bool:
    """Accept empty blocks or the canonical rich-text rendering of the marker."""
    if not isinstance(blocks, list):
        return False
    if not blocks:
        return True
    if len(blocks) != 1 or not isinstance(blocks[0], dict):
        return False
    block = blocks[0]
    block_id = block.get("block_id")
    if (
        block.get("type") != "rich_text"
        or set(block) - {"type", "block_id", "elements"}
        or (
            "block_id" in block
            and (
                not isinstance(block_id, str)
                or not 1 <= len(block_id) <= _BLOCK_ID_LENGTH
                or not block_id.isprintable()
            )
        )
    ):
        return False
    return block.get("elements") == [
        {
            "type": "rich_text_section",
            "elements": [{"type": "text", "text": REDACTION_TEXT}],
        }
    ]


class _HasFormatting(SlackPayload):
    # The verified shape is exact, so the check compares whole JSON values.
    attachments: JsonValue | MISSING = MISSING
    blocks: JsonValue | MISSING = MISSING

    def redacted(self) -> bool:
        return (self.attachments is MISSING or self.attachments == []) and (
            self.blocks is MISSING or _redacted_blocks(self.blocks)
        )


class _Deleted(SlackPayload):
    """The ``chat.delete`` answer, which must echo the exact target."""

    channel: StrictStr
    ts: StrictStr


class _UpdatedMessage(_HasFormatting):
    """The message ``chat.update`` echoes; each field it states must match."""

    channel: StrictStr | MISSING = MISSING
    ts: StrictStr | MISSING = MISSING
    text: StrictStr | MISSING = MISSING
    user: StrictStr | MISSING = MISSING
    type: StrictStr | MISSING = MISSING
    subtype: StrictStr | None = None
    hidden: StrictBool = False
    bot_id: StrictStr | None = None


class _Updated(_HasFormatting):
    """The ``chat.update`` answer, which must echo the exact redaction."""

    channel: StrictStr
    ts: StrictStr
    text: StrictStr
    user: StrictStr | MISSING = MISSING
    message: _UpdatedMessage | MISSING = MISSING


def _states_target_and_marker(
    answer: _Updated | _UpdatedMessage, message: Message
) -> bool:
    """Each target field the answer states is the target's, and its text is the
    marker; ``_Updated`` must state the channel, timestamp, and text."""
    return not differs(
        (answer.channel, message.channel_id),
        (answer.ts, message.id),
        (answer.text, REDACTION_TEXT),
        (answer.user, message.author_id),
    )


def _nested_message_redacted(echo: _UpdatedMessage, message: Message) -> bool:
    return (
        _states_target_and_marker(echo, message)
        and user_content(
            message_type=echo.type,
            subtype=echo.subtype,
            hidden=echo.hidden,
            bot_id=echo.bot_id,
        )
        and echo.redacted()
    )


def _answer_confirms_redaction(answer: _Updated, message: Message) -> bool:
    """The update answer names the target and shows only the marker."""
    return (
        _states_target_and_marker(answer, message)
        and (
            answer.message is MISSING
            or _nested_message_redacted(answer.message, message)
        )
        and answer.redacted()
    )


async def delete_message(
    client: AsyncWebClient, message: Message, *, check_owner: OwnerCheck
) -> DeleteOutcome:
    _check_target(message, edit=False)
    await check_owner(message.author_id)
    applied = await change(
        client.chat_delete(channel=message.channel_id, ts=message.id),
        "message_delete",
        echo=Echo(
            model=_Deleted,
            confirms=lambda answer: (
                (answer.channel, answer.ts) == (message.channel_id, message.id)
            ),
            code="invalid_delete_response",
        ),
    )
    return DELETED[applied]


async def redact_message(
    client: AsyncWebClient, message: Message, *, check_owner: OwnerCheck
) -> RedactionOutcome:
    """Clear visible content; this does not erase files or retained copies."""
    _check_target(message, edit=True)
    await check_owner(message.author_id)
    applied = await change(
        client.chat_update(
            channel=message.channel_id,
            ts=message.id,
            text=REDACTION_TEXT,
            blocks=[],
            attachments=[],
            parse="none",
            link_names=False,
        ),
        "message_redact",
        echo=Echo(
            model=_Updated,
            confirms=lambda answer: _answer_confirms_redaction(answer, message),
            code="invalid_update_response",
        ),
    )
    return REDACTED[applied]
