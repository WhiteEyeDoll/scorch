import pytest
from aiohttp import web

from scorch.cleanup import (
    CleanupStoppedError,
    MessageCleanup,
    MessageFailure,
    MessagePlan,
)
from scorch.providers.slack import session as slack_session
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.values import REDACTION_TEXT
from tests.providers.slack.transport.support import BODY, server
from tests.support.secrets import assert_sanitized
from tests.support.slack import (
    CHANNEL,
    COOKIE,
    FIRST,
    IDENTITY,
    SECOND,
    THIRD,
    TOKEN,
    TOKEN_AND_COOKIE,
    auth_test_body,
    history_row,
    message,
    redaction_blocks,
    redaction_request,
    users_info_body,
)


@pytest.mark.parametrize("bad_at", [None, 0, 1])
@pytest.mark.parametrize("already_redacted", [False, True])
async def test_real_sdk_marker_formatting_preserves_confirmed_and_uncertain_outcomes(
    bad_at, already_redacted
):
    timestamps = [FIRST, SECOND, THIRD]
    plan = MessagePlan(
        provider="slack",
        identity=IDENTITY,
        channels=(CHANNEL,),
        messages=tuple(
            message(timestamp, text=REDACTION_TEXT if already_redacted else BODY)
            for timestamp in timestamps
        ),
        action="redact",
    )
    paths = []
    updates = []
    remote_text = {}

    async def handler(request):
        paths.append(request.path)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["Cookie"] == f"d={COOKIE}"
        if request.path == "/api/auth.test":
            return web.json_response(auth_test_body())
        if request.path == "/api/users.info":
            return web.json_response(users_info_body())
        assert request.path == "/api/chat.update"
        assert request.method == "POST"
        assert request.content_type == "application/json"
        payload = await request.json()
        assert payload == redaction_request(ts=timestamps[len(updates)])
        updates.append(payload["ts"])
        remote_text[payload["ts"]] = payload["text"]
        blocks = redaction_blocks(
            BODY if bad_at == len(updates) - 1 else REDACTION_TEXT
        )
        target = {key: payload[key] for key in ("channel", "ts", "text")}
        echo = history_row(**target, blocks=blocks, attachments=[])
        return web.json_response({"ok": True, **target, "message": echo})

    async with (
        server(handler) as base_url,
        slack_session.open_client(TOKEN_AND_COOKIE) as client,
    ):
        client.base_url = base_url
        cleanup = MessageCleanup(SlackProvider(client))
        if bad_at is None:
            result = await cleanup.apply(plan)
            assert (result.redacted, result.failed) == (3, 0)
            assert result.failures == ()
            attempted = timestamps
        else:
            with pytest.raises(CleanupStoppedError) as caught:
                await cleanup.apply(plan)
            result = caught.value.result
            assert (result.redacted, result.failed) == (bad_at, 1)
            (failure,) = result.failures
            assert isinstance(failure, MessageFailure)
            assert failure.code == "invalid_update_response"
            assert failure.message_id == timestamps[bad_at]
            assert_sanitized(caught.value, BODY)
            attempted = timestamps[: bad_at + 1]
        assert result.eligible == 3
        assert result.deleted == result.already_gone == 0
        assert updates == attempted
        assert remote_text == dict.fromkeys(attempted, REDACTION_TEXT)
        assert paths == ["/api/auth.test", "/api/users.info"] + [
            "/api/chat.update"
        ] * len(attempted)
        assert client.session is not None
        assert not client.session.closed
