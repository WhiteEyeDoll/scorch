"""The live suite's own configuration directory, kept apart from the user's.

The suite runs against a dedicated directory (by default a sibling of the
real one, ``scorch-integration``) whose aliases are signed in there directly.
Commands renew their tokens in place, as they would anywhere, so nothing is
copied or written back. The suite edits that directory's settings and pins
freely, so it refuses any directory that is not marked as disposable or
whose saved files are links, and always refuses the user's real
configuration directory.

One run uses the directory at a time: the marker file is locked for the run,
and the kernel frees the lock if the run dies. A run starts by clearing what
a killed run may have left behind: the tested alias's saved exclusions and
the directory's pins.
"""

import fcntl
import os
import re
from pathlib import Path

from scorch.application.config import (
    CONFIG_FILENAME,
    ConfigError,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    default_config_dir,
    directory_lock,
    load_config,
    save_config,
    upsert_workspace,
)
from scorch.application.credentials import CREDENTIALS_FILENAME
from scorch.application.pins import PINS_FILENAME, pins_path

TAG = re.compile(r"[a-z0-9][a-z0-9-]{0,19}")
MARKER = ".scorch-integration"


class AnotherRunError(RuntimeError):
    """Another live run is using the directory."""


def default_directory() -> Path:
    """The suite's default directory, beside the real configuration directory."""
    return default_config_dir().with_name("scorch-integration")


def initialize(path: Path) -> None:
    """Create a private directory and mark it as the suite's to edit."""
    refuse_real(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (path / MARKER).touch(mode=0o600, exist_ok=True)


def refuse_real(path: Path) -> None:
    """Refuse the user's real configuration directory, by any path.

    That is the default one and the one SCORCH_CONFIG_DIR names, which the
    CLI's --config-dir reads. The runner checks before it starts the suite,
    because it clears Scorch's variables from the suite's environment.
    """
    real = [default_config_dir()]
    if named := os.environ.get("SCORCH_CONFIG_DIR"):
        real.append(Path(named))
    if path.resolve() in {directory.resolve() for directory in real}:
        raise ConfigError(
            "This is your real configuration directory, which the live suite "
            "never uses; pass --config-dir with a directory set up for it."
        )


def claim(path: Path) -> int:
    """Lock a marked directory for this run; returns the descriptor to close.

    Refuses the real configuration directory, an unmarked directory, and a
    directory another run holds.
    """
    refuse_real(path)
    marker = path / MARKER
    try:
        descriptor = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        raise ConfigError(
            f"{path} is not set up for the live suite; run "
            "'python -m scripts.integration_tests --init' for it first."
        ) from None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Checked under the lock, so no other suite run changes it meanwhile.
        _refuse_links(path)
    except BlockingIOError:
        os.close(descriptor)
        raise AnotherRunError(
            "Another live run is using this configuration directory."
        ) from None
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _refuse_links(path: Path) -> None:
    """Refuse a suite directory whose saved files are links.

    Saving config.yaml follows a link (for dotfiles), so a linked file would
    let the suite's reset and its config calls edit the file it points
    to, possibly the user's real settings.
    """
    for name in (CONFIG_FILENAME, CREDENTIALS_FILENAME, PINS_FILENAME):
        if (path / name).is_symlink():
            raise ConfigError(
                f"{name} in the live suite's directory is a link; the suite "
                "edits that file, so it must be the directory's own."
            )


def reset(path: Path, selection: WorkspaceSelection) -> None:
    """Clear what a killed run may have left: exclusions and pins.

    Saved exclusions and pins name channels of earlier runs; stale pins would
    stop every command, and stale exclusions may name archived channels.
    """
    with directory_lock(path):
        pins_path(path).unlink(missing_ok=True)
        config = load_config(config_file(path))
        settings = WorkspaceConfig(include=selection.settings.include)
        save_config(
            config_file(path),
            upsert_workspace(
                config, selection.provider, selection.workspace, settings=settings
            ),
        )
