"""Isolate provider registrations, including authentication metadata."""

import pytest


@pytest.fixture(autouse=True)
def _isolate_provider_registry(isolated_registry: None) -> None:
    pass
