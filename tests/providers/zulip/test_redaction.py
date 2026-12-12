"""Redacting a message: the marker sent with the hash of the content the plan
read, a message edited since refused, and redaction allowed by the editing
settings alone. What every change shares is in test_changes.py."""

import hashlib

import pytest

from scorch.errors import ProviderError
from scorch.providers.values import REDACTION_TEXT
from tests.support.zulip import (
    MESSAGE,
    ZulipServer,
    by_ids,
    error,
    message_row,
    success,
)

EDIT = "PATCH /api/v1/messages/11"
DELETE = "DELETE /api/v1/messages/11"


@pytest.fixture
def zulip() -> ZulipServer:
    """Reads the message, 11 in general, by its ID right before a change."""
    return ZulipServer({"GET /api/v1/messages": by_ids([message_row(11)])})


async def test_a_redaction_sends_the_marker_and_what_it_replaces(provider, zulip):
    zulip.answers[EDIT] = success()
    assert await provider.redact_message(MESSAGE) == "redacted"
    [sent] = [sent for sent in zulip.sent if sent.route == EDIT]
    assert sent.params == {
        "content": REDACTION_TEXT,
        "prev_content_sha256": hashlib.sha256(MESSAGE.text.encode()).hexdigest(),
    }


async def test_a_redaction_of_a_message_edited_since_the_plan_is_refused(
    provider, zulip
):
    zulip.answers[EDIT] = error("EXPECTATION_MISMATCH")
    with pytest.raises(ProviderError) as caught:
        await provider.redact_message(MESSAGE)
    edited = caught.value
    assert (edited.code, edited.outcome, edited.fallback) == (
        "message_changed",
        "refused",
        None,
    )


async def test_a_message_past_the_deletion_limit_can_still_be_redacted(provider, zulip):
    # The organisation lets the user edit it, but not delete it any more.
    past = MESSAGE.model_copy(update={"deletable": False, "editable": True})
    zulip.answers[EDIT] = success()
    assert await provider.redact_message(past) == "redacted"
    with pytest.raises(ProviderError) as caught:
        await provider.delete_message(past)
    assert caught.value.code == "message_not_changeable"
    assert DELETE not in zulip.routes()
