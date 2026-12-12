"""The request boundary: bounded rate-limit waits announced before they
happen, a change's item judged again before the change is sent again,
failures without an answer sanitized with the outcome a change needs, reads
parsed or refused, and a trace of every request sent.

The real SDK runs against the local server in tests/support/wire.py.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest

from scorch.errors import AuthenticationError, ProviderError
from scorch.providers.events import (
    RATE_LIMITS,
    RateLimitWait,
    RequestTrace,
    observe_rate_limits,
    observe_requests,
)
from scorch.providers.zulip.boundary import (
    Applied,
    Request,
    Rereads,
    Seen,
    change,
    read,
)
from scorch.providers.zulip.payloads import (
    Attachments,
    MessageRow,
    OwnUser,
    Page,
    ReactedRow,
)
from scorch.providers.zulip.session import ZulipClient, open_client
from tests.support.secrets import assert_sanitized
from tests.support.wire import Answer, local_server
from tests.support.zulip import (
    ZulipServer,
    attachment,
    attachments,
    credentials,
    emoji,
    error,
    message_row,
    own_user,
    rate_limited,
    reacted_row,
    success,
)

ROUTE = "DELETE /api/v1/messages/42"


def answering(zulip: ZulipServer, *answers: object) -> None:
    """``ROUTE`` answers each of ``answers`` in turn, then the last again."""
    queue = list(answers)
    zulip.answers[ROUTE] = lambda sent: queue.pop(0) if len(queue) > 1 else queue[0]


async def there() -> Seen:
    return "there"


async def delete(
    client: ZulipClient,
    endpoint: str = "messages/42",
    *,
    recheck: Callable[[], Awaitable[Seen]] = there,
) -> Applied:
    return await change(
        client,
        Request(endpoint=endpoint, method="DELETE"),
        "message_delete",
        rereads=Rereads(recheck=recheck, read_back=there),
    )


async def test_a_rate_limit_is_waited_out_and_announced_around_the_wait(
    client, zulip, waits
):
    answering(zulip, rate_limited(0.2), success())
    events: list[RateLimitWait] = []
    with observe_rate_limits(events.append):
        assert await delete(client) == "changed"
    assert waits.delays == [1]
    assert events == [RateLimitWait(seconds=1), RateLimitWait()]
    assert zulip.routes().count(ROUTE) == 2


@pytest.mark.parametrize(
    "answer",
    [rate_limited(61), rate_limited("soon"), rate_limited(True)],
    ids=["too-long", "not-a-number", "boolean"],
)
async def test_a_wait_scorch_will_not_take_stops_without_sending_again(
    client, zulip, waits, answer
):
    answering(zulip, answer)
    with pytest.raises(ProviderError) as caught:
        await delete(client)
    assert (caught.value.code, caught.value.outcome) == ("ratelimited", "stopped")
    assert waits.delays == []
    assert zulip.routes().count(ROUTE) == 1


@pytest.mark.parametrize(
    ("found", "outcome"),
    [("there", "changed"), ("gone", "gone"), ("unseen", "item_unverifiable")],
)
async def test_a_change_is_judged_again_after_each_wait_before_it_goes_again(
    client, zulip, waits, found, outcome
):
    # The server refused the change before acting on it; the item may have
    # moved or changed meanwhile.
    answering(zulip, rate_limited(0), success())
    sent: list[int] = []

    async def recheck() -> Seen:
        sent.append(zulip.routes().count(ROUTE))
        return found

    if outcome == "item_unverifiable":
        with pytest.raises(ProviderError) as caught:
            await delete(client, recheck=recheck)
        assert (caught.value.code, caught.value.outcome) == (outcome, "refused")
    else:
        assert await delete(client, recheck=recheck) == outcome
    # Judged once, after the wait, before the change went again, if it did.
    assert sent == [1]
    assert waits.delays == [0]
    assert zulip.routes().count(ROUTE) == (2 if found == "there" else 1)


async def test_a_judgement_that_refuses_the_change_sends_nothing_again(
    client, zulip, waits
):
    answering(zulip, rate_limited(0), success())

    async def moved() -> Seen:
        raise ProviderError("message_moved", outcome="refused")

    with pytest.raises(ProviderError, match="message_moved"):
        await delete(client, recheck=moved)
    assert zulip.routes().count(ROUTE) == 1


async def test_rate_limits_are_waited_out_at_most_three_times(client, zulip, waits):
    answering(zulip, rate_limited(0))
    with pytest.raises(ProviderError, match="ratelimited"):
        await delete(client)
    assert waits.delays == [0] * RATE_LIMITS.waits
    assert zulip.routes().count(ROUTE) == RATE_LIMITS.waits + 1


async def test_a_cancelled_wait_still_ends_the_countdown_and_sends_nothing_again(
    url, zulip
):
    waiting, never = asyncio.Event(), asyncio.Event()

    async def wait(delay: float) -> None:
        waiting.set()
        await never.wait()

    answering(zulip, rate_limited(1))
    events: list[RateLimitWait] = []
    async with open_client(credentials(url), timeout=5, wait=wait) as client:
        with observe_rate_limits(events.append):
            task = asyncio.create_task(delete(client))
            await waiting.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert events == [RateLimitWait(seconds=1), RateLimitWait()]
    assert zulip.routes().count(ROUTE) == 1


async def test_a_lost_answer_to_a_change_is_uncertain_and_sanitized(url, zulip):
    def slow(sent: object) -> Answer:
        time.sleep(0.5)
        return Answer(body=b"{}")

    async with open_client(credentials(url), timeout=0.2) as client:
        answering(zulip, slow)
        with pytest.raises(ProviderError) as caught:
            await delete(client)
    assert caught.value.code == "request_failed"
    assert caught.value.outcome == "uncertain"
    assert_sanitized(caught.value, url)
    # Never sent again: the SDK's own retries are off.
    assert zulip.routes().count(ROUTE) == 1


@pytest.mark.parametrize(
    "body", [b"[]", b"{", b"{}", b'{"result": "http-error"}'], ids=str
)
async def test_an_answer_zulip_would_not_send_is_invalid(client, zulip, body):
    answering(zulip, Answer(status=200, body=body))
    with pytest.raises(ProviderError) as caught:
        await delete(client)
    assert caught.value.code == "invalid_response"
    assert caught.value.outcome == "uncertain"


async def test_a_redirect_answering_a_change_is_refused_and_uncertain(client, zulip):
    answering(zulip, Answer(status=307, headers={"Location": "/api/v1/elsewhere"}))
    with pytest.raises(ProviderError) as caught:
        await delete(client)
    assert (caught.value.code, caught.value.outcome) == (
        "redirect_rejected",
        "uncertain",
    )
    assert "GET /api/v1/elsewhere" not in zulip.routes()


async def test_a_read_is_parsed_or_refused_by_its_code(client, zulip):
    assert (await read(client, "users/me", OwnUser)).user_id == 9
    zulip.answers["GET /api/v1/users/me"] = error("UNAUTHORIZED")
    with pytest.raises(AuthenticationError) as refused:
        await read(client, "users/me", OwnUser)
    assert refused.value.code == "unauthorized"
    assert "private server text" not in str(refused.value)
    zulip.answers["GET /api/v1/users/me"] = success(user_id="9")
    with pytest.raises(ProviderError, match="invalid_response"):
        await read(client, "users/me", OwnUser)
    zulip.answers["GET /api/v1/users/me"] = {"result": "error", "code": 7}
    with pytest.raises(ProviderError, match="unknown_error"):
        await read(client, "users/me", OwnUser)


@pytest.mark.parametrize(
    "user_id", [0, -9, 2**63], ids=["zero", "negative", "too-large"]
)
async def test_an_id_zulip_could_not_have_sent_makes_the_answer_invalid(
    client, zulip, user_id
):
    zulip.answers["GET /api/v1/users/me"] = own_user(user_id=user_id)
    with pytest.raises(ProviderError, match="invalid_response"):
        await read(client, "users/me", OwnUser)


@pytest.mark.parametrize(
    ("endpoint", "model", "answer"),
    [
        (
            "messages",
            Page[MessageRow],
            success(
                messages=[message_row(1) | {"timestamp": 10**30}], found_newest=True
            ),
        ),
        (
            "messages",
            Page[MessageRow],
            success(messages=[message_row(1) | {"timestamp": -1}], found_newest=True),
        ),
        (
            "messages",
            Page[ReactedRow],
            success(messages=[reacted_row(1, emoji("thumbs up"))], found_newest=True),
        ),
        ("attachments", Attachments, attachments(attachment(1) | {"size": -1})),
        (
            "attachments",
            Attachments,
            attachments(attachment(1, create_time=10**30)),
        ),
    ],
    ids=["far-future", "before-the-epoch", "spaced-emoji", "negative-size", "time"],
)
async def test_a_value_no_record_can_hold_makes_the_answer_invalid(
    client, zulip, endpoint, model, answer
):
    zulip.answers[f"GET /api/v1/{endpoint}"] = answer
    with pytest.raises(ProviderError, match="invalid_response"):
        await read(client, endpoint, model)


async def test_each_request_is_traced_by_its_endpoint_and_method_only(client, zulip):
    answering(zulip, rate_limited(0), success())
    traces: list[RequestTrace] = []
    with observe_requests(traces.append):
        await delete(client)
    assert [(t.operation, t.status, t.retry_after) for t in traces] == [
        ("messages.delete", 429, 0),
        ("messages.delete", 200, None),
    ]


async def test_a_request_that_fails_is_traced_by_the_failures_type(client):
    traces: list[RequestTrace] = []
    with observe_requests(traces.append), local_server(ZulipServer()) as other:
        client.base_url = f"{other}api/"
    with observe_requests(traces.append), pytest.raises(ProviderError):
        await delete(client)
    [trace] = traces
    assert (trace.status, trace.failure) == (None, "ConnectionError")


async def test_a_status_http_does_not_define_is_traced_as_unknown(client, zulip):
    # The answer still counts.
    answering(zulip, Answer(status=600, body=b'{"result": "success"}'))
    traces: list[RequestTrace] = []
    with observe_requests(traces.append):
        assert await delete(client) == "changed"
    assert [(t.operation, t.status) for t in traces] == [("messages.delete", None)]


@pytest.mark.parametrize(
    ("endpoint", "operation"),
    [
        ("messages/11/reactions", "messages.reactions.delete"),
        ("attachments/1", "attachments.delete"),
        ("users/me", "users.me.delete"),
    ],
)
async def test_a_request_is_traced_by_every_part_of_its_endpoint_but_its_ids(
    client, zulip, endpoint, operation
):
    zulip.answers[f"DELETE /api/v1/{endpoint}"] = success()
    traces: list[RequestTrace] = []
    with observe_requests(traces.append):
        await delete(client, endpoint)
    assert [trace.operation for trace in traces] == [operation]
