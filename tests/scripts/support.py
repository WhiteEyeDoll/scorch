"""What the live suite's script tests share: its marked configuration
directory, with aliases of one provider configured, and seeding one channel
with any provider's seeder."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from integration.directory import initialize
from integration.seeding import (
    ChannelCount,
    Manifest,
    Seeder,
    SeedPlan,
    planned,
    post_items,
)
from scorch.application.config import (
    ScorchConfig,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    save_config,
    upsert_workspace,
)


def configure_suite(
    path: Path, provider: str, *aliases: str, include: str | None = None
) -> None:
    """Save ``aliases`` as workspaces of ``provider`` that each include
    ``include``, if given."""
    settings = WorkspaceConfig(include=() if include is None else (include,))
    config = ScorchConfig()
    for alias in aliases:
        config = upsert_workspace(config, provider, alias, settings=settings)
    save_config(config_file(path), config)


def suite_directory(
    path: Path, provider: str, *aliases: str, include: str | None = None
) -> Path:
    """A directory marked for the live suite, with ``aliases`` configured."""
    initialize(path)
    configure_suite(path, provider, *aliases, include=include)
    return path


async def seed(
    seeder: Seeder, path: Path, plan: SeedPlan, *, channel: str, count: int
) -> None:
    """Create ``count`` messages and ``plan``'s items in ``channel`` as
    ``seeder``'s account, recording the manifest at ``path``."""
    channels = await seeder.resolve([ChannelCount(channel=channel, count=count)])
    selection = WorkspaceSelection(
        provider="test", workspace="lab", settings=WorkspaceConfig()
    )
    data = planned(seeder, channels, plan, batch="batch", selection=selection)
    await post_items(seeder, Manifest(path, data))


def read_manifest(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def manifest_on_disk(path: Path | None) -> dict[str, Any] | None:
    """The manifest at ``path`` as a request finds it; None before the
    first save, or without a manifest."""
    return read_manifest(path) if path is not None and path.exists() else None


def assert_stopped_at_the_second(path: Path) -> None:
    """The manifest at ``path`` stopped with the first numbered message
    confirmed and the second pending."""
    stopped = read_manifest(path)
    assert stopped["status"] == "stopped"
    assert [item["number"] for item in stopped["confirmed"]] == [1]
    assert stopped["pending"]["number"] == 2


def assert_every_kind_in_order(path: Path, shapes: Sequence[str]) -> dict[str, Any]:
    """The finished manifest at ``path`` of two messages with one reaction
    each, ``shapes``, two replies, and one upload, in that order."""
    done = read_manifest(path)
    assert done["status"] == "complete"
    assert "pending" not in done
    assert len(done["confirmed"]) == done["requested"] == 2 * 2 + len(shapes) + 3
    assert [item["kind"] for item in done["confirmed"]] == [
        *("message", "reaction") * 2,
        *("shape",) * len(shapes),
        "reply",
        "reply",
        "file",
    ]
    return done


def owner(document: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """Whose a manifest is: its provider, alias, workspace, and user."""
    return (
        document["provider"],
        document["workspace"],
        document["workspace_id"],
        document["user_id"],
    )
