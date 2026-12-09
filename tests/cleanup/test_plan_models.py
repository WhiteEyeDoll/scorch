"""The three plan models share one validated core but keep their own field order."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from scorch.cleanup import (
    FileFailure,
    FilePlan,
    MessageFailure,
    MessagePlan,
    ReactionFailure,
    ReactionPlan,
)
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME
from tests.support.subjects import subjects

CANARY = "PRIVATE_FAILURE_CANARY"


@pytest.mark.parametrize(
    ("plan", "fields"),
    [
        (
            MessagePlan(provider=FAKE, identity=ME, channels=(GENERAL,), messages=()),
            [
                "provider",
                "identity",
                "bounds",
                "ineligible",
                "ineligible_reasons",
                "limitations",
                "channels",
                "messages",
                "action",
                "messages_scope",
                "stale_candidates",
                "history_limited",
                "not_editable",
            ],
        ),
        (
            FilePlan(provider=FAKE, identity=ME, channels=(GENERAL,), files=()),
            [
                "provider",
                "identity",
                "bounds",
                "ineligible",
                "ineligible_reasons",
                "limitations",
                "channels",
                "files_scope",
                "file_reach",
                "protected",
                "removes_shares",
                "files",
                "shares",
                "shared_elsewhere",
                "kept_in_channels",
            ],
        ),
        (
            ReactionPlan(provider=FAKE, identity=ME, channels=(GENERAL,), reactions=()),
            [
                "provider",
                "identity",
                "bounds",
                "ineligible",
                "ineligible_reasons",
                "limitations",
                "channels",
                "reactions",
                "scanned",
                "history_limited",
            ],
        ),
    ],
    ids=["messages", "files", "reactions"],
)
def test_each_plan_dumps_its_documented_fields_in_order(plan, fields):
    assert list(plan.model_dump()) == fields
    assert list(plan.model_dump(mode="json")) == fields


@subjects
def test_every_plan_normalizes_its_limits_and_checks_the_provider_name(subject):
    arguments = {
        "provider": FAKE,
        "identity": ME,
        "channels": (GENERAL,),
        subject.items_field: (),
    }
    plus_two = timezone(timedelta(hours=2))
    plan = subject.plan.model_validate(
        arguments
        | {
            "bounds": {
                "start": datetime(2024, 1, 1, 5, tzinfo=plus_two),
                "end": datetime(2024, 1, 2, 5, tzinfo=plus_two),
            }
        }
    )
    assert plan.bounds.start == datetime(2024, 1, 1, 3, tzinfo=UTC)
    assert plan.bounds.end == datetime(2024, 1, 2, 3, tzinfo=UTC)
    assert plan.bounds.start.tzinfo is plan.bounds.end.tzinfo is UTC
    with pytest.raises(ValidationError, match="string_pattern_mismatch"):
        subject.plan.model_validate(arguments | {"provider": "Memory"})


def test_a_file_plan_reports_invalid_bounds_before_its_scope():
    # Neither channel-scoped nor orphan-only, and with reversed bounds.
    with pytest.raises(ValidationError) as caught:
        FilePlan.model_validate(
            {
                "provider": FAKE,
                "identity": ME,
                "files": (),
                "bounds": {
                    "start": datetime(2024, 1, 5, tzinfo=UTC),
                    "end": datetime(2024, 1, 1, tzinfo=UTC),
                },
            }
        )
    assert "Cleanup start must be earlier" in str(caught.value)
    assert "channel-scoped or orphan-only" not in str(caught.value)


@pytest.mark.parametrize(
    ("failure_model", "fields"),
    [
        (MessageFailure, {"channel_id": [CANARY], "message_id": "1.0"}),
        (FileFailure, {"file_id": CANARY.encode()}),
        (
            ReactionFailure,
            {"channel_id": "C1", "message_id": "1.0", "name": [CANARY]},
        ),
    ],
    ids=["message", "file", "reaction"],
)
def test_failures_are_strict_and_hide_their_inputs(failure_model, fields):
    with pytest.raises(ValidationError) as caught:
        failure_model.model_validate({**fields, "code": "x"})
    assert CANARY not in str(caught.value)


@pytest.mark.parametrize(
    "code",
    ["Cant_Delete", "cant delete", "x" * 65, ""],  # codespell:ignore cant
)
@subjects
def test_a_string_that_is_no_code_is_recorded_as_unknown_error(subject, code):
    assert subject.failure("1", code, False).code == "unknown_error"


@pytest.mark.parametrize("code", [CANARY.encode(), 1, None])
@subjects
def test_a_failure_code_must_be_a_string(subject, code):
    failure = subject.failure("1", "cant_delete", False)
    with pytest.raises(ValidationError, match="string_type") as caught:
        type(failure).model_validate(failure.model_dump() | {"code": code})
    assert CANARY not in str(caught.value)
