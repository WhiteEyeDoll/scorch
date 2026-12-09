"""What every provider's resolution shares: inclusions minus exclusions by
ID, never an empty scope, listings of the latest resolution's channels only,
and one provider instance for the one account it verified first, changing
only that account's items."""

from collections.abc import Awaitable

import pytest

from scorch.errors import CommonCode, RefusedInputError
from scorch.models import Record
from scorch.providers.events import ResolvedScope, observe_scope
from scorch.providers.models import Channel, Identity
from scorch.providers.resolution import Resolution, Selected, matched, subtract

MATCHES = {"one": {"C1"}, "both": {"C1", "C2"}, "none": set()}


class UnmatchedError(Exception):
    """The provider's own refusal of an inclusion that matched nothing."""


class Names(Record):
    """A parsed selection whose selectors are names in ``MATCHES``."""

    included: tuple[str, ...]
    excluded: tuple[str, ...]


def _refused(code: CommonCode) -> Exception:
    assert code == "selector_no_matches"
    return UnmatchedError()


def scope(included: list[str], excluded: list[str]) -> dict[str, int]:
    return subtract(
        Names(included=tuple(included), excluded=tuple(excluded)),
        matches=lambda name: set(MATCHES[name]),
        refused=_refused,
    )


@pytest.mark.parametrize(
    ("included", "excluded", "expected"),
    [
        (["both"], [], {"C1": 0, "C2": 0}),
        (["both"], ["one"], {"C2": 0}),
        (["one"], ["none"], {"C1": 0}),
        (["one", "both"], ["one"], {"C2": 1}),
        (["one", "both"], [], {"C1": 0, "C2": 1}),
        (["both", "one"], [], {"C1": 0, "C2": 0}),
    ],
)
def test_the_scope_is_every_inclusion_minus_every_exclusion_with_the_first_match(
    included, excluded, expected
):
    # Each channel keeps the position of the first inclusion that matched
    # it, however many did.
    assert scope(included, excluded) == expected


def test_an_inclusion_that_matches_nothing_is_the_providers_refusal():
    with pytest.raises(UnmatchedError):
        scope(["one", "none"], [])


@pytest.mark.parametrize("excluded", [["both"], ["one", "both"]])
def test_exclusions_that_remove_everything_are_refused_for_every_provider(excluded):
    with pytest.raises(RefusedInputError, match="selection is empty"):
        scope(["both"], excluded)


def test_the_scope_is_reported_as_counts_once_it_is_known():
    reported: list[ResolvedScope] = []
    with observe_scope(reported.append):
        scope(["one", "both"], ["one", "none"])
        scope(["both"], [])
        # A refused scope reports nothing.
        with pytest.raises(RefusedInputError):
            scope(["one"], ["both"])
        with pytest.raises(UnmatchedError):
            scope(["none"], [])
    assert reported == [
        ResolvedScope(channels=1, excluded=1),
        ResolvedScope(channels=2, excluded=0),
    ]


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


class RefusedError(Exception):
    """The provider's own error for a code every provider shares."""

    def __init__(self, code: CommonCode) -> None:
        super().__init__(code)
        self.code = code


ME = Identity(user_id="U1", workspace_id="T1", user="me")
OTHER = Identity(user_id="U2", workspace_id="T1")
GENERAL, RANDOM = Room(id="C1", name="general"), Room(id="C2", name="random")


def resolution_reading(*accounts: Identity) -> Resolution[Identity, Room]:
    """A resolution whose account is read as each of ``accounts`` in turn,
    then as the last again."""
    remaining = list(accounts)

    async def read_account() -> Identity:
        return remaining.pop(0) if len(remaining) > 1 else remaining[0]

    return Resolution[Identity, Room](
        read_account=read_account,
        identity_of=lambda account: account,
        refused=RefusedError,
    )


def resolving(*rooms: Room):
    """A resolution of ``rooms``, the first inclusion matching each."""

    async def resolve(account: Identity) -> Selected[Room]:
        assert account == ME
        return Selected(items=rooms, first_inclusions={room.id: 0 for room in rooms})

    return resolve


async def excluding(account: Identity) -> list[Room]:
    assert account == ME
    return [RANDOM]


async def refused(code: CommonCode, operation: Awaitable[object]) -> None:
    with pytest.raises(RefusedError) as caught:
        await operation
    assert caught.value.code == code


async def test_only_the_latest_resolutions_channels_are_listed():
    resolution = resolution_reading(ME)
    resolved = await resolution.resolve(resolving(RANDOM, GENERAL))
    assert resolved == [RANDOM.channel(), GENERAL.channel()]
    # A later resolution may have renamed the channel: its ID decides.
    listing = await resolution.listing(ME, [Channel(id="C1", name="old-name")])
    assert listing.conversations == (GENERAL,)
    assert resolution.among([Channel(id="C3", name="other"), GENERAL.channel()]) == [
        GENERAL
    ]
    await resolution.resolve(resolving(RANDOM))
    await refused("channel_not_resolved", resolution.listing(ME, [GENERAL.channel()]))

    async def failing(account: Identity) -> Selected[Room]:
        raise RuntimeError("resolution failed")

    with pytest.raises(RuntimeError):
        await resolution.resolve(failing)
    # A failed resolution leaves nothing to list.
    await refused("channel_not_resolved", resolution.listing(ME, [RANDOM.channel()]))


async def test_the_first_inclusions_are_the_latest_resolutions_own():
    resolution = resolution_reading(ME)
    assert resolution.first_inclusions([GENERAL.channel()]) == {}

    async def selecting(account: Identity) -> Selected[Room]:
        return Selected(items=(GENERAL, RANDOM), first_inclusions={"C1": 1, "C2": 0})

    await resolution.resolve(selecting)
    unknown = Channel(id="C3", name="other")
    assert resolution.first_inclusions([RANDOM.channel(), unknown]) == {"C2": 0}
    await resolution.exclusions(excluding)
    assert resolution.first_inclusions([GENERAL.channel()]) == {"C1": 1}
    await resolution.resolve(resolving(RANDOM))
    assert resolution.first_inclusions([GENERAL.channel(), RANDOM.channel()]) == {
        "C2": 0
    }

    async def failing(account: Identity) -> Selected[Room]:
        raise RuntimeError("resolution failed")

    with pytest.raises(RuntimeError):
        await resolution.resolve(failing)
    assert resolution.first_inclusions([RANDOM.channel()]) == {}


async def test_exclusions_resolved_on_their_own_leave_the_latest_resolution():
    resolution = resolution_reading(ME)
    await resolution.resolve(resolving(GENERAL))
    assert await resolution.exclusions(excluding) == [RANDOM.channel()]
    listing = await resolution.listing(ME, [GENERAL.channel()])
    assert listing.conversations == (GENERAL,)
    await refused("channel_not_resolved", resolution.listing(ME, [RANDOM.channel()]))


async def test_a_resolution_binds_its_account_and_refuses_another_before_reading():
    resolution = resolution_reading(ME, OTHER)
    await resolution.resolve(resolving(GENERAL))
    assert resolution.account == ME
    read: list[Identity] = []

    async def reading(account: Identity) -> list[Room]:
        read.append(account)
        return [GENERAL]

    async def selecting(account: Identity) -> Selected[Room]:
        return Selected(items=tuple(await reading(account)), first_inclusions={})

    await refused("channel_identity_mismatch", resolution.resolve(selecting))
    await refused("channel_identity_mismatch", resolution.exclusions(reading))
    await refused("channel_identity_mismatch", resolution.verified())
    assert read == []


@pytest.mark.parametrize("bound", [False, True])
async def test_a_listing_is_for_the_account_the_credentials_act_as_now(bound):
    resolution = resolution_reading(OTHER)
    if bound:
        resolution.bind(OTHER)
    # Even with no account bound, a listing for another identity is refused.
    await refused("channel_identity_mismatch", resolution.listing(ME, []))
    listing = await resolution.listing(OTHER, [])
    assert (listing.account, listing.conversations) == (OTHER, ())
    assert resolution.account == OTHER


def test_the_first_account_binds_and_another_is_refused():
    resolution = resolution_reading(ME)
    assert resolution.account is None
    assert resolution.check(OTHER).user_id == "U2"
    assert resolution.bind(ME) is ME
    # The same account, whatever its labels say.
    assert resolution.bind(Identity(user_id="U1", workspace_id="T1")).user is None
    with pytest.raises(RefusedError, match="channel_identity_mismatch"):
        resolution.check(Identity(user_id="U1", workspace_id="T2"))
    assert resolution.account is not None
    assert resolution.account.workspace_id == "T1"


def test_the_identity_binds_only_when_no_account_is_bound():
    resolution = resolution_reading(ME)
    assert resolution.adopt(ME) is ME
    # The engine compares the identity with its plan; the bound account stays.
    assert resolution.adopt(OTHER) is OTHER
    assert resolution.account is ME


async def test_a_change_binds_the_verified_account_and_refuses_another_owner():
    resolution = resolution_reading(ME, OTHER)
    await resolution.check_owner("U1")
    assert resolution.account is ME
    # Bound once: the account is not read again.
    await resolution.check_owner("U1")
    for owner in ("U2", None, 1):
        await refused("item_owner_mismatch", resolution.check_owner(owner))
