"""Provider-neutral discovery, deletion, and share removal of the user's own
uploaded files.

Files differ from messages in one safety-relevant way: a deletion removes the
file from every channel it is shared in. A file whose shares all lie inside
the selected scope, or that has none left (``FileScope``), is deleted whole.
One also shared outside the scope is taken out of the selected channels
instead, one of the user's share messages at a time (``FileShare``), and
stays wherever else it is shared; with ``reach="everywhere"`` it is deleted
whole too, unless an excluded channel holds it. Shares the service counts but
does not place (``File.hidden_shares``) cannot be judged by scope; the file
stays the user's to delete, and the plan carries the count for the warning.
Links from the user's own unsent messages (``File.unsent_shares``) lie
beyond every selection, as a share in a channel outside it does, and one to
be sent to an excluded channel (``File.unsent_channel_ids``) keeps the file
there as a share there would.
"""

from collections.abc import Awaitable, Callable, Hashable, Iterable, Sequence
from datetime import datetime
from typing import Annotated, Self

from pydantic import AfterValidator, Field, model_validator

from scorch.cleanup._engine import (
    ALWAYS,
    Cleanup,
    DiscoveryNotes,
    Scope,
    SubjectRules,
    Triage,
    Verdict,
)
from scorch.cleanup._execution import ChangeOperations, Operation, Step, first_step
from scorch.cleanup._validation import (
    DiscoveryArguments,
    RefusingChoice,
    checked_arguments,
    checked_request,
    provided_all,
)
from scorch.cleanup.models import FailureCause, FileFailure, FileShareFailure, Plan
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.capabilities import (
    ExclusionResolver,
    FileDeleter,
    FileLister,
    FileShareRemover,
)
from scorch.providers.conformance import conforms, implements
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    DeleteOutcome,
    File,
    FileReach,
    FileScope,
    FileShare,
    Identity,
    Ineligibility,
    LimitationCondition,
    OpaqueId,
    ProviderName,
    RemovalOutcome,
    ShareMessage,
    TimeBounds,
)
from scorch.values import unique, unique_by

FILE_SCOPES = RefusingChoice[FileScope](FileScope, label="file scope")
FILE_REACHES = RefusingChoice[FileReach](FileReach, label="file reach")


class FileRequest(Record):
    """What a file discovery is for: the ``files_scope``, which files it
    covers, and the ``file_reach``, how far deleting a file also shared
    outside the selected channels may go. The plan records both."""

    files_scope: FileScope = "channels"
    file_reach: FileReach = "selected"


# What a file discovery is for unless its caller says: the selected
# channels' files, each deleted only where they hold it all.
_IN_CHANNELS = FileRequest()


def _choices(request: FileRequest) -> None:
    """Refuse a request whose scope or reach is no member of its set."""
    FILE_SCOPES.checked(request.files_scope)
    FILE_REACHES.checked(request.file_reach)


type FileItem = File | FileShare


def _key(item: FileItem) -> Hashable:
    if isinstance(item, FileShare):
        return ("share", item.file.id, item.message.channel_id, item.message.message_id)
    return ("file", item.id)


def _order(item: FileItem) -> tuple[datetime | str, ...]:
    if isinstance(item, FileShare):
        message = item.message
        return (item.created_at, item.file.id, message.channel_id, message.message_id)
    return (item.created_at, item.id, "", "")


class FilePlan(Plan):
    """A provider-bound snapshot of files to delete and shares to remove; not
    proof of completeness."""

    channels: tuple[Channel, ...] = ()
    files_scope: FileScope = "channels"
    file_reach: FileReach = "selected"
    # The excluded channels, which a plan reaching everywhere never deletes a
    # file from; resolved only for such a plan.
    protected: Annotated[tuple[OpaqueId, ...], AfterValidator(unique)] = ()
    # Whether the provider can remove a share, so a file also shared outside
    # the scope is taken out of the selected channels instead of skipped.
    removes_shares: bool = False
    files: Annotated[
        tuple[File, ...],
        unique_by(_key, "A file cleanup plan holds each file once."),
    ]
    shares: Annotated[
        tuple[FileShare, ...],
        unique_by(_key, "A file cleanup plan holds each share once."),
    ] = ()
    # Discovery notes: own files in scope that are also shared outside it and
    # were skipped, and files that stay in a selected channel because a
    # message that holds them there is someone else's, or one the provider
    # cannot take them out with.
    shared_elsewhere: int = Field(default=0, ge=0)
    kept_in_channels: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (self.files_scope == "orphaned") == bool(self.channels):
            raise ValueError(
                "A file plan has channels unless it covers orphaned files only."
            )
        return self


def _cautious(removable: Iterable[bool | None]) -> bool | None:
    """Whether a message every version describes can take the file out:
    not when any version says it cannot, unknown when any could not tell."""
    seen = set(removable)
    if False in seen:
        return False
    return None if None in seen else True


def _share_messages(versions: Sequence[File]) -> tuple[ShareMessage, ...]:
    """The share messages of every version, each message once, or none when
    a shared version did not list its own, or versions disagree on who wrote
    a message: a part could not take the file out of a channel. A message is
    removable only as every version describes it (``_cautious``)."""
    if any(version.channel_ids and not version.share_messages for version in versions):
        return ()
    by_message: dict[tuple[OpaqueId, OpaqueId], list[ShareMessage]] = {}
    for version in versions:
        for message in version.share_messages:
            key = (message.channel_id, message.message_id)
            by_message.setdefault(key, []).append(message)
    merged: list[ShareMessage] = []
    for described in by_message.values():
        first = described[0]
        if any(message.author_id != first.author_id for message in described):
            return ()
        removable = _cautious(message.removable for message in described)
        merged.append(first.model_copy(update={"removable": removable}))
    return tuple(merged)


def _reconcile(versions: Sequence[FileItem]) -> FileItem | None:
    """One view of a file listed several times; disagreements never favour deletion.

    Listings through different channels can describe the same file at different
    moments. Shares and their messages are the union of everything observed,
    each message judged from every version of it (``_share_messages``),
    hidden and unsent shares the largest count, at least one per conversation
    any version names for an unsent share, deletability needs every version to
    agree, and a file whose identity-level facts differ is unverifiable
    (None). Listings return files only.
    """
    files = [version for version in versions if isinstance(version, File)]
    if len(files) != len(versions):
        return None
    first = files[0]
    if any(
        (version.owner_id, version.created_at) != (first.owner_id, first.created_at)
        for version in files[1:]
    ):
        return None
    if len(files) == 1:
        return first
    destinations = unique(
        channel_id for version in files for channel_id in version.unsent_channel_ids
    )
    return first.model_copy(
        update={
            "channel_ids": unique(
                channel_id for version in files for channel_id in version.channel_ids
            ),
            "share_messages": _share_messages(files),
            # The most any version counted, unknown only when none could tell.
            "hidden_shares": max(
                (
                    version.hidden_shares
                    for version in files
                    if version.hidden_shares is not None
                ),
                default=None,
            ),
            "unsent_shares": max(
                len(destinations),
                *(version.unsent_shares for version in files),
            ),
            "unsent_channel_ids": destinations,
            "deletable": all(version.deletable for version in files),
            # A version that is not deletable says why, if any does.
            "ineligible_reason": next(
                (
                    version.ineligible_reason
                    for version in files
                    if version.ineligible_reason is not None
                ),
                None,
            ),
        }
    )


class _Rules:
    """What one plan makes of a file and of a share of one."""

    def __init__(self, plan: FilePlan) -> None:
        self.plan = plan
        self.selected = frozenset(channel.id for channel in plan.channels)
        self.protected = frozenset(plan.protected)
        self.user_id = plan.identity.user_id

    def own(self, file: File) -> list[ShareMessage]:
        """The user's own messages that hold ``file`` in the selected channels
        and that the provider has not found it cannot take the file out with."""
        return [
            message
            for message in file.held_in(self.selected)
            if message.author_id == self.user_id and message.removable is not False
        ]

    def file(self, file: File) -> Verdict:
        # Scope first, as for messages: a file the plan's listing would not
        # return, such as one with no share in a selected channel, is outside
        # whatever the reach, and never counted as ineligible.
        if not file.in_listing(self.plan.files_scope, self.selected):
            return "outside"
        if file.shared_beyond(self.selected):
            return self._shared_elsewhere(file)
        return "planned" if file.deletable else "ineligible"

    def _shared_elsewhere(self, file: File) -> Verdict:
        """A file also shared outside the selected channels: deleted whole when
        the plan reaches everywhere and no excluded channel holds it or is
        where an unsent message of the user's takes it (``File.kept_by``),
        taken out of the selected channels when the provider can, else
        skipped."""
        plan = self.plan
        if plan.file_reach == "everywhere" and not file.kept_by(self.protected):
            return "planned" if file.deletable else "ineligible"
        if plan.removes_shares and file.held_in(self.selected):
            return "partly_planned" if file.deletable else "ineligible"
        return "shared_elsewhere"

    def share(self, share: FileShare) -> Verdict:
        # A share is planned only as discovery would plan it: the user's own
        # message, in a selected channel, of a file taken out of them.
        if self.file(share.file) != "partly_planned":
            return "outside"
        return "planned" if share.message in self.own(share.file) else "outside"


def _subject_verdict(plan: FilePlan) -> Callable[[FileItem], Verdict]:
    rules = _Rules(plan)

    def verdict(item: FileItem) -> Verdict:
        if isinstance(item, FileShare):
            return rules.share(item)
        return rules.file(item)

    return verdict


def _deleter(provider: object) -> Callable[[FileItem], Awaitable[DeleteOutcome]] | None:
    """The provider's file deletion, taking only the plan's files."""
    if not isinstance(provider, FileDeleter):
        return None
    delete = provider.delete_file

    async def call(item: FileItem) -> DeleteOutcome:
        if not isinstance(item, File):
            raise ChatError("Invalid file cleanup plan.")
        return await delete(item)

    return call


def _remover(
    provider: object,
) -> Callable[[FileItem], Awaitable[RemovalOutcome]] | None:
    """The provider's share removal, taking only the plan's shares."""
    if not isinstance(provider, FileShareRemover):
        return None
    remove = provider.remove_file_share

    async def call(item: FileItem) -> RemovalOutcome:
        if not isinstance(item, FileShare):
            raise ChatError("Invalid file cleanup plan.")
        return await remove(item)

    return call


_DELETE = ChangeOperations(
    first=Operation[FileItem](
        capability="file_delete",
        find=_deleter,
        refusal="This provider does not support file deletion.",
        kind="delete",
    )
)
_REMOVE = ChangeOperations(
    first=Operation[FileItem](
        capability="file_share_remove",
        find=_remover,
        refusal="This provider does not support removing a file from a channel.",
        kind="remove",
    )
)


def _discovered(
    plan: FilePlan, triage: Triage[FileItem], notes: DiscoveryNotes
) -> FilePlan:
    # File listings send no discovery notes.
    del notes
    rules = _Rules(plan)
    partly = [file for file in triage.partly if isinstance(file, File)]
    shares = tuple(
        FileShare(file=file, message=message)
        for file in partly
        for message in rules.own(file)
    )
    return plan.model_copy(
        update={
            "files": tuple(file for file in triage.planned if isinstance(file, File)),
            "shares": tuple(sorted(shares, key=_order)),
            "shared_elsewhere": triage.shared_elsewhere,
            "kept_in_channels": sum(
                1
                for file in partly
                if len(rules.own(file)) < len(file.held_in(rules.selected))
            ),
        }
    )


def _failure(item: FileItem, cause: FailureCause) -> FileFailure | FileShareFailure:
    if isinstance(item, FileShare):
        return FileShareFailure.of(
            cause,
            file_id=item.file.id,
            channel_id=item.message.channel_id,
            message_id=item.message.message_id,
        )
    return FileFailure.of(cause, file_id=item.id)


def _items(plan: FilePlan) -> tuple[FileItem, ...]:
    """The files to delete and the shares to remove, in one order."""
    return tuple(sorted((*plan.files, *plan.shares), key=_order))


def _reason(_plan: FilePlan, item: FileItem) -> Ineligibility | None:
    return item.ineligible_reason if isinstance(item, File) else None


def _conditions(plan: FilePlan) -> frozenset[LimitationCondition]:
    """The limitation conditions ``plan`` meets: whether it takes files out
    of channels, and whether it covers orphaned files."""
    met = set(ALWAYS)
    if plan.shares:
        met.add("taken_out")
    if plan.files_scope != "channels":
        met.add("orphaned")
    return frozenset(met)


_FILES = SubjectRules[FileItem, FilePlan](
    noun="file",
    name="files",
    item=File,
    plan=FilePlan,
    items=_items,
    key=_key,
    owner=lambda item: (item.file if isinstance(item, FileShare) else item).owner_id,
    reconcile=_reconcile,
    subject_verdict=_subject_verdict,
    order=_order,
    discovered=_discovered,
    collects_notes=False,
    failure=_failure,
    reason=_reason,
    conditions=_conditions,
)


class FileCleanup(Cleanup[FileItem, FilePlan]):
    _rules = _FILES

    def _steps(self, plan: FilePlan) -> Callable[[FileItem], Step[FileItem]]:
        # Deletion is the subject's change, refused when missing even for an
        # empty plan; taking a share out is needed only by a plan with some.
        delete = first_step(self.provider, _DELETE)
        remove = first_step(self.provider, _REMOVE) if plan.shares else None

        def step(item: FileItem) -> Step[FileItem]:
            chosen = remove if isinstance(item, FileShare) else delete
            if chosen is None:
                # Unreachable for the plan's own items, whose steps are bound
                # above; refused rather than guessed.
                raise ChatError("Invalid file cleanup plan.")
            return chosen

        return step

    def check_changes(self) -> None:
        """Refuse, with ``ChatError``, a provider that cannot delete files,
        before anything is discovered; ``apply()`` checks again. Removing a
        share is optional: without it, a file also shared outside the scope
        is skipped."""
        first_step(self.provider, _DELETE)

    def _removes_shares(self) -> bool:
        return implements(self.provider, "file_share_remove")

    def _exclusion_resolver(
        self, arguments: DiscoveryArguments, reach: FileReach
    ) -> ExclusionResolver | None:
        """The provider as the resolver of the exclusions a plan reaching
        everywhere protects, None when it needs none, or ``ChatError`` before
        any request."""
        if reach != "everywhere" or not arguments.exclude:
            return None
        if not conforms(self.provider, ExclusionResolver):
            raise ChatError(
                "This provider cannot resolve exclusions, which a file cleanup "
                "that reaches beyond the selected channels needs."
            )
        return self.provider

    async def discover(
        self,
        include: Sequence[str] = (),
        *,
        bounds: TimeBounds = ALL_DATES,
        exclude: Sequence[str] = (),
        request: FileRequest = _IN_CHANNELS,
    ) -> FilePlan:
        """Discover own files in the final channel scope, own orphaned files, or
        both, as ``request``'s scope says, and how far its reach takes a file
        also shared outside the scope.

        Orphaned files come from the whole workspace: they have no channel to
        scope them. File listings send no discovery notes, so there is no
        ``on_note``. A plan reaching everywhere resolves the exclusions too,
        before listing, so a file shared in an excluded channel is never
        deleted whole.
        """
        checked = checked_request(request, FileRequest, noun="file", check=_choices)
        files_scope, reach = checked.files_scope, checked.file_reach
        orphaned_only = files_scope == "orphaned"
        arguments = checked_arguments(
            include, exclude, bounds, noun=None if orphaned_only else "file"
        )
        if orphaned_only and arguments.include:
            raise ChatError("Orphaned-file discovery takes no channel scope.")
        lister = self._reader(FileLister)
        resolver = self._exclusion_resolver(arguments, reach)
        # Resolved once the provider has passed the engine's checks, as every
        # request is: right before the listing.
        protected: tuple[OpaqueId, ...] = ()

        async def listing(scope: Scope) -> list[File]:
            nonlocal protected
            if resolver is not None:
                excluded = provided_all(
                    await resolver.resolve_exclusions(list(arguments.exclude)),
                    Channel,
                    noun="channel",
                )
                protected = unique(channel.id for channel in excluded)
            return await lister.list_files(
                scope.identity,
                scope.channels,
                files_scope=files_scope,
                bounds=arguments.bounds,
            )

        def draft(
            *,
            provider: ProviderName,
            identity: Identity,
            channels: tuple[Channel, ...],
            bounds: TimeBounds,
        ) -> FilePlan:
            return FilePlan(
                provider=provider,
                identity=identity,
                channels=channels,
                bounds=bounds,
                files=(),
                files_scope=files_scope,
                file_reach=reach,
                protected=protected,
                removes_shares=self._removes_shares(),
            )

        return await self._discover(arguments, listing, draft=draft)
