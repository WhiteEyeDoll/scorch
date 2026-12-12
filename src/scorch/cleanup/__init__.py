from scorch.cleanup._engine import PlanIdentityError
from scorch.cleanup._execution import (
    CleanupCancelledError,
    CleanupInterruptedError,
    CleanupStoppedError,
)
from scorch.cleanup.files import FileCleanup, FilePlan, FileRequest
from scorch.cleanup.messages import MessageCleanup, MessagePlan, MessageRequest
from scorch.cleanup.models import (
    CleanupProgress,
    CleanupProgressStatus,
    CleanupResult,
    FailureCause,
    FailureKind,
    FileFailure,
    FileShareFailure,
    IneligibleCount,
    ItemFailure,
    ItemNoun,
    MessageAction,
    MessageFailure,
    MessageScope,
    Outcome,
    Plan,
    ReactionFailure,
)
from scorch.cleanup.reactions import ReactionCleanup, ReactionPlan, ReactionRequest

# Discovery takes or reports them; the provider layer owns them, as a listing
# interface uses the time bounds, file scope, and reach, providers send the
# notes, and a file plan removes file shares.
from scorch.providers.events import DiscoveryNote
from scorch.providers.models import (
    ALL_DATES,
    FileReach,
    FileScope,
    FileShare,
    TimeBounds,
)

__all__ = [
    "ALL_DATES",
    "CleanupCancelledError",
    "CleanupInterruptedError",
    "CleanupProgress",
    "CleanupProgressStatus",
    "CleanupResult",
    "CleanupStoppedError",
    "DiscoveryNote",
    "FailureCause",
    "FailureKind",
    "FileCleanup",
    "FileFailure",
    "FilePlan",
    "FileReach",
    "FileRequest",
    "FileScope",
    "FileShare",
    "FileShareFailure",
    "IneligibleCount",
    "ItemFailure",
    "ItemNoun",
    "MessageAction",
    "MessageCleanup",
    "MessageFailure",
    "MessagePlan",
    "MessageRequest",
    "MessageScope",
    "Outcome",
    "Plan",
    "PlanIdentityError",
    "ReactionCleanup",
    "ReactionFailure",
    "ReactionPlan",
    "ReactionRequest",
    "TimeBounds",
]
