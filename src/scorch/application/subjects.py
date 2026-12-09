"""Messages, files, and reactions as a cleanup run needs them: the options
only one subject has, and each subject's engine calls.

Each subject is described once, in a ``SubjectRun``, so the run, which
``scorch.application.runs`` holds, is written once for all three. A front
end words each subject its own way; these records hold no words.
"""

from collections.abc import Awaitable, Callable
from typing import Protocol

from scorch.cleanup import (
    CleanupProgress,
    CleanupResult,
    FileCleanup,
    FilePlan,
    FileReach,
    FileScope,
    MessageAction,
    MessageCleanup,
    MessagePlan,
    MessageScope,
    ReactionCleanup,
    ReactionPlan,
    TimeBounds,
)
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.events import DiscoveryNote
from scorch.providers.models import ChannelReference, OpaqueId, UtcTimestamp

type NoteHandler = Callable[[DiscoveryNote], None]
type ProgressHandler = Callable[[CleanupProgress], None]


class SubjectOptions(Record):
    """The options only one subject has: each keeps its default for the
    others."""

    action: MessageAction = "delete"
    messages_scope: MessageScope = "sent"
    files_scope: FileScope = "channels"
    file_reach: FileReach = "selected"
    scan: bool = False


class DiscoveryRequest(Record):
    """What one run asks discovery for: the channels as sent to the
    provider, the date limits, and the subject's own options."""

    include: tuple[ChannelReference, ...]
    exclude: tuple[ChannelReference, ...]
    bounds: TimeBounds
    own: SubjectOptions = SubjectOptions()


class Engine[PlanT](Protocol):
    """What every subject's engine offers beyond its own discovery options."""

    async def apply(
        self, plan: PlanT, *, on_progress: ProgressHandler | None = None
    ) -> CleanupResult: ...


class SubjectRun[PlanT: (MessagePlan, FilePlan, ReactionPlan)](Record):
    """One cleanup subject's engine calls, and what its plans hold.

    ``discover`` and ``check_changes`` call the subject's engine with the
    request's options that the subject takes; apply is the same for all.
    """

    # The subject's engine around a provider, such as MessageCleanup.
    engine: Callable[[ChatProvider], Engine[PlanT]]
    discover: Callable[
        [ChatProvider, DiscoveryRequest, NoteHandler | None], Awaitable[PlanT]
    ]
    # Refuses a provider that cannot make the requested change, before discovery.
    check_changes: Callable[[ChatProvider, DiscoveryRequest], None]
    # The channel each item the plan changes counts in, once per item and
    # channel: a file counts in every channel it is shared in.
    item_channel_ids: Callable[[PlanT], tuple[OpaqueId, ...]]
    # When each item the plan changes was made, one time per item.
    created_times: Callable[[PlanT], tuple[UtcTimestamp, ...]]

    def size(self, plan: PlanT) -> int:
        """How many items ``plan`` changes."""
        return len(self.created_times(plan))

    async def apply(
        self, provider: ChatProvider, plan: PlanT, on_progress: ProgressHandler | None
    ) -> CleanupResult:
        """Apply ``plan`` through the subject's engine; it revalidates the plan."""
        return await self.engine(provider).apply(plan, on_progress=on_progress)


MESSAGES = SubjectRun[MessagePlan](
    engine=MessageCleanup,
    discover=lambda provider, request, on_note: MessageCleanup(provider).discover(
        request.include,
        bounds=request.bounds,
        exclude=request.exclude,
        on_note=on_note,
        action=request.own.action,
        messages_scope=request.own.messages_scope,
    ),
    check_changes=lambda provider, request: MessageCleanup(provider).check_changes(
        request.own.action, request.own.messages_scope
    ),
    item_channel_ids=lambda plan: tuple(
        message.channel_id for message in plan.messages
    ),
    created_times=lambda plan: tuple(message.created_at for message in plan.messages),
)

# Each file to delete is an item, and so is each share only taken out of a
# chosen channel.
FILES = SubjectRun[FilePlan](
    engine=FileCleanup,
    # File listings send no discovery notes.
    discover=lambda provider, request, _on_note: FileCleanup(provider).discover(
        request.include,
        files_scope=request.own.files_scope,
        bounds=request.bounds,
        exclude=request.exclude,
        reach=request.own.file_reach,
    ),
    check_changes=lambda provider, _request: FileCleanup(provider).check_changes(),
    item_channel_ids=lambda plan: (
        *(channel_id for file in plan.files for channel_id in file.channel_ids),
        *(share.message.channel_id for share in plan.shares),
    ),
    created_times=lambda plan: (
        *(file.created_at for file in plan.files),
        *(share.created_at for share in plan.shares),
    ),
)

REACTIONS = SubjectRun[ReactionPlan](
    engine=ReactionCleanup,
    discover=lambda provider, request, on_note: ReactionCleanup(provider).discover(
        request.include,
        bounds=request.bounds,
        exclude=request.exclude,
        scan=request.own.scan,
        on_note=on_note,
    ),
    check_changes=lambda provider, _request: ReactionCleanup(provider).check_changes(),
    item_channel_ids=lambda plan: tuple(
        reaction.channel_id for reaction in plan.reactions
    ),
    created_times=lambda plan: tuple(
        reaction.created_at for reaction in plan.reactions
    ),
)
