"""Provider-neutral discovery, deletion, and redaction of the user's own messages."""

from collections.abc import Callable, Hashable, Mapping, Sequence
from functools import partial
from types import MappingProxyType
from typing import Annotated

from pydantic import Field

from scorch.cleanup._engine import (
    ALWAYS,
    Cleanup,
    DiscoveryNotes,
    SubjectRules,
    Triage,
    Verdict,
    agreed,
    every_item,
)
from scorch.cleanup._execution import ChangeOperations, Operation, Step, first_step
from scorch.cleanup._validation import RefusingChoice, checked_arguments
from scorch.cleanup.models import FailureCause, MessageAction, MessageFailure, Plan
from scorch.providers.capabilities import (
    MessageDeleter,
    MessageLister,
    MessageRedactor,
)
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
    return (message.channel_id, message.id)


class MessagePlan(Plan):
    """A provider-bound discovery snapshot, not proof of complete chat history.

    ``action`` is how ``apply()`` changes the messages; discovery chose them
    for it.
    """

    channels: tuple[Channel, ...] = Field(min_length=1)
    messages: Annotated[
        tuple[Message, ...],
        unique_by(_key, "A message cleanup plan holds each message once."),
    ]
    action: MessageAction = "delete"
    # Discovery notes: search hits that authoritative reads showed to be gone,
    # and whether the platform hid older history.
    stale_candidates: int = Field(default=0, ge=0)
    history_limited: bool = False
    # Under a redact-only action: own messages left out because the platform
    # refuses to edit them where they are (Slack: archived channels).
    not_editable: int = Field(default=0, ge=0)


ACTIONS = RefusingChoice[MessageAction](MessageAction, label="message action")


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


def _subject_verdict(plan: MessagePlan) -> Callable[[Message], Verdict]:
    selected = frozenset(channel.id for channel in plan.channels)
    action = plan.action

    def verdict(message: Message) -> Verdict:
        # Each action needs what the service lets the user do: a deletion
        # needs ``deletable``, a redaction ``can_edit``, and an action with a
        # fallback either one, for the step that can.
        if message.channel_id not in selected:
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
    """The messages ``plan`` may delete: with an action that deletes, first
    or as the fallback, each the service lets the user delete."""
    if plan.action == "redact":
        return ()
    return tuple(message for message in plan.messages if message.deletable)


def _conditions(plan: MessagePlan) -> frozenset[LimitationCondition]:
    """The limitation conditions ``plan`` meets: whether it may delete a
    message, and whether it may redact one, which it does, first or as the
    fallback, only to a message the service lets the user edit."""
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


def _failure(message: Message, cause: FailureCause) -> MessageFailure:
    return MessageFailure.of(
        cause, channel_id=message.channel_id, message_id=message.id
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
    order=lambda message: (message.channel_id, message.created_at, message.id),
    discovered=_discovered,
    collects_notes=True,
    failure=_failure,
    reason=_reason,
    conditions=_conditions,
    marked=lambda plan: frozenset(
        code for message in _deleted(plan) for code in message.marks
    ),
)


class MessageCleanup(Cleanup[Message, MessagePlan]):
    _rules = _MESSAGES

    def _steps(self, plan: MessagePlan) -> Callable[[Message], Step[Message]]:
        change = _CHANGES[plan.action]
        if change.fallback is None:
            return every_item(self.provider, change)
        # Bound now, the fallback included, so a change the provider cannot
        # make is refused before the first one.
        both = first_step(self.provider, change)
        delete = first_step(self.provider, _CHANGES["delete"])
        redact = first_step(self.provider, _CHANGES["redact"])

        def step(message: Message) -> Step[Message]:
            # Only a message the service lets the user both delete and edit
            # is sent the first change with its fallback. Any other is sent
            # the one change it allows, without a fallback, so no request
            # goes out that the service is known to refuse.
            if message.deletable and message.can_edit:
                return both
            return delete if message.deletable else redact

        return step

    def check_changes(self, action: MessageAction = "delete") -> None:
        """Refuse, with ``ChatError``, a provider that cannot make ``action``'s
        changes, its fallback included, before anything is discovered.

        ``apply()`` checks again before the first change.
        """
        first_step(self.provider, _CHANGES[ACTIONS.checked(action)])

    async def discover(
        self,
        include: Sequence[str],
        *,
        bounds: TimeBounds = ALL_DATES,
        exclude: Sequence[str] = (),
        on_note: Callable[[DiscoveryNote], None] | None = None,
        action: MessageAction = "delete",
    ) -> MessagePlan:
        """Discover within the provider's final scope and exclusive UTC bounds,
        for ``action``, which the plan records for ``apply()``.

        ``on_note`` receives every provider discovery note synchronously, as it
        happens; the plan records only the stale-candidate and limited-history
        notes.
        """
        arguments = checked_arguments(include, exclude, bounds, noun="message")
        action = ACTIONS.checked(action)
        lister = self._reader(MessageLister)
        return await self._discover(
            arguments,
            lambda scope: lister.list_messages(
                scope.identity, scope.channels, bounds=arguments.bounds
            ),
            draft=partial(MessagePlan, messages=(), action=action),
            on_note=on_note,
        )
