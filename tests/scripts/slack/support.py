"""A fake Slack workspace for the live suite's library and the test-data script.

``FakeSlack`` answers the SDK methods seeding and the live target call, and
records each request with the manifest as it was on disk when the request was
sent. It never checks anything itself; the tests read what it recorded.
``suite_directory`` builds the live suite's marked configuration directory.
"""

import json
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

from pydantic import JsonValue
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from integration.directory import initialize
from scorch.application.config import (
    ScorchConfig,
    WorkspaceConfig,
    config_file,
    save_config,
    upsert_workspace,
)
from scorch.models import Record
from scorch.providers.models import Identity
from tests.support.slack import sdk_response

TOKEN = "xoxp-private-seeding-token"
IDENTITY = Identity(
    user_id="U123", workspace_id="T123", user="alice@example.com", workspace="Lab"
)
# The requests that create an item, and the follow-ups that change a created one.
CREATIONS = ("chat_postMessage", "chat_meMessage", "files_upload_v2", "reactions_add")
FOLLOW_UPS = ("chat_update", "pins_add")


class Request(Record):
    """One SDK request as the workspace received it."""

    method: str
    channel: str | None = None
    # What was sent: a message's text, a reaction's name, a file's name.
    sent: str | None = None
    # The manifest's document when the request was sent; None without one.
    manifest: JsonValue = None


def channel_row(channel_id: str, name: str, **flags: object) -> dict[str, object]:
    """A joined, unarchived channel as ``conversations.info`` describes it."""
    return {
        "id": channel_id,
        "name": name,
        "is_im": False,
        "is_mpim": False,
        "is_private": channel_id.startswith("G"),
        "is_archived": False,
        "is_member": True,
        **flags,
    }


def configure_suite(path: Path, *aliases: str, include: str) -> None:
    """Save ``aliases`` as Slack workspaces that each include ``include``."""
    config = ScorchConfig()
    for alias in aliases:
        config = upsert_workspace(
            config, "slack", alias, settings=WorkspaceConfig(include=(include,))
        )
    save_config(config_file(path), config)


def suite_directory(path: Path, *aliases: str, include: str) -> Path:
    """A directory marked for the live suite, with ``aliases`` configured."""
    initialize(path)
    configure_suite(path, *aliases, include=include)
    return path


class FakeSlack:
    """One workspace's answers, and every request it received.

    ``accounts`` maps a token to the account it signs in as (``IDENTITY`` for
    any other). ``answers`` replaces the answer to a method's n-th request,
    counted from 1, and ``failures`` raises instead.
    """

    def __init__(self, *, manifest: Path | None = None) -> None:
        self.manifest = manifest
        self.accounts: dict[str, Identity] = {}
        self.channels: dict[str, dict[str, object]] = {
            "C123": channel_row("C123", "testing"),
            "G456": channel_row("G456", "testing-private"),
        }
        # users.list members: the tested person and two others.
        self.people: list[dict[str, object]] = [
            {"id": IDENTITY.user_id},
            {"id": "U222"},
            {"id": "U333"},
        ]
        self.answers: dict[tuple[str, int], dict[str, object]] = {}
        self.failures: dict[tuple[str, int], BaseException] = {}
        self.requests: list[Request] = []
        # Called with each request once it is recorded, before it is answered.
        self.on_request: Callable[[Request], None] | None = None
        # The credentials of each connection, in order.
        self.connections: list[Mapping[str, str]] = []
        self.closed = 0
        self._token = TOKEN
        self.client = self._client()

    @asynccontextmanager
    async def connect(
        self, credentials: Mapping[str, str], timeout: float
    ) -> AsyncGenerator[AsyncWebClient]:
        """The ``Connect`` seam: this workspace's client for ``credentials``."""
        self.connections.append(credentials)
        self._token = credentials["token"]
        try:
            yield self.client
        finally:
            self.closed += 1

    def sent(self, *methods: str) -> list[Request]:
        """The requests to ``methods``, or every request without any."""
        return [
            request
            for request in self.requests
            if not methods or request.method in methods
        ]

    def _client(self) -> AsyncMock:
        client = AsyncMock(spec=AsyncWebClient)
        client.auth_test.side_effect = self.auth_test
        client.users_info.side_effect = self.users_info
        client.conversations_info.side_effect = self.conversations_info
        client.conversations_list.side_effect = self.conversations_list
        client.chat_postMessage.side_effect = self.post_message
        client.chat_meMessage.side_effect = self.me_message
        client.chat_update.side_effect = self.update
        client.pins_add.side_effect = self.pin
        client.files_upload_v2.side_effect = self.upload
        client.reactions_add.side_effect = self.react
        client.conversations_archive.side_effect = self.archive
        client.conversations_create.side_effect = self.create
        client.users_list.side_effect = self.users_list
        client.conversations_open.side_effect = self.open_conversation
        return client

    def _record(
        self,
        method: str,
        answer: dict[str, object],
        *,
        channel: str | None = None,
        sent: str | None = None,
    ) -> AsyncSlackResponse:
        manifest = (
            json.loads(self.manifest.read_text())
            if self.manifest is not None and self.manifest.exists()
            else None
        )
        request = Request(method=method, channel=channel, sent=sent, manifest=manifest)
        self.requests.append(request)
        if self.on_request is not None:
            self.on_request(request)
        number = len(self.sent(method))
        failure = self.failures.get((method, number))
        if failure is not None:
            raise failure
        return sdk_response(self.answers.get((method, number), {"ok": True, **answer}))

    @property
    def account(self) -> Identity:
        return self.accounts.get(self._token, IDENTITY)

    def _timestamp(self) -> str:
        return f"1700000000.{len(self.requests):06d}"

    async def users_list(self, *, limit: int) -> AsyncSlackResponse:
        return self._record("users_list", {"members": self.people})

    async def open_conversation(self, *, users: str) -> AsyncSlackResponse:
        return self._record(
            "conversations_open", {"channel": {"id": "C999"}}, sent=users
        )

    async def auth_test(self) -> AsyncSlackResponse:
        account = self.account
        return self._record(
            "auth_test",
            {
                "user_id": account.user_id,
                "team_id": account.workspace_id,
                "team": account.workspace or "",
                "user": "slack-handle",
            },
        )

    async def users_info(self, *, user: str) -> AsyncSlackResponse:
        return self._record(
            "users_info",
            {"user": {"id": user, "profile": {"email": self.account.user}}},
        )

    async def conversations_info(self, *, channel: str) -> AsyncSlackResponse:
        return self._record(
            "conversations_info",
            {"channel": self.channels[channel]},
            channel=channel,
        )

    async def conversations_list(self, **_: object) -> AsyncSlackResponse:
        return self._record(
            "conversations_list",
            {
                "channels": list(self.channels.values()),
                "response_metadata": {"next_cursor": ""},
            },
        )

    async def post_message(
        self, *, channel: str, text: str, **_: object
    ) -> AsyncSlackResponse:
        timestamp = self._timestamp()
        message = {"type": "message", "user": self.account.user_id, "ts": timestamp}
        return self._record(
            "chat_postMessage",
            {"channel": channel, "ts": timestamp, "message": message},
            channel=channel,
            sent=text,
        )

    async def me_message(self, *, channel: str, text: str) -> AsyncSlackResponse:
        return self._record(
            "chat_meMessage",
            {"channel": channel, "ts": self._timestamp()},
            channel=channel,
            sent=text,
        )

    async def update(self, *, channel: str, ts: str, text: str) -> AsyncSlackResponse:
        return self._record(
            "chat_update", {"channel": channel, "ts": ts}, channel=channel, sent=text
        )

    async def pin(self, *, channel: str, timestamp: str) -> AsyncSlackResponse:
        return self._record("pins_add", {}, channel=channel, sent=timestamp)

    async def upload(
        self, *, channel: str, filename: str, **_: object
    ) -> AsyncSlackResponse:
        number = len(self.sent("files_upload_v2")) + 1
        return self._record(
            "files_upload_v2",
            {"files": [{"id": f"F{number:04d}"}]},
            channel=channel,
            sent=filename,
        )

    async def react(
        self, *, channel: str, timestamp: str, name: str
    ) -> AsyncSlackResponse:
        return self._record("reactions_add", {}, channel=channel, sent=name)

    async def archive(self, *, channel: str) -> AsyncSlackResponse:
        return self._record("conversations_archive", {}, channel=channel)

    async def create(self, *, name: str, is_private: bool) -> AsyncSlackResponse:
        channel_id = f"C{len(self.sent('conversations_create')) + 1:03d}NEW"
        self.channels[channel_id] = channel_row(channel_id, name)
        return self._record(
            "conversations_create", {"channel": {"id": channel_id}}, sent=name
        )
