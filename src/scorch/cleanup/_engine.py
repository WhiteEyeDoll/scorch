"""The flow every subject shares: discovery's scope and triage, and apply.

Messages, files, and reactions each describe themselves once in a
``SubjectRules``: how an item is identified, whose it is, how its listed versions
combine, what the plan's rules make of it, and how it is changed. Discovery
and apply judge items with the same ``SubjectRules``, so a plan's items are exactly
the ones its own rules admit, both when it is made and before it is applied.

Order, which is part of the contract:

- discovery checks its arguments locally, then the subject's own local
  requirements, then resolves the channels, then asks for the identity, so a
  provider can refuse invalid references before an authentication request;
- apply revalidates the plan, which refuses duplicate items, then refuses a
  plan of another provider or one that does not state the provider's
  limitations, then inadmissible items, checks every operation the change
  needs, and only then asks for the identity, so an unsupported change fails
  without a network request.
"""

from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Awaitable, Callable, Hashable, Iterable, Sequence
from contextlib import nullcontext
from datetime import datetime
from typing import Literal, Protocol

from pydantic import Field

from scorch.cleanup._execution import (
    ChangeOperations,
    FailureBuilder,
    Step,
    execute,
    first_step,
)
from scorch.cleanup._validation import (
    DiscoveryArguments,
    provided,
    provided_all,
    revalidated,
)
from scorch.cleanup.models import (
    CleanupProgress,
    CleanupResult,
    IneligibleCount,
    ItemNoun,
    Plan,
)
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.conformance import (
    INVALID_LIMITATIONS,
    conforms,
    declared_limitations,
    declared_name,
    not_implemented_message,
)
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryNoteKind,
    observe_discovery_notes,
)
from scorch.providers.models import (
    Channel,
    File,
    FileShare,
    Identity,
    Ineligibility,
    Limitation,
    LimitationCondition,
    Message,
    ProviderName,
    Reaction,
    SubjectName,
    TimeBounds,
)
from scorch.values import Choice


def every_item[Item](
    provider: ChatProvider, change: ChangeOperations[Item]
) -> Callable[[Item], Step[Item]]:
    """``change``'s first step for every item, bound to ``provider`` now, so
    a change it cannot make is refused before the first one."""
    first = first_step(provider, change)
    return lambda _item: first


class PlanIdentityError(ChatError):
    """The provider now signs in as another user or workspace than the plan's.

    ``apply()`` refuses before any change.
    """


class DiscoveryNotes:
    """Counts the notes of one discovery, forwarding each as it happens.

    Each discovery passes one to ``observe_discovery_notes`` and reads the counts
    into its plan; ``forward`` sees every note live.
    """

    def __init__(self, forward: Callable[[DiscoveryNote], None] | None) -> None:
        self._forward = forward
        self.counts: Counter[DiscoveryNoteKind] = Counter()

    def __call__(self, note: DiscoveryNote) -> None:
        self.counts[note.kind] += 1
        if self._forward is not None:
            self._forward(note)

    def seen(self, kind: DiscoveryNoteKind) -> bool:
        return self.counts[kind] > 0


# What a plan's rules make of one item of the user's inside its bounds.
# ``outside`` is not counted anywhere; the other skips are discovery notes.
# ``partly_planned`` admits a listed item for a part of it, such as a file's
# shares in the selected channels, which the plan holds as items of their own.
type Verdict = Literal[
    "planned",
    "partly_planned",
    "outside",
    "ineligible",
    "not_editable",
    "shared_elsewhere",
]


class Triage[Item: (Message, File | FileShare, Reaction)](Record):
    """Listed items sorted for a plan: those it admits, in the plan's order,
    those it admits a part of, and the counted skips."""

    planned: tuple[Item, ...]
    partly: tuple[Item, ...] = ()
    ineligible: int = Field(ge=0)
    # The ineligible items the provider said why for, by reason.
    reasons: tuple[IneligibleCount, ...] = ()
    not_editable: int = Field(ge=0)
    shared_elsewhere: int = Field(ge=0)


class PlanBuilder[PlanT: Plan](Protocol):
    """A subject's plan before triage, from the fields every plan of a
    discovery holds; the subject has bound its own, its items empty. Its
    limitations follow once the discovered plan shows which apply."""

    def __call__(
        self,
        *,
        provider: ProviderName,
        identity: Identity,
        channels: tuple[Channel, ...],
        bounds: TimeBounds,
    ) -> PlanT: ...


# The condition every plan meets.
ALWAYS: frozenset[LimitationCondition] = frozenset({"always"})
_CONDITIONS = Choice[LimitationCondition](LimitationCondition)


class SubjectRules[Item: (Message, File | FileShare, Reaction), PlanT: Plan](Record):
    """What one kind of item supplies to the shared discovery and apply."""

    noun: ItemNoun
    name: SubjectName
    # The record a provider lists; each listed item is rebuilt as one.
    item: type[Item]
    plan: type[PlanT]
    items: Callable[[PlanT], tuple[Item, ...]]
    # Identifies an item: every listed version of one item has the same key,
    # and a plan holds each key once (its item field's ``unique_by``).
    key: Callable[[Item], Hashable]
    # The user ID an item belongs to: its author, owner, or reactor.
    owner: Callable[[Item], str]
    # The one view of an item that all its listed versions support, or None
    # when they disagree in a way that could favour a change.
    reconcile: Callable[[Sequence[Item]], Item | None]
    # For a plan, the verdict on each item of the user's inside its bounds.
    subject_verdict: Callable[[PlanT], Callable[[Item], Verdict]]
    # The order of a plan's items, which apply() changes them in.
    order: Callable[[Item], tuple[bool | str | datetime, ...]]
    # The discovered plan: the draft with the planned items and what its
    # subject records of the triage's skips and the provider's notes. Every
    # value it records is already validated.
    discovered: Callable[[PlanT, Triage[Item], DiscoveryNotes], PlanT]
    # Whether discovery collects the provider's notes; a subject whose plans
    # record none leaves a caller's own discovery observer in place.
    collects_notes: bool
    failure: FailureBuilder[Item]
    # For a plan, why the provider said an item it judged ineligible cannot
    # be changed as the plan would: not deletable, or for a redaction, not
    # editable; None when it did not say.
    reason: Callable[[PlanT, Item], Ineligibility | None]
    # The limitation conditions a plan meets, such as a scan it records.
    conditions: Callable[[PlanT], frozenset[LimitationCondition]] = lambda _plan: ALWAYS
    # The codes of the ``deletes_marked`` limitations a plan meets: the
    # provider's marks on the items it may delete.
    marked: Callable[[PlanT], frozenset[str]] = lambda _plan: frozenset()

    @property
    def label(self) -> str:
        """How refusals name a plan of this subject."""
        return f"{self.noun} cleanup plan"

    def verdict(self, plan: PlanT) -> Callable[[Item], Verdict]:
        """What ``plan``'s rules make of any item."""
        user_id = plan.identity.user_id
        bounds = plan.bounds
        subject_verdict = self.subject_verdict(plan)

        def verdict(item: Item) -> Verdict:
            if self.owner(item) != user_id or not bounds.contains(item.created_at):
                return "outside"
            return subject_verdict(item)

        return verdict


def agreed[Item](versions: Sequence[Item]) -> Item | None:
    """The item if every listed version is the same, else None."""
    first = versions[0]
    return first if all(version == first for version in versions) else None


class Scope(Record):
    """Where and whose: the provider, the final channels, and the signed-in
    identity, with every limitation the provider declares for this subject."""

    provider: ProviderName
    channels: tuple[Channel, ...]
    identity: Identity
    limitations: tuple[Limitation, ...] = ()


def triage[Item: (Message, File | FileShare, Reaction), PlanT: Plan](
    rules: SubjectRules[Item, PlanT], plan: PlanT, listed: Iterable[Item]
) -> Triage[Item]:
    """Judge every listed version of each item together, against ``plan``.

    Versions are grouped before anything else is looked at: a version that
    names another author or owner is a disagreement, not a filtered row.
    Versions that disagree never favour a change; such an item counts as
    ineligible where one of the user's versions would have been judged.
    """
    versions: dict[Hashable, list[Item]] = {}
    for item in listed:
        versions.setdefault(rules.key(item), []).append(item)
    verdict = rules.verdict(plan)
    planned: list[Item] = []
    partly: list[Item] = []
    skipped: Counter[Verdict] = Counter()
    reasons: Counter[Ineligibility] = Counter()
    for item_versions in versions.values():
        item = rules.reconcile(item_versions)
        if item is None:
            if any(verdict(version) != "outside" for version in item_versions):
                skipped["ineligible"] += 1
            continue
        judged = verdict(item)
        if judged == "planned":
            planned.append(item)
            continue
        if judged == "partly_planned":
            partly.append(item)
            continue
        skipped[judged] += 1
        reason = rules.reason(plan, item) if judged == "ineligible" else None
        if reason is not None:
            reasons[reason] += 1
    return Triage(
        planned=tuple(sorted(planned, key=rules.order)),
        partly=tuple(sorted(partly, key=rules.order)),
        ineligible=skipped["ineligible"],
        reasons=tuple(
            IneligibleCount(reason=reason, count=count)
            for reason, count in reasons.items()
        ),
        not_editable=skipped["not_editable"],
        shared_elsewhere=skipped["shared_elsewhere"],
    )


class Cleanup[Item: (Message, File | FileShare, Reaction), PlanT: Plan](ABC):
    """Discovery and apply of one subject through ``provider``.

    The provider's resources belong to the caller; an engine keeps nothing
    between calls. Each subject says how a plan changes its items
    (``_steps``).
    """

    _rules: SubjectRules[Item, PlanT]

    def __init__(self, provider: ChatProvider) -> None:
        self.provider = provider

    @abstractmethod
    def _steps(self, plan: PlanT) -> Callable[[Item], Step[Item]]:
        """How ``plan`` changes each of its items: the first step for each,
        bound to the provider, or ``ChatError`` before any change when the
        provider cannot make one the plan needs."""

    def _provider_name(self) -> ProviderName:
        """The provider's name, or ``ChatError``: a plan is bound to it."""
        name = declared_name(self.provider)
        if name is None:
            raise ChatError("Invalid provider name.")
        return name

    def _declared(self) -> tuple[Limitation, ...]:
        """What the provider declares now that it cannot check or do for this
        subject, or ``ChatError`` when its declaration cannot be read.

        A limitation can be a warning a plan of this subject must carry, so a
        malformed declaration refuses discovery and apply alike.
        """
        declared = declared_limitations(self.provider)
        if declared is None:
            raise ChatError(INVALID_LIMITATIONS)
        subject = self._rules.name
        return tuple(
            limitation for limitation in declared if subject in limitation.subjects
        )

    def _stated(
        self, declared: Iterable[Limitation], plan: PlanT
    ) -> tuple[Limitation, ...]:
        """The ``declared`` limitations ``plan`` must state: those whose
        condition it meets, a ``deletes_marked`` one when an item the plan may
        delete carries its code. A condition that is not one Scorch defines
        fails safe: the limitation applies."""
        met = self._rules.conditions(plan)
        marked = self._rules.marked(plan)
        stated: list[Limitation] = []
        for limitation in declared:
            condition = _CONDITIONS.find(limitation.condition)
            if condition == "deletes_marked":
                applies = limitation.code in marked
            else:
                applies = condition is None or condition in met
            if applies:
                stated.append(limitation)
        return tuple(stated)

    def _reader[Reader](self, protocol: type[Reader]) -> Reader:
        """The provider as the read ``protocol`` that lists this subject's
        items, or ``ChatError`` before any request."""
        if not conforms(self.provider, protocol):
            raise ChatError(
                f"This provider does not support {self._rules.noun} discovery."
            )
        return self.provider

    async def _discover(
        self,
        arguments: DiscoveryArguments,
        listing: Callable[[Scope], Awaitable[Sequence[Item]]],
        *,
        draft: PlanBuilder[PlanT],
        on_note: Callable[[DiscoveryNote], None] | None = None,
    ) -> PlanT:
        """The plan of what ``listing`` finds in the scope of ``arguments``.

        ``listing`` makes the subject's one provider read for the whole scope;
        ``draft`` builds the plan whose rules judge what it returns.
        """
        rules = self._rules
        scope = await self._scope(arguments)
        notes = DiscoveryNotes(on_note)
        with observe_discovery_notes(notes) if rules.collects_notes else nullcontext():
            listed = provided_all(await listing(scope), rules.item, noun=rules.noun)
        plan = draft(
            provider=scope.provider,
            identity=scope.identity,
            channels=scope.channels,
            bounds=arguments.bounds,
        )
        counted = triage(rules, plan, listed)
        found = rules.discovered(plan, counted, notes)
        # How the plan was found, such as by a scan, decides which limitations
        # apply; every value is validated.
        return found.model_copy(
            update={
                "ineligible": counted.ineligible,
                "ineligible_reasons": counted.reasons,
                "limitations": self._stated(scope.limitations, found),
            }
        )

    async def _scope(self, arguments: DiscoveryArguments) -> Scope:
        """The provider's final channels (none without inclusions) and identity."""
        if not conforms(self.provider, ChatProvider):
            raise ChatError(not_implemented_message(ChatProvider))
        # Read before any request.
        provider = self._provider_name()
        limitations = self._declared()
        channels: tuple[Channel, ...] = ()
        if arguments.include:
            channels = provided_all(
                await self.provider.resolve_channels(
                    list(arguments.include), exclude=list(arguments.exclude)
                ),
                Channel,
                noun="channel",
            )
            if not channels:
                raise ChatError("None of the included channels could be resolved.")
        return Scope(
            provider=provider,
            channels=channels,
            identity=provided(
                await self.provider.get_identity(), Identity, noun="identity"
            ),
            limitations=limitations,
        )

    async def apply(
        self,
        plan: PlanT,
        *,
        on_progress: Callable[[CleanupProgress], None] | None = None,
    ) -> CleanupResult:
        """Revalidate ``plan``, then change its items one at a time, in order.

        Observer errors stop execution without changing known outcome counts.
        Observers run outside provider awaits, so observer cancellation does
        not mark an item as uncertain. A failing observer is not called again.
        Each progress boundary yields to cancellation, including completion and
        runs without an observer.
        """
        rules = self._rules
        snapshot = self._snapshot(plan)
        items = rules.items(snapshot)
        verdict = rules.verdict(snapshot)
        if any(verdict(item) != "planned" for item in items):
            raise ChatError(
                f"{rules.label.capitalize()} contains ineligible {rules.noun}s."
            )
        first = self._steps(snapshot)
        identity = provided(
            await self.provider.get_identity(), Identity, noun="identity"
        )
        # Asked of the plan's own rebuilt identity, never of the provider's.
        if not snapshot.identity.same_account(identity):
            raise PlanIdentityError(
                f"{rules.label.capitalize()} belongs to a different user or workspace."
            )
        return await execute(
            items, first, failure=rules.failure, on_progress=on_progress
        )

    def _snapshot(self, plan: object) -> PlanT:
        """The plan rebuilt through its model, bound to this provider, and
        stating the limitations the provider declares now."""
        model, label = self._rules.plan, self._rules.label
        if not isinstance(plan, model):
            raise ChatError(f"Invalid {label}.")
        snapshot = revalidated(plan, model, refusal=f"Invalid {label}.")
        if snapshot.provider != self._provider_name():
            raise ChatError(f"{label.capitalize()} belongs to a different provider.")
        # A plan that does not state what the provider declares now, through
        # a caller's copy or a provider whose declaration changed, would
        # confirm a change without a warning the user must see first.
        if snapshot.limitations != self._stated(self._declared(), snapshot):
            raise ChatError(
                f"{label.capitalize()} does not state this provider's limitations."
            )
        return snapshot


class OneChangeCleanup[Item: (Message, File | FileShare, Reaction), PlanT: Plan](
    Cleanup[Item, PlanT]
):
    """A subject whose every plan makes the same change, ``_change``."""

    _change: ChangeOperations[Item]

    def _steps(self, plan: PlanT) -> Callable[[Item], Step[Item]]:
        del plan
        return every_item(self.provider, self._change)

    def check_changes(self) -> None:
        """Refuse, with ``ChatError``, a provider that cannot make this
        subject's change, before anything is discovered; ``apply()`` checks
        again."""
        first_step(self.provider, self._change)
