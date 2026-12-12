"""The live suite's Zulip organisation, selected by its alias.

The target acts as ``me``, the tested alias, around Scorch itself: creating
channels, posting, uploading, and reacting, and reading what remains;
``integration.target`` holds the run's directory and runs the CLI. On the
local server that ``integration.zulip.server`` runs, it also acts as the
server's ``other`` member, and its owner archives the run's channels when it
closes. In another organisation, such as one on Zulip Cloud with one member
account, there is no other member: the tests that need one skip, and ``me``
archives the channels where Zulip lets it.
"""

import asyncio
import io
import json
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from integration.support import LiveRun
from integration.target import Connect, LiveTarget
from integration.zulip.server import credentials_of, default_state_dir, load_state
from scorch.application.credentials import SignIn
from scorch.errors import ChatError, ProviderError
from scorch.models import Array, Record
from scorch.providers.events import RATE_LIMITS
from scorch.providers.models import Channel, Identity
from scorch.providers.zulip import catalog
from scorch.providers.zulip.boundary import RATE_LIMITED, Method, read
from scorch.providers.zulip.identity import AccountReader
from scorch.providers.zulip.payloads import Reply, Streams, ZulipPayload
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


def connect(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[ZulipClient]:
    """A client for ``credentials``, checked as the provider checks them."""
    return open_client(validate_credentials(credentials), timeout=timeout)


class ZulipTarget(LiveTarget[ZulipClient]):
    """The organisation behind one alias, for the length of one run."""

    def __init__(
        self,
        run: LiveRun,
        *,
        state_dir: Path | None = None,
        connect: Connect[ZulipClient] = connect,
    ) -> None:
        self._state_dir = state_dir or default_state_dir()
        # The run's channels by ID, with their names for a failed archive.
        self.created: dict[int, str] = {}
        super().__init__(run, connect=connect)

    @staticmethod
    async def read_identity(client: ZulipClient) -> Identity:
        return (await AccountReader(client).read()).identity

    def _started(self, sign_in: SignIn) -> None:
        self._credentials: dict[Person, Mapping[str, str]] = {"me": sign_in.credentials}
        self.user_id = int(self.account.user_id)
        self.other_id: int | None = None
        state = load_state(self._state_dir)
        if state is None:
            return
        local: dict[Person, Mapping[str, str]] = {
            "other": credentials_of(state, "other"),
            "owner": credentials_of(state, "owner"),
        }
        try:
            other = asyncio.run(self.identity_of(local["other"]))
        except ChatError:
            # The local server is down: the tested member acts alone.
            return
        # The local server's members act only in their own organisation, and
        # only beside another person than the tested one.
        if (
            other.workspace_id == self.account.workspace_id
            and other.user_id != self.account.user_id
        ):
            self._credentials.update(local)
            self.other_id = int(other.user_id)

    def _clean_up(self) -> None:
        archiver: Person = "owner" if "owner" in self._credentials else "me"
        left: list[str] = []
        for channel_id, name in self.created.items():
            # A failed archive leaves a disposable channel; the rest are still
            # archived before the directory is released.
            try:
                self.request(archiver, f"streams/{channel_id}", Reply, method="DELETE")
            except SeedError:
                left.append(name)
        if left:
            # A member without the right to archive, as on Zulip Cloud, leaves
            # the run's channels for an administrator to archive.
            print(
                f"Not archived, archive them by hand: {', '.join(left)}",
                file=sys.stderr,
            )

    # -- plumbing -------------------------------------------------------------

    def _as[T](self, who: Person, act: Callable[[ZulipClient], Awaitable[T]]) -> T:
        async def go() -> T:
            async with self._connect(self._credentials[who], self._timeout) as client:
                return await act(client)

        return asyncio.run(go())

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

    # -- channels -------------------------------------------------------------

    def create_channel(self, suffix: str, *, private: bool = False) -> Channel:
        """A new channel of the run, which ``members`` are in.

        Subscribing also joins a channel that exists, such as one an earlier
        run with this tag kept, archived or not, even when none of the
        members is in it. The run refuses a name among the channels ``me``
        can see, rather than adopt the channel and archive it when it closes;
        subscribing to one ``me`` cannot see is refused by the server."""
        name = f"scorch-it-{self.tag}-{suffix}".lower()
        listed = self.request(
            "me", "streams", Streams, params={"exclude_archived": "false"}
        )
        if any(stream.name.casefold() == name for stream in listed.streams):
            raise SeedError(
                f"The channel {name} already exists; use another tag, or archive it."
            )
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
            # The SDK's upload goes around the provider's boundary, so it
            # waits out the server's rate limit here, as the boundary does.
            for waited in range(RATE_LIMITS.waits + 1):
                data = io.BytesIO(f"scorch-it-{self.tag}".encode())
                data.name = name
                answer = await asyncio.to_thread(client.upload_file, data)
                delay = RATE_LIMITS.seconds(answer.get("retry-after"))
                if answer.get("code") != RATE_LIMITED or delay is None:
                    break
                if waited < RATE_LIMITS.waits:
                    await asyncio.sleep(delay)
            return answer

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


# The live suite's target for Zulip aliases (integration/conftest.py).
TARGET = ZulipTarget
