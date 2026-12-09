"""A cleanup run as the application drives it, through a front end's fake
callbacks: a declined change, and what the run records instead of raising.

The commands' tests show the same through the CLI's own callbacks; these
show the callbacks' contract itself.
"""

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager, nullcontext, suppress

import pytest

from scorch.application import subjects as runs
from scorch.application.config import WorkspaceConfig, WorkspaceSelection
from scorch.application.errors import Declined
from scorch.application.events import RunStage, StageReached, observe_stages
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
from scorch.errors import ProviderError
from scorch.providers.base import ChatProvider
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME, message
from tests.support.providers import DeleteOnlyProvider, InclusionMatching, deletion

_SELECTION = WorkspaceSelection(
    provider=FAKE, workspace="work", settings=WorkspaceConfig(include=("C1",))
)


def _prepared(
    provider: ChatProvider,
    *,
    closing: BaseException | None = None,
    mode: RunMode = "apply",
) -> PreparedRun:
    """A run that changes what it finds in C1, or previews it, opened on
    ``provider``, whose close raises ``closing``."""

    @asynccontextmanager
    async def opened() -> AsyncGenerator[ChatProvider]:
        try:
            yield provider
        finally:
            if closing is not None:
                raise closing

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


class _Stages:
    """Records each stage a run reaches; fails on each when ``failing``."""

    def __init__(self, *, failing: bool = False) -> None:
        self.reached: list[RunStage] = []
        self._failing = failing

    def __call__(self, event: StageReached) -> None:
        self.reached.append(event.stage)
        if self._failing:
            raise RuntimeError("the display failed")


@pytest.mark.parametrize("failing", [False, True], ids=["shown", "display-fails"])
@pytest.mark.parametrize(
    ("reply", "confirmed", "stages", "deleted"),
    [
        (None, True, ["discovering", "confirming", "applying"], 2),
        (None, False, ["discovering", "confirming"], 0),
        (
            asyncio.CancelledError(),
            True,
            ["discovering", "confirming", "applying", "stopping"],
            1,
        ),
    ],
    ids=["applied", "declined", "interrupted"],
)
async def test_a_run_reports_each_stage_and_a_failing_display_changes_nothing(
    *, reply, confirmed, stages, deleted, failing
):
    provider = _provider()
    if reply is not None:
        provider.replies[deletion("2")] = reply
    state = RunState[MessagePlan]()
    observer = _Stages(failing=failing)
    with observe_stages(observer), suppress(Declined, asyncio.CancelledError):
        await run_cleanup(
            runs.MESSAGES,
            _prepared(provider),
            state,
            front=_front(lambda discovery: confirmed),
        )
    assert observer.reached == stages
    assert (state.result.deleted if state.result else 0) == deleted
    assert state.interrupted == (reply is not None)


class _Matching(DeleteOnlyProvider, InclusionMatching):
    """Answers which inclusion selected each channel with ``answer``, or
    raises it."""

    answer: object = None

    async def first_inclusions(self, channels):
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


async def _selected_by(provider: DeleteOnlyProvider) -> Mapping[str, str]:
    state = RunState[MessagePlan]()
    await run_cleanup(
        runs.MESSAGES,
        _prepared(provider, mode="preview"),
        state,
        front=_front(lambda discovery: True),
    )
    return state.discovered().selected_by


@pytest.mark.parametrize(
    ("answer", "selected_by"),
    [
        ({"C1": 0}, {"C1": "C1"}),
        ({"C1": 0, "C9": 0}, {"C1": "C1"}),
        ({"C1": 1}, {}),
        ({"C1": -1}, {}),
        ({"C1": False}, {}),
        ({"C1": "0"}, {}),
        ([0], {}),
        (ProviderError("internal_error"), {}),
    ],
    ids=[
        "valid",
        "unknown-channel",
        "past-the-inclusions",
        "negative",
        "bool",
        "text",
        "not-a-mapping",
        "failed",
    ],
)
async def test_a_run_maps_the_first_inclusion_to_the_reference_it_sent(
    answer, selected_by
):
    # Display only: anything but a position among the inclusions sent, for a
    # channel of the plan, is left out rather than failing the run.
    provider = _Matching(identity=ME, channels=(GENERAL,), messages=[message("1")])
    provider.answer = answer
    assert await _selected_by(provider) == selected_by


async def test_a_provider_that_does_not_say_selects_by_nothing():
    assert await _selected_by(_provider()) == {}
