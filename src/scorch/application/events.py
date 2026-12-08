"""What the application layer tells a front end while a run goes on: each
stage it reaches, as it reaches it.

A stage lasts until the next one, so a front end can say what a run is
waiting for, such as the OS keychain or the person's confirmation, and how
long each part took. Stages are informational, kept in a context-local slot
like the providers' observers (``providers/events.py``), and hold the stage's
name only: never a name, an ID, or anything anyone wrote.
"""

from contextlib import suppress
from typing import Literal

from scorch.models import Record
from scorch.providers.events import Observer, ObserverFailure

# What a run is doing: reading the saved sign-in (``signing_in``), waiting
# for the OS keychain to answer, which may ask its user to unlock it first
# (``keychain``), renewing a sign-in that renews itself (``renewing``),
# confirming the account the credentials sign in as (``checking_account``),
# resolving the channels and finding the items (``discovering``), waiting
# for the front end to authorize the change (``confirming``), making the
# changes (``applying``), and closing down after a run was interrupted while
# changing (``stopping``).
type RunStage = Literal[
    "signing_in",
    "keychain",
    "renewing",
    "checking_account",
    "discovering",
    "confirming",
    "applying",
    "stopping",
]


class StageReached(Record):
    """A run has reached ``stage``."""

    stage: RunStage


_stages = Observer[[StageReached]]("stage_observer")

# The callback receives a ``StageReached`` as each stage starts.
observe_stages = _stages.observe


def notify_stage(stage: RunStage) -> None:
    """Tell the stage observer, when one is installed, that ``stage`` starts.

    The observer's failure is dropped: a stage is only shown, so showing it
    can never change what a run does, and a stage reached after a change was
    sent, such as ``stopping``, must not make that change look unattempted.
    """
    with suppress(ObserverFailure):
        _stages.notify(StageReached(stage=stage))
