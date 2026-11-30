"""Discovery notes are in the report only when set, and in the plan's Notes row."""

from datetime import UTC, datetime

import pytest

from scorch.cleanup import FilePlan, MessagePlan, ReactionPlan, TimeBounds
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME
from tests.support.reports import (
    reacted,
    rendered,
    report_of,
    sent,
    unwrapped,
    uploaded,
)

BEFORE = TimeBounds(end=datetime(2027, 1, 1, tzinfo=UTC))


def notes_plan(
    *, ineligible: int = 0, stale_candidates: int = 0, history_limited: bool = False
) -> MessagePlan:
    return MessagePlan(
        provider=FAKE,
        identity=ME,
        channels=(GENERAL,),
        messages=(sent(),),
        bounds=BEFORE,
        ineligible=ineligible,
        stale_candidates=stale_candidates,
        history_limited=history_limited,
    )


def test_notes_are_omitted_when_nothing_was_skipped():
    report = report_of(notes_plan())
    assert (
        not {
            "ineligible",
            "stale_candidates",
            "history_limited",
        }
        & report.model_dump(mode="json").keys()
    )
    assert "Notes" not in rendered(report)


def test_notes_are_reported_when_present():
    report = report_of(
        notes_plan(ineligible=3, stale_candidates=1, history_limited=True)
    )
    document = report.model_dump(mode="json")
    assert document["ineligible"] == 3
    assert document["stale_candidates"] == 1
    assert document["history_limited"] is True
    text = unwrapped(rendered(report))
    assert "Notes" in text
    assert "3 of your messages are not eligible" in text
    assert "1 stale candidate dropped" in text
    assert "Older history is hidden by the service" in text


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        (
            notes_plan(ineligible=1),
            "1 of your messages is not eligible (system or hidden content",
        ),
        (
            FilePlan(
                provider=FAKE,
                identity=ME,
                channels=(GENERAL,),
                files=(uploaded("F1", "C1"),),
                ineligible=1,
            ),
            "1 of your files is not eligible (not deletable",
        ),
        (
            ReactionPlan(
                provider=FAKE,
                identity=ME,
                channels=(GENERAL,),
                reactions=(reacted("1.0"),),
                ineligible=1,
            ),
            "1 of your reactions is not eligible (system or hidden content",
        ),
    ],
    ids=["messages", "files", "reactions"],
)
def test_a_single_ineligible_item_keeps_the_subject_plural(plan, expected):
    text = unwrapped(rendered(report_of(plan)))
    assert expected in text
    assert "of your message is" not in text
