"""Golden output of `pin`, and the pins.yaml it leaves.

Each case compares exit code, stdout, and stderr with one text snapshot, and
a written pins.yaml with a YAML snapshot beside it. See
``tests/support/snapshots`` for how to accept an intended change.
"""

import pytest
from syrupy.assertion import SnapshotAssertion

from tests.support.cli_cleanup import PINS_PATH, merge_workspace_settings
from tests.support.secrets import assert_private
from tests.support.snapshots import YamlSnapshot, render_result

WIDTH = 100
WORK = ["--workspace", "work"]
JSON = ["--output-format", "json"]


@pytest.mark.parametrize(
    ("args", "tty", "saves"),
    [
        pytest.param([*WORK, "pin"], False, False, id="pin-without-terminal"),
        pytest.param([*WORK, "pin"], True, True, id="pin-confirmed"),
        pytest.param([*JSON, *WORK, "pin", "--no-confirm"], False, True, id="pin-json"),
    ],
)
def test_pin_output(
    *,
    terminal,
    workspace_cli,
    served,
    tmp_path,
    snapshot: SnapshotAssertion,
    args,
    tty,
    saves,
) -> None:
    merge_workspace_settings(
        include=["general", "project-*", "C0123456789"],
        exclude=["C9", "set:archived"],
    )
    terminal.stdin = tty
    result = workspace_cli.invoke(
        args, terminal_width=WIDTH, input="y\n" if tty else None
    )
    assert_private(result)
    assert render_result(result, replacements={str(tmp_path): "<tmp>"}) == snapshot
    assert PINS_PATH.exists() == saves
    if saves:
        pins = PINS_PATH.read_text(encoding="utf-8")
        assert pins == snapshot(name="pins", extension_class=YamlSnapshot)
