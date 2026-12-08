"""What every provider's channel resolution shares: the scope is every
inclusion's matches minus every exclusion's, by ID, and one provider
serves the one account it first verified.

A provider owns its syntax, its listings, and the wording of each refusal;
these rules are stated once here, and each provider passes its own errors.
"""

from collections.abc import Callable, Iterable

from scorch.providers.models import Identity, OpaqueId


def subtract[Selector](
    included: Iterable[Selector],
    excluded: Iterable[Selector],
    *,
    matches: Callable[[Selector], set[OpaqueId]],
    unmatched: Callable[[], Exception],
) -> set[OpaqueId]:
    """The IDs every inclusion matches, minus those any exclusion matches.

    An inclusion that matches nothing is a mistake and raises ``unmatched``;
    an exclusion may match nothing. The result may be empty: a provider then
    says why in its own words, and the engine refuses it too.
    """
    selected: set[OpaqueId] = set()
    for selector in included:
        found = matches(selector)
        if not found:
            raise unmatched()
        selected |= found
    for selector in excluded:
        selected -= matches(selector)
    return selected


class AccountBinding:
    """The account a provider's channels were resolved for, and its reads and
    changes are for: the first one it verifies, and only that one.

    Mutable, because the first verified identity binds it; ``mismatch`` is
    the provider's refusal of another account.
    """

    def __init__(self, mismatch: Callable[[], Exception]) -> None:
        self._mismatch = mismatch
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
