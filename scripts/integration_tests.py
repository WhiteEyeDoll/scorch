"""Run the integration suite against a disposable environment.

Usage: uv run python -m scripts.integration_tests --workspace ALIAS
                [--provider NAME] [--config-dir DIR] [--tag TAG]
                [--setup-workspace ALIAS] [--keep]
                [--acknowledge-disposable] [pytest args...]
       uv run python -m scripts.integration_tests --init [--config-dir DIR]

The suite under ``integration/``, every provider's live tests, is excluded from
``uv run pytest`` and needs the socket guard lifted, its own configuration
directory with aliases signed in there, and an explicit acknowledgement that
the environment is disposable: pass ``--acknowledge-disposable`` or set
SCORCH_INTEGRATION_DISPOSABLE=1. Scorch's other variables are cleared from the
suite's environment. ``--init`` creates and marks that directory (by default
``scorch-integration`` beside the real configuration directory); it never
touches the real one.
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from integration.directory import default_directory, initialize, refuse_real
from integration.support import ACKNOWLEDGEMENT, scorch_variables
from scorch.cli.config import ConfigError

ROOT = Path(__file__).resolve().parent.parent


class Call(Protocol):
    """Runs a command to completion; ``subprocess.call``."""

    def __call__(self, args: list[str], *, cwd: Path, env: dict[str, str]) -> int: ...


def main(argv: Sequence[str] | None = None, *, call: Call = subprocess.call) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--workspace", help="Scorch workspace alias to test.")
    parser.add_argument(
        "--provider",
        default=None,
        help="The alias's provider, needed when several have one of that name.",
    )
    parser.add_argument(
        "--config-dir",
        type=Path,
        default=None,
        help="The suite's own configuration directory (default: scorch-integration "
        "beside the real one).",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Create and mark the suite's configuration directory, then exit.",
    )
    parser.add_argument("--tag", default=None, help="Tag for created channel names.")
    parser.add_argument(
        "--setup-workspace",
        default=None,
        help=(
            "Alias of the same person with write access, for the suite's own "
            "setup and seeding (needed when the tested sign-in has only "
            "Scorch's own permissions)."
        ),
    )
    parser.add_argument(
        "--keep", action="store_true", help="Leave what the run created in place."
    )
    parser.add_argument(
        "--acknowledge-disposable",
        action="store_true",
        help="Confirm the environment is disposable (or set the environment variable).",
    )
    options, pytest_args = parser.parse_known_args(argv)
    directory = options.config_dir or default_directory()
    try:
        if options.init:
            initialize(directory)
            print(
                f"Marked {directory} for the live suite. Sign in its aliases with "
                f"'scorch --config-dir {directory} --provider PROVIDER --workspace "
                "NAME auth'."
            )
            return 0
        # The suite cannot see SCORCH_CONFIG_DIR, which is cleared below.
        refuse_real(directory)
    except ConfigError as error:
        parser.error(str(error))
    if not options.workspace:
        parser.error("--workspace is required")
    acknowledged = (
        options.acknowledge_disposable or os.environ.get(ACKNOWLEDGEMENT) == "1"
    )
    if not acknowledged:
        parser.error(
            f"pass --acknowledge-disposable or set {ACKNOWLEDGEMENT}=1; the suite "
            "creates, edits and deletes data in the selected workspace"
        )
    cleared = scorch_variables(os.environ)
    environment = {
        name: value for name, value in os.environ.items() if name not in cleared
    }
    environment[ACKNOWLEDGEMENT] = "1"
    command = [
        sys.executable,
        "-m",
        "pytest",
        str(ROOT / "integration"),
        # Keep strictness; drop the socket guard and coverage, because real
        # services are the point.
        "--override-ini=addopts=--strict-config --strict-markers",
        "-p",
        "no:cacheprovider",
        f"--integration-workspace={options.workspace}",
        *([f"--integration-provider={options.provider}"] if options.provider else []),
        f"--integration-config-dir={directory}",
        *([f"--integration-tag={options.tag}"] if options.tag else []),
        *(
            [f"--integration-setup-workspace={options.setup_workspace}"]
            if options.setup_workspace
            else []
        ),
        *(["--integration-keep"] if options.keep else []),
        *pytest_args,
    ]
    return call(command, cwd=ROOT, env=environment)


if __name__ == "__main__":
    raise SystemExit(main())
