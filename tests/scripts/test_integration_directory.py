"""The live suite runs only in its own marked directory, one run at a time."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from integration import directory
from scorch.cli.config import (
    ConfigError,
    ScorchConfig,
    WorkspaceConfig,
    config_file,
    load_config,
    save_config,
    select_workspace,
    upsert_workspace,
)
from scorch.cli.pins import pins_path


@pytest.fixture
def real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = tmp_path / "scorch"
    path.mkdir()
    return path


def test_the_real_configuration_directory_is_always_refused(real: Path):
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.initialize(real)
    (real / directory.MARKER).touch()
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.claim(real)
    # Also when reached through another path.
    link = real.parent / "link"
    link.symlink_to(real)
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.claim(link)


def test_the_directory_scorch_config_dir_names_is_refused_too(
    real: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    chosen = tmp_path / "elsewhere"
    chosen.mkdir()
    (chosen / directory.MARKER).touch()
    monkeypatch.setenv("SCORCH_CONFIG_DIR", str(chosen))
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.initialize(chosen)
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.claim(chosen)
    # The default stays refused.
    with pytest.raises(ConfigError, match="real configuration directory"):
        directory.refuse_real(real)


def test_an_unmarked_directory_is_refused(real: Path, tmp_path: Path):
    other = tmp_path / "someones-settings"
    other.mkdir()
    with pytest.raises(ConfigError, match="--init"):
        directory.claim(other)


_HOLD = """
import sys
from pathlib import Path

from integration import directory

directory.claim(Path(sys.argv[1]))
print("held", flush=True)
sys.stdin.read()
"""


def test_one_run_at_a_time_and_a_dead_run_frees_the_directory(
    real: Path, tmp_path: Path
):
    suite = directory.default_directory()
    directory.initialize(suite)
    # A real child process holds the lock; it opens no socket.
    with subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(suite)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=Path(__file__).resolve().parents[2],
    ) as holder:
        assert holder.stdout is not None
        try:
            assert holder.stdout.readline() == "held\n"
            with pytest.raises(directory.AnotherRunError):
                directory.claim(suite)
        finally:
            holder.kill()
            holder.wait()
    os.close(directory.claim(suite))


def test_a_run_starts_by_clearing_protections_and_pins(real: Path):
    suite = directory.default_directory()
    directory.initialize(suite)
    config = upsert_workspace(
        ScorchConfig(),
        "slack",
        "lab",
        settings=WorkspaceConfig(include=("general",), exclude=("C0OLDRUN1",)),
    )
    config = upsert_workspace(
        config, "slack", "setup", settings=WorkspaceConfig(include=("general",))
    )
    save_config(config_file(suite), config)
    pins_path(suite).write_text("version: 1\nworkspaces: {}\n")
    directory.reset(suite, select_workspace(config, "slack", "lab"))
    after = load_config(config_file(suite))
    assert select_workspace(after, "slack", "lab").settings.exclude == ()
    assert select_workspace(after, "slack", "lab").settings.include == ("general",)
    assert not pins_path(suite).exists()


@pytest.mark.parametrize("name", ["config.yaml", "credentials.yaml", "pins.yaml"])
def test_a_suite_directory_with_a_linked_file_is_refused(real: Path, name: str):
    # Saving config.yaml follows links (for dotfiles): a linked file would let
    # the suite edit the real settings it points to.
    suite = directory.default_directory()
    directory.initialize(suite)
    config = upsert_workspace(
        ScorchConfig(),
        "slack",
        "lab",
        settings=WorkspaceConfig(include=("general",), exclude=("C0KEEP001",)),
    )
    save_config(config_file(real), config)
    (real / name).touch(exist_ok=True)
    (suite / name).symlink_to(real / name)
    before = config_file(real).read_bytes()
    with pytest.raises(ConfigError, match="is a link"):
        directory.claim(suite)
    assert config_file(real).read_bytes() == before
    # The refused run released the lock.
    (suite / name).unlink()
    os.close(directory.claim(suite))
