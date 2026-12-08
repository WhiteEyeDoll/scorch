"""What any provider can rely on: opaque IDs, exact UTC limits, and versions.

The engine never interprets an ID, compares instants rather than wall-clock
times, and judges every listed version of one item together.
"""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from scorch.cleanup import MessageCleanup, TimeBounds
from scorch.providers.models import File, Message, Reaction
from tests.support.items import GENERAL, ME, noon
from tests.support.providers import CoreProvider, DeleteOnlyProvider
from tests.support.subjects import Subject, changes, subjects

OPAQUE = "$opaque/event:α"
CANARY = "PRIVATE_ITEM_CANARY"
TENTH = noon(10)


def listed(
    subject: Subject,
    key: str,
    *,
    created_at: datetime = TENTH,
    owner: str = "me",
) -> Message | File | Reaction:
    """One of ``subject``'s items, keyed by ``key``, as a provider lists it."""
    if subject.name == "message":
        return Message(
            id=key,
            channel_id="C1",
            author_id=owner,
            created_at=created_at,
            deletable=True,
            text=CANARY,
        )
    if subject.name == "file":
        return File(
            id=key,
            owner_id=owner,
            created_at=created_at,
            channel_ids=("C1",),
            deletable=True,
            name=CANARY,
        )
    return Reaction(
        channel_id="C1",
        message_id=key,
        user_id=owner,
        emoji_id="fire",
        name="fire",
        created_at=created_at,
        text=CANARY,
    )


def stock(subject: Subject, *items: Message | File | Reaction) -> CoreProvider:
    """``subject``'s fake holding exactly ``items``, returned for any channel."""
    provider = subject.provider([])
    getattr(provider, subject.items_field).extend(items)
    provider.overshare = True
    return provider


@subjects
async def test_opaque_ids_reach_the_provider_unchanged(subject):
    provider = stock(subject, listed(subject, OPAQUE))
    engine = subject.engine(provider)
    plan = await engine.discover(["C1"])
    items = getattr(plan, subject.items_field)
    assert [subject.key(item) for item in items] == [OPAQUE]
    result = await engine.apply(plan)
    assert result.deleted == 1
    assert provider.changes == changes(subject, OPAQUE)
    assert provider.received(subject.change(OPAQUE).operation) == list(items)


@subjects
async def test_discovery_compares_items_with_the_limit_as_instants(subject):
    limit = datetime(2024, 1, 11, tzinfo=UTC)
    just_before_in_another_zone = datetime(
        2024, 1, 11, 1, 59, 59, 999999, tzinfo=timezone(timedelta(hours=2))
    )
    provider = stock(
        subject,
        listed(subject, "included"),
        listed(subject, "same-instant", created_at=just_before_in_another_zone),
        listed(subject, "boundary", created_at=limit),
        listed(subject, "newer", created_at=limit + timedelta(microseconds=1)),
    )
    plan = await subject.engine(provider).discover(["C1"], bounds=TimeBounds(end=limit))
    items = getattr(plan, subject.items_field)
    assert [subject.key(item) for item in items] == ["included", "same-instant"]


@pytest.mark.parametrize(
    "created_at",
    [
        datetime(2024, 1, 1),  # noqa: DTZ001 - naive on purpose
        datetime.min.replace(tzinfo=timezone(timedelta(hours=1))),
        datetime.max.replace(tzinfo=timezone(timedelta(hours=-1))),
    ],
    ids=["naive", "before-utc-minimum", "after-utc-maximum"],
)
@subjects
def test_items_need_a_timestamp_that_is_an_instant_in_utc(subject, created_at):
    with pytest.raises(ValidationError) as caught:
        listed(subject, "1", created_at=created_at)
    assert str(created_at) not in str(caught.value)
    assert CANARY not in str(caught.value)


@subjects
async def test_identical_versions_of_an_item_are_planned_once(subject):
    plan = await subject.engine(
        stock(subject, listed(subject, "1"), listed(subject, "1"))
    ).discover(["C1"])
    assert [subject.key(item) for item in getattr(plan, subject.items_field)] == ["1"]
    assert plan.ineligible == 0


@subjects
async def test_an_item_listed_only_as_someone_elses_is_not_counted(subject):
    plan = await subject.engine(
        stock(subject, listed(subject, "1", owner="someone"))
    ).discover(["C1"])
    assert getattr(plan, subject.items_field) == ()
    assert plan.ineligible == 0


@pytest.mark.parametrize(
    "second",
    [
        {"deletable": False},
        {"created_at": noon(9)},
        {"text": "edited between the reads"},
        {"author_id": "someone-else"},
    ],
    ids=["not-deletable", "other-time", "other-text", "other-author"],
)
async def test_disagreeing_versions_of_a_message_never_favour_deletion(second):
    # Versions are judged together, in either order: one that disagrees makes
    # the message unverifiable, counted once as ineligible and never planned.
    # Files and reactions combine their versions by their own rules, tested in
    # their modules.
    first = Message(
        id="1", channel_id="C1", author_id="me", created_at=TENTH, deletable=True
    )
    other = first.model_copy(update=second)
    for messages in ([first, other], [other, first]):
        provider = DeleteOnlyProvider(
            identity=ME, channels=(GENERAL,), messages=messages
        )
        plan = await MessageCleanup(provider).discover(["C1"])
        assert plan.messages == ()
        assert plan.ineligible == 1
