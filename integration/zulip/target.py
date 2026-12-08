"""The live suite's Zulip organisation: the local server, selected by its alias.

The target signs in as the tested alias, ``me`` on the server that
``integration.zulip.server`` runs, and acts as ``me`` or ``other`` around
Scorch itself: creating channels both are in, posting, uploading, and
reacting, reading what remains, and running the ``scorch`` CLI against the
alias in the suite's own configuration directory. The owner archives the
run's channels when it closes.
"""

import asyncio
import io
import json
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from integration import directory
from integration.cli import CliRun, run_cli
from integration.support import LiveRun
from integration.zulip.server import credentials_of, default_state_dir, load_state
from scorch.cli.authentication import check_identity, prepare_sign_in
from scorch.cli.config import ConfigError, config_file, load_config, select_workspace
from scorch.models import Record
from scorch.providers.models import Channel, Identity
from scorch.providers.zulip.boundary import Method, call
from scorch.providers.zulip.identity import get_identity
from scorch.providers.zulip.registration import validate_credentials
from scorch.providers.zulip.session import ZulipClient, open_client

# Who acts: the tested user, the other member, or the owner, who archives.
type Person = Literal["me", "other", "owner"]
TOPIC = "scorch"


class SeedError(RuntimeError):
    """The server refused something the suite set up; nothing it reports
    is the test's subject."""


class Upload(Record):
    """An upload: its address, which a message links, and its ID."""

    url: str
    id: int


# Opens a client for credentials, waiting ``timeout`` seconds per request.
type Connect = Callable[
    [Mapping[str, str], float], AbstractAsyncContextManager[ZulipClient]
]


def connect(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[ZulipClient]:
    """A client for ``credentials``, checked as the provider checks them."""
    return open_client(validate_credentials(credentials), timeout=timeout)


class ZulipTarget:
    """The organisation behind one alias, for the length of one run."""

    def __init__(
        self,
        run: LiveRun,
        *,
        state_dir: Path | None = None,
        connect: Connect = connect,
    ) -> None:
        self._connect = connect
        self.alias = run.alias
        self.tag = run.tag
        self.keep = run.keep
        self.config_dir = run.config_dir
        self.created: list[int] = []
        self._lock = directory.claim(self.config_dir)
        try:
            self._start(run, state_dir or default_state_dir())
        except BaseException:
            os.close(self._lock)
            raise

    def _start(self, run: LiveRun, state_dir: Path) -> None:
        config = load_config(config_file(self.config_dir))
        selection = select_workspace(config, "zulip", run.alias)
        directory.reset(self.config_dir, selection)
        self._timeout = selection.request_timeout
        sign_in = asyncio.run(
            prepare_sign_in(selection, self.config_dir, self._timeout)
        )
        state = load_state(state_dir)
        if state is None:
            raise ConfigError("The local Zulip server has no state; run 'up' first.")
        self._credentials: dict[Person, Mapping[str, str]] = {
            "me": sign_in.credentials,
            "other": credentials_of(state, "other"),
            "owner": credentials_of(state, "owner"),
        }
        me = self._identity("me")
        # Like the CLI, refuse credentials that now sign in as another account.
        check_identity(sign_in.account, me)
        other = self._identity("other")
        if other.workspace_id != me.workspace_id or other.user_id == me.user_id:
            raise ConfigError(
                "The server's other user must be another member of the tested "
                "alias's organisation."
            )
        self.user_id, self.other_id = int(me.user_id), int(other.user_id)

    # -- plumbing -------------------------------------------------------------

    def _as[T](self, who: Person, act: Callable[[ZulipClient], Awaitable[T]]) -> T:
        async def go() -> T:
            async with self._connect(self._credentials[who], self._timeout) as client:
                return await act(client)

        return asyncio.run(go())

    def _identity(self, who: Person) -> Identity:
        return self._as(who, get_identity)

    def request(
        self,
        who: Person,
        endpoint: str,
        *,
        method: Method = "GET",
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """One request as ``who``, which must succeed."""
        answer = self._as(
            who,
            lambda client: call(
                client, endpoint, method=method, params=dict(params or {})
            ),
        )
        if answer.get("result") != "success":
            raise SeedError(f"{method} {endpoint} answered {answer.get('code')}.")
        return answer

    def cli(self, *args: str) -> CliRun:
        """Run the CLI in JSON mode against the tested alias."""
        return run_cli(self.config_dir, self.alias, *args)

    # -- channels -------------------------------------------------------------

    def create_channel(self, suffix: str, *, private: bool = False) -> Channel:
        """A new channel of the run, which ``me`` and ``other`` are in."""
        name = f"scorch-it-{self.tag}-{suffix}".lower()
        self.request(
            "me",
            "users/me/subscriptions",
            method="POST",
            params={
                "subscriptions": json.dumps([{"name": name}]),
                "principals": json.dumps([self.user_id, self.other_id]),
                "invite_only": json.dumps(private),
            },
        )
        found = self.request("me", "get_stream_id", params={"stream": name})
        channel_id = int(found["stream_id"])
        self.created.append(channel_id)
        return Channel(id=str(channel_id), name=name)

    def close(self) -> None:
        try:
            if not self.keep:
                for channel_id in self.created:
                    # A failed archive leaves a disposable channel; the rest
                    # are still archived before the lock is released.
                    try:
                        self.request("owner", f"streams/{channel_id}", method="DELETE")
                    except SeedError:
                        continue
        finally:
            os.close(self._lock)

    # -- data -----------------------------------------------------------------

    def send(self, who: Person, channel: Channel, content: str) -> int:
        """Post ``content`` in ``channel`` as ``who``; returns the message ID."""
        sent = self.request(
            who,
            "messages",
            method="POST",
            params={
                "type": "stream",
                "to": int(channel.id),
                "topic": TOPIC,
                "content": content,
            },
        )
        return int(sent["id"])

    def upload(self, who: Person, name: str) -> Upload:
        """Upload a small file as ``who``; it is shared once a message links it."""

        async def put(client: ZulipClient) -> dict[str, Any]:
            data = io.BytesIO(f"scorch-it-{self.tag}".encode())
            data.name = name
            return await asyncio.to_thread(client.upload_file, data)

        answer = self._as(who, put)
        if answer.get("result") != "success":
            raise SeedError("The upload was refused.")
        url = str(answer["url"])
        listed = self.request(who, "attachments")["attachments"]
        [found] = [item for item in listed if url.endswith(item["path_id"])]
        return Upload(url=url, id=int(found["id"]))

    def send_direct(self, who: Person, to: int, content: str) -> int:
        """Send ``content`` to user ``to`` as ``who``; returns the message ID."""
        sent = self.request(
            who,
            "messages",
            method="POST",
            params={"type": "private", "to": json.dumps([to]), "content": content},
        )
        return int(sent["id"])

    @staticmethod
    def now() -> str:
        """The time a second ago, as ``--after`` takes it: what a test makes
        from now on is after it, and nothing an earlier run left."""
        moment = datetime.now(UTC) - timedelta(seconds=1)
        return moment.strftime("%Y-%m-%dT%H:%M:%S")

    def react(self, who: Person, message_id: int, emoji: str) -> None:
        self.request(
            who,
            f"messages/{message_id}/reactions",
            method="POST",
            params={"emoji_name": emoji},
        )

    def message(self, message_id: int) -> dict[str, Any] | None:
        """The message as ``me`` reads it now, or None once it is gone."""
        found = self.request(
            "me",
            "messages",
            params={
                "message_ids": json.dumps([message_id]),
                "apply_markdown": "false",
            },
        )["messages"]
        return found[0] if found else None

    def links(self, upload: Upload) -> Sequence[int] | None:
        """The messages that link ``upload`` now, or None once it is gone."""
        for item in self.request("me", "attachments")["attachments"]:
            if item["id"] == upload.id:
                return tuple(item["message_ids"])
        return None
