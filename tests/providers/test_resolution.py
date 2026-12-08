"""What every provider's resolution shares: inclusions minus exclusions by
ID, never an empty scope, listings of the latest resolution's channels only,
and one provider instance for the one account it verified first, changing
only that account's items."""

import pytest

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.models import Channel, Identity
from scorch.providers.resolution import (
    AccountBinding,
    ResolvedChannels,
    matched,
    subtract,
)

MATCHES = {"one": {"C1"}, "both": {"C1", "C2"}, "none": set()}


class UnmatchedError(Exception):
    """The provider's own refusal of an inclusion that matched nothing."""


def scope(included: list[str], excluded: list[str]) -> set[str]:
    return subtract(
        included,
        excluded,
        matches=lambda name: set(MATCHES[name]),
        unmatched=UnmatchedError,
    )


@pytest.mark.parametrize(
    ("included", "excluded", "expected"),
    [
        (["both"], [], {"C1", "C2"}),
        (["both"], ["one"], {"C2"}),
        (["one"], ["none"], {"C1"}),
        (["one", "both"], ["one"], {"C2"}),
    ],
)
def test_the_scope_is_every_inclusion_minus_every_exclusion(
    included, excluded, expected
):
    assert scope(included, excluded) == expected


def test_an_inclusion_that_matches_nothing_is_the_providers_refusal():
    with pytest.raises(UnmatchedError):
        scope(["one", "none"], [])


@pytest.mark.parametrize("excluded", [["both"], ["one", "both"]])
def test_exclusions_that_remove_everything_are_refused_for_every_provider(excluded):
    with pytest.raises(RefusedInputError, match="selection is empty"):
        scope(["both"], excluded)


def test_exclusions_resolved_on_their_own_are_what_subtraction_removes():
    assert matched(["one", "none", "both"], matches=lambda name: MATCHES[name]) == {
        "C1",
        "C2",
    }
    assert matched([], matches=lambda name: MATCHES[name]) == set()


class Room(Record):
    """A provider's own record of a resolved channel."""

    id: str
    name: str

    def channel(self) -> Channel:
        return Channel(id=self.id, name=self.name)


class NotResolvedError(Exception):
    """The provider's own refusal of a channel it did not resolve last."""


def test_only_the_latest_resolutions_channels_are_listed():
    resolved = ResolvedChannels[Room](NotResolvedError)
    general, random = Room(id="C1", name="general"), Room(id="C2", name="random")
    assert resolved.replace([random, general]) == [random.channel(), general.channel()]
    # A later resolution may have renamed the channel: its ID decides.
    assert resolved.require(Channel(id="C1", name="old-name")) is general
    assert resolved.among([Channel(id="C3", name="other"), general.channel()]) == [
        general
    ]
    resolved.replace([random])
    with pytest.raises(NotResolvedError):
        resolved.require(general.channel())
    resolved.replace(())
    with pytest.raises(NotResolvedError):
        resolved.require(random.channel())


class OtherAccountError(Exception):
    """The provider's own refusal of another account."""


class OtherOwnerError(Exception):
    """The provider's own refusal of an item another user owns."""


ME = Identity(user_id="U1", workspace_id="T1", user="me")


def binding_verifying(*accounts: Identity) -> AccountBinding:
    """A binding whose ``verify`` reads ``accounts`` in turn."""
    remaining = list(accounts)

    async def verify() -> Identity:
        return remaining.pop(0)

    return AccountBinding(
        verify=verify, mismatch=OtherAccountError, other_owner=OtherOwnerError
    )


def test_the_first_account_binds_and_another_is_refused():
    binding = binding_verifying()
    assert binding.account is None
    assert binding.check(Identity(user_id="U2", workspace_id="T1")).user_id == "U2"
    assert binding.bind(ME) is ME
    # The same account, whatever its labels say.
    assert binding.bind(Identity(user_id="U1", workspace_id="T1")).user is None
    with pytest.raises(OtherAccountError):
        binding.check(Identity(user_id="U1", workspace_id="T2"))
    assert binding.account is not None
    assert binding.account.workspace_id == "T1"


def test_the_identity_binds_only_when_no_account_is_bound():
    binding = binding_verifying()
    other = Identity(user_id="U2", workspace_id="T1")
    assert binding.adopt(ME) is ME
    # The engine compares the identity with its plan; the bound account stays.
    assert binding.adopt(other) is other
    assert binding.account is ME


async def test_a_change_binds_the_verified_account_and_refuses_another_owner():
    binding = binding_verifying(ME, Identity(user_id="U2", workspace_id="T1"))
    await binding.check_owner("U1")
    assert binding.account is ME
    # Bound once: the account is not read again.
    await binding.check_owner("U1")
    for owner in ("U2", None, 1):
        with pytest.raises(OtherOwnerError):
            await binding.check_owner(owner)
