"""Reading a narrow to its end: every page, anchored on the last, and a stop
for anything that could leave messages out."""

import json
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.zulip import history
from scorch.providers.zulip.history import read_narrow
from scorch.providers.zulip.payloads import Row
from scorch.providers.zulip.session import ZulipClient, open_client
from tests.support.wire import local_server
from tests.support.zulip import SENT, ZulipServer, credentials, dm_row, pages, success

ROUTE = "GET /api/v1/messages"
NARROW = [{"operator": "is", "operand": "dm"}]


@pytest.fixture
def zulip() -> ZulipServer:
    return ZulipServer()


@pytest.fixture
def url(zulip: ZulipServer) -> Iterator[str]:
    with local_server(zulip) as address:
        yield address


@pytest.fixture
async def client(url: str) -> AsyncGenerator[ZulipClient]:
    async with open_client(credentials(url), timeout=5) as opened:
        yield opened


async def test_every_page_is_read_from_the_last_message_on(client, zulip):
    rows = [dm_row(message_id, 9, 10) for message_id in (3, 5, 8, 13, 21)]
    zulip.answers[ROUTE] = pages(rows, size=2)
    found = await read_narrow(client, NARROW, Row)
    assert [row.id for row in found] == [3, 5, 8, 13, 21]
    sent = [s.params for s in zulip.sent if s.route == ROUTE]
    assert [(params["anchor"], params.get("include_anchor")) for params in sent] == [
        ("oldest", None),
        ("5", "false"),
        ("13", "false"),
    ]
    assert json.loads(sent[0]["narrow"]) == NARROW
    assert sent[0]["num_before"] == "0"
    assert sent[0]["apply_markdown"] == "false"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (
            success(messages=[dm_row(1, 9)], found_newest=True, history_limited=True),
            "incomplete_listing",
        ),
        (
            success(messages=[dm_row(2, 9), dm_row(1, 9)], found_newest=True),
            "invalid_pagination",
        ),
        (success(messages=[], found_newest=False), "invalid_pagination"),
        (success(messages=[{"id": "1"}], found_newest=True), "invalid_response"),
        (success(messages=[dm_row(1, 9)]), "invalid_response"),
    ],
    ids=["hidden-history", "out-of-order", "no-progress", "bad-row", "no-flag"],
)
async def test_a_listing_that_could_leave_messages_out_stops(
    client, zulip, answer, code
):
    zulip.answers[ROUTE] = answer
    with pytest.raises(ProviderError) as caught:
        await read_narrow(client, NARROW, Row)
    assert caught.value.code == code


async def test_a_page_that_repeats_the_last_one_stops(client, zulip):
    # The second page starts at the first page's last message again.
    answers = iter(
        [
            success(messages=[dm_row(1, 9), dm_row(2, 9)], found_newest=False),
            success(messages=[dm_row(2, 9), dm_row(3, 9)], found_newest=True),
        ]
    )
    zulip.answers[ROUTE] = lambda sent: next(answers)
    with pytest.raises(ProviderError, match="invalid_pagination"):
        await read_narrow(client, NARROW, Row)


async def test_a_listing_longer_than_the_page_limit_stops(client, zulip, monkeypatch):
    monkeypatch.setattr(history, "PAGE_LIMIT", 2)
    zulip.answers[ROUTE] = pages([dm_row(n, 9) for n in range(1, 10)], size=2)
    with pytest.raises(ProviderError, match="pagination_limit"):
        await read_narrow(client, NARROW, Row)


async def test_a_stop_ends_the_reading_after_the_page_that_reaches_it(client, zulip):
    rows = [dm_row(message_id, 9, 10) for message_id in range(1, 9)]
    zulip.answers[ROUTE] = pages(rows, size=2)
    stop = datetime.fromtimestamp(SENT + 3, UTC)
    found = await read_narrow(client, NARROW, Row, stop=stop)
    # The second page reaches it: the rows after it are not read.
    assert [row.id for row in found] == [1, 2, 3, 4]
    assert zulip.routes().count(ROUTE) == 2
