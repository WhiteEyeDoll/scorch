"""Progress events and observer aborts, for every subject and message action.

An event reports the outcomes known when it is sent and the planned item it
concerns. An observer that fails or cancels ends the run with exactly those
outcomes: it never makes an item uncertain and nothing is sent after it.
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupProgress,
    CleanupResult,
    CleanupStoppedError,
    MessageAction,
    PlanIdentityError,
)
from scorch.cleanup.models import CleanupProgressStatus
from scorch.errors import ChatError, ProviderError
from scorch.models import Record
from scorch.providers.models import DeleteOutcome, RedactionOutcome
from scorch.values import Choice
from tests.support.items import noon
from tests.support.providers import (
    GET_IDENTITY,
    Call,
    CoreProvider,
    ProgressCounts,
    Reply,
    assert_progress_invariants,
    cancel_in_flight,
    deletion,
    progress_counts,
    redaction,
    refusal,
)
from tests.support.secrets import assert_sanitized
from tests.support.subjects import (
    MESSAGE_SUBJECT,
    SUBJECTS,
    Plan,
    Subject,
    changes,
    every_change,
    planned,
    planned_messages,
    subjects,
)

NO_OUTCOMES = ProgressCounts()
# Stands for the outcome of another change than the subject's, and for the
# code that records an answer that is none of the subject's outcomes.
OTHER_CHANGE = "<another change's outcome>"
INVALID_OUTCOME = "<the subject's invalid outcome>"


def progress(**fields: object) -> dict[str, object]:
    return {
        "eligible": 3,
        "processed": 0,
        "deleted": 0,
        "redacted": 0,
        "removed": 0,
        "already_gone": 0,
        "failed": 0,
        "status": "starting",
    } | fields


def test_progress_is_a_frozen_strict_snapshot_of_every_count():
    event = CleanupProgress.model_validate(progress())
    counts = "deleted redacted removed already_gone failed"
    assert list(CleanupProgress.model_fields) == [
        "eligible",
        "processed",
        *counts.split(),
        "status",
        "item",
    ]
    assert event.item is None
    # Deliberately violate static immutability to verify runtime rejection.
    with pytest.raises(ValidationError, match="frozen"):
        event.eligible = 10  # ty: ignore[invalid-assignment]
    with pytest.raises(ValidationError, match="literal_error"):
        CleanupProgress.model_validate(progress(status="unknown"))
    with pytest.raises(ValidationError, match="int_type"):
        CleanupProgress.model_validate(progress(eligible="3"))
    with pytest.raises(ValidationError, match="greater_than_equal"):
        CleanupProgress.model_validate(progress(failed=-1))
    unredacted = progress()
    del unredacted["redacted"]
    with pytest.raises(ValidationError, match="missing"):
        CleanupProgress.model_validate(unredacted)


@subjects
def test_progress_keeps_the_subjects_own_item(subject):
    item = subject.item(1, "me")
    event = CleanupProgress.model_validate(progress(status="deleting", item=item))
    restored = CleanupProgress.model_validate(event.model_dump())
    assert type(restored.item) is type(item)
    assert restored.item == item
    assert event.item is not None
    with pytest.raises(ValidationError, match="frozen"):
        event.item.created_at = noon(2)  # ty: ignore[invalid-assignment]


@every_change
async def test_each_event_reports_the_known_counts_and_its_planned_item(subject):
    provider, plan = await planned(subject, [1, 2, 3, 4])
    provider.replies[subject.change("2")] = "already_gone"
    provider.replies[subject.change("3")] = ProviderError(
        "permission_denied", outcome="refused"
    )
    events: list[CleanupProgress] = []
    # The provider's last call when each event was sent.
    last_calls: list[Call] = []

    def observe(event: CleanupProgress) -> None:
        events.append(event)
        last_calls.append(provider.log[-1])

    result = await subject.engine(provider).apply(plan, on_progress=observe)

    items = getattr(plan, subject.items_field)
    changing, changed = subject.changing, subject.changed
    assert [event.status for event in events] == [
        "starting",
        *(changing, changed),
        *(changing, "already_gone"),
        *(changing, "failed"),
        *(changing, changed),
        "complete",
    ]
    # Each item is announced before its change and settled after it.
    assert [event.item for event in events] == [
        None,
        *(twice for item in items for twice in (item, item)),
        None,
    ]
    calls = [GET_IDENTITY, *changes(subject, "1", "2", "3", "4")]
    assert last_calls == [twice for call in calls for twice in (call, call)]
    assert [progress_counts(event) for event in events] == [
        NO_OUTCOMES,
        NO_OUTCOMES,
        ProgressCounts(processed=1, **{changed: 1}),
        ProgressCounts(processed=1, **{changed: 1}),
        ProgressCounts(processed=2, already_gone=1, **{changed: 1}),
        ProgressCounts(processed=2, already_gone=1, **{changed: 1}),
        ProgressCounts(processed=3, already_gone=1, failed=1, **{changed: 1}),
        ProgressCounts(processed=3, already_gone=1, failed=1, **{changed: 1}),
        ProgressCounts(processed=4, already_gone=1, failed=1, **{changed: 2}),
        ProgressCounts(processed=4, already_gone=1, failed=1, **{changed: 2}),
    ]
    assert_progress_invariants(events, 4)
    assert result == CleanupResult(
        eligible=4,
        already_gone=1,
        failed=1,
        failures=(subject.failure("3", "permission_denied", False),),
        **{changed: 2},
    )


@pytest.mark.parametrize(
    ("reply", "code", "uncertain"),
    [
        (ProviderError("permission_denied"), "permission_denied", False),
        (ProviderError("private token must not leak"), "unknown_error", False),
        # Any other error leaves the outcome unknown.
        (ChatError("private token must not leak"), "request_failed", True),
        (RuntimeError("private token must not leak"), "request_failed", True),
        (TimeoutError("private token must not leak"), "request_failed", True),
        # A redaction's outcome, another spelling, or no outcome word at all.
        ("redacted", INVALID_OUTCOME, True),
        ("Deleted", INVALID_OUTCOME, True),
        (OTHER_CHANGE, INVALID_OUTCOME, True),
        (None, INVALID_OUTCOME, True),
    ],
    ids=[
        "refusal",
        "unsafe-code",
        "chat-error",
        "exception",
        "timeout",
        "redaction-outcome",
        "other-spelling",
        "other-word",
        "no-outcome",
    ],
)
@every_change
async def test_a_stop_reports_the_failed_item_once_as_stopped(
    subject, reply, code, uncertain
):
    if reply == OTHER_CHANGE:
        reply = "deleted" if subject.changed == "removed" else "removed"
    if code == INVALID_OUTCOME:
        code = subject.invalid_outcome
    provider, plan = await planned(subject)
    provider.replies[subject.change("2")] = reply
    events: list[CleanupProgress] = []
    with pytest.raises(CleanupStoppedError) as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert [event.status for event in events] == [
        "starting",
        subject.changing,
        subject.changed,
        subject.changing,
        "stopped",
    ]
    assert subject.key(events[-1].item) == "2"
    assert progress_counts(events[-1]) == ProgressCounts(
        processed=2, failed=1, **{subject.changed: 1}
    )
    assert_progress_invariants(events, 3)
    assert caught.value.result.failures == (subject.failure("2", code, uncertain),)
    assert provider.changes == changes(subject, "1", "2")
    assert_sanitized(caught.value, "private token")


@pytest.mark.parametrize("cancel_task", [False, True], ids=["raised", "task"])
@every_change
async def test_cancellation_inside_a_change_stays_cancellation_and_is_reported_once(
    subject, cancel_task
):
    provider, plan = await planned(subject)
    provider.replies[subject.change("2")] = (
        cancel_in_flight
        if cancel_task
        else asyncio.CancelledError("private token must not leak")
    )
    events: list[CleanupProgress] = []
    with pytest.raises(CleanupCancelledError) as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert isinstance(caught.value, asyncio.CancelledError)
    assert not isinstance(caught.value, Exception)
    assert [event.status for event in events] == [
        "starting",
        subject.changing,
        subject.changed,
        subject.changing,
        "cancelled",
    ]
    assert subject.key(events[-1].item) == "2"
    assert progress_counts(events[-1]) == ProgressCounts(
        processed=2, failed=1, **{subject.changed: 1}
    )
    assert_progress_invariants(events, 3)
    # The cancelled change may have happened, and nothing after it is tried.
    assert caught.value.result.failures == (subject.failure("2", "interrupted", True),)
    assert provider.changes == changes(subject, "1", "2")
    assert_sanitized(caught.value, "private token")


@subjects
async def test_an_empty_plan_reports_starting_and_complete_after_the_identity_check(
    subject,
):
    provider, plan = await planned(subject, [])
    events: list[CleanupProgress] = []
    last_calls: list[Call] = []

    def observe(event: CleanupProgress) -> None:
        events.append(event)
        last_calls.append(provider.log[-1])

    result = await subject.engine(provider).apply(plan, on_progress=observe)
    assert [(event.status, event.item, progress_counts(event)) for event in events] == [
        ("starting", None, NO_OUTCOMES),
        ("complete", None, NO_OUTCOMES),
    ]
    assert last_calls == [GET_IDENTITY, GET_IDENTITY]
    assert result == CleanupResult(eligible=0)
    assert provider.changes == []


def tampered(subject: Subject, plan: Plan, problem: str) -> dict[str, object]:
    """The change that makes ``plan`` inconsistent by ``problem``."""
    items = getattr(plan, subject.items_field)
    elsewhere = (
        {"channel_ids": ("C9",)} if subject.name == "file" else {"channel_id": "C9"}
    )
    updates: dict[str, dict[str, object]] = {
        "provider": {"provider": "other"},
        "duplicate": {subject.items_field: items + items[:1]},
        "not_own": {subject.items_field: (items[0], subject.item(2, "someone"))},
        "outside": {
            subject.items_field: (items[0], items[1].model_copy(update=elsewhere))
        },
        "invalid": {"identity": "not an identity"},
    }
    return updates[problem]


# Refusals made from the plan alone, before the identity is requested.
LOCAL_REFUSALS = {"provider", "duplicate", "not_own", "outside", "invalid"}


@pytest.mark.parametrize(
    ("problem", "error", "says"),
    [
        ("provider", ChatError, "belongs to a different provider"),
        ("duplicate", ChatError, "^Invalid .* plan"),
        ("not_own", ChatError, "contains ineligible"),
        ("outside", ChatError, "contains ineligible"),
        ("invalid", ChatError, "^Invalid .* plan"),
        ("user", PlanIdentityError, "belongs to a different user or workspace"),
        ("workspace", PlanIdentityError, "belongs to a different user or workspace"),
        # The provider's own errors, raised unchanged.
        ("identity_error", ChatError, "^identity failed$"),
        ("identity_cancelled", asyncio.CancelledError, None),
    ],
)
@subjects
async def test_a_refused_apply_reports_no_progress_and_changes_nothing(
    subject, problem, error, says
):
    provider, plan = await planned(subject, [1, 2])
    raised: BaseException | None = None
    if problem in LOCAL_REFUSALS:
        plan = plan.model_copy(update=tampered(subject, plan, problem))
    elif problem in {"user", "workspace"}:
        field = "user_id" if problem == "user" else "workspace_id"
        provider.identity = provider.identity.model_copy(update={field: "other"})
    else:
        raised = (
            asyncio.CancelledError()
            if problem == "identity_cancelled"
            else ChatError("identity failed")
        )

        def fail_identity() -> None:
            assert raised is not None
            raise raised

        provider.on_identity = fail_identity
    discovered = len(provider.log)
    events: list[CleanupProgress] = []
    with pytest.raises(error, match=says) as caught:
        await subject.engine(provider).apply(plan, on_progress=events.append)
    assert type(caught.value) is error
    if raised is not None:
        # The provider's own error, not a cleanup result.
        assert caught.value is raised
    assert events == []
    assert provider.log[discovered:] == (
        [] if problem in LOCAL_REFUSALS else [GET_IDENTITY]
    )


@subjects
async def test_an_observer_changes_neither_the_result_nor_the_calls(subject):
    def ignore(event: CleanupProgress) -> None:
        pass

    runs: list[tuple[CleanupResult, list[Call]]] = []
    for observer in (None, ignore):
        provider, plan = await planned(subject)
        provider.replies[subject.change("1")] = "already_gone"
        provider.replies[subject.change("2")] = ProviderError(
            "permission_denied", outcome="refused"
        )
        result = await subject.engine(provider).apply(plan, on_progress=observer)
        runs.append((result, provider.log))
    assert runs[0] == runs[1]
    assert runs[0][0] == CleanupResult(
        eligible=3,
        deleted=1,
        already_gone=1,
        failed=1,
        failures=(subject.failure("2", "permission_denied", False),),
    )


class Scenario(Record):
    """A subject applied under one action; only messages take another than delete."""

    subject: Subject
    action: MessageAction = "delete"

    @property
    def name(self) -> str:
        return self.subject.name if self.action == "delete" else self.action

    @property
    def steps(self) -> tuple[CleanupProgressStatus, ...]:
        """The statuses one item passes through on its way to being changed."""
        return {
            "delete": ("deleting", "deleted"),
            "redact": ("redacting", "redacted"),
            # Every first attempt is refused, so each item falls back.
            "delete_or_redact": ("deleting", "redacting", "redacted"),
            "redact_or_delete": ("redacting", "deleting", "deleted"),
        }[self.action]

    def settles(self, key: str) -> Call:
        """The call whose answer settles item ``key``: the last one it gets."""
        if self.action in {"redact", "delete_or_redact"}:
            return redaction(key)
        if self.action == "redact_or_delete":
            return deletion(key)
        return self.subject.change(key)

    def outcome(self, *, gone: bool) -> DeleteOutcome | RedactionOutcome:
        """A successful answer of the call that settles an item."""
        if self.settles("1").operation == "redact_message":
            return "already_gone" if gone else "redacted"
        return "already_gone" if gone else "deleted"

    async def prepared(self) -> tuple[CoreProvider, Plan]:
        """A plan of the items keyed "1" to "3", each first attempt refused
        when the action has a fallback."""
        if self.action == "delete":
            return await planned(self.subject)
        provider, plan = await planned_messages(self.action)
        for key in "123":
            if self.action == "delete_or_redact":
                provider.replies[deletion(key)] = refusal()
            elif self.action == "redact_or_delete":
                provider.replies[redaction(key)] = ProviderError(
                    "edit_denied", outcome="refused", fallback="delete"
                )
        return provider, plan


SCENARIOS = [
    *(Scenario(subject=subject) for subject in SUBJECTS),
    *(
        Scenario(subject=MESSAGE_SUBJECT, action=action)
        for action in ("redact", "delete_or_redact", "redact_or_delete")
    ),
]
_STEPS = frozenset(
    {"deleting", "deleted", "redacting", "redacted", "removing", "removed"}
)
ABORT_POINTS = [
    pytest.param(scenario, status, id=f"{scenario.name}-{status}")
    for scenario in SCENARIOS
    for status in Choice[CleanupProgressStatus](CleanupProgressStatus).values
    # The other actions' steps never happen in this scenario.
    if status in scenario.steps or status not in _STEPS
]


def suspending(
    outcome: DeleteOutcome | RedactionOutcome,
) -> Callable[[], Awaitable[DeleteOutcome | RedactionOutcome]]:
    """A reply that suspends before answering, so a cancellation still pending
    when the request starts would land inside it."""

    async def answer() -> DeleteOutcome | RedactionOutcome:
        await asyncio.sleep(0)
        return outcome

    return answer


def settling_reply(scenario: Scenario, status: CleanupProgressStatus) -> Reply:
    """What settles item "2" so that the run reports ``status`` for it."""
    if status == "already_gone":
        return suspending(scenario.outcome(gone=True))
    if status == "failed":
        return ProviderError("denied", outcome="refused")
    if status == "stopped":
        return ProviderError("unknown_outcome")
    if status == "cancelled":
        return asyncio.CancelledError()
    return suspending(scenario.outcome(gone=False))


@pytest.mark.parametrize(
    "abort", ["error", "raise_cancel", "request_cancel", "request_cancel_and_error"]
)
@pytest.mark.parametrize(("scenario", "status"), ABORT_POINTS)
async def test_an_observer_abort_keeps_the_known_outcomes_and_sends_nothing_more(
    scenario, status, abort
):
    provider, plan = await scenario.prepared()
    for key in "13":
        provider.replies[scenario.settles(key)] = suspending(
            scenario.outcome(gone=False)
        )
    provider.replies[scenario.settles("2")] = settling_reply(scenario, status)
    events: list[CleanupProgress] = []
    sent_before_abort: list[Call] = []

    def observe(event: CleanupProgress) -> None:
        events.append(event)
        if event.status != status or scenario.subject.key(event.item) not in {
            None,
            "2",
        }:
            return
        sent_before_abort.extend(provider.changes)
        if abort.startswith("request_cancel"):
            task = asyncio.current_task()
            assert task is not None
            task.cancel("private observer token")
            if abort == "request_cancel":
                return
        elif abort == "raise_cancel":
            raise asyncio.CancelledError("private observer token")
        raise RuntimeError("private observer token")

    cancels = abort != "error" or status == "cancelled"
    task = asyncio.create_task(
        scenario.subject.engine(provider).apply(plan, on_progress=observe)
    )
    with pytest.raises(CleanupCancelledError if cancels else CleanupStoppedError) as (
        caught
    ):
        await task
    assert task.cancelled() is cancels
    if abort.startswith("request_cancel"):
        assert task.cancelling() == 1
    # The aborting observer saw the last event, and nothing was sent after it.
    assert events[-1].status == status
    assert provider.changes == sent_before_abort
    # The result is exactly what the last event reported: no invented outcome.
    result = caught.value.result
    assert progress_counts(events[-1]) == ProgressCounts(
        processed=result.processed,
        deleted=result.deleted,
        redacted=result.redacted,
        already_gone=result.already_gone,
        failed=result.failed,
    )
    assert_progress_invariants(events, 3)
    assert_sanitized(caught.value, "private observer token")


@subjects
async def test_a_cancellation_pending_after_a_confirmed_change_keeps_that_change(
    subject,
):
    provider, plan = await planned(subject)

    async def changed_then_cancelled() -> DeleteOutcome:
        task = asyncio.current_task()
        assert task is not None
        task.cancel("private provider token")
        return "deleted"

    provider.replies[subject.change("2")] = changed_then_cancelled
    task = asyncio.create_task(subject.engine(provider).apply(plan))
    with pytest.raises(CleanupCancelledError) as caught:
        await task

    assert task.cancelled()
    assert task.cancelling() == 1
    assert caught.value.result == CleanupResult(eligible=3, deleted=2)
    assert provider.changes == changes(subject, "1", "2")
    assert_sanitized(caught.value, "private provider token")
