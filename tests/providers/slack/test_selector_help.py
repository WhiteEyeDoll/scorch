from scorch.providers import registry
from scorch.providers.slack.selector_help import SELECTOR_HELP
from scorch.providers.slack.selectors import CONVERSATION_TYPES, parse_selection
from tests.support.cli_harness import ConfigDirCli


def test_slack_registers_its_selector_help():
    assert registry.registration_of("slack").selector_help is SELECTOR_HELP
    assert registry.registration_of("slack").display_name == "Slack"


def test_slack_set_help_agrees_with_selector_grammar():
    advertised = tuple(entry.selector for entry in SELECTOR_HELP.sets)
    assert advertised == (
        "set:public_channels",
        "set:private_channels",
        "set:direct_messages",
        "set:group_direct_messages",
        "set:all",
        "set:archived",
    )
    selection = parse_selection(list(advertised), list(advertised))
    assert tuple(selector.value for selector in selection.included) == advertised
    assert selection.included == selection.excluded
    assert all(selector.kind == "set" for selector in selection.included)
    assert tuple(selector.types for selector in selection.included) == (
        frozenset({"public_channel"}),
        frozenset({"private_channel"}),
        frozenset({"im"}),
        frozenset({"mpim"}),
        frozenset(CONVERSATION_TYPES),
        frozenset({"public_channel", "private_channel"}),
    )
    assert tuple(selector.archived for selector in selection.included) == (
        (None,) * 5 + (True,)
    )
    descriptions = {entry.selector: entry.description for entry in SELECTOR_HELP.sets}
    assert "one-to-one" in descriptions["set:direct_messages"]
    assert (
        "group direct messages you are in" in descriptions["set:group_direct_messages"]
    )
    assert descriptions["set:all"] == "All of the above."
    assert "Archived public and private channels" in descriptions["set:archived"]


def test_slack_literal_help_describes_current_names_and_ids():
    assert "names" in SELECTOR_HELP.literals
    assert "#general" in SELECTOR_HELP.literals
    assert "conversation IDs" in SELECTOR_HELP.literals
    selection = parse_selection(["general", "#general", "C123", "G123", "D123"])
    assert tuple(selector.value for selector in selection.included) == (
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


def _texts() -> list[str]:
    help_ = SELECTOR_HELP
    return [
        help_.literals,
        help_.patterns or "",
        *(entry.description for entry in help_.sets),
        *(example.description for example in help_.examples),
    ]


def test_slack_help_describes_slack_and_names_no_cli_option():
    # The CLI states the options and how exclusions combine, for every provider.
    assert not [text for text in _texts() if "--" in text]


def test_slack_examples_are_selector_data_and_agree_with_parser():
    assert tuple(
        (example.include, example.exclude) for example in SELECTOR_HELP.examples
    ) == (
        (("general",), ()),
        (("project-*",), ("project-protected-*",)),
        (("set:all",), ("set:group_direct_messages",)),
    )
    selections = tuple(
        parse_selection(list(example.include), list(example.exclude))
        for example in SELECTOR_HELP.examples
    )
    for example, selection in zip(SELECTOR_HELP.examples, selections, strict=True):
        assert (
            tuple(selector.value for selector in selection.included) == example.include
        )
        assert (
            tuple(selector.value for selector in selection.excluded) == example.exclude
        )
    assert tuple(selection.included[0].kind for selection in selections) == (
        "literal",
        "pattern",
        "set",
    )
    assert selections[1].excluded[0].kind == "pattern"
    assert selections[2].excluded[0].types == frozenset({"mpim"})
    assert selections[2].types == CONVERSATION_TYPES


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
