"""A cleanup run as the application drives it, through a front end's fake
callbacks: a declined change, and what the run records instead of raising.

The commands' tests show the same through the CLI's own callbacks; these
show the callbacks' contract itself.
"""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager, nullcontext

import pytest

from scorch.application import subjects as runs
from scorch.application.config import WorkspaceConfig, WorkspaceSelection
from scorch.application.errors import Declined
from scorch.application.pins import SentReferences
from scorch.application.runs import (
    Discovery,
    PreparedRun,
    RunCallbacks,
    RunMode,
    RunRequest,
    RunState,
    run_cleanup,
)
from scorch.cleanup import ALL_DATES, CleanupResult, MessagePlan
from scorch.providers.base import ChatProvider
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME, message
from tests.support.providers import DeleteOnlyProvider, deletion

_SELECTION = WorkspaceSelection(
    provider=FAKE, workspace="work", settings=WorkspaceConfig(include=("C1",))
)


def _prepared(
    provider: ChatProvider, *, closing: BaseException | None = None
) -> PreparedRun:
    """A run that changes what it finds in C1, opened on ``provider``, whose
    close raises ``closing``."""

    @asynccontextmanager
    async def opened() -> AsyncGenerator[ChatProvider]:
        try:
            yield provider
        finally:
            if closing is not None:
                raise closing

    mode: RunMode = "apply"
    return PreparedRun(
        RunRequest(mode=mode, bounds=ALL_DATES),
        selection=_SELECTION,
        sent=SentReferences(
            include=("C1",), exclude=(), pinned_by={}, workspace_id=None
        ),
        provider_context=opened(),
    )


def _front(
    authorize: Callable[[Discovery[MessagePlan]], bool],
    on_teardown_failure: Callable[[BaseException], None] = lambda error: None,
) -> RunCallbacks[MessagePlan]:
    return RunCallbacks[MessagePlan](
        showing_discovery=nullcontext,
        authorize=authorize,
        showing_changes=lambda size: nullcontext(None),
        on_teardown_failure=on_teardown_failure,
    )


def _provider() -> DeleteOnlyProvider:
    return DeleteOnlyProvider(
        identity=ME, channels=(GENERAL,), messages=[message("1"), message("2")]
    )


async def test_a_declined_change_is_a_cancellation_that_changes_nothing():
    provider = _provider()
    shown: list[int] = []

    def decline(discovery: Discovery[MessagePlan]) -> bool:
        shown.append(len(discovery.plan.messages))
        return False

    state = RunState[MessagePlan]()
    with pytest.raises(Declined):
        await run_cleanup(
            runs.MESSAGES, _prepared(provider), state, front=_front(decline)
        )
    assert shown == [2]
    assert provider.changes == []
    assert state.discovered().plan.messages
    assert state.result is None
    assert not state.applying


async def test_a_teardown_failure_after_the_outcomes_is_recorded_and_told():
    provider = _provider()
    closing = RuntimeError("closing failed")
    told: list[BaseException] = []
    state = RunState[MessagePlan]()
    await run_cleanup(
        runs.MESSAGES,
        _prepared(provider, closing=closing),
        state,
        front=_front(lambda discovery: True, told.append),
    )
    assert provider.changes == [deletion("1"), deletion("2")]
    assert state.result is not None
    assert state.result.deleted == 2
    assert state.teardown_failed
    assert told == [closing]


async def test_a_declined_change_stays_declined_when_closing_then_fails():
    # Before any change, the cancellation is the outcome, not the teardown
    # failure that follows it.
    provider = _provider()
    state = RunState[MessagePlan]()
    with pytest.raises(Declined):
        await run_cleanup(
            runs.MESSAGES,
            _prepared(provider, closing=RuntimeError("closing failed")),
            state,
            front=_front(lambda discovery: False),
        )
    assert provider.changes == []
    assert not state.teardown_failed


def test_a_teardown_failure_is_marked_only_once_outcomes_are_recorded():
    state = RunState[MessagePlan]()
    state.mark_teardown_failed()
    assert not state.teardown_failed
    state.record(CleanupResult(eligible=0))
    state.mark_teardown_failed()
    assert state.teardown_failed
    assert state.result == CleanupResult(eligible=0)
