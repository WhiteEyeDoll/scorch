"""Builders for Slack adapter tests: SDK responses, payloads, and a mock client.

Responses are the SDK's own ``AsyncSlackResponse``, so production validation
sees what it would; a ``*_body`` builder gives local-server tests the same
JSON. Bodies are deliberately untyped: tests also send what Slack never should.
"""

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp.client_reqrep import ConnectionKey
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient
from slack_sdk.web.async_slack_response import AsyncSlackResponse

from scorch.errors import ProviderError
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    File,
    FileShare,
    Identity,
    Message,
    Reaction,
    ShareMessage,
    TimeBounds,
)
from scorch.providers.slack.catalog import Conversation
from scorch.providers.slack.channel_resolution import resolve_channels
from scorch.providers.slack.errors import MESSAGES, SlackOnlyCode, adapter_error
from scorch.providers.slack.files import NOT_AN_UPLOAD, SHARES_INCOMPLETE
from scorch.providers.slack.identity import account_ids
from scorch.providers.slack.message_discovery import (
    ARCHIVED_EDITS,
    NOT_USER_CONTENT,
    discover_messages,
)
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.scopes import USER_SCOPES
from scorch.providers.slack.selectors import ConversationType, parse_selection
from scorch.providers.slack.session import SlackCredentials, open_client
from scorch.providers.values import REDACTION_TEXT
from scorch.values import Choice
from tests.support.builtins import (
    ChangeCase,
    ProviderProfile,
    ResolutionCase,
    ShareCase,
)
from tests.support.secrets import NEVER_PRINT, assert_sanitized
from tests.support.wire import Answer, RecordedWaits, Request, json_answer

# The credentials Slack's suites plant, in the forms Slack gives them,
# such as the user token an app's sign-in must return; each holds the
# marker every privacy check looks for.
TOKEN = f"xoxp-private-token-{NEVER_PRINT}"
COOKIE = f"xoxd-private-cookie-{NEVER_PRINT}"
# A rotating sign-in's access and refresh tokens.
ROTATING_TOKEN = f"xoxe.xoxp-private-rotating-token-{NEVER_PRINT}"
REFRESH_TOKEN = f"xoxe-1-private-refresh-token-{NEVER_PRINT}"
# An app's client secret, and a sign-in's single-use authorization code.
CLIENT_SECRET = f"private-client-secret-{NEVER_PRINT}"
AUTHORIZATION_CODE = f"private-one-use-code-{NEVER_PRINT}"

FIRST = "1700000000.000001"
SECOND = "1700000000.000002"
THIRD = "1700000000.000003"
# What a Slack session sends: a token alone, as an app's sign-in, or with a
# d cookie, as a browser session's.
TOKEN_ONLY = SlackCredentials(token=TOKEN)
TOKEN_AND_COOKIE = SlackCredentials(token=TOKEN, cookie=COOKIE)

IDENTITY = Identity(user_id="U123", workspace_id="T123")
# IDENTITY with the labels ``mock_client`` reports for it.
LABELLED_IDENTITY = Identity(
    user_id="U123", workspace_id="T123", user="me@example.test", workspace="team"
)
CHANNEL = Channel(id="C123", name="general", kind="public")
# The same channel as resolution hands it to discovery.
CONVERSATION = Conversation(
    id="C123", name="general", conversation_type="public_channel"
)
# The same channel as a listing or conversations.info states it: not archived.
LISTED_CONVERSATION = Conversation(
    id="C123", name="general", conversation_type="public_channel", archived=False
)
# The signed-in user's direct messages with U456.
DIRECT_MESSAGE = Conversation(
    id="D123", name="dm:U456", conversation_type="im", archived=False, peer="U456"
)
READ_SCOPES = "channels:read,groups:read,im:read,mpim:read"
# What a browser session holds, and what conversations.list accepts.
SESSION_SCOPES = "identify,read,post,client,apps"
LISTING_ACCEPTS = "channels:read,groups:read,mpim:read,im:read,read"
# The user scopes a Slack app grant holds, as ``oauth.v2.access`` lists them.
SCOPE = ",".join(USER_SCOPES)
# The connection aiohttp reports for a request to Slack's API host.
CONNECTION_KEY = ConnectionKey(
    host="slack.com",
    port=443,
    is_ssl=True,
    ssl=True,
    proxy=None,
    proxy_auth=None,
    proxy_headers_hash=None,
    server_hostname=None,
)


def sdk_response(
    data: Any, status: int = 200, *, headers: dict[str, str] | None = None
) -> AsyncSlackResponse:
    """The SDK's own response type, as a named SDK method returns it."""
    return AsyncSlackResponse(
        client=None,
        http_verb="POST",
        api_url="https://slack.com/api/test",
        req_args={},
        data=data,
        headers=headers or {},
        status_code=status,
    )


def api_error(code: Any = "internal_error", *, status: int = 200, ok: Any = False):
    """The SDK's exception for a refused request, carrying credentials in its text."""
    return SlackApiError(
        f"Private SDK error {TOKEN} {COOKIE}",
        sdk_response({"ok": ok, "error": code}, status=status),
    )


def auth_test_body(identity: Identity = IDENTITY, **changes: Any) -> dict[str, Any]:
    """The JSON of an ``auth.test`` answer for ``identity``."""
    return {
        "ok": True,
        "user_id": identity.user_id,
        "team_id": identity.workspace_id,
        "user": "me",
        "team": "team",
    } | changes


def auth_test(identity: Identity = IDENTITY, **changes: Any) -> AsyncSlackResponse:
    """An ``auth.test`` answer for ``identity``."""
    return sdk_response(auth_test_body(identity, **changes))


def users_info_body(
    identity: Identity = IDENTITY, *, email: object = "me@example.test"
) -> dict[str, Any]:
    """The JSON of a ``users.info`` answer for ``identity``'s user."""
    return {
        "ok": True,
        "user": {
            "id": identity.user_id,
            "team_id": identity.workspace_id,
            "profile": {"email": email},
        },
    }


def users_info(
    identity: Identity = IDENTITY, *, email: object = "me@example.test"
) -> AsyncSlackResponse:
    """A ``users.info`` answer for ``identity``'s user, with ``email``."""
    return sdk_response(users_info_body(identity, email=email))


def conversation_row(
    channel_id: str,
    name: str | None = None,
    kind: ConversationType = "public_channel",
    **fields: object,
) -> dict[str, object]:
    """A ``conversations.list`` or ``conversations.info`` row with its type flags."""
    if kind == "im":
        # Use the documented sparse IM shape, not invented mandatory flags.
        row: dict[str, object] = {"id": channel_id, "is_im": True, "user": "U456"}
        if name is not None:
            row["name"] = name
    else:
        row = {
            "id": channel_id,
            "name": name if name is not None else "general",
            "is_im": False,
            "is_mpim": kind == "mpim",
            "is_private": kind in ("private_channel", "mpim"),
            "is_archived": False,
        }
    row.update(fields)
    return row


def info_by_id(*rows: Mapping[str, object]) -> Callable[..., AsyncSlackResponse]:
    """A ``conversations.info`` side effect answering with the requested row."""
    by_id = {row["id"]: row for row in rows}
    return lambda *, channel, **_: sdk_response({"ok": True, "channel": by_id[channel]})


def catalog_request(cursor: str | None = None) -> dict[str, Any]:
    """The ``conversations.list`` arguments of one page of a broad listing."""
    return {
        "types": "public_channel,private_channel",
        "exclude_archived": False,
        "limit": 200,
        "cursor": cursor,
        "team_id": "T123",
    }


def catalog_response(
    rows: list[dict[str, object]],
    *,
    cursor: str = "",
    scopes: str | None = READ_SCOPES,
    accepted: str | None = None,
    **fields: object,
) -> AsyncSlackResponse:
    """One ``conversations.list`` page; a None header value leaves the header out.

    ``scopes`` is the credential's ``X-OAuth-Scopes``, and ``accepted`` the
    method's ``X-Accepted-OAuth-Scopes``.
    """
    headers = {
        name: value
        for name, value in (
            ("X-OAuth-Scopes", scopes),
            ("X-Accepted-OAuth-Scopes", accepted),
        )
        if value is not None
    }
    return sdk_response(
        {
            "ok": True,
            "channels": rows,
            "response_metadata": {"next_cursor": cursor},
            **fields,
        },
        headers=headers,
    )


def search_hit(ts: Any = FIRST, *, user="U123", channel="C123", **fields):
    """One ``search.messages`` hit."""
    return {"ts": ts, "user": user, "channel": {"id": channel}, **fields}


def history_row(ts=FIRST, **fields):
    """One ``conversations.history`` or ``conversations.replies`` row."""
    return {"type": "message", "ts": ts, "user": "U123", "text": "post", **fields}


def search_body(matches, *, total=None, page=1, pages=1, count=None):
    """The JSON of one ``search.messages`` page; ``total`` defaults to its hits."""
    total = len(matches) if total is None else total
    paging = {"page": page, "pages": pages, "total": total}
    if count is not None:
        paging["count"] = count
    return {
        "ok": True,
        "messages": {"matches": matches, "total": total, "paging": paging},
    }


def search_request(query: str) -> dict[str, Any]:
    """The ``search.messages`` arguments of a search's first page."""
    return {
        "query": query,
        "sort": "timestamp",
        "sort_dir": "asc",
        "count": 100,
        "page": 1,
    }


def search_response(matches, *, total=None, page=1, pages=1, count=None):
    return sdk_response(
        search_body(matches, total=total, page=page, pages=pages, count=count)
    )


def history_response(rows, **fields):
    return sdk_response({"ok": True, "messages": rows, **fields})


def file_row(
    identifier: str = "F1", shared_in: Sequence[str] = ("C123",), /, **fields: object
) -> dict[str, object]:
    """One ``files.list`` or ``files.info`` row, shared publicly in ``shared_in``
    by its owner, with one message in each.

    Both are positional-only, so ``fields`` may name any other row field.
    """
    return {
        "id": identifier,
        "user": "U123",
        "created": 1704110400,  # 2024-01-01T12:00:00Z
        "mode": "snippet",
        "filetype": "text",
        "size": 35,
        "name": "private-name.txt",
        "title": "Private title",
        "channels": list(shared_in),
        "groups": [],
        "ims": [],
        "shares": {
            "public": {
                channel: [{"ts": "1.0", "share_user_id": "U123"}]
                for channel in shared_in
            }
        },
        **fields,
    }


def file_info(row: Mapping[str, object]) -> AsyncSlackResponse:
    """``files.info`` answering with ``row``, such as one ``file_row`` built."""
    return sdk_response({"ok": True, "file": row})


def file_page_body(
    files: list[dict[str, object]],
    *,
    total: int | None = None,
    page: int = 1,
    pages: int = 1,
    count: int = 100,
) -> dict[str, Any]:
    """The JSON of one ``files.list`` page; ``total`` defaults to the files on it."""
    total = len(files) if total is None else total
    return {
        "ok": True,
        "files": files,
        "paging": {"count": count, "total": total, "page": page, "pages": pages},
    }


def file_page(
    files: list[dict[str, object]],
    *,
    total: int | None = None,
    page: int = 1,
    pages: int = 1,
    count: int = 100,
) -> AsyncSlackResponse:
    """One ``files.list`` page, as ``file_page_body`` builds it."""
    return sdk_response(
        file_page_body(files, total=total, page=page, pages=pages, count=count)
    )


def redaction_request(channel: str = "C123", ts: str = FIRST) -> dict[str, Any]:
    """The ``chat.update`` arguments that redact one message: the marker in
    place of its text, its blocks and attachments cleared, nothing parsed."""
    return {
        "channel": channel,
        "ts": ts,
        "text": REDACTION_TEXT,
        "blocks": [],
        "attachments": [],
        "parse": "none",
        "link_names": False,
    }


def share_of(
    file_id: str,
    *,
    owner_id: str = "U123",
    deletable: bool = True,
    channel_id: str = "C123",
    message_id: str = "1.0",
    author_id: str = "U123",
    removable: bool | None = None,
) -> FileShare:
    """``author_id``'s share in ``channel_id`` of ``owner_id``'s file
    ``file_id``, which a message of the user's also shares in C999."""
    holder = ShareMessage(
        channel_id=channel_id,
        message_id=message_id,
        author_id=author_id,
        removable=removable,
    )
    file = File(
        id=file_id,
        owner_id=owner_id,
        created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
        channel_ids=(holder.channel_id, "C999"),
        share_messages=(
            holder,
            ShareMessage(channel_id="C999", message_id="1.0", author_id="U123"),
        ),
        deletable=deletable,
    )
    return FileShare(file=file, message=holder)


def redacted_body(
    channel: str = "C123", ts: str = FIRST, **fields: object
) -> dict[str, Any]:
    """The JSON of ``chat.update`` redacting one message, echoing the marker."""
    return {"ok": True, "channel": channel, "ts": ts, "text": REDACTION_TEXT, **fields}


def redaction_blocks(
    text: str = REDACTION_TEXT, **fields: object
) -> list[dict[str, object]]:
    """Slack's canonical marker-only user-message formatting."""
    return [
        {
            "type": "rich_text",
            "block_id": "generated-marker-block",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [{"type": "text", "text": text}],
                }
            ],
            **fields,
        }
    ]


def message(
    timestamp: str = FIRST,
    *,
    channel_id: str = "C123",
    author_id: str = "U123",
    deletable: bool = True,
    text: str = "",
    scheduled: bool = False,
) -> Message:
    """The user's message at ``timestamp`` in #general, validated like any;
    ``scheduled`` makes it one to be sent then."""
    return Message(
        id=timestamp,
        channel_id=channel_id,
        author_id=author_id,
        created_at=datetime(2023, 11, 14, 22, 13, 20, 1, tzinfo=UTC),
        deletable=deletable,
        text=text,
        scheduled=scheduled,
    )


def assert_no_conversation_read(client: AsyncMock) -> None:
    """Nothing was listed, no conversation read, and no user looked up."""
    client.conversations_list.assert_not_awaited()
    client.conversations_info.assert_not_awaited()
    client.users_info.assert_not_awaited()


def assert_nothing_changed(client: AsyncMock) -> None:
    """No message was deleted or edited."""
    client.chat_delete.assert_not_awaited()
    client.chat_update.assert_not_awaited()


async def owned_by_identity(owner: object) -> None:
    """The owner check of a change made without a provider: ``IDENTITY``,
    whom ``mock_client`` signs in as, must own the item."""
    if owner != IDENTITY.user_id:
        raise adapter_error("item_owner_mismatch")


def mock_client() -> AsyncMock:
    """A client whose named SDK methods answer for ``IDENTITY`` in ``#general``."""
    client = AsyncMock(spec=AsyncWebClient)
    client.token = TOKEN
    client.headers = {"Cookie": f"d={COOKIE}"}
    client.session = MagicMock()
    client.session.closed = False
    client.session.close = AsyncMock()
    client.auth_test.return_value = auth_test()
    client.users_info.return_value = users_info()

    def info(*, channel):
        if channel.startswith("D"):
            row = conversation_row(channel, kind="im")
        else:
            name = "general" if channel == "C123" else channel.lower()
            row = conversation_row(channel, name)
        return sdk_response({"ok": True, "channel": row})

    client.conversations_info.side_effect = info
    client.conversations_list.return_value = catalog_response(
        [conversation_row("C123", "general")]
    )
    client.search_messages.return_value = search_response([])
    client.conversations_history.return_value = history_response([])
    client.conversations_replies.return_value = history_response([])
    client.chat_delete.side_effect = lambda *, channel, ts: sdk_response(
        {"ok": True, "channel": channel, "ts": ts}
    )
    client.chat_update.side_effect = lambda **kwargs: sdk_response(
        redacted_body(kwargs["channel"], kwargs["ts"])
    )
    return client


def discovery_client(matches=None, *, records=None) -> AsyncMock:
    """A mock client whose search finds ``matches``, and history ``records``."""
    client = mock_client()
    matches = [search_hit()] if matches is None else matches
    if records is None:
        records = [
            {
                "type": "message",
                **{key: value for key, value in raw.items() if key != "channel"},
            }
            for raw in matches
            if raw["channel"]["id"] == "C123"
        ]
    client.search_messages.return_value = search_response(matches)
    client.conversations_history.return_value = history_response(records)
    return client


def oauth_access_body() -> dict[str, Any]:
    """The JSON of ``oauth.v2.access`` granting ``IDENTITY`` a non-rotating token."""
    return {
        "ok": True,
        "team": {"id": "T123"},
        "authed_user": {
            "id": "U123",
            "token_type": "user",
            "access_token": TOKEN,
            "scope": SCOPE,
        },
    }


def rotated_access_body() -> dict[str, Any]:
    """The JSON of ``oauth.v2.access`` renewing a rotating token."""
    return {
        "ok": True,
        "token_type": "user",
        "access_token": ROTATING_TOKEN,
        "refresh_token": REFRESH_TOKEN,
        "expires_in": 43200,
    }


class ObserverAbortError(Exception):
    """A library caller's own exception, raised from its discovery callback."""


async def discover(
    client: AsyncWebClient,
    channels: Sequence[Conversation] = (CONVERSATION,),
    *,
    bounds: TimeBounds = ALL_DATES,
    wait: RecordedWaits | None = None,
) -> list[Message]:
    """Discover ``IDENTITY``'s messages in ``channels`` without ever sleeping."""
    return await discover_messages(
        client, "U123", channels, bounds=bounds, wait=wait or RecordedWaits()
    )


async def failed_discovery(client: AsyncWebClient) -> ProviderError:
    """The error discovering ``IDENTITY``'s messages stops with, which holds
    no private value."""
    with pytest.raises(ProviderError) as caught:
        await discover(client)
    assert_sanitized(caught.value)
    return caught.value


async def resolve(
    client: AsyncWebClient, include: Sequence[str], *, exclude: Sequence[str] = ()
) -> list[Conversation]:
    """Resolve as ``SlackProvider`` does, keeping the adapter's channel details.

    Selectors are checked before any request, then ``auth.test`` names the
    workspace whose channels are resolved.
    """
    selection = parse_selection(include, exclude)
    signed_in = await account_ids(client)
    selected = await resolve_channels(client, selection, team_id=signed_in.workspace_id)
    return list(selected.items)


# What the shared suites need to know about Slack; see tests/support/builtins.py.
# The rules every provider keeps, checked against a local server
# (tests/providers/test_provider_rules.py): the answers to Slack's requests.
_ORPHAN = file_row("F1", ())
_UNREPORTED = file_row("F1", (), has_more_shares=True)
_ANSWERS: Mapping[str, Mapping[str, object]] = {
    "/api/auth.test": auth_test_body(),
    "/api/users.info": users_info_body(),
    "/api/chat.delete": {"ok": True, "channel": "C123", "ts": FIRST},
    "/api/chat.update": redacted_body(
        message=history_row(
            channel="C123",
            text=REDACTION_TEXT,
            blocks=redaction_blocks(),
            attachments=[],
        ),
    ),
    "/api/files.info": {"ok": True, "file": _ORPHAN},
    "/api/files.delete": {"ok": True},
    "/api/reactions.remove": {"ok": True},
}
_WRITES = frozenset(
    {
        "/api/chat.delete",
        "/api/chat.update",
        "/api/files.delete",
        "/api/reactions.remove",
    }
)


def _path(request: Request) -> str:
    return request.path.split("?", 1)[0]


def _respond(
    answers: Mapping[str, Mapping[str, object]],
) -> Callable[[Request], Answer]:
    def respond(request: Request) -> Answer:
        return json_answer(answers[_path(request)])

    return respond


@asynccontextmanager
async def _open_at(url: str) -> AsyncGenerator[SlackProvider]:
    async with open_client(TOKEN_ONLY) as client:
        client.base_url = f"{url}api/"
        yield SlackProvider(client)


def _case(
    capability: ProviderCapability,
    item: object,
    *,
    answers: Mapping[str, Mapping[str, object]] = _ANSWERS,
) -> ChangeCase:
    return ChangeCase(
        capability=capability,
        respond=_respond(answers),
        is_write=lambda request: _path(request) in _WRITES,
        rate_limited=json_answer(
            {"ok": False, "error": "ratelimited"}, 429, **{"Retry-After": "0"}
        ),
        item=item,
    )


_FILE = File(
    id="F1",
    owner_id="U123",
    created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
    channel_ids=(),
    deletable=True,
)
# A file shared in C123 and beyond it, and the message that shares it in
# C123, which keeps its text when the file is taken out.
_SHARED = file_row("F1", ("C123", "C999"))
_HOLDER = ShareMessage(channel_id="C123", message_id="1.0", author_id="U123")
_SHARE = FileShare(
    file=_FILE.model_copy(
        update={
            "channel_ids": ("C123", "C999"),
            "share_messages": (
                _HOLDER,
                ShareMessage(channel_id="C999", message_id="1.0", author_id="U123"),
            ),
        }
    ),
    message=_HOLDER,
)
_SHARE_ANSWERS: Mapping[str, Mapping[str, object]] = {
    **_ANSWERS,
    "/api/files.info": {"ok": True, "file": _SHARED},
    "/api/conversations.history": {
        "ok": True,
        "messages": [history_row("1.0", text="see this", files=[{"id": "F1"}])],
        "has_more": False,
    },
    "/api/chat.update": {"ok": True, "channel": "C123", "ts": "1.0"},
}
_REACTION = Reaction(
    channel_id="C123",
    message_id=FIRST,
    user_id="U123",
    emoji_id="fire",
    name="fire",
    created_at=datetime(2023, 11, 14, 22, 13, 20, 1, tzinfo=UTC),
)

# A public channel, and a direct message, each listed and described alike.
_CONVERSATIONS: Mapping[ConversationType, dict[str, object]] = {
    "public_channel": conversation_row("C123", "general"),
    "im": conversation_row("D123", kind="im"),
}


def _resolution(request: Request) -> Answer:
    """Answers channel resolution: ``conversations.list`` of the types it
    asks for, with the read scopes, and ``conversations.info`` by ID."""
    parts = urlsplit(request.path)
    asked = parse_qs(parts.query) | parse_qs(request.body.decode())
    if parts.path == "/api/conversations.list":
        types = asked["types"][0].split(",")
        rows = [row for kind, row in _CONVERSATIONS.items() if kind in types]
        return json_answer(
            {"ok": True, "channels": rows, "response_metadata": {"next_cursor": ""}},
            **{"X-OAuth-Scopes": READ_SCOPES},
        )
    if parts.path == "/api/conversations.info":
        by_id = {row["id"]: row for row in _CONVERSATIONS.values()}
        return json_answer({"ok": True, "channel": by_id[asked["channel"][0]]})
    return json_answer(_ANSWERS[parts.path])


PROFILE = ProviderProfile(
    sdk_packages=("slack_sdk", "aiohttp"),
    request_methods=("slack_sdk.web.async_client.AsyncWebClient.api_call",),
    offline=lambda: SlackProvider(mock_client()),
    shared_error=adapter_error,
    own_codes=Choice[SlackOnlyCode](SlackOnlyCode).values,
    messages=MESSAGES,
    ineligibilities=(
        NOT_USER_CONTENT,
        ARCHIVED_EDITS,
        NOT_AN_UPLOAD,
        SHARES_INCOMPLETE,
    ),
    parse_selection=parse_selection,
    open_at=_open_at,
    changes=(
        _case("message_delete", message()),
        _case("message_redact", message(text="private")),
        _case("file_delete", _FILE),
        _case("file_share_remove", _SHARE, answers=_SHARE_ANSWERS),
        _case("reaction_delete", _REACTION),
    ),
    resolution=ResolutionCase(
        respond=_resolution, references=("general", "set:direct_messages")
    ),
    unreadable_shares=ShareCase(
        respond=_respond(
            {
                **_ANSWERS,
                "/api/files.list": file_page_body([_UNREPORTED]),
                "/api/files.info": {"ok": True, "file": _UNREPORTED},
            }
        ),
        listing=lambda p: p.list_files(IDENTITY, [], files_scope="orphaned"),
    ),
)
