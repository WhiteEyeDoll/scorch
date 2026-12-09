"""Reaction-only rules: own reactions in scope, the scan flag, and versions.

What reactions share with messages and files is tested once per subject, with
``@subjects``, in modules such as test_subjects.py, test_progress.py,
test_provider_contract.py, and test_retention.py.
"""

from collections.abc import Iterable
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from scorch.cleanup import DiscoveryNote, ReactionCleanup, ReactionRequest, TimeBounds
from scorch.errors import ChatError
from scorch.providers.models import Limitation, Reaction
from tests.support.items import GENERAL, ME, RANDOM, reaction
from tests.support.providers import (
    Bypass,
    Listing,
    ReactionProvider,
    bypass_validation,
)


def provider_of(reactions: Iterable[Reaction] = ()) -> ReactionProvider:
    return ReactionProvider(
        identity=ME, channels=(GENERAL, RANDOM), reactions=reactions
    )


async def test_only_own_reactions_in_scope_are_planned_once():
    provider = provider_of(
        [
            reaction("1.0"),
            reaction("1.0", "tada"),
            reaction("1.0"),  # duplicate from a second listing
            reaction("2.0", user="someone"),
            reaction("3.0", channel="C2"),  # excluded below
            reaction("4.0", channel="C9"),  # provider overshare outside the scope
        ]
    )
    provider.overshare = True
    plan = await ReactionCleanup(provider).discover(["C1", "C2"], exclude=["C2"])
    assert [(r.message_id, r.name) for r in plan.reactions] == [
        ("1.0", "fire"),
        ("1.0", "tada"),
    ]
    assert [c.id for c in plan.channels] == ["C1"]
    assert plan.ineligible == 0
    assert plan.scanned is False
    assert plan.history_limited is False
    assert provider.listings == [
        Listing(operation="list_reactions", channel_ids=("C1",))
    ]


async def test_two_emoji_of_one_name_are_two_reactions():
    # Such as a Unicode emoji and a custom one named alike, on one message.
    unicode, custom = (
        reaction("1.0", "octopus", emoji_id=emoji) for emoji in ("u:1f419", "c:7")
    )
    plan = await ReactionCleanup(provider_of([unicode, custom, custom])).discover(
        ["C1"]
    )
    assert [r.emoji_id for r in plan.reactions] == ["c:7", "u:1f419"]


async def test_scan_flag_and_notes_are_forwarded_and_recorded():
    provider = provider_of([reaction("1.0")])
    provider.notes = {"C1": ["reaction_scan", "history_limited"]}
    seen: list[DiscoveryNote] = []
    plan = await ReactionCleanup(provider).discover(
        ["C1"],
        bounds=TimeBounds(start=datetime(2024, 1, 2, tzinfo=UTC)),
        on_note=seen.append,
        request=ReactionRequest(scan=True),
    )
    assert plan.scanned is True
    assert plan.history_limited is True
    assert seen == [
        DiscoveryNote(kind="reaction_scan", channel_id="C1", channel_name="general"),
        DiscoveryNote(kind="history_limited", channel_id="C1", channel_name="general"),
    ]
    assert provider.listings == [
        Listing(
            operation="list_reactions",
            channel_ids=("C1",),
            bounds=TimeBounds(start=datetime(2024, 1, 2, tzinfo=UTC)),
            scan=True,
        )
    ]


@pytest.mark.parametrize("scan", [1, "yes", None])
async def test_the_scan_flag_must_be_a_bool(scan):
    provider = provider_of([reaction("1.0")])
    with pytest.raises(ValidationError):
        ReactionRequest(scan=scan)
    unchecked = ReactionRequest.model_construct(scan=scan)
    with pytest.raises(ChatError, match="scan must be True or False"):
        await ReactionCleanup(provider).discover(["C1"], request=unchecked)
    assert provider.log == []


@pytest.mark.parametrize(
    "second", [{"day": 11}, {"text": "edited"}], ids=["other-time", "other-text"]
)
async def test_disagreeing_versions_of_a_reaction_never_favour_removal(second):
    # Versions are judged together, in either order: one that disagrees makes
    # the reaction ineligible, counted once and never planned.
    own, disagreeing = reaction("1.0"), reaction("1.0", **second)
    for listed in ([own, disagreeing], [disagreeing, own]):
        plan = await ReactionCleanup(provider_of(listed)).discover(["C1"])
        assert plan.reactions == ()
        assert plan.ineligible == 1


async def test_other_users_reactions_with_the_same_emoji_are_not_versions():
    # Each user's reaction is its own item: another user's "fire" on the same
    # message, created or read differently, is neither planned nor a
    # disagreement, while two versions of the user's own reaction are.
    provider = provider_of(
        [
            reaction("1.0"),
            reaction("1.0", user="someone", day=11, text="other"),
            reaction("2.0", day=10),
            reaction("2.0", day=11),
            reaction("2.0", user="someone"),
        ]
    )
    plan = await ReactionCleanup(provider).discover(["C1"])
    assert [(r.message_id, r.user_id) for r in plan.reactions] == [("1.0", "me")]
    assert plan.ineligible == 1


_SCAN_GAP = Limitation(
    code="scan_gap",
    message="A scan misses something",
    subjects=frozenset({"reactions"}),
    condition="scanned",
)


@pytest.mark.parametrize("scanned", [False, True])
async def test_a_scan_limitation_is_stated_only_on_a_scanned_plan(scanned):
    provider = provider_of([reaction("1.0")])
    provider.limitations = (_SCAN_GAP,)
    if scanned:
        provider.notes = {"C1": ["reaction_scan"]}
    plan = await ReactionCleanup(provider).discover(["C1"])
    assert plan.scanned is scanned
    assert plan.limitations == ((_SCAN_GAP,) if scanned else ())
    result = await ReactionCleanup(provider).apply(plan)
    assert result.deleted == 1


@pytest.mark.parametrize("bypass", ["copy", "construct"])
@pytest.mark.parametrize(
    "updates",
    [
        # A scanned plan that dropped the warning, or claims none was needed.
        {"limitations": ()},
        {"scanned": False},
    ],
)
async def test_apply_refuses_a_plan_that_misstates_its_scan(updates, bypass: Bypass):
    provider = provider_of([reaction("1.0")])
    provider.limitations = (_SCAN_GAP,)
    provider.notes = {"C1": ["reaction_scan"]}
    plan = await ReactionCleanup(provider).discover(["C1"])
    provider.log.clear()
    changed = bypass_validation(plan, updates, bypass)
    with pytest.raises(ChatError, match="does not state this provider's limitations"):
        await ReactionCleanup(provider).apply(changed)
    assert provider.log == []


def test_only_a_reaction_limitation_can_depend_on_a_scan():
    with pytest.raises(ValidationError):
        Limitation(
            code="scan_gap",
            message="A scan misses something",
            subjects=frozenset({"reactions", "messages"}),
            condition="scanned",
        )


async def test_a_condition_scorch_does_not_define_fails_safe_to_applying():
    provider = provider_of([reaction("1.0")])
    unknown = Limitation.model_construct(
        code="odd_gap",
        message="Something is missed",
        subjects=frozenset({"reactions"}),
        at_confirmation=False,
        condition="sometimes",
    )
    provider.limitations = (unknown,)
    plan = await ReactionCleanup(provider).discover(["C1"])
    assert plan.limitations == (unknown,)
