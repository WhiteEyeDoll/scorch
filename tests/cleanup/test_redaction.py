"""Redaction outcomes: after a refused deletion, and as the only change."""

import pytest

from scorch.cleanup import CleanupProgress, MessageCleanup, MessageFailure
from scorch.errors import ProviderError
from scorch.providers.models import Message
from tests.support.items import GENERAL
from tests.support.providers import (
    GET_IDENTITY,
    DeletingRedactingProvider,
    ProgressCounts,
    RedactOnlyProvider,
    assert_progress_invariants,
    deletion,
    message_plan,
    progress_counts,
    redaction,
    refusal,
)


def trail(events: list[CleanupProgress]) -> list[tuple[str, str | None]]:
    """Each event's status and the ID of the message it names."""
    return [
        (event.status, event.item.id if isinstance(event.item, Message) else None)
        for event in events
    ]


async def test_a_refused_deletion_is_redacted_and_each_message_counted_once():
    provider = DeletingRedactingProvider()
    plan = message_plan(provider, "abcdef", action="delete_or_redact")
    provider.replies = {
        deletion("b"): refusal(),
        deletion("c"): "already_gone",
        deletion("d"): refusal(),
        deletion("e"): ProviderError("not_redactable", outcome="refused"),
        deletion("f"): refusal(),
        redaction("d"): "already_gone",
        # The redaction's own refusal, even marked for redaction, is final.
        redaction("f"): ProviderError(
            "edit_denied", outcome="refused", fallback="redact"
        ),
    }
    events: list[CleanupProgress] = []
    result = await MessageCleanup(provider).apply(plan, on_progress=events.append)
    assert (
        result.eligible,
        result.deleted,
        result.redacted,
        result.already_gone,
        result.failed,
    ) == (6, 1, 1, 2, 2)
    assert result.failures == (
        MessageFailure(channel_id=GENERAL.id, message_id="e", code="not_redactable"),
        MessageFailure(channel_id=GENERAL.id, message_id="f", code="edit_denied"),
    )
    assert trail(events) == [
        ("starting", None),
        ("deleting", "a"),
        ("deleted", "a"),
        ("deleting", "b"),
        ("redacting", "b"),
        ("redacted", "b"),
        ("deleting", "c"),
        ("already_gone", "c"),
        ("deleting", "d"),
        ("redacting", "d"),
        ("already_gone", "d"),
        ("deleting", "e"),
        ("failed", "e"),
        ("deleting", "f"),
        ("redacting", "f"),
        ("failed", "f"),
        ("complete", None),
    ]
    # A fallback is part of the same message: it does not move the counts.
    assert [progress_counts(event) for event in events] == [
        ProgressCounts(),
        ProgressCounts(),
        ProgressCounts(processed=1, deleted=1),
        ProgressCounts(processed=1, deleted=1),
        ProgressCounts(processed=1, deleted=1),
        ProgressCounts(processed=2, deleted=1, redacted=1),
        ProgressCounts(processed=2, deleted=1, redacted=1),
        ProgressCounts(processed=3, deleted=1, redacted=1, already_gone=1),
        ProgressCounts(processed=3, deleted=1, redacted=1, already_gone=1),
        ProgressCounts(processed=3, deleted=1, redacted=1, already_gone=1),
        ProgressCounts(processed=4, deleted=1, redacted=1, already_gone=2),
        ProgressCounts(processed=4, deleted=1, redacted=1, already_gone=2),
        ProgressCounts(processed=5, deleted=1, redacted=1, already_gone=2, failed=1),
        ProgressCounts(processed=5, deleted=1, redacted=1, already_gone=2, failed=1),
        ProgressCounts(processed=5, deleted=1, redacted=1, already_gone=2, failed=1),
        ProgressCounts(processed=6, deleted=1, redacted=1, already_gone=2, failed=2),
        ProgressCounts(processed=6, deleted=1, redacted=1, already_gone=2, failed=2),
    ]
    assert provider.received("redact_message") == [plan.messages[i] for i in (1, 3, 5)]
    assert provider.log == [
        GET_IDENTITY,
        deletion("a"),
        deletion("b"),
        redaction("b"),
        deletion("c"),
        deletion("d"),
        redaction("d"),
        deletion("e"),
        deletion("f"),
        redaction("f"),
    ]
    assert_progress_invariants(events, 6)


@pytest.mark.parametrize(
    "provider_type", [DeletingRedactingProvider, RedactOnlyProvider]
)
async def test_redact_only_edits_directly_and_counts_each_outcome_without_deleting(
    provider_type,
):
    # Whether or not the provider could delete, a redact-only plan never does.
    provider = provider_type()
    plan = message_plan(provider, "abcd", action="redact")
    provider.replies = {
        redaction("b"): "already_gone",
        redaction("c"): ProviderError(
            "edit_denied", outcome="refused", fallback="redact"
        ),
    }
    events: list[CleanupProgress] = []
    result = await MessageCleanup(provider).apply(plan, on_progress=events.append)
    assert (
        result.eligible,
        result.deleted,
        result.redacted,
        result.already_gone,
        result.failed,
    ) == (4, 0, 2, 1, 1)
    assert result.failures == (
        MessageFailure(channel_id=GENERAL.id, message_id="c", code="edit_denied"),
    )
    assert provider.log == [GET_IDENTITY, *map(redaction, "abcd")]
    assert provider.received("redact_message") == list(plan.messages)
    assert trail(events) == [
        ("starting", None),
        ("redacting", "a"),
        ("redacted", "a"),
        ("redacting", "b"),
        ("already_gone", "b"),
        ("redacting", "c"),
        ("failed", "c"),
        ("redacting", "d"),
        ("redacted", "d"),
        ("complete", None),
    ]
    assert_progress_invariants(events, 4)
