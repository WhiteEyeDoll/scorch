"""Where a cleanup command's output goes, and what a person or a script reads.

The plan and the prompt go to stderr, before any change; the result alone
goes to stdout, once. JSON mode prints one document and nothing else. The
exact layouts are in test_snapshots.
"""

import errno
import io
from pathlib import Path

import pytest
import typer
from rich.text import Text

from scorch.cli import console
from scorch.cli.failures import report_error
from scorch.cli.main import app
from scorch.errors import ProviderError
from scorch.providers.models import Channel
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    CREATED_AT,
    CommandSubject,
    Served,
    apply_change,
    every_command,
    merge_workspace_settings,
)
from tests.support.cli_harness import Terminal, json_output
from tests.support.fake import FAKE
from tests.support.process import run_python
from tests.support.providers import deletion
from tests.support.secrets import (
    MESSAGE_TEXT,
    assert_private,
)

MESSAGE_IDS = ("opaque:1/α", "opaque:2/α")
POLICY = "Delete messages only; no redaction fallback"


@pytest.mark.parametrize(
    ("stdin", "stdout"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_auto_mode_selects_tables_for_a_terminal_and_quiet_json_otherwise(
    *, workspace_cli, served: Served, provider, terminal: Terminal, stdin, stdout
):
    terminal.stdin = stdin
    terminal.stdout = stdout
    result = workspace_cli.run("messages", "delete", "--preview", output_format="auto")
    assert result.exit_code == 0, result.output
    if stdin and stdout:
        assert "Preview (no changes)" in result.stdout
        assert "Discovering" in result.stderr
    else:
        assert json_output(result)["mode"] == "preview"
    assert provider.changes == []


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["messages", "delete", "--preview", "--help"],
        ["--workspace", "work", "messages", "--help"],
    ],
)
def test_help_reads_no_files(workspace_cli, served: Served, args):
    CONFIG_PATH.unlink()
    result = workspace_cli.invoke(args)
    assert result.exit_code == 0, result.output
    assert served.calls == []
    assert served.opened == 0


def test_a_preview_reports_the_conversation_type_of_each_channel(
    workspace_cli, served: Served, provider
):
    provider.channels = [
        Channel(id="C1", name="general", kind="public"),
        Channel(id="D2", name="dm:U9", kind="direct"),
    ]
    provider.messages.append(
        provider.messages[0].model_copy(update={"id": "D", "channel_id": "D2"})
    )
    merge_workspace_settings(include=["general", "dm:U9"])
    result = workspace_cli.run("messages", "delete", "--preview", output_format="json")
    channels = json_output(result)["channels"]
    assert [(entry["id"], entry["kind"]) for entry in channels] == [
        ("C1", "public"),
        ("D2", "direct"),
    ]
    assert [entry["count"] for entry in channels] == [2, 1]
    assert_private(result)


@pytest.mark.parametrize("width", [45, 80])
def test_the_consent_escapes_formatting_controls_without_changing_the_identity(
    *, terminal: Terminal, workspace_cli, served: Served, provider, width
):
    name = "Remote\u202eabc\u202c\ud800"
    provider.identity = provider.identity.model_copy(update={"workspace": name})
    terminal.stdin = True
    result = workspace_cli.run("messages", "delete", input="", terminal_width=width)
    assert result.exit_code == 1, result.output
    before_prompt = result.stderr.split("Type DELETE", 1)[0]
    compact_scope = "".join(before_prompt.replace("│", "").split())
    assert r"Remote\u202eabc\u202c\ud800" in compact_scope
    assert "2eligiblemessages" in compact_scope
    for control in ("\u202e", "\u202c", "\ud800"):
        assert control not in result.stderr
    assert provider.identity.workspace == name
    assert provider.changes == []
    assert served.opened == served.closed == 1


@pytest.mark.parametrize("flag", ["--verbose", "-v"])
def test_a_verbose_json_preview_lists_the_messages_by_id(
    *, workspace_cli, served: Served, provider, flag
):
    result = workspace_cli.run(
        "messages", "delete", "--preview", flag, output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["messages"] == [
        {
            "channel_id": "C1",
            "message_id": message_id,
            "created_at": CREATED_AT.isoformat(),
        }
        for message_id in MESSAGE_IDS
    ]
    assert MESSAGE_TEXT not in result.output
    assert provider.changes == []
    assert_private(result, verbose=True)


@pytest.mark.parametrize("answer", ["DELETE\n", "no\n"])
def test_a_verbose_consent_lists_the_messages_once_before_the_prompt(
    *, terminal: Terminal, workspace_cli, served: Served, provider, answer
):
    terminal.stdin = True
    result = workspace_cli.run(
        "messages", "delete", "--verbose", input=answer, terminal_width=240
    )
    accepted = answer == "DELETE\n"
    assert result.exit_code == (0 if accepted else 1), result.output
    consent, _, after = result.stderr.partition("Type DELETE")
    for once in (f"{FAKE}/work", "2 eligible messages", "Action", POLICY):
        assert consent.count(once) == 1
    assert consent.count(MESSAGE_TEXT) == 2
    assert MESSAGE_TEXT not in after
    assert all(message_id not in result.stderr for message_id in MESSAGE_IDS)
    assert provider.changes == (
        [deletion(message_id) for message_id in MESSAGE_IDS] if accepted else []
    )
    if accepted:
        assert result.stdout.count("✓ Finished") == 1
    else:
        assert result.stdout == ""
    assert_private(result, verbose=True)


def test_a_json_apply_prints_the_result_without_the_messages(
    workspace_cli, served: Served, provider
):
    result = workspace_cli.run(
        "messages", "delete", "--no-confirm", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert "messages" not in data
    assert data["result"]["deleted"] == 2
    assert all(message_id not in result.output for message_id in MESSAGE_IDS)


@pytest.mark.parametrize("skip_confirmation", [False, True])
@pytest.mark.parametrize("stopped", [False, True])
def test_the_stages_have_one_blank_line_between_them(
    *,
    terminal: Terminal,
    workspace_cli,
    served: Served,
    provider,
    skip_confirmation,
    stopped,
):
    terminal.stdin = True
    if stopped:
        provider.replies[deletion(MESSAGE_IDS[0])] = ProviderError(
            "request_failed", outcome="uncertain"
        )
    confirm = ["--no-confirm"] if skip_confirmation else []
    result = workspace_cli.run(
        "messages", "delete", *confirm, input="DELETE\n", terminal_width=240
    )
    assert result.exit_code == (1 if stopped else 0), result.output
    if not skip_confirmation:
        before = result.stderr[: result.stderr.index("Type DELETE")]
        assert before.endswith("\n\n")
        assert not before.endswith("\n\n\n")
    lines = result.stdout.splitlines()
    # One blank line, then the result panel, its first row blank padding.
    assert lines[0] == ""
    assert lines[1].startswith("╭─ ")
    assert lines[2].strip("│ ") == ""
    assert lines[3].strip("│ ").startswith(("Deleted ", "Failed "))


def test_pretty_exceptions_never_show_locals():
    assert app.pretty_exceptions_enable is False
    assert app.pretty_exceptions_show_locals is False


@pytest.mark.parametrize(
    "github_actions", [False, True], ids=["local", "github-actions"]
)
def test_the_module_entry_point_prints_help(github_actions):
    result = run_python(
        "-m",
        "scorch",
        "--help",
        environment={"GITHUB_ACTIONS": "true" if github_actions else None},
    )
    assert result.returncode == 0, result.stderr
    plain_help = Text.from_ansi(result.stdout).plain
    assert "messages" in plain_help
    assert "--workspace" in plain_help


def _unprintable(*args: object, **kwargs: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (OSError(errno.ENOSPC, "No space left on device"), "output_failed"),
        (RuntimeError("a defect"), "output_failed"),
        (KeyboardInterrupt(), "cancelled"),
    ],
    ids=["stream", "defect", "interrupt"],
)
@pytest.mark.parametrize("outcome", ["refused", "uncertain"])
def test_a_report_that_cannot_be_printed_leaves_its_counts_on_stderr(
    *,
    workspace_cli,
    served: Served,
    provider,
    command: CommandSubject,
    output_format,
    failure: BaseException,
    code: str,
    outcome,
):
    items = command.stock_keys(provider, "K1", "K2", "K3")
    provider.replies[command.change_of(items[2])] = ProviderError(
        "denied", outcome=outcome
    )

    def unprintable(*args: object, **kwargs: object) -> None:
        raise failure

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("scorch.cli.commands.cleanup.flow.emit", unprintable)
        result = apply_change(workspace_cli, command, output_format=output_format)
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    # The counts are exact, not "unknown": only printing them failed.
    assert f"({code}); the outcomes were recorded" in result.stderr
    assert f"{command.done_label} 2" in result.stderr
    assert "Failed 1" in result.stderr
    # Only a failure that may have changed its item says so.
    assert ("1 failed request has an unknown outcome" in result.stderr) == (
        outcome == "uncertain"
    )
    assert ("unknown" in result.stderr) == (outcome == "uncertain")


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_an_error_that_cannot_be_printed_still_exits_with_its_status(
    capsys, output_format
):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("scorch.cli.failures.emit_json", _unprintable)
        patch.setattr(
            "scorch.cli.console.error_console.print", _unprintable, raising=True
        )
        with pytest.raises(typer.Exit) as caught:
            report_error(output_format, "invalid_dates", "No dates.")
    assert caught.value.exit_code == 2


# Runs the CLI with the given descriptors pointed at a device that is always
# full, as a disk can be, so every write to them fails.
_ON_A_FULL_DEVICE = """
import os, sys
full = os.open("/dev/full", os.O_WRONLY)
for descriptor in map(int, sys.argv[1].split(",")):
    os.dup2(full, descriptor)
from scorch.cli.main import app
sys.argv = ["scorch", "--output-format", "json", "messages", "delete", "--preview"]
app()
"""


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize("streams", ["1", "1,2"], ids=["stdout", "both"])
def test_an_error_on_a_full_device_exits_with_its_own_status(streams: str):
    # Python's final flush would fail on what is left in the buffer, and
    # end the process with status 120.
    result = run_python("-c", _ON_A_FULL_DEVICE, streams)
    assert result.returncode == 2, result.stderr
    assert "Exception ignored" not in result.stderr


class _ClosedPipe(io.StringIO):
    def write(self, text: str) -> int:
        raise BrokenPipeError

    def flush(self) -> None:
        raise BrokenPipeError


def test_a_closed_pipe_is_an_os_error_not_a_silent_exit():
    # Rich's default exits at once; the counts must still get their chance.
    closed = type(console.console)(file=_ClosedPipe())
    with pytest.raises(BrokenPipeError):
        closed.print("report")
