"""--debug traces requests and unexpected errors, never secrets or content."""

import re
import stat
from pathlib import Path

import pytest

import scorch
from scorch.cli.debug import DebugTrace
from scorch.providers.events import DiscoveryProgress, RequestTrace, notify_request
from tests.support import cli_cleanup
from tests.support.cli_cleanup import (
    PinningProvider,
    ReportingProvider,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import CliHarness, forbid_provider_requests, json_output
from tests.support.items import GENERAL
from tests.support.process import run_python
from tests.support.secrets import TOKEN, assert_private

workspace_cli = cli_cleanup.workspace_cli


@pytest.fixture
def provider(
    isolated_registry: None, monkeypatch: pytest.MonkeyPatch
) -> PinningProvider:
    forbid_provider_requests(monkeypatch, "Debug tests must not use the network")
    provider = workspace_provider(PinningProvider)
    serve(provider)
    return provider


def _requests(provider: PinningProvider) -> None:
    """The provider reports two requests while it signs in."""

    def sign_in() -> None:
        notify_request(
            RequestTrace(operation="auth.test", seconds=0.25, status=429, retry_after=3)
        )
        notify_request(
            RequestTrace(operation="auth.test", seconds=30, failure="TimeoutError")
        )

    provider.on_identity = sign_in


def _fails_unexpectedly(provider: PinningProvider) -> None:
    def resolve() -> None:
        try:
            raise KeyError(TOKEN)  # noqa: TRY301 - A chained cause needs a raise.
        except KeyError as error:
            raise RuntimeError(f"private detail {TOKEN}") from error

    provider.on_identity = resolve


def _debug_lines(text: str, *kinds: str) -> list[str]:
    """The trace's lines, or with ``kinds`` only the lines of those kinds,
    such as ``request``."""
    return [
        line
        for line in text.splitlines()
        if line.startswith("debug:")
        and (not kinds or line.removeprefix("debug: ").startswith(kinds))
    ]


# What a run decided, which every trace of a run holds besides its requests
# and errors.
_DECISIONS = ("stage ", "scope ", "discovery ")


def _without_decisions(lines: list[str]) -> list[str]:
    return [
        line
        for line in lines
        if not line.removeprefix("debug: ").startswith(_DECISIONS)
    ]


def test_requests_are_traced_on_standard_error_in_table_mode(
    workspace_cli: CliHarness, provider: PinningProvider
):
    _requests(provider)
    result = workspace_cli.run("--debug", "messages", "delete", "--preview")
    assert result.exit_code == 0, result.output
    assert _debug_lines(result.stderr, "request") == [
        "debug: request auth.test: 429 in 0.25 s, retry after 3 s",
        "debug: request auth.test: no answer (TimeoutError) after 30.00 s",
    ]
    assert _debug_lines(result.stdout) == []


def test_without_debug_nothing_is_traced(
    workspace_cli: CliHarness, provider: PinningProvider
):
    _requests(provider)
    result = workspace_cli.run("messages", "delete", "--preview")
    assert result.exit_code == 0, result.output
    assert _debug_lines(result.stderr) == []


def test_an_unexpected_error_is_located_in_scorch_without_its_text(
    workspace_cli: CliHarness, provider: PinningProvider
):
    _fails_unexpectedly(provider)
    plain = workspace_cli.run("messages", "delete", "--preview")
    result = workspace_cli.run("--debug", "messages", "delete", "--preview")
    # The report itself is the same with or without the trace.
    assert (result.exit_code, result.stdout) == (plain.exit_code, plain.stdout)
    lines = _without_decisions(_debug_lines(result.stderr))
    cause = lines.index("debug: from KeyError")
    raised, caused = lines[1:cause], lines[cause + 1 :]
    assert lines[0] == "debug: unexpected RuntimeError"
    # Scorch's frames by file, line, and function; the provider's, which
    # raised both errors, only as code outside Scorch.
    assert any(line.endswith(" in _scope") for line in raised)
    assert all(line.startswith("debug:   at scorch/") for line in raised[:-1])
    assert raised[-1] == caused[-1] == "debug:   at code outside Scorch"
    assert_private(result)


def test_debug_is_refused_in_json_mode_without_a_file(
    workspace_cli: CliHarness, provider: PinningProvider
):
    result = workspace_cli.run(
        "--debug", "messages", "delete", "--preview", output_format="json"
    )
    assert result.exit_code == 2
    assert json_output(result)["error"]["code"] == "invalid_options"
    assert result.stderr == ""
    assert provider.log == []


def test_a_debug_file_holds_the_trace_owner_only_in_json_mode(
    workspace_cli: CliHarness, provider: PinningProvider, tmp_path: Path
):
    path = tmp_path / "debug.log"
    path.write_text("an older run's lines\n")
    path.chmod(0o644)
    _requests(provider)
    result = workspace_cli.run(
        "--debug-file",
        str(path),
        "messages",
        "delete",
        "--preview",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    assert json_output(result)["version"] == 1
    assert result.stderr == ""
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _debug_lines(path.read_text(), "request") == [
        "debug: request auth.test: 429 in 0.25 s, retry after 3 s",
        "debug: request auth.test: no answer (TimeoutError) after 30.00 s",
    ]


def test_a_debug_file_that_is_a_symbolic_link_is_refused(
    workspace_cli: CliHarness, provider: PinningProvider, tmp_path: Path
):
    target = tmp_path / "target"
    target.write_text("keep\n")
    link = tmp_path / "debug.log"
    link.symlink_to(target)
    result = workspace_cli.run(
        "--debug-file",
        str(link),
        "messages",
        "delete",
        "--preview",
        output_format="json",
    )
    assert result.exit_code == 2
    assert json_output(result)["error"]["code"] == "invalid_options"
    assert target.read_text() == "keep\n"
    assert provider.log == []


def test_the_environment_turns_debug_on(
    workspace_cli: CliHarness, provider: PinningProvider
):
    _requests(provider)
    result = workspace_cli.run(
        "messages", "delete", "--preview", env={"SCORCH_DEBUG": "1"}
    )
    assert _debug_lines(result.stderr, "request")[0].startswith(
        "debug: request auth.test"
    )


@pytest.mark.parametrize("failure", [OSError, ValueError, UnicodeEncodeError])
def test_any_write_failure_stops_the_trace_without_raising(failure):
    attempts: list[str] = []

    def write(text: str) -> None:
        attempts.append(text)
        if failure is UnicodeEncodeError:
            raise UnicodeEncodeError("ascii", text, 0, 1, "not encodable")
        raise failure("cannot write")

    trace = DebugTrace(write)
    trace.unexpected(RuntimeError("private"))
    trace.line("later")
    assert attempts == ["debug: unexpected RuntimeError"]


# Run in its own process, which imports Scorch through the link: a real module
# raises there, so coverage, which resolves links, measures a file that exists.
_THROUGH_A_LINK = """
import sys
sys.path.insert(0, sys.argv[1])
import scorch
assert scorch.__file__.startswith(sys.argv[1]), scorch.__file__
from scorch.cli.debug import DebugTrace
try:
    DebugTrace(None).line("unwritable")
except TypeError as error:
    DebugTrace(print).unexpected(error)
"""


def test_scorch_frames_are_located_through_a_symlinked_install(tmp_path: Path):
    package = Path(scorch.__file__).resolve().parent
    linked = tmp_path / "linked-site-packages"
    linked.symlink_to(package.parent, target_is_directory=True)
    # Modules imported through the link report the unresolved path.
    result = run_python("-c", _THROUGH_A_LINK, str(linked))
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "debug: unexpected TypeError"
    assert re.fullmatch(r"debug:   at scorch/cli/debug\.py:\d+ in line", lines[1])


def test_a_teardown_failure_the_report_keeps_is_traced(
    workspace_cli: CliHarness, provider: PinningProvider
):
    async def closing_fails() -> None:
        raise RuntimeError(f"private detail {TOKEN}")

    serve(provider).on_exit = closing_fails
    result = workspace_cli.run("--debug", "messages", "delete", "--no-confirm")
    # The run itself is reported as the teardown failure it ended with.
    assert result.exit_code == 1, result.output
    assert "Closing the connection failed" in result.stdout
    assert "debug: unexpected RuntimeError" in _debug_lines(result.stderr)
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_run_traces_its_stages_and_decisions_without_ids_or_names(
    workspace_cli: CliHarness,
    isolated_registry: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output_format: str,
):
    forbid_provider_requests(monkeypatch, "Debug tests must not use the network")
    provider = workspace_provider(ReportingProvider)
    provider.notes = {GENERAL.id: ["history_limited", "search_retry"]}
    serve(provider)
    path = tmp_path / "debug.log"
    result = workspace_cli.run(
        "--debug-file",
        str(path),
        "messages",
        "delete",
        "--no-confirm",
        output_format=output_format,
    )
    assert result.exit_code == 0, result.output
    lines = _debug_lines(path.read_text(), *_DECISIONS)
    stages = [line.split()[2] for line in lines if line.startswith("debug: stage ")]
    assert stages == ["signing_in", "discovering", "confirming", "applying"]
    assert all(
        re.fullmatch(r"debug: stage [a-z_]+ at \d+\.\d\d s", line)
        for line in lines
        if line.startswith("debug: stage ")
    )
    assert [line for line in lines if not line.startswith("debug: stage ")] == [
        "debug: scope 1 channel, 2 taken out by exclusions",
        "debug: discovery search by channels",
        "debug: discovery note history_limited",
        "debug: discovery note search_retry",
    ]
    # Counts, kinds, and stages only: no channel, user, or workspace, by ID
    # or by name, and nothing anyone wrote, though the progress and the
    # notes name the channel for the terminal's display.
    trace = path.read_text()
    for private in (GENERAL.id, GENERAL.name, provider.identity.user_id, "work"):
        assert private not in trace
    if output_format == "table":
        assert f"Search results for {GENERAL.name}" in result.stderr
    else:
        assert GENERAL.name not in result.output
    assert_private(result)


def test_each_discovery_step_is_traced_once_as_it_starts():
    lines: list[str] = []
    trace = DebugTrace(lines.append)
    # A channel-by-channel search confirms each channel's candidates before
    # the next channel, and reports its end once every channel is read.
    for event in (
        DiscoveryProgress(step="search", unit="channels", done=0, total=2),
        DiscoveryProgress(step="confirm", unit="candidates", done=0, total=1),
        DiscoveryProgress(step="search", unit="channels", done=1, total=2),
        DiscoveryProgress(step="confirm", unit="candidates", done=0, total=1),
        DiscoveryProgress(step="search", unit="channels", done=2, total=2),
    ):
        trace.discovery(event)
    assert lines == [
        "debug: discovery search by channels",
        "debug: discovery confirm by candidates",
    ]
