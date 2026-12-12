"""Every JSON document the CLI prints, and the builders that fill them.

These models are the explicit field list of a report: a field added to a
domain model that can hold private data (message, file, reaction) or to the
configuration stays out of every report until someone adds it here. A
report of a run or its outcome holds IDs, states, times, codes, and counts in
JSON, never channel references as saved or typed, except the exclusions a
config change removed, which it names so a script sees which went; a query of the
configuration (config show, list, and get) repeats the references as saved,
which is what it asks for. No JSON holds a name the service gave, of a
channel, a person, or a workspace. Fields the table alone shows are marked
``TABLE_ONLY``. Domain records are reported without a model of their own,
each through one serializer here: an account (Identity) by its IDs alone,
never the names or email the record also holds; the outcome tally
(CleanupResult, with its failures, which hold nothing private) with its
unattempted count added and each failure's kind first; and pins renamed
since they were saved (RenamedEntry) by list and channel ID, never the
reference or the channel's name. Field order is the JSON key order, and
each optional field states when it is left out, so the documented contract
in docs/cli.md is visible in one place. Reports are frozen records: unknown
fields are rejected, and validation errors never echo the private text a
report may hold.
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import (
    Field,
    PlainSerializer,
    SerializerFunctionWrapHandler,
    ValidatorFunctionWrapHandler,
    WrapSerializer,
    WrapValidator,
)

from scorch.application.config import (
    ConfigKey,
    CredentialStore,
    ListName,
    WorkspaceAlias,
    WorkspaceConfig,
    WorkspaceSelection,
    workspace_label,
)
from scorch.application.credentials import CredentialLocation
from scorch.application.pinning import PinEntry, PinResult
from scorch.application.pins import RenamedEntry, SentReferences
from scorch.application.runs import PlanLabels, RunMode
from scorch.application.subjects import SubjectRun
from scorch.application.workspaces import SavedWorkspace
from scorch.cleanup import (
    FilePlan,
    FileReach,
    FileScope,
    IneligibleCount,
    MessagePlan,
    ReactionPlan,
)
from scorch.cleanup.models import CleanupResult, MessageAction, MessageScope
from scorch.models import (
    OMIT_FALSY,
    OMIT_NONE,
    Record,
)
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import (
    Channel,
    ChannelKind,
    ChannelReference,
    File,
    Identity,
    OpaqueId,
    ProviderName,
    ReferenceKind,
    SubjectName,
    UtcTimestamp,
)
from scorch.providers.selector_help import SelectorSet
from scorch.providers.sign_in import MethodName
from scorch.providers.values import Timeout
from scorch.values import DisplayText, unique

type PinStatus = Literal["pinned", "previewed", "unchanged"]
type SetupStatus = Literal[
    "configured", "unchanged", "shown", "authenticated", "verified"
]
type NextStep = Literal["auth", "config"]


def _iso(value: datetime) -> str:
    return value.isoformat()


# Times are stored typed and exact, and written exactly in Python's ISO form,
# so a UTC time keeps its "+00:00" offset in JSON, and its microseconds when
# it has any: the instant after an --after time is the run's real start.
IsoTimestamp = Annotated[UtcTimestamp, PlainSerializer(_iso, return_type=str)]


def _result_document(
    result: CleanupResult, handler: SerializerFunctionWrapHandler
) -> dict[str, object]:
    """The outcomes in JSON: the counts, the items never attempted, then each
    failure with its kind first."""
    document = handler(result)
    failures = document.pop("failures")
    return {
        **document,
        "unattempted": result.unattempted,
        "failures": [{"kind": failure["kind"], **failure} for failure in failures],
    }


def _read_result(value: object, handler: ValidatorFunctionWrapHandler) -> CleanupResult:
    """The outcomes as a report's JSON holds them. The unattempted count is
    derived and always written, so a document without it, or with one that
    disagrees with the counts, is refused."""
    if not isinstance(value, Mapping):
        return handler(value)
    counts = {key: item for key, item in value.items() if key != "unattempted"}
    failures = counts.get("failures")
    if isinstance(failures, list):
        # Once a validator has read the document, the rest is validated as
        # Python, where a strict tuple refuses the list JSON gives.
        counts["failures"] = tuple(failures)
    result = handler(counts)
    unattempted = value.get("unattempted")
    # A count is a whole number, never a flag that equals one.
    if type(unattempted) is not int or unattempted != result.unattempted:
        raise ValueError("The unattempted count must follow from the other counts.")
    return result


# A run's outcomes as reports write and read them.
ReportedResult = Annotated[
    CleanupResult, WrapSerializer(_result_document), WrapValidator(_read_result)
]


# What the table shows but a report's JSON never holds: content, human-facing
# names, and, in a report of a run or its outcome, channel references as
# saved or typed, which are often names. A saved or shared report keeps IDs,
# states, times, and counts, which someone with the credentials can check
# against the workspace, never what people wrote or what anything is called.
TABLE_ONLY = Field(exclude=True)


class AccountIds(Record):
    """An account in a report: its IDs, never the email or the workspace's
    name, which an ``Identity`` also holds. Setup and pin reports add whether
    the service lets it delete what others wrote, when the provider can tell;
    a cleanup report says that of its subject instead."""

    user_id: OpaqueId
    workspace_id: OpaqueId
    may_delete_others: Annotated[bool | None, OMIT_NONE] = None


def _account_ids(identity: Identity) -> AccountIds:
    return AccountIds(user_id=identity.user_id, workspace_id=identity.workspace_id)


def _verified_account(identity: Identity) -> AccountIds:
    return _account_ids(identity).model_copy(
        update={"may_delete_others": identity.may_delete_others}
    )


# The account a setup or pin report verified, by ID in JSON; the table names it.
VerifiedAccount = Annotated[
    Identity, PlainSerializer(_verified_account, return_type=AccountIds)
]


class RenamedId(Record):
    """A renamed pin in a cleanup or pin report: its list and channel ID,
    never a name, which a ``RenamedEntry`` also holds."""

    list: ListName
    id: OpaqueId


def _renamed_ids(entries: tuple[RenamedEntry, ...]) -> tuple[RenamedId, ...]:
    return tuple(RenamedId(list=entry.list, id=entry.id) for entry in entries)


# Renamed pins in JSON, by list and ID; the table names them.
RenamedIds = Annotated[
    tuple[RenamedEntry, ...],
    PlainSerializer(_renamed_ids, return_type=tuple[RenamedId, ...]),
    OMIT_FALSY,
]


class PinState(Record):
    """A saved entry in a pin report's JSON: its list, the channel ID it pins
    unless it is dynamic, and its result; never the reference or the
    channel's name, which a ``PinEntry`` also holds."""

    list: ListName
    id: Annotated[OpaqueId | None, OMIT_NONE] = None
    result: PinResult


class ReferenceEntry(Record):
    """An inclusion or exclusion as the plan's table counts it: the reference
    the run sent, which for a pinned entry is the channel's ID, the saved
    entry that pinned it, and how the provider reads it, None when it does
    not say."""

    reference: ChannelReference
    pinned_as: ChannelReference | None = None
    kind: ReferenceKind | None = None


class ChannelEntry(Record):
    """A ``Channel`` in a plan report, with what the run adds to it.

    Unlike the channel, its name is table-only, and so absent from a report
    read back from JSON. It adds the saved reference that pinned it, its item
    count, its label, and the inclusion that selected it.
    """

    id: OpaqueId
    name: Annotated[str | None, TABLE_ONLY] = None
    kind: Annotated[ChannelKind | None, OMIT_NONE] = None
    pinned_as: Annotated[str | None, TABLE_ONLY] = None
    count: int
    # What the table shows in place of the name, such as the other member of a
    # direct message. Never written to JSON, which keeps other people's names
    # out of the reports people save and share.
    label: Annotated[DisplayText | None, TABLE_ONLY] = None
    # The inclusion that selected it, the first when several did; table
    # only, because JSON holds no references as typed.
    selected_by: Annotated[ReferenceEntry | None, TABLE_ONLY] = None

    @property
    def renamed(self) -> RenamedEntry | None:
        """This channel, when the saved reference that pinned it no longer
        names it; only inclusions can be in scope."""
        return RenamedEntry.of(
            "include", reference=self.pinned_as, channel_id=self.id, name=self.name
        )


class MessageEntry(Record):
    """A ``Message`` in a verbose plan report: its IDs, its time, and its text
    for the table only; never its author or whether it can be changed."""

    channel_id: OpaqueId
    message_id: OpaqueId
    # When it was sent, or for a scheduled message, when it is to be sent.
    created_at: IsoTimestamp
    # A message scheduled and not sent yet, whose ID the service keeps apart
    # from sent messages'.
    scheduled: Annotated[bool, OMIT_FALSY] = False
    text: Annotated[str | None, TABLE_ONLY] = None


class FileEntry(Record):
    """A ``File`` in a plan report, without its owner or whether it can be
    deleted, and with its name for verbose tables only."""

    id: OpaqueId
    created_at: IsoTimestamp
    # Each left out when the provider did not say.
    file_type: Annotated[str | None, OMIT_NONE] = None
    size: Annotated[int | None, OMIT_NONE] = None
    channel_ids: tuple[OpaqueId, ...]
    # The chosen channels it is only taken out of, when it is not deleted.
    remove_from: Annotated[tuple[OpaqueId, ...], OMIT_FALSY] = ()
    # Shares the service counts but does not place; left out when none or
    # not known.
    hidden_shares: Annotated[int | None, OMIT_FALSY] = None
    # The user's unsent messages that link it; left out when none.
    unsent_shares: Annotated[int, OMIT_FALSY] = 0
    # Only in verbose reports, and only in the table.
    name: Annotated[str | None, TABLE_ONLY] = None


class ReactionEntry(Record):
    """A ``Reaction`` in a plan report, without its user; the emoji is for the
    table only, and the reacted text for verbose tables only."""

    channel_id: OpaqueId
    message_id: OpaqueId
    # The reacted message's time; platforms do not expose the reaction's own.
    message_created_at: IsoTimestamp
    # The emoji's name.
    name: Annotated[str | None, TABLE_ONLY] = None
    # The reacted message's text; only in verbose reports, and only in the table.
    text: Annotated[str | None, TABLE_ONLY] = None


class CodedMessage(Record):
    """A fixed ``code`` and its human ``message``: a limitation or an error."""

    code: str
    message: str
    # The provider's own code behind an error, when it reported one.
    provider_code: Annotated[str | None, OMIT_NONE] = None


# The format version of every JSON document the CLI prints, first in each. It
# increases only when a change would break a script reading the documents.
type DocumentVersion = Literal[1]


class ErrorDocument(Record):
    """The whole document of a failure that has no plan report to carry it."""

    version: DocumentVersion = 1
    error: CodedMessage


class CredentialsEntry(Record):
    """Where a workspace's credentials are saved, never what they are."""

    # None when nothing is saved: the workspace is not signed in.
    location: CredentialLocation | None
    # The OS keychain's name, when the credentials are in it and it is known.
    keychain: Annotated[str | None, OMIT_NONE] = None


class SetupReport(Record):
    """The outcome of ``config``, ``auth``, or ``auth check``."""

    version: DocumentVersion = 1
    provider: ProviderName
    workspace: WorkspaceAlias
    status: SetupStatus
    # The saved lists, config only, which the table lists. The JSON of
    # config show, a query of the configuration, holds them as saved; the
    # JSON of a config change, an outcome, counts them instead.
    settings: Annotated[WorkspaceConfig | None, TABLE_ONLY] = None
    include: Annotated[tuple[ChannelReference, ...] | None, OMIT_NONE] = None
    exclude: Annotated[tuple[ChannelReference, ...], OMIT_FALSY] = ()
    inclusions: Annotated[int | None, OMIT_NONE] = None
    exclusions: Annotated[int | None, OMIT_NONE] = None
    credential_store: CredentialStore
    # The configuration directory, holding config.yaml, pins.yaml, and any
    # credentials.yaml.
    directory: Path
    # Only from the commands that decide or check where credentials are.
    credentials: Annotated[CredentialsEntry | None, OMIT_NONE] = None
    # Only from auth, which verified the account.
    identity: Annotated[VerifiedAccount | None, OMIT_NONE] = None
    # Something the user must act on.
    warning: Annotated[CodedMessage | None, OMIT_NONE] = None
    # Only from config: pins removed with the entries they pinned.
    dropped_pins: Annotated[int, OMIT_FALSY] = 0
    # The saved exclusions this config run removed: protection it took away,
    # said out loud. The one list of references an outcome's JSON holds, so a
    # script sees exactly which protection went.
    removed_exclusions: Annotated[tuple[ChannelReference, ...], OMIT_FALSY] = ()
    # The setup command still to run before cleanup can: auth, or config.
    next_step: Annotated[NextStep | None, OMIT_NONE] = None


class WorkspaceEntry(Record):
    """One saved workspace in ``config list``: what ``config show`` reports
    for it, without the settings every workspace shares or the store chosen,
    and whether it is the default workspace."""

    provider: ProviderName
    workspace: WorkspaceAlias
    default: Annotated[bool, OMIT_FALSY] = False
    include: tuple[ChannelReference, ...]
    exclude: Annotated[tuple[ChannelReference, ...], OMIT_FALSY] = ()
    credentials: CredentialsEntry
    next_step: Annotated[NextStep | None, OMIT_NONE] = None


class WorkspaceList(Record):
    """The outcome of ``config list``: the saved workspaces, in file order."""

    version: DocumentVersion = 1
    directory: Path
    workspaces: tuple[WorkspaceEntry, ...]


class SettingReport(Record):
    """The outcome of ``config get``: one setting's value.

    A list holds its saved entries, the timeout its seconds, the credential
    store its setting, and the default workspace its alias, None when none is
    saved; ``default`` marks a timeout nothing saved.
    """

    version: DocumentVersion = 1
    key: ConfigKey
    value: (
        tuple[ChannelReference, ...] | Timeout | CredentialStore | WorkspaceAlias | None
    )
    default: Annotated[bool, OMIT_FALSY] = False


class PinReport(Record):
    """The outcome of ``pin``: the account and each saved entry's result. The
    table names the entries and their channels; JSON gives their IDs."""

    version: DocumentVersion = 1
    provider: ProviderName
    workspace: WorkspaceAlias
    status: PinStatus
    identity: VerifiedAccount
    # Each saved entry's result: the table names the entries, JSON gives
    # their IDs.
    entries: Annotated[tuple[PinEntry, ...], TABLE_ONLY] = ()
    pins: tuple[PinState, ...]
    renamed: RenamedIds = ()


class CleanupReport(Record):
    """One plan report: what was asked, what was found, and what happened.

    ``plan_report`` builds it from a discovered plan; the CLI then adds the
    outcomes and the duration. Subject-specific fields stay unset, and so
    absent, for the other subjects.
    """

    version: DocumentVersion = 1
    # Who ran what.
    mode: RunMode
    subject: SubjectName
    provider: ProviderName
    # The local alias, as typed; the table shows it.
    workspace: Annotated[WorkspaceAlias | None, TABLE_ONLY] = None
    identity: Annotated[Identity, PlainSerializer(_account_ids, return_type=AccountIds)]
    # The service lets this account delete what others wrote, where the
    # subject's changes could reach it.
    may_delete_others: Annotated[bool, OMIT_FALSY] = False
    # What was asked for, as sent; the table shows it, and JSON records the
    # resolved channels by ID instead.
    include: Annotated[tuple[ReferenceEntry, ...] | None, TABLE_ONLY] = None
    exclude: Annotated[tuple[ReferenceEntry, ...] | None, TABLE_ONLY] = None
    # File reports only: which files the run covers.
    files_scope: Annotated[FileScope | None, OMIT_NONE] = None
    # The UTC date limits: start is included, end excluded. newer_than and
    # older_than are the durations as typed, when they set the start or end.
    start: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    end: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    newer_than: Annotated[str | None, OMIT_NONE] = None
    older_than: Annotated[str | None, OMIT_NONE] = None
    # Message reports only: how each message is changed, and whether the
    # run covers sent messages, scheduled ones, or both.
    action: Annotated[MessageAction | None, OMIT_NONE] = None
    messages_scope: Annotated[MessageScope | None, OMIT_NONE] = None
    # The most items the run may change, when a cap was given.
    cap: Annotated[int | None, OMIT_NONE] = None
    # What discovery found.
    channels: tuple[ChannelEntry, ...]
    renamed: RenamedIds = ()
    # Whether a channel name was looked up as written where a pin could hold
    # it; the table lists which, JSON only that one was.
    unpinned: Annotated[bool, OMIT_FALSY] = False
    eligible: int
    oldest: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    newest: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    ineligible: Annotated[int, OMIT_FALSY] = 0
    # The ineligible items the provider said why for, by reason.
    ineligible_reasons: Annotated[tuple[IneligibleCount, ...], OMIT_FALSY] = ()
    # Redact-only message plans: own messages left out as not editable.
    not_editable: Annotated[int, OMIT_FALSY] = 0
    stale_candidates: Annotated[int, OMIT_FALSY] = 0
    shared_elsewhere: Annotated[int, OMIT_FALSY] = 0
    # Files only: how far a file shared beyond the chosen channels is
    # changed; of the eligible items, the shares only taken out of a chosen
    # channel; the files to delete that are also shared beyond the chosen
    # channels; and the files someone else's message keeps in one.
    file_reach: Annotated[FileReach | None, OMIT_NONE] = None
    shares_to_remove: Annotated[int, OMIT_FALSY] = 0
    shared_beyond: Annotated[int, OMIT_FALSY] = 0
    kept_in_channels: Annotated[int, OMIT_FALSY] = 0
    # Eligible files also shared where the service does not say, or linked
    # from the user's unsent messages, which a deletion removes from there
    # too.
    hidden_shares: Annotated[int, OMIT_FALSY] = 0
    unsent_shares: Annotated[int, OMIT_FALSY] = 0
    # Message reports only: of the eligible messages, those scheduled and
    # not sent yet.
    scheduled: Annotated[int, OMIT_FALSY] = 0
    scanned: Annotated[bool, OMIT_FALSY] = False
    history_limited: Annotated[bool, OMIT_FALSY] = False
    limitations: Annotated[tuple[CodedMessage, ...], OMIT_FALSY] = ()
    # The provider's limitations to repeat where the change is confirmed.
    at_confirmation: Annotated[tuple[DisplayText, ...], TABLE_ONLY] = ()
    # What the Scope row sums up, which the item lists hold only in verbose
    # reports: the files' known sizes and how many have none, the files
    # shared nowhere, and the messages reacted to.
    total_size: Annotated[int, TABLE_ONLY] = 0
    unknown_sizes: Annotated[int, TABLE_ONLY] = 0
    orphaned: Annotated[int, TABLE_ONLY] = 0
    reacted_messages: Annotated[int, TABLE_ONLY] = 0
    # The items themselves, in verbose reports only.
    messages: Annotated[tuple[MessageEntry, ...] | None, OMIT_NONE] = None
    files: Annotated[tuple[FileEntry, ...] | None, OMIT_NONE] = None
    reactions: Annotated[tuple[ReactionEntry, ...] | None, OMIT_NONE] = None
    # What happened. ``stopped`` means items were left unattempted.
    result: Annotated[ReportedResult | None, OMIT_NONE] = None
    stopped: Annotated[bool, OMIT_FALSY] = False
    interrupted: Annotated[bool, OMIT_FALSY] = False
    error: Annotated[CodedMessage | None, OMIT_NONE] = None
    duration_seconds: Annotated[float | None, OMIT_NONE] = None

    @property
    def configuration(self) -> str:
        """Where the plan runs, as people read it: ``provider/alias``, or the
        provider alone when the alias is not known."""
        if self.workspace is None:
            return self.provider
        return workspace_label(self.provider, self.workspace)


class PlanContext(PlanLabels):
    """What a run adds to its discovered plan: the request, the saved pins,
    and the plan's labels.

    ``include`` and ``exclude`` are the user's lists as sent, None when the run
    is not scoped by them; ``sent`` says which of them pins sent as IDs.
    """

    subject: SubjectName
    mode: RunMode
    workspace: WorkspaceAlias
    include: tuple[ChannelReference, ...] | None
    exclude: tuple[ChannelReference, ...] | None
    sent: SentReferences
    newer_than: str | None
    older_than: str | None
    cap: int | None


def message_findings(
    report: CleanupReport, plan: MessagePlan, *, verbose: bool
) -> CleanupReport:
    """``report`` with a message plan's own fields; messages are listed,
    with their text, only in verbose reports."""
    return report.model_copy(
        update={
            "action": plan.action,
            "messages_scope": plan.messages_scope,
            "scheduled": sum(1 for message in plan.messages if message.scheduled),
            "may_delete_others": plan.identity.may_delete_others is True,
            "not_editable": plan.not_editable,
            "stale_candidates": plan.stale_candidates,
            "history_limited": plan.history_limited,
            "messages": tuple(
                MessageEntry(
                    channel_id=message.channel_id,
                    message_id=message.id,
                    created_at=message.created_at,
                    scheduled=message.scheduled,
                    text=message.text,
                )
                for message in plan.messages
            )
            if verbose
            else None,
        }
    )


def _file_entries(plan: FilePlan) -> tuple[FileEntry, ...]:
    """Each file the plan changes, once: deleted, or taken out of the chosen
    channels its shares are in."""
    remove_from: dict[OpaqueId, list[OpaqueId]] = {}
    partly: dict[OpaqueId, File] = {}
    for share in plan.shares:
        partly.setdefault(share.file.id, share.file)
        remove_from.setdefault(share.file.id, []).append(share.message.channel_id)
    return tuple(
        FileEntry(
            id=file.id,
            created_at=file.created_at,
            file_type=file.file_type,
            size=file.size,
            channel_ids=file.channel_ids,
            remove_from=unique(remove_from.get(file.id, ())),
            hidden_shares=file.hidden_shares,
            unsent_shares=file.unsent_shares,
            name=file.name,
        )
        for file in (*plan.files, *partly.values())
    )


def file_findings(
    report: CleanupReport, plan: FilePlan, *, verbose: bool
) -> CleanupReport:
    """``report`` with a file plan's own fields; files are listed, with their
    names, only in verbose reports."""
    sizes = [file.size for file in plan.files if file.size is not None]
    chosen = {channel.id for channel in plan.channels}
    return report.model_copy(
        update={
            "files_scope": plan.files_scope,
            "may_delete_others": plan.identity.may_delete_others is True,
            "shared_elsewhere": plan.shared_elsewhere,
            # Orphaned files are shared nowhere, so nothing reaches beyond.
            "file_reach": None if plan.files_scope == "orphaned" else plan.file_reach,
            "shares_to_remove": len(plan.shares),
            "shared_beyond": sum(
                1
                for file in plan.files
                if file.channel_ids and not chosen.issuperset(file.channel_ids)
            ),
            "kept_in_channels": plan.kept_in_channels,
            "hidden_shares": sum(1 for file in plan.files if file.hidden_shares),
            "unsent_shares": sum(1 for file in plan.files if file.unsent_shares),
            "total_size": sum(sizes),
            "unknown_sizes": len(plan.files) - len(sizes),
            "orphaned": sum(1 for file in plan.files if not file.channel_ids),
            "files": _file_entries(plan) if verbose else None,
        }
    )


def reaction_findings(
    report: CleanupReport, plan: ReactionPlan, *, verbose: bool
) -> CleanupReport:
    """``report`` with a reaction plan's own fields; reactions are listed,
    with the reacted text, only in verbose reports.

    A reaction plan never warns that the account may delete others' items:
    removing a reaction takes only the account's own, whatever its rights.
    """
    return report.model_copy(
        update={
            "scanned": plan.scanned,
            "history_limited": plan.history_limited,
            "reacted_messages": len(
                {
                    (reaction.channel_id, reaction.message_id)
                    for reaction in plan.reactions
                }
            ),
            "reactions": tuple(
                ReactionEntry(
                    channel_id=reaction.channel_id,
                    message_id=reaction.message_id,
                    message_created_at=reaction.created_at,
                    name=reaction.name,
                    text=reaction.text,
                )
                for reaction in plan.reactions
            )
            if verbose
            else None,
        }
    )


# What the table calls a direct message of each kind, before the names of its
# other participants.
_DIRECT_LABELS: Mapping[ChannelKind, str] = MappingProxyType(
    {"direct": "DM with", "group_direct": "Group DM with"}
)


def _label(channel: Channel, names: Sequence[str] | None) -> str | None:
    """What the table shows in place of a direct message's name, such as
    "DM with Bo" or "Group DM with Ann, Bo", worded alike for every
    provider; None for another kind of channel, or without names."""
    prefix = None if channel.kind is None else _DIRECT_LABELS.get(channel.kind)
    if prefix is None or not names:
        return None
    return f"{prefix} {', '.join(names)}"


def _channel_entries(
    channels: Iterable[Channel],
    item_channel_ids: Iterable[OpaqueId],
    *,
    pinned_by: Mapping[OpaqueId, ChannelReference],
    participants: Mapping[OpaqueId, Sequence[str]],
    selected_by: Mapping[OpaqueId, ReferenceEntry],
) -> tuple[ChannelEntry, ...]:
    counts = Counter(item_channel_ids)
    return tuple(
        ChannelEntry(
            id=channel.id,
            name=channel.name,
            kind=channel.kind,
            pinned_as=pinned_by.get(channel.id),
            count=counts[channel.id],
            label=_label(channel, participants.get(channel.id)),
            selected_by=selected_by.get(channel.id),
        )
        for channel in channels
    )


def _renamed(
    entries: Iterable[ChannelEntry | PinEntry],
) -> tuple[RenamedEntry, ...]:
    """The entries whose saved reference no longer names their pinned channel.

    They stay pinned by ID; reports list them so the reference can be corrected.
    """
    return tuple(renamed for entry in entries if (renamed := entry.renamed) is not None)


def _pinned_as(
    sent: SentReferences, reference: ChannelReference
) -> ChannelReference | None:
    """The saved entry that pinned ``reference``, unless it is the same ID."""
    saved = sent.pinned_by.get(reference)
    return None if saved == reference else saved


def plan_report[PlanT: (MessagePlan, FilePlan, ReactionPlan)](
    plan: PlanT, run: SubjectRun[PlanT], context: PlanContext
) -> CleanupReport:
    """The report of a discovered plan, before anything is applied, with
    what every subject shares; each subject's findings add their own fields.

    A run is marked ``unpinned`` when it sent a plain channel name, which
    the provider looked up as written: it has no pins saved, or names saved
    after ``pin`` ran, or an --include override. A pinned name is sent as
    its ID, and IDs, sets, and patterns never count. An --include override
    is never pinned, even by an ID a saved exclusion's pin shares.
    """
    sent = context.sent
    kinds = context.reference_kinds

    def entries(
        references: Sequence[ChannelReference] | None, *, pinned: bool
    ) -> tuple[ReferenceEntry, ...] | None:
        if references is None:
            return None
        return tuple(
            ReferenceEntry(
                reference=reference,
                pinned_as=_pinned_as(sent, reference) if pinned else None,
                kind=kinds.get(reference),
            )
            for reference in references
        )

    include = entries(context.include, pinned=not sent.typed)
    exclude = entries(context.exclude, pinned=True)
    included = {entry.reference: entry for entry in include or ()}
    channels = _channel_entries(
        plan.channels,
        run.item_channel_ids(plan),
        pinned_by=sent.pinned_by,
        participants=context.participants,
        selected_by={
            channel_id: included[reference]
            for channel_id, reference in context.selected_by.items()
            if reference in included
        },
    )
    created_times = run.created_times(plan)
    # The provider's limitations matter where something could change, in both
    # output formats; safety contract 8 depends on the file one.
    declared = plan.limitations if created_times else ()
    return CleanupReport(
        mode=context.mode,
        subject=context.subject,
        provider=plan.provider,
        workspace=context.workspace,
        identity=plan.identity,
        include=include,
        exclude=exclude,
        start=plan.bounds.start,
        end=plan.bounds.end,
        newer_than=context.newer_than,
        older_than=context.older_than,
        cap=context.cap,
        channels=channels,
        renamed=_renamed(channels),
        unpinned=any(
            entry.kind == "name" for entry in (*(include or ()), *(exclude or ()))
        ),
        eligible=len(created_times),
        oldest=min(created_times, default=None),
        newest=max(created_times, default=None),
        ineligible=plan.ineligible,
        ineligible_reasons=plan.ineligible_reasons,
        limitations=tuple(
            CodedMessage(code=limitation.code, message=limitation.message)
            for limitation in declared
        ),
        at_confirmation=tuple(
            limitation.message for limitation in declared if limitation.at_confirmation
        ),
    )


def with_result(
    report: CleanupReport, result: CleanupResult, *, interrupted: bool = False
) -> CleanupReport:
    """``report`` with the outcomes apply recorded, and whether it was
    interrupted. The run stopped early exactly when it left items
    unattempted."""
    return report.model_copy(
        update={
            "result": result,
            "stopped": result.unattempted > 0,
            "interrupted": interrupted,
        }
    )


class SetupOutcome(Record):
    """What one setup command did, from which its report is built: its
    status, the workspace as the command leaves it, and the account it
    verified, if it signed in or checked the sign-in.

    Unlike ``SetupReport`` it holds the workspace itself, and nothing the
    report derives from it or from the files: the shown settings, the next
    step, the directory, and where the credentials are.
    """

    status: SetupStatus
    workspace: SavedWorkspace
    identity: Identity | None = None


_SHOWS_SETTINGS: frozenset[SetupStatus] = frozenset(
    {"configured", "unchanged", "shown"}
)


def setup_report(
    outcome: SetupOutcome,
    *,
    config_dir: Path,
    signed_in: bool,
    credentials: CredentialsEntry | None = None,
) -> SetupReport:
    """The report of a setup command's ``outcome``, with the next step for a
    workspace that is ``signed_in`` or not."""
    workspace = outcome.workspace
    selection = workspace.selection
    notice = workspace.notice
    # config shows the saved settings; auth reports the account instead. Only
    # a query of the configuration repeats them in JSON; a change counts them.
    settings = selection.settings if outcome.status in _SHOWS_SETTINGS else None
    shown = settings if outcome.status == "shown" else None
    counted = None if shown is not None else settings
    return SetupReport(
        provider=selection.provider,
        workspace=selection.workspace,
        status=outcome.status,
        settings=settings,
        include=None if shown is None else shown.include,
        exclude=() if shown is None else shown.exclude,
        inclusions=None if counted is None else len(counted.include),
        exclusions=None if counted is None else len(counted.exclude),
        credential_store=workspace.credential_store,
        directory=config_dir.absolute(),
        credentials=credentials,
        identity=outcome.identity,
        warning=None
        if notice is None
        else CodedMessage(code=notice.code, message=notice.message),
        dropped_pins=workspace.dropped_pins,
        removed_exclusions=workspace.removed_exclusions,
        next_step=next_step(selection.settings, signed_in=signed_in),
    )


def next_step(settings: WorkspaceConfig, *, signed_in: bool) -> NextStep | None:
    """The setup command still to run before cleanup can: auth until the
    workspace is signed in, then config until it has inclusions."""
    if not signed_in:
        return "auth"
    return None if settings.include else "config"


def workspace_entry(
    selection: WorkspaceSelection,
    *,
    location: CredentialLocation | None,
    default: bool = False,
) -> WorkspaceEntry:
    """A saved workspace's line in ``config list``, whose credentials are at
    ``location``, or nowhere yet; ``default`` when it is the default."""
    return WorkspaceEntry(
        provider=selection.provider,
        workspace=selection.workspace,
        default=default,
        include=selection.settings.include,
        exclude=selection.settings.exclude,
        credentials=CredentialsEntry(location=location),
        next_step=next_step(selection.settings, signed_in=location is not None),
    )


def pin_report(
    selection: WorkspaceSelection,
    identity: Identity,
    pins: Iterable[PinEntry],
    *,
    status: PinStatus,
) -> PinReport:
    """The outcome of ``pin``; renamed entries are listed once more on their own."""
    entries = tuple(pins)
    return PinReport(
        provider=selection.provider,
        workspace=selection.workspace,
        status=status,
        identity=identity,
        entries=entries,
        pins=tuple(
            PinState(list=entry.list, id=entry.id, result=entry.result)
            for entry in entries
        ),
        renamed=_renamed(entries),
    )


class UsageExample(Record):
    """One example in help or a provider's reference: what it does, and the
    command line after the program's name."""

    description: str
    command: tuple[str, ...]


class SignInEntry(Record):
    """A sign-in method as ``providers`` reports it: a ``SignInMethod``'s
    name and summary without its flow, which is code; whether it is the
    provider's default; and whether it can be approved on another device,
    with ``--no-browser``."""

    name: MethodName
    summary: DisplayText
    default: bool = False
    no_browser: bool = False


class CleanupEntry(Record):
    """A subject a provider can preview, with the changes it can make, in
    the order ``ProviderCapability`` lists them; none when it only previews."""

    subject: SubjectName
    changes: tuple[ProviderCapability, ...] = ()


class SelectorSyntax(Record):
    """The syntax part of a provider's ``SelectorHelp``: without its
    examples, which a reference holds apart as commands."""

    literals: DisplayText
    patterns: DisplayText | None = None
    sets: tuple[SelectorSet, ...] = ()


class ProviderEntry(Record):
    """One installed provider in ``providers``: its sign-in methods, the
    default first, and the subjects it can clean up."""

    name: ProviderName
    sign_in: tuple[MethodName, ...]
    cleanups: tuple[SubjectName, ...]


class ProviderList(Record):
    """The outcome of ``providers``: every installed provider."""

    version: DocumentVersion = 1
    providers: tuple[ProviderEntry, ...]


class ProviderReference(Record):
    """The outcome of ``providers NAME``: what the provider registered, read
    without signing in or reading any file. It holds the provider's sign-in
    methods, its cleanups, its channel syntax when it registered one, every
    limit, and a few examples of the usual runs.
    """

    version: DocumentVersion = 1
    name: ProviderName
    display_name: DisplayText
    sign_in: tuple[SignInEntry, ...] = ()
    cleanups: tuple[CleanupEntry, ...] = ()
    selectors: SelectorSyntax | None = None
    limits: tuple[DisplayText, ...] = ()
    examples: tuple[UsageExample, ...] = ()
