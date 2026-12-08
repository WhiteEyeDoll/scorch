"""Saved credentials stay bound to the account that auth recorded for them."""

import pytest

from scorch.providers.models import Identity
from scorch.providers.sign_in import Grant
from tests.support.cli_cleanup import (
    COMMANDS,
    CommandSubject,
    PinningProvider,
    Served,
    every_command,
    merge_workspace_settings,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.cli_services import FakeRenewal
from tests.support.fake import register_fake
from tests.support.items import ME
from tests.support.secrets import (
    COOKIE,
    OTHER_TOKEN,
    TOKEN,
    assert_private,
)

CREDENTIALS = {"token": TOKEN, "cookie": COOKIE}
# The account the fake provider's get_identity reports.
ACCOUNT = {"user_id": ME.user_id, "workspace_id": ME.workspace_id}


@pytest.fixture
def provider() -> PinningProvider:
    """Alice's workspace, from a provider that can also pin, for ``pin``."""
    return workspace_provider(PinningProvider)


@every_command
def test_cleanup_refuses_credentials_whose_account_changed(
    workspace_cli, served: Served, provider: PinningProvider, command: CommandSubject
):
    merge_workspace_settings(
        credentials=CREDENTIALS, account=ACCOUNT | {"user_id": "U9"}
    )
    result = workspace_cli.run(
        command.name, command.change, "--preview", output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "identity_mismatch"
    assert "auth reset" in error["message"]
    assert provider.resolutions == []
    assert provider.listings == []
    assert served.opened == served.closed == 1
    assert_private(result)


@pytest.mark.parametrize(
    "account",
    [ACCOUNT, {"user_id": ME.user_id}, None],
    ids=["recorded", "partial", "none"],
)
def test_cleanup_proceeds_for_the_recorded_or_an_unrecorded_account(
    workspace_cli, served: Served, provider: PinningProvider, account
):
    merge_workspace_settings(credentials=CREDENTIALS, account=account)
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert len(provider.resolutions) == 1
    assert served.opened == served.closed == 1


@pytest.mark.parametrize("partial", [{"user_id": "U9"}, {"workspace_id": "T9"}])
def test_a_partial_identity_record_is_still_checked(
    workspace_cli, served: Served, provider: PinningProvider, partial
):
    merge_workspace_settings(credentials=CREDENTIALS, account=partial)
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "identity_mismatch"
    assert provider.resolutions == []


@pytest.mark.parametrize(
    "command",
    [
        *([command.name, command.change, "--preview"] for command in COMMANDS),
        ["pin", "--no-confirm"],
    ],
    ids=lambda command: command[0],
)
def test_a_renewal_for_another_account_is_an_identity_mismatch(
    workspace_cli, served: Served, provider: PinningProvider, command
):
    # A renewal that turns out to belong to another account is the same
    # failure as a saved record that no longer matches: same code and status.
    renewal = FakeRenewal(
        Grant(
            credentials={"token": OTHER_TOKEN},
            identity=Identity(user_id="U9", workspace_id=ME.workspace_id),
        )
    )
    register_fake(
        served.factory,
        provider_class=type(served.provider),
        approval=renewal.approval(),
    )
    merge_workspace_settings(
        credentials=CREDENTIALS, account=ACCOUNT, method="app", include=["general"]
    )
    result = workspace_cli.run(*command, output_format="json")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "identity_mismatch"
    assert len(renewal.calls) == 1
    assert served.calls == []
    assert provider.log == []
    assert provider.pin_calls == []
    assert_private(result)
