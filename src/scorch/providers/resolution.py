"""What every provider's channel resolution shares: the scope is every
inclusion's matches minus every exclusion's, by ID, and never empty, with
the first inclusion that matched each channel; a listing reads only the
channels the latest resolution returned; and one provider serves
the one account it first verified, changing only that account's items.

A provider owns its syntax, its catalog, its listings, and the wording of
each refusal; these rules and the steps that keep them are stated once here,
and each provider passes its own errors, except for the empty scope, which
every provider refuses alike.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Protocol

from scorch.errors import CommonCode, RefusedInputError
from scorch.models import ReadOnlyMap, Record
from scorch.providers.events import ResolvedScope, notify_scope
from scorch.providers.models import Channel, File, Identity, OpaqueId

# A provider's own error for a code every provider shares, as it reports one.
type Refused = Callable[[CommonCode], Exception]

# The names of a conversation's other participants (``ParticipantNamer``).
type Names = tuple[str, ...]

# A change's check, before any request, that its target's owner is the bound
# account's user: it raises the provider's refusal for any other value.
type OwnerCheck = Callable[[object], Awaitable[None]]


class OwnedChange[Client, Target, Outcome](Protocol):
    """A provider's change to one of its targets with ``client``, which runs
    ``check_owner`` before any change request."""

    def __call__(
        self, client: Client, target: Target, /, *, check_owner: OwnerCheck
    ) -> Awaitable[Outcome]: ...


class Selection[Selector](Protocol):
    """A provider's parsed channel selection: its inclusions and exclusions."""

    @property
    def included(self) -> Sequence[Selector]: ...

    @property
    def excluded(self) -> Sequence[Selector]: ...


def matched[Selector](
    selectors: Iterable[Selector], *, matches: Callable[[Selector], set[OpaqueId]]
) -> set[OpaqueId]:
    """The IDs any of ``selectors`` matches; an exclusion may match nothing,
    so this resolves exclusions both when they are subtracted and on their
    own."""
    found: set[OpaqueId] = set()
    for selector in selectors:
        found |= matches(selector)
    return found


def subtract[Selector](
    selection: Selection[Selector],
    *,
    matches: Callable[[Selector], set[OpaqueId]],
    refused: Refused,
) -> dict[OpaqueId, int]:
    """The IDs every inclusion of ``selection`` matches, minus those any
    exclusion matches, each with the position among the inclusions of the
    first one that matched it.

    An inclusion that matches nothing is a mistake, which ``refused`` words
    as ``selector_no_matches``;
    an exclusion may match nothing. An empty result never means every
    channel (``ChatProvider``), so it is refused; the engine refuses one too
    and stays authoritative. The scope is reported as counts
    (``notify_scope``) before anything is listed in it.
    """
    selected: dict[OpaqueId, int] = {}
    for position, selector in enumerate(selection.included):
        found = matches(selector)
        if not found:
            raise refused("selector_no_matches")
        for channel_id in found:
            selected.setdefault(channel_id, position)
    removed = selected.keys() & matched(selection.excluded, matches=matches)
    for channel_id in removed:
        del selected[channel_id]
    if not selected:
        raise RefusedInputError(
            "The channel selection is empty: the exclusions remove every "
            "selected channel."
        )
    notify_scope(ResolvedScope(channels=len(selected), excluded=len(removed)))
    return selected


class Resolved(Protocol):
    """A provider's own record of one channel it resolved."""

    @property
    def id(self) -> OpaqueId: ...

    def channel(self) -> Channel: ...


class Selected[Item](Record):
    """What one resolution selected: its channels, in the provider's own
    records and order, and the position of the first inclusion that matched
    each, by ID (``subtract``)."""

    items: tuple[Item, ...]
    first_inclusions: ReadOnlyMap[OpaqueId, int]

    @classmethod
    def of(
        cls,
        chosen: Mapping[OpaqueId, int],
        records: Mapping[OpaqueId, Item],
        *,
        order: Callable[[Item], tuple[str, str]],
    ) -> Selected[Item]:
        """The records of the IDs ``subtract`` chose, sorted by ``order``,
        with the first inclusion that matched each."""
        return cls(
            items=tuple(sorted((records[key] for key in chosen), key=order)),
            first_inclusions=chosen,
        )


class Listing[Account, Item](Record):
    """What one listing reads: the account the credentials act as now, in
    the provider's own record, and each channel as the latest resolution
    returned it."""

    account: Account
    conversations: tuple[Item, ...]


class Resolution[Account, Item: Resolved]:
    """The account a provider serves and the channels its latest resolution
    returned, with the steps every provider's resolution and listings take.

    The first account it verifies binds it, and only that account's
    channels are resolved, listed, and changed; a listing reads only the
    channels the latest resolution returned, so channels an earlier
    selection named, or a failed one, never reach a later listing.

    Mutable, because the first verified identity binds it and each
    resolution replaces its channels. ``read_account`` reads the account the
    credentials act as now, in the provider's own record, and
    ``identity_of`` gives that record's identity; ``refused`` is the
    provider's own error for a code every provider shares:
    ``channel_identity_mismatch`` for another account,
    ``channel_not_resolved`` for a channel the latest resolution did not
    return, and ``item_owner_mismatch`` for an item another user owns.
    """

    def __init__(
        self,
        *,
        read_account: Callable[[], Awaitable[Account]],
        identity_of: Callable[[Account], Identity],
        refused: Refused,
    ) -> None:
        self._read_account = read_account
        self._identity_of = identity_of
        self._refused = refused
        self.account: Identity | None = None
        self._latest: dict[OpaqueId, Item] = {}
        self._first_inclusions: Mapping[OpaqueId, int] = {}

    def check(self, current: Identity) -> Identity:
        """``current``, refused when another account is bound."""
        if self.account is not None and not current.same_account(self.account):
            raise self._refused("channel_identity_mismatch")
        return current

    def bind(self, current: Identity) -> Identity:
        """Check ``current``, then bind it."""
        self.account = self.check(current)
        return current

    def adopt(self, identity: Identity) -> Identity:
        """``identity``, the provider's answer to ``get_identity``, bound
        when no account is: the account a change must belong to when no read
        has bound one, as the engine asks for it right before the first
        change. The engine compares the answer with its plan itself."""
        if self.account is None:
            self.bind(identity)
        return identity

    async def verified(self) -> Account:
        """The account the credentials act as now, refused unless it is the
        bound one, before anything is read for it."""
        account = await self._read_account()
        self.check(self._identity_of(account))
        return account

    async def resolve(
        self, resolve: Callable[[Account], Awaitable[Selected[Item]]]
    ) -> list[Channel]:
        """The channels ``resolve`` selects for the account verified now,
        which they then bind; they replace any earlier resolution, and a
        resolution that fails leaves nothing to list."""
        account = await self.verified()
        self._latest, self._first_inclusions = {}, {}
        selected = await resolve(account)
        self.bind(self._identity_of(account))
        self._latest = {item.id: item for item in selected.items}
        self._first_inclusions = selected.first_inclusions
        return [item.channel() for item in selected.items]

    def first_inclusions(self, channels: Iterable[Channel]) -> dict[OpaqueId, int]:
        """For those of ``channels`` the latest resolution returned, the
        position in its inclusions of the first one that matched each, by
        ID (``InclusionMatcher``)."""
        return {
            channel.id: self._first_inclusions[channel.id]
            for channel in channels
            if channel.id in self._first_inclusions
        }

    async def exclusions(
        self, resolve: Callable[[Account], Awaitable[Sequence[Item]]]
    ) -> list[Channel]:
        """The channels ``resolve`` returns for the exclusions, for the
        account verified now; they leave the latest resolution as it was."""
        return [item.channel() for item in await resolve(await self.verified())]

    async def listing(
        self, identity: Identity, channels: Sequence[Channel]
    ) -> Listing[Account, Item]:
        """What a listing for ``identity`` reads: each of ``channels`` as the
        latest resolution returned it, by its ID, checked before any
        request, and the account the credentials act as now, which must be
        ``identity`` and the bound one, and which it binds. A listing
        without channels, such as one of orphaned files, is verified the
        same way. A channel's name and kind are only labels, which a later
        resolution of the same channel may have changed."""
        conversations = tuple(self._require(channel) for channel in channels)
        account = await self.verified()
        current = self._identity_of(account)
        if not identity.same_account(current):
            raise self._refused("channel_identity_mismatch")
        self.bind(current)
        return Listing(account=account, conversations=conversations)

    def _require(self, channel: Channel) -> Item:
        found = self._latest.get(channel.id)
        if found is None:
            raise self._refused("channel_not_resolved")
        return found

    def among(self, channels: Iterable[Channel]) -> list[Item]:
        """Those of ``channels`` the latest resolution returned, as it
        returned them; the others are left out."""
        return [
            self._latest[channel.id]
            for channel in channels
            if channel.id in self._latest
        ]

    async def named(
        self,
        channels: Sequence[Channel],
        name: Callable[[list[Item], Identity], Awaitable[dict[OpaqueId, Names]]],
    ) -> dict[OpaqueId, Names]:
        """``name``'s names of the participants of those of ``channels`` the
        latest resolution returned, for the bound account (``ParticipantNamer``);
        none before an account is bound, as nothing was resolved for one."""
        if self.account is None:
            return {}
        return await name(self.among(channels), self.account)

    async def check_owner(self, owner: object) -> None:
        """Refuse, before any change request, an item ``owner`` owns unless
        it is the bound account, binding the account the credentials act as
        now when none is yet, as on a direct call.

        The engine compares the plan's account before the first change and
        stays authoritative; this keeps a direct library call, or an engine
        regression, from changing someone else's item, which an account the
        service lets delete anyone's could.
        """
        bound = self.account
        if bound is None:
            bound = self.bind(self._identity_of(await self._read_account()))
        if owner != bound.user_id:
            raise self._refused("item_owner_mismatch")


class ResolvedProvider[Account, Item: Resolved]:
    """What a provider built on a ``Resolution`` answers from it alone, and
    how it makes a change only to the bound account's items."""

    _resolution: Resolution[Account, Item]

    async def first_inclusions(
        self, channels: Sequence[Channel]
    ) -> dict[OpaqueId, int]:
        return self._resolution.first_inclusions(channels)

    async def _changed[Client, Target, Outcome](
        self,
        change: OwnedChange[Client, Target, Outcome],
        client: Client,
        target: Target,
    ) -> Outcome:
        """``change`` made to ``target`` with ``client``, refused before any
        request unless the bound account owns it."""
        return await change(client, target, check_owner=self._resolution.check_owner)


def require_deletable(file: File, refused: Refused) -> None:
    """Refuse, before any request, a file the listing did not mark
    deletable. The engine checks it too and stays authoritative; this keeps
    a direct library call from deleting it."""
    if file.deletable is not True:
        raise refused("file_not_deletable")
