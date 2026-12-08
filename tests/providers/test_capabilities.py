import pytest

from scorch.providers.capabilities import CHANGE_PROTOCOLS, ProviderCapability
from scorch.values import Choice


def test_provider_capability_vocabulary_has_stable_string_values():
    stable = "message_delete message_redact reaction_delete file_delete"
    assert Choice[ProviderCapability](ProviderCapability).values == (
        *stable.split(),
        "file_share_remove",
    )


def test_every_capability_has_exactly_one_change_protocol():
    protocols = CHANGE_PROTOCOLS
    assert set(protocols) == set(Choice[ProviderCapability](ProviderCapability).values)
    assert len(set(protocols.values())) == len(protocols)
    with pytest.raises(TypeError):
        protocols["message_delete"] = object  # ty: ignore[invalid-assignment]
