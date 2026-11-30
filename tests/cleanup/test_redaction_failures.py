"""A failed redaction, as the only change or after a refused deletion.

Its own error is the message's final outcome: it never leads to another
change, and it stops the run unless it is a definitive refusal.
"""

import pytest

from scorch.cleanup import (
    CleanupProgress,
    CleanupStoppedError,
    MessageCleanup,
    MessageFailure,
)
from scorch.errors import ChatError, ProviderError
from tests.support.items import GENERAL
from tests.support.providers import (
    GET_IDENTITY,
    Call,
    DeletingRedactingProvider,
    ProgressCounts,
    assert_progress_invariants,
    deletion,
    message_plan,
    progress_counts,
    redaction,
    refusal,
)
from tests.support.secrets import assert_sanitized


@pytest.mark.parametrize(
    ("outcome", "stops", "code"),
    [
        (
            ProviderError("edit_denied", outcome="refused", fallback="redact"),
            False,
            "edit_denied",
        ),
        (ProviderError("missing_scope"), True, "missing_scope"),
        (ProviderError("invalid_auth"), True, "invalid_auth"),
        (ProviderError("ratelimited"), True, "ratelimited"),
        (ProviderError("unknown_mutation"), True, "unknown_mutation"),
        (ChatError("private token"), True, "request_failed"),
        (TimeoutError("private token"), True, "request_failed"),
        (RuntimeError("private token"), True, "request_failed"),
        (None, True, "invalid_redaction_outcome"),
        # A deletion's outcome, another spelling, or no outcome word at all.
        ("deleted", True, "invalid_redaction_outcome"),
        ("Redacted", True, "invalid_redaction_outcome"),
        ("edited", True, "invalid_redaction_outcome"),
    ],
)
async def test_a_failed_redaction_is_the_final_outcome_without_another_change(
    *, outcome, stops, code, redacting_action
):
    redact_only = redacting_action == "redact"
    provider = DeletingRedactingProvider()
    provider.replies = {
        deletion("a"): refusal(),
        deletion("b"): refusal(),
        redaction("b"): outcome,
    }
    events: list[CleanupProgress] = []
    operation = MessageCleanup(provider).apply(
        message_plan(provider, action=redacting_action), on_progress=events.append
    )
    if stops:
        with pytest.raises(CleanupStoppedError) as caught:
            await operation
        result = caught.value.result
        assert "0 deleted, 1 redacted, 0 already gone, 1 failed" in str(caught.value)
        assert_sanitized(caught.value, "private token")
        assert events[-1].status == "stopped"
        assert events[-1].processed == 2 < events[-1].eligible
    else:
        result = await operation
        assert events[-2].status == ("redacted" if redact_only else "deleted")
        assert events[-1].status == "complete"
    expected_calls: list[Call] = [GET_IDENTITY]
    for id in "ab" if stops else "abc":
        if not redact_only:
            expected_calls.append(deletion(id))
        if redact_only or id != "c":
            expected_calls.append(redaction(id))
    assert provider.log == expected_calls
    assert (result.deleted, result.redacted, result.already_gone, result.failed) == (
        0 if stops or redact_only else 1,
        2 if redact_only and not stops else 1,
        0,
        1,
    )
    assert result.failures == (
        MessageFailure(
            channel_id=GENERAL.id,
            message_id="b",
            code=code,
            uncertain=code in {"request_failed", "invalid_redaction_outcome"},
        ),
    )
    final_event = next(
        event for event in events if event.status in {"failed", "stopped"}
    )
    assert final_event.item == message_plan(provider).messages[1]
    assert progress_counts(final_event) == ProgressCounts(
        processed=2, redacted=1, failed=1
    )
    assert_progress_invariants(events, 3)
