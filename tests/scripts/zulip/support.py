"""A scripted Zulip organisation for the live suite's library and the
test-data command, on the scripted server of tests/support/zulip.py.

``SeedingZulip`` answers what seeding sends, and records each request with
the manifest as it was on disk when the request arrived. It checks nothing
itself; the tests read what it recorded. ``connect`` opens a client for
saved credentials over the scripted server's plain HTTP.
"""

import json
import re
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Any

from integration.create_test_data import provider_seeding
from integration.seeding import ProviderSeeding
from scorch.providers.zulip.session import ZulipClient, ZulipCredentials, open_client
from tests.support.wire import Answer, Request, json_answer
from tests.support.zulip import (
    Sent,
    ZulipServer,
    error,
    stream,
    streams,
    success,
    upload_path,
)

# The routes that create an item, by the kind of request, with an ID where
# one stands in the path.
_KINDS = (
    ("POST", re.compile(r"/api/v1/messages"), "message"),
    ("PATCH", re.compile(r"/api/v1/messages/\d+"), "edit"),
    ("POST", re.compile(r"/api/v1/messages/flags"), "flag"),
    ("POST", re.compile(r"/api/v1/messages/\d+/reactions"), "reaction"),
    ("POST", re.compile(r"/api/v1/user_uploads"), "upload"),
)
CREATIONS = ("message", "reaction", "upload")
FOLLOW_UPS = ("edit", "flag")
# The organisation's channels: general (3), which the user is in; random
# (4), which they are not; and the archived old (7), which they were in.
ORGANISATION: Mapping[str, object] = {
    "GET /api/v1/streams": streams(
        stream(3, "general"), stream(4, "random"), stream(7, "old", archived=True)
    ),
    "GET /api/v1/users/me/subscriptions": success(
        subscriptions=[
            {"stream_id": 3, "is_archived": False},
            {"stream_id": 7, "is_archived": True},
        ]
    ),
}


def connect(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[ZulipClient]:
    """A client for saved credentials; the scripted server speaks plain
    HTTP, which the provider's check of the address refuses."""
    return open_client(
        ZulipCredentials(
            site=credentials["site"],
            email=credentials["email"],
            api_key=credentials["api_key"],
        ),
        timeout=timeout,
    )


def seeding(provider: str) -> ProviderSeeding[Any]:
    """The test-data command's ``seeding`` seam: the alias's provider's own,
    opening its client over plain HTTP."""
    # A callable, which validation would only check is one.
    return provider_seeding(provider).model_copy(update={"connect": connect})


class Received:
    """One request seeding sent, as the organisation received it."""

    def __init__(
        self, sent: Sent, kind: str | None, manifest: dict[str, Any] | None
    ) -> None:
        self.sent = sent
        self.kind = kind
        # The manifest's document when the request arrived; None without one.
        self.manifest = manifest


class SeedingZulip:
    """One organisation's answers to seeding, and every request it received.

    Messages get IDs from 101 on, uploads from 1 on, and the attachment
    listing links each upload from the messages that hold its address.
    ``answers`` replaces the answer to a kind's n-th request, counted from 1,
    and ``on_request`` runs as each request arrives, before it is answered.
    """

    def __init__(self, *, manifest: Path | None = None) -> None:
        self.manifest = manifest
        self.answers: dict[tuple[str, int], object] = {}
        self.on_request: Callable[[Received], None] | None = None
        self.received: list[Received] = []
        self._contents: dict[int, str] = {}
        self._uploads: list[str] = []
        self.server = ZulipServer(
            {
                **ORGANISATION,
                "GET /api/v1/attachments": lambda _: success(
                    attachments=self._attachments()
                ),
            }
        )

    def __call__(self, request: Request) -> Answer:
        sent = Sent(request)
        kind = next(
            (
                name
                for method, path, name in _KINDS
                if sent.method == method and path.fullmatch(sent.path)
            ),
            None,
        )
        manifest = (
            json.loads(self.manifest.read_text())
            if self.manifest is not None and self.manifest.exists()
            else None
        )
        received = Received(sent, kind, manifest)
        self.received.append(received)
        if self.on_request is not None:
            self.on_request(received)
        if kind is None:
            return self.server(request)
        self.server.sent.append(sent)
        answer = self.answers.get((kind, len(self.sent(kind))))
        if answer is None:
            answer = self._created(kind, sent)
        return answer if isinstance(answer, Answer) else json_answer(answer)

    def sent(self, *kinds: str) -> list[Received]:
        """The requests of ``kinds``, or every request without any."""
        return [
            request for request in self.received if not kinds or request.kind in kinds
        ]

    def _created(self, kind: str, sent: Sent) -> object:
        match kind:
            case "message":
                message_id = 101 + len(self._contents)
                self._contents[message_id] = sent.params["content"]
                return success(id=message_id)
            case "flag":
                return success(messages=json.loads(sent.params["messages"]))
            case "upload":
                self._uploads.append(upload_path(len(self._uploads) + 1, "seed.txt"))
                return success(url=f"/user_uploads/{self._uploads[-1]}")
        return success()

    def _attachments(self) -> list[dict[str, object]]:
        return [
            {
                "id": number,
                "name": "seed.txt",
                "size": 1,
                "create_time": 1,
                "path_id": path,
                "message_ids": [
                    message_id
                    for message_id, content in self._contents.items()
                    if f"/user_uploads/{path})" in content
                ],
            }
            for number, path in enumerate(self._uploads, start=1)
        ]


def unanswered() -> Answer:
    """An answer that is no answer: a gateway's page instead of JSON."""
    return Answer(status=502, body=b"bad gateway")


REFUSED = error("BAD_REQUEST")
