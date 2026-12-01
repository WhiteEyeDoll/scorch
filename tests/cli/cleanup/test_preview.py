"""Previews: the default of every cleanup command, and how a run is selected."""

from datetime import date
from pathlib import Path

import pytest
from rich.text import Text

from scorch.cli.config import load_config, select_workspace
from scorch.cli.credentials import load_sign_in
from scorch.providers.models import Channel
from tests.support.cli_cleanup import (
    CONFIG_DIR,
    CONFIG_PATH,
    CREDENTIALS_PATH,
    CommandSubject,
    FactoryCall,
    RedactingCleanupProvider,
    Served,
    every_command,
    merge_workspace_settings,
    serve_as,
    update_yaml,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.providers import Resolution
from tests.support.reports import unwrapped
from tests.support.secrets import (
    COOKIE,
    OTHER_TOKEN,
    TOKEN,
    assert_private,
)


@pytest.fixture
def provider() -> RedactingCleanupProvider:
    """Alice's workspace, with a channel for each workspace and override below."""
    provider = workspace_provider(RedactingCleanupProvider)
    provider.channels += [
        Channel(id="C2", name="random"),
        Channel(id="C5", name="private-room"),
    ]
    return provider


def _move_configuration(directory: Path) -> None:
    directory.mkdir(parents=True)
    for path in (CONFIG_PATH, CREDENTIALS_PATH):
        (directory / path.name).write_bytes(path.read_bytes())
        path.unlink()
    (directory / CREDENTIALS_PATH.name).chmod(0o600)


@every_command
def test_preview_is_the_default_and_names_no_item(
    workspace_cli, served: Served, provider, command: CommandSubject
):
    items = command.stock_keys(provider, "K1", "K2")
    result = workspace_cli.run(command.name)
    assert result.exit_code == 0, result.output
    assert "Preview (no changes)" in result.stdout
    assert f"{FAKE}/work" in result.stdout
    assert "C1" in result.stdout
    assert "general" in result.stdout
    assert f"2 eligible {command.name}" in result.stdout
    assert all(command.key(item) not in result.output for item in items)
    assert provider.resolutions == [
        Resolution(include=("room/general", "C0123456789", "general"), exclude=())
    ]
    assert provider.changes == []
    assert served.calls == [
        FactoryCall(credentials={"token": TOKEN, "cookie": COOKIE}, timeout=30.0)
    ]
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
def test_an_empty_plan_is_a_valid_preview(workspace_cli, served, provider, command):
    command.stock(provider, [])
    result = workspace_cli.run(command.name, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["eligible"] == 0
    assert provider.changes == []


@every_command
def test_help_documents_the_change_flag_and_its_confirmation(workspace_cli, command):
    result = workspace_cli.invoke([command.name, "--help"])
    assert result.exit_code == 0, result.output
    plain = Text.from_ansi(result.stdout).plain
    assert {"--after", command.change_flag, "--no-confirm", command.cap_flag} <= set(
        plain.split()
    )
    assert "type DELETE" in unwrapped(plain)


# What each command's date limits apply to: a reaction is dated by its message.
DATED = {"messages": "messages", "files": "files", "reactions": "reactions on messages"}


@every_command
def test_date_help_names_what_the_limits_date(workspace_cli, command):
    result = workspace_cli.invoke([command.name, "--help"])
    plain = unwrapped(Text.from_ansi(result.stdout).plain)
    dated = DATED[command.name]
    assert f"Only {dated} older than this" in plain
    assert f"Only {dated} from before this UTC date" in plain
    assert f"Only {dated} from after this UTC date" in plain


def test_messages_help_says_delete_and_redact_exclude_each_other(workspace_cli):
    result = workspace_cli.invoke(["messages", "--help"])
    assert result.exit_code == 0, result.output
    plain = unwrapped(Text.from_ansi(result.stdout).plain)
    assert "cannot be combined with --redact" in plain.lower()


@pytest.mark.parametrize(
    ("flags", "action"),
    [
        (["--redact-on-failure"], "delete_or_redact"),
        (["--redact-on-failure", "--no-confirm"], "delete_or_redact"),
        (["--delete-on-failure"], "redact_or_delete"),
        (["--delete-on-failure", "--no-confirm"], "redact_or_delete"),
    ],
)
def test_a_fallback_flag_without_its_action_is_a_preview(
    *, workspace_cli, served, provider, flags, action
):
    result = workspace_cli.run("messages", *flags, output_format="json")
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == "preview"
    assert "result" not in data
    assert data["action"] == action
    assert provider.changes == []
    assert served.closed == 1
    assert_private(result)


def test_root_options_and_a_leap_day(workspace_cli, served, provider):
    merge_workspace_settings(credentials={"token": TOKEN})
    # A relative directory counts from the current one.
    _move_configuration(Path("custom"))
    result = workspace_cli.run(
        "--config-dir",
        "custom",
        "--timeout",
        "2.5",
        "messages",
        "--include",
        "random",
        "--before",
        "2024-02-29",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [Resolution(include=("random",), exclude=())]
    assert provider.listings[0].hints.before == date(2024, 2, 29)
    assert served.calls == [FactoryCall(credentials={"token": TOKEN}, timeout=2.5)]
    assert json_output(result)["end"] == "2024-02-29T00:00:00+00:00"


def test_an_explicit_workspace_uses_only_its_own_settings(
    workspace_cli, served, provider
):
    before = CONFIG_PATH.read_bytes()
    result = workspace_cli.run(
        "--provider", FAKE, "messages", workspace="personal", output_format="json"
    )
    assert result.exit_code == 0, result.output
    # The alias is the user's own label: JSON leaves it out. Its credentials
    # show which workspace ran.
    assert "workspace" not in json_output(result)
    # Its own credentials and channels; the request timeout is shared.
    assert served.calls == [
        FactoryCall(credentials={"token": OTHER_TOKEN}, timeout=30.0)
    ]
    assert provider.resolutions == [Resolution(include=("private-room",), exclude=())]
    assert CONFIG_PATH.read_bytes() == before
    assert_private(result)


def _drop_fake_workspaces() -> None:
    update_yaml(CONFIG_PATH, lambda data: data["providers"].pop(FAKE))


def test_a_provider_filter_disambiguates_a_shared_workspace_name(workspace_cli, served):
    custom = serve_as("custom", workspace_provider())
    custom.provider.channels.append(Channel(id="R1", name="room/α"))
    merge_workspace_settings(
        provider="custom",
        workspace="work",
        credentials={"api_key": TOKEN},
        include=["room/α"],
    )
    ambiguous = workspace_cli.run("messages", "--delete", "--no-confirm")
    assert ambiguous.exit_code == 2, ambiguous.output
    assert not custom.calls
    assert not served.opened

    selected = workspace_cli.invoke(
        ["--provider", "custom", "--output-format", "json", "messages"]
    )
    assert selected.exit_code == 0, selected.output
    assert json_output(selected)["provider"] == "custom"
    # The shared request timeout applies to every provider.
    assert custom.calls == [FactoryCall(credentials={"api_key": TOKEN}, timeout=30.0)]
    assert custom.provider.resolutions == [Resolution(include=("room/α",), exclude=())]

    _drop_fake_workspaces()
    automatic = workspace_cli.invoke(["--output-format", "json", "messages"])
    assert automatic.exit_code == 0, automatic.output
    assert json_output(automatic)["provider"] == "custom"
    assert len(custom.calls) == 2
    for result in (ambiguous, selected, automatic):
        assert_private(result)


def test_channel_and_timeout_overrides_are_not_saved(workspace_cli, served, provider):
    before = CONFIG_PATH.read_bytes()
    result = workspace_cli.run(
        "--timeout", "1.25", "messages", "--include", "random", "--include", "C1"
    )
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [Resolution(include=("random", "C1"), exclude=())]
    assert served.calls == [
        FactoryCall(credentials={"token": TOKEN, "cookie": COOKIE}, timeout=1.25)
    ]
    assert CONFIG_PATH.read_bytes() == before
    assert_private(result)


def test_an_include_override_supplies_a_scope_none_is_saved_for(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=[])
    result = workspace_cli.run("messages", "--include", "general")
    assert result.exit_code == 0, result.output
    assert provider.resolutions == [Resolution(include=("general",), exclude=())]
    assert load_config(CONFIG_PATH).providers[FAKE].workspaces["work"].include == ()


def test_the_default_configuration_directory_is_read_on_each_run(
    *, workspace_cli, served, tmp_path, monkeypatch
):
    alternate = tmp_path / "alternate"
    _move_configuration(alternate / "scorch")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(alternate))
    result = workspace_cli.run("messages")
    assert result.exit_code == 0, result.output
    assert len(served.calls) == 1


def test_the_configuration_loader_is_provider_neutral(workspace_cli):
    credentials = {"api_key": TOKEN, "account": "7"}
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials=credentials,
        include=[" #開発:room/α ", "#開発:room/α", "room with spaces"],
    )
    selected = select_workspace(load_config(CONFIG_PATH), "custom", "remote")
    sign_in = load_sign_in(CONFIG_DIR, selected)
    assert sign_in is not None
    assert sign_in.credentials == credentials
    assert selected.settings.include == ("#開発:room/α", "room with spaces")
