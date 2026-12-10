import pytest

from scorch.application.config import (
    DEFAULT_UNKNOWN,
    LIST_ENTRIES,
    WorkspaceConfig,
    load_config,
    save_config,
    upsert_workspace,
)
from scorch.application.credentials import credentials_path
from scorch.cli.commands import config as config_command
from tests.support.cli_cleanup import update_yaml
from tests.support.cli_harness import assert_error, json_output
from tests.support.cli_services import assert_nothing_written
from tests.support.fake import FAKE
from tests.support.reports import unwrapped
from tests.support.secrets import (
    COOKIE,
    OLD_TOKEN,
    TOKEN,
    assert_private,
)
from tests.support.setup import (
    replace_config_with_workspace,
    saved_credentials,
    saved_files,
    saved_settings,
    saved_store,
    saved_timeout,
    seed_workspace,
    seeded_files,
)

pytestmark = pytest.mark.usefixtures("offline_registry")


def test_config_saves_the_channels_of_a_workspace_signed_in_without_any(cli, served):
    # As auth login leaves a new workspace: saved, with no channels.
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.run(
        "config",
        "add",
        "include",
        "general",
        "random",
        "general",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    settings = saved_settings(cli.config_dir)
    assert settings.include == ("general", "random")
    assert not credentials_path(cli.config_dir).exists()
    assert cli.config_file.stat().st_mode & 0o777 == 0o600
    # test_snapshots.py's config-new-json pins the whole document.
    assert json_output(result)["inclusions"] == 2
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize(
    ("name", "mode", "fix"),
    [
        ("credentials.yaml", 0o644, "chmod 600"),
        ("pins.yaml", 0o664, "chmod go-w"),
    ],
)
def test_an_exposed_file_stops_config_before_it_writes(cli, served, name, mode, fix):
    seed_workspace(cli.config_dir)
    exposed = cli.config_dir / name
    if not exposed.exists():
        exposed.write_text("version: 1\nworkspaces: {}\n", encoding="utf-8")
    exposed.chmod(mode)
    before = cli.config_file.read_bytes()
    result = cli.run("config", "set", "include", "random", output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_configuration"
    assert f"run '{fix}' on {name}" in error["message"]
    assert cli.config_file.read_bytes() == before
    assert_private(result)


def test_config_preserves_credentials_other_workspaces_and_unknown_providers(
    cli, served
):
    before = seed_workspace(cli.config_dir, multiple=True)
    credentials_before = credentials_path(cli.config_dir).read_bytes()
    result = cli.run("--timeout", "11", "config", "add", "include", "new")
    assert result.exit_code == 0, result.output
    assert cli.run("config", "set", "timeout", "9", workspace=None).exit_code == 0
    after = load_config(cli.config_file)
    # config writes settings only; the credential record is untouched.
    assert credentials_path(cli.config_dir).read_bytes() == credentials_before
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    assert saved_settings(cli.config_dir).include == ("old-channel", "new")
    assert saved_timeout(cli.config_dir) == 9
    assert (
        after.providers[FAKE].workspaces["personal"]
        == before.providers[FAKE].workspaces["personal"]
    )
    assert after.providers["uninstalled"] == before.providers["uninstalled"]
    assert served.calls == []
    assert_private(result)


def test_the_shared_timeout_applies_to_every_workspace(cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    result = cli.run("config", "set", "timeout", "21", workspace=None)
    assert result.exit_code == 0, result.output
    assert load_config(cli.config_file).timeout == 21
    # A workspace's own report holds its own settings only.
    shown = cli.run("config", "show", workspace="personal", output_format="json")
    assert "timeout" not in json_output(shown)


@pytest.mark.parametrize(
    "selection",
    [["--workspace", "work"], ["-w", "work"]],
)
@pytest.mark.parametrize(
    "command",
    [
        ["set", "timeout", "21"],
        ["unset", "timeout"],
        ["get", "timeout"],
        ["set", "default", "work"],
        ["unset", "default"],
        ["get", "default"],
    ],
)
def test_a_shared_setting_takes_no_workspace(*, cli, served, selection, command):
    seed_workspace(cli.config_dir)
    before = saved_files(cli.config_dir)
    result = cli.run(
        *selection, "config", *command, workspace=None, output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert (error["code"], "shared by every workspace" in error["message"]) == (
        "usage_error",
        True,
    )
    assert saved_files(cli.config_dir) == before


def test_a_workspace_chosen_in_the_environment_is_left_out_of_a_shared_setting(
    cli, served
):
    seed_workspace(cli.config_dir)
    result = cli.run(
        "config",
        "set",
        "timeout",
        "21",
        workspace=None,
        env={"SCORCH_WORKSPACE": "work"},
    )
    assert result.exit_code == 0, result.output
    assert saved_timeout(cli.config_dir) == 21


def test_config_unique_existing_workspace_preserves_unspecified_channels(cli, served):
    seed_workspace(cli.config_dir)
    result = cli.invoke(["config", "set", "timeout", "18"])
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).include == ("old-channel",)
    assert saved_timeout(cli.config_dir) == 18
    assert saved_credentials(cli.config_dir)["token"] == OLD_TOKEN
    assert served.calls == []


@pytest.mark.parametrize(
    "selection", [[], ["--workspace", "work"], ["--workspace", "bad/name"]]
)
def test_config_adds_no_workspace_and_points_to_signing_in(cli, served, selection):
    # A workspace starts with its sign-in, which names its provider.
    result = cli.invoke([*selection, "config", "add", "include", "new"])
    assert result.exit_code == 2, result.output
    assert "scorch auth login" in unwrapped(result.output)
    assert not cli.config_file.exists()
    assert served.calls == []


def test_config_ambiguous_selection_does_not_modify_file(cli, served):
    original = seeded_files(cli.config_dir, multiple=True)
    result = cli.invoke(["config", "add", "include", "new"])
    assert result.exit_code != 0
    assert (
        "choose one ('scorch config list' lists them). Use --workspace."
        in unwrapped(result.output)
    )
    assert_nothing_written(cli, served, original)
    assert_private(result)


@pytest.mark.parametrize("root", [[], ["--timeout", "9"]])
def test_a_channel_change_saves_no_timeout(*, cli, served, root):
    # The root option is for one run only.
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.run(
        *root,
        "config",
        "add",
        "include",
        "general",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    assert saved_timeout(cli.config_dir) is None
    assert "timeout" not in cli.config_file.read_text(encoding="utf-8")
    # The workspace's report holds its own settings, not the shared timeout.
    assert "timeout" not in json_output(result)


def _shown(cli, *root: str) -> str:
    """The workspace ``config show`` selects with ``root``."""
    result = cli.invoke([*root, "--output-format", "json", "config", "show"])
    assert result.exit_code == 0, result.output
    return json_output(result)["workspace"]


def test_the_default_workspace_is_used_when_none_is_named(cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    saved = cli.run(
        "config", "set", "default", "personal", workspace=None, output_format="json"
    )
    assert saved.exit_code == 0, saved.output
    assert json_output(saved) == {"version": 1, "key": "default", "value": "personal"}
    assert load_config(cli.config_file).default == "personal"
    assert _shown(cli) == "personal"
    # A named workspace wins over the default.
    assert _shown(cli, "--workspace", "work") == _shown(cli, "-w", "work") == "work"
    listed = cli.run("config", "list", workspace=None, output_format="json")
    defaults = {
        entry["workspace"]: entry.get("default", False)
        for entry in json_output(listed)["workspaces"]
    }
    assert defaults == {"work": False, "personal": True, "archive": False}
    table = cli.run("config", "list", workspace=None, output_format="table")
    assert "fake/personal (default)" in unwrapped(table.stdout)


def test_unsetting_the_default_leaves_nothing_to_print(cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    cli.run("config", "set", "default", "personal", workspace=None)
    removed = cli.run("config", "unset", "default", workspace=None)
    assert removed.exit_code == 0, removed.output
    assert load_config(cli.config_file).default is None
    got = cli.run("config", "get", "default", workspace=None, output_format="table")
    assert (got.exit_code, got.stdout) == (0, "")
    document = cli.run("config", "get", "default", workspace=None, output_format="json")
    assert json_output(document) == {"version": 1, "key": "default", "value": None}


def test_the_default_must_name_a_saved_workspace(cli, served):
    original = seeded_files(cli.config_dir)
    result = cli.run(
        "config", "set", "default", "missing", workspace=None, output_format="json"
    )
    assert result.exit_code == 2, result.output
    message = json_output(result)["error"]["message"]
    # Not the refusal of --workspace, which this command did not take.
    assert message == DEFAULT_UNKNOWN
    assert saved_files(cli.config_dir) == original


def test_a_default_no_longer_saved_never_falls_back_to_another(cli, served):
    # The only workspace saved is not the default, so falling back would
    # quietly run against it.
    seed_workspace(cli.config_dir)
    update_yaml(cli.config_file, lambda data: data.update(default="gone"))
    result = cli.invoke(["--output-format", "json", "config", "show"])
    assert result.exit_code == 2, result.output
    assert (
        "default workspace is no longer saved"
        in json_output(result)["error"]["message"]
    )
    assert _shown(cli, "--workspace", "work") == "work"


def test_config_set_timeout_saves_it_and_unset_removes_it(cli, served):
    seed_workspace(cli.config_dir)
    saved = cli.run(
        "config", "set", "timeout", "9", workspace=None, output_format="json"
    )
    assert saved.exit_code == 0, saved.output
    assert json_output(saved) == {"version": 1, "key": "timeout", "value": 9}
    assert saved_timeout(cli.config_dir) == 9
    removed = cli.run(
        "config", "unset", "timeout", workspace=None, output_format="json"
    )
    assert removed.exit_code == 0, removed.output
    assert json_output(removed)["default"] is True
    assert saved_timeout(cli.config_dir) is None
    assert "timeout" not in cli.config_file.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("args", "saved"),
    [(("set", "timeout", "45"), 45), (("unset", "timeout"), None)],
    ids=["set", "unset"],
)
def test_an_interrupt_after_saving_a_shared_setting_says_it_was_saved(
    *, cli, served, monkeypatch, args, saved
):
    seed_workspace(cli.config_dir)

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    # Showing the setting is the step after the save.
    monkeypatch.setattr(config_command, "emit", interrupt)
    result = cli.run("config", *args, workspace=None, output_format="table")
    assert result.exit_code == 1, result.output
    assert "Cancelled after the configuration was saved." in result.stderr
    assert saved_timeout(cli.config_dir) == saved


@pytest.mark.parametrize(
    ("output_format", "at_terminal"),
    [("table", False), ("json", False), ("json", True)],
)
def test_a_bare_config_that_cannot_ask_requires_input(
    *, terminal, cli, served, output_format, at_terminal
):
    # JSON mode asks nothing even at a terminal, so it has nothing to do.
    replace_config_with_workspace(cli.config_dir, FAKE)
    before = saved_files(cli.config_dir)
    terminal.stdin = at_terminal
    result = cli.run("config", output_format=output_format)
    assert_error(
        result,
        output_format,
        code="input_required",
        exit_code=2,
        naming=("cannot ask", "without a terminal", "config add include"),
    )
    assert saved_files(cli.config_dir) == before


def test_config_interactively_prompts_without_credential_or_network_access(
    terminal, cli, served
):
    replace_config_with_workspace(cli.config_dir, FAKE)
    terminal.stdin = True
    result = cli.invoke(
        ["--output-format", "table", "config"], input="general\nrandom\n\n\n"
    )
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).include == ("general", "random")
    assert saved_settings(cli.config_dir).exclude == ()
    # No timeout prompt: the default applies and nothing is written for it.
    assert "timeout" not in result.stderr.lower()
    assert saved_timeout(cli.config_dir) is None
    assert "timeout" not in cli.config_file.read_text(encoding="utf-8")
    assert not credentials_path(cli.config_dir).exists()
    assert "SCORCH · Workspace configured" in result.stdout
    assert "token" not in result.output.lower()
    assert "cookie" not in result.output.lower()
    assert served.calls == []


def test_a_bare_config_that_adds_nothing_to_a_new_workspace_writes_nothing(
    terminal, cli, served
):
    # Nothing is emptied: the workspace keeps no inclusions, as auth login
    # left it, and a cleanup refuses it until it has some.
    replace_config_with_workspace(cli.config_dir, FAKE)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.invoke(["--output-format", "table", "config"], input="\n\n")
    assert result.exit_code == 0, result.output
    assert saved_files(cli.config_dir) == original


def test_keeping_saved_lists_never_overwrites_a_concurrent_change(
    *, terminal, cli, served, monkeypatch
):
    # Another config run adds an exclusion while this one waits at its prompts;
    # pressing Enter keeps the lists, so that exclusion survives.
    seed_workspace(cli.config_dir)
    original_prompt = config_command.read_answer

    # No seam runs code while a prompt waits, so the prompt is wrapped.
    def prompt_then_change(label, **kwargs):
        if label.startswith("Exclude"):
            config = load_config(cli.config_file)
            changed = saved_settings(cli.config_dir).model_copy(
                update={"exclude": ["protected"]}
            )
            save_config(
                cli.config_file,
                upsert_workspace(config, FAKE, "work", settings=changed),
            )
        return original_prompt(label, **kwargs)

    monkeypatch.setattr(config_command, "read_answer", prompt_then_change)
    terminal.stdin = True
    result = cli.invoke(["config"], input="\n\n")
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).exclude == ("protected",)
    assert saved_settings(cli.config_dir).include == ("old-channel",)


def test_config_keeps_saved_lists_on_enter_and_never_touches_the_files(
    terminal, cli, served
):
    settings = WorkspaceConfig(
        include=("C0123456789", "project-*"), exclude=("protected",)
    )
    seed_workspace(cli.config_dir, include=settings.include, exclude=settings.exclude)
    pins = cli.config_dir / "pins.yaml"
    pins.write_text("version: 1\nworkspaces: {}\n", encoding="utf-8")
    # A comment shows the file is left as it is when nothing changes.
    commented = f"# Kept as written.\n{cli.config_file.read_text(encoding='utf-8')}"
    cli.config_file.write_text(commented, encoding="utf-8")
    terminal.stdin = True
    result = cli.invoke(["config"], input="\n\n\n")
    assert result.exit_code == 0, result.output
    assert cli.config_file.read_text(encoding="utf-8") == commented
    # The only workspace is chosen without asking for a provider.
    assert "Provider" not in result.output
    assert "C0123456789, project-*" in result.stderr
    assert saved_settings(cli.config_dir) == settings
    assert "Exclude        protected" in result.stdout
    assert pins.read_text(encoding="utf-8") == "version: 1\nworkspaces: {}\n"
    assert_private(result)

    result = cli.invoke(
        ["--output-format", "json", "config", "add", "exclude", "protected"]
    )
    assert result.exit_code == 0, result.output
    payload = json_output(result)
    assert (payload["inclusions"], payload["exclusions"]) == (2, 1)
    assert saved_settings(cli.config_dir).include == settings.include


@pytest.mark.parametrize("saved_list", ["include", "exclude"])
@pytest.mark.parametrize(
    ("reference", "displayed"),
    [
        ("room\x1b[2J", r"room\x1b[2J"),
        ("[bold]room[/bold]\x1b[2J", r"[bold]room[/bold]\x1b[2J"),
        ("room\u202eabc\u202c", r"room\u202eabc\u202c"),
        ("room\ud800", r"room\ud800"),
    ],
)
def test_config_escapes_saved_prompt_defaults_without_rewriting_them(
    *, terminal, cli, served, saved_list, reference, displayed
):
    if saved_list == "include":
        seed_workspace(cli.config_dir, include=[reference])
    else:
        seed_workspace(cli.config_dir, exclude=(reference,))
    # A comment shows the file is left as it is when nothing changes.
    commented = f"# Kept as written.\n{cli.config_file.read_text(encoding='utf-8')}"
    cli.config_file.write_text(commented, encoding="utf-8")
    terminal.stdin = True
    result = cli.invoke(["config"], input="\n\n\n")
    assert result.exit_code == 0, result.output
    assert cli.config_file.read_text(encoding="utf-8") == commented
    # Shown escaped at the prompt and in the report, and saved as it was.
    assert displayed in result.stderr
    assert displayed in result.stdout
    assert reference not in result.output
    assert getattr(saved_settings(cli.config_dir), saved_list) == (reference,)
    assert served.calls == []
    assert_private(result)


def test_config_rejects_blank_channel_without_writes(cli, served):
    original = seeded_files(cli.config_dir)
    result = cli.invoke(["config", "add", "include", " "])
    assert result.exit_code != 0
    assert_nothing_written(cli, served, original)


def test_config_reloads_latest_settings_before_save(
    *, terminal, cli, served, monkeypatch
):
    seed_workspace(cli.config_dir)
    terminal.stdin = True

    # Another command edits config.yaml while each prompt waits; no seam runs
    # code there, so the prompt is replaced.
    answers = iter(["new-channel", "", ""])

    def prompt(label, **kwargs):
        config = load_config(cli.config_file)
        config = upsert_workspace(
            config, FAKE, "added", settings=WorkspaceConfig(include=("side",))
        )
        save_config(cli.config_file, config)
        return next(answers)

    monkeypatch.setattr(config_command, "read_answer", prompt)
    result = cli.invoke(["config"])
    assert result.exit_code == 0, result.output
    assert saved_settings(cli.config_dir).include == ("old-channel", "new-channel")
    assert saved_timeout(cli.config_dir) == 14  # The saved timeout is kept.
    assert "added" in load_config(cli.config_file).providers[FAKE].workspaces
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("command", [["config", "clear", "exclude"], ["auth", "check"]])
def test_malformed_config_error_hides_raw_values_and_paths(cli, served, command):
    cli.config_dir.mkdir(parents=True)
    cli.config_file.write_text(f"version: 1\nproviders: {TOKEN}\n", encoding="utf-8")
    original = cli.config_file.read_bytes()
    result = cli.invoke(command)
    assert result.exit_code == 2
    assert "Invalid YAML" in result.output
    assert str(cli.config_file) not in result.output
    assert cli.config_file.read_bytes() == original
    assert served.calls == []
    assert_private(result)


def test_config_credential_store_moves_saved_credentials_locally(
    cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    secrets_file = credentials_path(cli.config_dir)
    config_before = cli.config_file.read_bytes()
    result = cli.invoke(
        ["--output-format", "json", "config", "set", "credential-store", "keychain"]
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["credential_store"] == "keychain"
    assert saved_store(cli.config_dir) == "keychain"
    assert fake_keychain.entries
    assert OLD_TOKEN not in secrets_file.read_text(encoding="utf-8")
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    assert cli.config_file.read_bytes() == config_before

    result = cli.invoke(["config", "set", "credential-store", "file"])
    assert result.exit_code == 0, result.output
    assert "credentials.yaml" in result.stdout
    assert "OS keychain" not in result.stdout
    assert saved_store(cli.config_dir) == "file"
    assert fake_keychain.entries == {}
    assert secrets_file.stat().st_mode & 0o777 == 0o600
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    assert served.calls == []
    assert_private(result)


def test_moving_the_credentials_needs_no_inclusions(cli, served, fake_keychain):
    # A workspace that was signed in to and not configured yet has none.
    seed_workspace(cli.config_dir, include=[])
    config_before = cli.config_file.read_bytes()
    result = cli.run(
        "config", "set", "credential-store", "keychain", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert saved_store(cli.config_dir) == "keychain"
    assert saved_settings(cli.config_dir).include == ()
    assert cli.config_file.read_bytes() == config_before


def test_a_refused_edit_leaves_the_credential_store_untouched(
    cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    (cli.config_dir / "pins.yaml").write_text(
        "version: 1\nworkspaces: [\n", encoding="utf-8"
    )
    before = saved_files(cli.config_dir)
    result = cli.run(
        "config", "set", "credential-store", "keychain", output_format="json"
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "invalid_configuration"
    assert fake_keychain.entries == {}
    assert saved_store(cli.config_dir) == "file"
    assert saved_files(cli.config_dir) == before


@pytest.mark.parametrize("saved", ["signed-in", "not-yet", "chosen-before"])
def test_config_credential_store_keychain_fails_closed_when_unavailable(
    *, cli, served, fake_keychain, saved
):
    # Without a sign-in yet, choosing the keychain still requires one to
    # exist, also where it was chosen before on a machine that had one.
    choose_keychain = [
        "--output-format",
        "json",
        "config",
        "set",
        "credential-store",
        "keychain",
    ]
    if saved == "signed-in":
        seed_workspace(cli.config_dir)
    else:
        replace_config_with_workspace(cli.config_dir, FAKE, include=("general",))
    if saved == "chosen-before":
        assert cli.invoke(choose_keychain).exit_code == 0
        assert saved_store(cli.config_dir) == "keychain"
    fake_keychain.available = False
    original = saved_files(cli.config_dir)
    result = cli.invoke(choose_keychain)
    assert result.exit_code == 2, result.output
    assert "unavailable" in json_output(result)["error"]["message"]
    assert saved_files(cli.config_dir) == original


def test_a_failed_keychain_read_while_moving_credentials_changes_nothing(
    cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    result = cli.invoke(
        ["--output-format", "json", "config", "set", "credential-store", "keychain"]
    )
    assert result.exit_code == 0, result.output
    entries = dict(fake_keychain.entries)
    original = saved_files(cli.config_dir)

    def fail_once(locator: str) -> None:
        # The first read fails briefly; a later one would succeed.
        fake_keychain.on_get = None
        raise RuntimeError(f"backend hiccup {OLD_TOKEN}")

    fake_keychain.on_get = fail_once
    result = cli.invoke(
        ["--output-format", "json", "config", "set", "credential-store", "file"]
    )
    assert result.exit_code == 2, result.output
    assert "Reading the OS keychain failed" in result.stdout
    assert fake_keychain.entries == entries
    assert saved_files(cli.config_dir) == original
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}
    assert_private(result)


def test_config_json_reports_an_unreadable_previous_store_as_a_warning(
    cli, served, fake_keychain
):
    seed_workspace(cli.config_dir, store="keychain")
    ((service, locator),) = fake_keychain.entries
    fake_keychain.available = False
    result = cli.invoke(
        ["--output-format", "json", "config", "set", "credential-store", "file"]
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["status"] == "configured"
    assert data["credential_store"] == "file"
    assert data["warning"]["code"] == "credentials_unavailable"
    assert "run 'scorch auth login'" in data["warning"]["message"]
    # The record no longer names the entry, so the warning does, to delete it
    # where that keychain is.
    assert locator not in credentials_path(cli.config_dir).read_text(encoding="utf-8")
    assert f"'{service}'" in data["warning"]["message"]
    assert f"'{locator}'" in data["warning"]["message"]
    assert_private(result)


def test_a_keychain_gone_from_this_machine_names_a_way_back_that_works(
    terminal, cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    cli.invoke(["config", "set", "credential-store", "keychain"])
    fake_keychain.available = False
    checked = cli.invoke(["--output-format", "json", "auth", "check"])
    assert checked.exit_code == 2, checked.output
    message = json_output(checked)["error"]["message"]
    assert "scorch config set credential-store file" in message
    # Following the advice: move the store, then sign in again.
    moved = cli.invoke(["config", "set", "credential-store", "file"])
    assert moved.exit_code == 0, moved.output
    terminal.stdin = True
    signed_in = cli.run(
        "auth", "login", "--method", "token", input=f"{TOKEN}\n{COOKIE}\n"
    )
    assert signed_in.exit_code == 0, signed_in.output
    assert saved_store(cli.config_dir) == "file"
    assert_private(signed_in)


def test_choosing_a_store_before_signing_in_warns_about_nothing(cli, served):
    replace_config_with_workspace(cli.config_dir, FAKE, include=("general",))
    for store_name in ("file", "file", "keychain"):
        result = cli.invoke(
            ["--output-format", "json", "config", "set", "credential-store", store_name]
        )
        assert result.exit_code == 0, result.output
        data = json_output(result)
        assert data["credential_store"] == store_name
        assert "warning" not in data


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("timeout", "0", "timeout must be a finite positive number."),
        ("timeout", "abc", "timeout must be a finite positive number."),
        ("timeout", "nan", "timeout must be a finite positive number."),
        ("timeout", "inf", "timeout must be a finite positive number."),
        ("credential-store", "bogus", "credential-store must be auto, keychain, "),
    ],
)
def test_malformed_config_values_are_usage_errors_like_root_options(
    *, cli, served, option, value, message
):
    seed_workspace(cli.config_dir)
    before = saved_files(cli.config_dir)
    result = cli.invoke(["--output-format", "json", "config", "set", option, value])
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "usage_error"
    assert error["message"].startswith(message)
    assert value not in error["message"]
    assert saved_files(cli.config_dir) == before


@pytest.mark.parametrize(
    ("list_name", "removes", "never"),
    [
        ("include", ("config remove include", "config set include"), "config clear"),
        ("exclude", ("config remove exclude", "config clear exclude"), "config set"),
    ],
)
def test_advice_names_only_the_changes_a_list_takes(
    terminal, cli, served, list_name, removes, never
):
    # A change may not leave a workspace that has inclusions without any, so
    # the advice for inclusions never names clearing them.
    seed_workspace(cli.config_dir, include=("general",), exclude=("random",))
    blank = cli.run("config", "add", list_name, " ", output_format="json")
    advice = json_output(blank)["error"]["message"]
    terminal.stdin = True
    prompted = cli.run("config", output_format="table", input="\n\n")
    assert prompted.exit_code == 0, prompted.output
    kept = next(
        line
        for line in unwrapped(prompted.stderr).split("Saved ")
        if line.startswith(LIST_ENTRIES[list_name])
    )
    for said in (advice, kept):
        assert all(remove in said for remove in removes), said
        assert never not in said, said


@pytest.mark.parametrize(
    ("args", "status"),
    [
        (("add", "include", "general"), "unchanged"),
        (("remove", "exclude", "random"), "configured"),
        (("set", "credential-store", "file"), "unchanged"),
        (("set", "credential-store", "keychain"), "configured"),
    ],
    ids=["saved-entry", "removal", "same-store", "other-store"],
)
def test_a_change_that_changes_nothing_says_so(cli, served, args, status):
    seed_workspace(cli.config_dir, include=("general",), exclude=("random",))
    before = saved_files(cli.config_dir)
    result = cli.run("config", *args, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == status
    assert (saved_files(cli.config_dir) == before) == (status == "unchanged")


@pytest.mark.parametrize("store", ["keychain", "auto"])
def test_choosing_the_keychain_that_holds_the_sign_in_rewrites_nothing(
    *, cli, served, fake_keychain, store
):
    # The entry the keychain holds stays the one credentials.yaml names.
    seed_workspace(cli.config_dir, store="keychain")
    before = saved_files(cli.config_dir)
    entries = dict(fake_keychain.entries)
    result = cli.run("config", "set", "credential-store", store, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "unchanged"
    assert saved_files(cli.config_dir) == before
    assert fake_keychain.entries == entries


def test_the_panel_of_an_unchanged_workspace_says_nothing_changed(cli, served):
    seed_workspace(cli.config_dir, include=("general",))
    result = cli.run("config", "add", "include", "general", output_format="table")
    assert result.exit_code == 0, result.output
    assert "Workspace unchanged" in result.stdout
    assert "Workspace configured" not in result.stdout


@pytest.mark.parametrize(("given", "shown"), [("14", "14"), ("2.5", "2.5")])
def test_a_timeout_is_written_as_given(cli, given, shown):
    # Whole seconds read as whole seconds everywhere, never 14.0.
    saved = cli.run("config", "set", "timeout", given, workspace=None)
    assert saved.exit_code == 0, saved.output
    assert f"timeout: {shown}\n" in cli.config_file.read_text(encoding="utf-8")
    read = cli.run("config", "get", "timeout", workspace=None, output_format="json")
    assert f'"value": {shown}' in read.stdout
    table = cli.run("config", "get", "timeout", workspace=None, output_format="table")
    assert table.stdout == f"{shown}\n"


def test_the_default_timeout_reads_as_whole_seconds(cli):
    result = cli.run("config", "get", "timeout", workspace=None, output_format="json")
    assert '"value": 30,' in result.stdout


PLANTED = ("planted-inclusion", "planted-exclusion")


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_change_names_the_saved_references_only_in_the_table(
    cli, served, output_format
):
    # A change's report is an outcome, which a script may save: its JSON
    # counts the lists without naming them, and names only the exclusions it
    # removed, so a script sees exactly which protection went.
    seed_workspace(cli.config_dir)
    included, excluded = PLANTED
    outputs = [
        cli.run("config", *change, output_format=output_format)
        for change in (
            ("add", "include", included),
            ("add", "exclude", excluded),
            ("remove", "exclude", excluded),
        )
    ]
    assert all(result.exit_code == 0 for result in outputs), outputs
    if output_format == "table":
        assert all(name in outputs[1].output for name in PLANTED)
        assert f"No longer excluded: {excluded}" in unwrapped(outputs[2].stdout)
    else:
        printed = "".join(result.output for result in outputs[:2])
        assert not [name for name in PLANTED if name in printed]
        assert json_output(outputs[1])["exclusions"] == 1
        assert json_output(outputs[2])["removed_exclusions"] == [excluded]
        assert included not in outputs[2].output


@pytest.mark.parametrize(
    ("query", "named"),
    [
        (("show",), PLANTED),
        (("list",), PLANTED),
        (("get", "include"), PLANTED[:1]),
        (("get", "exclude"), PLANTED[1:]),
    ],
)
def test_a_configuration_query_repeats_the_references_as_saved(
    cli, served, query, named
):
    # A query asks for what config.yaml holds, so its JSON gives it as saved.
    seed_workspace(cli.config_dir, include=[PLANTED[0]], exclude=(PLANTED[1],))
    result = cli.run("config", *query, output_format="json")
    assert result.exit_code == 0, result.output
    assert tuple(name for name in PLANTED if name in result.stdout) == named
