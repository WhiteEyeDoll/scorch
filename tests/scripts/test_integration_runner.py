"""The integration runner arms the suite explicitly and lifts only the socket guard."""

import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

from scripts import integration_tests as runner

ROOT = Path(__file__).resolve().parents[2]


class Calls:
    """Records each command the runner would run, and runs none."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.cwd: list[Path] = []
        self.env: list[dict[str, str]] = []

    def __call__(self, args: list[str], *, cwd: Path, env: dict[str, str]) -> int:
        self.commands.append(args)
        self.cwd.append(cwd)
        self.env.append(env)
        return 0


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> Calls:
    monkeypatch.delenv(runner.ACKNOWLEDGEMENT, raising=False)
    return Calls()


def _run(calls: Calls, *argv: str) -> int:
    return runner.main(argv, call=calls)


def test_runner_requires_an_explicit_disposable_acknowledgement(
    calls: Calls, capsys: pytest.CaptureFixture[str]
):
    with pytest.raises(SystemExit) as caught:
        _run(calls, "--workspace", "lab")
    assert caught.value.code == 2
    assert runner.ACKNOWLEDGEMENT in capsys.readouterr().err
    assert calls.commands == []


def test_runner_builds_a_pytest_command_without_the_socket_guard(calls: Calls):
    assert (
        _run(calls, "--workspace", "lab", "--acknowledge-disposable", "-k", "files")
        == 0
    )
    [command] = calls.commands
    assert command[:4] == [sys.executable, "-m", "pytest", str(ROOT / "integration")]
    assert "--override-ini=addopts=--strict-config --strict-markers" in command
    assert "--disable-socket" not in " ".join(command)
    assert "--integration-workspace=lab" in command
    assert command[-2:] == ["-k", "files"]
    assert calls.env[0][runner.ACKNOWLEDGEMENT] == "1"
    assert calls.cwd == [ROOT]


def test_runner_passes_its_options_through(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv(runner.ACKNOWLEDGEMENT, "1")
    _run(
        calls,
        *("--workspace", "app", "--tag", "abc", "--keep", "--setup-workspace", "s"),
        *("--provider", "zulip"),
    )
    _run(calls, "--workspace", "app")
    passed, plain = calls.commands
    for option in (
        "--integration-tag=abc",
        "--integration-keep",
        "--integration-setup-workspace=s",
        "--integration-provider=zulip",
    ):
        assert option in passed
        assert option.split("=")[0] not in " ".join(plain)


@pytest.mark.parametrize("chosen", [(), ("--config-dir", "elsewhere")])
def test_runner_passes_the_suites_own_directory(
    *,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    chosen: Sequence[str],
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert _run(calls, "--workspace", "lab", "--acknowledge-disposable", *chosen) == 0
    expected = Path(chosen[1]) if chosen else tmp_path / "scorch-integration"
    assert f"--integration-config-dir={expected}" in calls.commands[0]


def test_init_marks_a_private_directory_and_never_runs_the_suite(
    *,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert _run(calls, "--init") == 0
    directory = tmp_path / "scorch-integration"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert (directory / ".scorch-integration").is_file()
    assert calls.commands == []
    assert "scorch --config-dir" in capsys.readouterr().out


def test_runner_clears_scorchs_own_variables_but_keeps_the_acknowledgement(
    calls: Calls, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("SCORCH_OUTPUT_FORMAT", "text")
    monkeypatch.setenv("SCORCH_MAX_MESSAGES", "1")
    monkeypatch.setenv(runner.ACKNOWLEDGEMENT, "1")
    assert _run(calls, "--workspace", "lab") == 0
    [environment] = calls.env
    assert [name for name in environment if name.startswith("SCORCH_")] == [
        runner.ACKNOWLEDGEMENT
    ]


def test_runner_refuses_the_directory_scorch_config_dir_names(
    *,
    calls: Calls,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    # The suite never sees the variable, so the runner refuses it first.
    monkeypatch.setenv("SCORCH_CONFIG_DIR", str(tmp_path))
    for argv in (("--init",), ("--workspace", "lab", "--acknowledge-disposable")):
        with pytest.raises(SystemExit) as caught:
            _run(calls, "--config-dir", str(tmp_path), *argv)
        assert caught.value.code == 2
        assert "real configuration directory" in capsys.readouterr().err
    assert calls.commands == []
    assert not (tmp_path / ".scorch-integration").exists()
