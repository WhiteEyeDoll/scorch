"""Previews, confirmation, and apply through a provider a library user registered.

Nothing in the CLI's flow depends on one provider's shape: a provider of its
own, with opaque IDs unlike the shared fake's and its own credential fields,
previews, refuses, cancels, and applies as any other does. The flow every
command shares is in test_subjects.
"""

from collections.abc import Mapping

import pytest

from scorch.cli.codes import EXIT_STATUS
from scorch.errors import RefusedInputError
from scorch.providers.models import Channel, Identity, Message
from tests.support.cli_cleanup import (
    CREATED_AT,
    CleanupProvider,
    FactoryCall,
    Served,
    merge_workspace_settings,
    serve_as,
)
from tests.support.cli_harness import CliHarness, Terminal, json_output
from tests.support.providers import cancel_in_flight, deletion
from tests.support.secrets import (
    COOKIE,
    MESSAGE_TEXT,
    OTHER_TOKEN,
    TOKEN,
    assert_private,
)

ROOM = Channel(id="room/開発", name="#開発:α")
MESSAGE = Message(
    id="not-a-timestamp/💬:42",
    channel_id=ROOM.id,
    author_id="person:α",
    created_at=CREATED_AT,
    deletable=True,
    text=MESSAGE_TEXT,
)
ARGS = ("--provider", "custom", "--workspace", "remote", "messages")


def _requires_api_key(credentials: Mapping[str, str], timeout: float) -> None:
    if set(credentials) != {"api_key"}:
        raise RefusedInputError("Custom provider requires an api_key string.")


@pytest.fixture
def custom(
    workspace_cli: CliHarness, isolated_registry: None
) -> Served[CleanupProvider]:
    """A registered ``custom`` provider whose ``remote`` workspace is signed in."""
    custom = serve_as(
        "custom",
        CleanupProvider(
            identity=Identity(user_id="person:α", workspace_id="space/β"),
            channels=(ROOM,),
            messages=(MESSAGE,),
        ),
        check=_requires_api_key,
    )
    merge_workspace_settings(include=["general"], credentials={"token": OTHER_TOKEN})
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=["#開発:α", "room/β", "#開発:α"],
    )
    return custom


def _run(workspace_cli: CliHarness, *args: str, output_format: str = "json", **options):
    return workspace_cli.invoke(
        ["--output-format", output_format, *ARGS, *args], **options
    )


def test_help_builds_no_provider(workspace_cli: CliHarness, custom: Served):
    result = workspace_cli.invoke([*ARGS, "--help"])
    assert result.exit_code == 0, result.output
    assert custom.calls == []
    assert custom.opened == 0


def test_preview_sends_the_saved_scope_and_reports_opaque_ids(
    workspace_cli: CliHarness, custom: Served
):
    result = _run(workspace_cli, "delete", "--preview")
    assert result.exit_code == 0, result.output
    payload = json_output(result)
    assert payload["provider"] == "custom"
    assert "workspace" not in payload
    assert payload["identity"] == {"user_id": "person:α", "workspace_id": "space/β"}
    assert payload["eligible"] == 1
    assert "messages" not in payload
    assert [resolution.include for resolution in custom.provider.resolutions] == [
        ("#開発:α", "room/β")
    ]
    assert custom.calls == [FactoryCall(credentials={"api_key": TOKEN}, timeout=30.0)]
    assert custom.provider.changes == []
    assert_private(result)


def test_unconfirmable_and_refused_deletions_change_nothing(
    workspace_cli: CliHarness, custom: Served, terminal: Terminal
):
    refused = _run(workspace_cli, "delete", input="DELETE\n")
    assert refused.exit_code == 2
    assert json_output(refused)["error"]["code"] == "confirmation_required"
    assert custom.calls == []
    assert custom.opened == 0
    terminal.stdin = True
    declined = _run(workspace_cli, "delete", output_format="table", input="no\n")
    # Declining is a cancellation, which changes nothing.
    assert declined.exit_code == EXIT_STATUS["cancelled"]
    assert "Type DELETE" in declined.stderr
    assert custom.opened == custom.closed == 1
    assert custom.provider.changes == []
    for result in (refused, declined):
        assert_private(result)


def test_apply_deletes_the_message_by_its_opaque_id(
    workspace_cli: CliHarness, custom: Served
):
    result = _run(workspace_cli, "delete", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["result"]["deleted"] == 1
    assert custom.provider.changes == [deletion(MESSAGE.id)]
    assert custom.opened == custom.closed == 1
    assert_private(result)


def test_an_interrupted_deletion_is_reported_by_its_opaque_ids(
    workspace_cli: CliHarness, custom: Served
):
    custom.provider.replies[deletion(MESSAGE.id)] = cancel_in_flight
    result = _run(workspace_cli, "delete", "--no-confirm")
    assert result.exit_code == 1, result.output
    stopped = json_output(result)
    # The one message was reached: interrupted, not stopped before others.
    assert "stopped" not in stopped
    assert stopped["interrupted"] is True
    assert stopped["result"]["failures"] == [
        {
            "kind": "message",
            "code": "interrupted",
            "uncertain": True,
            "channel_id": ROOM.id,
            "message_id": MESSAGE.id,
        }
    ]
    assert custom.opened == custom.closed == 1
    assert_private(result)


def test_the_factorys_own_refusal_is_a_configuration_error(
    workspace_cli: CliHarness, custom: Served
):
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials={"token": TOKEN, "api_key": COOKIE},
    )
    result = _run(workspace_cli, "delete", "--preview")
    assert result.exit_code == 2, result.output
    assert json_output(result) == {
        "version": 1,
        "error": {
            "code": "invalid_configuration",
            "message": "Custom provider requires an api_key string.",
        },
    }
    assert custom.opened == 0
    assert_private(result)
