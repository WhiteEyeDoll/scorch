import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from scorch.application.config import (
    load_config,
)
from scorch.cli import main as cli_main
from scorch.cli.codes import EXIT_STATUS
from scorch.cli.failures import report_error
from tests.support.cli_harness import ConfigDirCli, Terminal, json_output
from tests.support.fake import FAKE, register_fake
from tests.support.providers import FakeProvider
from tests.support.registry import unreachable_factory
from tests.support.setup import replace_config_with_workspace, saved_files


@pytest.fixture
def unformatted_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: Terminal,
    isolated_registry: None,
) -> ConfigDirCli:
    # A prompt would cancel, as no run gives input; nothing may sign in.
    register_fake(unreachable_factory, provider_class=FakeProvider)
    # No default format: these tests exercise terminal detection itself.
    return ConfigDirCli(monkeypatch, config_dir=tmp_path, default_output_format=None)


def seed_fake_config(directory):
    """A fake workspace that includes general, with a 14-second timeout."""
    replace_config_with_workspace(directory, FAKE, include=("general",), timeout=14)


@pytest.mark.parametrize(
    ("stdin", "stdout"), [(True, True), (True, False), (False, True), (False, False)]
)
@pytest.mark.parametrize("mode", [None, "auto", "table", "json"])
def test_the_output_format_is_detected_only_when_not_chosen(
    *, unformatted_cli, terminal, stdin, stdout, mode
):
    terminal.stdin = stdin
    terminal.stdout = stdout
    seed_fake_config(unformatted_cli.config_dir)
    flags = [] if mode is None else [f"--output-format={mode}"]
    result = unformatted_cli.invoke([*flags, "config", "clear", "exclude"])
    assert result.exit_code == 0, result.output
    # Detection picks the table only when both streams are a terminal.
    if mode == "table" or (mode in (None, "auto") and stdin and stdout):
        assert result.stderr == ""
        assert "SCORCH · Workspace configured" in result.stdout
    else:
        assert json_output(result)["status"] == "configured"


@pytest.mark.parametrize("mode", [None, "auto", "json"])
def test_json_config_asks_nothing(*, unformatted_cli, terminal, mode):
    flags = [] if mode is None else ["--output-format", mode]
    if mode == "json":
        terminal.stdin = terminal.stdout = True
    seed_fake_config(unformatted_cli.config_dir)
    command = ["--workspace", "work", "config", "add", "include", "general"]
    result = unformatted_cli.invoke([*flags, *command])
    assert result.exit_code == 0, result.output
    document = json_output(result)
    assert (document["status"], document["next_step"]) == (
        "configured",
        "auth",
    )
    saved = load_config(unformatted_cli.config_file).providers[FAKE].workspaces
    assert "general" in saved["work"].include


@pytest.mark.parametrize(
    ("saved", "message"), [(False, "scorch auth login"), (True, "config add include")]
)
def test_json_config_missing_flags_fails_without_prompting(
    unformatted_cli, saved, message
):
    if saved:
        # As auth login leaves a new workspace: with no channels.
        replace_config_with_workspace(unformatted_cli.config_dir, FAKE)
    before = saved_files(unformatted_cli.config_dir)
    result = unformatted_cli.invoke(["config"])
    assert result.exit_code == 2
    payload = json_output(result)
    assert payload["error"]["code"] == "invalid_configuration"
    assert message in payload["error"]["message"]
    assert saved_files(unformatted_cli.config_dir) == before


@pytest.mark.parametrize("mode", [None, "auto", "json"])
def test_json_auth_never_enters_browser_or_prompts(unformatted_cli, terminal, mode):
    flags = [] if mode is None else ["--output-format", mode]
    if mode == "json":
        terminal.stdin = terminal.stdout = True
    result = unformatted_cli.invoke([*flags, "auth", "login"])
    assert result.exit_code == 2
    payload = json_output(result)
    assert payload["error"]["code"] == "interactive_auth_required"
    assert "auth check" in payload["error"]["message"]
    assert not unformatted_cli.config_file.exists()


def test_an_invalid_output_format_is_a_json_usage_error_without_its_value(
    unformatted_cli,
):
    # The value cannot choose the format, so detection does: no terminal, JSON.
    # Other usage errors are in tests/cli/test_usage_privacy.py.
    result = unformatted_cli.invoke(
        ["--output-format", "private-credential", "auth", "check"]
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "usage_error"
    assert "private-credential" not in result.output
    assert "Traceback" not in result.output
    assert not unformatted_cli.config_file.exists()


@pytest.mark.parametrize(
    "args",
    [
        ["--invalid", "--output-format", "json", "auth", "login"],
        ["--invalid", "private-credential", "--output-format=json", "messages"],
        ["--timeout", "private-credential", "--output-format", "json", "auth", "login"],
        ["--output-format=json", "--timeout", "private-credential", "auth", "login"],
        [
            "--workspace",
            "--output-format=table",
            "--output-format",
            "json",
            "auth",
            "check",
            "--unknown",
        ],
    ],
)
def test_explicit_json_usage_errors_work_on_a_terminal_and_before_callback(
    unformatted_cli, terminal, args
):
    terminal.stdin = terminal.stdout = True
    result = unformatted_cli.invoke(args)
    assert result.exit_code == 2
    assert json_output(result)["error"]["code"] == "usage_error"
    assert "private-credential" not in result.output


@pytest.mark.parametrize("args", [["--help"], ["config", "--help"], ["auth", "--help"]])
def test_help_stays_human_readable_in_json_mode(unformatted_cli, args):
    result = unformatted_cli.invoke(["--output-format", "json", *args])
    assert result.exit_code == 0, result.output
    assert "Usage:" in result.stdout
    assert result.stderr == ""
    # Help reads no configuration; the fixture's factory fails any build.
    assert not unformatted_cli.config_file.exists()


def test_no_arguments_still_shows_human_help():
    # Literally no arguments, so not even the fixture's --config-dir.
    result = CliRunner().invoke(cli_main.app, [])
    # The same help as --help: asking what Scorch does is not an error.
    assert result.exit_code == 0, result.output
    assert result.stdout == CliRunner().invoke(cli_main.app, ["--help"]).stdout
    assert "Commands" in result.stdout


def test_help_leaves_out_the_tab_completion_options_it_still_takes():
    shown = CliRunner().invoke(cli_main.app, ["--help"])
    assert shown.exit_code == 0, shown.output
    assert "--theme" in shown.stdout
    assert "completion" not in shown.stdout
    # Still an option, not an unknown one: it answers before any command.
    result = CliRunner().invoke(
        cli_main.app,
        ["--show-completion"],
        env={"_TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION": "1"},
    )
    assert "Unknown option" not in result.output


@pytest.mark.parametrize("command", [["config"], ["auth", "check"]])
def test_json_setup_validation_errors_never_echo_raw_values(unformatted_cli, command):
    unformatted_cli.config_file.write_text(
        "version: 1\ntimeout: private-credential\n"
        "providers: {fake: {workspaces: {work: {include: [general]}}}}\n",
        encoding="utf-8",
    )
    result = unformatted_cli.invoke(command)
    assert result.exit_code == 2
    assert json_output(result)["error"]["code"] == "invalid_configuration"
    assert "private-credential" not in result.output


@pytest.mark.parametrize("mode", ["table", "json"])
def test_report_error_streams_exit_code_and_terminal_sanitization(capsys, mode):
    message = "[bold]Failure[/bold]\x1b[2J\r\u202e"
    with pytest.raises(typer.Exit) as caught:
        report_error(mode, "service_failed", message, provider_code="request_failed")
    assert caught.value.exit_code == EXIT_STATUS["service_failed"]
    captured = capsys.readouterr()
    if mode == "json":
        assert captured.err == ""
        assert json.loads(captured.out) == {
            "version": 1,
            "error": {
                "code": "service_failed",
                "message": message,
                "provider_code": "request_failed",
            },
        }
    else:
        assert captured.out == ""
        assert "[bold]Failure[/bold]" in captured.err
        assert "\\x1b[2J\\r\\u202e" in captured.err
        assert "\x1b" not in captured.err
        assert "\r" not in captured.err
        assert "\u202e" not in captured.err


def test_a_table_on_an_ascii_stream_replaces_what_it_cannot_encode(
    tmp_path, isolated_registry
):
    register_fake(unreachable_factory, provider_class=FakeProvider)
    replace_config_with_workspace(tmp_path, FAKE, "w")
    result = CliRunner(charset="ascii").invoke(
        cli_main.app,
        [
            *("--config-dir", str(tmp_path), "--workspace", "w"),
            *("--output-format", "table", "config"),
            *("add", "include", "café"),
        ],
    )
    assert result.exit_code == 0, result.exception
    # The wordmark's flame and the name's accent cannot be encoded.
    assert "? SCORCH" in result.stdout
    assert "caf?" in result.stdout  # codespell:ignore caf
    saved = load_config(tmp_path / "config.yaml").providers[FAKE].workspaces["w"]
    assert saved.include == ("café",)
