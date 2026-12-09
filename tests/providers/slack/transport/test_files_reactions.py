"""Real SDK requests for file deletion, share completion, and reaction removal."""

from datetime import UTC, datetime

import pytest
from aiohttp import web

from scorch.errors import ProviderError
from scorch.providers.models import File, FileShare, Reaction, ShareMessage
from scorch.providers.slack import files as slack_files
from scorch.providers.slack import session as slack_session
from scorch.providers.slack.provider import SlackProvider
from tests.providers.slack.transport.support import (
    BODY,
    request_params,
    server,
    signed_in,
)
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CONVERSATION,
    COOKIE,
    TOKEN,
    TOKEN_AND_COOKIE,
    file_page_body,
    file_row,
    history_row,
)

FILE = File(
    id="F0123ABCD",
    owner_id="U123",
    created_at=datetime(2024, 1, 1, tzinfo=UTC),
    channel_ids=(),
    deletable=True,
    name="private-file-name",
)
REACTION = Reaction(
    channel_id="C123",
    message_id="1700000000.000001",
    user_id="U123",
    emoji_id="fire",
    name="fire",
    created_at=datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC),
    text="private-reacted-text",
)


# files.info's answer for FILE, unchanged since the plan: shared nowhere.
UNCHANGED = {
    "ok": True,
    "file": {
        "id": "F0123ABCD",
        "user": "U123",
        "created": 1704067200,
        "mode": "hosted",
        "channels": [],
        "groups": [],
        "ims": [],
    },
}


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        ({"ok": True}, "deleted"),
        ({"ok": False, "error": "file_not_found"}, "already_gone"),
        ({"ok": False, "error": "file_deleted"}, "already_gone"),
    ],
)
async def test_real_sdk_file_deletion_sends_the_id_once_and_reads_the_outcome(
    body, outcome
):
    requests = []

    async def handler(request):
        requests.append((request.path, request.method, await request_params(request)))
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["Cookie"] == f"d={COOKIE}"
        if request.path == "/api/files.info":
            return web.json_response(UNCHANGED)
        return web.json_response(body)

    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        assert await SlackProvider(client).delete_file(FILE) is outcome
    # Re-read right before deleting; the deletion itself is sent once.
    assert [path for path, _, _ in requests] == ["/api/files.info", "/api/files.delete"]
    assert requests[1] == ("/api/files.delete", "POST", {"file": "F0123ABCD"})


@pytest.mark.parametrize(
    ("body", "status", "code", "stop"),
    [
        ({"ok": False, "error": "cant_delete_file"}, 200, "cant_delete_file", False),
        ({"ok": False, "error": "invalid_auth"}, 200, "invalid_auth", True),
        ({"ok": False, "error": "internal_error"}, 500, "http_error", True),
        ({"ok": True, "private": "detail"}, 302, "redirect_rejected", True),
        # A 429 changed nothing whatever its body; the SDK cannot parse this one.
        (BODY, 429, "ratelimited", True),
    ],
)
async def test_real_sdk_file_deletion_failures_stop_or_continue_without_replay(
    *, body, status, code, stop
):
    paths = []

    async def handler(request):
        paths.append(request.path)
        if request.path == "/api/files.info":
            return web.json_response(UNCHANGED)
        if isinstance(body, str):
            return web.Response(
                text=body, status=status, content_type="application/json"
            )
        headers = {"Location": "/api/elsewhere"} if status == 302 else {}
        return web.json_response(body, status=status, headers=headers)

    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        with pytest.raises(ProviderError) as caught:
            await SlackProvider(client).delete_file(FILE)
    assert caught.value.code == code
    assert (caught.value.outcome != "refused") == stop
    assert caught.value.fallback != "redact"
    assert paths == ["/api/files.info", "/api/files.delete"]
    assert "private" not in str(caught.value)
    assert_sanitized(caught.value, BODY)


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        ({"ok": True}, "deleted"),
        ({"ok": False, "error": "no_reaction"}, "already_gone"),
        ({"ok": False, "error": "message_not_found"}, "already_gone"),
    ],
)
async def test_real_sdk_reaction_removal_names_the_exact_target(body, outcome):
    requests = []

    async def handler(request):
        requests.append((request.path, request.method, await request_params(request)))
        return web.json_response(body)

    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        assert await SlackProvider(client).delete_reaction(REACTION) is outcome
    assert requests == [
        (
            "/api/reactions.remove",
            "POST",
            {"name": "fire", "channel": "C123", "timestamp": "1700000000.000001"},
        )
    ]


async def test_real_sdk_reaction_removal_failure_is_sanitized_and_not_replayed():
    paths = []

    async def handler(request):
        paths.append(request.path)
        return web.json_response(
            {"ok": False, "error": "internal_error", "private": "detail"}, status=500
        )

    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        with pytest.raises(ProviderError) as caught:
            await SlackProvider(client).delete_reaction(REACTION)
    assert caught.value.code == "http_error"
    assert caught.value.outcome == "uncertain"
    assert paths == ["/api/reactions.remove"]
    assert_sanitized(caught.value, BODY)


async def test_real_sdk_file_listing_completes_omitted_shares_through_files_info():
    requests = []

    async def handler(request):
        requests.append((request.path, await request_params(request)))
        if request.path == "/api/files.list":
            return web.json_response(
                file_page_body([file_row("F0123ABCD", has_more_shares=True)])
            )
        assert request.path == "/api/files.info"
        return web.json_response(
            {
                "ok": True,
                "file": file_row(
                    "F0123ABCD",
                    groups=["G456"],
                    shares={"public": {"C123": []}, "private": {"G456": []}},
                ),
            }
        )

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        [found] = await slack_files.list_files(
            client,
            "U123",
            [CONVERSATION],
            files_scope="channels",
        )
    assert found.channel_ids == ("C123", "G456")
    assert found.deletable is True
    assert [path for path, _ in requests] == ["/api/files.list", "/api/files.info"]
    assert requests[0][1] == {
        "user": "U123",
        "channel": "C123",
        "count": "100",
        "page": "1",
    }
    assert requests[1][1] == {"file": "F0123ABCD"}


SHARED = File(
    id="F0123ABCD",
    owner_id="U123",
    created_at=datetime(2024, 1, 1, 12, tzinfo=UTC),
    channel_ids=("C123", "C999"),
    share_messages=(
        ShareMessage(channel_id="C123", message_id="1.0", author_id="U123"),
        ShareMessage(channel_id="C999", message_id="1.0", author_id="U123"),
    ),
    deletable=True,
)


@pytest.mark.parametrize(
    ("held", "sent"), [((), ""), (("F2",), "F2")], ids=["only-file", "other-file"]
)
async def test_real_sdk_share_removal_sends_the_files_the_message_keeps(held, sent):
    updates = []

    async def handler(request):
        if request.path == "/api/files.info":
            return web.json_response(
                {"ok": True, "file": file_row("F0123ABCD", ("C123", "C999"))}
            )
        if request.path == "/api/conversations.history":
            files = [{"id": "F0123ABCD"}, *({"id": file} for file in held)]
            return web.json_response(
                {
                    "ok": True,
                    "messages": [history_row("1.0", text="see", files=files)],
                    "has_more": False,
                }
            )
        assert request.path == "/api/chat.update"
        payload = await request_params(request)
        updates.append(payload)
        return web.json_response(
            {"ok": True, "channel": payload["channel"], "ts": payload["ts"]}
        )

    async with (
        server(signed_in(handler)) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        share = FileShare(file=SHARED, message=SHARED.share_messages[0])
        assert await SlackProvider(client).remove_file_share(share) == "removed"
    # The SDK joins the IDs into one comma-separated value, empty for none.
    assert updates == [
        {"channel": "C123", "ts": "1.0", "text": "see", "file_ids": sent}
    ]
