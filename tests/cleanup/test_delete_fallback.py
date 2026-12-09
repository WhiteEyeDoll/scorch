"""Fallbacks between deletion and redaction, and --delete-on-failure.

A fallback runs only under the action that names it, only after a definitive
refusal the provider marked for that fallback, and never after an uncertain,
stopping, or unexpected failure. Deleting after a refused edit is a step up,
so redact_or_delete is the only action that does it.
"""

from collections.abc import Callable

import pytest

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupResult,
    CleanupStoppedError,
    MessageAction,
    MessageCleanup,
    MessageFailure,
    MessagePlan,
)
from scorch.errors import ChangeKind, ProviderError
from scorch.models import Record
from scorch.providers.models import DeleteOutcome, Message, RedactionOutcome
from tests.support.items import GENERAL, ME, message
from tests.support.providers import (
    Call,
    DeletingRedactingProvider,
    Reply,
    cancel_in_flight,
    deletion,
    redaction,
)


def provider() -> DeletingRedactingProvider:
    return DeletingRedactingProvider(
        identity=ME, channels=[GENERAL], messages=[message("a"), message("b")]
    )


def edit_refused() -> ProviderError:
    return ProviderError("edit_window_closed", outcome="refused", fallback="delete")


async def discovered(
    fake: DeletingRedactingProvider, action: MessageAction
) -> MessagePlan:
    return await MessageCleanup(fake).discover(["C1"], action=action)


async def run(fake: DeletingRedactingProvider, action: MessageAction) -> CleanupResult:
    return await MessageCleanup(fake).apply(await discovered(fake, action))


@pytest.mark.parametrize(
    ("action", "flags", "first"),
    [
        ("redact_or_delete", {"editable": False}, deletion),
        ("delete_or_redact", {"deletable": False, "editable": True}, redaction),
    ],
)
async def test_a_message_the_first_change_cannot_reach_starts_with_the_fallback(
    action, flags, first
):
    # The service will not let the user make the first change, so the plan
    # keeps the message for the other one, and no request is sent that the
    # service is known to refuse.
    fake = DeletingRedactingProvider(
        identity=ME, channels=[GENERAL], messages=[message("a", **flags)]
    )
    plan = await discovered(fake, action)
    assert ([m.id for m in plan.messages], plan.not_editable) == (["a"], 0)
    await MessageCleanup(fake).apply(plan)
    assert fake.changes == [first("a")]


@pytest.mark.parametrize(
    ("action", "planned", "not_editable", "ineligible"),
    [
        ("delete", ["a", "c"], 0, 1),
        ("redact", ["a", "b"], 1, 0),
        ("delete_or_redact", ["a", "b", "c"], 0, 0),
        ("redact_or_delete", ["a", "b", "c"], 0, 0),
    ],
)
async def test_each_action_takes_the_messages_the_service_lets_it_change(
    action, planned, not_editable, ineligible
):
    # a: both; b: editable past a deletion limit; c: deletable, not editable;
    # d: neither, such as a system notice.
    fake = DeletingRedactingProvider(
        identity=ME,
        channels=[GENERAL],
        messages=[
            message("a"),
            message("b", deletable=False, editable=True),
            message("c", editable=False),
            message("d", deletable=False),
        ],
    )
    plan = await discovered(fake, action)
    assert [m.id for m in plan.messages] == planned
    # d counts as ineligible whatever the action.
    assert (plan.not_editable, plan.ineligible) == (not_editable, ineligible + 1)


async def test_redaction_alone_never_deletes():
    fake = provider()
    fake.replies[redaction("a")] = edit_refused()
    result = await run(fake, "redact")
    assert fake.changes == [redaction("a"), redaction("b")]
    assert (result.deleted, result.redacted, result.failed) == (0, 1, 1)


class Fallback(Record):
    """An action's first change and the fallback a marked refusal permits."""

    action: MessageAction
    first: Callable[[str], Call]
    then: Callable[[str], Call]
    # The marker on a refusal of ``first`` that permits ``then``, and the one
    # that permits ``first``.
    permits_then: ChangeKind
    permits_first: ChangeKind
    # An outcome of the other operation: no valid answer to ``first``.
    wrong_outcome: DeleteOutcome | RedactionOutcome
    # A message the service lets the user change with ``first`` only.
    first_only: Message


FALLBACKS = [
    pytest.param(
        Fallback(
            action="delete_or_redact",
            first=deletion,
            then=redaction,
            permits_then="redact",
            permits_first="delete",
            # The deletion answering as a redaction.
            wrong_outcome="redacted",
            # Such as one in an archived channel.
            first_only=message("a", editable=False),
        ),
        id="redaction",
    ),
    pytest.param(
        Fallback(
            action="redact_or_delete",
            first=redaction,
            then=deletion,
            permits_then="delete",
            permits_first="redact",
            # The redaction answering as a deletion.
            wrong_outcome="deleted",
            # Such as one past a deletion limit.
            first_only=message("a", deletable=False, editable=True),
        ),
        id="deletion",
    ),
]


class _LookAlike:
    """Not a string, yet equal to anything and hashed as ``value``: what a
    broken provider could leave in an attribute."""

    def __init__(self, value: str) -> None:
        self._value = value

    def __eq__(self, other: object) -> bool:
        return True

    def __hash__(self) -> int:
        return hash(self._value)


def _changed_afterwards(**attributes: object) -> ProviderError:
    # ProviderError's attributes are plain; a provider could change them.
    error = ProviderError("refused", outcome="refused")
    for name, value in attributes.items():
        setattr(error, name, value)
    return error


def failure(kind: str, fallback: Fallback) -> Reply:
    """A failure of ``fallback.first`` that does not permit the fallback."""
    return {
        "unmarked": ProviderError("refused", outcome="refused"),
        "marked-for-the-other-fallback": ProviderError(
            "refused", outcome="refused", fallback=fallback.permits_first
        ),
        "stopping": ProviderError("refused", fallback=fallback.permits_then),
        "uncertain": ProviderError(
            "request_failed", outcome="uncertain", fallback=fallback.permits_then
        ),
        "made-uncertain-afterwards": _changed_afterwards(
            outcome="uncertain", fallback=fallback.permits_then
        ),
        "look-alike-fallback": _changed_afterwards(
            fallback=_LookAlike(fallback.permits_then)
        ),
        "look-alike-outcome": _changed_afterwards(
            outcome=_LookAlike("refused"), fallback=fallback.permits_then
        ),
        "unexpected": RuntimeError("private detail"),
        "cancelled": cancel_in_flight,
        "no-outcome": None,
        "wrong-outcome": fallback.wrong_outcome,
    }[kind]


@pytest.mark.parametrize(
    ("kind", "stops"),
    [
        ("unmarked", None),
        ("marked-for-the-other-fallback", None),
        ("stopping", CleanupStoppedError),
        ("uncertain", CleanupStoppedError),
        ("made-uncertain-afterwards", CleanupStoppedError),
        ("look-alike-fallback", None),
        ("look-alike-outcome", CleanupStoppedError),
        ("unexpected", CleanupStoppedError),
        ("cancelled", CleanupCancelledError),
        ("no-outcome", CleanupStoppedError),
        ("wrong-outcome", CleanupStoppedError),
    ],
)
@pytest.mark.parametrize("fallback", FALLBACKS)
async def test_only_a_refusal_marked_for_the_fallback_permits_it(fallback, kind, stops):
    fake = provider()
    fake.replies[fallback.first("a")] = failure(kind, fallback)
    plan = await discovered(fake, fallback.action)
    if stops is None:
        result = await MessageCleanup(fake).apply(plan)
        assert fake.changes == [fallback.first("a"), fallback.first("b")]
    else:
        with pytest.raises(stops) as caught:
            await MessageCleanup(fake).apply(plan)
        result = caught.value.result
        assert fake.changes == [fallback.first("a")]
    (recorded,) = result.failures
    assert isinstance(recorded, MessageFailure)
    assert recorded.message_id == "a"


@pytest.mark.parametrize("fallback", FALLBACKS)
async def test_a_refused_fallback_is_final(fallback):
    # Even when marked for the first change, a fallback's refusal never leads
    # back to it.
    fake = provider()
    fake.replies[fallback.first("a")] = ProviderError(
        "refused", outcome="refused", fallback=fallback.permits_then
    )
    fake.replies[fallback.then("a")] = ProviderError(
        "refused_too", outcome="refused", fallback=fallback.permits_first
    )
    result = await run(fake, fallback.action)
    assert fake.changes == [
        fallback.first("a"),
        fallback.then("a"),
        fallback.first("b"),
    ]
    assert result.failures == (
        MessageFailure(channel_id="C1", message_id="a", code="refused_too"),
    )


@pytest.mark.parametrize("fallback", FALLBACKS)
async def test_a_message_the_fallback_cannot_reach_is_sent_no_fallback(fallback):
    # Its refusal, even one marked for the fallback, is recorded like any
    # other, and the run goes on.
    fake = DeletingRedactingProvider(
        identity=ME, channels=[GENERAL], messages=[fallback.first_only, message("b")]
    )
    fake.replies[fallback.first("a")] = ProviderError(
        "refused", outcome="refused", fallback=fallback.permits_then
    )
    result = await run(fake, fallback.action)
    assert fake.changes == [fallback.first("a"), fallback.first("b")]
    assert result.failures == (
        MessageFailure(channel_id="C1", message_id="a", code="refused"),
    )
