"""Deleting the messages the user scheduled and has not sent yet.

A scheduled message is selected by the conversation it is to be sent to,
limited by its send time, and only ever deleted, without a fallback.
"""

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    IneligibleCount,
    MessageAction,
    MessageCleanup,
    MessageFailure,
    MessagePlan,
    MessageRequest,
    MessageScope,
    TimeBounds,
)
from scorch.errors import ChatError, ProviderError
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    Identity,
    Ineligibility,
    Message,
)
from tests.support.items import GENERAL, ME, RANDOM, message, noon
from tests.support.providers import (
    DeletingRedactingProvider,
    SchedulingProvider,
    deletion,
    redaction,
    scheduled_deletion,
)


def scheduling() -> SchedulingProvider:
    """My sent message 1 and my message 1 scheduled for the 20th in general,
    and my message 2 scheduled in random: the scheduled message 1 shares the
    sent one's ID."""
    return SchedulingProvider(
        identity=ME,
        channels=[GENERAL, RANDOM],
        messages=[
            message("1", day=5),
            message("1", day=20, scheduled=True),
            message("2", "C2", day=20, scheduled=True),
        ],
    )


def planned_ids(plan: MessagePlan) -> list[tuple[str, str, bool]]:
    return [
        (message.channel_id, message.id, message.scheduled) for message in plan.messages
    ]


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ("sent", [("C1", "1", False)]),
        ("scheduled", [("C1", "1", True)]),
        ("sent_and_scheduled", [("C1", "1", True), ("C1", "1", False)]),
    ],
)
async def test_the_scope_chooses_sent_scheduled_or_both_in_the_selection(
    scope: MessageScope, expected
):
    fake = scheduling()
    plan = await MessageCleanup(fake).discover(
        ["general"], request=MessageRequest(messages_scope=scope)
    )
    assert planned_ids(plan) == expected
    assert plan.messages_scope == scope


class Mixing(SchedulingProvider):
    """Lists its scheduled messages with the sent ones, and sent messages
    with the scheduled ones."""

    async def list_messages(
        self, identity: Identity, channels, *, bounds: TimeBounds = ALL_DATES
    ) -> list[Message]:
        return list(self.messages)

    async def list_scheduled_messages(
        self, identity: Identity, channels, *, bounds: TimeBounds = ALL_DATES
    ) -> list[Message]:
        return list(self.messages)


@pytest.mark.parametrize(
    ("scope", "expected"),
    [("sent", [("C1", "1", False)]), ("scheduled", [("C1", "1", True)])],
)
async def test_the_engine_keeps_each_scope_whatever_the_provider_lists(
    scope: MessageScope, expected
):
    # The engine owns the scope: a scheduled message never enters a plan of
    # sent messages, nor a sent one a plan of scheduled messages.
    # It also keeps its own limits and authorship: a scheduled message to be
    # sent after the end, and another user's, stay out whatever is listed.
    listed = [
        *scheduling().messages,
        message("3", day=25, scheduled=True),
        message("4", author="someone", day=20, scheduled=True),
    ]
    fake = Mixing(identity=ME, channels=[GENERAL], messages=listed)
    plan = await MessageCleanup(fake).discover(
        ["general"],
        bounds=TimeBounds(end=noon(21)),
        request=MessageRequest(messages_scope=scope),
    )
    assert planned_ids(plan) == expected


async def test_an_excluded_conversation_keeps_its_scheduled_messages():
    fake = scheduling()
    plan = await MessageCleanup(fake).discover(
        ["general", "random"],
        exclude=["C2"],
        request=MessageRequest(messages_scope="scheduled"),
    )
    assert planned_ids(plan) == [("C1", "1", True)]


async def test_the_time_limits_apply_to_the_send_time():
    fake = scheduling()
    fake.honour_bounds = True
    bounds = TimeBounds(start=noon(10))
    plan = await MessageCleanup(fake).discover(
        ["general"],
        bounds=bounds,
        request=MessageRequest(messages_scope="sent_and_scheduled"),
    )
    assert planned_ids(plan) == [("C1", "1", True)]
    assert {listing.bounds for listing in fake.listings} == {bounds}


async def test_each_message_gets_its_own_deletion_and_outcomes_are_counted():
    fake = scheduling()
    engine = MessageCleanup(fake)
    plan = await engine.discover(
        ["general"], request=MessageRequest(messages_scope="sent_and_scheduled")
    )
    result = await engine.apply(plan)
    assert fake.changes == [scheduled_deletion("1"), deletion("1")]
    assert (result.deleted, result.already_gone, result.failed) == (2, 0, 0)


async def test_a_refused_scheduled_deletion_has_no_fallback_and_is_marked():
    # Even a plan whose action has a fallback for the sent messages, and a
    # refusal that offers one, leave a scheduled message as it is, and its
    # failure says it was scheduled.
    fake = scheduling()
    fake.replies[scheduled_deletion("1")] = ProviderError(
        "delete_denied", outcome="refused", fallback="redact"
    )
    engine = MessageCleanup(fake)
    plan = await engine.discover(
        ["general"],
        request=MessageRequest(
            action="delete_or_redact", messages_scope="sent_and_scheduled"
        ),
    )
    result = await engine.apply(plan)
    assert fake.changes == [scheduled_deletion("1"), deletion("1")]
    assert redaction("1") not in fake.changes
    assert result.failures == (
        MessageFailure(
            channel_id="C1",
            message_id="1",
            code="delete_denied",
            scheduled=True,
        ),
    )


@pytest.mark.parametrize("scope", ["scheduled", "sent_and_scheduled"])
async def test_a_provider_without_scheduled_messages_is_refused_before_any_read(
    scope: MessageScope,
):
    fake = DeletingRedactingProvider(
        identity=ME, channels=[GENERAL], messages=[message("1")]
    )
    engine = MessageCleanup(fake)
    with pytest.raises(ChatError, match="scheduled messages"):
        engine.check_changes(MessageRequest(messages_scope=scope))
    with pytest.raises(ChatError, match="scheduled messages"):
        await engine.discover(["general"], request=MessageRequest(messages_scope=scope))
    assert fake.log == []


@pytest.mark.parametrize(
    ("action", "scope"),
    [
        ("redact", "scheduled"),
        ("redact_or_delete", "scheduled"),
        ("redact", "sent_and_scheduled"),
        ("redact_or_delete", "sent_and_scheduled"),
        # A fallback would have nothing to change in scheduled messages alone.
        ("delete_or_redact", "scheduled"),
    ],
)
async def test_only_a_deletion_covers_scheduled_messages(
    action: MessageAction, scope: MessageScope
):
    fake = scheduling()
    engine = MessageCleanup(fake)
    refusal = "only ever deleted"
    # A request built without validation is refused by the engine itself.
    bypassed = MessageRequest.model_construct(action=action, messages_scope=scope)
    with pytest.raises(ChatError, match=refusal):
        await engine.discover(["general"], request=bypassed)
    with pytest.raises(ChatError, match=refusal):
        engine.check_changes(bypassed)
    with pytest.raises(ValidationError, match=refusal):
        MessageRequest(action=action, messages_scope=scope)
    with pytest.raises(ValidationError, match=refusal):
        MessagePlan(
            provider="fake",
            identity=ME,
            channels=(Channel(id="C1", name="general"),),
            messages=(),
            action=action,
            messages_scope=scope,
        )
    assert fake.log == []


async def test_scheduled_messages_are_deleted_first_the_soonest_first():
    # One left for later may be sent meanwhile, which no deletion takes back,
    # so every scheduled message is deleted before the sent ones, in the
    # order they are to be sent, whatever their channel.
    fake = SchedulingProvider(
        identity=ME,
        channels=[GENERAL, RANDOM],
        messages=[
            message("1", day=5),
            message("2", "C2", day=4),
            message("3", day=22, scheduled=True),
            message("4", "C2", day=21, scheduled=True),
            message("5", day=21, scheduled=True),
        ],
    )
    engine = MessageCleanup(fake)
    plan = await engine.discover(
        ["general", "random"],
        request=MessageRequest(messages_scope="sent_and_scheduled"),
    )
    assert planned_ids(plan) == [
        ("C1", "5", True),
        ("C2", "4", True),
        ("C1", "3", True),
        ("C1", "1", False),
        ("C2", "2", False),
    ]
    await engine.apply(plan)
    assert fake.changes == [
        scheduled_deletion("5"),
        scheduled_deletion("4"),
        scheduled_deletion("3"),
        deletion("1"),
        deletion("2"),
    ]


async def test_a_scheduled_message_the_service_will_not_delete_is_ineligible():
    reason = Ineligibility(code="locked", message="locked by the service")
    fake = SchedulingProvider(
        identity=ME,
        channels=[GENERAL],
        messages=[message("1", day=20, scheduled=True, reason=reason)],
    )
    plan = await MessageCleanup(fake).discover(
        ["general"], request=MessageRequest(messages_scope="scheduled")
    )
    assert plan.messages == ()
    assert plan.ineligible == 1
    assert plan.ineligible_reasons == (IneligibleCount(reason=reason, count=1),)


class _Fickle(MessageRequest):
    """A deletion of scheduled messages that answers, when asked, that its
    action is a redaction, which may not reach them."""

    def __getattribute__(self, name: str) -> object:
        if name == "action":
            return "redact"
        return super().__getattribute__(name)


async def test_the_engine_uses_the_request_it_rebuilt_never_the_callers_object():
    fake = scheduling()
    fickle = _Fickle.model_construct(action="delete", messages_scope="scheduled")
    plan = await MessageCleanup(fake).discover(["general"], request=fickle)
    assert (type(plan.action), plan.action) == (str, "delete")
    assert planned_ids(plan) == [("C1", "1", True)]


async def test_a_plan_holding_a_message_outside_its_scope_changes_nothing():
    # A caller that slipped a scheduled message into a plan of sent messages
    # is refused before the first change.
    fake = scheduling()
    engine = MessageCleanup(fake)
    plan = await engine.discover(["general"])
    slipped = plan.model_copy(update={"messages": tuple(fake.messages[:2])})
    with pytest.raises(ChatError):
        await engine.apply(slipped)
    assert fake.changes == []
