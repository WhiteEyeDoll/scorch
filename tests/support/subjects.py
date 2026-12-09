"""The three cleanup subjects, described once for tests parametrized over them.

Behaviour the message, file, and reaction engines share is tested once per
subject: ``@subjects`` runs a test for each, and a ``Subject`` says how its
engine, fake provider, items, and records are reached. How a change's outcome
is recorded is the same for a file taken out of a channel too:
``@every_change`` runs a test for each subject and for that change.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Literal

import pytest

from scorch.cleanup import (
    FileCleanup,
    FileFailure,
    FilePlan,
    FileShareFailure,
    MessageAction,
    MessageCleanup,
    MessageFailure,
    MessagePlan,
    MessageRequest,
    Outcome,
    ReactionCleanup,
    ReactionFailure,
    ReactionPlan,
    TimeBounds,
)
from scorch.cleanup.models import AnyFailure, CleanupProgressStatus
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import File, FileShare, Ineligibility, Message, Reaction
from tests.support.items import GENERAL, ME, RANDOM, file, message, reaction
from tests.support.providers import (
    Call,
    CoreProvider,
    DeleteOnlyProvider,
    DeletingRedactingProvider,
    FileProvider,
    ReactionProvider,
    ShareRemovingFileProvider,
    deletion,
    file_deletion,
    reaction_removal,
    share_removal,
)

type Engine = MessageCleanup | FileCleanup | ReactionCleanup
type Plan = MessagePlan | FilePlan | ReactionPlan


class Subject(Record):
    """How one subject's engine, fake, items, and records are reached.

    Items are keyed by their creation day in January 2024: key ``"5"`` is the
    item created at noon on the 5th, in GENERAL.
    """

    name: Literal["message", "file", "reaction", "share"]
    engine: Callable[[ChatProvider], Engine]
    # The subject's fake, holding one own item per day.
    provider: Callable[[Sequence[int]], CoreProvider]
    # The item created on ``day`` by ``owner``, keyed by the day.
    item: Callable[[int, str], Message | File | Reaction]
    # The user's item created on ``day``, which the provider marks not
    # deletable, for ``reason``.
    ineligible: Callable[[int, Ineligibility], Message | File | Reaction]
    # The plan field, and the provider fake's list, that holds its items.
    items_field: Literal["messages", "files", "shares", "reactions"]
    change: Callable[[str], Call]
    # The failure recorded for a key, its code, and whether it is uncertain.
    failure: Callable[[str, str, bool], AnyFailure]
    capability: ProviderCapability
    refusal: str
    plan: type[Plan]
    label: str
    # The status while an item changes, its outcome once it changed, and
    # the code that records an answer that is no outcome of the change.
    changing: CleanupProgressStatus = "deleting"
    changed: Outcome = "deleted"
    invalid_outcome: str = "invalid_delete_outcome"

    def key(self, item: Message | File | FileShare | Reaction | None) -> str | None:
        """The key of a progress event's item: its day, or None."""
        if isinstance(item, Reaction):
            return item.message_id
        if isinstance(item, FileShare):
            return item.file.id
        return None if item is None else item.id


SUBJECTS = [
    Subject(
        name="message",
        engine=MessageCleanup,
        provider=lambda days: DeleteOnlyProvider(
            identity=ME,
            channels=(GENERAL, RANDOM),
            messages=[message(str(day), day=day) for day in days],
        ),
        item=lambda day, owner: message(str(day), author=owner, day=day),
        ineligible=lambda day, reason: message(str(day), day=day, reason=reason),
        items_field="messages",
        change=deletion,
        failure=lambda key, code, uncertain: MessageFailure(
            channel_id="C1", message_id=key, code=code, uncertain=uncertain
        ),
        capability="message_delete",
        refusal="does not support message deletion",
        plan=MessagePlan,
        label="message cleanup plan",
    ),
    Subject(
        name="file",
        engine=FileCleanup,
        provider=lambda days: FileProvider(
            identity=ME,
            channels=(GENERAL, RANDOM),
            files=[file(str(day), "C1", day=day) for day in days],
        ),
        item=lambda day, owner: file(str(day), "C1", owner=owner, day=day),
        ineligible=lambda day, reason: file(str(day), "C1", day=day, reason=reason),
        items_field="files",
        change=file_deletion,
        failure=lambda key, code, uncertain: FileFailure(
            file_id=key, code=code, uncertain=uncertain
        ),
        capability="file_delete",
        refusal="does not support file deletion",
        plan=FilePlan,
        label="file cleanup plan",
    ),
    Subject(
        name="reaction",
        engine=ReactionCleanup,
        provider=lambda days: ReactionProvider(
            identity=ME,
            channels=(GENERAL, RANDOM),
            reactions=[reaction(str(day), day=day) for day in days],
        ),
        item=lambda day, owner: reaction(str(day), user=owner, day=day),
        ineligible=lambda day, reason: reaction(str(day), day=day, reason=reason),
        items_field="reactions",
        change=reaction_removal,
        failure=lambda key, code, uncertain: ReactionFailure(
            channel_id="C1",
            message_id=key,
            name="fire",
            code=code,
            uncertain=uncertain,
        ),
        capability="reaction_delete",
        refusal="does not support reaction removal",
        plan=ReactionPlan,
        label="reaction cleanup plan",
    ),
]


# A file also shared in RANDOM, taken out of GENERAL, the selected channel,
# with the user's message there, "C1-1".
SHARE_SUBJECT = Subject(
    name="share",
    engine=FileCleanup,
    provider=lambda days: ShareRemovingFileProvider(
        identity=ME,
        channels=(GENERAL, RANDOM),
        files=[file(str(day), "C1", "C2", held=True, day=day) for day in days],
    ),
    item=lambda day, owner: file(str(day), "C1", "C2", owner=owner, held=True, day=day),
    ineligible=lambda day, reason: file(
        str(day), "C1", "C2", held=True, day=day, reason=reason
    ),
    items_field="shares",
    change=lambda key: share_removal(key, "C1-1"),
    failure=lambda key, code, uncertain: FileShareFailure(
        file_id=key, channel_id="C1", message_id="C1-1", code=code, uncertain=uncertain
    ),
    capability="file_share_remove",
    refusal="does not support removing a file from a channel",
    plan=FilePlan,
    label="file cleanup plan",
    changing="removing",
    changed="removed",
    invalid_outcome="invalid_removal_outcome",
)


def by_name(subject: Subject) -> str:
    return subject.name


# Runs a test once per subject, as its ``subject`` argument.
subjects = pytest.mark.parametrize("subject", SUBJECTS, ids=by_name)
# Runs a test once per subject and for a file taken out of a channel.
every_change = pytest.mark.parametrize(
    "subject", [*SUBJECTS, SHARE_SUBJECT], ids=by_name
)
MESSAGE_SUBJECT = next(subject for subject in SUBJECTS if subject.name == "message")
# Every plan below is for GENERAL, before the 15th.
_BOUNDS = TimeBounds(end=datetime(2024, 1, 15, tzinfo=UTC))


async def planned(
    subject: Subject, days: Sequence[int] = (1, 2, 3)
) -> tuple[CoreProvider, Plan]:
    """The subject's fake with one own item per day, and its plan."""
    provider = subject.provider(days)
    plan = await subject.engine(provider).discover(["C1"], bounds=_BOUNDS)
    return provider, plan


async def planned_messages(
    action: MessageAction, days: Sequence[int] = (1, 2, 3)
) -> tuple[DeletingRedactingProvider, MessagePlan]:
    """A fake that deletes and redacts, with one own message per day, and its
    plan to change them by ``action``."""
    provider = DeletingRedactingProvider(
        identity=ME,
        channels=(GENERAL, RANDOM),
        messages=[message(str(day), day=day) for day in days],
    )
    plan = await MessageCleanup(provider).discover(
        ["C1"], bounds=_BOUNDS, request=MessageRequest(action=action)
    )
    return provider, plan


def changes(subject: Subject, *keys: str) -> list[Call]:
    return [subject.change(key) for key in keys]
