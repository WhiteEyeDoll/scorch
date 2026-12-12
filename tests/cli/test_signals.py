"""SIGTERM and SIGHUP end a command as Ctrl-C does, unless someone chose otherwise.

The cleanup and sign-in tests show what a command reports; these show the
handlers: a stop does whatever Ctrl-C would do at that moment, a blocking
prompt is interrupted, also by a single Ctrl-C inside an event loop, a signal
set to be ignored or given a handler of its own keeps it, and every handler
is put back.
"""

import asyncio
import signal
import sys

import pytest
import typer

from scorch.cli.console import (
    read_answer,
    read_confirmation,
    read_line,
    terminations_as_interrupts,
)

TERMINATING = pytest.mark.parametrize(
    "sent",
    [signal.SIGTERM, signal.SIGHUP],
    ids=lambda sent: signal.Signals(sent).name,
)


def _answering_after(sent: signal.Signals, answered: list[str]):
    """A prompt that receives ``sent`` while it waits, then answers."""

    def prompt(*args: object, **kwargs: object) -> str:
        signal.raise_signal(sent)
        answered.append("DELETE")
        return "DELETE"

    return prompt


@TERMINATING
@pytest.mark.parametrize("in_loop", [False, True], ids=["plain", "in-loop"])
def test_a_termination_at_the_prompt_is_no_answer(monkeypatch, sent, in_loop):
    answered: list[str] = []
    monkeypatch.setattr(typer, "prompt", _answering_after(sent, answered))

    async def confirm() -> str:
        return read_confirmation("Type DELETE")

    with terminations_as_interrupts():
        answer = asyncio.run(confirm()) if in_loop else read_confirmation("Type DELETE")
    assert answer == ""
    assert answered == []
    assert signal.getsignal(sent) == signal.SIG_DFL


@TERMINATING
def test_a_termination_in_an_event_loop_cancels_it_as_ctrl_c_does(sent):
    reached: list[str] = []

    async def run() -> None:
        signal.raise_signal(sent)
        await asyncio.sleep(60)
        reached.append("after the stop")

    with terminations_as_interrupts(), pytest.raises(KeyboardInterrupt):
        asyncio.run(run())
    assert reached == []
    assert signal.getsignal(sent) == signal.SIG_DFL


@TERMINATING
def test_a_second_termination_in_an_event_loop_raises_where_it_lands(sent):
    # The first cancels the task, which goes on finishing what it does; the
    # second raises at once, as a second Ctrl-C does.
    reached: list[str] = []

    async def run() -> None:
        try:
            signal.raise_signal(sent)
            await asyncio.sleep(60)
        finally:
            signal.raise_signal(sent)
            reached.append("after the second stop")

    with terminations_as_interrupts(), pytest.raises(KeyboardInterrupt):
        asyncio.run(run())
    assert reached == []


@TERMINATING
def test_a_termination_outside_an_event_loop_raises_as_ctrl_c_does(sent):
    # Such as between a command's two loops, or while one shuts down.
    with terminations_as_interrupts(), pytest.raises(KeyboardInterrupt):
        signal.raise_signal(sent)
    assert signal.getsignal(sent) == signal.SIG_DFL


@TERMINATING
def test_a_termination_raises_where_ctrl_c_is_ignored(sent):
    # As in a background job of a shell without job control.
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:

        async def run() -> None:
            signal.raise_signal(sent)
            await asyncio.sleep(60)

        with terminations_as_interrupts(), pytest.raises(KeyboardInterrupt):
            asyncio.run(run())
    finally:
        signal.signal(signal.SIGINT, previous)


def test_a_hangup_nohup_ignores_stays_ignored(monkeypatch):
    answered: list[str] = []
    monkeypatch.setattr(typer, "prompt", _answering_after(signal.SIGHUP, answered))
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:

        async def run() -> str:
            signal.raise_signal(signal.SIGHUP)
            for _ in range(3):
                await asyncio.sleep(0)
            return "finished"

        with terminations_as_interrupts():
            assert asyncio.run(run()) == "finished"
            assert read_confirmation("Type DELETE") == "DELETE"
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)


@TERMINATING
def test_a_handler_of_someone_elses_is_kept(sent):
    received: list[int] = []

    def own(signum: int, frame: object) -> None:
        received.append(signum)

    previous = signal.signal(sent, own)
    try:
        with terminations_as_interrupts():
            signal.raise_signal(sent)
            assert signal.getsignal(sent) is own
        assert received == [sent]
    finally:
        signal.signal(sent, previous)


@TERMINATING
def test_a_termination_while_a_piped_value_is_read_interrupts_it(monkeypatch, sent):
    read: list[str] = []

    class Pipe:
        """Standard input that receives ``sent`` while it waits for a line."""

        def readline(self) -> str:
            signal.raise_signal(sent)
            read.append("secret")
            return "secret\n"

    async def secret() -> str:
        return read_line()

    monkeypatch.setattr(sys, "stdin", Pipe())
    with terminations_as_interrupts(), pytest.raises(KeyboardInterrupt):
        asyncio.run(secret())
    assert read == []


def test_a_single_ctrl_c_interrupts_a_prompt_inside_an_event_loop(monkeypatch):
    answered: list[str] = []

    async def ask() -> str:
        return read_answer("Workspace name")

    # The event loop's own handler would only cancel the task, and the
    # prompt would wait for its answer.
    monkeypatch.setattr(typer, "prompt", _answering_after(signal.SIGINT, answered))
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(ask())
    assert answered == []
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
