"""Per-item failures name their subject's own identifiers, told apart by kind."""

import json

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    CleanupResult,
    FailureCause,
    FileFailure,
    ItemFailure,
    MessageFailure,
    ReactionFailure,
)

FAILURES = (
    MessageFailure(channel_id="C1", message_id="1.0", code="cant_delete_message"),
    FileFailure(file_id="F1", code="cant_delete_file"),
    ReactionFailure(channel_id="C1", message_id="2.0", name="fire", code="denied"),
)


def test_each_kind_round_trips_with_only_its_own_fields():
    result = CleanupResult(eligible=3, failed=3, failures=FAILURES)
    dumped = result.model_dump(mode="json")["failures"]
    assert dumped == [
        {
            "kind": "message",
            "channel_id": "C1",
            "message_id": "1.0",
            "code": "cant_delete_message",
        },
        {"kind": "file", "file_id": "F1", "code": "cant_delete_file"},
        {
            "kind": "reaction",
            "channel_id": "C1",
            "message_id": "2.0",
            "code": "denied",
        },
    ]
    # Read back, a reaction failure keeps where it was; its emoji is content
    # and never serialized.
    read = CleanupResult.model_validate_json(result.model_dump_json())
    assert read.model_dump(mode="json") == result.model_dump(mode="json")
    assert read.failures[2] == FAILURES[2].model_copy(update={"name": None})


@pytest.mark.parametrize(
    "failure",
    [
        {"kind": "channel", "channel_id": "C1", "code": "x"},
        {"kind": "file", "message_id": "F1", "code": "x"},
        {"kind": "file", "file_id": "F1", "message_id": "1.0", "code": "x"},
        {"channel_id": "C1", "message_id": "1.0", "code": "x"},
    ],
)
def test_unknown_kinds_and_another_subjects_fields_are_rejected(failure):
    # JSON, where a list is a valid tuple: only the failure itself is wrong.
    with pytest.raises(ValidationError):
        CleanupResult.model_validate_json(
            json.dumps({"eligible": 1, "failed": 1, "failures": [failure]})
        )


def test_every_kind_is_an_item_failure_but_the_base_never_enters_a_result():
    assert all(isinstance(failure, ItemFailure) for failure in FAILURES)
    with pytest.raises(ValidationError):
        CleanupResult.model_validate(
            {
                "eligible": 1,
                "failed": 1,
                "failures": (ItemFailure(kind="message", code="x"),),
            }
        )


@pytest.mark.parametrize(
    ("kind", "identifiers"),
    [
        (MessageFailure, {"channel_id": "C1", "message_id": "1.0"}),
        (FileFailure, {"file_id": "F1"}),
        (ReactionFailure, {"channel_id": "C1", "message_id": "1.0"}),
    ],
)
def test_every_kind_carries_every_field_of_its_cause(kind, identifiers):
    cause = FailureCause(code="denied", uncertain=True, reason="Not allowed")
    failure = kind.of(cause, **identifiers)
    # Declared once on FailureCause, so a new field reaches every kind.
    assert {name: getattr(failure, name) for name in FailureCause.model_fields} == {
        name: getattr(cause, name) for name in FailureCause.model_fields
    }


@pytest.mark.parametrize(("failed", "failures"), [(1, ()), (0, FAILURES[:1])])
def test_a_result_records_exactly_the_failures_it_counts(failed, failures):
    with pytest.raises(ValidationError, match="records each failure it counts"):
        CleanupResult(eligible=1, failed=failed, failures=failures)


@pytest.mark.parametrize(
    "counts",
    [{"deleted": 2}, {"redacted": 1, "already_gone": 1}, {"deleted": 1, "redacted": 1}],
)
def test_a_result_counts_no_more_outcomes_than_items(counts):
    with pytest.raises(ValidationError, match="no more outcomes than items"):
        CleanupResult(eligible=1, **counts)


def test_unattempted_items_are_the_eligible_ones_without_an_outcome():
    result = CleanupResult(
        eligible=5, deleted=1, already_gone=1, failed=1, failures=FAILURES[:1]
    )
    assert (result.processed, result.unattempted) == (3, 2)


def test_a_reaction_failures_emoji_stays_out_of_its_repr():
    failure = ReactionFailure(
        channel_id="C1", message_id="2.0", name="PRIVATE_EMOJI", code="denied"
    )
    assert "PRIVATE_EMOJI" not in repr(failure)
    assert failure.name == "PRIVATE_EMOJI"
