"""Pin configured literal channel references to stable IDs in ``pins.yaml``."""

import asyncio
from collections.abc import Mapping, MutableMapping, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Annotated

import typer

from scorch.cli import console as consoles
from scorch.cli.authentication import signed_in_provider_context
from scorch.cli.codes import CliError
from scorch.cli.config import (
    ConfigError,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    workspace_settings,
)
from scorch.cli.console import interactive, read_confirmation
from scorch.cli.failures import Activity, guarded, report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.pins import (
    LISTS,
    ListName,
    WorkspacePins,
    configured,
    load_pins,
    save_pins,
)
from scorch.cli.render.pins import render_pin_preview
from scorch.cli.reports import PinEntry, PinReport, pin_report
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import LiteralResolver
from scorch.providers.conformance import conforms
from scorch.providers.models import Channel, Identity


class Resolution(Record):
    """The account pin resolved as, and each configured entry's result.

    ``recorded`` is whether pins.yaml already has a record for this workspace,
    verified in the workspace the account belongs to.
    """

    identity: Identity
    entries: tuple[PinEntry, ...]
    recorded: bool


async def _resolve(
    provider_context: AbstractAsyncContextManager[ChatProvider],
    settings: WorkspaceConfig,
    existing: WorkspacePins | None,
) -> Resolution:
    """Resolve every configured literal; existing pins are verified by their ID."""
    entries: list[PinEntry] = []
    async with provider_context as provider:
        if not conforms(provider, LiteralResolver):
            raise CliError(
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
        for list_name in LISTS:
            previous = dict(current.of(list_name)) if current is not None else {}
            references = configured(settings, list_name)
            if references:
                entries.extend(
                    await _resolve_list(
                        provider, list_name, references, previous=previous
                    )
                )
            # What _resolve_list did not take is no longer configured.
            entries.extend(_dropped(list_name, previous))
        if existing is not None and current is None:
            for list_name in LISTS:
                entries.extend(_dropped(list_name, existing.of(list_name)))
    return Resolution(
        identity=identity, entries=tuple(entries), recorded=current is not None
    )


async def _resolve_list(
    provider: LiteralResolver,
    list_name: ListName,
    references: Sequence[str],
    *,
    previous: MutableMapping[str, str],
) -> list[PinEntry]:
    """Resolve one list's references, taking each one's pin out of ``previous``."""
    lookups = [previous.get(reference, reference) for reference in references]
    resolved = await provider.resolve_literals(lookups)
    # The protocol's types are not checked at runtime: refuse anything else.
    if len(resolved) != len(references) or not all(
        channel is None or isinstance(channel, Channel) for channel in resolved
    ):
        raise CliError(
            "The provider returned an invalid pin resolution.",
            code="invalid_provider_data",
        )
    entries = []
    for reference, channel in zip(references, resolved, strict=True):
        old = previous.pop(reference, None)
        if old is not None and (channel is None or channel.id != old):
            # A pin's ID is the scope, and an ID names one conversation: one
            # that resolves as a set or pattern, or to another conversation,
            # is never silently dropped or adopted.
            raise CliError(
                "A pinned ID did not resolve to its own conversation; no pins "
                "were written.",
                code="invalid_provider_data",
            )
        if channel is None:
            entries.append(
                PinEntry(list=list_name, reference=reference, result="dynamic")
            )
            continue
        entries.append(
            PinEntry(
                list=list_name,
                reference=reference,
                id=channel.id,
                name=channel.name,
                result="pinned" if old is None else "unchanged",
            )
        )
    return entries


def _dropped(list_name: ListName, pins: Mapping[str, str]) -> list[PinEntry]:
    return [
        PinEntry(list=list_name, reference=reference, id=channel_id, result="dropped")
        for reference, channel_id in pins.items()
    ]


def _require_lists(settings: WorkspaceConfig, existing: WorkspacePins | None) -> None:
    """Refuse a workspace with nothing to pin and no pins to drop.

    With both lists emptied, pin still runs while pins remain: dropping them is
    the only way out of the stale_pins every run then reports.
    """
    if settings.include or settings.exclude:
        return
    if existing is not None and (existing.include or existing.exclude):
        return
    raise ConfigError(
        "No saved channels or exclusions to pin; run 'scorch config' first."
    )


def _pins(resolution: Resolution) -> WorkspacePins:
    """The pins to save: every resolved literal that is not being dropped."""

    def pinned(list_name: ListName) -> dict[str, str]:
        return {
            entry.reference: entry.id
            for entry in resolution.entries
            if entry.list == list_name
            and entry.result != "dropped"
            and entry.id is not None
        }

    return WorkspacePins(
        workspace_id=resolution.identity.workspace_id,
        include=pinned("include"),
        exclude=pinned("exclude"),
    )


def _save_unless_changed(
    invocation: CliOptions,
    selection: WorkspaceSelection,
    resolution: Resolution,
) -> None:
    """Save pins, unless the channel lists changed since they were resolved.

    For example, another command may just have saved an exclusion. The lists
    are compared and the pins saved under the directory's lock, so none can
    change in between.
    """
    with directory_lock(invocation.config_dir):
        current = workspace_settings(
            load_config(config_file(invocation.config_dir)),
            selection.provider,
            selection.workspace,
        )
        resolved = selection.settings
        if (current.include, current.exclude) != (resolved.include, resolved.exclude):
            raise ConfigError(
                "The saved channel lists changed while pinning; no pins were "
                "written. Run pin again."
            )
        save_pins(invocation.config_dir, selection, _pins(resolution))


def _pin(invocation: CliOptions, *, skip_confirmation: bool) -> PinReport:
    """Resolve, preview, confirm, and save; the outcome both formats print."""
    machine = invocation.output_format == "json"
    selection = invocation.saved_workspace()
    existing = load_pins(invocation.config_dir, selection)
    _require_lists(selection.settings, existing)
    # pin is how stale pins are repaired, so it binds only the account.
    provider_context = signed_in_provider_context(
        selection, invocation.config_dir, invocation.request_timeout(selection)
    )
    resolution = asyncio.run(_resolve(provider_context, selection.settings, existing))
    # Recording a workspace without literal entries still matters: it tells
    # later runs that pin has checked this workspace's lists.
    pending = not resolution.recorded or any(
        entry.result in ("pinned", "dropped") for entry in resolution.entries
    )
    report = pin_report(
        selection,
        resolution.identity,
        resolution.entries,
        status="previewed" if pending else "unchanged",
    )
    if not machine:
        render_pin_preview(report, consoles.error_console)
    if not pending or (machine and not skip_confirmation):
        return report
    if not skip_confirmation:
        answer = read_confirmation("Write these pins to pins.yaml? [y/N]")
        if answer.strip().lower() not in ("y", "yes"):
            raise typer.Abort
    _save_unless_changed(invocation, selection, resolution)
    return report.model_copy(update={"status": "pinned"})


_PIN = Activity(label="Pinning", cancelled_message="Cancelled; no pins were written.")
# Once pins.yaml is saved, a failure can no longer say nothing was.
_PINNED = Activity(
    label="The pins were saved, but showing them",
    cancelled_message="Cancelled after the pins were saved.",
)


def pin(
    ctx: typer.Context,
    *,
    skip_confirmation: Annotated[
        bool,
        typer.Option("--no-confirm", help="Save without asking for confirmation."),
    ] = False,
) -> None:
    """Save the configured channels' IDs so renames do not change the cleanup scope."""
    invocation: CliOptions = ctx.obj
    # Like a cleanup command's DELETE prompt: refused before signing in, so a
    # later step can always ask. JSON mode previews instead of asking.
    if (
        invocation.output_format != "json"
        and not skip_confirmation
        and not interactive()
    ):
        report_error(
            invocation,
            "confirmation_required",
            "pin asks before writing pins.yaml and needs a terminal for that; "
            "add --no-confirm after reviewing a preview with --output-format json.",
        )
    report = guarded(
        invocation, _PIN, lambda: _pin(invocation, skip_confirmation=skip_confirmation)
    )
    guarded(
        invocation,
        _PINNED if report.status == "pinned" else _PIN,
        lambda: emit(report, invocation.output_format),
    )
