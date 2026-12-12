import pytest

from scorch.providers.capabilities import CHANGES, ProviderCapability
from scorch.values import Choice


def test_provider_capability_vocabulary_has_stable_string_values():
    stable = "message_delete message_redact reaction_delete file_delete"
    assert Choice[ProviderCapability](ProviderCapability).values == (
        *stable.split(),
        "file_share_remove",
        "scheduled_message_delete",
    )


def test_every_capability_has_exactly_one_change_protocol():
    assert set(CHANGES) == set(Choice[ProviderCapability](ProviderCapability).values)
    protocols = {change.protocol for change in CHANGES.values()}
    assert len(protocols) == len(CHANGES)
    with pytest.raises(TypeError):
        CHANGES["message_delete"] = CHANGES["file_delete"]  # ty: ignore[invalid-assignment]
