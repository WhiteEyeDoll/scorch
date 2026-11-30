"""Channel selection in discovery, once per subject.

References and exclusions reach the provider as given, invalid ones fail
before any provider call, a scope never widens, and apply changes only the
items of the frozen plan.
"""

from datetime import UTC, datetime

import pytest

from scorch.cleanup import CleanupProgress, TimeBounds
from scorch.errors import ChatError, RefusedInputError
from scorch.providers.models import Channel, File, Message, Reaction
from tests.support.items import GENERAL, OTHER, RANDOM
from tests.support.providers import (
    GET_IDENTITY,
    RESOLVE_CHANNELS,
    Resolution,
    assert_progress_invariants,
)
from tests.support.subjects import Subject, changes, subjects


def moved(
    subject: Subject, item: Message | File | Reaction, channel_id: str
) -> Message | File | Reaction:
    """``item`` listed in, or shared only with, another channel."""
    if subject.name == "file":
        return item.model_copy(update={"channel_ids": (channel_id,)})
    return item.model_copy(update={"channel_id": channel_id})


@pytest.mark.parametrize("arguments", [{}, {"exclude": []}, {"exclude": ()}])
@subjects
async def test_discovery_always_forwards_the_exclusions(subject, arguments):
    provider = subject.provider([1, 2, 3])
    await subject.engine(provider).discover(["C1"], **arguments)
    assert provider.resolutions == [Resolution(include=("C1",), exclude=())]


@pytest.mark.parametrize(
    ("positive", "negative"),
    [
        ("!room:example.org", "!excluded:example.org"),
        ("@literal-reference", "@literal-exclusion"),
        ("topic-*", "archive-*"),
        (" padded reference ", " padded exclusion "),
    ],
)
@subjects
async def test_references_reach_the_provider_unparsed_and_unnormalized(
    subject, positive, negative
):
    provider = subject.provider([1, 2, 3])
    included = Channel(id="!included:example.org", name=positive)
    excluded = Channel(id="!excluded:example.org", name=negative)
    provider.channels = [included, excluded]
    requested = [positive, negative]
    exclusions = [negative]

    plan = await subject.engine(provider).discover(requested, exclude=exclusions)

    assert provider.resolutions == [
        Resolution(include=(positive, negative), exclude=(negative,))
    ]
    assert requested == [positive, negative]
    assert exclusions == [negative]
    assert plan.channels == (included,)
    assert [listing.channel_ids for listing in provider.listings] == [(included.id,)]
    # The channels are resolved before the identity is asked for.
    assert provider.log[:2] == [RESOLVE_CHANNELS, GET_IDENTITY]


@pytest.mark.parametrize(
    "exclusions",
    [
        None,
        "excluded",
        {"excluded"},
        {"channel": "excluded"},
        True,
        1,
        [None],
        [True],
        [1],
        [b"excluded"],
        [[]],
        [""],
        [" \t\n"],
        ["PRIVATE_EXCLUSION_CANARY", ""],
    ],
)
@subjects
async def test_invalid_exclusions_fail_before_any_provider_call(subject, exclusions):
    provider = subject.provider([1, 2, 3])
    with pytest.raises(ChatError, match="exclusions") as caught:
        await subject.engine(provider).discover(["C1"], exclude=exclusions)
    assert "PRIVATE_EXCLUSION_CANARY" not in str(caught.value)
    assert provider.log == []


@pytest.mark.parametrize(
    "requested",
    [None, [], "general", [None], [True], [1], [b"general"], [""], [" \t"]],
)
@subjects
async def test_invalid_inclusions_never_become_an_exclusion_only_scope(
    subject, requested
):
    provider = subject.provider([1, 2, 3])
    with pytest.raises(ChatError, match="inclusion"):
        await subject.engine(provider).discover(requested, exclude=["random"])
    assert provider.log == []


@subjects
async def test_unsupported_exclusions_fail_without_retrying_a_wider_scope(subject):
    provider = subject.provider([1, 2, 3])
    failure = RefusedInputError("Channel exclusions are not supported.")
    provider.resolution_error = failure
    with pytest.raises(RefusedInputError) as caught:
        await subject.engine(provider).discover(["C1"], exclude=["random"])
    assert caught.value is failure
    assert provider.resolutions == [Resolution(include=("C1",), exclude=("random",))]
    assert provider.log == [RESOLVE_CHANNELS]


@pytest.mark.parametrize("exclusion", ["general", "C1"])
@subjects
async def test_excluding_the_entire_scope_fails_without_identity_or_listing(
    subject, exclusion
):
    provider = subject.provider([1, 2, 3])
    with pytest.raises(ChatError, match="None of the included channels"):
        await subject.engine(provider).discover(["C1"], exclude=[exclusion])
    assert provider.resolutions == [Resolution(include=("C1",), exclude=(exclusion,))]
    assert provider.log == [RESOLVE_CHANNELS]


@pytest.mark.parametrize("exclusion", ["random", "C2"])
@subjects
async def test_only_the_frozen_scope_changes_despite_oversharing_and_new_items(
    subject, exclusion
):
    # Every stored item comes back, whatever channel is listed.
    provider = subject.provider([3, 5, 6, 20])
    provider.overshare = True
    items = getattr(provider, subject.items_field)
    # 3 and 20 are outside the dates; 6 is in the excluded channel.
    items[2] = moved(subject, items[2], "C2")
    requested = ["C1", "C2"]
    exclusions = [exclusion]
    engine = subject.engine(provider)

    plan = await engine.discover(
        requested,
        exclude=exclusions,
        bounds=TimeBounds(
            start=datetime(2024, 1, 5, tzinfo=UTC),
            end=datetime(2024, 1, 15, tzinfo=UTC),
        ),
    )

    assert plan.channels == (GENERAL,)
    assert [subject.key(item) for item in getattr(plan, subject.items_field)] == ["5"]
    assert [listing.channel_ids for listing in provider.listings] == [("C1",)]
    discovery = list(provider.log)

    # Broader selectors, a changed channel list, and new items must not widen
    # the previewed scope or items during apply.
    provider.channels.append(OTHER)
    items.append(subject.item(7, "me"))
    items.append(moved(subject, subject.item(8, "me"), RANDOM.id))
    requested.append(OTHER.id)
    exclusions.clear()
    events: list[CleanupProgress] = []

    result = await engine.apply(plan, on_progress=events.append)

    assert provider.resolutions == [
        Resolution(include=("C1", "C2"), exclude=(exclusion,))
    ]
    assert (result.eligible, result.deleted) == (1, 1)
    # Apply only checks the identity and changes: no resolution, no listing.
    assert provider.log == [*discovery, GET_IDENTITY, *changes(subject, "5")]
    assert {subject.key(event.item) for event in events} == {None, "5"}
    assert events[-1].status == "complete"
    assert_progress_invariants(events, 1)
