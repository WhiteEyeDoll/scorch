"""Messages, files, and reactions: how the CLI words each cleanup subject.

Each subject is described once, in a ``Subject``: its words, its options,
and its report fields; a ``CleanupSubject`` adds its engine calls, the
application's ``SubjectRun``. The cleanup commands, the plan report, the
renderer, and the progress line read the same record, so a subject cannot
be worded one way in its prompt and another in its result.
"""

from collections.abc import Callable
from typing import Literal

from scorch.application import subjects as runs
from scorch.application.subjects import SubjectRun
from scorch.cleanup import (
    FilePlan,
    MessageAction,
    MessagePlan,
    Outcome,
    ReactionPlan,
)
from scorch.cli.reports import (
    CleanupReport,
    PlanContext,
    file_findings,
    message_findings,
    plan_report,
    reaction_findings,
)
from scorch.models import ReadOnlyMap, Record
from scorch.providers.models import SubjectName

# What a plan's Scope row adds for a subject: the files' total size, or how
# many messages the reactions are on.
type ScopeDetail = Literal["size", "reacted_messages"]


class ActionWords(Record):
    """What every view of a run says about its action on each item."""

    # The subcommand that makes the change, such as "redact", whose name in
    # capitals confirms it.
    subcommand: str
    # What the prompt asks the word for, after "Type REDACT to", naming the
    # workspace where it says {workspace}; and what a refused prompt or an
    # early cancel says.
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
    # The outcomes a run of it can count; another is shown only if nonzero.
    outcomes: frozenset[Outcome]

    @property
    def confirm(self) -> str:
        """The word to type to confirm, such as REDACT."""
        return self.subcommand.upper()

    @property
    def redacts(self) -> bool:
        return "redacted" in self.outcomes

    def confirmation(self, workspace: str) -> str:
        """The prompt for ``workspace``, such as ``Type DELETE to permanently
        delete these files in slack/work``."""
        return f"Type {self.confirm} to {self.prompt.format(workspace=workspace)}"


class Subject(Record):
    """What every view of one cleanup subject says about it.

    The record each subject has is a ``CleanupSubject``, which adds its engine
    calls and report fields; views that only word things take this part.
    """

    # The command, such as "messages", whose subcommands change its items.
    name: SubjectName
    # "Message cleanup": the start of its failures and refusals.
    label: str
    singular: str
    plural: str
    # The deletion count's label and the progress status while deleting.
    done_label: str
    doing_label: str
    # The verbose item table's heading, the verb of the plan's date span, and
    # what the Scope row counts besides the items, their channels, and dates.
    heading: str
    span_verb: str
    scope_detail: ScopeDetail | None = None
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
    # The --verbose help.
    verbose_help: str
    wording: ReadOnlyMap[MessageAction, ActionWords]

    def words(self, action: MessageAction | None) -> ActionWords:
        """The words for ``action``; files and reactions only delete."""
        return self.wording[action or "delete"]

    @property
    def change(self) -> str:
        """The subcommand that changes its items, such as "delete"; with
        --preview it only shows the plan."""
        return self.words(None).subcommand

    @property
    def cap_flag(self) -> str:
        """The cap option, such as ``--max-messages``."""
        return f"--max-{self.name}"

    @property
    def cap_envvar(self) -> str:
        """The cap option's environment variable, such as ``SCORCH_MAX_FILES``."""
        return f"SCORCH_MAX_{self.name.upper()}"


class CleanupSubject[PlanT: (MessagePlan, FilePlan, ReactionPlan)](Subject):
    """One cleanup subject: its words, its engine calls, and its own report
    fields."""

    run: SubjectRun[PlanT]
    # The report with the subject's own fields filled from its plan; the
    # flag says whether the items are listed.
    findings: Callable[[CleanupReport, PlanT, bool], CleanupReport]

    def report(
        self, plan: PlanT, context: PlanContext, *, verbose: bool
    ) -> CleanupReport:
        """The report of a discovered plan, before anything is applied;
        ``verbose`` lists its items."""
        return self.findings(plan_report(plan, self.run, context), plan, verbose)


_PERMANENT = "⚠ Permanent deletion · review this scope"
# Why a message, or a message reacted to, in scope may not be eligible, and
# how to supply inclusions for subjects that need channels.
_SYSTEM_OR_HIDDEN = "system or hidden content, or not fully described by the service"
_INCLUDE_HINT = " or pass --include"
_NOTHING_DELETED = "Read-only · nothing will be deleted"
_NOTHING_CHANGED = "Read-only · nothing will be deleted or edited"
# Every action can find an item already gone, or fail, besides the changes
# it makes; a deletion counts removals of reactions too.
_DELETE: frozenset[Outcome] = frozenset({"deleted", "already_gone", "failed"})
_REDACT: frozenset[Outcome] = frozenset({"redacted", "already_gone", "failed"})
_BOTH = _DELETE | _REDACT


MESSAGES = CleanupSubject[MessagePlan](
    name="messages",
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
    verbose_help=("List the messages with their text, and each change as it happens."),
    wording={
        "delete": ActionWords(
            subcommand="delete",
            prompt="permanently delete these messages in {workspace}",
            cancelled_message="Cancelled; no messages were deleted.",
            changed_noun="deletions",
            title="Deletion plan",
            warning=_PERMANENT,
            summary="Delete messages only; no redaction fallback",
            preview=_NOTHING_DELETED,
            may_have_been="deleted",
            may_have="deleted",
            outcomes=_DELETE,
        ),
        "redact": ActionWords(
            subcommand="redact",
            prompt="redact these messages in {workspace} without deleting them",
            cancelled_message="Cancelled; no messages were deleted or redacted.",
            changed_noun="deletions or redactions",
            title="Redaction plan",
            warning="⚠ Content redaction only · no deletion · review this scope",
            summary="Redact content only; never delete",
            preview=_NOTHING_CHANGED,
            may_have_been="redacted",
            may_have="redacted",
            outcomes=_REDACT,
        ),
        "delete_or_redact": ActionWords(
            subcommand="delete",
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
            outcomes=_BOTH,
        ),
        "redact_or_delete": ActionWords(
            subcommand="redact",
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
            outcomes=_BOTH,
        ),
    },
    run=runs.MESSAGES,
    findings=lambda report, plan, verbose: message_findings(
        report, plan, verbose=verbose
    ),
)

FILES = CleanupSubject[FilePlan](
    name="files",
    label="File cleanup",
    singular="file",
    plural="files",
    done_label="Deleted",
    doing_label="Deleting",
    heading="🗎 Files",
    span_verb="uploaded",
    scope_detail="size",
    dated="files",
    discovering="Discovering your files…",
    search_phrase="Listing your files",
    ineligible_reason="not deletable, or not fully described by the service",
    scope_hint=", pass --include, or give --orphaned only",
    verbose_help=("List the files with their names, and each deletion as it happens."),
    wording={
        "delete": ActionWords(
            # The Action row says a deleted file leaves every conversation;
            # with --orphaned only the files have no reported shares to name here.
            subcommand="delete",
            prompt="permanently delete these files in {workspace}",
            cancelled_message="Cancelled; no files were deleted.",
            changed_noun="deletions",
            title="Deletion plan",
            warning=_PERMANENT,
            summary=(
                "Delete files, or take a file also shared elsewhere out of the "
                "chosen channels; a deleted file disappears from every "
                "conversation it is shared in"
            ),
            preview=_NOTHING_DELETED,
            may_have_been="deleted or taken out of a channel",
            may_have="changed",
            # A share taken out is counted only when there is one.
            outcomes=_DELETE,
        )
    },
    run=runs.FILES,
    findings=lambda report, plan, verbose: file_findings(report, plan, verbose=verbose),
)

REACTIONS = CleanupSubject[ReactionPlan](
    name="reactions",
    label="Reaction cleanup",
    singular="reaction",
    plural="reactions",
    done_label="Removed",
    doing_label="Removing",
    heading="☺ Reactions",
    span_verb="sent",
    scope_detail="reacted_messages",
    # The limits are the reacted message's date: Slack's reaction records,
    # for one, carry no time of their own.
    dated="reactions on messages",
    discovering="Discovering your reactions…",
    search_phrase="Searching for your reactions",
    ineligible_reason="not removable, or not fully described by the service",
    scope_hint=_INCLUDE_HINT,
    verbose_help=(
        "List the reactions with their messages' text, and each removal as it happens."
    ),
    wording={
        "delete": ActionWords(
            subcommand="remove",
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
            outcomes=_DELETE,
        )
    },
    run=runs.REACTIONS,
    findings=lambda report, plan, verbose: reaction_findings(
        report, plan, verbose=verbose
    ),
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
