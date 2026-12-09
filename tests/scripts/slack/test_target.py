"""The live suite's Slack target: its directory, its accounts, and its read-backs."""

import json
import os
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from integration import directory
from integration.cli import CliRun
from integration.seeding import SeedPlan
from integration.slack.target import SlackTarget
from integration.support import LiveRun
from scorch.application.config import ConfigError
from scorch.application.credentials import RecordedAccount
from scorch.cleanup.models import CleanupResult
from scorch.cli.reports import (
    ChannelEntry,
    CleanupReport,
    CodedMessage,
    ErrorDocument,
    PinReport,
    PinState,
    SetupReport,
)
from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.models import Identity
from tests.scripts.support import suite_directory
from tests.support.setup import write_credentials
from tests.support.slack import sdk_response

from .support import IDENTITY, FakeSlack

TESTED = "xoxp-tested"
SETUP = "xoxp-setup"
SOMEONE_ELSE = "xoxp-someone-else"


def _sign_in(path: Path, alias: str, token: str, *, renewing: bool = False) -> None:
    """Save a sign-in; a renewing one is near its expiry, but not yet due."""
    write_credentials(
        path,
        {"client_id": "123456.789012", "token": token, "refresh_token": "xoxe-1-r"}
        if renewing
        else {"token": token},
        provider="slack",
        workspace=alias,
        method="app" if renewing else "browser-session",
        account=RecordedAccount(user_id="U123", workspace_id="T123"),
        expires_at=datetime.now(UTC) + timedelta(seconds=700) if renewing else None,
    )


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    path = suite_directory(
        tmp_path / "scorch-integration", "slack", "tested", "setup", include="general"
    )
    _sign_in(path, "tested", TESTED)
    _sign_in(path, "setup", SETUP, renewing=True)
    return path


@pytest.fixture
def slack() -> FakeSlack:
    fake = FakeSlack()
    fake.accounts[SOMEONE_ELSE] = Identity(user_id="U999", workspace_id="T123")
    return fake


def _target(slack: FakeSlack, suite: Path, *, setup: str | None = None) -> SlackTarget:
    return SlackTarget(
        LiveRun(alias="tested", tag="t1", config_dir=suite, setup_alias=setup),
        connect=slack.connect,
    )


@pytest.fixture
def target(slack: FakeSlack, suite: Path) -> Iterator[SlackTarget]:
    with closing(_target(slack, suite)) as live:
        yield live


def _released(suite: Path) -> bool:
    os.close(directory.claim(suite))
    return True


def test_the_suite_s_own_calls_use_the_verified_setup_alias(
    slack: FakeSlack, suite: Path
):
    live = _target(slack, suite, setup="setup")
    try:
        live.archive("C123")
    finally:
        live.close()
    assert slack.connections[-1]["token"] == SETUP
    assert live.user_id == IDENTITY.user_id


@pytest.mark.parametrize(("alias", "renewing"), [("setup", True), ("tested", False)])
def test_an_alias_signed_in_again_as_someone_else_stops_the_next_call(
    *, slack: FakeSlack, suite: Path, alias: str, renewing: bool
):
    live = _target(slack, suite, setup="setup" if alias == "setup" else None)
    try:
        _sign_in(suite, alias, SOMEONE_ELSE, renewing=renewing)
        with pytest.raises(ConfigError, match=r"same person|another user"):
            live.archive("C123")
    finally:
        live.close()
    assert slack.sent("conversations_archive") == []


def test_a_setup_alias_of_another_person_is_refused_at_the_start(
    slack: FakeSlack, suite: Path
):
    _sign_in(suite, "setup", SOMEONE_ELSE, renewing=True)
    with pytest.raises(ConfigError, match="same person"):
        _target(slack, suite, setup="setup")
    assert _released(suite)


def test_the_setup_alias_must_differ_from_the_tested_one(slack: FakeSlack, suite: Path):
    with pytest.raises(ConfigError, match="must differ"):
        _target(slack, suite, setup="tested")
    assert slack.connections == []
    assert _released(suite)


def test_a_run_holds_its_directory_until_it_closes(slack: FakeSlack, suite: Path):
    live = _target(slack, suite)
    try:
        with pytest.raises(directory.AnotherRunError):
            _target(slack, suite)
    finally:
        live.close()
    assert _released(suite)


def _page(data: dict[str, object], cursor: str = "") -> AsyncSlackResponse:
    return sdk_response(
        {"ok": True, **data, "response_metadata": {"next_cursor": cursor}}
    )


def test_history_reads_every_page_and_every_page_of_replies(
    slack: FakeSlack, target: SlackTarget
):
    history = {
        None: _page({"messages": [{"ts": "1.1", "reply_count": 3}]}, "next"),
        "next": _page({"messages": [{"ts": "1.2", "user": "U123"}]}),
    }
    replies = {
        None: _page({"messages": [{"ts": "1.1"}, {"ts": "1.3"}]}, "more"),
        "more": _page({"messages": [{"ts": "1.1"}, {"ts": "1.4"}, {"ts": "1.5"}]}),
    }
    slack.client.conversations_history.side_effect = lambda **sent: history[
        sent["cursor"]
    ]
    slack.client.conversations_replies.side_effect = lambda **sent: replies[
        sent["cursor"]
    ]
    rows = target.history("C1")
    assert [row.ts for row in rows] == ["1.1", "1.2", "1.3", "1.4", "1.5"]
    assert rows[1].user == "U123"


def test_a_repeated_history_cursor_stops_the_read(
    slack: FakeSlack, target: SlackTarget
):
    slack.client.conversations_history.side_effect = lambda **_: _page(
        {"messages": [{"ts": "1.1"}]}, "again"
    )
    with pytest.raises(ProviderError, match="repeated_cursor"):
        target.history("C1")


def _files(page: int, pages: int, *ids: str, total: int = 3) -> AsyncSlackResponse:
    return _page(
        {
            "files": [{"id": file_id} for file_id in ids],
            "paging": {"page": page, "pages": pages, "total": total, "count": 1},
        }
    )


def test_file_ids_are_read_through_the_last_page(slack: FakeSlack, target: SlackTarget):
    pages = {1: _files(1, 3, "F1"), 2: _files(2, 3, "F2"), 3: _files(3, 3, "F3")}
    slack.client.files_list.side_effect = lambda **sent: pages[sent["page"]]
    assert target.file_ids() == {"F1", "F2", "F3"}


def test_file_paging_that_does_not_add_up_stops_the_read(
    slack: FakeSlack, target: SlackTarget
):
    # The second page claims to be the third.
    pages = {1: _files(1, 3, "F1"), 2: _files(3, 3, "F2")}
    slack.client.files_list.side_effect = lambda **sent: pages[sent["page"]]
    with pytest.raises(ProviderError):
        target.file_ids()


_REPORT = CleanupReport(
    mode="preview",
    subject="messages",
    provider="slack",
    identity=Identity(user_id="U1", workspace_id="T1"),
    channels=(ChannelEntry(id="C1", count=0),),
    end=datetime(2026, 1, 2, tzinfo=UTC),
    eligible=0,
)


def _printed(document: Record) -> CliRun:
    return CliRun(exit_code=0, stdout=document.model_dump_json())


def test_the_cli_runs_against_the_tested_alias_in_json_mode(
    target: SlackTarget, suite: Path
):
    # Both read only the saved configuration: no sign-in, no request.
    shown = target.cli("config", "show")
    assert shown.exit_code == 0, shown
    assert (shown.setup().workspace, shown.setup().directory) == ("tested", suite)
    run = target.cli(
        "messages",
        "delete",
        "--preview",
        "--before",
        "2026-01-02",
        "--older-than",
        "1d",
    )
    assert run.exit_code == 2, run
    assert run.error().code == "invalid_dates"


def test_the_developer_s_scorch_variables_never_reach_the_cli(
    target: SlackTarget, monkeypatch: pytest.MonkeyPatch
):
    # Read by every command; the CLI would refuse it.
    monkeypatch.setenv("SCORCH_TIMEOUT", "not-a-number")
    shown = target.cli("config", "show")
    assert shown.exit_code == 0, shown
    assert os.environ["SCORCH_TIMEOUT"] == "not-a-number"


def test_each_document_is_read_into_its_own_model(suite: Path):
    assert _printed(_REPORT).report() == _REPORT
    outcomes = CleanupResult(eligible=2, deleted=2)
    applied = _REPORT.model_copy(update={"mode": "apply", "result": outcomes})
    assert _printed(applied).result() == outcomes
    setup = SetupReport(
        provider="slack",
        workspace="tested",
        status="verified",
        credential_store="file",
        directory=suite,
    )
    assert _printed(setup).setup() == setup
    pins = PinReport(
        provider="slack",
        workspace="tested",
        status="unchanged",
        identity=IDENTITY,
        pins=(PinState(list="include", result="dynamic"),),
    )
    # JSON gives the account by ID alone; its labels are the table's.
    unlabelled = IDENTITY.model_copy(update={"user": None, "workspace": None})
    assert _printed(pins).pin() == pins.model_copy(update={"identity": unlabelled})
    error = CodedMessage(code="invalid_configuration", message="No configuration.")
    assert _printed(ErrorDocument(error=error)).error() == error


def test_a_report_without_outcomes_has_no_result():
    with pytest.raises(AssertionError):
        _printed(_REPORT).result()


@pytest.mark.parametrize(
    "change",
    [
        {"eligble": 0},  # codespell:ignore eligble
        {"eligible": "0"},
        {"mode": "apply-now"},
    ],
)
def test_cleanup_reports_outside_the_contract_are_refused(change: dict):
    document = _REPORT.model_dump(mode="json") | change
    with pytest.raises(ValidationError):
        CliRun(exit_code=0, stdout=json.dumps(document)).report()


@pytest.mark.parametrize("stdout", ["", "not json", '{"error": {"code": "x"}}'])
def test_output_that_is_not_a_report_is_refused(stdout: str):
    with pytest.raises(ValidationError):
        CliRun(exit_code=1, stdout=stdout).report()


def test_seeding_records_its_manifest_under_the_run_s_tag(
    target: SlackTarget, tmp_path: Path
):
    manifest = target.seed("C123", count=2, plan=SeedPlan(reactions=("fire",)))
    assert [item.kind for item in manifest.confirmed] == [*("message", "reaction") * 2]
    assert manifest.status == "complete"
    assert (tmp_path / ".cache" / "integration" / "t1-C123.json").is_file()


@pytest.mark.parametrize(
    ("code", "refused"), [("not_authorized", True), ("fatal_error", False)]
)
def test_only_a_policy_refusal_skips_a_rename(
    *, slack: FakeSlack, target: SlackTarget, code: str, refused: bool
):
    channel = target.create_channel("renamed")
    refusal = _page({"ok": False, "error": code})
    slack.client.conversations_rename.side_effect = SlackApiError("refused", refusal)
    with pytest.raises(PermissionError if refused else ProviderError):
        target.rename_channel(channel, "moved")
    assert channel.name == "scorch-it-t1-renamed"


def test_a_group_dm_is_opened_with_two_other_people(
    slack: FakeSlack, target: SlackTarget
):
    slack.people = [
        {"id": IDENTITY.user_id},
        {"id": "USLACKBOT"},
        {"id": "U200", "is_bot": True},
        {"id": "U300", "deleted": True},
        {"id": "U222"},
        {"id": "U333"},
        {"id": "U444"},
    ]
    assert target.open_group_dm() == "C999"
    (opened,) = slack.sent("conversations_open")
    assert opened.sent == "U222,U333"


def test_without_two_other_people_no_group_dm_is_opened(
    slack: FakeSlack, target: SlackTarget
):
    slack.people = [
        {"id": IDENTITY.user_id},
        {"id": "U222"},
        {"id": "U200", "is_bot": True},
    ]
    assert target.open_group_dm() is None
    assert slack.sent("conversations_open") == []
