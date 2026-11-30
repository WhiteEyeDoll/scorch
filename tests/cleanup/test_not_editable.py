"""Messages the platform will not let anyone edit, such as in archived channels.

A redact-only plan leaves them out and counts them, because redaction cannot
change them; deletion still can, so every other action keeps them.
"""

import pytest

from scorch.cleanup import MessageCleanup
from scorch.errors import ChatError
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


async def test_a_plan_switched_to_redact_only_refuses_its_uneditable_message():
    # The plan's action is rechecked with its messages before any change.
    fake = provider()
    plan = await MessageCleanup(fake).discover(["C1"], action="delete")
    switched = plan.model_copy(update={"action": "redact"})
    with pytest.raises(ChatError, match="contains ineligible"):
        await MessageCleanup(fake).apply(switched)
    assert fake.changes == []
