"""Python run in a fresh process, for what one test process cannot show."""

import os
import subprocess
import sys
from collections.abc import Mapping


def run_python(
    *args: str,
    environment: Mapping[str, str | None] | None = None,
    timeout: float = 10,
) -> subprocess.CompletedProcess[str]:
    """This interpreter run with ``args``, importing what the tests import.

    ``environment`` changes the inherited variables: a ``None`` value removes one.
    """
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    for name, value in (environment or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )
