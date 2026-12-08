import os
import stat
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import pytest
import yaml
from pydantic import ValidationError

from scorch.cli.codes import EXIT_STATUS
from scorch.cli.config import (
    ConfigError,
    ScorchConfig,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    default_config_dir,
    load_config,
    save_config,
    select_workspace,
    upsert_workspace,
)
from scorch.cli.pins import WorkspacePins, load_pins, save_pins
from tests.support.cli_harness import CliHarness, json_output
from tests.support.fake import FAKE
from tests.support.secrets import TOKEN, assert_sanitized


def _replaced(
    config: ScorchConfig, settings: WorkspaceConfig, workspace: str = "work"
) -> ScorchConfig:
    """``config`` with one fake workspace's settings swapped in unvalidated."""
    provider = config.providers[FAKE]
    workspaces = {**provider.workspaces, workspace: settings}
    providers = {
        **config.providers,
        FAKE: provider.model_copy(update={"workspaces": workspaces}),
    }
    return config.model_copy(update={"providers": providers})


def document():
    return ScorchConfig.model_validate(
        {
            "version": 1,
            "timeout": 10,
            "providers": {
                FAKE: {
                    "workspaces": {
                        "work": {
                            "include": ["room/general"],
                            "exclude": ["room/protected"],
                        },
                        "personal": {
                            "include": ["random"],
                        },
                    }
                },
                "another": {
                    "workspaces": {
                        "lab": {
                            "include": ["!room:example.org"],
                            "exclude": ["!protected:example.org"],
                        },
                    }
                },
            },
        }
    )


def test_yaml_roundtrip_multiple_providers_and_workspaces(tmp_path):
    path = config_file(tmp_path)
    config = document()
    save_config(path, config)
    loaded = load_config(path)
    assert loaded == config
    saved = yaml.safe_load(path.read_text())["providers"][FAKE]["workspaces"]
    # The portable file holds settings only; sign-in records live elsewhere.
    assert saved["work"] == {
        "include": ["room/general"],
        "exclude": ["room/protected"],
    }


@pytest.mark.parametrize(
    "extra",
    [f"credentials:\n          token: {TOKEN}\n", "timeout: 10\n"],
    ids=["credentials", "timeout"],
)
def test_a_workspace_holds_neither_credentials_nor_a_timeout(tmp_path, extra):
    # Credentials live in their own file, and one timeout serves every workspace.
    path = config_file(tmp_path)
    path.write_text(
        "version: 1\nproviders:\n  fake:\n    workspaces:\n      work:\n"
        f"        include: [general]\n        {extra}"
    )
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert TOKEN not in str(caught.value)
    # The likeliest cause of a rejected file is named first.
    assert "unknown or misspelled keys" in str(caught.value)


def test_workspace_settings_preserve_unicode_opaque_channels_and_deduplicate():
    config = WorkspaceConfig.model_validate(
        {
            "include": [" #一般 ", "!room:example.org", "#一般"],
            "exclude": [" 保護* ", "!keep:example.org", "保護*", "one,two"],
        }
    )
    assert config.include == ("#一般", "!room:example.org")
    assert config.exclude == ("保護*", "!keep:example.org", "one,two")


def test_the_request_timeout_is_saved_once_for_every_workspace(tmp_path):
    path = tmp_path / "config.yaml"
    config = document()
    assert config.timeout == 10.0
    for name in ("work", "personal"):
        assert select_workspace(config, name).request_timeout == 10.0
    save_config(path, config)
    saved = yaml.safe_load(path.read_text())
    assert saved["timeout"] == 10.0
    assert all(
        "timeout" not in workspace
        for workspace in saved["providers"][FAKE]["workspaces"].values()
    )
    assert load_config(path) == config


def test_a_theme_written_by_hand_survives_every_save(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "version: 1\ntheme: light\nproviders:\n  fake:\n    workspaces:\n"
        "      work:\n        include: [room]\n"
    )
    config = load_config(path)
    assert config.theme == "light"
    save_config(
        path,
        upsert_workspace(
            config, FAKE, "personal", settings=WorkspaceConfig(include=("other",))
        ),
    )
    assert yaml.safe_load(path.read_text())["theme"] == "light"
    # None stays out of the file, as the timeout does.
    save_config(path, ScorchConfig())
    assert "theme" not in yaml.safe_load(path.read_text())


@pytest.mark.parametrize("theme", ["blue", "", "Dark", True, 1])
def test_an_unknown_theme_is_refused_without_echoing_it(tmp_path, theme):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "theme": theme}))
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert "theme" in str(caught.value)
    assert "blue" not in str(caught.value)


def test_a_config_without_exclusions_loads_empty_ones_and_saves_none(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "version: 1\nproviders:\n  fake:\n    workspaces:\n"
        "      work:\n        include: [room]\n"
        "      personal:\n        include: [other]\n"
    )
    config = load_config(path)
    work = select_workspace(config, "work").settings
    personal = select_workspace(config, "personal").settings
    assert work.exclude == personal.exclude == ()
    config = upsert_workspace(
        config,
        FAKE,
        "work",
        settings=WorkspaceConfig(include=work.include, exclude=("!opaque:protected",)),
    )

    save_config(path, config)
    saved = yaml.safe_load(path.read_text())["providers"][FAKE]["workspaces"]
    assert saved["work"]["exclude"] == ["!opaque:protected"]
    # An empty list is left out of the file.
    assert "exclude" not in saved["personal"]
    assert load_config(path) == config


def test_upsert_preserves_every_other_workspace_without_mutating_original():
    original = document()
    settings = WorkspaceConfig(include=("new-room",))
    changed = upsert_workspace(original, FAKE, "work", settings=settings)
    assert select_workspace(original, "work").settings.include == ("room/general",)
    assert select_workspace(changed, "work").settings == settings
    # The shared timeout is kept unless a new one is given.
    assert changed.timeout == original.timeout == 10.0
    retimed = upsert_workspace(original, FAKE, "work", settings=settings, timeout=12)
    assert retimed.timeout == 12.0
    assert select_workspace(changed, "personal") == select_workspace(
        original, "personal"
    )


def test_an_alias_is_saved_under_one_provider_only(tmp_path):
    # A workspace is selected by its alias alone.
    with pytest.raises(ConfigError):
        upsert_workspace(document(), "another", "work", settings=WorkspaceConfig())
    path = tmp_path / "config.yaml"
    data = document().model_dump(mode="json")
    data["providers"]["another"]["workspaces"]["work"] = {"include": ["room"]}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(ConfigError, match="each alias under one provider only"):
        load_config(path)


def test_new_provider_workspace_can_be_saved_without_being_registered(tmp_path):
    config = upsert_workspace(
        ScorchConfig(), "future", "my-work", settings=WorkspaceConfig()
    )
    path = tmp_path / "config.yaml"
    save_config(path, config)
    selected = select_workspace(load_config(path), None)
    assert (selected.provider, selected.workspace) == ("future", "my-work")
    assert selected.settings.include == ()
    assert selected.settings.exclude == ()


@pytest.mark.parametrize(
    ("provider", "workspace"),
    [
        ("../fake", "work"),
        ("FAKE", "work"),
        (FAKE, "../work"),
        (FAKE, "work/private"),
        (FAKE, ""),
    ],
)
def test_invalid_names_are_rejected_without_echoing_values(provider, workspace):
    with pytest.raises(ConfigError) as caught:
        upsert_workspace(
            ScorchConfig(), provider, workspace, settings=WorkspaceConfig()
        )
    assert "../" not in str(caught.value)


@pytest.mark.parametrize(
    "payload",
    [
        {"timeout": 0},
        {"timeout": -1},
        {"timeout": float("inf")},
        {"timeout": float("nan")},
        {"timeout": True},
        {"timeout": "30"},
        {"include": "general"},
        {"include": [""]},
        {"include": [123]},
        # A channel entry is a plain string, never a record or a blank one.
        {"include": [{"id": "C1", "name": "general"}]},
        {"include": [None]},
        {"include": [" "]},
        {"exclude": None},
        {"exclude": "protected"},
        {"exclude": {"protected"}},
        {"exclude": [""]},
        {"exclude": [" \t "]},
        {"exclude": [TOKEN, 123]},
        {"exclude": [False]},
        {"typo": TOKEN},
    ],
)
def test_workspace_validation_errors_do_not_echo_secret_inputs(payload):
    with pytest.raises(ValidationError) as caught:
        WorkspaceConfig.model_validate(payload)
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize("version", [0, 2, True, "1", None])
def test_unsupported_or_ambiguous_version_is_rejected(version):
    with pytest.raises(ValidationError):
        ScorchConfig.model_validate({"version": version})


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "secret-value",
        "[unterminated",
        "version: 2\n",
        "version: true\n",
        "version: 1\nunknown: private-token-do-not-print\n",
        (
            "providers:\n  fake:\n    workspaces:\n      work:\n"
            "        credentials:\n          token: 123\n"
        ),
        "version: 1\ntimeout: .nan\n",
        "version: 1\n---\nversion: 1\n",
        "? [unhashable, key]\n: value\n",
    ],
)
def test_invalid_yaml_is_sanitized(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert TOKEN not in str(caught.value)


def test_a_custom_yaml_tag_is_refused_without_running(tmp_path):
    # The tag would create this directory if any loader ran it.
    ran = tmp_path / "ran"
    path = tmp_path / "config.yaml"
    path.write_text(f"!!python/object/apply:os.mkdir ['{ran}']")
    with pytest.raises(ConfigError):
        load_config(path)
    assert not ran.exists()


@pytest.mark.parametrize(
    "text",
    [
        "version: 1\nversion: 1\n",
        "providers:\n  fake: {}\n  fake: {}\n",
        (
            "providers:\n  fake:\n    workspaces:\n      work:\n"
            "        credentials:\n          token: first\n          token: second\n"
        ),
    ],
)
def test_duplicate_yaml_keys_are_not_silently_overwritten(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    with pytest.raises(ConfigError, match="Duplicate keys"):
        load_config(path)


def test_missing_config_is_empty_only_when_explicitly_allowed(tmp_path):
    path = tmp_path / "missing.yaml"
    assert load_config(path, missing_ok=True) == ScorchConfig()
    with pytest.raises(ConfigError, match="scorch auth"):
        load_config(path)
    assert not path.exists()


def test_read_failures_and_non_utf8_are_sanitized(tmp_path):
    with pytest.raises(ConfigError, match="Cannot read"):
        load_config(tmp_path)
    path = tmp_path / "config.yaml"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match="Cannot read"):
        load_config(path)


def test_utf8_bom_and_comments_are_accepted(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("\ufeff# Editable config\nversion: 1\nproviders: {}\n")
    assert load_config(path) == ScorchConfig()


def test_new_directory_and_saved_file_have_private_permissions(tmp_path):
    path = tmp_path / "private" / "config.yaml"
    save_config(path, document())
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(path.parent.glob(".scorch-*.yaml"))


def test_a_symlinked_config_is_written_through_to_its_target(tmp_path):
    # A dotfiles checkout links config.yaml; saving must keep the link.
    tracked = tmp_path / "dotfiles" / "config.yaml"
    tracked.parent.mkdir()
    tracked.write_text("version: 1\nproviders: {}\n")
    path = tmp_path / "scorch" / "config.yaml"
    path.parent.mkdir()
    path.symlink_to(tracked)
    save_config(path, document())
    assert path.is_symlink()
    assert path.resolve() == tracked
    assert load_config(tracked) == document()
    assert not list(path.parent.glob(".scorch-*.yaml"))


def test_existing_directory_permissions_unchanged_file_permissions_tightened(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("version: 1\n")
    path.chmod(0o644)
    directory_mode = stat.S_IMODE(tmp_path.stat().st_mode)
    save_config(path, document())
    assert stat.S_IMODE(tmp_path.stat().st_mode) == directory_mode
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_failed_atomic_replace_leaves_original_intact_and_removes_temp(
    tmp_path, monkeypatch
):
    path = tmp_path / "config.yaml"
    path.write_text("# Original intact\nversion: 1\n")
    original = path.read_bytes()

    def failed_replace(source: Path, destination: Path) -> Path:
        assert stat.S_IMODE(source.stat().st_mode) == 0o600
        raise OSError(TOKEN)

    # The save renames its temporary file with Path.replace.
    monkeypatch.setattr(Path, "replace", failed_replace)
    with pytest.raises(ConfigError) as caught:
        save_config(path, document())
    assert TOKEN not in str(caught.value)
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".scorch-*.yaml"))


def test_save_persists_the_directory_entry_after_the_atomic_replace(
    tmp_path, monkeypatch
):
    path = tmp_path / "nested" / "config.yaml"
    events = []
    real_replace = Path.replace

    def replace(source: Path, destination: Path) -> Path:
        events.append(("replace", Path(destination)))
        return real_replace(source, destination)

    monkeypatch.setattr(Path, "replace", replace)
    monkeypatch.setattr(
        "scorch.cli.config.sync_directory",
        lambda directory: events.append(("fsync", directory)),
    )
    save_config(path, document())
    assert events == [("replace", path), ("fsync", path.parent)]


def test_failed_directory_sync_is_reported_without_secrets(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"

    def failed_sync(directory):
        raise OSError(TOKEN)

    monkeypatch.setattr("scorch.cli.config.sync_directory", failed_sync)
    with pytest.raises(ConfigError) as caught:
        save_config(path, document())
    assert TOKEN not in str(caught.value)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".scorch-*.yaml"))


def test_invalid_save_does_not_replace_existing_config(tmp_path):
    path = tmp_path / "config.yaml"
    save_config(path, document())
    original = path.read_bytes()
    invalid = document().model_copy(update={"version": 2})
    with pytest.raises(ConfigError):
        save_config(path, invalid)
    assert path.read_bytes() == original


@pytest.mark.parametrize("warning_action", ["always", "error"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"include": [TOKEN, 123]},
        {"timeout": TOKEN},
        {"exclude": [TOKEN, 123]},
    ],
)
def test_malformed_save_is_private_and_preserves_existing_file(
    *,
    tmp_path,
    capsys,
    warning_action: Literal["always", "error"],
    invalid: dict[str, object],
):
    path = tmp_path / "config.yaml"
    original = document()
    save_config(path, original)
    original_bytes = path.read_bytes()
    settings = original.providers[FAKE].workspaces["work"]
    malformed = _replaced(original, settings.model_copy(update=invalid))

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter(warning_action)
        with pytest.raises(ConfigError) as caught:
            save_config(path, malformed)

    assert not recorded
    assert_sanitized(caught.value)
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err
    assert path.read_bytes() == original_bytes
    assert load_config(path) == original
    assert not list(tmp_path.glob(".scorch-*.yaml"))


@pytest.mark.parametrize("warning_action", ["always", "error"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"include": [TOKEN, 123]},
        {"timeout": TOKEN},
        {"exclude": [TOKEN, 123]},
    ],
)
@pytest.mark.parametrize("malformed_config", [False, True], ids=["settings", "config"])
def test_upsert_rejects_malformed_models_without_warnings_or_secret_output(
    *,
    capsys,
    warning_action: Literal["always", "error"],
    invalid: dict[str, object],
    malformed_config: bool,
):
    config = document()
    settings = config.providers[FAKE].workspaces["work"]
    malformed = settings.model_copy(update=invalid)
    if malformed_config:
        # Another workspace: upsert keeps it, and must refuse to.
        config = _replaced(config, malformed, "personal")
    else:
        settings = malformed

    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter(warning_action)
        with pytest.raises(ConfigError) as caught:
            upsert_workspace(config, FAKE, "work", settings=settings)

    assert not recorded
    assert_sanitized(caught.value)
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err


@pytest.mark.usefixtures("homeless")
def test_without_a_home_directory_there_is_no_default():
    with pytest.raises(ConfigError, match="--config-dir"):
        default_config_dir()


@pytest.mark.usefixtures("homeless")
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_command_without_a_home_directory_is_refused_with_a_code(
    monkeypatch, output_format
):
    monkeypatch.delenv("SCORCH_CONFIG_DIR", raising=False)
    result = CliHarness(monkeypatch).invoke(
        ["--output-format", output_format, "config", "show"]
    )
    assert result.exit_code == EXIT_STATUS["invalid_configuration"]
    assert result.exception is None or isinstance(result.exception, SystemExit)
    if output_format == "json":
        assert json_output(result)["error"]["code"] == "invalid_configuration"
    else:
        assert "--config-dir" in result.stderr


def test_xdg_default_is_evaluated_without_creating_directories(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "custom"))
    assert default_config_dir() == tmp_path / "custom" / "scorch"
    assert not (tmp_path / "custom").exists()


@pytest.mark.parametrize("xdg", [None, "", "relative/path"])
def test_unset_empty_or_relative_xdg_uses_home_config(tmp_path, monkeypatch, xdg):
    monkeypatch.setenv("HOME", str(tmp_path))
    if xdg is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", xdg)
    assert default_config_dir() == tmp_path / ".config" / "scorch"
    assert not (tmp_path / ".config").exists()


# Files and a directory others can change could change what a run deletes.

WORK = WorkspaceSelection(
    provider=FAKE, workspace="work", settings=WorkspaceConfig(include=("general",))
)


def _saved_config(directory: Path) -> Callable[[], object]:
    save_config(config_file(directory), document())
    return lambda: load_config(config_file(directory))


def _saved_pins(directory: Path) -> Callable[[], object]:
    save_pins(directory, WORK, WorkspacePins(workspace_id="T1"))
    return lambda: load_pins(directory, WORK)


SAVED = pytest.mark.parametrize(
    ("saved", "name"),
    [(_saved_config, "config.yaml"), (_saved_pins, "pins.yaml")],
    ids=["config", "pins"],
)


@SAVED
@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_a_file_others_can_change_is_refused_and_left_as_it_is(
    tmp_path, saved, name, mode
):
    load = saved(tmp_path)
    path = tmp_path / name
    path.chmod(mode)
    with pytest.raises(ConfigError, match=f"run 'chmod go-w' on {name}") as caught:
        load()
    assert str(tmp_path) not in str(caught.value)
    assert path.stat().st_mode & 0o777 == mode
    # Others may read it: neither file holds credentials.
    path.chmod(0o644)
    load()


@SAVED
@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_a_directory_others_can_change_is_refused(tmp_path, saved, name, mode):
    directory = tmp_path / "scorch"
    directory.mkdir(mode=0o700)
    load = saved(directory)
    directory.chmod(mode)
    try:
        with pytest.raises(ConfigError, match="directory can be changed by other"):
            load()
        assert (directory / name).exists()
    finally:
        directory.chmod(0o700)
    directory.chmod(0o755)
    load()


@SAVED
@pytest.mark.parametrize("owned", ["file", "directory"])
def test_a_file_or_directory_of_another_user_is_refused(
    tmp_path, monkeypatch, saved, name, owned
):
    load = saved(tmp_path)
    path = tmp_path / name if owned == "file" else tmp_path
    # A test cannot create a file owned by another user; the owner check
    # compares with getuid, so the file's owner is made someone else's.
    others = path.stat().st_uid + 1
    real_stat = Path.stat

    def foreign(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        status = real_stat(self, follow_symlinks=follow_symlinks)
        if self != path:
            return status
        fields = list(status)
        fields[stat.ST_UID] = others
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", foreign)
    with pytest.raises(ConfigError, match="belongs to another user"):
        load()


@SAVED
def test_a_file_whose_owner_cannot_be_checked_is_refused(
    tmp_path, monkeypatch, saved, name
):
    load = saved(tmp_path)
    path = tmp_path / name
    real_stat = Path.stat

    def unreadable(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == path:
            raise PermissionError(f"{TOKEN} {path}")
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", unreadable)
    with pytest.raises(ConfigError, match="Cannot check who may use") as caught:
        load()
    assert_sanitized(caught.value)
    assert str(tmp_path) not in str(caught.value)
