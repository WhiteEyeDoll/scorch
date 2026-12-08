"""The test-data command: preview by default, consent, its directory, and privacy."""

import json
import re
import stat
from pathlib import Path

import pytest
from slack_sdk.errors import SlackApiError
from typer.testing import CliRunner, Result

from integration.directory import MARKER
from integration.slack.create_test_data import command
from scorch.application.config import CredentialStore, default_config_dir
from scorch.application.credentials import RecordedAccount
from scorch.providers.events import RateLimitWait, notify_rate_limit
from tests.support.cli_harness import Terminal, patch_terminal
from tests.support.setup import write_credentials

from .support import (
    CREATIONS,
    TOKEN,
    FakeSlack,
    Request,
    configure_suite,
    suite_directory,
)


def _sign_in(
    path: Path, *, store: CredentialStore = "file", user: str = "U123"
) -> None:
    write_credentials(
        path,
        {"token": TOKEN},
        provider="slack",
        workspace="lab",
        method="browser-session",
        store=store,
        account=RecordedAccount(user_id=user, workspace_id="T123"),
    )


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Default manifests go under the working directory.
    monkeypatch.chdir(tmp_path)
    path = suite_directory(tmp_path / "suite", "lab", include="other")
    _sign_in(path)
    return path


@pytest.fixture
def slack(tmp_path: Path) -> FakeSlack:
    return FakeSlack(manifest=tmp_path / "run.json")


def _invoke(
    slack: FakeSlack, directory: Path, *args: str, answer: str | None = None
) -> Result:
    return CliRunner().invoke(
        command(slack.connect),
        ["--config-dir", str(directory), *args],
        input=answer,
    )


def _apply(slack: FakeSlack, *pairs: str) -> tuple[str, ...]:
    assert slack.manifest is not None
    return ("--apply", "--no-confirm", "--manifest", str(slack.manifest), *pairs)


def _said(result: Result) -> str:
    return " ".join(result.output.split())


def _manifests(root: Path) -> list[Path]:
    return [path for path in root.rglob("*.json") if path.is_file()]


@pytest.mark.parametrize("flags", [(), ("--no-confirm",)])
def test_a_preview_shows_the_account_and_the_plan_and_creates_nothing(
    *, slack: FakeSlack, suite: Path, tmp_path: Path, flags: tuple[str, ...]
):
    result = _invoke(
        slack,
        suite,
        *flags,
        "testing:3",
        "G456:2",
        "--reactions",
        "fire",
        "--files",
        "1",
    )
    assert result.exit_code == 0, result.output
    said = _said(result)
    assert "Workspace: Lab (T123) User: alice@example.com (U123)" in said
    assert "testing (C123): 3 messages, 1 files, 3 reactions" in said
    assert "testing-private (G456): 2 messages, 1 files, 2 reactions" in said
    assert "Total: 12 items." in said
    assert "nothing was created" in said
    assert slack.sent(*CREATIONS) == []
    assert _manifests(tmp_path) == []


@pytest.mark.parametrize(
    ("terminal", "answer", "said"),
    [
        (False, None, "Creation requires terminal confirmation"),
        (True, "n\n", "Cancelled; nothing was created."),
        (True, "y\n", "Created 2 items."),
    ],
)
def test_creation_needs_a_yes_at_a_terminal_or_no_confirm(
    *,
    slack: FakeSlack,
    suite: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
    answer: str | None,
    said: str,
):
    patch_terminal(monkeypatch, Terminal(stdin=terminal))
    result = _invoke(slack, suite, "--apply", "testing:2", answer=answer)
    created = said.startswith("Created")
    assert result.exit_code == (0 if created else 1), result.output
    assert said in _said(result)
    assert len(slack.sent("chat_postMessage")) == (2 if created else 0)
    assert len(_manifests(tmp_path)) == (1 if created else 0)


def test_created_items_are_recorded_in_a_new_private_manifest(
    slack: FakeSlack, suite: Path, tmp_path: Path
):
    result = _invoke(slack, suite, "--apply", "--no-confirm", "testing:3")
    assert result.exit_code == 0, result.output
    [path] = _manifests(tmp_path)
    assert path.parent == tmp_path / ".cache" / "test-data"
    assert re.fullmatch(r"scorch-test-\d{8}T\d{6}Z-[0-9a-f]{8}\.json", path.name)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    document = json.loads(path.read_text())
    assert document["status"] == "complete"
    assert (document["workspace"], document["team_id"], document["user_id"]) == (
        "lab",
        "T123",
        "U123",
    )
    assert f"Created 3 items. Manifest: {path.relative_to(tmp_path)}" in _said(result)


def test_counts_stay_with_their_channels_after_resolution(
    slack: FakeSlack, suite: Path
):
    result = _invoke(slack, suite, *_apply(slack, "testing-private:2", "#testing:1"))
    assert result.exit_code == 0, result.output
    assert [request.channel for request in slack.sent("chat_postMessage")] == [
        "G456",
        "G456",
        "C123",
    ]


@pytest.mark.parametrize("where", ["unmarked", "real"])
def test_only_a_directory_marked_for_the_live_suite_is_used(
    *,
    slack: FakeSlack,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    where: str,
):
    if where == "real":
        directory = default_config_dir()
        # The autouse private home keeps this out of the developer's own
        # configuration; refuse to write the marker anywhere else.
        assert directory.is_relative_to(tmp_path_factory.getbasetemp())
        directory.mkdir(parents=True)
        (directory / MARKER).touch()
    else:
        directory = tmp_path / "someones-settings"
        directory.mkdir()
    configure_suite(directory, "lab", include="other")
    _sign_in(directory)
    result = _invoke(slack, directory, *_apply(slack, "testing:1"))
    assert result.exit_code == 2
    assert "Test data creation refused" in result.output
    assert slack.connections == []


def test_a_sign_in_of_another_account_stops_before_channels_are_read(
    slack: FakeSlack, suite: Path
):
    _sign_in(suite, user="U999")
    result = _invoke(slack, suite, *_apply(slack, "testing:1"))
    assert result.exit_code == 1
    assert "not the one recorded" in _said(result)
    assert slack.sent("conversations_info", "conversations_list", *CREATIONS) == []


@pytest.mark.parametrize(
    "args",
    [
        ["testing"],
        ["testing:0"],
        ["testing:x"],
        ["set:public_channels:1"],
        ["testing:1", "#testing:2"],
        ["testing:1", "--reactions", "not an emoji"],
    ],
)
def test_invalid_options_fail_before_any_request(
    slack: FakeSlack, suite: Path, args: list[str]
):
    result = _invoke(slack, suite, *args)
    assert result.exit_code == 2
    assert slack.connections == []


@pytest.mark.parametrize("store", ["file", "keychain"])
def test_the_saved_credentials_open_the_client(
    slack: FakeSlack, suite: Path, store: CredentialStore
):
    _sign_in(suite, store=store)
    assert _invoke(slack, suite, "testing:1").exit_code == 0
    assert [connection["token"] for connection in slack.connections] == [TOKEN]
    assert slack.closed == 1


def test_a_failed_request_shows_no_secret_and_says_what_may_exist(
    slack: FakeSlack, suite: Path
):
    slack.failures[("chat_postMessage", 2)] = SlackApiError(f"leaked {TOKEN}", None)
    result = _invoke(slack, suite, *_apply(slack, "testing:3"))
    assert result.exit_code == 1
    said = _said(result)
    assert "Stopped after 1 confirmed items" in said
    assert "a pending request may already have created an item" in said
    assert "Test data creation failed" in said
    assert TOKEN not in result.output
    assert "Traceback" not in result.output


def test_a_local_failure_is_reported_without_its_details(
    slack: FakeSlack, suite: Path, tmp_path: Path
):
    def lose_directory(request: Request) -> None:
        if request.method == "chat_postMessage":
            (tmp_path / "run.json").rename(tmp_path / "moved.json")
            (tmp_path / "run.json").mkdir()

    slack.on_request = lose_directory
    result = _invoke(slack, suite, *_apply(slack, "testing:3"))
    assert result.exit_code == 1
    assert "invalid settings, response data, or a request or local file error" in (
        _said(result)
    )
    assert "Traceback" not in result.output
    assert len(slack.sent("chat_postMessage")) == 1


def test_an_interrupted_run_leaves_its_request_pending(slack: FakeSlack, suite: Path):
    slack.failures[("chat_postMessage", 2)] = KeyboardInterrupt()
    result = _invoke(slack, suite, *_apply(slack, "testing:3"))
    assert result.exit_code == 1
    assert "Cancelled. If creation had started, inspect the manifest" in _said(result)
    assert slack.manifest is not None
    document = json.loads(slack.manifest.read_text())
    assert document["status"] == "stopped"
    assert document["pending"]["number"] == 2


def test_rate_limit_waits_are_reported(slack: FakeSlack, suite: Path):
    def wait(request: Request) -> None:
        if request.method == "auth_test":
            notify_rate_limit(RateLimitWait(seconds=3))
            notify_rate_limit(RateLimitWait())

    slack.on_request = wait
    result = _invoke(slack, suite, "testing:1")
    assert result.exit_code == 0
    assert _said(result).count("Rate limited · retrying in 3s") == 1
