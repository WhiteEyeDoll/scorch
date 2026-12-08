"""An interrupted fallback is one uncertain outcome for its message.

Observer aborts under every action are covered with the other subjects in
test_progress.py; here the interrupt lands inside the second operation a
refusal allowed, or inside a redaction.
"""

import asyncio

import pytest

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupInterruptedError,
    MessageAction,
    MessageCleanup,
)
from scorch.cleanup.models import CleanupProgressStatus
from scorch.errors import ProviderError
from scorch.models import Record
from tests.support.providers import (
    GET_IDENTITY,
    Call,
    DeletingRedactingProvider,
    ProgressCounts,
    Reply,
    assert_progress_invariants,
    cancel_in_flight,
    deletion,
    message_plan,
    progress_counts,
    redaction,
    refusal,
)
from tests.support.secrets import assert_sanitized


class Interrupted(Record):
    """Message "b" interrupted under ``action``, after "a" was changed."""

    action: MessageAction
    # The refused first attempt on "b" and the operation interrupted after it.
    refused: Call | None
    interrupted: Call
    calls: tuple[Call, ...]
    statuses: tuple[CleanupProgressStatus, ...]
    # Deleted, redacted, failed.
    outcomes: tuple[int, int, int]


CASES = [
    Interrupted(
        action="redact",
        refused=None,
        interrupted=redaction("b"),
        calls=(redaction("a"), redaction("b")),
        statuses=("starting", "redacting", "redacted", "redacting", "cancelled"),
        outcomes=(0, 1, 1),
    ),
    Interrupted(
        action="delete_or_redact",
        refused=deletion("b"),
        interrupted=redaction("b"),
        calls=(deletion("a"), deletion("b"), redaction("b")),
        statuses=(
            "starting",
            "deleting",
            "deleted",
            "deleting",
            "redacting",
            "cancelled",
        ),
        outcomes=(1, 0, 1),
    ),
    Interrupted(
        action="redact_or_delete",
        refused=redaction("b"),
        interrupted=deletion("b"),
        calls=(redaction("a"), redaction("b"), deletion("b")),
        statuses=(
            "starting",
            "redacting",
            "redacted",
            "redacting",
            "deleting",
            "cancelled",
        ),
        outcomes=(0, 1, 1),
    ),
]


def interrupt(kind: str) -> Reply:
    if kind == "task":
        return cancel_in_flight
    if kind == "keyboard":
        # A second Ctrl-C raises KeyboardInterrupt in whichever frame is running.
        return KeyboardInterrupt()
    return asyncio.CancelledError("private token")


@pytest.mark.parametrize("kind", ["raised", "task", "keyboard"])
@pytest.mark.parametrize("observer_error", [None, RuntimeError, asyncio.CancelledError])
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.action)
async def test_an_interrupted_change_counts_one_uncertain_operation(
    case, observer_error, kind
):
    provider = DeletingRedactingProvider()
    if case.refused == deletion("b"):
        provider.replies[case.refused] = refusal()
    elif case.refused == redaction("b"):
        provider.replies[case.refused] = ProviderError(
            "edit_denied", outcome="refused", fallback="delete"
        )
    provider.replies[case.interrupted] = interrupt(kind)
    events = []

    def observe(event):
        events.append(event)
        if event.status == "cancelled" and observer_error is not None:
            raise observer_error("private observer token")

    # A Ctrl-C stays an interrupt, unless the observer's own cancellation
    # ends the run first; a cancellation stays a cancellation.
    interrupted = kind == "keyboard" and observer_error is not asyncio.CancelledError
    expected = CleanupInterruptedError if interrupted else CleanupCancelledError
    with pytest.raises(expected) as caught:
        await MessageCleanup(provider).apply(
            message_plan(provider, action=case.action), on_progress=observe
        )
    result = caught.value.result
    assert isinstance(
        caught.value, KeyboardInterrupt if interrupted else asyncio.CancelledError
    )
    assert not isinstance(caught.value, Exception)
    assert (result.deleted, result.redacted, result.failed) == case.outcomes
    assert [(failure.code, failure.uncertain) for failure in result.failures] == [
        ("interrupted", True)
    ]
    assert tuple(event.status for event in events) == case.statuses
    deleted, redacted, _ = case.outcomes
    assert progress_counts(events[-1]) == ProgressCounts(
        processed=2, deleted=deleted, redacted=redacted, failed=1
    )
    # Nothing after the interrupted operation, and it is never sent again.
    assert provider.log == [GET_IDENTITY, *case.calls]
    assert_progress_invariants(events, 3)
    assert_sanitized(caught.value, "private")
