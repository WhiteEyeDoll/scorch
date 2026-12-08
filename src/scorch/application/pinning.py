"""Pinning a workspace's saved channel references: resolving each through
the provider, then saving the pins once a front end has shown them.

``resolve_pins`` signs in and resolves every saved literal, and verifies the
existing pins by their IDs; it writes nothing. ``save_resolution`` writes the
pins it resolved, unless the saved lists changed meanwhile.
"""

from collections.abc import Callable, Mapping, MutableMapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Annotated, Literal

from scorch.application.authentication import signed_in_provider
from scorch.application.config import (
    LISTS,
    ConfigError,
    ListName,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    saved_workspace,
    workspace_settings,
)
from scorch.application.errors import ApplicationError, add_inclusions
from scorch.application.pins import (
    DynamicReferences,
    RenamedEntry,
    WorkspacePins,
    load_pins,
    save_pins,
)
from scorch.models import OMIT_NONE, Record
from scorch.providers.capabilities import LiteralResolver
from scorch.providers.conformance import conforms
from scorch.providers.models import Channel, ChannelReference, Identity, OpaqueId

# What became of a saved entry: pinned now, pinned before and still the same,
# a set or pattern kept as it is, or a pin dropped with its entry.
type PinResult = Literal["pinned", "unchanged", "dynamic", "dropped"]


class PinEntry(Record):
    """One saved entry and what pinning it gave."""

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


class PinResolution(Record):
    """The workspace pinned, the account it resolved as, each saved entry's
    result, and the pins saved before."""

    selection: WorkspaceSelection
    identity: Identity
    entries: tuple[PinEntry, ...]
    existing: WorkspacePins | None

    @property
    def pins(self) -> WorkspacePins:
        """The pins to save: every resolved literal that is not being dropped,
        and the references found to be sets or patterns."""

        def pinned(list_name: ListName) -> dict[str, str]:
            return {
                entry.reference: entry.id
                for entry in self.entries
                if entry.list == list_name
                and entry.result != "dropped"
                and entry.id is not None
            }

        def dynamic(list_name: ListName) -> tuple[str, ...]:
            return tuple(
                entry.reference
                for entry in self.entries
                if entry.list == list_name and entry.result == "dynamic"
            )

        return WorkspacePins(
            workspace_id=self.identity.workspace_id,
            include=pinned("include"),
            exclude=pinned("exclude"),
            dynamic=DynamicReferences(
                include=dynamic("include"), exclude=dynamic("exclude")
            ),
        )

    @property
    def pending(self) -> bool:
        """Whether the pins differ from the saved record: a pin added or
        dropped, another workspace's record, and the sets and patterns, which
        a record from before pins kept them lacks. A workspace without
        literal entries is still recorded, so later runs know its lists were
        checked."""
        return self.pins != self.existing


def _require_lists(
    selection: WorkspaceSelection, existing: WorkspacePins | None
) -> None:
    """Refuse a workspace with nothing to pin and no pins to drop.

    With both lists emptied, pin still runs while pins remain: dropping them is
    the only way out of the stale_pins every run then reports.
    """
    settings = selection.settings
    if settings.include or settings.exclude:
        return
    if existing is not None and (existing.include or existing.exclude):
        return
    raise ConfigError(
        "No saved channels or exclusions to pin; "
        f"{add_inclusions(selection.workspace)} first."
    )


async def resolve_pins(
    config_dir: Path,
    workspace: str | None,
    timeout: float,
    *,
    showing: Callable[[], AbstractContextManager[object]],
) -> PinResolution:
    """Resolve every saved literal; existing pins are verified by their ID.

    Both lists share one lookup, so a provider that lists the workspace's
    channels to find a name lists them once; ``showing`` is the scope the
    lookup runs in, which shows its progress and rate-limit waits.
    """
    selection = saved_workspace(config_dir, workspace)
    settings = selection.settings
    existing = load_pins(config_dir, selection)
    _require_lists(selection, existing)
    # pin is how stale pins are repaired, so it binds only the account.
    provider_context = await signed_in_provider(selection, config_dir, timeout)
    async with provider_context as provider:
        if not conforms(provider, LiteralResolver):
            raise ApplicationError(
                "This provider does not support pinning channel references.",
                code="refused_before_change",
            )
        identity = await provider.get_identity()
        # Pins verified in another workspace mean nothing here; start over.
        current = (
            existing
            if existing is not None and existing.workspace_id == identity.workspace_id
            else None
        )
        previous: dict[ListName, dict[str, str]] = {
            list_name: dict(current.of(list_name)) if current is not None else {}
            for list_name in LISTS
        }
        references = [
            (list_name, reference)
            for list_name in LISTS
            for reference in settings.of(list_name)
        ]
        with showing():
            resolved = await _lookup(
                provider,
                [
                    previous[list_name].get(reference, reference)
                    for list_name, reference in references
                ],
            )
    resolved_entries = [
        _entry(list_name, reference, channel, previous=previous[list_name])
        for (list_name, reference), channel in zip(references, resolved, strict=True)
    ]
    entries: list[PinEntry] = []
    for list_name in LISTS:
        entries.extend(entry for entry in resolved_entries if entry.list == list_name)
        # What _entry did not take is no longer configured.
        entries.extend(_dropped(list_name, previous[list_name]))
    if existing is not None and current is None:
        for list_name in LISTS:
            entries.extend(_dropped(list_name, existing.of(list_name)))
    return PinResolution(
        selection=selection,
        identity=identity,
        entries=tuple(entries),
        existing=existing,
    )


async def _lookup(
    provider: LiteralResolver, lookups: Sequence[str]
) -> list[Channel | None]:
    """What each lookup names, in order; nothing is asked without lookups."""
    if not lookups:
        return []
    resolved = await provider.resolve_literals(lookups)
    # The protocol's types are not checked at runtime: refuse anything else.
    if len(resolved) != len(lookups) or not all(
        channel is None or isinstance(channel, Channel) for channel in resolved
    ):
        raise ApplicationError(
            "The provider returned an invalid pin resolution.",
            code="invalid_provider_data",
        )
    return resolved


def _entry(
    list_name: ListName,
    reference: str,
    channel: Channel | None,
    *,
    previous: MutableMapping[str, str],
) -> PinEntry:
    """One reference's result, taking its pin out of ``previous``."""
    old = previous.pop(reference, None)
    if old is not None and (channel is None or channel.id != old):
        # A pin's ID is the scope, and an ID names one conversation: one
        # that resolves as a set or pattern, or to another conversation,
        # is never silently dropped or adopted.
        raise ApplicationError(
            "A pinned ID did not resolve to its own conversation; no pins "
            "were written.",
            code="invalid_provider_data",
        )
    if channel is None:
        return PinEntry(list=list_name, reference=reference, result="dynamic")
    return PinEntry(
        list=list_name,
        reference=reference,
        id=channel.id,
        name=channel.name,
        result="pinned" if old is None else "unchanged",
    )


def _dropped(list_name: ListName, pins: Mapping[str, str]) -> list[PinEntry]:
    return [
        PinEntry(list=list_name, reference=reference, id=channel_id, result="dropped")
        for reference, channel_id in pins.items()
    ]


def save_resolution(config_dir: Path, resolution: PinResolution) -> None:
    """Save the resolved pins, unless the channel lists changed since they
    were resolved.

    For example, another command may just have saved an exclusion. The lists
    are compared and the pins saved under the directory's lock, so none can
    change in between.
    """
    selection = resolution.selection
    with directory_lock(config_dir):
        current = workspace_settings(
            load_config(config_file(config_dir)),
            selection.provider,
            selection.workspace,
        )
        resolved = selection.settings
        if (current.include, current.exclude) != (resolved.include, resolved.exclude):
            raise ConfigError(
                "The saved channel lists changed while pinning; no pins were "
                "written. Run pin again."
            )
        save_pins(config_dir, selection, resolution.pins)
