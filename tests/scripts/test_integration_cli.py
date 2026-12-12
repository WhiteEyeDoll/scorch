"""The live tests' shorthand for a preview is one the CLI accepts."""

from pathlib import Path

from integration.cli import planning, preview_of, run_cli


def test_a_preview_of_several_channels_reaches_the_configuration(tmp_path: Path):
    # Accepted as written, the arguments stop only at the missing workspace.
    run = run_cli(tmp_path, "work", *preview_of("messages", "C1", "C2"))
    assert run.exit_code == 2, run
    assert run.error().code == "invalid_configuration", run
    assert not planning(0)(run)
