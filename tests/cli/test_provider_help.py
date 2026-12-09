import shlex
from io import StringIO
from pathlib import Path

import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner, Result

from scorch.application.config import load_config
from scorch.cli.invocation import CliOptions
from scorch.cli.provider_help import SelectorHelpCommand, render_selector_hint
from scorch.providers import registry
from scorch.providers.selector_help import SelectorExample, SelectorHelp, SelectorSet
from scorch.values import prose_list
from tests.support.ansi import colour_styles
from tests.support.cli_cleanup import CleanupProvider
from tests.support.cli_harness import (
    ConfigDirCli,
    assert_error,
    json_output,
    use_consoles,
)
from tests.support.fake import DISPLAY_NAME, FAKE, register_fake
from tests.support.providers import FakeProvider
from tests.support.registry import (
    PROTECTED_EXAMPLE,
    build_registration,
    replace_factory,
    reregister,
    unreachable_factory,
)
from tests.support.reports import unwrapped
from tests.support.setup import SETUP_REPORT, replace_config_with_workspace

# A provider whose name and syntax look like terminal markup.
EXAMPLE_NAME = "Example [literal]"
EXAMPLE_HELP = SelectorHelp(
    literals="Opaque references such as !room/one.",
    patterns="Provider-defined '?' wildcard, unlike the fake's '*'.",
    sets=(
        SelectorSet(selector="rooms:team", description="The provider's team rooms."),
    ),
    examples=(PROTECTED_EXAMPLE,),
)

# Limits are registered apart from selector help, so a provider without
# selector help still has them.
_LIMITS = ("Every run reads each room.", "Archived rooms refuse edits.")
_TAGGED = SelectorHelp(
    literals="Opaque references.",
    examples=(PROTECTED_EXAMPLE,),
)
_OPAQUE = SelectorExample(
    description="Opaque selectors, not executable arguments.",
    include=("--delete", "room with spaces", "room'; echo not-executed; '", "room*"),
    exclude=("--redact", "!room/keep"),
)

# How the fake's reference is headed, once, above its sections.
FAKE_HEADING = f"SCORCH · {DISPLAY_NAME}"


def _add_example_help() -> None:
    """Re-register the ``served`` fixture's provider as the example."""
    reregister(
        FAKE,
        registry.registration_of(FAKE).model_copy(
            update={"display_name": EXAMPLE_NAME, "selector_help": EXAMPLE_HELP}
        ),
    )


def _register(
    name: str,
    provider_class: type,
    details: SelectorHelp | None,
    *,
    display_name: str = "Example",
    limits: tuple[str, ...] = (),
) -> None:
    """Register a provider with no sign-in methods, whose factory never runs."""
    register_fake(
        unreachable_factory,
        provider_class=provider_class,
        name=name,
        fields=(),
        selector_help=details,
        display_name=display_name,
        platform_limits=limits,
    )


@pytest.fixture
def offline_help(tmp_path, monkeypatch, isolated_registry):
    monkeypatch.setenv("COLUMNS", "160")
    # No provider can be built, and the configuration directory never exists:
    # help reads, prompts for, and signs in to nothing.
    for name in registry.provider_names():
        replace_factory(name, unreachable_factory)
    register_fake(unreachable_factory, provider_class=CleanupProvider)
    _register(
        "example_help",
        CleanupProvider,
        EXAMPLE_HELP,
        display_name=EXAMPLE_NAME,
        limits=("[red]This is literal text, not terminal markup.[/red]",),
    )
    _register(
        "tagged", CleanupProvider, _TAGGED.model_copy(update={"examples": (_OPAQUE,)})
    )
    # Lists messages and changes nothing: it only previews messages.
    _register(
        "without_help",
        FakeProvider,
        None,
        display_name="Without help",
        limits=_LIMITS,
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


def _reference(cli: ConfigDirCli, *arguments: str) -> dict:
    result = cli.invoke(["--output-format", "json", "providers", *arguments])
    assert result.exit_code == 0, result.output
    return json_output(result)


# Where command help sends a reader for one provider's facts.
POINTER = "scorch providers NAME"


@pytest.mark.parametrize(
    "command",
    [
        "messages redact",
        "messages delete",
        "files delete",
        "reactions remove",
        "reactions",
        "config",
        "config add",
        "config remove",
        "auth",
        "auth login",
        "auth reset",
    ],
)
@pytest.mark.parametrize(
    "selected",
    [[], ["--workspace", "private-local-alias"]],
)
def test_command_help_is_the_same_for_every_provider_and_points_to_the_reference(
    offline_help, command, selected
):
    result = offline_help.invoke([*selected, *command.split(), "--help"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "Usage:" in result.stdout
    # No provider's own facts, even for one selected or saved.
    for name in registry.provider_names():
        registration = registry.registration_of(name)
        assert f"SCORCH · {registration.display_name}" not in result.stdout
        details = registration.selector_help
        if details is not None:
            assert all(entry.selector not in result.stdout for entry in details.sets)
        assert all(
            method.summary not in result.stdout for method in registration.sign_in
        )
    assert "private-local-alias" not in result.stdout
    # The installed providers, named once, then the reference's command on a
    # line of its own.
    assert prose_list(registry.provider_names(), conjunction="or") in unwrapped(
        result.stdout
    )
    assert POINTER in result.stdout.splitlines()
    assert result.stdout.index("Usage:") < result.stdout.index(POINTER)


def test_help_points_to_the_reference_with_click_plain_help(offline_help):

    app = typer.Typer(rich_markup_mode=None)

    @app.callback()
    def root(ctx: typer.Context):
        ctx.obj = CliOptions(config_dir=Path("unused"), output_format="table")

    @app.command(cls=SelectorHelpCommand)
    def messages():
        """Plain selector help."""
        pytest.fail("Help must not run the command")

    result = CliRunner().invoke(app, ["messages", "--help"])
    assert result.exit_code == 0, result.output
    assert result.stdout.index("Usage:") < result.stdout.index(POINTER)
    assert result.stderr == ""


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_providers_lists_each_installed_one_with_what_it_offers(
    offline_help, output_format
):
    result = offline_help.invoke(["--output-format", output_format, "providers"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    if output_format == "table":
        for name in registry.provider_names():
            assert name in result.stdout
        # The column says what it lists, and which method is the default.
        assert "Sign-in methods" in result.stdout
        default = registry.registration_of(FAKE).sign_in[0].name
        assert f"{default} (default)" in result.stdout
        assert "scorch providers NAME" in result.stdout.splitlines()
        return
    listed = {entry["name"]: entry for entry in json_output(result)["providers"]}
    assert tuple(listed) == registry.provider_names()
    assert listed[FAKE]["sign_in"] == [
        method.name for method in registry.registration_of(FAKE).sign_in
    ]
    # Read from each provider's class: what it lists, it can preview.
    assert listed[FAKE]["cleanups"] == ["messages", "files", "reactions"]
    assert listed["without_help"]["cleanups"] == ["messages"]


def test_a_reference_names_the_provider_once_and_says_what_it_offers(
    offline_help,
):
    result = offline_help.invoke(["--output-format", "table", "providers", FAKE])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert FAKE_HEADING in result.stdout.splitlines()[0]
    text = unwrapped(result.stdout)
    assert text.count(DISPLAY_NAME) == 1
    for section in ("Sign-in methods", "Cleanups", "Selectors"):
        assert section in text
    # The default method is marked, and only it.
    methods = registry.registration_of(FAKE).sign_in
    assert f"{methods[0].name} (default)" in text
    assert all(f"{method.name} (default)" not in text for method in methods[1:])
    assert all(method.summary in text for method in methods)
    # Every cleanup is on this one page, with no page of its own to point to.
    assert "SUBJECT" not in text
    # Which methods take --no-browser, which login offers only for them.
    listed = _reference(offline_help, FAKE)["sign_in"]
    assert [entry["no_browser"] for entry in listed] == [
        method.approves_elsewhere for method in methods
    ]
    assert not colour_styles(result.stdout)


@pytest.mark.parametrize("provider", [FAKE, "example_help"])
def test_every_reference_states_how_exclusions_combine(offline_help, provider):
    # Saved exclusions surviving --include is the CLI's rule (safety contract
    # 3), so it is stated even when a provider's own help says nothing of it.
    result = offline_help.invoke(["--output-format", "table", "providers", provider])
    assert result.exit_code == 0, result.output
    text = unwrapped(result.stdout)
    assert "always win" in text
    assert "Saved exclusions remain when you pass --include" in text
    assert "--exclude only adds more" in text


def test_the_examples_take_turns_across_the_cleanups(offline_help):
    # More examples than cleanups, so the turns come round again.
    examples = tuple(
        PROTECTED_EXAMPLE.model_copy(update={"description": f"Example {index}."})
        for index in range(4)
    )
    _register(
        "turns", CleanupProvider, _TAGGED.model_copy(update={"examples": examples})
    )
    reference = _reference(offline_help, "turns")
    assert [example["command"][:4] for example in reference["examples"]] == [
        ["--workspace", "work", subject, change]
        for subject, change in (
            ("messages", "delete"),
            ("files", "delete"),
            ("reactions", "remove"),
            ("messages", "delete"),
        )
    ]
    assert all(
        example["command"][-1] == "--preview" for example in reference["examples"]
    )
    table = offline_help.invoke(["--output-format", "table", "providers", "turns"])
    # The usual run: preview, then the same command without --preview.
    assert "without --preview" in unwrapped(table.stdout)


def test_example_selectors_stay_opaque_values_of_their_options(offline_help):
    (example,) = _reference(offline_help, "tagged")["examples"]
    arguments = example["command"]
    # An opaque selector stays the value of its option: the one execution
    # flag is the closing --preview, which makes the example change nothing.
    assert arguments[-1] == "--preview"
    assert not {"redact", "--redact-on-failure", "--no-confirm"}.intersection(arguments)
    included = [
        arg.split("=", 1)[1] for arg in arguments if arg.startswith("--include=")
    ]
    excluded = [
        arg.split("=", 1)[1] for arg in arguments if arg.startswith("--exclude=")
    ]
    assert tuple(included) == _OPAQUE.include
    assert tuple(excluded) == _OPAQUE.exclude
    # The table's line splits back into the same arguments.
    table = offline_help.invoke(
        ["--output-format", "table", "--no-colour", "providers", "tagged"],
        terminal_width=4000,
    )
    (line,) = [
        line.strip("│ ") for line in table.stdout.splitlines() if "scorch --" in line
    ]
    assert shlex.split(line) == ["scorch", *arguments]


def test_provider_owned_syntax_and_markup_are_rendered_literally(offline_help):
    result = offline_help.invoke(
        ["--output-format", "table", "providers", "example_help"]
    )
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    for detail in (
        f"SCORCH · {EXAMPLE_NAME}",
        "Selectors",
        "!room/one",
        "rooms:team",
        "Provider-defined '?'",
        "[red]This is literal text, not terminal markup.[/red]",
    ):
        assert detail in result.stdout
    assert "rooms:all" not in result.stdout
    assert FAKE_HEADING not in result.stdout


def test_a_provider_without_selector_help_is_named_and_shows_the_rest(
    offline_help,
):
    reference = _reference(offline_help, "without_help")
    assert reference["display_name"] == "Without help"
    assert reference["selectors"] is None
    assert reference["cleanups"] == [{"subject": "messages", "changes": []}]
    assert reference["limits"] == list(_LIMITS)
    table = offline_help.invoke(
        ["--output-format", "table", "providers", "without_help"]
    )
    text = unwrapped(table.stdout)
    assert "messages preview only" in text
    assert all(limit in text for limit in _LIMITS)
    assert "Selectors" not in table.stdout


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_an_unknown_provider_is_a_usage_error_without_echo(offline_help, output_format):
    result = offline_help.invoke(
        ["--output-format", output_format, "providers", "private_unknown_provider"]
    )
    assert result.exit_code == 2, result.output
    assert "private" not in result.output
    assert_error(
        result, output_format, code="usage_error", naming=["Unknown provider", FAKE]
    )


@pytest.mark.parametrize("patterns", [None, "Provider name-pattern syntax."])
@pytest.mark.parametrize(
    "sets", [(), (SelectorSet(selector="team", description="Team rooms."),)]
)
def test_configuration_hint_describes_only_advertised_forms(
    *, monkeypatch, isolated_registry, patterns, sets
):

    registry.register_provider(
        build_registration(
            "custom",
            FakeProvider,
            display_name="Custom",
            selector_help=SelectorHelp(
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
    # The provider's own words for its literals, then the other forms it has.
    assert "Custom selectors: Names." in text
    assert ("name patterns" in text) == (patterns is not None)
    assert ("sets" in text) == bool(sets)
    if patterns is not None and sets:
        assert "Also name patterns and sets." in text
    assert "scorch providers custom" in text


def test_interactive_config_hint_is_provider_owned_and_stays_on_stderr(
    *, terminal, cli, served
):
    replace_config_with_workspace(cli.config_dir, FAKE)
    terminal.stdin = True
    _add_example_help()
    result = cli.run("config", input="!room/one\n\n!room/two\n\n")
    assert result.exit_code == 0, result.output
    assert f"{EXAMPLE_NAME} selectors:" in result.stderr
    assert "scorch providers fake" in result.stderr
    assert "selectors:" not in result.stdout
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
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.run("config", *arguments, input=input_text)
    assert result.exit_code == 0, result.output
    assert "selectors:" not in result.output
    assert served.calls == []


def test_json_configuration_has_no_provider_hint_or_added_report_fields(cli, served):
    replace_config_with_workspace(cli.config_dir, FAKE)
    _add_example_help()
    result = cli.run("config", "add", "include", "room", output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result) == {
        **SETUP_REPORT,
        "status": "configured",
        "inclusions": 1,
        "exclusions": 0,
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
        ["providers"],
        ["providers", FAKE],
    ],
)
def test_h_is_the_same_offline_help_as_help(offline_help, arguments):
    short = offline_help.invoke([*arguments, "-h"])
    long = offline_help.invoke([*arguments, "--help"])
    assert short.exit_code == long.exit_code == 0, short.output
    assert short.stdout == long.stdout
    assert "-h" in short.stdout
    assert "Usage:" in short.stdout
