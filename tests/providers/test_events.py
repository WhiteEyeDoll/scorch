import asyncio
from collections.abc import Callable

import pytest
from pydantic import ValidationError

from scorch.models import Record
from scorch.providers.events import (
    RATE_LIMITS,
    DiscoveryNote,
    DiscoveryProgress,
    RateLimits,
    RateLimitWait,
    RequestTrace,
    notify_discovery_note,
    notify_rate_limit,
    observe_discovery_notes,
    observe_discovery_progress,
    observe_rate_limits,
    observe_requests,
    per_channel,
    trace_request,
)

ENDED = RateLimitWait()


def waiting(seconds: int) -> RateLimitWait:
    return RateLimitWait(seconds=seconds)


def seconds_into(events: list[int | None]) -> Callable[[RateLimitWait], None]:
    """An observer that records each wait's seconds, None when one ends."""
    return lambda wait: events.append(wait.seconds)


def note(kind, channel_id: str) -> DiscoveryNote:
    return DiscoveryNote(kind=kind, channel_id=channel_id)


def test_notifications_without_an_observer_are_noops():
    notify_rate_limit(waiting(1))
    notify_rate_limit(ENDED)
    notify_discovery_note(note("stale_candidate", "C1"))
    notify_discovery_note(note("history_limited", "C1"))


def test_nested_scopes_replace_disable_and_restore_observers():
    outer: list[int | None] = []
    inner: list[int | None] = []
    with observe_rate_limits(seconds_into(outer)):
        notify_rate_limit(waiting(1))
        with observe_rate_limits(seconds_into(inner)):
            notify_rate_limit(waiting(2))
            with observe_rate_limits(None):
                notify_rate_limit(waiting(3))
                notify_rate_limit(ENDED)
            notify_rate_limit(ENDED)
        notify_rate_limit(ENDED)
    notify_rate_limit(waiting(4))
    assert outer == [1, None]
    assert inner == [2, None]


@pytest.mark.parametrize("error", [ValueError, asyncio.CancelledError])
def test_scope_restores_observer_after_an_error(error):
    events: list[int | None] = []
    with observe_rate_limits(seconds_into(events)):
        with pytest.raises(error), observe_rate_limits(None):
            raise error
        notify_rate_limit(waiting(1))
    assert events == [1]


@pytest.mark.parametrize("wait", [waiting(0), waiting(60), ENDED])
def test_callback_errors_propagate_and_scope_is_restored(wait):
    events: list[int | None] = []
    error = RuntimeError("observer failed")

    def fail(value):
        raise error

    with observe_rate_limits(seconds_into(events)):
        with pytest.raises(RuntimeError) as caught, observe_rate_limits(fail):
            notify_rate_limit(wait)
        assert caught.value is error
        notify_rate_limit(ENDED)
    assert events == [None]


async def test_overlapping_task_scopes_are_isolated_and_inherit_parent_observer():
    parent: list[int | None] = []
    first: list[int | None] = []
    second: list[int | None] = []
    ready = asyncio.Event()
    release = asyncio.Event()

    async def worker(events):
        notify_rate_limit(waiting(1))
        with observe_rate_limits(seconds_into(events)):
            notify_rate_limit(waiting(2))
            ready.set()
            await release.wait()
            notify_rate_limit(ENDED)
        notify_rate_limit(ENDED)

    with observe_rate_limits(seconds_into(parent)):
        first_task = asyncio.create_task(worker(first))
        await ready.wait()
        ready.clear()
        second_task = asyncio.create_task(worker(second))
        await ready.wait()
        notify_rate_limit(waiting(3))
        release.set()
        await asyncio.gather(first_task, second_task)
    notify_rate_limit(waiting(4))
    assert parent == [1, 1, 3, None, None]
    assert first == second == [2, None]


def test_discovery_note_scopes_nest_and_restore_like_rate_limits():
    outer: list[DiscoveryNote] = []
    inner: list[DiscoveryNote] = []
    with observe_discovery_notes(outer.append):
        notify_discovery_note(note("stale_candidate", "C1"))
        with observe_discovery_notes(inner.append):
            notify_discovery_note(note("history_limited", "C2"))
            with observe_discovery_notes(None):
                notify_discovery_note(note("stale_candidate", "C3"))
        with (
            pytest.raises(ValueError, match="operation failed"),
            observe_discovery_notes(None),
        ):
            raise ValueError("operation failed")
        notify_discovery_note(note("history_limited", "C4"))
    notify_discovery_note(note("stale_candidate", "C5"))
    assert outer == [note("stale_candidate", "C1"), note("history_limited", "C4")]
    assert inner == [note("history_limited", "C2")]


@pytest.mark.parametrize(
    "event",
    [
        lambda: RateLimitWait(seconds=-1),
        lambda: DiscoveryNote(kind="unknown", channel_id="C1"),  # ty: ignore[invalid-argument-type]
        lambda: DiscoveryNote(kind="stale_candidate", channel_id="C1\n"),
        lambda: DiscoveryProgress(step="search", unit="pages", done=3, total=2),
    ],
    ids=["negative-wait", "unknown-note", "control-in-channel", "done-past-total"],
)
def test_events_refuse_what_no_provider_could_report(event):
    with pytest.raises(ValidationError):
        event()


def test_discovery_progress_may_reach_its_total_or_have_none():
    done = DiscoveryProgress(step="confirm", unit="candidates", done=2, total=2)
    assert (done.done, done.total) == (2, 2)
    # A listing that only names its next page has no total to pass.
    assert DiscoveryProgress(step="channels", unit="pages", done=7).total is None


class Place(Record):
    """A provider's record of a channel, as ``per_channel`` reads it."""

    id: str
    name: str


@pytest.mark.parametrize("step", ["search", "scan"])
async def test_a_channel_by_channel_read_names_each_channel_as_it_starts(step):
    events: list[str | DiscoveryProgress] = []

    async def read(channel: Place) -> list[str]:
        events.append(f"read {channel.id}")
        if channel.id == "C3":
            raise RuntimeError("read failed")
        return [f"{channel.id}-1", f"{channel.id}-2"]

    def reading(done: int, total: int, channel_id: str | None) -> DiscoveryProgress:
        return DiscoveryProgress(
            step=step,
            unit="channels",
            done=done,
            total=total,
            channel_id=channel_id,
            channel_name=None if channel_id is None else f"name of {channel_id}",
        )

    def places(*ids: str) -> list[Place]:
        return [Place(id=place, name=f"name of {place}") for place in ids]

    with observe_discovery_progress(events.append):
        assert await per_channel(places("C1", "C2"), read, step=step) == [
            "C1-1",
            "C1-2",
            "C2-1",
            "C2-2",
        ]
        # A failed read ends nothing: no step's end follows it.
        with pytest.raises(RuntimeError):
            await per_channel(places("C3"), read, step=step)
        # Nothing to read reports nothing.
        assert await per_channel([], read, step=step) == []
    assert events == [
        reading(0, 2, "C1"),
        "read C1",
        reading(1, 2, "C2"),
        "read C2",
        reading(2, 2, None),
        reading(0, 1, "C3"),
        "read C3",
    ]
    # The name is for a display, never for a log that prints the record.
    assert "name of" not in repr(events[0])


async def test_a_channel_without_a_readable_name_is_named_by_its_id_alone():
    events: list[DiscoveryProgress] = []

    async def read(channel: Place) -> list[str]:
        return []

    with observe_discovery_progress(events.append):
        await per_channel([Place(id="C1", name="bad\x1b[2J")], read, step="search")
    assert (events[0].channel_id, events[0].channel_name) == ("C1", None)


def test_a_trace_holds_what_it_cannot_name_as_unknown():
    traces: list[RequestTrace] = []
    unnamed = type("not a name", (Exception,), {})
    with observe_requests(traces.append):
        trace_request(
            "no such/operation",
            seconds=-1.0,
            status=600,
            failure=unnamed(),
            retry_after=-1,
        )
        trace_request("chat.delete", seconds=0.5, status=429, retry_after=7)
    assert traces == [
        RequestTrace(operation="unknown", seconds=0.0, failure="unknown"),
        RequestTrace(operation="chat.delete", seconds=0.5, status=429, retry_after=7),
    ]


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (0, 0),
        (0.2, 1),
        ("59.1", 60),
        (60, 60),
        (60.5, None),
        (-1, None),
        ("soon", None),
        (True, None),
        (None, None),
        (float("nan"), None),
        (10**400, None),
        ("1" + "0" * 400, None),
        ("1_0", None),
        (" 5 ", None),
        ("1e1", None),
        ("٥", None),
    ],
)
def test_a_wait_in_seconds_is_rounded_up_within_the_longest(value, seconds):
    assert RATE_LIMITS.seconds(value) == seconds


@pytest.mark.parametrize(
    ("values", "seconds"),
    [
        (["0"], 0),
        (["10"], 10),
        (["60"], 60),
        (["61"], None),
        (["060"], None),
        (["1.5"], None),
        ([" 5"], None),
        (["-1"], None),
        (["Wed, 21 Oct 2015 07:28:00 GMT"], None),
        (["٥"], None),
        ([], None),
        (["5", "5"], None),
    ],
)
def test_a_retry_after_header_is_one_whole_number_of_seconds(values, seconds):
    assert RATE_LIMITS.header(values) == seconds


def test_a_provider_may_set_bounds_of_its_own():
    shorter = RateLimits(waits=1, longest=5)
    assert (shorter.header(["5"]), shorter.header(["6"])) == (5, None)
    assert shorter.seconds(5.5) is None
