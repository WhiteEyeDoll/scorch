"""What a plan records beside its items: ineligible items and discovery notes.

Ineligible own items and disagreeing versions count for every subject; stale
search hits and limited history are notes providers send while listing
messages, and reactions record limited history too.
"""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    FileCleanup,
    IneligibleCount,
    MessageCleanup,
    MessagePlan,
    TimeBounds,
)
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryNoteKind,
    notify_discovery_note,
)
from scorch.providers.models import Ineligibility, Message
from tests.support.items import GENERAL, ME, RANDOM, file, message, noon
from tests.support.providers import FakeProvider, FileProvider
from tests.support.subjects import SUBJECTS, by_name, subjects


def noting(
    messages: list[Message], notes: dict[str, list[DiscoveryNoteKind]]
) -> FakeProvider:
    provider = FakeProvider(identity=ME, channels=(GENERAL, RANDOM), messages=messages)
    provider.notes = notes
    return provider


async def test_plan_records_ineligible_stale_and_limited_notes():
    provider = noting(
        [
            message("own-ok", "C1"),
            message("own-bot", "C1", deletable=False),
            message("other", "C1", author="someone", deletable=False),
            message("own-hidden", "C2", deletable=False),
            # Outside the dates, so not counted.
            message("own-bot-old", "C1", deletable=False, day=1),
            message("own-bot-new", "C1", deletable=False, day=20),
        ],
        {"C1": ["stale_candidate", "stale_candidate"], "C2": ["history_limited"]},
    )
    plan = await MessageCleanup(provider).discover(
        ["C1", "C2"],
        bounds=TimeBounds(
            start=datetime(2024, 1, 6, tzinfo=UTC),
            end=datetime(2024, 1, 15, tzinfo=UTC),
        ),
    )
    assert [item.id for item in plan.messages] == ["own-ok"]
    assert plan.ineligible == 2
    assert plan.stale_candidates == 2
    assert plan.history_limited is True
    # Notes survive the plan's own validation round trip used before apply.
    assert MessagePlan.model_validate(plan.model_dump(mode="python")) == plan


ARCHIVED = Ineligibility(code="archived", message="in an archived channel")
TOO_OLD = Ineligibility(code="too_old", message="past the time limit")


@subjects
async def test_a_plan_counts_the_reasons_a_provider_gave_for_ineligible_items(
    subject,
):
    provider = subject.provider([1])
    getattr(provider, subject.items_field).extend(
        [
            subject.ineligible(2, ARCHIVED),
            subject.ineligible(3, ARCHIVED),
            subject.ineligible(4, TOO_OLD),
            subject.item(5, "me").model_copy(update={"deletable": False}),
        ]
    )
    plan = await subject.engine(provider).discover(["C1"])
    assert [item.created_at for item in getattr(plan, subject.items_field)] == [noon(1)]
    assert plan.ineligible == 4
    assert plan.ineligible_reasons == (
        IneligibleCount(reason=ARCHIVED, count=2),
        IneligibleCount(reason=TOO_OLD, count=1),
    )
    assert subject.plan.model_validate(plan.model_dump(mode="python")) == plan


async def test_a_reason_on_someone_elses_item_is_neither_counted_nor_explained():
    provider = noting([message("theirs", author="someone", reason=ARCHIVED)], {})
    plan = await MessageCleanup(provider).discover(["C1"])
    assert (plan.ineligible, plan.ineligible_reasons) == (0, ())


async def test_a_file_keeps_the_reason_any_of_its_versions_gave():
    provider = FileProvider(
        identity=ME,
        channels=(GENERAL, RANDOM),
        files=[file("F1", "C1"), file("F1", "C1", reason=ARCHIVED)],
    )
    plan = await FileCleanup(provider).discover(["C1", "C2"])
    assert plan.ineligible_reasons == (IneligibleCount(reason=ARCHIVED, count=1),)


def test_a_plan_explains_no_more_items_than_it_counts():
    with pytest.raises(ValidationError, match="explains no more items"):
        MessagePlan(
            provider="fake",
            identity=ME,
            channels=(GENERAL,),
            messages=(),
            ineligible=1,
            ineligible_reasons=(IneligibleCount(reason=ARCHIVED, count=2),),
        )


async def test_notes_are_forwarded_live_and_search_retries_stay_off_the_plan():
    provider = noting(
        [message("own-ok", "C1")],
        {"C1": ["search_retry", "search_retry", "stale_candidate"]},
    )
    seen: list[DiscoveryNote] = []
    plan = await MessageCleanup(provider).discover(["C1"], on_note=seen.append)
    assert seen == [
        DiscoveryNote(kind="search_retry", channel_id="C1", channel_name="general"),
        DiscoveryNote(kind="search_retry", channel_id="C1", channel_name="general"),
        DiscoveryNote(kind="stale_candidate", channel_id="C1", channel_name="general"),
    ]
    assert (plan.stale_candidates, plan.history_limited) == (1, False)
    assert "search_retry" not in str(plan.model_dump())
    assert [item.id for item in plan.messages] == ["own-ok"]


@pytest.mark.parametrize(
    "subject", [s for s in SUBJECTS if s.name != "file"], ids=by_name
)
async def test_notes_reach_the_callback_only_during_discovery(subject):
    # File listings send no notes, so file discovery takes no callback.
    provider = subject.provider([1])
    provider.notes = {"C1": ["history_limited"]}
    seen: list[DiscoveryNote] = []
    engine = subject.engine(provider)
    assert not isinstance(engine, FileCleanup)
    plan = await engine.discover(["C1"], on_note=seen.append)
    notify_discovery_note(DiscoveryNote(kind="stale_candidate", channel_id="C1"))
    assert seen == [
        DiscoveryNote(kind="history_limited", channel_id="C1", channel_name="general")
    ]
    assert plan.history_limited is True


@subjects
async def test_disagreeing_versions_count_as_ineligible_only_inside_the_dates(
    subject,
):
    provider = subject.provider([])
    # Each item is listed twice, the second time a day later: both versions
    # inside the dates, only the first, or neither.
    getattr(provider, subject.items_field).extend(
        version
        for day in (10, 14, 20)
        for version in (
            subject.item(day, "me"),
            subject.item(day, "me").model_copy(update={"created_at": noon(day + 1)}),
        )
    )
    plan = await subject.engine(provider).discover(
        ["C1"], bounds=TimeBounds(end=datetime(2024, 1, 15, tzinfo=UTC))
    )
    assert getattr(plan, subject.items_field) == ()
    assert plan.ineligible == 2
