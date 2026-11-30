"""Apply rebuilds every plan through its model and never echoes what it refuses."""

import logging
import warnings
from datetime import datetime, timedelta, timezone
from typing import Literal

import pytest

from scorch.errors import ChatError
from tests.support.providers import Bypass, bypass_validation
from tests.support.secrets import assert_sanitized
from tests.support.subjects import SUBJECTS, Subject, changes, planned, subjects

CANARY = "PRIVATE_PLAN_CANARY"

# Each subject's names for the item fields these tests corrupt; other fields
# have the same name for every subject.
ROLES: dict[str, dict[str, str]] = {
    "message": {"id": "id", "owner": "author_id", "text": "text"},
    "file": {"id": "id", "owner": "owner_id", "text": "name"},
    "reaction": {"id": "message_id", "owner": "user_id", "text": "text"},
}


def field_of(subject: Subject, target: str, role: str) -> str:
    if target == "item":
        return ROLES[subject.name].get(role, role)
    if target == "plan" and role == "items":
        return subject.items_field
    return role


@pytest.mark.parametrize("warning_policy", ["default", "error"])
@pytest.mark.parametrize("bypass", ["copy", "construct"])
@pytest.mark.parametrize(
    ("target", "role", "value"),
    [
        ("item", "text", [CANARY]),
        ("item", "text", {"body": CANARY}),
        ("item", "id", [CANARY]),
        ("item", "owner", "\n" + CANARY),
        ("item", "created_at", CANARY),
        (
            "item",
            "created_at",
            datetime.min.replace(tzinfo=timezone(timedelta(hours=1))),
        ),
        (
            "item",
            "created_at",
            datetime.max.replace(tzinfo=timezone(timedelta(hours=-1))),
        ),
        ("identity", "user_id", [CANARY]),
        ("identity", "workspace_id", "\n" + CANARY),
        ("channel", "id", [CANARY]),
        ("channel", "id", "\n" + CANARY),
        ("plan", "identity", CANARY),
        ("plan", "channels", CANARY),
        ("plan", "items", CANARY),
        ("plan", "bounds", CANARY),
        ("bounds", "start", CANARY),
        ("bounds", "end", CANARY),
    ],
)
@subjects
async def test_malformed_plan_is_rejected_without_exposing_inputs(
    *,
    subject,
    target: str,
    role: str,
    value: object,
    bypass: Bypass,
    warning_policy: Literal["default", "error"],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
):
    _, plan = await planned(subject, [1, 2])
    field = field_of(subject, target, role)
    updates: dict[str, object]
    if target == "item":
        items = getattr(plan, subject.items_field)
        corrupted = bypass_validation(items[1], {field: value}, bypass)
        updates = {subject.items_field: (items[0], corrupted)}
    elif target == "identity":
        updates = {"identity": bypass_validation(plan.identity, {field: value}, bypass)}
    elif target == "channel":
        updates = {
            "channels": (bypass_validation(plan.channels[0], {field: value}, bypass),)
        }
    elif target == "bounds":
        updates = {"bounds": bypass_validation(plan.bounds, {field: value}, bypass)}
    else:
        updates = {field: value}
    plan = bypass_validation(plan, updates, bypass)
    provider = subject.provider([1, 2])
    events = []

    with caplog.at_level(logging.DEBUG), warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter(warning_policy)
        with pytest.raises(ChatError, match=f"^Invalid {subject.label}\\.$") as error:
            await subject.engine(provider).apply(plan, on_progress=events.append)

    assert type(error.value) is ChatError
    assert_sanitized(error.value, CANARY)
    assert caught == []
    assert caplog.records == []
    assert capsys.readouterr() == ("", "")
    assert provider.log == []
    assert events == []


@pytest.mark.parametrize("bypass", ["copy", "construct"])
@subjects
async def test_valid_bypassed_nested_models_are_revalidated_into_a_fresh_snapshot(
    subject, bypass: Bypass
):
    provider, plan = await planned(subject, [1])
    text = ROLES[subject.name]["text"]
    item = bypass_validation(
        getattr(plan, subject.items_field)[0], {text: CANARY}, bypass
    )
    plan = bypass_validation(
        plan,
        {
            "identity": bypass_validation(plan.identity, {}, bypass),
            "channels": (bypass_validation(plan.channels[0], {}, bypass),),
            subject.items_field: (item,),
        },
        bypass,
    )
    events = []

    result = await subject.engine(provider).apply(plan, on_progress=events.append)

    assert result.deleted == result.eligible == 1
    assert result.failed == 0
    current = next(event.item for event in events if event.item is not None)
    # What was applied is a validated copy, not the caller's object.
    assert current == item
    assert current is not item
    assert provider.changes == changes(subject, "1")


@subjects
async def test_a_plan_of_another_subject_is_refused_before_any_call(subject):
    other = next(each for each in SUBJECTS if each.name != subject.name)
    _, plan = await planned(other)
    provider = subject.provider([1, 2, 3])
    with pytest.raises(ChatError, match=f"^Invalid {subject.label}\\.$"):
        await subject.engine(provider).apply(plan)
    assert provider.log == []
