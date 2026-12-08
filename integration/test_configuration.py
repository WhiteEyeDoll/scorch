"""What every provider's alias keeps alike in the suite's own configuration
directory: its credentials, moved between stores."""

from typing import Any

import pytest

from integration.target import LiveTarget
from scorch.application.credentials import credentials_path, keychain_backend, store_of


def test_credential_store_switches_and_verifies(live: LiveTarget[Any]):
    directory = live.config_dir
    original = store_of(directory, live.selection())
    try:
        moved = live.cli("config", "set", "credential-store", "file")
        assert moved.exit_code == 0, moved
        assert moved.setup().credential_store == "file", moved
        assert credentials_path(directory).stat().st_mode & 0o777 == 0o600
        checked = live.cli("auth", "check")
        assert checked.exit_code == 0, checked
        assert checked.setup().credential_store == "file", checked
        if keychain_backend() is None:
            pytest.skip("no OS keychain on this host; file store verified")
        moved = live.cli("config", "set", "credential-store", "keychain")
        assert moved.exit_code == 0, moved
        assert moved.setup().credential_store == "keychain", moved
        checked = live.cli("auth", "check")
        assert checked.exit_code == 0, checked
    finally:
        # Put the credentials back in the store they started in, through the
        # same CLI path, which removes the entry it replaces.
        restored = live.cli("config", "set", "credential-store", original)
        assert restored.exit_code == 0, restored
