"""SIGTERM and SIGHUP end a command as Ctrl-C does, unless someone chose otherwise.

The cleanup and sign-in tests show what a command reports; these show the
handlers: a blocking prompt is interrupted, also by a single Ctrl-C inside an
event loop, a signal set to be ignored stays ignored, and every handler is
put back.
"""

import asyncio
import signal

import pytest
import typer

from scorch.cli.console import read_answer, read_confirmation, run_terminable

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
def test_a_termination_at_the_prompt_is_no_answer(monkeypatch, sent):
    answered: list[str] = []
    monkeypatch.setattr(typer, "prompt", _answering_after(sent, answered))
    assert read_confirmation("Type DELETE") == ""
    assert answered == []
    assert signal.getsignal(sent) == signal.SIG_DFL


@TERMINATING
def test_a_termination_cancels_the_loop_and_its_handler_is_removed(sent):
    reached: list[str] = []

    async def run() -> None:
        signal.raise_signal(sent)
        await asyncio.sleep(60)
        reached.append("after the stop")

    with pytest.raises(asyncio.CancelledError):
        run_terminable(run())
    assert reached == []
    assert signal.getsignal(sent) == signal.SIG_DFL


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

        assert run_terminable(run()) == "finished"
        assert read_confirmation("Type DELETE") == "DELETE"
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_a_single_ctrl_c_interrupts_a_prompt_inside_an_event_loop(monkeypatch):
    answered: list[str] = []

    async def ask() -> str:
        return read_answer("Workspace name")

    # The event loop's own handler would only cancel the task, and the
    # prompt would wait for its answer.
    monkeypatch.setattr(typer, "prompt", _answering_after(signal.SIGINT, answered))
    with pytest.raises(KeyboardInterrupt):
        run_terminable(ask())
    assert answered == []
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
