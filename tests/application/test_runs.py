"""A cleanup run as the application drives it, through a front end's fake
callbacks: the scope it sends, a declined change, and what the run records
instead of raising.

The commands' tests show the same through the CLI's own callbacks; these
show the callbacks' contract itself.
"""

import asyncio
import errno
from collections.abc import AsyncGenerator, Callable, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager, nullcontext, suppress

import pytest

from scorch.application import subjects as runs
from scorch.application.config import (
    WorkspaceConfig,
    WorkspaceSelection,
    saved_workspace,
)
from scorch.application.errors import Declined
from scorch.application.events import RunStage, StageReached, observe_stages
from scorch.application.pins import SentReferences, WorkspacePins, save_pins
from scorch.application.runs import (
    Discovery,
    InclusionsRequiredError,
    PreparedRun,
    RunCallbacks,
    RunChannels,
    RunMode,
    RunRequest,
    RunState,
    prepare_run,
    run_cleanup,
)
from scorch.cleanup import ALL_DATES, CleanupResult, MessagePlan
from scorch.errors import ProviderError
from scorch.providers.base import ChatProvider
from tests.support.cli_services import serve_sign_in
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME, message
from tests.support.providers import DeleteOnlyProvider, InclusionMatching, deletion
from tests.support.setup import replace_config_with_workspace, seed_workspace
from tests.support.subjects import Subject, subjects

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
    authorize: Callable[[Discovery], bool],
    on_teardown_failure: Callable[[BaseException], None] = lambda error: None,
) -> RunCallbacks:
    return RunCallbacks(
        showing_discovery=nullcontext,
        authorize=authorize,
        showing_changes=lambda size: nullcontext(None),
        on_teardown_failure=on_teardown_failure,
    )


def _provider() -> DeleteOnlyProvider:
    return DeleteOnlyProvider(
        identity=ME, channels=(GENERAL,), messages=[message("1"), message("2")]
    )


@pytest.mark.parametrize("answer", [False, "DELETE", 1], ids=["no", "text", "truthy"])
async def test_a_declined_change_is_a_cancellation_that_changes_nothing(answer):
    # Only True confirms: a front end that answers anything else declines.
    provider = _provider()
    shown: list[int] = []

    def decline(discovery: Discovery[MessagePlan]) -> bool:
        shown.append(len(discovery.plan.messages))
        return answer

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


async def _timed_out() -> ProviderError:
    """What a provider raises for a request its HTTP client timed out, such
    as one on aiohttp: the client's timer cancelled the request inside, so
    the sanitized error's context still holds that cancellation."""
    try:
        async with asyncio.timeout(0):
            await asyncio.sleep(1)
    except TimeoutError as timeout:
        # As a sanitizing boundary's ``raise ... from None`` leaves it.
        error = ProviderError("request_failed")
        error.__context__ = timeout
        error.__suppress_context__ = True
        return error
    raise AssertionError("the request did not time out")


@pytest.mark.parametrize("mode", ["preview", "apply"])
async def test_a_timeout_that_cancelled_inside_the_client_is_no_cancellation(
    mode: RunMode,
):
    timed_out = await _timed_out()
    timeout = timed_out.__context__
    assert timeout is not None
    assert isinstance(timeout.__context__, asyncio.CancelledError)
    provider = _provider()
    provider.listing_error = timed_out
    state = RunState[MessagePlan]()
    with pytest.raises(ProviderError) as caught:
        await run_cleanup(
            runs.MESSAGES,
            _prepared(provider, mode=mode),
            state,
            front=_front(lambda discovery: True),
        )
    assert caught.value is timed_out
    assert state.cancellation is None
    assert provider.changes == []


class Escape(BaseException):
    """What a misbehaving provider raises that the engine does not catch."""


@contextmanager
def _cancelled_as_it_closes(size: int) -> Generator[None]:
    """A scope of the changes whose run is cancelled as it closes."""
    del size
    try:
        yield None
    finally:
        raise asyncio.CancelledError


async def test_a_failure_after_the_first_change_never_claims_nothing_changed():
    # The provider escapes the engine mid-change, so no outcome is recorded;
    # the run is cancelled as the display closes, and then closing fails. The
    # cancellation that passed must not make the run say nothing changed.
    provider = _provider()
    provider.replies[deletion("2")] = Escape()
    closing = RuntimeError("closing failed")
    state = RunState[MessagePlan]()
    front = _front(lambda discovery: True).model_copy(
        update={"showing_changes": _cancelled_as_it_closes}
    )
    with pytest.raises(RuntimeError) as caught:
        await run_cleanup(
            runs.MESSAGES, _prepared(provider, closing=closing), state, front=front
        )
    assert caught.value is closing
    assert isinstance(state.cancellation, asyncio.CancelledError)
    assert state.applying
    assert state.result is None
    assert provider.changes == [deletion("1"), deletion("2")]


async def test_a_display_that_fails_to_close_is_not_the_connection():
    provider = _provider()
    broken = BrokenPipeError()
    told: list[BaseException] = []

    @contextmanager
    def failing_display(size: int) -> Generator[None]:
        del size
        yield None
        raise broken

    state = RunState[MessagePlan]()
    front = _front(lambda discovery: True, told.append).model_copy(
        update={"showing_changes": failing_display}
    )
    await run_cleanup(runs.MESSAGES, _prepared(provider), state, front=front)
    assert state.result is not None
    assert state.result.deleted == 2
    assert state.display_failed
    assert not state.teardown_failed
    assert told == [broken]


@contextmanager
def _terminal_gone(*args: object) -> Generator[None]:
    """A display whose terminal went away, as a closed one does: erasing it
    fails as its scope closes."""
    del args
    try:
        yield None
    finally:
        raise OSError(errno.EIO, "Input/output error")


def _cancelled_before_the_first_change() -> Callable[[], None]:
    """An account check cancelled when apply() makes it, right before its
    first change; discovery's, the first, goes through."""
    reads = 0

    def check() -> None:
        nonlocal reads
        reads += 1
        if reads == 2:
            raise asyncio.CancelledError

    return check


@pytest.mark.parametrize("phase", ["discovery", "apply-check"])
async def test_a_cancellation_stays_one_when_the_display_fails_to_close(phase: str):
    provider = _provider()
    front = _front(lambda discovery: True)
    if phase == "discovery":
        provider.listing_error = asyncio.CancelledError()
        front = front.model_copy(update={"showing_discovery": _terminal_gone})
    else:
        provider.on_identity = _cancelled_before_the_first_change()
        front = front.model_copy(update={"showing_changes": _terminal_gone})
    state = RunState[MessagePlan]()
    with pytest.raises(asyncio.CancelledError):
        await run_cleanup(runs.MESSAGES, _prepared(provider), state, front=front)
    assert isinstance(state.cancellation, asyncio.CancelledError)
    assert provider.changes == []
    assert state.result is None


_SUBJECT_RUNS = {
    "message": runs.MESSAGES,
    "file": runs.FILES,
    "reaction": runs.REACTIONS,
}


@subjects
async def test_a_preview_never_authorizes_or_applies(subject: Subject):
    provider = subject.provider([1, 2])
    observer = _Stages()

    def authorize(discovery: Discovery) -> bool:
        raise AssertionError("a preview asked to authorize a change")

    state = RunState()
    with observe_stages(observer):
        await run_cleanup(
            _SUBJECT_RUNS[subject.name],
            _prepared(provider, mode="preview"),
            state,
            front=_front(authorize),
        )
    assert getattr(state.discovered().plan, subject.items_field)
    assert provider.changes == []
    assert state.result is None
    assert "confirming" not in observer.reached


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


async def test_a_run_without_inclusions_is_refused_before_any_credential_work(
    tmp_path, isolated_registry
):
    # Nothing is signed in either, which a sign-in would refuse instead.
    replace_config_with_workspace(tmp_path, FAKE)
    with pytest.raises(InclusionsRequiredError):
        await prepare_run(tmp_path, "work", RunRequest(bounds=ALL_DATES), timeout=5.0)


@pytest.mark.parametrize(
    ("channels", "include"),
    [
        (RunChannels(exclude=("noisy",)), ("C1", "random")),
        (RunChannels(include=("general",), exclude=("noisy",)), ("general",)),
    ],
    ids=["saved", "the-run-s-own"],
)
async def test_a_run_sends_its_pinned_lists_and_adds_its_own_exclusions(
    tmp_path, isolated_registry, channels: RunChannels, include
):
    # Saved exclusions are always sent pinned; an inclusion list the run
    # names replaces the saved one, as given.
    serve_sign_in()
    seed_workspace(tmp_path, include=("general", "random"), exclude=("secret",))
    save_pins(
        tmp_path,
        saved_workspace(tmp_path, "work"),
        WorkspacePins(
            workspace_id="T1", include={"general": "C1"}, exclude={"secret": "C9"}
        ),
    )
    request = RunRequest(bounds=ALL_DATES, channels=channels)
    prepared = await prepare_run(tmp_path, "work", request, timeout=5.0)
    assert prepared.selection.workspace == "work"
    assert prepared.discovery.include == include
    assert prepared.discovery.exclude == ("C9", "noisy")
    assert prepared.sent.workspace_id == "T1"
