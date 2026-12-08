"""Messages, files, and reactions: what differs between the cleanup subjects.

Each subject is described once, in a ``Subject``: its words, its options, the
report fields its plans fill, and its engine calls. The cleanup commands, the
plan report, the renderer, and the progress line read the same record, so a
subject cannot be worded one way in its prompt and another in its result.
"""

from collections.abc import Awaitable, Callable, Sequence
from typing import Literal, Protocol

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
    ReactionCleanup,
    ReactionPlan,
    TimeBounds,
)
from scorch.cli.reports import (
    Findings,
    file_findings,
    message_findings,
    reaction_findings,
)
from scorch.models import ReadOnlyMap, Record
from scorch.providers.base import ChatProvider
from scorch.providers.events import DiscoveryNote
from scorch.providers.models import ChannelReference, SubjectName

type NoteHandler = Callable[[DiscoveryNote], None]
type ProgressHandler = Callable[[CleanupProgress], None]
# The outcomes a run counts as changes; deletion counts removals of reactions
# too, and ``removed`` counts files taken out of a channel.
type CountedOutcome = Literal["deleted", "redacted", "removed"]


class ActionWords(Record):
    """What every view of a run says about its action on each item."""

    # The word to type to confirm, the subcommand's verb, such as REDACT;
    # what the prompt asks it for, after "Type REDACT to", naming the
    # workspace where it says {workspace}; and what a refused prompt or an
    # early cancel says.
    confirm: str
    prompt: str
    cancelled_message: str
    # What may already have completed when a failure follows its first change.
    changed_noun: str
    # The plan panel: its title, its warning, and its Action row.
    title: str
    warning: str
    summary: str
    # The subtitle of a preview, which changes nothing.
    preview: str
    # How the result's warnings say an item may have changed, as in "may
    # already have been deleted" and "may already have deleted a file".
    may_have_been: str
    may_have: str
    # The changes it can make; a count it cannot make is shown only if nonzero.
    counted_outcomes: frozenset[CountedOutcome]

    @property
    def redacts(self) -> bool:
        return "redacted" in self.counted_outcomes

    def confirmation(self, workspace: str) -> str:
        """The prompt for ``workspace``, such as ``Type DELETE to permanently
        delete these files in slack/work``."""
        return f"Type {self.confirm} to {self.prompt.format(workspace=workspace)}"


def with_limitations(text: str, limitations: Sequence[str]) -> str:
    """``text``, then each limitation the provider asked to repeat where the
    change is confirmed, in its own words."""
    return ". ".join([text, *limitations])


class SubjectOptions(Record):
    """The options only one subject has: each keeps its default for the
    others."""

    action: MessageAction = "delete"
    files_scope: FileScope = "channels"
    file_reach: FileReach = "selected"
    scan: bool = False


class DiscoveryRequest(Record):
    """What one run asks discovery for."""

    include: tuple[ChannelReference, ...]
    exclude: tuple[ChannelReference, ...]
    bounds: TimeBounds
    own: SubjectOptions = SubjectOptions()


class Subject(Record):
    """What every view of one cleanup subject says about it, and its options.

    The record each subject has is a ``CleanupSubject``, which adds its engine
    calls; views that only word things take this part.
    """

    name: SubjectName
    # The subcommand that changes its items, such as "delete"; with
    # --preview it only shows the plan.
    change: str
    # "Message cleanup": the start of its failures and refusals.
    label: str
    singular: str
    plural: str
    # The deletion count's label and the progress status while deleting.
    done_label: str
    doing_label: str
    # The verbose item table's heading, and the verb of the plan's date span.
    heading: str
    span_verb: str
    # What the date options' help says the limits date, such as "files".
    dated: str
    # The status line while discovery runs, and its progress line's step that
    # finds the items, before "channel by channel".
    discovering: str
    search_phrase: str
    # Why an item in scope may not be eligible.
    ineligible_reason: str
    # How to supply inclusions when none are saved, after "run 'scorch config'".
    scope_hint: str
    # The --max-... option, and the --verbose help.
    cap_flag: str
    cap_envvar: str
    verbose_help: str
    wording: ReadOnlyMap[MessageAction, ActionWords]

    def words(self, action: MessageAction | None) -> ActionWords:
        """The words for ``action``; files and reactions only delete."""
        return self.wording[action or "delete"]


class Engine[PlanT](Protocol):
    """What every subject's engine offers beyond its own discovery options."""

    async def apply(
        self, plan: PlanT, *, on_progress: ProgressHandler | None = None
    ) -> CleanupResult: ...


class CleanupSubject[PlanT: (MessagePlan, FilePlan, ReactionPlan)](Subject):
    """One cleanup subject: its words and options, report fields, and engine
    calls.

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
    findings: Callable[[PlanT, bool], Findings]
    # How many items the plan would change.
    size: Callable[[PlanT], int]

    async def apply(
        self, provider: ChatProvider, plan: PlanT, on_progress: ProgressHandler | None
    ) -> CleanupResult:
        """Apply ``plan`` through the subject's engine; it revalidates the plan."""
        return await self.engine(provider).apply(plan, on_progress=on_progress)


_PERMANENT = "⚠ Permanent deletion · review this scope"
# Why a message, or a message reacted to, in scope may not be eligible, and
# how to supply inclusions for subjects that need channels.
_SYSTEM_OR_HIDDEN = "system or hidden content, or not fully described by the service"
_INCLUDE_HINT = " or pass --include"
_NOTHING_DELETED = "Read-only · nothing will be deleted"
_NOTHING_CHANGED = "Read-only · nothing will be deleted or edited"
_DELETE: frozenset[CountedOutcome] = frozenset({"deleted"})
_REDACT: frozenset[CountedOutcome] = frozenset({"redacted"})
_BOTH: frozenset[CountedOutcome] = frozenset({"deleted", "redacted"})


MESSAGES = CleanupSubject[MessagePlan](
    name="messages",
    change="delete",
    label="Message cleanup",
    singular="message",
    plural="messages",
    done_label="Deleted",
    doing_label="Deleting",
    heading="✉ Messages",
    span_verb="sent",
    dated="messages",
    discovering="Discovering eligible messages…",
    search_phrase="Searching for your messages",
    ineligible_reason=_SYSTEM_OR_HIDDEN,
    scope_hint=_INCLUDE_HINT,
    cap_flag="--max-messages",
    cap_envvar="SCORCH_MAX_MESSAGES",
    verbose_help=("List the messages with their text, and each change as it happens."),
    wording={
        "delete": ActionWords(
            confirm="DELETE",
            prompt="permanently delete these messages in {workspace}",
            cancelled_message="Cancelled; no messages were deleted.",
            changed_noun="deletions",
            title="Deletion plan",
            warning=_PERMANENT,
            summary="Delete messages only; no redaction fallback",
            preview=_NOTHING_DELETED,
            may_have_been="deleted",
            may_have="deleted",
            counted_outcomes=_DELETE,
        ),
        "redact": ActionWords(
            confirm="REDACT",
            prompt="redact these messages in {workspace} without deleting them",
            cancelled_message="Cancelled; no messages were deleted or redacted.",
            changed_noun="deletions or redactions",
            title="Redaction plan",
            warning="⚠ Content redaction only · no deletion · review this scope",
            summary="Redact content only; never delete",
            preview=_NOTHING_CHANGED,
            may_have_been="redacted",
            may_have="redacted",
            counted_outcomes=_REDACT,
        ),
        "delete_or_redact": ActionWords(
            confirm="DELETE",
            prompt=(
                "delete these messages in {workspace}, with content redaction if "
                "deletion is refused"
            ),
            cancelled_message="Cancelled; no messages were deleted or redacted.",
            changed_noun="deletions or redactions",
            title="Deletion plan",
            warning="⚠ Deletion with content-redaction fallback · review this scope",
            summary="Delete; redact content if deletion is refused",
            preview=_NOTHING_CHANGED,
            may_have_been="deleted or redacted",
            may_have="changed",
            counted_outcomes=_BOTH,
        ),
        "redact_or_delete": ActionWords(
            confirm="REDACT",
            prompt=(
                "redact these messages in {workspace}, and to permanently delete "
                "any that cannot be edited"
            ),
            cancelled_message="Cancelled; no messages were deleted or redacted.",
            changed_noun="deletions or redactions",
            title="Redaction plan with deletion fallback",
            warning="⚠ Content redaction with deletion fallback · review this scope",
            summary=(
                "Redact content; permanently delete messages that cannot be edited"
            ),
            preview=_NOTHING_CHANGED,
            may_have_been="deleted or redacted",
            may_have="changed",
            counted_outcomes=_BOTH,
        ),
    },
    engine=MessageCleanup,
    discover=lambda provider, request, on_note: MessageCleanup(provider).discover(
        request.include,
        bounds=request.bounds,
        exclude=request.exclude,
        on_note=on_note,
        action=request.own.action,
    ),
    check_changes=lambda provider, request: MessageCleanup(provider).check_changes(
        request.own.action
    ),
    findings=lambda plan, verbose: message_findings(plan, verbose=verbose),
    size=lambda plan: len(plan.messages),
)

FILES = CleanupSubject[FilePlan](
    name="files",
    change="delete",
    label="File cleanup",
    singular="file",
    plural="files",
    done_label="Deleted",
    doing_label="Deleting",
    heading="🗎 Files",
    span_verb="uploaded",
    dated="files",
    discovering="Discovering your files…",
    search_phrase="Listing your files",
    ineligible_reason="not deletable, or not fully described by the service",
    scope_hint=", pass --include, or give --orphaned only",
    cap_flag="--max-files",
    cap_envvar="SCORCH_MAX_FILES",
    verbose_help=("List the files with their names, and each deletion as it happens."),
    wording={
        "delete": ActionWords(
            # The Action row says a deleted file leaves every conversation;
            # with --orphaned only the files have no reported shares to name here.
            confirm="DELETE",
            prompt="permanently delete these files in {workspace}",
            cancelled_message="Cancelled; no files were deleted.",
            changed_noun="deletions",
            title="Deletion plan",
            warning=_PERMANENT,
            summary=(
                "Delete files; a deleted file disappears from every conversation it "
                "is shared in"
            ),
            preview=_NOTHING_DELETED,
            may_have_been="deleted or taken out of a channel",
            may_have="changed",
            # A share taken out is counted only when there is one.
            counted_outcomes=_DELETE,
        )
    },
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
    findings=lambda plan, verbose: file_findings(plan, verbose=verbose),
    size=lambda plan: len(plan.files) + len(plan.shares),
)

REACTIONS = CleanupSubject[ReactionPlan](
    name="reactions",
    change="remove",
    label="Reaction cleanup",
    singular="reaction",
    plural="reactions",
    done_label="Removed",
    doing_label="Removing",
    heading="☺ Reactions",
    span_verb="sent",
    # The limits are the reacted message's date: Slack's reaction records,
    # for one, carry no time of their own.
    dated="reactions on messages",
    discovering="Discovering your reactions…",
    search_phrase="Searching for your reactions",
    ineligible_reason=_SYSTEM_OR_HIDDEN,
    scope_hint=_INCLUDE_HINT,
    cap_flag="--max-reactions",
    cap_envvar="SCORCH_MAX_REACTIONS",
    verbose_help=(
        "List the reactions with their messages' text, and each removal as it happens."
    ),
    wording={
        "delete": ActionWords(
            confirm="REMOVE",
            prompt="remove these reactions in {workspace}",
            cancelled_message="Cancelled; no reactions were removed.",
            changed_noun="removals",
            title="Removal plan",
            warning="⚠ Reaction removal · messages stay · review this scope",
            summary=(
                "Remove your reactions only; the messages themselves are not changed"
            ),
            preview="Read-only · nothing will be removed",
            may_have_been="removed",
            may_have="removed",
            counted_outcomes=_DELETE,
        )
    },
    engine=ReactionCleanup,
    discover=lambda provider, request, on_note: ReactionCleanup(provider).discover(
        request.include,
        bounds=request.bounds,
        exclude=request.exclude,
        scan=request.own.scan,
        on_note=on_note,
    ),
    check_changes=lambda provider, _request: ReactionCleanup(provider).check_changes(),
    findings=lambda plan, verbose: reaction_findings(plan, verbose=verbose),
    size=lambda plan: len(plan.reactions),
)


def subject_named(name: SubjectName) -> Subject:
    """The subject a report names."""
    match name:
        case "messages":
            return MESSAGES
        case "files":
            return FILES
        case "reactions":
            return REACTIONS
