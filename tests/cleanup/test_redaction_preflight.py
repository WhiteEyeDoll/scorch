"""What a message action may and may not change before the first edit.

Redaction is opt-in, chosen once at discovery and recorded on the plan, and it
never relaxes which messages a plan may hold.
"""

from datetime import UTC, datetime

import pytest

from scorch.cleanup import (
    CleanupProgress,
    MessageAction,
    MessageCleanup,
    MessageRequest,
    TimeBounds,
)
from scorch.errors import ChatError
from scorch.values import Choice
from tests.support.items import GENERAL
from tests.support.providers import (
    GET_IDENTITY,
    RESOLVE_CHANNELS,
    DeletingRedactingProvider,
    deletion,
    listed,
    message_plan,
    redaction,
    refusal,
)


async def test_the_default_policy_never_redacts_even_when_capable():
    provider = DeletingRedactingProvider()
    provider.messages = list(message_plan(provider).messages)
    provider.replies[deletion("a")] = refusal()
    cleanup = MessageCleanup(provider)
    plan = await cleanup.discover([GENERAL.id])
    assert plan.action == "delete"
    events: list[CleanupProgress] = []
    result = await cleanup.apply(plan, on_progress=events.append)
    assert (result.deleted, result.redacted, result.failed) == (2, 0, 1)
    assert result.failures[0].code == "delete_denied"
    assert provider.changes == [*map(deletion, "abc")]
    assert not any(event.status in {"redacting", "redacted"} for event in events)


async def test_an_unknown_policy_is_refused_before_any_call_or_event():
    provider = DeletingRedactingProvider()
    cleanup = MessageCleanup(provider)
    with pytest.raises(ChatError, match="Unknown message action") as caught:
        await cleanup.discover(
            [GENERAL.id], request=MessageRequest.model_construct(action="purge")
        )
    # The refusal offers every action there is.
    actions = Choice[MessageAction](MessageAction).values
    assert all(action in str(caught.value) for action in actions)
    # A plan that bypassed validation is rebuilt, and refused, before apply acts.
    plan = message_plan(provider).model_copy(update={"action": "purge"})
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match=r"^Invalid message cleanup plan\.$"):
        await cleanup.apply(plan, on_progress=events.append)
    assert provider.log == events == []


@pytest.mark.parametrize(
    "action", ["delete", "redact", "delete_or_redact", "redact_or_delete"]
)
async def test_every_policy_refuses_a_plan_holding_an_undeletable_message(action):
    # Redaction needs no deletion, but a message the provider marks not
    # deletable (a system notice, a bot post) is never the user's to change.
    provider = DeletingRedactingProvider()
    plan = message_plan(provider, action=action)
    undeletable = plan.messages[-1].model_copy(update={"deletable": False})
    plan = plan.model_copy(update={"messages": (*plan.messages[:-1], undeletable)})
    events: list[CleanupProgress] = []
    with pytest.raises(ChatError, match="contains ineligible"):
        await MessageCleanup(provider).apply(plan, on_progress=events.append)
    assert provider.log == events == []


async def test_a_redaction_plan_holds_only_own_deletable_messages_in_scope_and_bounds(
    redacting_action,
):
    provider = DeletingRedactingProvider()
    source = message_plan(provider, "abcde")
    messages = [source.messages[0]] + [
        source.messages[i].model_copy(update=updates)
        for i, updates in enumerate(
            [
                {"channel_id": "other"},
                {"author_id": "other"},
                {"deletable": False},
                {"created_at": datetime(2025, 1, 1, tzinfo=UTC)},
            ],
            start=1,
        )
    ]
    # Every candidate comes back, whatever channel is listed.
    provider.messages = messages
    provider.overshare = True
    provider.replies = {deletion(id): refusal() for id in "abcde"}

    cleanup = MessageCleanup(provider)
    plan = await cleanup.discover(
        [GENERAL.id],
        bounds=TimeBounds(end=source.bounds.end),
        request=MessageRequest(action=redacting_action),
    )
    assert [message.id for message in plan.messages] == ["a"]
    assert plan.ineligible == 1
    result = await cleanup.apply(plan)
    assert (result.eligible, result.redacted, result.failed) == (1, 1, 0)
    assert provider.received("redact_message") == list(plan.messages)
    discovery = [RESOLVE_CHANNELS, GET_IDENTITY, listed(GENERAL.id), GET_IDENTITY]
    if redacting_action == "redact":
        assert provider.log == [*discovery, redaction("a")]
    else:
        assert provider.log == [*discovery, deletion("a"), redaction("a")]


POLICIES = ["delete", "redact", "delete_or_redact", "redact_or_delete"]


@pytest.mark.parametrize("action", POLICIES)
async def test_an_empty_plan_under_any_policy_only_checks_the_identity(action):
    provider = DeletingRedactingProvider()
    plan = message_plan(provider, "", action=action)
    events: list[CleanupProgress] = []
    result = await MessageCleanup(provider).apply(plan, on_progress=events.append)
    assert (result.eligible, result.deleted, result.redacted) == (0, 0, 0)
    assert provider.log == [GET_IDENTITY]
    assert events[-1].status == "complete"


@pytest.mark.parametrize("action", POLICIES)
async def test_every_policy_changes_only_the_frozen_scope(action):
    provider = DeletingRedactingProvider()
    provider.messages = list(message_plan(provider, "ab").messages)
    cleanup = MessageCleanup(provider)
    plan = await cleanup.discover([GENERAL.id], request=MessageRequest(action=action))
    assert [message.id for message in plan.messages] == ["a", "b"]
    # A message posted after discovery is not changed: apply lists nothing.
    provider.messages.extend(
        message.model_copy(update={"id": "late"})
        for message in message_plan(provider, "x").messages
    )
    await cleanup.apply(plan)
    first = redaction if action.startswith("redact") else deletion
    assert provider.changes == [first("a"), first("b")]
