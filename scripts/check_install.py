"""Check built Python archives with pip in fresh environments, outside the checkout.

Installation may download runtime and build dependencies. CLI probes stay local and
never use credentials or contact a chat provider.
"""

import argparse
import json
import os
import subprocess
import tempfile
import venv
from collections.abc import Sequence
from pathlib import Path

# The CLI's exit status for a configuration error (docs/cli.md#errors-and-exit-codes).
_CONFIGURATION_ERROR = 2
# A preview that needs a saved workspace, which the probe's missing
# configuration directory has none of.
_PREVIEW = ("messages", "delete", "--preview", "--all-dates")


def check_install(artifact: Path, work: Path) -> None:
    environment = work / "venv"
    venv.EnvBuilder(with_pip=True).create(environment)
    python = environment / "bin/python"
    scorch = environment / "bin/scorch"
    # Nothing from the checkout's Python, and none of the developer's Scorch
    # settings, such as SCORCH_OUTPUT_FORMAT, which would change what the
    # probes see. This script runs outside the checkout's packages, so it
    # cannot share integration.support.scorch_variables.
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in {"PYTHONPATH", "PYTHONHOME"} and not name.startswith("SCORCH_")
    }
    pip = [
        str(python),
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--no-input",
        "--disable-pip-version-check",
        "--cache-dir",
        str(work / "pip-cache"),
    ]
    subprocess.run(
        [*pip, "install", str(artifact)],
        cwd=work,
        env=env,
        check=True,
        timeout=180,
    )
    subprocess.run(
        [*pip, "check"],
        cwd=work,
        env=env,
        check=True,
        timeout=30,
    )
    for arguments in (("--help",), ("messages", "delete", "--help")):
        subprocess.run(
            [str(scorch), *arguments],
            cwd=work,
            env=env,
            check=True,
            timeout=30,
        )
    report = subprocess.run(
        [str(scorch), "--config-dir", str(work / "missing"), *_PREVIEW],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if report.returncode != _CONFIGURATION_ERROR or report.stderr:
        raise RuntimeError("Installed CLI did not return a quiet configuration error")
    if (
        json.loads(report.stdout).get("error", {}).get("code")
        != "invalid_configuration"
    ):
        raise RuntimeError("Installed CLI did not return the expected JSON report")
    print(f"Verified pip installation: {artifact.name}")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", nargs="+", type=Path)
    args = parser.parse_args(argv)
    for artifact in args.artifacts:
        with tempfile.TemporaryDirectory(prefix="scorch-package-check-") as temporary:
            check_install(artifact.resolve(strict=True), Path(temporary))


if __name__ == "__main__":
    main()
