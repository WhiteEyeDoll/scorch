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
written. A pin for a reference no longer in its list, or pins recorded for
another workspace, are stale and stop the run until ``pin`` is run again.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from pydantic import Field

from scorch.cli.config import (
    ConfigError,
    ConfigModel,
    WorkspaceConfig,
    WorkspaceFile,
    WorkspaceSelection,
    directory_lock,
    load_yaml_model,
    write_private_yaml,
)
from scorch.models import ReadOnlyMap, Record, empty_map
from scorch.providers.models import ChannelReference, OpaqueId
from scorch.values import unique

PINS_FILENAME = "pins.yaml"
type ListName = Literal["include", "exclude"]
LISTS: tuple[ListName, ...] = ("include", "exclude")
# What each list holds, as its messages name the saved entries.
LIST_ENTRIES: Mapping[ListName, str] = MappingProxyType(
    {"include": "inclusions", "exclude": "exclusions"}
)
_INVALID_FILE = (
    "Invalid YAML pins file; delete pins.yaml, then run 'scorch pin' for each "
    "workspace that used pins."
)


class WorkspacePins(ConfigModel):
    """One workspace's pins: for each list, a saved reference and its channel ID."""

    workspace_id: OpaqueId
    include: ReadOnlyMap[ChannelReference, OpaqueId] = Field(default_factory=empty_map)
    exclude: ReadOnlyMap[ChannelReference, OpaqueId] = Field(default_factory=empty_map)

    def of(self, list_name: ListName) -> Mapping[ChannelReference, OpaqueId]:
        return self.include if list_name == "include" else self.exclude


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
                if reference in configured(settings, list_name)
            }
            for list_name in LISTS
        }
        dropped = sum(len(pins.of(name)) - len(kept[name]) for name in LISTS)
        if dropped:
            save_pins(
                config_dir,
                selection,
                WorkspacePins(
                    workspace_id=pins.workspace_id,
                    include=kept["include"],
                    exclude=kept["exclude"],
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


class SentReferences(Record):
    """What a run sends to the provider, and which saved reference pinned each ID."""

    include: tuple[ChannelReference, ...]
    exclude: tuple[ChannelReference, ...]
    # Channel ID -> the saved reference that pinned it.
    pinned_by: ReadOnlyMap[OpaqueId, ChannelReference]
    workspace_id: OpaqueId | None


def configured(
    settings: WorkspaceConfig, list_name: ListName
) -> tuple[ChannelReference, ...]:
    """The saved references of one of the lists pins cover."""
    return settings.include if list_name == "include" else settings.exclude


def check_current(pins: WorkspacePins, settings: WorkspaceConfig) -> None:
    """Refuse pins for references that are no longer configured."""
    for list_name in LISTS:
        saved = configured(settings, list_name)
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

    return SentReferences(
        include=send("include", settings.include)
        if include is None
        else tuple(include),
        exclude=send("exclude", settings.exclude),
        pinned_by=used,
        workspace_id=pins.workspace_id,
    )
