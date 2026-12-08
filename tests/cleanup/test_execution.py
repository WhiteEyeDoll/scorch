"""The shared apply loop: interrupts and observer failures outside a change."""

import pytest

from scorch.cleanup import CleanupInterruptedError, CleanupStoppedError
from scorch.cleanup._execution import Step, execute
from scorch.cleanup.models import FailureCause, MessageFailure
from scorch.errors import ProviderError
from scorch.providers.events import ObserverFailure
from scorch.providers.models import DeleteOutcome, Message
from tests.support.items import message
from tests.support.subjects import changes, planned, subjects


async def test_an_interrupt_outside_provider_and_observer_calls_keeps_known_outcomes():
    # A second Ctrl-C can land in the loop's own bookkeeping, here while a
    # definitive refusal is being recorded; the run still ends as an interrupt.
    # Only the loop itself can reach this point, so it is driven directly.
    calls: list[str] = []

    async def delete(item: Message) -> DeleteOutcome:
        calls.append(item.id)
        if item.id == "2":
            raise ProviderError("cant_delete_message", outcome="refused")
        return "deleted"

    def interrupted(item: Message, cause: FailureCause) -> MessageFailure:
        raise KeyboardInterrupt

    with pytest.raises(CleanupInterruptedError) as caught:
        await execute(
            [message("1"), message("2"), message("3")],
            lambda _item: Step(call=delete, kind="delete"),
            failure=interrupted,
            on_progress=None,
        )
    result = caught.value.result
    assert calls == ["1", "2"]
    assert (result.deleted, result.failed, result.failures) == (1, 0, ())


@subjects
async def test_a_failing_rate_limit_observer_stops_without_a_failed_request(subject):
    # The observer fails during a wait, before the request is sent again:
    # nothing changed, so the item is unattempted, not a failure.
    provider, plan = await planned(subject)
    provider.replies[subject.change("2")] = ObserverFailure(
        RuntimeError("observer broke")
    )
    with pytest.raises(CleanupStoppedError) as caught:
        await subject.engine(provider).apply(plan)
    result = caught.value.result
    assert provider.changes == changes(subject, "1", "2")
    assert (result.deleted, result.failed, result.failures) == (1, 0, ())
    assert "observer broke" not in str(caught.value)
