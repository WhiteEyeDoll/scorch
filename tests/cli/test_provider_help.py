import re
import shlex
from io import StringIO
from pathlib import Path

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner, Result

from scorch.cli.config import load_config
from scorch.cli.invocation import CliOptions
from scorch.cli.provider_help import (
    ProviderHelpCommand,
    render_selector_help,
    render_selector_hint,
)
from scorch.cli.subjects import subject_named
from scorch.providers import registry
from scorch.providers.registration import Registration
from scorch.providers.selector_help import SelectorExample, SelectorHelp, SelectorSet
from tests.support.ansi import colour_styles
from tests.support.cli_harness import (
    ConfigDirCli,
    assert_error,
    json_output,
    use_consoles,
)
from tests.support.fake import FAKE, SELECTOR_HELP, register_fake
from tests.support.registry import (
    PROTECTED_EXAMPLE,
    replace_factory,
    reregister,
    unreachable_factory,
)
from tests.support.reports import unwrapped
from tests.support.setup import SETUP_REPORT

EXAMPLE_HELP = SelectorHelp(
    display_name="Example [literal]",
    literals="Opaque references such as !room/one.",
    patterns="Provider-defined '?' wildcard, unlike the fake's '*'.",
    sets=(
        SelectorSet(selector="rooms:team", description="The provider's team rooms."),
    ),
    platform_limits=("[red]This is literal text, not terminal markup.[/red]",),
    examples=(PROTECTED_EXAMPLE,),
)


# How the fake's help is headed.
FAKE_SELECTORS = f"{SELECTOR_HELP.display_name} channel selectors"


def _add_example_help() -> None:
    """Re-register the ``served`` fixture's provider with selector help."""
    reregister(
        FAKE,
        registry.registration_of(FAKE).model_copy(
            update={"selector_help": EXAMPLE_HELP}
        ),
    )


@pytest.fixture
def offline_help(tmp_path, monkeypatch, isolated_registry):
    monkeypatch.setenv("COLUMNS", "160")
    # No provider can be built, and the configuration directory never exists:
    # help reads, prompts for, and signs in to nothing.
    for name in registry.provider_names():
        replace_factory(name, unreachable_factory)
    register_fake(unreachable_factory)
    registry.register_provider(
        Registration(
            name="example_help", factory=unreachable_factory, selector_help=EXAMPLE_HELP
        )
    )
    registry.register_provider(
        Registration(name="without_help", factory=unreachable_factory)
    )
    config_dir = tmp_path / "private-config"

    def reads_and_creates_nothing(result: Result) -> None:
        # Help reads and creates nothing, so the directory never appears.
        assert not config_dir.exists()
        assert str(config_dir) not in result.output

    return ConfigDirCli(
        monkeypatch,
        config_dir=config_dir,
        global_args=("--no-colour",),
        default_output_format=None,
        checks=(reads_and_creates_nothing,),
    )


@pytest.mark.parametrize(
    "command",
    [
        "messages redact",
        "messages delete",
        "files delete",
        "reactions remove",
        "config add",
        "config remove",
    ],
)
@pytest.mark.parametrize("workspace", [[], ["--workspace", "private-local-alias"]])
def test_unselected_provider_help_stays_generic_and_never_infers_from_config(
    offline_help, command, workspace
):
    result = offline_help.invoke([*workspace, *command.split(), "--help"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "Usage:" in result.stdout
    assert "channel selector syntax" in result.stdout
    # Not even an option's metavar names a provider's syntax.
    for name in registry.provider_names():
        details = registry.registration_of(name).selector_help
        if details is not None:
            assert f"{details.display_name} channel selectors" not in result.stdout
            assert all(entry.selector not in result.stdout for entry in details.sets)
    assert "REFERENCE" in result.stdout
    assert "private-local-alias" not in result.stdout
    # The hint names a registered provider and this command.
    hint = " ".join(result.stdout.split())
    named = re.search(rf"\(e\.g\. scorch --provider (\S+) {command} --help\)", hint)
    assert named is not None
    assert named[1] in registry.provider_names()


@pytest.mark.parametrize("provider", [FAKE, "example_help"])
def test_every_provider_help_states_how_exclusions_combine(offline_help, provider):
    # Saved exclusions surviving --include is the CLI's rule (safety contract
    # 3), so it is stated even when a provider's own help says nothing of it.
    result = offline_help.invoke(
        ["--provider", provider, "messages", "delete", "--preview", "--help"]
    )
    assert result.exit_code == 0, result.output
    text = unwrapped(result.stdout)
    assert "always win" in text
    assert "Saved exclusions remain when you pass --include" in text
    assert "--exclude only adds more" in text


@pytest.mark.parametrize("command", ["messages", "config"])
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_selected_provider_help_is_offline_human_readable_and_not_permission_evidence(
    offline_help, command, output_format
):
    result = offline_help.invoke(
        ["--provider", FAKE, "--output-format", output_format, command, "--help"]
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    # The CLI's sections around the provider's own wording.
    for section in ("Limits", "Preview examples", "credentials and permissions"):
        assert section in result.stdout
    assert result.stdout.index("Usage:") < result.stdout.index(FAKE_SELECTORS)
    assert result.stdout.count(FAKE_SELECTORS) == 1
    assert not colour_styles(result.stdout)


@pytest.mark.parametrize(
    ("command", "previewed"),
    [
        ("messages", "messages"),
        ("messages redact", "messages"),
        ("files delete", "files"),
        ("reactions remove", "reactions"),
        ("config", "messages"),
    ],
)
def test_examples_preview_the_command_whose_help_is_shown(
    offline_help, command, previewed
):
    result = offline_help.invoke(["--provider", FAKE, *command.split(), "--help"])
    assert result.exit_code == 0, result.output
    examples = [
        shlex.split(line.strip("│ "))
        for line in result.stdout.splitlines()
        if "scorch --provider" in line
    ]
    assert examples
    # Each example previews the subject's change, and only previews.
    change = subject_named(previewed).change
    assert all(example[5:7] == [previewed, change] for example in examples)
    assert all(example[-1] == "--preview" for example in examples)


def test_provider_owned_syntax_and_markup_are_rendered_literally_without_others_rules(
    offline_help,
):
    result = offline_help.invoke(
        ["--provider", "example_help", "messages", "delete", "--preview", "--help"]
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    for detail in (
        "Example [literal] channel selectors",
        "!room/one",
        "rooms:team",
        "Provider-defined '?'",
        "[red]This is literal text, not terminal markup.[/red]",
        "--provider example_help",
    ):
        assert detail in result.stdout
    assert "rooms:all" not in result.stdout
    assert FAKE_SELECTORS not in result.stdout


def test_registered_provider_without_metadata_keeps_generic_help(offline_help):
    result = offline_help.invoke(["--provider", "without_help", "config", "--help"])
    assert result.exit_code == 0, result.output
    assert "Usage:" in result.stdout
    assert "No selector help is registered for this provider." in result.stdout
    assert FAKE_SELECTORS not in result.stdout
    assert "Preview examples" not in result.stdout
    assert result.stderr == ""


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_unknown_help_provider_is_sanitized_before_any_help_is_printed(
    offline_help, output_format
):
    private = "private_unknown_help_provider"
    result = offline_help.invoke(
        ["--provider", private, "--output-format", output_format, "messages", "--help"]
    )
    assert result.exit_code == 2, result.output
    assert private not in result.output
    assert "Usage:" not in result.output
    assert_error(
        result, output_format, code="invalid_configuration", message="Unknown provider."
    )
    if output_format != "json":
        assert result.stdout == ""


def test_provider_help_does_not_leak_between_invocations(offline_help):
    selected = offline_help.invoke(
        ["--provider", FAKE, "messages", "delete", "--preview", "--help"]
    )
    generic = offline_help.invoke(["messages", "delete", "--preview", "--help"])
    alternate = offline_help.invoke(
        ["--provider", "example_help", "messages", "--help"]
    )
    assert selected.exit_code == generic.exit_code == alternate.exit_code == 0
    assert FAKE_SELECTORS in selected.stdout
    assert FAKE_SELECTORS not in generic.stdout + alternate.stdout
    assert "Example [literal] channel selectors" in alternate.stdout
    assert "Example [literal] channel selectors" not in generic.stdout + selected.stdout


def test_provider_help_preserves_order_with_click_plain_help(offline_help):

    app = typer.Typer(rich_markup_mode=None)

    @app.callback()
    def root(ctx: typer.Context):
        ctx.obj = CliOptions(
            config_dir=Path("unused"),
            provider="example_help",
            output_format="table",
        )

    @app.command(cls=ProviderHelpCommand)
    def messages():
        """Plain selector help."""
        pytest.fail("Help must not run the command")

    result = CliRunner().invoke(app, ["messages", "--help"])
    assert result.exit_code == 0, result.output
    assert result.stdout.index("Usage:") < result.stdout.index(
        "Example [literal] channel selectors"
    )
    assert result.stderr == ""


def test_preview_examples_round_trip_opaque_selectors_without_execution_flags():

    example = SelectorExample(
        description="Opaque selectors, not executable arguments.",
        include=(
            "--delete",
            "room with spaces",
            "room'; echo not-executed; '",
            "room*",
        ),
        exclude=("--redact", "!room/keep"),
    )
    details = SelectorHelp(
        display_name="Custom",
        literals="Opaque references.",
        examples=(example,),
    )
    output = StringIO()
    render_selector_help(
        "custom", details, console=Console(file=output, width=4000, color_system=None)
    )
    commands = [
        line.strip("│ ")
        for line in output.getvalue().splitlines()
        if "scorch --provider" in line
    ]
    assert len(commands) == 1
    arguments = shlex.split(commands[0])
    assert arguments[:7] == [
        "scorch",
        "--provider",
        "custom",
        "--workspace",
        "work",
        "messages",
        "delete",
    ]
    # An opaque selector stays the value of its option: the one execution
    # flag is the closing --preview, which makes the example change nothing.
    assert arguments[-1] == "--preview"
    assert not {"redact", "--redact-on-failure", "--no-confirm"}.intersection(arguments)
    assert (
        tuple(arg.split("=", 1)[1] for arg in arguments if arg.startswith("--include="))
        == example.include
    )
    assert (
        tuple(arg.split("=", 1)[1] for arg in arguments if arg.startswith("--exclude="))
        == example.exclude
    )
    assert "Patterns" not in output.getvalue()
    assert "Sets" not in output.getvalue()
    assert "Limits" not in output.getvalue()


@pytest.mark.parametrize("patterns", [None, "Provider name-pattern syntax."])
@pytest.mark.parametrize(
    "sets", [(), (SelectorSet(selector="team", description="Team rooms."),)]
)
def test_configuration_hint_describes_only_advertised_forms(
    *, monkeypatch, isolated_registry, patterns, sets
):

    registry.register_provider(
        Registration(
            name="custom",
            factory=unreachable_factory,
            selector_help=SelectorHelp(
                display_name="Custom",
                literals="Names.",
                patterns=patterns,
                sets=sets,
            ),
        )
    )
    output = StringIO()
    use_consoles(monkeypatch, errors=Console(file=output, width=300))
    render_selector_hint("custom")
    text = output.getvalue()
    assert "channel names and IDs" in text
    assert ("name patterns" in text) == (patterns is not None)
    assert ("sets" in text) == bool(sets)
    assert "scorch --provider custom config --help" in text


def test_interactive_config_hint_is_provider_owned_and_stays_on_stderr(
    *, terminal, cli, served
):
    terminal.stdin = True
    _add_example_help()
    result = cli.run("--provider", FAKE, "config", input="!room/one\n!room/two\n\n")
    assert result.exit_code == 0, result.output
    assert "Example [literal] channel selectors accept" in result.stderr
    assert "scorch --provider fake config --help" in result.stderr
    assert "channel selectors accept" not in result.stdout
    assert served.calls == []

    settings = load_config(cli.config_file).providers[FAKE].workspaces["work"]
    assert settings.include == ("!room/one",)
    assert settings.exclude == ("!room/two",)


@pytest.mark.parametrize(
    ("arguments", "input_text"),
    [
        (["set", "include", "room"], None),
        (["add", "include", "room"], None),
    ],
)
def test_config_omits_hint_when_no_target_entry_is_needed(
    *, terminal, cli, served, arguments, input_text
):
    terminal.stdin = True
    _add_example_help()
    result = cli.run("--provider", FAKE, "config", *arguments, input=input_text)
    assert result.exit_code == 0, result.output
    assert "channel selectors accept" not in result.output
    assert served.calls == []


def test_json_configuration_has_no_provider_hint_or_added_report_fields(cli, served):
    _add_example_help()
    result = cli.run(
        "--provider", FAKE, "config", "add", "include", "room", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert json_output(result) == {
        **SETUP_REPORT,
        "status": "configured",
        "include": ["room"],
        "credential_store": "auto",
        "directory": str(cli.config_dir),
        "next_step": "auth",
    }
    assert served.calls == []


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["config"],
        ["auth"],
        ["pin"],
        ["messages"],
        ["messages", "delete", "--preview"],
        ["messages", "redact"],
        ["files"],
        ["files", "delete"],
        ["reactions"],
        ["reactions", "remove"],
        ["--provider", FAKE, "messages"],
        ["--provider", FAKE, "messages", "delete"],
    ],
)
def test_h_is_the_same_offline_help_as_help(offline_help, arguments):
    short = offline_help.invoke([*arguments, "-h"])
    long = offline_help.invoke([*arguments, "--help"])
    assert short.exit_code == long.exit_code == 0, short.output
    assert short.stdout == long.stdout
    assert "-h" in short.stdout
    assert "Usage:" in short.stdout
