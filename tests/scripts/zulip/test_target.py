"""The live suite's Zulip target and its sign-in: the alias saved from the
server's state, the accounts it checks, and what it sets up and reads back."""

import base64
import json
import os
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
import yaml

from integration import directory
from integration.support import LiveRun
from integration.zulip import server
from integration.zulip.target import SeedError, Upload, ZulipTarget
from scorch.application.config import (
    ConfigError,
    config_file,
    load_config,
    matching_workspaces,
)
from scorch.application.credentials import credentials_path
from scorch.providers.events import RATE_LIMITS
from scorch.providers.models import Identity
from tests.scripts.support import configure_suite
from tests.support.wire import local_server
from tests.support.zulip import (
    REALM_UUID,
    USER_ID,
    ZulipServer,
    error,
    own_user,
    rate_limited,
    registered,
    stream,
    streams,
    success,
)

from .support import connect

USERS = {"me": USER_ID, "other": 10, "owner": 8}


def _who(sent) -> str:
    """The user a request signed in as, from its basic authorization."""
    encoded = sent.headers.get("authorization", "").removeprefix("Basic ")
    email = base64.b64decode(encoded).decode().split(":")[0]
    return email.split("@")[0]


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer(
        {
            "GET /api/v1/users/me": lambda sent: own_user(
                user_id=USERS[_who(sent)], delivery_email=f"{_who(sent)}@example.test"
            ),
            "GET /api/v1/streams": streams(stream(30, "general")),
            "POST /api/v1/users/me/subscriptions": success(),
            "GET /api/v1/get_stream_id": success(stream_id=31),
            "DELETE /api/v1/streams/31": success(),
            "POST /api/v1/messages": success(id=77),
            "POST /api/v1/messages/77/reactions": success(),
            "POST /api/v1/user_uploads": success(url="/user_uploads/2/ab/x/a.txt"),
            "GET /api/v1/attachments": success(
                attachments=[{"id": 5, "path_id": "2/ab/x/a.txt", "message_ids": [77]}]
            ),
        }
    )


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address.rstrip("/")


@pytest.fixture
def state_dir(tmp_path: Path, url: str) -> Path:
    path = tmp_path / "state"
    path.mkdir()
    ca_file = path / "ca.crt"
    ca_file.write_text("certificate")
    users = {
        name: {
            "email": f"{name}@example.test",
            "password": "p",
            "api_key": f"{name}-key",
        }
        for name in USERS
    }
    (path / server.STATE_FILENAME).write_text(
        yaml.safe_dump({"url": url, "ca_file": str(ca_file), "users": users})
    )
    return path


@pytest.fixture
def suite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    path = tmp_path / "scorch-integration"
    directory.initialize(path)
    return path


def _me(credentials) -> Identity:
    assert credentials["email"] == "me@example.test"
    return Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)


def _target(suite: Path, state_dir: Path, *, keep: bool = False) -> ZulipTarget:
    return ZulipTarget(
        LiveRun(alias="local", tag="t1", config_dir=suite, keep=keep),
        state_dir=state_dir,
        connect=connect,
    )


@pytest.fixture
def target(suite: Path, state_dir: Path) -> Iterator[ZulipTarget]:
    server.sign_in(state_dir, suite, "local", identify=_me)
    with closing(_target(suite, state_dir)) as live:
        yield live


def test_sign_in_saves_me_under_the_alias_in_the_credentials_file(
    suite: Path, state_dir: Path
):
    for _ in range(2):
        account = server.sign_in(state_dir, suite, "local", identify=_me)
    assert account.user_id == str(USER_ID)
    (saved,) = matching_workspaces(load_config(config_file(suite)), None)
    assert (saved.provider, saved.workspace) == ("zulip", "local")
    saved = credentials_path(suite).read_text()
    assert "me-key" in saved
    assert "other-key" not in saved


def test_sign_in_refuses_an_alias_another_provider_holds(suite: Path, state_dir: Path):
    configure_suite(suite, "slack", "local")
    with pytest.raises(server.ServerError, match="saved for another provider"):
        server.sign_in(state_dir, suite, "local", identify=_me)
    (saved,) = matching_workspaces(load_config(config_file(suite)), None)
    assert saved.provider == "slack"
    assert not credentials_path(suite).exists()


def test_sign_in_needs_the_server_s_state_and_the_suite_s_directory(
    tmp_path: Path, suite: Path, state_dir: Path
):
    with pytest.raises(server.ServerError, match="run 'up' first"):
        server.sign_in(tmp_path / "none", suite, "local", identify=_me)
    with pytest.raises(ConfigError, match="not set up for the live suite"):
        server.sign_in(state_dir, tmp_path, "local", identify=_me)


def test_sign_in_from_the_command_line_needs_an_alias(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
):
    with pytest.raises(SystemExit):
        server.main(["sign-in", "--state-dir", str(state_dir)])
    assert "--workspace" in capsys.readouterr().err


def test_sign_in_from_the_command_line_saves_the_alias(
    suite: Path, state_dir: Path, capsys: pytest.CaptureFixture[str]
):
    code = server.main(
        [
            "sign-in",
            "--workspace",
            "local",
            "--config-dir",
            str(suite),
            "--state-dir",
            str(state_dir),
        ],
        sign_in_identify=_me,
    )
    assert code == 0
    assert "Signed in local" in capsys.readouterr().out


def test_without_the_server_s_state_the_tested_member_acts_alone(
    tmp_path: Path, suite: Path, state_dir: Path, zulip: ZulipServer
):
    # Another organisation, such as one on Zulip Cloud with one account.
    server.sign_in(state_dir, suite, "local", identify=_me)
    target = _target(suite, tmp_path / "none")
    assert (target.other_id, target.members) == (None, [USER_ID])
    target.create_channel("alone")
    [subscribed] = [s for s in zulip.sent if s.route.endswith("/subscriptions")]
    assert json.loads(subscribed.params["principals"]) == [USER_ID]
    target.close()
    [archived] = [s for s in zulip.sent if s.route == "DELETE /api/v1/streams/31"]
    assert _who(archived) == "me"
    # Closing released the directory.
    os.close(directory.claim(suite))


def test_the_server_s_members_act_only_beside_someone_else(
    suite: Path, state_dir: Path, zulip: ZulipServer
):
    server.sign_in(state_dir, suite, "local", identify=_me)
    zulip.answers["GET /api/v1/users/me"] = own_user()
    target = _target(suite, state_dir)
    assert target.other_id is None
    target.close()


def test_the_server_s_members_act_only_in_the_tested_organisation(
    suite: Path, state_dir: Path, zulip: ZulipServer
):
    # The tested alias is another organisation, such as one on Zulip Cloud,
    # while the local server is up.
    server.sign_in(state_dir, suite, "local", identify=_me)
    zulip.answers["POST /api/v1/register"] = lambda sent: registered(
        realm_uuid=REALM_UUID if _who(sent) == "me" else "another-realm"
    )
    target = _target(suite, state_dir)
    assert target.other_id is None
    target.create_channel("elsewhere")
    target.close()
    archived = [s for s in zulip.sent if s.route == "DELETE /api/v1/streams/31"]
    assert [_who(sent) for sent in archived] == ["me"]


def test_channels_are_made_for_both_members_and_archived_by_the_owner(
    suite: Path, state_dir: Path, zulip: ZulipServer
):
    server.sign_in(state_dir, suite, "local", identify=_me)
    target = _target(suite, state_dir)
    channel = target.create_channel("Some_Test")
    assert (channel.id, channel.name) == ("id:31", "scorch-it-t1-some_test")
    [subscribed] = [s for s in zulip.sent if s.route.endswith("/subscriptions")]
    assert json.loads(subscribed.params["principals"]) == [USER_ID, 10]
    target.close()
    [archived] = [s for s in zulip.sent if s.route == "DELETE /api/v1/streams/31"]
    assert _who(archived) == "owner"


@pytest.mark.parametrize(
    "kept",
    [stream(31, "scorch-it-t1-kept"), stream(31, "Scorch-IT-t1-Kept", archived=True)],
    ids=["open", "archived-other-case"],
)
def test_a_channel_that_already_exists_is_refused_not_adopted(
    suite: Path, state_dir: Path, zulip: ZulipServer, kept
):
    # An earlier run with the same tag kept it: subscribing would join it,
    # whoever is in it.
    zulip.answers["GET /api/v1/streams"] = streams(stream(30, "general"), kept)
    server.sign_in(state_dir, suite, "local", identify=_me)
    target = _target(suite, state_dir)
    with pytest.raises(SeedError, match="already exists"):
        target.create_channel("kept")
    target.close()
    assert not any(route.endswith("/subscriptions") for route in zulip.routes())
    assert "DELETE /api/v1/streams/31" not in zulip.routes()


def test_a_kept_run_archives_nothing(suite: Path, state_dir: Path, zulip: ZulipServer):
    server.sign_in(state_dir, suite, "local", identify=_me)
    live = _target(suite, state_dir, keep=True)
    live.create_channel("kept")
    live.close()
    assert "DELETE /api/v1/streams/31" not in zulip.routes()


def test_a_failed_archive_is_named_and_still_releases_the_directory(
    suite: Path, state_dir: Path, zulip: ZulipServer, capsys: pytest.CaptureFixture[str]
):
    server.sign_in(state_dir, suite, "local", identify=_me)
    target = _target(suite, state_dir)
    target.create_channel("gone")
    zulip.answers["DELETE /api/v1/streams/31"] = error("BAD_REQUEST")
    target.close()
    assert "archive them by hand: scorch-it-t1-gone" in capsys.readouterr().err
    os.close(directory.claim(suite))


def test_what_the_suite_sets_up_is_sent_as_the_person_named(
    target: ZulipTarget, zulip: ZulipServer
):
    channel = target.create_channel("data")
    assert target.send("other", channel, "hello") == 77
    assert target.send_direct("me", 10, "hi") == 77
    target.react("me", 77, "tada")
    upload = target.upload("me", "a.txt")
    assert (upload.id, upload.url) == (5, "/user_uploads/2/ab/x/a.txt")
    posts = [s for s in zulip.sent if s.route == "POST /api/v1/messages"]
    assert [(_who(s), s.params["type"]) for s in posts] == [
        ("other", "stream"),
        ("me", "private"),
    ]
    assert posts[0].params["to"] == "31"
    assert target.links(upload) == (77,)


def test_reads_back_what_remains(target: ZulipTarget, zulip: ZulipServer):
    zulip.answers["GET /api/v1/messages"] = success(messages=[{"id": 77}])
    assert target.message(77) == {"id": 77}
    zulip.answers["GET /api/v1/messages"] = success(messages=[])
    assert target.message(77) is None
    zulip.answers["GET /api/v1/attachments"] = success(attachments=[])
    assert target.links(Upload(url="/user_uploads/2/ab/x/a.txt", id=5)) is None


def test_a_refused_set_up_stops_the_test(target: ZulipTarget, zulip: ZulipServer):
    zulip.answers["POST /api/v1/messages/77/reactions"] = error("BAD_REQUEST")
    with pytest.raises(SeedError, match="bad_request"):
        target.react("me", 77, "tada")
    zulip.answers["POST /api/v1/user_uploads"] = error("BAD_REQUEST")
    with pytest.raises(SeedError, match="upload"):
        target.upload("me", "a.txt")


def test_an_upload_waits_out_the_servers_rate_limit(
    target: ZulipTarget, zulip: ZulipServer
):
    answers = [rate_limited(0), success(url="/user_uploads/2/ab/x/a.txt")]
    zulip.answers["POST /api/v1/user_uploads"] = lambda sent: answers.pop(0)
    assert target.upload("me", "a.txt").id == 5
    zulip.answers["POST /api/v1/user_uploads"] = rate_limited(0)
    with pytest.raises(SeedError, match="upload"):
        target.upload("me", "a.txt")
    tries = [s for s in zulip.sent if s.route == "POST /api/v1/user_uploads"]
    assert len(tries) == 2 + 1 + RATE_LIMITS.waits


def test_now_is_a_time_the_cli_takes(target: ZulipTarget):
    assert len(target.now()) == len("2026-01-01T00:00:00")
