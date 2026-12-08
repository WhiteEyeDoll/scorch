"""Channel pins: ``pins.yaml`` binds configured literal references to stable IDs.

``config.yaml`` keeps the channel references as the user wrote them. ``pin``
records, per workspace and per list, which conversation ID each literal name or
ID in ``include`` and ``exclude`` denoted, together with the
workspace it was verified in. A run sends a pinned reference as its ID, so a
rename cannot change the scope and a renamed protected channel stays protected.

A pinned reference should equal the channel's current name (or be its ID).
When it no longer does, the channel was renamed: runs and ``pin`` call for the
saved reference to be corrected with ``config`` and pinned again, but keep
using the ID meanwhile.

A missing file or a missing pin is fine: that reference resolves by name, as
written. ``pin`` also records the references it found to be sets or patterns,
which no pin can hold, so a run can tell them from a name saved after ``pin``
ran: the plan names such a name, and every ``--include`` override, as looked
up as written. A pin for a reference no longer in its list, or pins recorded
for another workspace, are stale and stop the run until ``pin`` is run again.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field

from scorch.application.config import (
    LIST_ENTRIES,
    LISTS,
    ConfigError,
    ConfigModel,
    ListName,
    WorkspaceConfig,
    WorkspaceFile,
    WorkspaceSelection,
    directory_lock,
    load_yaml_model,
    write_private_yaml,
)
from scorch.models import OMIT_NONE, ReadOnlyMap, Record, empty_map
from scorch.providers.models import ChannelReference, OpaqueId
from scorch.values import unique

PINS_FILENAME = "pins.yaml"
_INVALID_FILE = (
    "Invalid YAML pins file; delete pins.yaml, then run 'scorch pin' for each "
    "workspace that used pins."
)


class DynamicReferences(ConfigModel):
    """The saved references ``pin`` found to be sets or patterns, per list."""

    include: tuple[ChannelReference, ...] = ()
    exclude: tuple[ChannelReference, ...] = ()

    def of(self, list_name: ListName) -> tuple[ChannelReference, ...]:
        return self.include if list_name == "include" else self.exclude


class WorkspacePins(ConfigModel):
    """One workspace's pins: for each list, a saved reference and its channel ID."""

    workspace_id: OpaqueId
    include: ReadOnlyMap[ChannelReference, OpaqueId] = Field(default_factory=empty_map)
    exclude: ReadOnlyMap[ChannelReference, OpaqueId] = Field(default_factory=empty_map)
    # None in a record written before pins recorded them: every reference
    # without a pin is then noted, until ``pin`` runs again.
    dynamic: Annotated[DynamicReferences | None, OMIT_NONE] = None

    def of(self, list_name: ListName) -> Mapping[ChannelReference, OpaqueId]:
        return self.include if list_name == "include" else self.exclude

    def unpinned(
        self, list_name: ListName, references: Sequence[ChannelReference]
    ) -> tuple[ChannelReference, ...]:
        """Those of ``references`` that are neither pinned nor recorded as
        sets or patterns: names saved after ``pin`` ran, looked up as written."""
        dynamic = () if self.dynamic is None else self.dynamic.of(list_name)
        pinned = self.of(list_name)
        return tuple(
            reference
            for reference in references
            if reference not in pinned and reference not in dynamic
        )


class _PinsFile(WorkspaceFile[WorkspacePins]):
    """``pins.yaml``: one workspace's pins per workspace."""


def pins_path(config_dir: Path) -> Path:
    return config_dir / PINS_FILENAME


def _read(config_dir: Path) -> _PinsFile:
    parsed = load_yaml_model(
        pins_path(config_dir), _PinsFile, label="pins file", invalid=_INVALID_FILE
    )
    return _PinsFile() if parsed is None else parsed


def load_pins(config_dir: Path, selection: WorkspaceSelection) -> WorkspacePins | None:
    return _read(config_dir).record_of(selection)


def save_pins(
    config_dir: Path, selection: WorkspaceSelection, pins: WorkspacePins
) -> None:
    """Replace this workspace's pins privately and atomically."""
    with directory_lock(config_dir):
        updated = _read(config_dir).with_record(selection, pins)
        write_private_yaml(
            pins_path(config_dir), updated.model_dump(mode="json"), label="pins file"
        )


def drop_unconfigured(
    config_dir: Path, selection: WorkspaceSelection, settings: WorkspaceConfig
) -> int:
    """Remove the pins of references no longer saved; return how many went.

    Dropping a pin needs no lookup and can only unpin, so config does it
    when it removes entries; adding or changing a pin is left to ``pin``.
    """
    with directory_lock(config_dir):
        pins = load_pins(config_dir, selection)
        if pins is None:
            return 0
        kept = {
            list_name: {
                reference: channel_id
                for reference, channel_id in pins.of(list_name).items()
                if reference in settings.of(list_name)
            }
            for list_name in LISTS
        }
        dynamic = pins.dynamic
        if dynamic is not None:
            recorded = dynamic

            def still(list_name: ListName) -> tuple[ChannelReference, ...]:
                saved = settings.of(list_name)
                return tuple(ref for ref in recorded.of(list_name) if ref in saved)

            dynamic = DynamicReferences(
                include=still("include"), exclude=still("exclude")
            )
        dropped = sum(len(pins.of(name)) - len(kept[name]) for name in LISTS)
        if dropped or dynamic != pins.dynamic:
            save_pins(
                config_dir,
                selection,
                WorkspacePins(
                    workspace_id=pins.workspace_id,
                    include=kept["include"],
                    exclude=kept["exclude"],
                    dynamic=dynamic,
                ),
            )
        return dropped


def needs_correction(
    reference: ChannelReference, channel_id: OpaqueId, name: str
) -> bool:
    """Whether a pinned reference no longer names its channel.

    An ID never changes; a written name should equal the current name exactly.
    """
    return reference not in (channel_id, name)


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
    ) -> Self | None:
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


class SentReferences(Record):
    """What a run sends to the provider, and which saved reference pinned each ID."""

    include: tuple[ChannelReference, ...]
    exclude: tuple[ChannelReference, ...]
    # Channel ID -> the saved reference that pinned it.
    pinned_by: ReadOnlyMap[OpaqueId, ChannelReference]
    workspace_id: OpaqueId | None
    # With a pins record: saved names sent as written because they were saved
    # after ``pin`` ran, and the --include override, which is never pinned.
    unpinned: tuple[ChannelReference, ...] = ()
    typed: tuple[ChannelReference, ...] = ()

    @property
    def pinned(self) -> bool:
        """Whether ``pins.yaml`` has a record for the workspace, even an empty one."""
        return self.workspace_id is not None


def check_current(pins: WorkspacePins, settings: WorkspaceConfig) -> None:
    """Refuse pins for references that are no longer configured."""
    for list_name in LISTS:
        saved = settings.of(list_name)
        if any(reference not in saved for reference in pins.of(list_name)):
            raise ConfigError(
                "pins.yaml pins a channel reference that is no longer in the "
                f"saved {LIST_ENTRIES[list_name]} ({list_name}); run 'scorch pin' to "
                "update it.",
                code="stale_pins",
            )


def apply_pins(
    pins: WorkspacePins | None,
    settings: WorkspaceConfig,
    *,
    include: Sequence[ChannelReference] | None = None,
) -> SentReferences:
    """Replace pinned references by their IDs.

    ``include`` is a per-run inclusion override; its references are sent as
    given. Saved exclusions are always pinned.
    """
    if pins is None:
        return SentReferences(
            include=tuple(settings.include if include is None else include),
            exclude=tuple(settings.exclude),
            pinned_by={},
            workspace_id=None,
        )
    check_current(pins, settings)
    used: dict[OpaqueId, ChannelReference] = {}

    def send(
        list_name: ListName, references: Sequence[ChannelReference]
    ) -> tuple[ChannelReference, ...]:
        mapping = pins.of(list_name)
        sent = []
        for reference in references:
            channel_id = mapping.get(reference)
            if channel_id is None:
                sent.append(reference)
            else:
                sent.append(channel_id)
                used.setdefault(channel_id, reference)
        return unique(sent)

    saved_include = settings.include if include is None else ()
    return SentReferences(
        include=send("include", settings.include)
        if include is None
        else tuple(include),
        exclude=send("exclude", settings.exclude),
        pinned_by=used,
        workspace_id=pins.workspace_id,
        unpinned=unique(
            [
                *pins.unpinned("include", saved_include),
                *pins.unpinned("exclude", settings.exclude),
            ]
        ),
        typed=() if include is None else tuple(include),
    )
