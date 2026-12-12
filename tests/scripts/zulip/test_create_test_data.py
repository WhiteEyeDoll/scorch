"""The test-data command for a Zulip alias: the alias's provider chooses
Zulip's seeding, Zulip's references are checked before any request, and the
recorded account is required."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from integration.create_test_data import command
from scorch.application.credentials import RecordedAccount
from tests.scripts.support import owner, suite_directory
from tests.support.setup import write_credentials
from tests.support.wire import local_server
from tests.support.zulip import API_KEY, EMAIL, REALM_UUID, USER_ID

from .support import CREATIONS, SeedingZulip, seeding


@pytest.fixture
def zulip(tmp_path: Path) -> SeedingZulip:
    return SeedingZulip(manifest=tmp_path / "run.json")


@pytest.fixture
def url(zulip: SeedingZulip) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address.rstrip("/")


def _sign_in(path: Path, url: str, *, user: int = USER_ID) -> None:
    write_credentials(
        path,
        {"site": url, "email": EMAIL, "api_key": API_KEY},
        provider="zulip",
        workspace="local",
        method="api-key",
        account=RecordedAccount(user_id=str(user), workspace_id=REALM_UUID),
    )


@pytest.fixture
def suite(tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Default manifests go under the working directory.
    monkeypatch.chdir(tmp_path)
    path = suite_directory(tmp_path / "suite", "zulip", "local")
    _sign_in(path, url)
    return path


def _invoke(directory: Path, *args: str) -> Result:
    return CliRunner().invoke(command(seeding), ["--config-dir", str(directory), *args])


def _said(result: Result) -> str:
    return " ".join(result.output.split())


def test_a_preview_names_the_zulip_channel_and_creates_nothing(
    zulip: SeedingZulip, suite: Path, tmp_path: Path
):
    result = _invoke(suite, "#general:3", "--reactions", "smile", "--files", "1")
    assert result.exit_code == 0, result.output
    said = _said(result)
    assert f"User: {EMAIL} ({USER_ID})" in said
    assert "Configuration: zulip/local" in said
    assert "general (id:3): 3 messages, 1 files, 3 reactions" in said
    assert "Total: 7 items." in said
    assert "nothing was created" in said
    assert zulip.sent(*CREATIONS) == []
    assert list(tmp_path.rglob("*.json")) == []


def test_creation_records_the_zulip_manifest(zulip: SeedingZulip, suite: Path):
    manifest = zulip.manifest
    assert manifest is not None
    result = _invoke(
        suite, "--apply", "--no-confirm", "--manifest", str(manifest), "id:3:2"
    )
    assert result.exit_code == 0, result.output
    assert "Created 2 items." in _said(result)
    document = json.loads(manifest.read_text())
    assert owner(document) == ("zulip", "local", REALM_UUID, str(USER_ID))
    assert [channel["channel_id"] for channel in document["channels"]] == ["id:3"]
    assert len(zulip.sent("message")) == 2


@pytest.mark.parametrize(
    "args",
    [
        ["dm:10:1"],
        ["set:all:1"],
        ["general-*:1"],
        ["general:1", "#general:2"],
        ["general:1", "--reactions", "Not An Emoji"],
    ],
)
def test_references_zulip_does_not_take_are_refused_before_any_request(
    zulip: SeedingZulip, suite: Path, args: list[str]
):
    result = _invoke(suite, *args)
    assert result.exit_code == 2, result.output
    assert "Test data creation refused" in _said(result)
    assert zulip.received == []


def test_a_sign_in_of_another_account_stops_before_channels_are_read(
    zulip: SeedingZulip, suite: Path, url: str
):
    _sign_in(suite, url, user=99)
    result = _invoke(suite, "--apply", "--no-confirm", "general:1")
    assert result.exit_code == 1
    assert "not the one recorded" in _said(result)
    routes = [request.sent.route for request in zulip.received]
    assert "GET /api/v1/streams" not in routes
    assert zulip.sent(*CREATIONS) == []
