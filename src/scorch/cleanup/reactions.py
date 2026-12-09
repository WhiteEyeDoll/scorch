"""Provider-neutral discovery and removal of the user's own emoji reactions.

Removing a reaction never changes the message. Date bounds apply to the
reacted message's creation time, because platforms do not expose when a
reaction was added. Providers may discover reactions through an index or by
scanning channel history; the plan records which happened.
"""

from collections.abc import Callable, Hashable, Sequence
from functools import partial
from typing import Annotated

from pydantic import Field

from scorch.cleanup._engine import (
    ALWAYS,
    DiscoveryNotes,
    OneChangeCleanup,
    SubjectRules,
    Triage,
    Verdict,
    agreed,
)
from scorch.cleanup._execution import ChangeOperations, Operation
from scorch.cleanup._validation import checked_arguments
from scorch.cleanup.models import FailureCause, Plan, ReactionFailure
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.capabilities import (
    ReactionDeleter,
    ReactionLister,
)
from scorch.providers.events import DiscoveryNote
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    LimitationCondition,
    Reaction,
    TimeBounds,
)
from scorch.values import unique_by


def _key(reaction: Reaction) -> Hashable:
    # Each user's reaction with one emoji on one message is its own item; the
    # emoji is its provider ID, because two emoji can share a name.
    return (
        reaction.channel_id,
        reaction.message_id,
        reaction.emoji_id,
        reaction.user_id,
    )


class ReactionPlan(Plan):
    """A provider-bound snapshot of own reactions; not proof of completeness."""

    channels: tuple[Channel, ...] = Field(min_length=1)
    reactions: Annotated[
        tuple[Reaction, ...],
        unique_by(_key, "A reaction cleanup plan holds each reaction once."),
    ]
    # Discovery notes: history was scanned instead of using a reaction index,
    # and the platform hid older history during that scan.
    scanned: bool = False
    history_limited: bool = False


def _subject_verdict(plan: ReactionPlan) -> Callable[[Reaction], Verdict]:
    selected = frozenset(channel.id for channel in plan.channels)

    def verdict(reaction: Reaction) -> Verdict:
        if reaction.channel_id not in selected:
            return "outside"
        return "planned" if reaction.deletable else "ineligible"

    return verdict


_CHANGE = ChangeOperations(
    first=Operation[Reaction](
        capability="reaction_delete",
        find=lambda provider: (
            provider.delete_reaction if isinstance(provider, ReactionDeleter) else None
        ),
        refusal="This provider does not support reaction removal.",
        kind="delete",
    )
)


def _discovered(
    plan: ReactionPlan, triage: Triage[Reaction], notes: DiscoveryNotes
) -> ReactionPlan:
    return plan.model_copy(
        update={
            "reactions": triage.planned,
            "scanned": notes.seen("reaction_scan"),
            "history_limited": notes.seen("history_limited"),
        }
    )


def _failure(reaction: Reaction, cause: FailureCause) -> ReactionFailure:
    return ReactionFailure.of(
        cause,
        channel_id=reaction.channel_id,
        message_id=reaction.message_id,
        name=reaction.name,
    )


# The conditions a plan found by scanning history meets.
_SCANNED: frozenset[LimitationCondition] = frozenset({"always", "scanned"})

_REACTIONS = SubjectRules[Reaction, ReactionPlan](
    noun="reaction",
    name="reactions",
    item=Reaction,
    plan=ReactionPlan,
    items=lambda plan: plan.reactions,
    key=_key,
    owner=lambda reaction: reaction.user_id,
    reconcile=agreed,
    subject_verdict=_subject_verdict,
    order=lambda reaction: (
        reaction.channel_id,
        reaction.created_at,
        reaction.message_id,
        reaction.name,
        reaction.emoji_id,
    ),
    discovered=_discovered,
    collects_notes=True,
    failure=_failure,
    conditions=lambda plan: _SCANNED if plan.scanned else ALWAYS,
    reason=lambda _plan, reaction: reaction.ineligible_reason,
)


class ReactionRequest(Record):
    """What a reaction discovery is for: ``scan`` asks the provider to scan
    the channels' history instead of reading a reaction index."""

    scan: bool = False


_INDEXED = ReactionRequest()


def _checked_request(request: object) -> ReactionRequest:
    """``request`` rebuilt once checked, even if a caller built it without
    validation, or ``ChatError``."""
    if not isinstance(request, ReactionRequest):
        raise ChatError("Reaction cleanup options must be a ReactionRequest.")
    if not isinstance(request.scan, bool):
        raise ChatError("Reaction scan must be True or False.")
    return ReactionRequest(scan=request.scan)


class ReactionCleanup(OneChangeCleanup[Reaction, ReactionPlan]):
    _rules = _REACTIONS
    _change = _CHANGE

    async def discover(
        self,
        include: Sequence[str],
        *,
        bounds: TimeBounds = ALL_DATES,
        exclude: Sequence[str] = (),
        on_note: Callable[[DiscoveryNote], None] | None = None,
        request: ReactionRequest = _INDEXED,
    ) -> ReactionPlan:
        """Discover own reactions in the final channel scope within the bounds.

        ``request.scan`` asks the provider to scan the channels' history instead
        of reading a reaction index, as it does on its own when it cannot use
        one; the plan records ``scanned`` either way. ``on_note`` receives
        every provider discovery note as it happens, so a caller can show
        that history is being scanned.
        """
        arguments = checked_arguments(include, exclude, bounds, noun="reaction")
        scan = _checked_request(request).scan
        lister = self._reader(ReactionLister)
        return await self._discover(
            arguments,
            # One call for every channel, so an index is read once.
            lambda scope: lister.list_reactions(
                scope.identity,
                scope.channels,
                bounds=arguments.bounds,
                scan=scan,
            ),
            draft=partial(ReactionPlan, reactions=()),
            on_note=on_note,
        )
