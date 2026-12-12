import pytest

from scorch.application.config import load_config
from tests.support.cli_harness import json_output
from tests.support.fake import FAKE
from tests.support.reports import unwrapped
from tests.support.secrets import (
    COOKIE,
    OLD_TOKEN,
    assert_private,
)
from tests.support.setup import (
    saved_credentials,
    saved_settings,
    seed_workspace,
)

pytestmark = pytest.mark.usefixtures("offline_registry")


@pytest.fixture
def protected_workspace(cli):
    return seed_workspace(
        cli.config_dir,
        multiple=True,
        include=["room*", "!inline-only"],
        exclude=("protected", "!opaque:keep"),
    )


def test_config_adds_and_normalizes_exclusions_without_parsing_references(
    cli, served, protected_workspace
):
    result = cli.run(
        "config",
        "add",
        "exclude",
        "protected",
        " new-* ",
        "new-*",
        "!opaque:new",
        "one,two",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    settings = saved_settings(cli.config_dir)
    # Adding only adds: the saved exclusions stay, and duplicates collapse.
    assert settings.exclude == (
        "protected",
        "!opaque:keep",
        "new-*",
        "!opaque:new",
        "one,two",
    )
    original = protected_workspace.providers[FAKE].workspaces["work"]
    assert settings.include == original.include
    assert json_output(result)["exclusions"] == len(settings.exclude)
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize(
    "flags",
    [
        ["add", "include", "replacement"],
        ["set", "include", "x"],
    ],
)
def test_config_preserves_unspecified_exclusions(
    *, cli, served, protected_workspace, flags
):
    result = cli.run("config", *flags)
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).exclude == ("protected", "!opaque:keep")
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("mode", ["table", "json"])
def test_config_explicitly_clears_exclusions(*, cli, served, protected_workspace, mode):
    result = cli.run("config", "clear", "exclude", output_format=mode)
    assert result.exit_code == 0, result.output
    settings = saved_settings(cli.config_dir)
    assert settings.exclude == ()
    original = protected_workspace.providers[FAKE].workspaces["work"]
    assert settings.include == original.include
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    if mode == "json":
        assert "exclude" not in json_output(result)
    else:
        panel = unwrapped(result.stdout)
        assert "Exclude None" in panel
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("mode", ["table", "json"])
def test_clearing_with_new_exclusions_replaces_the_saved_ones(
    *, cli, served, protected_workspace, mode
):
    result = cli.run(
        "config", "set", "exclude", "replacement", "protected", output_format=mode
    )
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).exclude == ("replacement", "protected")
    # The exclusion it dropped is named: protection taken away, said out loud.
    if mode == "json":
        assert json_output(result)["removed_exclusions"] == ["!opaque:keep"]
    else:
        assert "No longer excluded: !opaque:keep" in unwrapped(result.stdout)
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("reference", ["", " \t "])
def test_config_blank_exclusion_is_not_a_clear_request(
    *, cli, served, protected_workspace, reference
):
    original = cli.config_file.read_bytes()
    result = cli.run("config", "add", "exclude", reference)
    assert result.exit_code == 2, result.output
    assert cli.config_file.read_bytes() == original
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("answers", ["\n\n\n", "\n \n"], ids=["enter", "blank"])
def test_config_interactive_enter_keeps_saved_exclusions(
    *, terminal, cli, served, protected_workspace, answers
):
    # Enter, or an answer of only spaces, adds nothing to the saved lists.
    terminal.stdin = True
    result = cli.run("config", input=answers)
    assert result.exit_code == 0, result.output
    assert "Exclude, adding to the saved list" in result.stderr
    assert "Saved exclusions: protected, !opaque:keep" in result.stderr
    assert load_config(cli.config_file) == protected_workspace
    assert served.calls == []
    assert_private(result)


def test_config_enter_preserves_saved_opaque_references_containing_commas(
    terminal, cli, served
):
    saved = seed_workspace(
        cli.config_dir, include=["!room:one,two"], exclude=("!keep:three,four",)
    )
    terminal.stdin = True
    result = cli.invoke(["config"], input="\n\n\n")
    assert result.exit_code == 0, result.output
    assert load_config(cli.config_file) == saved
    assert served.calls == []
    assert_private(result)


def test_config_interactive_exclusions_are_added_one_per_line_and_normalized(
    *, terminal, cli, served, protected_workspace
):
    # The prompt only adds exclusions, like config add; removing any takes
    # config remove or config clear.
    terminal.stdin = True
    result = cli.run("config", input="\nkeep*\n !opaque:keep \nkeep*\n\n")
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).exclude == (
        "protected",
        "!opaque:keep",
        "keep*",
    )
    assert served.calls == []
    assert_private(result)


# References as providers write them, such as Slack's channel name and
# Zulip's group direct message, whose user IDs a comma separates.
@pytest.mark.parametrize("reference", ["general", "dm:10,12", "!room:one, two"])
@pytest.mark.parametrize("list_name", ["include", "exclude"])
def test_the_config_prompt_saves_each_answer_as_one_reference(
    *, terminal, cli, served, reference, list_name
):
    seed_workspace(cli.config_dir, include=[])
    terminal.stdin = True
    answers = f"{reference}\n\n\n" if list_name == "include" else f"\n{reference}\n\n"
    result = cli.run("config", input=answers)
    assert result.exit_code == 0, result.output
    assert getattr(saved_settings(cli.config_dir), list_name) == (reference,)
    assert served.calls == []


@pytest.mark.parametrize(
    ("flags", "exclude"),
    [
        (["clear", "exclude"], ()),
        (["add", "exclude", "extra"], ("protected", "!opaque:keep", "extra")),
    ],
)
def test_config_with_changes_as_options_asks_nothing(
    *, terminal, cli, served, protected_workspace, flags, exclude
):
    # On a terminal, with no answers to read.
    terminal.stdin = True
    result = cli.run("config", *flags)
    assert result.exit_code == 0, result.output
    assert "adding to the saved list" not in result.stderr
    assert saved_settings(cli.config_dir).exclude == exclude
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("mode", ["table", "json"])
def test_auth_check_reports_the_sign_in_not_the_saved_lists(
    *, cli, served, protected_workspace, mode
):
    result = cli.run("auth", "check", output_format=mode)
    assert result.exit_code == 0, result.output
    if mode == "json":
        assert not {"include", "exclude", "timeout"} & set(json_output(result))
    else:
        panel = unwrapped(result.stdout)
        assert "Exclude" not in panel
        assert "Timeout" not in panel
    assert_private(result)


@pytest.mark.parametrize(
    "flags",
    [["add", "exclude", "protected"], ["clear", "exclude"]],
    ids=["exclusions", "nothing"],
)
def test_config_exclusions_cannot_supply_missing_positive_scope(cli, served, flags):
    # A workspace signed in without inclusions may take exclusions first, but
    # they never make a scope: it still has none, and config is still to run.
    seed_workspace(cli.config_dir, include=[])
    result = cli.run("config", *flags, output_format="json")
    assert result.exit_code == 0, result.output
    report = json_output(result)
    assert (report["inclusions"], report["next_step"]) == (0, "config")
    assert saved_settings(cli.config_dir).exclude == tuple(flags[2:])
    assert served.calls == []
    assert_private(result)


def test_blank_exclusion_points_at_clear_exclusions(cli, served, protected_workspace):
    result = cli.run("config", "add", "exclude", " ", output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_options"
    assert "config clear exclude" in error["message"]
    assert saved_settings(cli.config_dir).exclude == ("protected", "!opaque:keep")
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_config_adds_removes_and_replaces_each_list(
    *, cli, served, protected_workspace, output_format
):
    for change in (
        ["remove", "include", "!inline-only"],
        ["add", "include", "added"],
        ["set", "exclude", "fresh"],
    ):
        result = cli.run("config", *change, output_format=output_format)
        assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).include == ("room*", "added")
    assert saved_settings(cli.config_dir).exclude == ("fresh",)
    assert served.calls == []


@pytest.mark.parametrize("key", ["include", "exclude"])
def test_removing_an_entry_that_is_not_saved_writes_nothing(
    *, cli, served, protected_workspace, key
):
    before = load_config(cli.config_file)
    result = cli.run("config", "remove", key, "not-saved", output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_configuration"
    assert "not-saved" not in error["message"]
    assert load_config(cli.config_file) == before


def test_clearing_every_inclusion_without_adding_one_is_refused(
    cli, served, protected_workspace
):
    result = cli.run("config", "clear", "include")
    assert result.exit_code == 2, result.output
    assert "would leave no inclusions" in result.output
    assert saved_settings(cli.config_dir).include == ("room*", "!inline-only")
