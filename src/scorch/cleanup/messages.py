"""Provider-neutral discovery, deletion, and redaction of the user's own messages,
and deletion of the ones they scheduled and have not sent yet."""

from collections.abc import Callable, Hashable, Mapping, Sequence
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from scorch.cleanup._engine import (
    ALWAYS,
    Cleanup,
    DiscoveryNotes,
    Scope,
    SubjectRules,
    Triage,
    Verdict,
    agreed,
)
from scorch.cleanup._execution import ChangeOperations, Operation, Step, first_step
from scorch.cleanup._validation import (
    RefusingChoice,
    checked_arguments,
    checked_request,
)
from scorch.cleanup.models import (
    FailureCause,
    MessageAction,
    MessageFailure,
    MessageScope,
    Plan,
)
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import (
    MessageDeleter,
    MessageLister,
    MessageRedactor,
    ScheduledMessageDeleter,
    ScheduledMessageLister,
)
from scorch.providers.conformance import conforms
from scorch.providers.events import DiscoveryNote
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    Ineligibility,
    LimitationCondition,
    Message,
    TimeBounds,
)
from scorch.values import unique_by


def _key(message: Message) -> Hashable:
    # A scheduled message's ID may equal a sent message's.
    return (message.channel_id, message.id, message.scheduled)


# The actions a scope that covers scheduled messages admits. A scheduled
# message is only ever deleted: only an action whose first change is a
# deletion reaches one, and a plan of scheduled messages alone has nothing
# for a fallback to change.
_SCHEDULED_ACTIONS: Mapping[MessageScope, frozenset[MessageAction]] = MappingProxyType(
    {
        "sent_and_scheduled": frozenset({"delete", "delete_or_redact"}),
        "scheduled": frozenset({"delete"}),
    }
)


def _check_scope(action: MessageAction, scope: MessageScope) -> None:
    """Refuse an ``action`` that cannot change every message ``scope``
    covers, with an error a front end can tell by its type."""
    admitted = _SCHEDULED_ACTIONS.get(scope)
    if admitted is not None and action not in admitted:
        raise PydanticCustomError(
            "scheduled_only_deleted",
            "A scheduled message is only ever deleted: only a message deletion "
            "covers scheduled messages, and only one without a fallback covers "
            "them alone.",
        )


class MessageRequest(Record):
    """What a message discovery is for: the ``action`` that changes the sent
    messages, and the ``messages_scope``, whether it covers the user's sent
    messages, their scheduled ones, or both. The plan records both."""

    action: MessageAction = "delete"
    messages_scope: MessageScope = "sent"

    @model_validator(mode="after")
    def _scheduled_only_deleted(self) -> Self:
        _check_scope(self.action, self.messages_scope)
        return self


class MessagePlan(Plan):
    """A provider-bound discovery snapshot, not proof of complete chat history.

    ``action`` is how ``apply()`` changes the sent messages; discovery chose
    them for it. ``messages_scope`` says whether the plan covers the user's
    sent messages, their scheduled ones, or both; a scheduled message is only
    ever deleted, without a fallback.
    """

    channels: tuple[Channel, ...] = Field(min_length=1)
    messages: Annotated[
        tuple[Message, ...],
        unique_by(_key, "A message cleanup plan holds each message once."),
    ]
    action: MessageAction = "delete"
    messages_scope: MessageScope = "sent"
    # Discovery notes: search hits that authoritative reads showed to be gone,
    # and whether the platform hid older history.
    stale_candidates: int = Field(default=0, ge=0)
    history_limited: bool = False
    # Under a redact-only action: own messages left out because the platform
    # refuses to edit them where they are (Slack: archived channels).
    not_editable: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _scheduled_only_deleted(self) -> Self:
        _check_scope(self.action, self.messages_scope)
        return self


ACTIONS = RefusingChoice[MessageAction](MessageAction, label="message action")
MESSAGE_SCOPES = RefusingChoice[MessageScope](MessageScope, label="message scope")


_DELETE = Operation[Message](
    capability="message_delete",
    find=lambda provider: (
        provider.delete_message if isinstance(provider, MessageDeleter) else None
    ),
    refusal="This provider does not support message deletion.",
    kind="delete",
)
_REDACT = Operation[Message](
    capability="message_redact",
    find=lambda provider: (
        provider.redact_message if isinstance(provider, MessageRedactor) else None
    ),
    refusal="This provider does not support message redaction.",
    kind="redact",
)
# A scheduled message is deleted before it is sent; nothing else is done to
# one, so its deletion has no fallback.
_DELETE_SCHEDULED = ChangeOperations(
    first=Operation[Message](
        capability="scheduled_message_delete",
        find=lambda provider: (
            provider.delete_scheduled_message
            if isinstance(provider, ScheduledMessageDeleter)
            else None
        ),
        refusal="This provider does not support deleting scheduled messages.",
        kind="delete",
    )
)

# Each action's change. A fallback runs only after a definitive refusal the
# provider marks for it; deleting after a refused edit is a step up, so only
# the action that names it does so.
_CHANGES: Mapping[MessageAction, ChangeOperations[Message]] = MappingProxyType(
    {
        "delete": ChangeOperations(first=_DELETE),
        "redact": ChangeOperations(first=_REDACT),
        "delete_or_redact": ChangeOperations(first=_DELETE, fallback=_REDACT),
        "redact_or_delete": ChangeOperations(first=_REDACT, fallback=_DELETE),
    }
)


def _choices(request: MessageRequest) -> None:
    """Refuse a request whose action or scope is no member of its set."""
    ACTIONS.checked(request.action)
    MESSAGE_SCOPES.checked(request.messages_scope)


def _subject_verdict(plan: MessagePlan) -> Callable[[Message], Verdict]:
    selected = frozenset(channel.id for channel in plan.channels)
    action, scope = plan.action, plan.messages_scope

    def verdict(message: Message) -> Verdict:
        # Each action needs what the service lets the user do: a deletion
        # needs ``deletable``, a redaction ``can_edit``, and an action with a
        # fallback either one, for the step that can. A scheduled message
        # is only ever deleted.
        if message.channel_id not in selected:
            return "outside"
        if message.scheduled:
            if scope == "sent":
                return "outside"
            return "planned" if message.deletable else "ineligible"
        if scope == "scheduled":
            return "outside"
        deletable, editable = message.deletable, message.can_edit
        if action == "delete":
            return "planned" if deletable else "ineligible"
        if action == "redact":
            if editable:
                return "planned"
            # Deletable but not editable: redact_or_delete reaches it.
            return "not_editable" if deletable else "ineligible"
        return "planned" if deletable or editable else "ineligible"

    return verdict


def _reason(plan: MessagePlan, message: Message) -> Ineligibility | None:
    """Why the plan cannot change a message it judged ineligible: a
    redact-only plan cannot edit it; any other, delete it."""
    if plan.action == "redact":
        return message.edit_reason
    return message.ineligible_reason


def _deleted(plan: MessagePlan) -> tuple[Message, ...]:
    """The sent messages ``plan`` may delete: with an action that deletes,
    first or as the fallback, each the service lets the user delete."""
    if plan.action == "redact":
        return ()
    return tuple(
        message
        for message in plan.messages
        if message.deletable and not message.scheduled
    )


def _conditions(plan: MessagePlan) -> frozenset[LimitationCondition]:
    """The limitation conditions ``plan`` meets: whether it may delete a
    sent message, and whether it may redact one, which it does, first or as
    the fallback, only to a message the service lets the user edit."""
    met = set(ALWAYS)
    if _deleted(plan):
        met.add("deletes")
    if plan.action != "delete" and any(message.can_edit for message in plan.messages):
        met.add("redacts")
    return frozenset(met)


def _discovered(
    plan: MessagePlan, triage: Triage[Message], notes: DiscoveryNotes
) -> MessagePlan:
    return plan.model_copy(
        update={
            "messages": triage.planned,
            "not_editable": triage.not_editable,
            "stale_candidates": notes.counts["stale_candidate"],
            "history_limited": notes.seen("history_limited"),
        }
    )


def _order(message: Message) -> tuple[bool | str | datetime, ...]:
    """Scheduled messages first, the soonest to be sent first, then the sent
    ones by channel and time: one left for later may be sent meanwhile, which
    no deletion can take back."""
    if message.scheduled:
        return (False, message.created_at, message.channel_id, message.id)
    return (True, message.channel_id, message.created_at, message.id)


def _failure(message: Message, cause: FailureCause) -> MessageFailure:
    failure = MessageFailure.of(
        cause, channel_id=message.channel_id, message_id=message.id
    )
    return (
        failure.model_copy(update={"scheduled": True}) if message.scheduled else failure
    )


_MESSAGES = SubjectRules[Message, MessagePlan](
    noun="message",
    name="messages",
    item=Message,
    plan=MessagePlan,
    items=lambda plan: plan.messages,
    key=_key,
    owner=lambda message: message.author_id,
    reconcile=agreed,
    subject_verdict=_subject_verdict,
    order=_order,
    discovered=_discovered,
    collects_notes=True,
    failure=_failure,
    reason=_reason,
    conditions=_conditions,
    marked=lambda plan: frozenset(
        code for message in _deleted(plan) for code in message.marks
    ),
)


def _sent_steps(
    provider: ChatProvider, action: MessageAction
) -> Callable[[Message], Step[Message]]:
    """How ``action`` changes each sent message, bound to ``provider`` now,
    the fallback included, so a change it cannot make is refused before
    the first one."""
    change = _CHANGES[action]
    if change.fallback is None:
        first = first_step(provider, change)
        return lambda _message: first
    both = first_step(provider, change)
    delete = first_step(provider, _CHANGES["delete"])
    redact = first_step(provider, _CHANGES["redact"])

    def step(message: Message) -> Step[Message]:
        # Only a message the service lets the user both delete and edit is
        # sent the first change with its fallback. Any other is sent the one
        # change it allows, without a fallback, so no request goes out that
        # the service is known to refuse.
        if message.deletable and message.can_edit:
            return both
        return delete if message.deletable else redact

    return step


def _steps(
    provider: ChatProvider, action: MessageAction, scope: MessageScope
) -> Callable[[Message], Step[Message]]:
    """How a plan of ``action`` over ``scope`` changes each message, every
    change it needs bound to ``provider`` now."""
    sent = None if scope == "scheduled" else _sent_steps(provider, action)
    scheduled = None if scope == "sent" else first_step(provider, _DELETE_SCHEDULED)

    def step(message: Message) -> Step[Message]:
        if message.scheduled and scheduled is not None:
            return scheduled
        if not message.scheduled and sent is not None:
            return sent(message)
        # Unreachable for the plan's own messages, which its scope admits;
        # refused rather than guessed.
        raise ChatError("Invalid message cleanup plan.")

    return step


# What a message discovery is for unless its caller says: deleting the
# user's sent messages.
_SENT_DELETED = MessageRequest()


class MessageCleanup(Cleanup[Message, MessagePlan]):
    _rules = _MESSAGES

    def _steps(self, plan: MessagePlan) -> Callable[[Message], Step[Message]]:
        return _steps(self.provider, plan.action, plan.messages_scope)

    def check_changes(self, request: MessageRequest = _SENT_DELETED) -> None:
        """Refuse, with ``ChatError``, a provider that cannot make the
        changes of ``request``'s action, its fallback included, or delete
        scheduled messages when its scope covers them, before anything is
        discovered.

        ``apply()`` checks again before the first change.
        """
        checked = checked_request(
            request, MessageRequest, noun="message", check=_choices
        )
        _steps(self.provider, checked.action, checked.messages_scope)

    async def discover(
        self,
        include: Sequence[str],
        *,
        bounds: TimeBounds = ALL_DATES,
        exclude: Sequence[str] = (),
        on_note: Callable[[DiscoveryNote], None] | None = None,
        request: MessageRequest = _SENT_DELETED,
    ) -> MessagePlan:
        """Discover within the provider's final scope and the UTC bounds,
        for ``request``, which the plan records for ``apply()``: the sent
        messages its action may change, the scheduled ones, or both, as its
        scope says. The bounds apply to a scheduled message's send time.

        ``on_note`` receives every provider discovery note synchronously, as it
        happens; the plan records only the stale-candidate and limited-history
        notes.
        """
        arguments = checked_arguments(include, exclude, bounds, noun="message")
        checked = checked_request(
            request, MessageRequest, noun="message", check=_choices
        )
        action, scope = checked.action, checked.messages_scope
        lister = None if scope == "scheduled" else self._reader(MessageLister)
        scheduled = None if scope == "sent" else self._scheduled_reader()

        async def listing(found: Scope) -> list[Message]:
            listed: list[Message] = []
            if lister is not None:
                listed.extend(
                    await lister.list_messages(
                        found.identity, found.channels, bounds=arguments.bounds
                    )
                )
            if scheduled is not None:
                listed.extend(
                    await scheduled.list_scheduled_messages(
                        found.identity, found.channels, bounds=arguments.bounds
                    )
                )
            return listed

        return await self._discover(
            arguments,
            listing,
            draft=partial(
                MessagePlan, messages=(), action=action, messages_scope=scope
            ),
            on_note=on_note,
        )

    def _scheduled_reader(self) -> ScheduledMessageLister:
        """The provider as the read that lists scheduled messages, or
        ``ChatError`` before any request."""
        if not conforms(self.provider, ScheduledMessageLister):
            raise ChatError("This provider does not support scheduled messages.")
        return self.provider
