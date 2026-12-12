"""Cleanup runs read credentials from the store their record names."""

import pytest

from scorch.application.authentication import NOT_SIGNED_IN
from tests.support.cli_cleanup import (
    CONFIG_DIR,
    CREDENTIALS_PATH,
    FactoryCall,
    Served,
)
from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.secrets import (
    TOKEN,
    assert_private,
)
from tests.support.setup import (
    write_credentials,
)


def test_a_run_reads_keychain_credentials(workspace_cli, served: Served, fake_keychain):
    write_credentials(
        CONFIG_DIR,
        {"token": TOKEN},
        provider=FAKE,
        workspace="work",
        store="keychain",
    )
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["mode"] == "preview"
    # The provider receives its own credentials, nothing the CLI records.
    assert served.calls == [FactoryCall(credentials={"token": TOKEN}, timeout=30.0)]
    assert_private(result)


def test_a_run_fails_closed_when_the_keychain_is_unavailable(
    workspace_cli, served: Served, fake_keychain
):
    write_credentials(
        CONFIG_DIR,
        {"token": TOKEN},
        provider=FAKE,
        workspace="work",
        store="keychain",
    )
    fake_keychain.available = False
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_configuration"
    assert "unavailable" in error["message"]
    assert served.calls == []


@pytest.mark.parametrize(
    "command",
    [
        ["messages", "delete", "--preview"],
        ["files", "delete", "--preview"],
        ["reactions", "remove", "--preview"],
        ["pin"],
    ],
    ids=["messages", "files", "reactions", "pin"],
)
def test_a_configured_workspace_without_credentials_points_at_auth(
    workspace_cli, served: Served, command
):
    CREDENTIALS_PATH.unlink()
    result = workspace_cli.run(*command, output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error == {"code": "invalid_configuration", "message": NOT_SIGNED_IN}
    assert served.calls == []
