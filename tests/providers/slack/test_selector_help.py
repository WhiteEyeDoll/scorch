from scorch.providers import registry
from scorch.providers.slack.selector_help import SELECTOR_HELP
from scorch.providers.slack.selectors import parse_selection
from tests.support.cli_harness import ConfigDirCli


def test_slack_registers_its_selector_help():
    assert registry.registration_of("slack").selector_help is SELECTOR_HELP
    assert registry.registration_of("slack").display_name == "Slack"


def test_slack_literal_help_describes_current_names_and_ids():
    assert "names" in SELECTOR_HELP.literals
    assert "#general" in SELECTOR_HELP.literals
    assert "conversation IDs" in SELECTOR_HELP.literals
    selection = parse_selection(["general", "#general", "C123", "G123", "D123"])
    # "#general" names the same channel; each reference keeps its selector.
    assert tuple(selector.value for selector in selection.included) == (
        "general",
        "general",
        "C123",
        "G123",
        "D123",
    )
    assert all(selector.kind == "literal" for selector in selection.included)


def test_slack_pattern_help_agrees_with_case_sensitive_full_channel_name_matching():
    assert SELECTOR_HELP.patterns is not None
    for detail in (
        "* as a wildcard",
        "case-sensitive",
        "whole public or private channel names",
        "never match IDs or direct messages",
    ):
        assert detail in SELECTOR_HELP.patterns
    selector = parse_selection(["project-*"]).included[0]
    assert selector.kind == "pattern"
    assert selector.types == frozenset({"public_channel", "private_channel"})
    assert selector.matches("project-one", "public_channel")
    assert selector.matches("project-two", "private_channel")
    assert not selector.matches("Project-one", "public_channel")
    assert not selector.matches("other-project-one", "public_channel")
    assert not selector.matches("project-one", "im")
    assert not selector.matches("project-one", "mpim")


def test_slack_reference_renders_once_through_the_cli_without_a_configuration(
    tmp_path, monkeypatch
):
    # The CLI's rendering of any provider's reference is tested with the
    # shared fake; this shows Slack's own help is what `providers slack` shows.
    monkeypatch.setenv("COLUMNS", "160")
    config_dir = tmp_path / "never-created"
    cli = ConfigDirCli(monkeypatch, config_dir=config_dir, global_args=("--no-colour",))
    result = cli.invoke(["providers", "slack"])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "SCORCH · Slack" in result.stdout.splitlines()[0]
    assert result.stdout.count("Selectors") == 1
    assert "set:public_channels" in result.stdout
    assert not config_dir.exists()
