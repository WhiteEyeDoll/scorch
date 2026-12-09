"""Pin configured literal channel references to stable IDs in ``pins.yaml``."""

from functools import partial
from typing import Annotated

import typer

from scorch.application.pinning import resolve_pins, save_resolution
from scorch.cli import console as consoles
from scorch.cli.console import interactive, read_confirmation, run_terminable
from scorch.cli.failures import Activity, guarded, report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.progress import channel_listing_label, discovery_shown
from scorch.cli.render.pins import render_pin_preview
from scorch.cli.reports import PinReport, pin_report


def _pin(invocation: CliOptions, *, skip_confirmation: bool) -> PinReport:
    """Resolve, preview, confirm, and save; the outcome both formats print."""
    machine = invocation.output_format == "json"
    resolution = run_terminable(
        resolve_pins(
            invocation.config_dir,
            invocation.workspace,
            invocation.request_timeout(),
            showing=partial(
                discovery_shown,
                channel_listing_label,
                None if machine else consoles.error_console,
            ),
        )
    )
    report = pin_report(
        resolution.selection,
        resolution.identity,
        resolution.entries,
        status="previewed" if resolution.pending else "unchanged",
    )
    if not machine:
        render_pin_preview(report, consoles.error_console)
    if not resolution.pending or (machine and not skip_confirmation):
        return report
    if not skip_confirmation:
        answer = read_confirmation("Write these pins to pins.yaml? [y/N]")
        if answer.strip().lower() not in ("y", "yes"):
            raise typer.Abort
    save_resolution(invocation.config_dir, resolution)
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
        typer.Option("--no-confirm", help="Save without asking."),
    ] = False,
) -> None:
    """Save the configured channels' IDs, so renames cannot change the scope."""
    invocation: CliOptions = ctx.obj
    # Like a cleanup command's confirmation: refused before signing in, so a
    # later step can always ask. JSON mode previews instead of asking.
    if (
        invocation.output_format != "json"
        and not skip_confirmation
        and not interactive()
    ):
        report_error(
            invocation.output_format,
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
