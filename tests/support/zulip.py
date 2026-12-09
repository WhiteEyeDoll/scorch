"""Builders for Zulip's provider tests: a scripted server on the local HTTP
server (tests/support/wire.py) and the answers Zulip sends."""

import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    File,
    FileShare,
    Identity,
    Message,
    Reaction,
    ShareMessage,
)
from scorch.providers.zulip.errors import MESSAGES, ZulipOnlyCode, adapter_error
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.selectors import parse_selection
from scorch.providers.zulip.session import ZulipClient, ZulipCredentials, open_client
from scorch.providers.zulip.settings import (
    ARCHIVED,
    EDITING_OFF,
    NOT_PERMITTED,
    past_limit,
)
from scorch.values import Choice
from tests.support.builtins import (
    ChangeCase,
    ProviderProfile,
    ResolutionCase,
    ShareCase,
)
from tests.support.secrets import NEVER_PRINT
from tests.support.wire import Answer, Request, json_answer

# Holds the marker every privacy check looks for.
API_KEY = f"zulip-private-api-key-{NEVER_PRINT}"
EMAIL = "me@example.test"
REALM_UUID = "c1fcc03f-b2e2-4922-bb4b-032d62500778"
USER_ID = 9
# When the test messages were sent: 2023-11-14 22:13:20 UTC, plus their ID
# in seconds.
SENT = 1700000000


def success(**fields: object) -> dict[str, object]:
    return {"result": "success", "msg": "", **fields}


def error(code: str, msg: str = "private server text") -> dict[str, object]:
    return {"result": "error", "code": code, "msg": msg}


def rate_limited(retry_after: object = 0) -> Answer:
    return json_answer(
        {**error("RATE_LIMIT_HIT"), "retry-after": retry_after},
        429,
        **{"Retry-After": str(retry_after)},
    )


def own_user(**fields: object) -> dict[str, object]:
    """``GET /users/me`` for the test account, with ``fields`` changed."""
    defaults = {
        "user_id": USER_ID,
        "is_bot": False,
        "full_name": "Test Me",
        "delivery_email": EMAIL,
        "email": "user9@zulip.localhost",
    }
    return success(**(defaults | fields))


# The role groups as Zulip creates them: owners (10) inside administrators
# (11), inside moderators (12), and so on up to everyone (15); the test user
# is a full member.
ROLE_GROUPS = [
    {"id": 10, "members": [8], "direct_subgroup_ids": []},
    {"id": 11, "members": [], "direct_subgroup_ids": [10]},
    {"id": 12, "members": [], "direct_subgroup_ids": [11]},
    {"id": 13, "members": [USER_ID, 10], "direct_subgroup_ids": [12]},
    {"id": 14, "members": [USER_ID, 10], "direct_subgroup_ids": [13]},
    {"id": 15, "members": [], "direct_subgroup_ids": [14]},
]


def registered(**fields: object) -> dict[str, object]:
    """``POST /register`` for the test organisation, with ``fields`` changed:
    its identity, and Zulip's default settings for deleting and editing."""
    defaults = {
        "queue_id": "queue-1",
        "zulip_feature_level": 517,
        "realm_name": "Scorch Test",
        "realm_uuid": REALM_UUID,
        "realm_can_delete_own_message_group": 15,
        "realm_can_delete_any_message_group": 11,
        "realm_message_content_delete_limit_seconds": None,
        "realm_allow_message_editing": True,
        "realm_message_content_edit_limit_seconds": None,
        "realm_user_groups": ROLE_GROUPS,
        "user_settings": {"enable_drafts_synchronization": True},
    }
    return success(**(defaults | fields))


ANSWERS: Mapping[str, object] = {
    "GET /api/v1/server_settings": success(
        zulip_version="13.3", zulip_feature_level=517
    ),
    "GET /api/v1/users/me": own_user(),
    "POST /api/v1/register": registered(),
    "DELETE /api/v1/events": success(),
}
# The user's scheduled messages and synced drafts, which every upload listing
# reads too: none.
UNSENT: Mapping[str, object] = {
    "GET /api/v1/scheduled_messages": success(scheduled_messages=[]),
    "GET /api/v1/drafts": success(count=0, drafts=[]),
}


class Sent:
    """One request the scripted server received, decoded."""

    def __init__(self, request: Request) -> None:
        self.method = request.method
        self.headers = request.headers
        parts = urlsplit(request.path)
        self.path = parts.path
        query = parse_qs(parts.query) | parse_qs(request.body.decode())
        self.params = {key: values[-1] for key, values in query.items()}

    @property
    def route(self) -> str:
        return f"{self.method} {self.path}"


class ZulipServer:
    """Answers each route from ``answers``, ANSWERS and UNSENT for the rest,
    and records what it received. An answer may be an ``Answer``, a JSON body, or a
    callable taking the request, for answers that change."""

    def __init__(self, answers: Mapping[str, object] | None = None) -> None:
        self.answers = {**ANSWERS, **UNSENT, **(answers or {})}
        self.sent: list[Sent] = []

    def __call__(self, request: Request) -> Answer:
        sent = Sent(request)
        self.sent.append(sent)
        answer = self.answers.get(sent.route, error("BAD_REQUEST", "no route"))
        if callable(answer):
            answer = answer(sent)
        return answer if isinstance(answer, Answer) else json_answer(answer)

    def routes(self) -> list[str]:
        return [sent.route for sent in self.sent]


def credentials(url: str, *, ca_file: Path | None = None) -> ZulipCredentials:
    """Credentials for the scripted server at ``url``."""
    return ZulipCredentials(
        site=url.rstrip("/"), email=EMAIL, api_key=API_KEY, ca_file=ca_file
    )


def stream(
    stream_id: int, name: str, *, private: bool = False, archived: bool = False
) -> dict[str, object]:
    """One channel of ``GET /streams``."""
    return {
        "stream_id": stream_id,
        "name": name,
        "invite_only": private,
        "is_archived": archived,
    }


def streams(*listed: dict[str, object]) -> dict[str, object]:
    return success(streams=list(listed))


def members(names: Mapping[int, str]) -> dict[str, object]:
    return success(
        members=[{"user_id": key, "full_name": value} for key, value in names.items()]
    )


def dm_row(message_id: int, *participants: int) -> dict[str, object]:
    """A direct message among ``participants``, the user among them."""
    return {
        "id": message_id,
        "type": "private",
        "timestamp": SENT + message_id,
        "display_recipient": [{"id": user_id} for user_id in participants],
    }


def pages(rows: list[dict[str, object]], *, size: int) -> object:
    """``GET /messages`` serving ``rows`` from its anchor, ``size`` at a time,
    as Zulip pages: after the anchor unless it asks for the anchor too."""

    def answer(sent: Sent) -> dict[str, object]:
        anchor = sent.params["anchor"]
        start = 0
        if anchor != "oldest":
            after = int(anchor)
            start = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if int(str(row["id"])) > after
                ),
                len(rows),
            )
        page = rows[start : start + size]
        return success(messages=page, found_newest=start + size >= len(rows))

    return answer


def message_row(
    message_id: int,
    *,
    stream_id: int | None = 3,
    participants: tuple[int, ...] = (),
    sender: int = USER_ID,
    content: str = "private message text",
) -> dict[str, object]:
    """One message of a ``sender`` narrow: in channel ``stream_id``, or, with
    ``participants``, a direct message among them."""
    row: dict[str, object] = {
        "id": message_id,
        "sender_id": sender,
        "timestamp": SENT + message_id,
        "content": content,
    }
    if participants:
        recipients = [{"id": user_id} for user_id in participants]
        return row | {"type": "private", "display_recipient": recipients}
    return row | {
        "type": "stream",
        "stream_id": stream_id,
        "display_recipient": "general",
    }


def by_narrow(rows: Mapping[str, list[dict[str, object]]]) -> object:
    """``GET /messages`` answering each narrow's rows in one page, keyed by
    the narrow's last operand as JSON: a channel's ID or a direct message's
    other participants."""

    def answer(sent: Sent) -> dict[str, object]:
        narrow = json.loads(sent.params["narrow"])
        key = json.dumps(narrow[-1]["operand"])
        return success(messages=rows.get(key, []), found_newest=True)

    return answer


def emoji(
    name: str = "thumbs_up",
    code: str = "1f44d",
    *,
    kind: str = "unicode_emoji",
    user: int = USER_ID,
) -> dict[str, object]:
    """One reaction on a message, by ``user``."""
    return {
        "emoji_name": name,
        "emoji_code": code,
        "reaction_type": kind,
        "user_id": user,
    }


def reacted_row(
    message_id: int, *reactions: dict[str, object], stream_id: int = 3
) -> dict[str, object]:
    """One message of a reaction scan, in channel ``stream_id``, by someone
    else, with ``reactions``."""
    return message_row(message_id, stream_id=stream_id, sender=10) | {
        "reactions": list(reactions)
    }


def attachment(
    attachment_id: int,
    *message_ids: int,
    name: str = "private-name.pdf",
    create_time: int = SENT,
) -> dict[str, object]:
    """One upload of ``GET /attachments``, linked from ``message_ids``; its
    address is ``upload_path``'s."""
    return {
        "id": attachment_id,
        "name": name,
        "size": 35,
        "create_time": create_time,
        "message_ids": list(message_ids),
        "path_id": upload_path(attachment_id, name),
    }


def upload_path(attachment_id: int, name: str = "private-name.pdf") -> str:
    """Where upload ``attachment_id`` is stored, after ``/user_uploads/``."""
    return f"2/ab/{attachment_id}/{name}"


def attachments(*listed: dict[str, object]) -> dict[str, object]:
    return success(attachments=list(listed))


def scheduled_row(
    scheduled_id: int,
    to: int | list[int] = 3,
    *,
    content: str = "private message text",
    at: int = SENT,
) -> dict[str, object]:
    """One of ``GET /scheduled_messages``: the test user's message to be sent
    at ``at`` to channel ``to``, or to the users ``to`` lists."""
    return {
        "scheduled_message_id": scheduled_id,
        "type": "private" if isinstance(to, list) else "stream",
        "to": to,
        "content": content,
        "rendered_content": "<p>private message text</p>",
        "scheduled_delivery_timestamp": at,
        "failed": False,
    }


def scheduled(*rows: dict[str, object]) -> dict[str, object]:
    return success(scheduled_messages=list(rows))


def by_ids(rows: list[dict[str, object]]) -> object:
    """``GET /messages`` by ID: the rows among those asked for, as the
    messages the user can see."""
    known = {row["id"]: row for row in rows}

    def answer(sent: Sent) -> dict[str, object]:
        asked = json.loads(sent.params["message_ids"])
        return success(messages=[known[key] for key in asked if key in known])

    return answer


# An organisation to resolve channels in: general (3), Project-One (4), the
# private project-two (5), and the archived project-old (7); three users, the
# test user 9 among them; and the test user's direct messages with 10, with
# 8 and 10, and with 20, a system bot such as Zulip's Notification Bot, which
# the user listing leaves out, read two to a page.
SYSTEM_BOT = 20
ORGANISATION: Mapping[str, object] = {
    "GET /api/v1/streams": streams(
        stream(3, "general"),
        stream(4, "Project-One"),
        stream(5, "project-two", private=True),
        stream(7, "project-old", archived=True),
    ),
    "GET /api/v1/users": members({8: "Test Owner", 9: "Test Me", 10: "Test Other"}),
    "GET /api/v1/messages": pages(
        [
            dm_row(11, 9, 10),
            dm_row(12, 8, 9, 10),
            dm_row(13, 9, 10),
            dm_row(14, 9, SYSTEM_BOT),
        ],
        size=2,
    ),
}


# What the shared suites need to know about Zulip; see tests/support/builtins.py.
# The rules every provider keeps, checked against a local server
# (tests/providers/test_provider_rules.py): the answers to Zulip's requests.
_ME = Identity(user_id=str(USER_ID), workspace_id=REALM_UUID)
_SENT_AT = datetime.fromtimestamp(SENT, UTC)
# The test user's message 11 in general; their upload 1, linked nowhere; and
# the share of upload 1 that message 11 holds, beside their message 12 in
# random, as LINKED reads them: targets of the change tests too
# (tests/providers/zulip/test_changes.py).
MESSAGE = Message(
    id="11",
    channel_id="id:3",
    author_id=str(USER_ID),
    created_at=_SENT_AT,
    deletable=True,
    text="private message text",
)
ORPHAN = File(
    id="1", owner_id=str(USER_ID), created_at=_SENT_AT, channel_ids=(), deletable=True
)
_HELD = ShareMessage(channel_id="id:3", message_id="11", author_id=str(USER_ID))
SHARE = FileShare(
    file=ORPHAN.model_copy(
        update={
            "channel_ids": ("id:3", "id:4"),
            "share_messages": (
                _HELD,
                ShareMessage(
                    channel_id="id:4", message_id="12", author_id=str(USER_ID)
                ),
            ),
        }
    ),
    message=_HELD,
)
# The test user's message 5, scheduled to be sent in general at SENT.
SCHEDULED = MESSAGE.model_copy(update={"id": "5", "scheduled": True})
# The test user's thumbs up on message 11 in general, sent at SENT + 11.
REACTION = Reaction(
    channel_id="id:3",
    message_id="11",
    user_id=str(USER_ID),
    emoji_id="unicode_emoji:1f44d",
    name="thumbs_up",
    created_at=datetime.fromtimestamp(SENT + 11, UTC),
)
LINKED = [
    message_row(11, content="see [file](/user_uploads/2/ab/1/private-name.pdf)"),
    message_row(
        12, stream_id=4, content="[file](/user_uploads/2/ab/1/private-name.pdf)"
    ),
]
_ANSWERS: Mapping[str, object] = {
    "GET /api/v1/streams": streams(stream(3, "general"), stream(4, "random")),
    "GET /api/v1/attachments": attachments(attachment(1)),
    "GET /api/v1/messages": by_ids(LINKED),
    "DELETE /api/v1/messages/11": success(),
    "PATCH /api/v1/messages/11": success(),
    "DELETE /api/v1/attachments/1": success(),
    "DELETE /api/v1/messages/11/reactions": success(),
}


@asynccontextmanager
async def _open_at(url: str) -> AsyncGenerator[ZulipProvider]:
    async with open_client(credentials(url), timeout=5) as client:
        yield ZulipProvider(client)


def _case(
    capability: ProviderCapability,
    item: object,
    *,
    write: str,
    answers: Mapping[str, object] = _ANSWERS,
) -> ChangeCase:
    server = ZulipServer(answers)
    return ChangeCase(
        capability=capability,
        respond=server,
        is_write=lambda request: Sent(request).route == write,
        rate_limited=rate_limited(),
        item=item,
    )


async def _unseen(provider: ZulipProvider) -> list[File]:
    """The uploads in general, one of them also linked where the user
    cannot see."""
    channels = await provider.resolve_channels(["general"])
    return await provider.list_files(_ME, channels, files_scope="channels")


PROFILE = ProviderProfile(
    sdk_packages=("zulip", "requests"),
    request_methods=("zulip.Client.call_endpoint",),
    offline=lambda: ZulipProvider(MagicMock(spec=ZulipClient)),
    shared_error=adapter_error,
    own_codes=Choice[ZulipOnlyCode](ZulipOnlyCode).values,
    messages=MESSAGES,
    # The time limit's reason names the organisation's limit, such as its
    # default ten minutes.
    ineligibilities=(
        ARCHIVED,
        NOT_PERMITTED,
        EDITING_OFF,
        past_limit(600, "delete"),
        past_limit(600, "edit"),
    ),
    parse_selection=parse_selection,
    open_at=_open_at,
    changes=(
        _case("message_delete", MESSAGE, write="DELETE /api/v1/messages/11"),
        _case("message_redact", MESSAGE, write="PATCH /api/v1/messages/11"),
        _case("file_delete", ORPHAN, write="DELETE /api/v1/attachments/1"),
        _case(
            "file_share_remove",
            SHARE,
            write="PATCH /api/v1/messages/11",
            answers={
                **_ANSWERS,
                "GET /api/v1/attachments": attachments(attachment(1, 11, 12)),
            },
        ),
        _case(
            "reaction_delete", REACTION, write="DELETE /api/v1/messages/11/reactions"
        ),
        _case(
            "scheduled_message_delete",
            SCHEDULED,
            write="DELETE /api/v1/scheduled_messages/5",
            answers={
                **_ANSWERS,
                "GET /api/v1/scheduled_messages": scheduled(scheduled_row(5)),
                "DELETE /api/v1/scheduled_messages/5": success(),
            },
        ),
    ),
    resolution=ResolutionCase(
        respond=ZulipServer(ORGANISATION),
        references=("general", "dm:10", "dm:8,10", f"dm:{SYSTEM_BOT}"),
    ),
    unreadable_shares=ShareCase(
        respond=ZulipServer(
            {**_ANSWERS, "GET /api/v1/attachments": attachments(attachment(1, 11, 99))}
        ),
        listing=_unseen,
    ),
)
