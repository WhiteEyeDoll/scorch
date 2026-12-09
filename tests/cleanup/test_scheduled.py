"""Deleting the messages the user scheduled and has not sent yet.

A scheduled message is selected by the conversation it is to be sent to,
limited by its send time, and only ever deleted, without a fallback.
"""

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    MessageCleanup,
    MessageFailure,
    MessagePlan,
    MessageRequest,
    MessageScope,
    TimeBounds,
)
from scorch.errors import ChatError, ProviderError
from scorch.providers.models import ALL_DATES, Channel, Identity, Message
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
        ("sent_and_scheduled", [("C1", "1", False), ("C1", "1", True)]),
    ],
)
async def test_the_scope_chooses_sent_scheduled_or_both_in_the_selection(
    scope: MessageScope, expected
):
    fake = scheduling()
    plan = await MessageCleanup(fake).discover(
        ["general"], request=MessageRequest(scope=scope)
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
    fake = Mixing(identity=ME, channels=[GENERAL], messages=scheduling().messages)
    plan = await MessageCleanup(fake).discover(
        ["general"], request=MessageRequest(scope=scope)
    )
    assert planned_ids(plan) == expected


async def test_an_excluded_conversation_keeps_its_scheduled_messages():
    fake = scheduling()
    plan = await MessageCleanup(fake).discover(
        ["general", "random"], exclude=["C2"], request=MessageRequest(scope="scheduled")
    )
    assert planned_ids(plan) == [("C1", "1", True)]


async def test_the_time_limits_apply_to_the_send_time():
    fake = scheduling()
    fake.honour_bounds = True
    bounds = TimeBounds(start=noon(10))
    plan = await MessageCleanup(fake).discover(
        ["general"], bounds=bounds, request=MessageRequest(scope="sent_and_scheduled")
    )
    assert planned_ids(plan) == [("C1", "1", True)]
    assert {listing.bounds for listing in fake.listings} == {bounds}


async def test_each_message_gets_its_own_deletion_and_outcomes_are_counted():
    fake = scheduling()
    engine = MessageCleanup(fake)
    plan = await engine.discover(
        ["general"], request=MessageRequest(scope="sent_and_scheduled")
    )
    result = await engine.apply(plan)
    assert fake.changes == [deletion("1"), scheduled_deletion("1")]
    assert (result.deleted, result.already_gone, result.failed) == (2, 0, 0)


async def test_a_refused_scheduled_deletion_has_no_fallback_and_is_marked():
    # Even an action with a fallback and a refusal that offers one leave a
    # scheduled message as it is, and its failure says it was scheduled.
    fake = scheduling()
    fake.replies[scheduled_deletion("1")] = ProviderError(
        "delete_denied", outcome="refused", fallback="redact"
    )
    engine = MessageCleanup(fake)
    plan = await engine.discover(
        ["general"],
        request=MessageRequest(action="delete_or_redact", scope="scheduled"),
    )
    result = await engine.apply(plan)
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
        engine.check_changes(MessageRequest(scope=scope))
    with pytest.raises(ChatError, match="scheduled messages"):
        await engine.discover(["general"], request=MessageRequest(scope=scope))
    assert fake.log == []


@pytest.mark.parametrize("action", ["redact", "redact_or_delete"])
async def test_only_a_deletion_covers_scheduled_messages(action):
    fake = scheduling()
    engine = MessageCleanup(fake)
    # A request built without validation is refused by the engine itself.
    bypassed = MessageRequest.model_construct(action=action, scope="scheduled")
    with pytest.raises(ChatError, match="Only a message deletion"):
        await engine.discover(["general"], request=bypassed)
    with pytest.raises(ChatError, match="Only a message deletion"):
        engine.check_changes(bypassed)
    with pytest.raises(ValidationError, match="Only a message deletion"):
        MessageRequest(action=action, scope="scheduled")
    with pytest.raises(ValidationError, match="Only a message deletion"):
        MessagePlan(
            provider="fake",
            identity=ME,
            channels=(Channel(id="C1", name="general"),),
            messages=(),
            action=action,
            messages_scope="scheduled",
        )
    assert fake.log == []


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
