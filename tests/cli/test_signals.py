"""SIGTERM and SIGHUP end a run as Ctrl-C does, unless someone chose otherwise.

The cleanup tests show what a run reports; these show the handlers: a
blocking prompt is interrupted, also by a single Ctrl-C inside an event loop,
a signal set to be ignored stays ignored, and every handler is put back.
"""

import asyncio
import signal

import pytest
import typer

from scorch.cli import console
from scorch.cli.console import read_answer, read_confirmation, terminations_cancel

TERMINATING = pytest.mark.parametrize(
    "sent",
    [signal.SIGTERM, signal.SIGHUP],
    ids=lambda sent: signal.Signals(sent).name,
)


@TERMINATING
def test_a_termination_at_the_prompt_is_no_answer(monkeypatch, sent):
    def answer_after_the_signal(label: str) -> str:
        del label
        signal.raise_signal(sent)
        return "DELETE"

    monkeypatch.setattr(console, "read_answer", answer_after_the_signal)
    assert read_confirmation("Type DELETE") == ""
    assert signal.getsignal(sent) == signal.SIG_DFL


@TERMINATING
def test_a_termination_cancels_the_run_and_its_handler_is_removed(sent):
    async def run() -> bool:
        task = asyncio.current_task()
        assert task is not None
        with terminations_cancel():
            signal.raise_signal(sent)
            try:
                for _ in range(3):
                    await asyncio.sleep(0)
            except asyncio.CancelledError:
                task.uncancel()
                return True
        return False

    assert asyncio.run(run())
    assert signal.getsignal(sent) == signal.SIG_DFL


def test_a_hangup_nohup_ignores_stays_ignored(monkeypatch):
    def answer_after_a_hangup(label: str) -> str:
        del label
        signal.raise_signal(signal.SIGHUP)
        return "DELETE"

    monkeypatch.setattr(console, "read_answer", answer_after_a_hangup)
    previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:

        async def run() -> None:
            with terminations_cancel():
                signal.raise_signal(signal.SIGHUP)
                for _ in range(3):
                    await asyncio.sleep(0)

        asyncio.run(run())
        assert read_confirmation("Type DELETE") == "DELETE"
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_a_single_ctrl_c_interrupts_a_prompt_inside_an_event_loop(monkeypatch):
    answered: list[str] = []

    def interrupted(*args: object, **kwargs: object) -> str:
        signal.raise_signal(signal.SIGINT)
        # The event loop's own handler would only cancel the task, and the
        # prompt would wait for its answer.
        answered.append("answer")
        return "answer"

    async def ask() -> str:
        return read_answer("Workspace name")

    monkeypatch.setattr(typer, "prompt", interrupted)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(ask())
    assert answered == []
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
