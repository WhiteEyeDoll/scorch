"""The live suite's Zulip organisation, selected by its alias.

The target signs in as the tested alias and acts as ``me`` around Scorch
itself: creating channels, posting, uploading, and reacting, reading what
remains, and running the ``scorch`` CLI against the alias in the suite's own
configuration directory. On the local server that ``integration.zulip.server``
runs, it also acts as the server's ``other`` member, and its owner archives
the run's channels when it closes. In another organisation, such as one on
Zulip Cloud with one member account, there is no other member: the tests
that need one skip, and ``me`` archives the channels where Zulip lets it.
"""

import asyncio
import io
import json
import os
import sys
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
from scorch.cli.config import config_file, load_config, select_workspace
from scorch.errors import ChatError, ProviderError
from scorch.models import Array, Record
from scorch.providers.models import Channel, Identity
from scorch.providers.zulip import catalog
from scorch.providers.zulip.boundary import Method, read
from scorch.providers.zulip.identity import read_account
from scorch.providers.zulip.payloads import Reply, ZulipPayload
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


class _Posted(ZulipPayload):
    """A message the suite sent."""

    id: int


class _Created(ZulipPayload):
    """A channel the suite made."""

    stream_id: int


class _Read(ZulipPayload):
    """Messages read by ID, as the tests look at them."""

    messages: Array[dict[str, Any]]


class _Linked(ZulipPayload):
    """One upload: where it is stored, and the messages that link it."""

    id: int
    path_id: str
    message_ids: Array[int]


class _Uploads(ZulipPayload):
    """Every upload of the user's."""

    attachments: Array[_Linked]


async def _identity(client: ZulipClient) -> Identity:
    return (await read_account(client)).identity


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
        # The run's channels by ID, with their names for a failed archive.
        self.created: dict[int, str] = {}
        self._lock = directory.claim(self.config_dir)
        try:
            self._start(run, state_dir or default_state_dir())
        except BaseException:
            os.close(self._lock)
            raise

    def _start(self, run: LiveRun, state_dir: Path) -> None:
        config = load_config(config_file(self.config_dir))
        selection = select_workspace(config, run.alias)
        directory.reset(self.config_dir, selection)
        self._timeout = config.request_timeout
        sign_in = asyncio.run(
            prepare_sign_in(selection, self.config_dir, self._timeout)
        )
        self._credentials: dict[Person, Mapping[str, str]] = {"me": sign_in.credentials}
        me = self._identity("me")
        # Like the CLI, refuse credentials that now sign in as another account.
        check_identity(sign_in.account, me)
        self.user_id = int(me.user_id)
        self.other_id: int | None = None
        state = load_state(state_dir)
        if state is None:
            return
        local: dict[Person, Mapping[str, str]] = {
            "other": credentials_of(state, "other"),
            "owner": credentials_of(state, "owner"),
        }
        try:
            other = asyncio.run(self._identity_of(local["other"]))
        except ChatError:
            # The local server is down: the tested member acts alone.
            return
        # The local server's members act only in their own organisation, and
        # only beside another person than the tested one.
        if other.workspace_id == me.workspace_id and other.user_id != me.user_id:
            self._credentials.update(local)
            self.other_id = int(other.user_id)

    # -- plumbing -------------------------------------------------------------

    def _as[T](self, who: Person, act: Callable[[ZulipClient], Awaitable[T]]) -> T:
        async def go() -> T:
            async with self._connect(self._credentials[who], self._timeout) as client:
                return await act(client)

        return asyncio.run(go())

    def _identity(self, who: Person) -> Identity:
        return self._as(who, _identity)

    async def _identity_of(self, credentials: Mapping[str, str]) -> Identity:
        async with self._connect(credentials, self._timeout) as client:
            return await _identity(client)

    @property
    def members(self) -> list[int]:
        """The people the run's channels hold: ``me``, and ``other`` if any."""
        return [self.user_id] + ([] if self.other_id is None else [self.other_id])

    def request[Model: ZulipPayload](
        self,
        who: Person,
        endpoint: str,
        model: type[Model],
        *,
        method: Method = "GET",
        params: Mapping[str, Any] | None = None,
    ) -> Model:
        """One request as ``who``, which must succeed, its answer read as
        ``model``."""
        try:
            return self._as(
                who,
                lambda client: read(
                    client, endpoint, model, method=method, params=params
                ),
            )
        except ProviderError as error:
            raise SeedError(f"{method} {endpoint} failed: {error.code}.") from None

    def cli(self, *args: str) -> CliRun:
        """Run the CLI in JSON mode against the tested alias."""
        return run_cli(self.config_dir, self.alias, *args)

    # -- channels -------------------------------------------------------------

    def create_channel(self, suffix: str, *, private: bool = False) -> Channel:
        """A new channel of the run, which ``members`` are in."""
        name = f"scorch-it-{self.tag}-{suffix}".lower()
        self.request(
            "me",
            "users/me/subscriptions",
            Reply,
            method="POST",
            params={
                "subscriptions": json.dumps([{"name": name}]),
                "principals": json.dumps(self.members),
                "invite_only": json.dumps(private),
            },
        )
        channel_id = self.request(
            "me", "get_stream_id", _Created, params={"stream": name}
        ).stream_id
        self.created[channel_id] = name
        return Channel(id=catalog.channel_id(channel_id), name=name)

    def close(self) -> None:
        archiver: Person = "owner" if "owner" in self._credentials else "me"
        left: list[str] = []
        try:
            if not self.keep:
                for channel_id, name in self.created.items():
                    # A failed archive leaves a disposable channel; the rest
                    # are still archived before the lock is released.
                    try:
                        self.request(
                            archiver, f"streams/{channel_id}", Reply, method="DELETE"
                        )
                    except SeedError:
                        left.append(name)
            if left:
                # A member without the right to archive, as on Zulip Cloud,
                # leaves the run's channels for an administrator to archive.
                print(
                    f"Not archived, archive them by hand: {', '.join(left)}",
                    file=sys.stderr,
                )
        finally:
            os.close(self._lock)

    # -- data -----------------------------------------------------------------

    def send(self, who: Person, channel: Channel, content: str) -> int:
        """Post ``content`` in ``channel`` as ``who``; returns the message ID."""
        return self.request(
            who,
            "messages",
            _Posted,
            method="POST",
            params={
                "type": "stream",
                "to": self._stream_of(channel),
                "topic": TOPIC,
                "content": content,
            },
        ).id

    def _stream_of(self, channel: Channel) -> int:
        """The Zulip ID of ``channel``, one this run made."""
        (stream_id,) = [
            key for key, name in self.created.items() if name == channel.name
        ]
        return stream_id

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
        listed = self.request(who, "attachments", _Uploads).attachments
        [found] = [item for item in listed if url.endswith(item.path_id)]
        return Upload(url=url, id=found.id)

    def send_direct(self, who: Person, to: int, content: str) -> int:
        """Send ``content`` to user ``to`` as ``who``; returns the message ID."""
        return self.request(
            who,
            "messages",
            _Posted,
            method="POST",
            params={"type": "private", "to": json.dumps([to]), "content": content},
        ).id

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
            Reply,
            method="POST",
            params={"emoji_name": emoji},
        )

    def message(self, message_id: int) -> dict[str, Any] | None:
        """The message as ``me`` reads it now, or None once it is gone."""
        found = self.request(
            "me",
            "messages",
            _Read,
            params={
                "message_ids": json.dumps([message_id]),
                "apply_markdown": "false",
            },
        ).messages
        return found[0] if found else None

    def links(self, upload: Upload) -> Sequence[int] | None:
        """The messages that link ``upload`` now, or None once it is gone."""
        for item in self.request("me", "attachments", _Uploads).attachments:
            if item.id == upload.id:
                return item.message_ids
        return None
