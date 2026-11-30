"""What a plan records beside its items: ineligible items and discovery notes.

Ineligible own items and disagreeing versions count for every subject; stale
search hits and limited history are notes providers send while listing
messages, and reactions record limited history too.
"""

from datetime import UTC, datetime

import pytest

from scorch.cleanup import FileCleanup, MessageCleanup, MessagePlan, TimeBounds
from scorch.providers.events import (
    DiscoveryNote,
    DiscoveryNoteKind,
    notify_discovery_note,
)
from scorch.providers.models import Message
from tests.support.items import GENERAL, ME, RANDOM, message, noon
from tests.support.providers import FakeProvider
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


async def test_notes_are_forwarded_live_and_search_retries_stay_off_the_plan():
    provider = noting(
        [message("own-ok", "C1")],
        {"C1": ["search_retry", "search_retry", "stale_candidate"]},
    )
    seen: list[DiscoveryNote] = []
    plan = await MessageCleanup(provider).discover(["C1"], on_note=seen.append)
    assert seen == [
        DiscoveryNote(kind="search_retry", channel_id="C1"),
        DiscoveryNote(kind="search_retry", channel_id="C1"),
        DiscoveryNote(kind="stale_candidate", channel_id="C1"),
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
    assert seen == [DiscoveryNote(kind="history_limited", channel_id="C1")]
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
