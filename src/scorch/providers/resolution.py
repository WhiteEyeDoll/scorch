"""What every provider's channel resolution shares: the scope is every
inclusion's matches minus every exclusion's, by ID, and never empty; a
listing reads only the channels the latest resolution returned; and one
provider serves the one account it first verified, changing only that
account's items.

A provider owns its syntax, its listings, and the wording of each refusal of
its own; these rules are stated once here, and each provider passes its own
errors, except for the empty scope, which every provider refuses alike.
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Protocol

from scorch.errors import RefusedInputError
from scorch.providers.models import Channel, Identity, OpaqueId

# A provider's own refusal, built when a rule fails.
type Refusal = Callable[[], Exception]

# A change's check, before any request, that its target's owner is the bound
# account's user: it raises the provider's refusal for any other value.
type OwnerCheck = Callable[[object], Awaitable[None]]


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
    included: Iterable[Selector],
    excluded: Iterable[Selector],
    *,
    matches: Callable[[Selector], set[OpaqueId]],
    unmatched: Refusal,
) -> set[OpaqueId]:
    """The IDs every inclusion matches, minus those any exclusion matches.

    An inclusion that matches nothing is a mistake and raises ``unmatched``;
    an exclusion may match nothing. An empty result never means every
    channel (``ChatProvider``), so it is refused; the engine refuses one too
    and stays authoritative.
    """
    selected: set[OpaqueId] = set()
    for selector in included:
        found = matches(selector)
        if not found:
            raise unmatched()
        selected |= found
    selected -= matched(excluded, matches=matches)
    if not selected:
        raise RefusedInputError(
            "The channel selection is empty: the exclusions remove every "
            "selected channel."
        )
    return selected


class Resolved(Protocol):
    """A provider's own record of one channel it resolved."""

    @property
    def id(self) -> OpaqueId: ...

    def channel(self) -> Channel: ...


class ResolvedChannels[Item: Resolved]:
    """The channels a provider's latest resolution returned, in its own
    records: the only ones its listings read, so channels an earlier
    selection named, or a failed one, never reach a later listing.

    Mutable, because each resolution replaces them; ``not_resolved`` is the
    provider's refusal of any other channel.
    """

    def __init__(self, not_resolved: Refusal) -> None:
        self._not_resolved = not_resolved
        self._latest: dict[OpaqueId, Item] = {}

    def replace(self, resolved: Sequence[Item]) -> list[Channel]:
        """Keep ``resolved`` in place of any earlier resolution, and return
        them as channels, in order; an empty one leaves nothing to list, as
        while a resolution runs."""
        self._latest = {item.id: item for item in resolved}
        return [item.channel() for item in resolved]

    def require(self, channel: Channel) -> Item:
        """``channel`` as the latest resolution returned it, by its ID, or
        the provider's refusal. Its name and kind are only labels, which a
        later resolution of the same channel may have changed."""
        found = self._latest.get(channel.id)
        if found is None:
            raise self._not_resolved()
        return found

    def among(self, channels: Iterable[Channel]) -> list[Item]:
        """Those of ``channels`` the latest resolution returned, as it
        returned them; the others are left out."""
        return [
            self._latest[channel.id]
            for channel in channels
            if channel.id in self._latest
        ]


class AccountBinding:
    """The account a provider's channels were resolved for, and its reads and
    changes are for: the first one it verifies, and only that one.

    Mutable, because the first verified identity binds it. ``verify`` reads
    the account the credentials act as now; ``mismatch`` is the provider's
    refusal of another account, and ``other_owner`` of an item another user
    owns.
    """

    def __init__(
        self,
        *,
        verify: Callable[[], Awaitable[Identity]],
        mismatch: Refusal,
        other_owner: Refusal,
    ) -> None:
        self._verify = verify
        self._mismatch = mismatch
        self._other_owner = other_owner
        self.account: Identity | None = None

    def check(self, current: Identity) -> Identity:
        """``current``, refused when another account is bound."""
        if self.account is not None and not current.same_account(self.account):
            raise self._mismatch()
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

    async def check_owner(self, owner: object) -> None:
        """Refuse, before any change request, an item ``owner`` owns unless
        it is the bound account, binding the account ``verify`` reads when
        none is yet, as on a direct call.

        The engine compares the plan's account before the first change and
        stays authoritative; this keeps a direct library call, or an engine
        regression, from changing someone else's item, which an account the
        service lets delete anyone's could.
        """
        bound = self.account
        if bound is None:
            bound = self.bind(await self._verify())
        if owner != bound.user_id:
            raise self._other_owner()
