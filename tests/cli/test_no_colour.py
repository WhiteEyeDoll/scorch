import os
from contextlib import nullcontext
from pathlib import Path

import pytest
import typer.rich_utils
from rich.console import Console
from rich.style import Style
from rich.text import Text

from scorch.cli import console as console_module
from scorch.cli.theme import DARK, LIGHT, NEUTRAL
from tests.support.ansi import colour_styles
from tests.support.cli_cleanup import (
    CleanupProvider,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import (
    ConfigDirCli,
    forbid_provider_requests,
    json_output,
    use_consoles,
)
from tests.support.fake import FAKE, register_fake
from tests.support.providers import FakeProvider
from tests.support.registry import unreachable_factory
from tests.support.reports import assert_role
from tests.support.secrets import (
    TOKEN,
)
from tests.support.setup import (
    replace_config_with_workspace,
    write_credentials,
)
from tests.support.snapshots import steady_duration

PRIVATE_ARGUMENT = "synthetic_private_colour_argument"


@pytest.fixture
def forced_consoles(monkeypatch: pytest.MonkeyPatch) -> tuple[Console, Console]:

    # Typer's help console is forced explicitly rather than through FORCE_COLOR
    # alone, which Typer reads only once at its first import.
    monkeypatch.setattr(typer.rich_utils, "FORCE_TERMINAL", True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "140")
    output = Console(
        width=140,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        markup=False,
        highlight=False,
    )
    errors = Console(
        stderr=True,
        width=140,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        markup=False,
        highlight=False,
        # Usage reports use unstyled Text; make suppression observable there too.
        style="bold magenta on blue",
    )
    use_consoles(monkeypatch, output=output, errors=errors)
    return output, errors


def assert_suppressed(consoles: tuple[Console, Console]) -> None:
    assert os.environ["NO_COLOR"] == "1"
    for console in consoles:
        assert console.no_color is True
        with console.capture() as captured:
            console.print(Text("Styled output", style="bold red on blue"))
        text = Text.from_ansi(captured.get())
        assert text.plain == "Styled output\n"
        assert not colour_styles(captured.get())
        assert any(
            isinstance(span.style, Style) and span.style.bold for span in text.spans
        )


@pytest.mark.parametrize("previous_env", [None, "", "externally-set"])
@pytest.mark.parametrize("previous_flags", [(False, True), (True, False)])
@pytest.mark.parametrize("raises", [False, True], ids=["normal", "error"])
def test_without_colour_restores_environment_and_each_existing_console(
    *, forced_consoles, monkeypatch, previous_env, previous_flags, raises
):
    if previous_env is not None:
        monkeypatch.setenv("NO_COLOR", previous_env)
    for console, previous in zip(forced_consoles, previous_flags, strict=True):
        console.no_color = previous

    expected = (
        pytest.raises(RuntimeError, match="synthetic failure")
        if raises
        else nullcontext()
    )
    with expected, console_module.without_colour(disabled=True):
        assert_suppressed(forced_consoles)
        if raises:
            raise RuntimeError("synthetic failure")

    assert os.environ.get("NO_COLOR") == previous_env
    assert tuple(console.no_color for console in forced_consoles) == previous_flags


@pytest.mark.parametrize("previous_env", [None, ""])
def test_without_colour_false_without_nonempty_no_color_is_a_noop(
    forced_consoles, monkeypatch, previous_env
):
    if previous_env is not None:
        monkeypatch.setenv("NO_COLOR", previous_env)
    forced_consoles[1].no_color = True
    with console_module.without_colour(disabled=False):
        assert os.environ.get("NO_COLOR") == previous_env
        assert tuple(console.no_color for console in forced_consoles) == (False, True)
        with forced_consoles[0].capture() as captured:
            forced_consoles[0].print(Text("Still colourful", style="bold red on blue"))
        assert colour_styles(captured.get())
    assert os.environ.get("NO_COLOR") == previous_env
    assert tuple(console.no_color for console in forced_consoles) == (False, True)


@pytest.mark.parametrize(
    ("outer", "inner"), [(True, True), (True, False), (False, True)]
)
@pytest.mark.parametrize("raises", [False, True], ids=["normal", "error"])
def test_nested_without_colour_restores_the_enclosing_scope(
    *, forced_consoles, outer, inner, raises
):
    with console_module.without_colour(disabled=outer):
        expected = (
            pytest.raises(RuntimeError, match="nested failure")
            if raises
            else nullcontext()
        )
        with expected, console_module.without_colour(disabled=inner):
            assert_suppressed(forced_consoles)
            if raises:
                raise RuntimeError("nested failure")
        assert os.environ.get("NO_COLOR") == ("1" if outer else None)
        assert all(console.no_color is outer for console in forced_consoles)
    assert "NO_COLOR" not in os.environ
    assert all(console.no_color is False for console in forced_consoles)


@pytest.fixture
def colour_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, forced_consoles, isolated_registry
) -> ConfigDirCli:
    forbid_provider_requests(monkeypatch, "Colour tests must not make requests")
    register_fake(unreachable_factory, provider_class=FakeProvider)
    return ConfigDirCli(monkeypatch, config_dir=tmp_path, color=True)


@pytest.fixture
def preview_provider(colour_cli: ConfigDirCli) -> CleanupProvider:
    """A signed-in fake workspace whose preview shows general."""
    provider = workspace_provider()
    serve(provider)
    replace_config_with_workspace(colour_cli.config_dir, FAKE, include=("general",))
    write_credentials(
        colour_cli.config_dir, {"token": TOKEN}, provider=FAKE, workspace="work"
    )
    return provider


def plain(stream: str) -> str:
    """What a stream says, without its styles or the run's duration."""
    return steady_duration(Text.from_ansi(stream).plain)


@pytest.mark.parametrize(
    "args",
    [
        ["--no-colour", "--help"],
        ["--help", "--no-colour"],
        ["--no-colour", "messages", "--help"],
        ["--no-colour", "config", "--help"],
        ["--no-colour", "auth", "--help"],
        ["--no-colour", "--provider", FAKE, "messages", "--help"],
        ["--no-colour", "--provider", FAKE, "config", "--help"],
    ],
    ids=[
        "root-flag-first",
        "root-help-first",
        "messages",
        "config",
        "auth",
        "provider-messages",
        "provider-config",
    ],
)
def test_no_colour_covers_eager_help_and_does_not_taint_the_next_invocation(
    colour_cli, forced_consoles, args
):
    result = colour_cli.invoke(args)
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "Usage:" in Text.from_ansi(result.stdout).plain
    assert not colour_styles(result.stdout)
    assert "NO_COLOR" not in os.environ
    assert all(console.no_color is False for console in forced_consoles)

    control = colour_cli.invoke([arg for arg in args if arg != "--no-colour"])
    assert control.exit_code == 0, control.output
    assert control.stderr == ""
    assert colour_styles(control.stdout)
    assert Text.from_ansi(control.stdout).plain == Text.from_ansi(result.stdout).plain


@pytest.mark.parametrize(
    "args",
    [
        [
            "--no-colour",
            "--timeout",
            PRIVATE_ARGUMENT,
            "messages",
            "delete",
            "--preview",
        ],
        [
            "--timeout",
            PRIVATE_ARGUMENT,
            "--no-colour",
            "messages",
            "delete",
            "--preview",
        ],
        [f"--{PRIVATE_ARGUMENT}", "--no-colour"],
        ["--no-colour", PRIVATE_ARGUMENT],
        [
            "--no-colour",
            "messages",
            "delete",
            "--preview",
            "--before",
            PRIVATE_ARGUMENT,
        ],
        ["--no-colour", "messages", "delete", "--preview", f"--{PRIVATE_ARGUMENT}"],
        ["--no-colour", "config", "set", "timeout", PRIVATE_ARGUMENT],
    ],
    ids=[
        "root-value-flag-first",
        "root-value-flag-last",
        "unknown-root-option",
        "unknown-command",
        "command-date",
        "unknown-command-option",
        "command-timeout",
    ],
)
def test_no_colour_covers_sanitized_root_and_command_usage_errors(
    colour_cli, forced_consoles, args
):
    result = colour_cli.invoke(args)
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert result.stderr
    assert PRIVATE_ARGUMENT not in result.output
    assert "Traceback" not in result.output
    assert not colour_styles(result.stderr)
    assert "NO_COLOR" not in os.environ
    assert all(console.no_color is False for console in forced_consoles)

    control = colour_cli.invoke([arg for arg in args if arg != "--no-colour"])
    assert control.exit_code == 2, control.output
    assert control.stdout == ""
    assert colour_styles(control.stderr)
    assert Text.from_ansi(control.stderr).plain == Text.from_ansi(result.stderr).plain


def test_no_colour_preserves_human_preview_and_restores_colours_for_the_next_run(
    colour_cli, preview_provider, forced_consoles
):
    control = colour_cli.invoke(["messages", "delete", "--preview"])
    result = colour_cli.invoke(["--no-colour", "messages", "delete", "--preview"])
    following = colour_cli.invoke(["messages", "delete", "--preview"])
    for invocation in (control, result, following):
        assert invocation.exit_code == 0, invocation.output
        shown = plain(invocation.stdout)
        assert "Preview (no changes)" in shown
        assert "general" in shown
        assert "2 eligible messages" in shown
    for stream in ("stdout", "stderr"):
        suppressed = getattr(result, stream)
        assert not colour_styles(suppressed)
        for invocation in (control, following):
            colourful = getattr(invocation, stream)
            assert colour_styles(colourful)
            # The change command after the preview repeats the arguments as
            # typed, --no-colour included.
            typed = plain(suppressed).replace(" --no-colour", "")
            assert plain(colourful) == typed
    assert preview_provider.changes == []
    assert "NO_COLOR" not in os.environ
    assert all(console.no_color is False for console in forced_consoles)


def test_no_colour_does_not_change_the_json_preview(colour_cli, preview_provider):

    control = colour_cli.invoke(
        ["--output-format", "json", "messages", "delete", "--preview"]
    )
    result = colour_cli.invoke(
        ["--no-colour", "--output-format", "json", "messages", "delete", "--preview"]
    )
    documents = [json_output(invocation) for invocation in (control, result)]
    assert control.exit_code == result.exit_code == 0, result.output
    assert documents[0]["mode"] == "preview"
    assert documents[0]["provider"] == preview_provider.name
    assert "result" not in documents[0]
    # Equal but for the run's duration.
    assert steady_duration(result.stdout) == steady_duration(control.stdout)
    assert not colour_styles(result.stdout)
    assert preview_provider.changes == []


@pytest.mark.parametrize("flags", [[], ["--no-colour"]], ids=["environment", "both"])
@pytest.mark.parametrize(
    "args", [["--help"], ["messages", "delete", "--preview"]], ids=["help", "human"]
)
def test_cli_retains_existing_external_no_color(
    *, colour_cli, preview_provider, forced_consoles, monkeypatch, flags, args
):
    monkeypatch.setenv("NO_COLOR", "externally-set")
    result = colour_cli.invoke([*flags, *args])
    assert result.exit_code == 0, result.output
    assert result.stdout
    assert not colour_styles(result.stdout)
    assert not colour_styles(result.stderr)
    assert os.environ["NO_COLOR"] == "externally-set"
    assert all(console.no_color is False for console in forced_consoles)


@pytest.mark.parametrize(
    ("args", "suppressed"),
    [
        (["--no-color", "--help"], True),
        (["--no-colour", "--colour", "--help"], False),
        (["--no-color", "--color", "--help"], False),
        (["--colour", "--no-colour", "--help"], True),
        (["--no-colour", "messages", "--help"], True),
        (["--colour", "messages", "--help"], False),
    ],
    ids=["alias", "cancel", "cancel-alias", "last-wins", "command", "positive"],
)
def test_colour_flag_pairs_and_aliases_apply_last_one_wins(
    colour_cli, args, suppressed
):
    result = colour_cli.invoke(args)
    assert result.exit_code == 0, result.output
    assert "Usage:" in Text.from_ansi(result.stdout).plain
    assert bool(colour_styles(result.stdout)) is not suppressed
    assert "NO_COLOR" not in os.environ


# The palette: --theme, then SCORCH_THEME, then config.yaml's theme, then auto.


@pytest.mark.parametrize(
    ("flag", "variable", "saved", "colorfgbg", "chosen"),
    [
        (None, None, None, None, NEUTRAL),
        (None, None, None, "0;15", LIGHT),
        (None, None, "dark", "0;15", DARK),
        (None, "light", "dark", None, LIGHT),
        ("dark", "light", "light", "0;15", DARK),
        ("auto", "light", "light", "15;0", DARK),
    ],
    ids=["neutral", "colorfgbg", "config", "variable", "flag", "flag-auto"],
)
def test_the_palette_follows_the_flag_then_the_variable_then_the_configuration(
    *, colour_cli, monkeypatch, flag, variable, saved, colorfgbg, chosen
):
    replace_config_with_workspace(
        colour_cli.config_dir, FAKE, include=("general",), theme=saved
    )
    for name, value in (("SCORCH_THEME", variable), ("COLORFGBG", colorfgbg)):
        if value is not None:
            monkeypatch.setenv(name, value)
    flags = [] if flag is None else ["--theme", flag]
    result = colour_cli.invoke([*flags, "config", "show"])
    assert result.exit_code == 0, result.output
    shown = Text.from_ansi(result.stdout)
    assert_role(shown, "╭", chosen.border)
    assert_role(shown, "Configuration", chosen.label)


def test_no_color_wins_over_a_chosen_palette(colour_cli, monkeypatch):
    replace_config_with_workspace(
        colour_cli.config_dir, FAKE, include=("general",), theme="light"
    )
    monkeypatch.setenv("NO_COLOR", "1")
    result = colour_cli.invoke(["--theme", "dark", "config", "show"])
    assert result.exit_code == 0, result.output
    assert not colour_styles(result.stdout)


def test_help_never_reads_the_configured_palette(colour_cli):
    # An unreadable configuration cannot stop help, and its theme is not used.
    colour_cli.config_file.write_text("theme: light\nversion: 2\n")
    result = colour_cli.invoke(
        ["--provider", FAKE, "messages", "delete", "--preview", "--help"]
    )
    assert result.exit_code == 0, result.output
    colours = {style.color for style in colour_styles(result.stdout)}
    assert Style.parse(LIGHT.border).color not in colours
