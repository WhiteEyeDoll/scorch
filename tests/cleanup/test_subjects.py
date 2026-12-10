"""What the message, file, and reaction engines share, run once per subject.

A refusal's own words, keyboard interrupts, the checks before the first
change, and discovery's checks of its arguments and of the provider's
interface. Progress, stops, and refused applies are in test_progress.py; each
subject's own discovery rules stay in its module.
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import NoReturn, cast

import pytest

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupInterruptedError,
    FileCleanup,
    FileRequest,
    MessageAction,
    MessageCleanup,
    MessageRequest,
    MessageScope,
    PlanIdentityError,
    ReactionCleanup,
    ReactionRequest,
    TimeBounds,
)
from scorch.errors import ChatError, ProviderError
from scorch.providers.models import FileReach, FileScope, Identity, Ineligibility
from scorch.values import Choice
from tests.support.items import GENERAL, ME, RANDOM
from tests.support.providers import (
    CoreProvider,
    FakeProvider,
    other_parameters,
)
from tests.support.subjects import (
    SUBJECTS,
    changes,
    every_change,
    planned,
    subjects,
)

NOT_DELETABLE = Ineligibility(code="archived", message="in an archived channel")


@every_change
async def test_a_refusal_keeps_the_providers_own_words(subject):
    provider, plan = await planned(subject)
    provider.replies[subject.change("1")] = ProviderError(
        "time_limit", outcome="refused", message="The time limit has passed."
    )
    provider.replies[subject.change("2")] = ProviderError("denied", outcome="refused")
    result = await subject.engine(provider).apply(plan)
    assert [(failure.code, failure.reason) for failure in result.failures] == [
        ("time_limit", "The time limit has passed"),
        ("denied", None),
    ]
    # Reported only when the provider gave any.
    failures = result.model_dump(mode="json")["failures"]
    assert failures[0]["reason"] == "The time limit has passed"
    assert "reason" not in failures[1]


@pytest.mark.parametrize("where", ["request", "observer"])
@every_change
async def test_a_keyboard_interrupt_ends_apply_keeping_the_known_outcomes(
    subject, where
):
    # A second Ctrl-C raises KeyboardInterrupt in whichever frame is running.
    provider, plan = await planned(subject)

    def observer(event):
        if where == "observer" and event.status == subject.changed:
            raise KeyboardInterrupt

    if where == "request":
        provider.replies[subject.change("2")] = KeyboardInterrupt()
    with pytest.raises(CleanupInterruptedError) as caught:
        await subject.engine(provider).apply(plan, on_progress=observer)
    result = caught.value.result
    changed = getattr(result, subject.changed)
    if where == "request":
        assert provider.changes == changes(subject, "1", "2")
        assert (changed, result.failed) == (1, 1)
        assert result.failures == (subject.failure("2", "interrupted", True),)
    else:
        assert provider.changes == changes(subject, "1")
        assert (changed, result.failed) == (1, 0)


async def suspending_forever() -> NoReturn:
    """A reply that never answers, until the task is cancelled."""
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


@subjects
def test_an_interrupted_run_is_never_lost_in_a_task_group(subject):
    # Nothing cancelled the task: a group must not take the interrupt for a
    # cancellation of its own and end as if the run had finished. Like any
    # KeyboardInterrupt in a task, it ends the event loop itself, so the run
    # gets a loop of its own here.
    async def run() -> None:
        provider, plan = await planned(subject)
        provider.replies[subject.change("2")] = KeyboardInterrupt()
        async with asyncio.TaskGroup() as group:
            group.create_task(subject.engine(provider).apply(plan))

    with pytest.raises(CleanupInterruptedError) as caught:
        asyncio.run(run())
    assert caught.value.result.deleted == 1


@subjects
async def test_a_cancelled_run_stays_a_cancellation_its_canceller_handles(subject):
    # A timeout cancels the task and turns the cancellation into its own
    # TimeoutError; the known outcomes are on the error it came from.
    provider, plan = await planned(subject)
    provider.replies[subject.change("2")] = suspending_forever
    with pytest.raises(TimeoutError) as caught:
        async with asyncio.timeout(0.01):
            await subject.engine(provider).apply(plan)
    cancelled = caught.value.__cause__
    assert isinstance(cancelled, CleanupCancelledError)
    assert cancelled.result.deleted == 1


@pytest.mark.parametrize(
    "tampered",
    [
        pytest.param("not-own", id="not-own"),
        pytest.param("not-deletable", id="not-deletable"),
        pytest.param("after-upper-limit", id="after-upper-limit"),
        pytest.param(
            TimeBounds(end=datetime(2024, 1, 10, tzinfo=UTC)), id="narrowed-end"
        ),
        pytest.param(
            TimeBounds(start=datetime(2024, 1, 11, tzinfo=UTC)), id="narrowed-start"
        ),
        pytest.param(
            TimeBounds(end=datetime(2024, 1, 10, 12, tzinfo=UTC)),
            id="end-is-exclusive",
        ),
        pytest.param(
            TimeBounds(start=datetime(2024, 1, 10, 12, 0, 0, 1, tzinfo=UTC)),
            id="start-just-after",
        ),
    ],
)
@subjects
async def test_apply_rechecks_every_planned_item_before_any_change(subject, tampered):
    provider, plan = await planned(subject, [10])
    if tampered == "not-own":
        update = {subject.items_field: (subject.item(10, "someone"),)}
    elif tampered == "not-deletable":
        update = {subject.items_field: (subject.ineligible(10, NOT_DELETABLE),)}
    elif tampered == "after-upper-limit":
        update = {subject.items_field: (subject.item(20, "me"),)}
    else:
        update = {"bounds": tampered}
    with pytest.raises(ChatError, match="contains ineligible"):
        await subject.engine(provider).apply(plan.model_copy(update=update))
    assert provider.changes == []


@pytest.mark.parametrize("problem", ["missing", "uncallable", "mismatched"])
@subjects
async def test_an_unusable_change_operation_is_refused_before_changes(subject, problem):
    _, plan = await planned(subject, [1])
    provider = subject.provider([1])
    if problem == "missing":
        # The protocol method is absent: this fake changes nothing.
        provider = FakeProvider(identity=ME, channels=(GENERAL, RANDOM))
    elif problem == "mismatched":
        # Written against another version of the protocol.
        setattr(provider, subject.change("1").operation, other_parameters)
    else:
        setattr(provider, subject.change("1").operation, False)
    with pytest.raises(ChatError, match=subject.refusal) as caught:
        await subject.engine(provider).apply(plan)
    assert type(caught.value) is ChatError
    assert provider.log == []


@subjects
async def test_discovery_refuses_other_bounds_and_a_scope_that_resolves_to_nothing(
    subject,
):
    provider = subject.provider([1])
    engine = subject.engine(provider)
    with pytest.raises(ChatError, match=r"^Cleanup bounds must be TimeBounds\.$"):
        await engine.discover(["C1"], bounds={"end": datetime(2024, 1, 1, tzinfo=UTC)})
    assert provider.log == []
    with pytest.raises(ChatError, match="could be resolved"):
        await engine.discover(["C9"])
    assert provider.changes == []


@pytest.mark.parametrize(
    ("engine", "unfit", "noun"),
    [
        (MessageCleanup, FileRequest(), "Message"),
        (FileCleanup, MessageRequest(), "File"),
        (ReactionCleanup, FileRequest(), "Reaction"),
        (MessageCleanup, {"action": "delete"}, "Message"),
        # Made without its fields, it would rebuild as the defaults.
        (MessageCleanup, MessageRequest.__new__(MessageRequest), "Message"),
        (FileCleanup, FileRequest.__new__(FileRequest), "File"),
        (ReactionCleanup, ReactionRequest.__new__(ReactionRequest), "Reaction"),
    ],
    ids=[
        "message-of-file",
        "file-of-message",
        "reaction-of-file",
        "message-of-dict",
        "message-without-fields",
        "file-without-fields",
        "reaction-without-fields",
    ],
)
async def test_discovery_refuses_anything_but_the_subjects_request(engine, unfit, noun):
    provider = FakeProvider()
    refusal = rf"^{noun} cleanup options must be a {noun}Request\.$"
    with pytest.raises(ChatError, match=refusal):
        await engine(provider).discover(["C1"], request=unfit)
    assert provider.log == []


@pytest.mark.parametrize(
    ("name", "unchecked", "refusal", "offered"),
    [
        pytest.param(
            "message",
            MessageRequest.model_construct(action="purge"),
            "Unknown message action",
            MessageAction,
            id="message-action",
        ),
        pytest.param(
            "message",
            MessageRequest.model_construct(messages_scope="drafts"),
            "Unknown message scope",
            MessageScope,
            id="message-scope",
        ),
        pytest.param(
            "message",
            MessageRequest.model_construct(action="redact", messages_scope="scheduled"),
            "only ever deleted",
            None,
            id="message-redaction-of-scheduled",
        ),
        *(
            pytest.param(
                "file",
                FileRequest.model_construct(files_scope=files_scope),
                "Unknown file scope",
                FileScope,
                id=f"file-scope-{files_scope}",
            )
            for files_scope in ("channels and orphaned", "", None, True)
        ),
        pytest.param(
            "file",
            FileRequest.model_construct(file_reach="anywhere"),
            "Unknown file reach",
            FileReach,
            id="file-reach",
        ),
        *(
            pytest.param(
                "reaction",
                ReactionRequest.model_construct(scan=scan),
                "scan must be True or False",
                None,
                id=f"reaction-scan-{scan}",
            )
            for scan in (1, "yes", None)
        ),
    ],
)
async def test_a_request_built_without_validation_is_refused_before_any_call(
    name, unchecked, refusal, offered
):
    subject = next(subject for subject in SUBJECTS if subject.name == name)
    provider = subject.provider([1])
    engine = subject.engine(provider)
    with pytest.raises(ChatError, match=refusal) as caught:
        await engine.discover(["C1"], request=unchecked)
    if isinstance(engine, MessageCleanup):
        with pytest.raises(ChatError, match=refusal):
            engine.check_changes(unchecked)
    assert provider.log == []
    # The refusal of a value outside a closed set offers every member.
    if offered is not None:
        members = Choice[str](offered).values
        assert all(member in str(caught.value) for member in members)


@pytest.mark.parametrize("listing", ["missing", "other-parameters"])
@subjects
async def test_discovery_needs_the_subjects_listing_protocol(subject, listing):
    # Each subject's listing is optional: a provider lists what it can.
    if listing == "missing":
        provider = CoreProvider(identity=ME, channels=(GENERAL,))
    else:
        provider = subject.provider([1])
        setattr(provider, f"list_{subject.items_field}", other_parameters)
    with pytest.raises(ChatError, match=f"does not support {subject.name} discovery"):
        await subject.engine(provider).discover(["C1"])
    assert provider.log == []


@pytest.mark.parametrize("method", ["get_identity", "resolve_channels"])
@subjects
async def test_a_core_method_with_other_parameters_is_refused_before_any_call(
    subject, method
):
    provider = subject.provider([1])
    setattr(provider, method, other_parameters)
    with pytest.raises(ChatError, match="does not support the ChatProvider interface"):
        await subject.engine(provider).discover(["C1"])
    assert provider.log == []


def _unreadable_name(self: object) -> str:
    raise RuntimeError("PRIVATE_DETAIL")


@pytest.mark.parametrize("name", ["Not A Name", None, _unreadable_name])
@pytest.mark.parametrize("step", ["discover", "apply"])
@subjects
async def test_a_provider_without_a_valid_name_is_refused_privately(
    subject, step, name, monkeypatch
):
    # A plan is bound to the provider's name, so one that cannot be read
    # binds nothing, and its reason never reaches the refusal.
    provider, plan = await planned(subject, [1])
    provider.log.clear()
    if callable(name):
        monkeypatch.setattr(type(provider), "name", property(name), raising=False)
    else:
        provider.name = name
    engine = subject.engine(provider)
    with pytest.raises(ChatError, match=r"^Invalid provider name\.$") as caught:
        await (engine.discover(["C1"]) if step == "discover" else engine.apply(plan))
    assert "PRIVATE_DETAIL" not in str(caught.value)
    assert provider.log == []


class AgreeableIdentity(Identity):
    """An identity that claims to be every account."""

    def same_account(self, other: Identity) -> bool:
        del other
        return True


@subjects
async def test_an_identity_cannot_vouch_for_itself_before_a_change(subject):
    provider, plan = await planned(subject, [1])
    provider.identity = AgreeableIdentity(user_id="U-other", workspace_id="T-other")
    with pytest.raises(PlanIdentityError):
        await subject.engine(provider).apply(plan)
    assert provider.changes == []


def _look_alike(record):
    """An object with ``record``'s fields that is not the provider's record."""
    return SimpleNamespace(**dict(record))


MALFORMED = {
    "identity-none": ("identity", lambda subject: None),
    "identity-look-alike": ("identity", lambda subject: _look_alike(ME)),
    "channel-look-alike": ("channels", lambda subject: [_look_alike(GENERAL)]),
    "item-look-alike": (
        "items",
        lambda subject: [_look_alike(subject.item(1, ME.user_id))],
    ),
}


@pytest.mark.parametrize(("answer", "value"), MALFORMED.values(), ids=MALFORMED)
@subjects
async def test_a_malformed_provider_answer_is_refused_before_it_is_used(
    subject, answer, value
):
    provider = subject.provider([1])
    target = subject.items_field if answer == "items" else answer
    setattr(provider, target, value(subject))
    with pytest.raises(ChatError, match=r"^The provider returned an invalid"):
        await subject.engine(provider).discover(["C1"])


@subjects
async def test_a_malformed_identity_is_refused_before_a_change(subject):
    provider, plan = await planned(subject, [1])
    # A provider may return anything past the type checker.
    provider.identity = cast("Identity", None)
    with pytest.raises(ChatError, match=r"^The provider returned an invalid identity"):
        await subject.engine(provider).apply(plan)
    assert provider.changes == []
