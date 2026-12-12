"""Reading a narrow to its end: every page, anchored on the last, a stop
for anything that could leave messages out, and a note of hidden history."""

import json
from datetime import UTC, date, datetime

import pytest

from scorch.errors import ProviderError
from scorch.providers.events import DiscoveryNote, observe_discovery_notes
from scorch.providers.models import TimeBounds
from scorch.providers.zulip import history
from scorch.providers.zulip.history import Term, read_narrow
from scorch.providers.zulip.payloads import Page, Row
from tests.support.items import excluding
from tests.support.zulip import dm_row, pages, success

ROUTE = "GET /api/v1/messages"
NARROW = [Term(operator="is", operand="dm")]


async def test_every_page_is_read_from_the_last_message_on(client, zulip):
    rows = [dm_row(message_id, 9, 10) for message_id in (3, 5, 8, 13, 21)]
    zulip.answers[ROUTE] = pages(rows, size=2)
    found = await read_narrow(client, NARROW, Page[Row], channel_id=None)
    assert [row.id for row in found] == [3, 5, 8, 13, 21]
    sent = [s.params for s in zulip.sent if s.route == ROUTE]
    assert [(params["anchor"], params.get("include_anchor")) for params in sent] == [
        ("oldest", None),
        ("5", "false"),
        ("13", "false"),
    ]
    assert json.loads(sent[0]["narrow"]) == [{"operator": "is", "operand": "dm"}]
    assert sent[0]["num_before"] == "0"
    assert sent[0]["apply_markdown"] == "false"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (
            success(messages=[dm_row(2, 9), dm_row(1, 9)], found_newest=True),
            "invalid_pagination",
        ),
        (success(messages=[], found_newest=False), "invalid_pagination"),
        (success(messages=[{"id": "1"}], found_newest=True), "invalid_response"),
        (success(messages=[dm_row(1, 9)]), "invalid_response"),
    ],
    ids=["out-of-order", "no-progress", "bad-row", "no-flag"],
)
async def test_a_listing_that_could_leave_messages_out_stops(
    client, zulip, answer, code
):
    zulip.answers[ROUTE] = answer
    with pytest.raises(ProviderError) as caught:
        await read_narrow(client, NARROW, Page[Row], channel_id=None)
    assert caught.value.code == code


async def test_hidden_history_is_noted_once_and_the_rest_read(client, zulip):
    # The server hides older history, so it marks every page it answers.
    answers = iter(
        [
            success(messages=[dm_row(1, 9)], found_newest=False, history_limited=True),
            success(messages=[dm_row(2, 9)], found_newest=True, history_limited=True),
        ]
    )
    zulip.answers[ROUTE] = lambda sent: next(answers)
    notes: list[DiscoveryNote] = []
    with observe_discovery_notes(notes.append):
        found = await read_narrow(client, NARROW, Page[Row], channel_id="dm:9")
    assert [row.id for row in found] == [1, 2]
    assert notes == [DiscoveryNote(kind="history_limited", channel_id="dm:9")]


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
        await read_narrow(client, NARROW, Page[Row], channel_id=None)


async def test_a_listing_longer_than_the_page_limit_stops(client, zulip, monkeypatch):
    monkeypatch.setattr(history, "PAGE_LIMIT", 2)
    zulip.answers[ROUTE] = pages([dm_row(n, 9) for n in range(1, 10)], size=2)
    with pytest.raises(ProviderError, match="pagination_limit"):
        await read_narrow(client, NARROW, Page[Row], channel_id=None)


async def test_a_stop_ends_the_reading_after_the_page_that_reaches_it(client, zulip):
    before = date(2023, 11, 15)
    midnight = datetime(2023, 11, 15, tzinfo=UTC).timestamp()
    # The fourth message is sent at the midnight starting the day excluded.
    rows = [
        dm_row(message_id, 9, 10) | {"timestamp": int(midnight) - 4 + message_id}
        for message_id in range(1, 9)
    ]
    zulip.answers[ROUTE] = pages(rows, size=2)
    found = await read_narrow(
        client, NARROW, Page[Row], channel_id=None, bounds=excluding(before=before)
    )
    # The second page reaches it: the rows after it are not read.
    assert [row.id for row in found] == [1, 2, 3, 4]
    assert zulip.routes().count(ROUTE) == 2


async def test_a_read_from_a_date_anchors_its_later_pages_on_messages_alone(
    client, zulip, monkeypatch
):
    monkeypatch.setattr(history, "PAGE_SIZE", 2)
    # As the server pages: the first page from the date holds the message it
    # starts at besides two after it, and a full last page is not reported
    # as the newest, the empty page after it is.
    answers = iter(
        [
            success(messages=[dm_row(n, 9) for n in (1, 2, 3)], found_newest=False),
            success(messages=[dm_row(n, 9) for n in (4, 5)], found_newest=False),
            success(messages=[], found_newest=True),
        ]
    )
    zulip.answers[ROUTE] = lambda sent: next(answers)
    start = datetime(2023, 11, 14, tzinfo=UTC)
    found = await read_narrow(
        client, NARROW, Page[Row], channel_id=None, bounds=TimeBounds(start=start)
    )
    assert [row.id for row in found] == [1, 2, 3, 4, 5]
    sent = [s.params for s in zulip.sent if s.route == ROUTE]
    assert [
        (params["anchor"], params.get("anchor_date"), params.get("include_anchor"))
        for params in sent
    ] == [
        ("date", start.isoformat(), None),
        ("3", None, "false"),
        ("5", None, "false"),
    ]
