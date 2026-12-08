"""Provider-neutral discovery and deletion of the user's own uploaded files.

Files differ from messages in one safety-relevant way: a deletion removes the
file from every channel it is shared in. Discovery therefore keeps only files
whose shares all lie inside the selected scope, files that have no shares left
at all, or both, as ``FileScope`` says. Shares the service counts but does not
place (``File.hidden_shares``) cannot be judged by scope; the file stays the
user's to delete, and the plan carries the count for the warning.
"""

from collections.abc import Callable, Hashable, Sequence
from functools import partial
from typing import Annotated, Self

from pydantic import Field, model_validator

from scorch.cleanup._engine import (
    DiscoveryNotes,
    OneChangeCleanup,
    SubjectRules,
    Triage,
    Verdict,
)
from scorch.cleanup._execution import ChangeOperations, Operation
from scorch.cleanup._validation import RefusingChoice, checked_arguments
from scorch.cleanup.models import ALL_DATES, FailureCause, FileFailure, Plan, TimeBounds
from scorch.errors import ChatError
from scorch.providers.capabilities import FileDeleter, FileLister
from scorch.providers.models import Channel, File, FileScope
from scorch.values import unique, unique_by

FILE_SCOPES = RefusingChoice[FileScope](FileScope, label="file scope")


def _key(file: File) -> Hashable:
    return file.id


class FilePlan(Plan):
    """A provider-bound snapshot of deletable files; not proof of completeness."""

    channels: tuple[Channel, ...] = ()
    files_scope: FileScope = "channels"
    files: Annotated[
        tuple[File, ...],
        unique_by(_key, "A file cleanup plan holds each file once."),
    ]
    # Discovery note: own files in scope that are also shared outside it and
    # were therefore skipped.
    shared_elsewhere: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (self.files_scope == "orphaned") == bool(self.channels):
            raise ValueError(
                "A file plan has channels unless it covers orphaned files only."
            )
        return self


def _reconcile(versions: Sequence[File]) -> File | None:
    """One view of a file listed several times; disagreements never favour deletion.

    Listings through different channels can describe the same file at different
    moments. Shares are the union of everything observed, hidden shares the
    largest count, deletability needs every version to agree, and a file
    whose identity-level facts differ is unverifiable (None).
    """
    first = versions[0]
    if any(
        (version.owner_id, version.created_at) != (first.owner_id, first.created_at)
        for version in versions[1:]
    ):
        return None
    if len(versions) == 1:
        return first
    return first.model_copy(
        update={
            "channel_ids": unique(
                channel_id for version in versions for channel_id in version.channel_ids
            ),
            # The most any version counted, unknown only when none could tell.
            "hidden_shares": max(
                (
                    version.hidden_shares
                    for version in versions
                    if version.hidden_shares is not None
                ),
                default=None,
            ),
            "deletable": all(version.deletable for version in versions),
            # A version that is not deletable says why, if any does.
            "ineligible_reason": next(
                (
                    version.ineligible_reason
                    for version in versions
                    if version.ineligible_reason is not None
                ),
                None,
            ),
        }
    )


def _subject_verdict(plan: FilePlan) -> Callable[[File], Verdict]:
    selected = frozenset(channel.id for channel in plan.channels)

    def verdict(file: File) -> Verdict:
        # Scope first, as for messages: a file outside it is never counted as
        # ineligible.
        if not file.channel_ids:
            if plan.files_scope == "channels":
                return "outside"
        elif plan.files_scope == "orphaned":
            return "outside"
        elif not selected.issuperset(file.channel_ids):
            # Deleting would also remove it from channels outside the scope.
            return "shared_elsewhere"
        return "planned" if file.deletable else "ineligible"

    return verdict


_CHANGE = ChangeOperations(
    first=Operation[File](
        capability="file_delete",
        find=lambda provider: (
            provider.delete_file if isinstance(provider, FileDeleter) else None
        ),
        refusal="This provider does not support file deletion.",
        kind="delete",
    )
)


def _discovered(
    plan: FilePlan, triage: Triage[File], notes: DiscoveryNotes
) -> FilePlan:
    # File listings send no discovery notes.
    del notes
    return plan.model_copy(
        update={
            "files": triage.planned,
            "shared_elsewhere": triage.shared_elsewhere,
        }
    )


def _failure(file: File, cause: FailureCause) -> FileFailure:
    return FileFailure.of(cause, file_id=file.id)


_FILES = SubjectRules[File, FilePlan](
    noun="file",
    name="files",
    item=File,
    plan=FilePlan,
    items=lambda plan: plan.files,
    key=_key,
    owner=lambda file: file.owner_id,
    reconcile=_reconcile,
    subject_verdict=_subject_verdict,
    order=lambda file: (file.created_at, file.id),
    discovered=_discovered,
    collects_notes=False,
    failure=_failure,
    reason=lambda item: item.ineligible_reason,
)


class FileCleanup(OneChangeCleanup[File, FilePlan]):
    _rules = _FILES
    _change = _CHANGE

    async def discover(
        self,
        include: Sequence[str] = (),
        *,
        files_scope: FileScope = "channels",
        bounds: TimeBounds = ALL_DATES,
        exclude: Sequence[str] = (),
    ) -> FilePlan:
        """Discover own files in the final channel scope, own orphaned files, or
        both, as ``files_scope`` says.

        Orphaned files come from the whole workspace: they have no channel to
        scope them. File listings send no discovery notes, so there is no
        ``on_note``.
        """
        files_scope = FILE_SCOPES.checked(files_scope)
        orphaned_only = files_scope == "orphaned"
        arguments = checked_arguments(
            include, exclude, bounds, noun=None if orphaned_only else "file"
        )
        if orphaned_only and arguments.include:
            raise ChatError("Orphaned-file discovery takes no channel scope.")
        lister = self._reader(FileLister)
        return await self._discover(
            arguments,
            lambda scope: lister.list_files(
                scope.identity,
                scope.channels,
                files_scope=files_scope,
                hints=arguments.bounds.hints,
            ),
            draft=partial(FilePlan, files=(), files_scope=files_scope),
        )
