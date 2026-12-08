"""Discovery notes are in the report only when set, and in the plan's Notes row."""

from datetime import UTC, datetime

import pytest

from scorch.cleanup import (
    FilePlan,
    IneligibleCount,
    MessagePlan,
    ReactionPlan,
    TimeBounds,
)
from scorch.cli.render.widgets import renamed_note
from scorch.cli.reports import RenamedEntry
from scorch.providers.models import Ineligibility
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
    *,
    ineligible: int = 0,
    stale_candidates: int = 0,
    history_limited: bool = False,
    reasons: tuple[IneligibleCount, ...] = (),
) -> MessagePlan:
    return MessagePlan(
        provider=FAKE,
        identity=ME,
        channels=(GENERAL,),
        messages=(sent(),),
        bounds=BEFORE,
        ineligible=ineligible,
        ineligible_reasons=reasons,
        stale_candidates=stale_candidates,
        history_limited=history_limited,
    )


def test_notes_are_omitted_when_nothing_was_skipped():
    report = report_of(notes_plan())
    assert (
        not {
            "ineligible",
            "ineligible_reasons",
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


ARCHIVED = Ineligibility(code="archived", message="in an archived channel")
TOO_OLD = Ineligibility(code="too_old", message="past the time limit")


@pytest.mark.parametrize(
    ("ineligible", "expected"),
    [
        (
            3,
            (
                "3 of your messages are not eligible: 2 in an archived channel; "
                "1 past the time limit"
            ),
        ),
        (
            5,
            (
                "5 of your messages are not eligible: 2 in an archived channel; "
                "1 past the time limit; 2 for another reason (system or hidden content"
            ),
        ),
    ],
    ids=["all-explained", "some-unexplained"],
)
def test_the_providers_reasons_explain_ineligible_items(ineligible, expected):
    reasons = (
        IneligibleCount(reason=ARCHIVED, count=2),
        IneligibleCount(reason=TOO_OLD, count=1),
    )
    report = report_of(notes_plan(ineligible=ineligible, reasons=reasons))
    assert expected in unwrapped(rendered(report))
    assert report.model_dump(mode="json")["ineligible_reasons"] == [
        {"reason": {"code": "archived", "message": ARCHIVED.message}, "count": 2},
        {"reason": {"code": "too_old", "message": TOO_OLD.message}, "count": 1},
    ]


@pytest.mark.parametrize(
    ("name", "reference", "commands"),
    [
        ("general", "old", "config add include general and config remove include old"),
        (
            "Team Updates",
            "old one",
            "config add include 'Team Updates' and config remove include 'old one'",
        ),
    ],
)
def test_a_renamed_pin_s_commands_can_be_copied_as_printed(name, reference, commands):
    entry = RenamedEntry(list="include", id="C1", name=name, reference=reference)
    assert commands in renamed_note(entry)


def test_a_renamed_pin_read_back_without_names_still_says_how_to_correct_it():
    entry = RenamedEntry(list="exclude", id="C1")
    note = renamed_note(entry)
    assert "C1" in note
    assert "None" not in note
