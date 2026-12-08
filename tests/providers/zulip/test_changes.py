"""Deleting and redacting through ``ZulipProvider``: one request each, what
each answer means, a read-back that tells gone from refused, and every check
made before a request. Both changes run every case."""

import hashlib
import json
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime

import pytest

from scorch.errors import AuthenticationError, ProviderError
from scorch.models import Record
from scorch.providers.models import Message
from scorch.providers.values import REDACTION_TEXT
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.session import open_client
from tests.support.wire import Answer, local_server
from tests.support.zulip import (
    USER_ID,
    ZulipServer,
    credentials,
    error,
    message_row,
    success,
)

TEXT = "private message text"
MESSAGE = Message(
    id="42",
    channel_id="3",
    author_id=str(USER_ID),
    created_at=datetime(2024, 1, 1, tzinfo=UTC),
    deletable=True,
    text=TEXT,
)
READ_BACK = "GET /api/v1/messages"


class Change(Record):
    """One change as the provider makes it, and how Zulip receives it."""

    operation: str
    route: str
    done: str
    fallback: str


DELETE = Change(
    operation="delete_message",
    route="DELETE /api/v1/messages/42",
    done="deleted",
    fallback="redact",
)
REDACT = Change(
    operation="redact_message",
    route="PATCH /api/v1/messages/42",
    done="redacted",
    fallback="delete",
)


@pytest.fixture(params=[DELETE, REDACT], ids=["delete", "redact"])
def change(request) -> Change:
    return request.param


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer()


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def provider(url: str) -> AsyncGenerator[ZulipProvider]:
    async with open_client(credentials(url), timeout=5) as client:
        yield ZulipProvider(client)


async def make(provider: ZulipProvider, change: Change, message: Message = MESSAGE):
    return await getattr(provider, change.operation)(message)


def still_there(present: bool) -> dict[str, object]:
    return success(messages=[message_row(42)] if present else [])


async def test_a_change_the_server_makes_is_one_request(provider, zulip, change):
    zulip.answers[change.route] = success()
    assert await make(provider, change) == change.done
    assert zulip.routes().count(change.route) == 1
    assert READ_BACK not in zulip.routes()


async def test_a_redaction_sends_the_marker_and_what_it_replaces(provider, zulip):
    zulip.answers[REDACT.route] = success()
    await make(provider, REDACT)
    [sent] = [sent for sent in zulip.sent if sent.route == REDACT.route]
    assert sent.params == {
        "content": REDACTION_TEXT,
        "prev_content_sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
    }


async def test_a_refused_change_of_a_message_gone_is_already_gone(
    provider, zulip, change
):
    zulip.answers[change.route] = error("BAD_REQUEST")
    zulip.answers[READ_BACK] = still_there(False)
    assert await make(provider, change) == "already_gone"
    [read] = [sent for sent in zulip.sent if sent.route == READ_BACK]
    assert json.loads(read.params["message_ids"]) == [42]


@pytest.mark.parametrize(
    "read_back",
    [still_there(True), error("BAD_REQUEST"), Answer(status=200, body=b"x")],
    ids=["present", "refused", "unreadable"],
)
async def test_a_refusal_of_a_message_still_there_lets_the_run_go_on(
    provider, zulip, change, read_back
):
    zulip.answers[change.route] = error("BAD_REQUEST")
    zulip.answers[READ_BACK] = read_back
    with pytest.raises(ProviderError) as caught:
        await make(provider, change)
    refused = caught.value
    assert (refused.code, refused.outcome, refused.fallback) == (
        "change_refused",
        "refused",
        change.fallback,
    )
    assert "private server text" not in str(refused)


async def test_a_redaction_of_a_message_edited_since_the_plan_is_refused(
    provider, zulip
):
    zulip.answers[REDACT.route] = error("EXPECTATION_MISMATCH")
    with pytest.raises(ProviderError) as caught:
        await make(provider, REDACT)
    refused = caught.value
    assert (refused.code, refused.outcome, refused.fallback) == (
        "message_changed",
        "refused",
        None,
    )


async def test_refused_credentials_stop_the_run(provider, zulip, change):
    zulip.answers[change.route] = error("UNAUTHORIZED")
    with pytest.raises(AuthenticationError) as caught:
        await make(provider, change)
    assert (caught.value.code, caught.value.outcome) == ("unauthorized", "stopped")


@pytest.mark.parametrize(
    "answer",
    [error("SOMETHING_NEW"), Answer(status=502, body=b"<html>")],
    ids=["unknown-code", "not-zulip"],
)
async def test_an_answer_scorch_does_not_know_is_uncertain(
    provider, zulip, change, answer
):
    zulip.answers[change.route] = answer
    with pytest.raises(ProviderError) as caught:
        await make(provider, change)
    assert caught.value.outcome == "uncertain"
    assert zulip.routes().count(change.route) == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"deletable": False}, "message_not_changeable"),
        ({"id": "4x"}, "message_not_changeable"),
        ({"id": "0"}, "message_not_changeable"),
        ({"channel_id": "dm:9,"}, "message_not_changeable"),
        ({"author_id": "10"}, "item_owner_mismatch"),
    ],
    ids=["not-deletable", "bad-id", "zero-id", "bad-channel", "another-author"],
)
async def test_a_target_scorch_could_not_have_found_is_never_sent(
    provider, zulip, change, changes, code
):
    target = MESSAGE.model_copy(update=changes)
    with pytest.raises(ProviderError) as caught:
        await make(provider, change, target)
    assert caught.value.code == code
    assert change.route not in zulip.routes()


async def test_a_direct_message_is_changed_like_a_channels(provider, zulip, change):
    zulip.answers[change.route] = success()
    target = MESSAGE.model_copy(update={"channel_id": "dm:9,10"})
    assert await make(provider, change, target) == change.done


async def test_the_account_a_read_bound_is_the_one_changes_must_belong_to(
    provider, zulip, change
):
    zulip.answers["GET /api/v1/streams"] = success(
        streams=[
            {
                "stream_id": 3,
                "name": "general",
                "invite_only": False,
                "is_archived": False,
            }
        ]
    )
    zulip.answers[change.route] = success()
    await provider.resolve_channels(["general"])
    asked = zulip.routes().count("GET /api/v1/users/me")
    assert await make(provider, change) == change.done
    # The bound account answers; nothing is asked again.
    assert zulip.routes().count("GET /api/v1/users/me") == asked


async def test_a_message_past_the_deletion_limit_can_still_be_redacted(provider, zulip):
    # The organisation lets the user edit it, but not delete it any more.
    past = MESSAGE.model_copy(update={"deletable": False, "editable": True})
    zulip.answers[REDACT.route] = success()
    assert await make(provider, REDACT, past) == "redacted"
    with pytest.raises(ProviderError) as caught:
        await make(provider, DELETE, past)
    assert caught.value.code == "message_not_changeable"
    assert DELETE.route not in zulip.routes()
