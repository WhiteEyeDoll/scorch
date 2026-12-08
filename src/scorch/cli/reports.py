"""Every JSON document the CLI prints, and the builders that fill them.

These models are the explicit field list of a report: a field added to a
domain model that can hold private data (message, file, reaction) or to the
configuration stays out of every report until someone adds it here. Two
domain records are reported without a model of their own, each through one
serializer here: a cleanup report's account (Identity) by its IDs alone,
never the names or email the record also holds, and the outcome tally
(CleanupResult, with its failures, which hold nothing private) with its
unattempted count added and each failure's kind first. Field order is the
JSON key order, and each optional field states when it is left out, so the
documented contract in docs/cli.md is visible in one place. Reports are
frozen records: unknown fields are rejected, and validation errors never echo
the private text a report may hold.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    Field,
    PlainSerializer,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapSerializer,
    WrapValidator,
)

from scorch.cleanup import (
    FilePlan,
    FileReach,
    FileScope,
    IneligibleCount,
    MessagePlan,
    ReactionPlan,
)
from scorch.cleanup.models import CleanupResult, MessageAction
from scorch.cli.config import (
    CredentialStore,
    WorkspaceAlias,
    WorkspaceConfig,
    WorkspaceSelection,
)
from scorch.cli.credentials import CredentialLocation
from scorch.cli.pins import ListName, needs_correction
from scorch.models import (
    OMIT_FALSY,
    OMIT_NONE,
    STRICT_ADAPTER_CONFIG,
    ReadOnlyMap,
    Record,
    empty_map,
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
    SubjectName,
    UtcTimestamp,
)
from scorch.providers.selector_help import PlatformLimit, SelectorSet
from scorch.providers.sign_in import MethodName
from scorch.values import DisplayText, readable, unique

type PinResult = Literal["pinned", "unchanged", "dynamic", "dropped"]
type PinStatus = Literal["pinned", "previewed", "unchanged"]
type SetupStatus = Literal["configured", "shown", "authenticated", "verified"]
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


# What the table shows but a cleanup report's JSON never holds: content and
# human-facing names. A saved or shared report keeps IDs, times, and counts,
# which someone with the credentials can check against the workspace, never
# what people wrote or what anything is called.
_TABLE_ONLY = Field(exclude=True)


class AccountIds(Record):
    """The account in a cleanup report: its IDs, never the email or the
    workspace's name, which an ``Identity`` also holds."""

    user_id: OpaqueId
    workspace_id: OpaqueId


def _account_ids(identity: Identity) -> AccountIds:
    return AccountIds(user_id=identity.user_id, workspace_id=identity.workspace_id)


class RenamedId(Record):
    """A renamed pin in a cleanup report: its list and channel ID, never a
    name, which a ``RenamedEntry`` also holds."""

    list: ListName
    id: OpaqueId


def _renamed_ids(entries: tuple[RenamedEntry, ...]) -> tuple[RenamedId, ...]:
    return tuple(RenamedId(list=entry.list, id=entry.id) for entry in entries)


class ChannelEntry(Record):
    """A ``Channel`` in a plan report, with what the run adds to it.

    Unlike the channel, its name is table-only, and so absent from a report
    read back from JSON. It adds the saved reference that pinned it, its item
    count, and its label.
    """

    id: OpaqueId
    name: Annotated[str | None, _TABLE_ONLY] = None
    kind: Annotated[ChannelKind | None, OMIT_NONE] = None
    pinned_as: Annotated[str | None, _TABLE_ONLY] = None
    count: int
    # What the table shows in place of the name, such as the other member of a
    # direct message. Never written to JSON, which keeps other people's names
    # out of the reports people save and share.
    label: Annotated[DisplayText | None, _TABLE_ONLY] = None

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
    created_at: IsoTimestamp
    text: Annotated[str | None, _TABLE_ONLY] = None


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
    # Only in verbose reports, and only in the table.
    name: Annotated[str | None, _TABLE_ONLY] = None


class ReactionEntry(Record):
    """A ``Reaction`` in a plan report, without its user; the emoji is for the
    table only, and the reacted text for verbose tables only."""

    channel_id: OpaqueId
    message_id: OpaqueId
    # The reacted message's time; platforms do not expose the reaction's own.
    message_created_at: IsoTimestamp
    # The emoji's name.
    name: Annotated[str | None, _TABLE_ONLY] = None
    # The reacted message's text; only in verbose reports, and only in the table.
    text: Annotated[str | None, _TABLE_ONLY] = None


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
    # The saved settings: config only.
    include: Annotated[tuple[ChannelReference, ...] | None, OMIT_NONE] = None
    exclude: Annotated[tuple[ChannelReference, ...], OMIT_FALSY] = ()
    credential_store: CredentialStore
    # The configuration directory, holding config.yaml, pins.yaml, and any
    # credentials.yaml.
    directory: Path
    # Only from the commands that decide or check where credentials are.
    credentials: Annotated[CredentialsEntry | None, OMIT_NONE] = None
    # Only from auth, which verified the account.
    identity: Annotated[Identity | None, OMIT_NONE] = None
    # Something the user must act on.
    warning: Annotated[CodedMessage | None, OMIT_NONE] = None
    # Only from config: pins removed with the entries they pinned.
    dropped_pins: Annotated[int, OMIT_FALSY] = 0
    # The saved exclusions this config run removed: protection it took away,
    # said out loud.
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


# A setting ``config`` names: a workspace's own lists and credential store,
# or a setting every workspace shares (``SharedKey``): the request timeout,
# and the workspace a command uses when none is named.
type ConfigKey = Literal["include", "exclude", "credential-store", "timeout", "default"]
type SharedKey = Literal["timeout", "default"]


class SettingReport(Record):
    """The outcome of ``config get``: one setting's value.

    A list holds its saved entries, the timeout its seconds, the credential
    store its setting, and the default workspace its alias, None when none is
    saved; ``default`` marks a timeout nothing saved.
    """

    version: DocumentVersion = 1
    key: ConfigKey
    value: (
        tuple[ChannelReference, ...] | float | CredentialStore | WorkspaceAlias | None
    )
    default: Annotated[bool, OMIT_FALSY] = False


class PinEntry(Record):
    list: ListName
    reference: ChannelReference
    # Absent for a dynamic entry: a set or pattern.
    id: Annotated[OpaqueId | None, OMIT_NONE] = None
    # The current name, for entries the provider resolved.
    name: Annotated[str | None, OMIT_NONE] = None
    result: PinResult

    @property
    def renamed(self) -> RenamedEntry | None:
        """This entry, when it stays pinned but its saved reference no longer
        names its channel."""
        if self.result not in ("pinned", "unchanged"):
            return None
        return RenamedEntry.of(
            self.list, reference=self.reference, channel_id=self.id, name=self.name
        )


class RenamedEntry(Record):
    """A pinned channel whose saved reference no longer names it."""

    list: ListName
    id: OpaqueId
    # Absent only in a cleanup report read back from JSON, which keeps the IDs.
    reference: ChannelReference | None = None
    name: str | None = None

    @classmethod
    def of(
        cls,
        list_name: ListName,
        *,
        reference: str | None,
        channel_id: OpaqueId | None,
        name: str | None,
    ) -> RenamedEntry | None:
        """The entry of a pin whose saved reference no longer names its
        channel; None for anything else, such as an entry that pins nothing."""
        if (
            reference is None
            or channel_id is None
            or name is None
            or not needs_correction(reference, channel_id, name)
        ):
            return None
        return cls(list=list_name, id=channel_id, reference=reference, name=name)


class PinReport(Record):
    version: DocumentVersion = 1
    provider: ProviderName
    workspace: WorkspaceAlias
    status: PinStatus
    identity: Identity
    pins: tuple[PinEntry, ...]
    renamed: Annotated[tuple[RenamedEntry, ...], OMIT_FALSY] = ()


# Whether a cleanup run only previews its plan or applies it.
type RunMode = Literal["preview", "apply"]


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
    workspace: Annotated[WorkspaceAlias | None, _TABLE_ONLY] = None
    identity: Annotated[Identity, PlainSerializer(_account_ids, return_type=AccountIds)]
    # The service lets this account delete what others wrote, where the
    # subject's changes could reach it.
    may_delete_others: Annotated[bool, OMIT_FALSY] = False
    # What was asked for, as typed; the table shows it, and JSON records the
    # resolved channels by ID instead.
    include: Annotated[tuple[ChannelReference, ...] | None, _TABLE_ONLY] = None
    exclude: Annotated[tuple[ChannelReference, ...] | None, _TABLE_ONLY] = None
    # File reports only: which files the run covers.
    files_scope: Annotated[FileScope | None, OMIT_NONE] = None
    # The UTC date limits: start is included, end excluded. older_than is the
    # duration as typed, when it set the end.
    start: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    end: Annotated[IsoTimestamp | None, OMIT_NONE] = None
    older_than: Annotated[str | None, OMIT_NONE] = None
    # Message reports only: how each message is changed.
    action: Annotated[MessageAction | None, OMIT_NONE] = None
    # The most items the run may change, when a cap was given.
    cap: Annotated[int | None, OMIT_NONE] = None
    # What discovery found.
    channels: tuple[ChannelEntry, ...]
    pinned_by: Annotated[ReadOnlyMap[OpaqueId, ChannelReference], _TABLE_ONLY] = Field(
        default_factory=empty_map
    )
    renamed: Annotated[
        tuple[RenamedEntry, ...],
        PlainSerializer(_renamed_ids, return_type=tuple[RenamedId, ...]),
        OMIT_FALSY,
    ] = ()
    # Whether names were looked up as written where a pin could hold them: no
    # pins record, or names saved after ``pin`` ran, or an --include override.
    unpinned: Annotated[bool, OMIT_FALSY] = False
    # Which, for the table only: selectors as typed never reach JSON.
    unpinned_references: Annotated[tuple[ChannelReference, ...], _TABLE_ONLY] = ()
    typed_references: Annotated[tuple[ChannelReference, ...], _TABLE_ONLY] = ()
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
    # Eligible files also shared where the service does not say, which a
    # deletion removes from there too.
    hidden_shares: Annotated[int, OMIT_FALSY] = 0
    scanned: Annotated[bool, OMIT_FALSY] = False
    history_limited: Annotated[bool, OMIT_FALSY] = False
    limitations: Annotated[tuple[CodedMessage, ...], OMIT_FALSY] = ()
    # The provider's limitations to repeat where the change is confirmed.
    at_confirmation: Annotated[tuple[DisplayText, ...], _TABLE_ONLY] = ()
    # What the Scope row sums up, which the item lists hold only in verbose
    # reports: the files' known sizes and how many have none, the files
    # shared nowhere, and the messages reacted to.
    total_size: Annotated[int, _TABLE_ONLY] = 0
    unknown_sizes: Annotated[int, _TABLE_ONLY] = 0
    orphaned: Annotated[int, _TABLE_ONLY] = 0
    reacted_messages: Annotated[int, _TABLE_ONLY] = 0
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
        return f"{self.provider}/{self.workspace}"


class Findings(Record):
    """One subject's own part of a plan report.

    ``plan_report`` adds what every subject shares. ``item_channel_ids``
    holds the channel each eligible item counts in, once per item and channel
    (a file counts in every channel it is shared in); ``created_times`` their
    creation times.
    The other fields are the plan report fields of the same names.
    """

    item_channel_ids: tuple[OpaqueId, ...]
    created_times: tuple[UtcTimestamp, ...]
    action: MessageAction | None = None
    files_scope: FileScope | None = None
    not_editable: int = 0
    stale_candidates: int = 0
    shared_elsewhere: int = 0
    file_reach: FileReach | None = None
    shares_to_remove: int = 0
    shared_beyond: int = 0
    kept_in_channels: int = 0
    hidden_shares: int = 0
    may_delete_others: bool = False
    scanned: bool = False
    history_limited: bool = False
    total_size: int = 0
    unknown_sizes: int = 0
    orphaned: int = 0
    reacted_messages: int = 0
    messages: tuple[MessageEntry, ...] | None = None
    files: tuple[FileEntry, ...] | None = None
    reactions: tuple[ReactionEntry, ...] | None = None


class PlanContext(Record):
    """What a run adds to its discovered plan: the request and the saved pins.

    ``include`` and ``exclude`` are the user's lists as sent, None when the run
    is not scoped by them. ``pinned_by`` maps each pinned channel ID to the saved
    reference that pinned it.
    """

    subject: SubjectName
    mode: RunMode
    workspace: WorkspaceAlias
    include: tuple[ChannelReference, ...] | None
    exclude: tuple[ChannelReference, ...] | None
    pinned_by: ReadOnlyMap[OpaqueId, ChannelReference]
    # Whether pins.yaml has a record for this workspace, even an empty one.
    pinned: bool
    # With a record: saved names sent as written, saved after ``pin`` ran, and
    # the --include override, never pinned.
    unpinned: tuple[ChannelReference, ...] = ()
    typed: tuple[ChannelReference, ...] = ()
    # Whether the provider can pin, so a missing record is worth a note.
    can_pin: bool
    older_than: str | None
    cap: int | None
    # What the table shows in place of channel names, by channel ID.
    labels: ReadOnlyMap[OpaqueId, DisplayText] = Field(default_factory=empty_map)


def message_findings(plan: MessagePlan, *, verbose: bool) -> Findings:
    """Messages are listed, with their text, only in verbose reports."""
    return Findings(
        item_channel_ids=tuple(message.channel_id for message in plan.messages),
        created_times=tuple(message.created_at for message in plan.messages),
        action=plan.action,
        may_delete_others=plan.identity.may_delete_others is True,
        not_editable=plan.not_editable,
        stale_candidates=plan.stale_candidates,
        history_limited=plan.history_limited,
        messages=tuple(
            MessageEntry(
                channel_id=message.channel_id,
                message_id=message.id,
                created_at=message.created_at,
                text=message.text,
            )
            for message in plan.messages
        )
        if verbose
        else None,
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
            name=file.name,
        )
        for file in (*plan.files, *partly.values())
    )


def file_findings(plan: FilePlan, *, verbose: bool) -> Findings:
    """Files are listed, with their names, only in verbose reports. Each file
    to delete is an item, and so is each share only taken out of a chosen
    channel."""
    sizes = [file.size for file in plan.files if file.size is not None]
    chosen = {channel.id for channel in plan.channels}
    return Findings(
        item_channel_ids=(
            *(channel_id for file in plan.files for channel_id in file.channel_ids),
            *(share.message.channel_id for share in plan.shares),
        ),
        created_times=(
            *(file.created_at for file in plan.files),
            *(share.created_at for share in plan.shares),
        ),
        files_scope=plan.files_scope,
        may_delete_others=plan.identity.may_delete_others is True,
        shared_elsewhere=plan.shared_elsewhere,
        # Orphaned files are shared nowhere, so nothing reaches beyond.
        file_reach=None if plan.files_scope == "orphaned" else plan.file_reach,
        shares_to_remove=len(plan.shares),
        shared_beyond=sum(
            1
            for file in plan.files
            if file.channel_ids and not chosen.issuperset(file.channel_ids)
        ),
        kept_in_channels=plan.kept_in_channels,
        hidden_shares=sum(1 for file in plan.files if file.hidden_shares),
        total_size=sum(sizes),
        unknown_sizes=len(plan.files) - len(sizes),
        orphaned=sum(1 for file in plan.files if not file.channel_ids),
        files=_file_entries(plan) if verbose else None,
    )


def reaction_findings(plan: ReactionPlan, *, verbose: bool) -> Findings:
    """Reactions are listed, with the reacted text, only in verbose reports.

    A reaction plan never warns that the account may delete others' items:
    removing a reaction takes only the account's own, whatever its rights.
    """
    return Findings(
        item_channel_ids=tuple(reaction.channel_id for reaction in plan.reactions),
        created_times=tuple(reaction.created_at for reaction in plan.reactions),
        scanned=plan.scanned,
        history_limited=plan.history_limited,
        reacted_messages=len(
            {(reaction.channel_id, reaction.message_id) for reaction in plan.reactions}
        ),
        reactions=tuple(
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
    )


def _channel_entries(
    channels: Iterable[Channel],
    item_channel_ids: Iterable[OpaqueId],
    *,
    pinned_by: Mapping[OpaqueId, ChannelReference],
    labels: Mapping[OpaqueId, str],
) -> tuple[ChannelEntry, ...]:
    counts = Counter(item_channel_ids)
    return tuple(
        ChannelEntry(
            id=channel.id,
            name=channel.name,
            kind=channel.kind,
            pinned_as=pinned_by.get(channel.id),
            count=counts[channel.id],
            label=labels.get(channel.id),
        )
        for channel in channels
    )


_CHANNEL_ID = TypeAdapter[str](OpaqueId, config=STRICT_ADAPTER_CONFIG)


def readable_labels(labels: object) -> dict[OpaqueId, str]:
    """The labels a provider gave that are text a person can read, by
    channel ID.

    Labels are display only, so anything else, such as a result that is not
    a mapping, a key that is no channel ID, or a label that is blank or holds
    control characters, is left out instead of failing the report.
    """
    if not isinstance(labels, Mapping):
        return {}
    labels_by_id: dict[OpaqueId, str] = {}
    for channel_id, label in labels.items():
        text = readable(label)
        try:
            if text is not None:
                labels_by_id[_CHANNEL_ID.validate_python(channel_id)] = text
        except ValidationError:
            continue
    return labels_by_id


def _renamed(
    entries: Iterable[ChannelEntry | PinEntry],
) -> tuple[RenamedEntry, ...]:
    """The entries whose saved reference no longer names their pinned channel.

    They stay pinned by ID; reports list them so the reference can be corrected.
    """
    return tuple(renamed for entry in entries if (renamed := entry.renamed) is not None)


def plan_report(
    plan: MessagePlan | FilePlan | ReactionPlan,
    findings: Findings,
    context: PlanContext,
) -> CleanupReport:
    """The report of a discovered plan, before anything is applied.

    A run whose provider can pin is marked ``unpinned`` when names were looked
    up as written: it has no pins saved, or names saved after ``pin`` ran, or
    an --include override.
    """
    channels = _channel_entries(
        plan.channels,
        findings.item_channel_ids,
        pinned_by=context.pinned_by,
        labels=context.labels,
    )
    referenced = {*(context.include or ()), *(context.exclude or ())}
    created_times = findings.created_times
    # The provider's limitations matter where something could change, in both
    # output formats; safety contract 8 depends on the file one.
    declared = plan.limitations if created_times else ()
    return CleanupReport(
        mode=context.mode,
        subject=context.subject,
        provider=plan.provider,
        workspace=context.workspace,
        identity=plan.identity,
        may_delete_others=findings.may_delete_others,
        include=context.include,
        exclude=context.exclude or None,
        files_scope=findings.files_scope,
        start=plan.bounds.start,
        end=plan.bounds.end,
        older_than=context.older_than,
        action=findings.action,
        cap=context.cap,
        channels=channels,
        pinned_by={
            channel_id: reference
            for channel_id, reference in context.pinned_by.items()
            if channel_id in referenced
        },
        renamed=_renamed(channels),
        unpinned=context.can_pin
        and bool(referenced)
        and (not context.pinned or bool(context.unpinned or context.typed)),
        unpinned_references=context.unpinned if context.can_pin else (),
        typed_references=context.typed if context.can_pin else (),
        eligible=len(created_times),
        oldest=min(created_times, default=None),
        newest=max(created_times, default=None),
        ineligible=plan.ineligible,
        ineligible_reasons=plan.ineligible_reasons,
        not_editable=findings.not_editable,
        stale_candidates=findings.stale_candidates,
        shared_elsewhere=findings.shared_elsewhere,
        file_reach=findings.file_reach,
        shares_to_remove=findings.shares_to_remove,
        shared_beyond=findings.shared_beyond,
        kept_in_channels=findings.kept_in_channels,
        hidden_shares=findings.hidden_shares,
        scanned=findings.scanned,
        history_limited=findings.history_limited,
        limitations=tuple(
            CodedMessage(code=limitation.code, message=limitation.message)
            for limitation in declared
        ),
        at_confirmation=tuple(
            limitation.message for limitation in declared if limitation.at_confirmation
        ),
        total_size=findings.total_size,
        unknown_sizes=findings.unknown_sizes,
        orphaned=findings.orphaned,
        reacted_messages=findings.reacted_messages,
        messages=findings.messages,
        files=findings.files,
        reactions=findings.reactions,
    )


class SetupOutcome(Record):
    """What one setup command did to a workspace, from which its report is built.

    Unlike ``SetupReport`` it holds the workspace itself, and nothing the
    report derives from it or from the files: the shown settings, the next
    step, the directory, and where the credentials are.
    """

    selection: WorkspaceSelection
    status: SetupStatus
    credential_store: CredentialStore
    identity: Identity | None = None
    warning: CodedMessage | None = None
    dropped_pins: int = 0
    removed_exclusions: tuple[ChannelReference, ...] = ()


_SHOWS_SETTINGS: frozenset[SetupStatus] = frozenset({"configured", "shown"})


def setup_report(
    outcome: SetupOutcome,
    *,
    config_dir: Path,
    signed_in: bool,
    credentials: CredentialsEntry | None = None,
) -> SetupReport:
    """The report of a setup command's ``outcome``, with the next step for a
    workspace that is ``signed_in`` or not."""
    selection = outcome.selection
    # config shows the saved settings; auth reports the account instead.
    settings = selection.settings if outcome.status in _SHOWS_SETTINGS else None
    return SetupReport(
        provider=selection.provider,
        workspace=selection.workspace,
        status=outcome.status,
        include=None if settings is None else settings.include,
        credential_store=outcome.credential_store,
        exclude=() if settings is None else settings.exclude,
        directory=config_dir.absolute(),
        credentials=credentials,
        identity=outcome.identity,
        warning=outcome.warning,
        dropped_pins=outcome.dropped_pins,
        removed_exclusions=outcome.removed_exclusions,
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
        pins=entries,
        renamed=_renamed(entries),
    )


class UsageExample(Record):
    """One example in help or a provider's reference: what it does, and the
    command line after the program's name."""

    description: str
    command: tuple[str, ...]


class SignInEntry(Record):
    """A sign-in method as ``providers`` reports it: a ``SignInMethod``'s
    name and summary without its flow, which is code, and whether it is the
    provider's default."""

    name: MethodName
    summary: DisplayText
    default: bool = False


class CleanupEntry(Record):
    """A subject a provider can preview, with the changes it can make, in
    the order ``ProviderCapability`` lists them; none when it only previews."""

    subject: SubjectName
    changes: tuple[ProviderCapability, ...] = ()


class SelectorSyntax(Record):
    """The syntax part of a provider's ``SelectorHelp``: without its limits
    and examples, which a reference filters and builds for one subject."""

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

    providers: tuple[ProviderEntry, ...]


class ProviderReference(Record):
    """The outcome of ``providers NAME``, and of ``providers NAME SUBJECT``
    for one ``subject``: what the provider registered, read without signing
    in or reading any file.

    For the provider, it holds its sign-in methods, every cleanup, and every
    limit; for one subject, that cleanup, its limits, and examples that
    preview its change. Both hold the channel syntax, when the provider
    registered one.
    """

    name: ProviderName
    display_name: DisplayText
    subject: SubjectName | None = None
    sign_in: tuple[SignInEntry, ...] = ()
    cleanups: tuple[CleanupEntry, ...] = ()
    selectors: SelectorSyntax | None = None
    limits: tuple[PlatformLimit, ...] = ()
    examples: tuple[UsageExample, ...] = ()
