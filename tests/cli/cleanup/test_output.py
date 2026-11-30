"""Where a cleanup command's output goes, and what a person or a script reads.

The plan and the prompt go to stderr, before any change; the result alone
goes to stdout, once. JSON mode prints one document and nothing else. The
exact layouts are in test_snapshots.
"""

import pytest
from rich.text import Text

from scorch.cli.main import app
from scorch.errors import ProviderError
from scorch.providers.models import Channel
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    CREATED_AT,
    Served,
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
    result = workspace_cli.run("messages", output_format="auto")
    assert result.exit_code == 0, result.output
    if stdin and stdout:
        assert "Preview (no changes)" in result.stdout
        assert "Discovering" in result.stderr
    else:
        assert json_output(result)["mode"] == "preview"
    assert provider.changes == []


@pytest.mark.parametrize(
    "args",
    [["--help"], ["messages", "--help"], ["--provider", FAKE, "messages", "--help"]],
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
    result = workspace_cli.run("messages", output_format="json")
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
    result = workspace_cli.run("messages", "--delete", input="", terminal_width=width)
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
    result = workspace_cli.run("messages", flag, output_format="json")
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
        "messages", "--verbose", "--delete", input=answer, terminal_width=240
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
        assert result.stdout.count("Cleanup result") == 1
    else:
        assert result.stdout == ""
    assert_private(result, verbose=True)


def test_a_json_apply_prints_the_result_without_the_messages(
    workspace_cli, served: Served, provider
):
    result = workspace_cli.run(
        "messages", "--delete", "--no-confirm", output_format="json"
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
        "messages", "--delete", *confirm, input="DELETE\n", terminal_width=240
    )
    assert result.exit_code == (1 if stopped else 0), result.output
    if not skip_confirmation:
        before = result.stderr[: result.stderr.index("Type DELETE")]
        assert before.endswith("\n\n")
        assert not before.endswith("\n\n\n")
    lines = result.stdout.splitlines()
    assert lines[0] == lines[2] == ""
    assert lines[3].startswith("Deleted ")
    assert lines[4].startswith("Processed ")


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
    assert "--provider" in plain_help
