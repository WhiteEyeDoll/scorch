"""``--version`` answers from package metadata and the release name, nothing else."""

from importlib.metadata import PackageNotFoundError, version

import pytest

from scorch.cli.release import describe
from tests.support.cli_harness import ConfigDirCli


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_version_is_offline_and_needs_no_configuration(
    tmp_path, monkeypatch, output_format
):
    absent = tmp_path / "absent"
    cli = ConfigDirCli(monkeypatch, config_dir=absent)
    result = cli.invoke(["--output-format", output_format, "--version"])
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{describe(version('scorch'))}\n"
    assert result.stderr == ""
    assert not absent.exists()


def test_version_of_an_uninstalled_source_tree_says_it_is_unknown(
    tmp_path, monkeypatch
):
    def uninstalled(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr("scorch.cli.main.installed_version", uninstalled)
    cli = ConfigDirCli(monkeypatch, config_dir=tmp_path)
    result = cli.invoke(["--version"])
    assert result.exit_code == 0, result.output
    assert result.stdout == "scorch (version unknown)\n"
