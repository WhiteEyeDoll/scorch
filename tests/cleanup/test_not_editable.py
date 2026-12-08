"""Messages the platform will not let anyone edit, such as in archived channels.

A redact-only plan leaves them out and counts them, because redaction cannot
change them; deletion still can, so every other action keeps them.
"""

import pytest
from pydantic import ValidationError

from scorch.cleanup import IneligibleCount, MessageCleanup
from scorch.errors import ChatError
from scorch.providers.models import Ineligibility, Message
from tests.support.items import GENERAL, ME, message
from tests.support.providers import DeletingRedactingProvider


def provider() -> DeletingRedactingProvider:
    return DeletingRedactingProvider(
        identity=ME,
        channels=[GENERAL],
        messages=[message("open"), message("archived", editable=False)],
    )


@pytest.mark.parametrize(
    ("action", "planned", "not_editable"),
    [
        ("redact", ["open"], 1),
        ("delete", ["archived", "open"], 0),
        ("delete_or_redact", ["archived", "open"], 0),
        ("redact_or_delete", ["archived", "open"], 0),
    ],
)
async def test_only_a_redact_only_plan_leaves_out_and_counts_uneditable_messages(
    action, planned, not_editable
):
    plan = await MessageCleanup(provider()).discover(["C1"], action=action)
    assert sorted(item.id for item in plan.messages) == planned
    assert plan.not_editable == not_editable
    assert plan.ineligible == 0


PAST_DELETE_LIMIT = Ineligibility(code="delete_limit", message="past deletion")
PAST_EDIT_LIMIT = Ineligibility(code="edit_limit", message="past editing")


@pytest.mark.parametrize(
    ("action", "reasons"),
    [
        # A redaction is refused for the edit's reason; where editing follows
        # deletion, for the deletion's.
        ("redact", {PAST_EDIT_LIMIT: 1, PAST_DELETE_LIMIT: 1}),
        ("delete", {PAST_DELETE_LIMIT: 2}),
        ("delete_or_redact", {PAST_DELETE_LIMIT: 2}),
        ("redact_or_delete", {PAST_DELETE_LIMIT: 2}),
    ],
)
async def test_a_plan_says_why_it_cannot_make_its_own_change(action, reasons):
    fake = DeletingRedactingProvider(
        identity=ME,
        channels=[GENERAL],
        messages=[
            message("old", reason=PAST_DELETE_LIMIT, edit_reason=PAST_EDIT_LIMIT),
            message("unknown", reason=PAST_DELETE_LIMIT),
        ],
    )
    plan = await MessageCleanup(fake).discover(["C1"], action=action)
    assert plan.ineligible == 2
    assert set(plan.ineligible_reasons) == {
        IneligibleCount(reason=reason, count=count) for reason, count in reasons.items()
    }


def test_only_a_message_that_is_not_editable_has_a_reason_for_it():
    editable = message("open").model_dump()
    with pytest.raises(ValidationError, match="not editable has a reason"):
        Message.model_validate({**editable, "not_editable_reason": PAST_EDIT_LIMIT})


async def test_a_plan_switched_to_redact_only_refuses_its_uneditable_message():
    # The plan's action is rechecked with its messages before any change.
    fake = provider()
    plan = await MessageCleanup(fake).discover(["C1"], action="delete")
    switched = plan.model_copy(update={"action": "redact"})
    with pytest.raises(ChatError, match="contains ineligible"):
        await MessageCleanup(fake).apply(switched)
    assert fake.changes == []
