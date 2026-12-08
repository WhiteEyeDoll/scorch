"""Records refuse what they do not declare, so a misspelled field cannot vanish."""

from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, ValidationError

from scorch.application.config import WorkspaceSelection
from scorch.cleanup import CleanupProgress
from scorch.providers.models import Identity, Message
from tests.support.fake import FAKE

PRIVATE = "private-value-never-echoed"


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (
            CleanupProgress,
            {
                "total": 1,
                "processed": 0,
                "deleted": 0,
                "already_gone": 0,
                "failed": 0,
                "status": "starting",
                "reactoin": PRIVATE,
            },
        ),
        (
            Message,
            {
                "id": "1",
                "channel_id": "C1",
                "author_id": "U1",
                "created_at": datetime(2024, 1, 1, tzinfo=UTC),
                "deletable": True,
                "txet": PRIVATE,
            },
        ),
        (
            Identity,
            {
                "user_id": "U1",
                "workspace_id": "T1",
                "workpsace": PRIVATE,  # codespell:ignore workpsace
            },
        ),
        (
            WorkspaceSelection,
            {
                "provider": FAKE,
                "workspace": "work",
                "settings": {},
                "setings": PRIVATE,  # codespell:ignore setings
            },
        ),
    ],
)
def test_an_unknown_field_is_refused_without_echoing_its_value(
    model: type[BaseModel], data: dict[str, object]
):
    with pytest.raises(ValidationError) as caught:
        model.model_validate(data)
    assert "extra_forbidden" in str(caught.value)
    assert PRIVATE not in str(caught.value)
