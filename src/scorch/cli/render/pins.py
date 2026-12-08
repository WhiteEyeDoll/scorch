"""What ``pin`` shows: the pins it would write, then what it did."""

from collections.abc import Mapping
from types import MappingProxyType

from rich.console import Console
from rich.text import Text

from scorch.application.config import ListName, workspace_label
from scorch.application.pinning import PinResult
from scorch.cli.console import escape_controls
from scorch.cli.render.widgets import (
    account_grid,
    heading,
    print_panel,
    print_table,
    renamed_note,
)
from scorch.cli.reports import PinReport
from scorch.cli.theme import palette
from scorch.models import Record

_RESULTS: Mapping[PinResult, str] = MappingProxyType(
    {
        "pinned": "pinned",
        "unchanged": "unchanged",
        "dynamic": "dynamic kept",
        "dropped": "dropped",
    }
)


class PinRow(Record):
    """A saved entry in the pin preview; a renamed pin's result says so."""

    list: ListName
    reference: str
    name: str
    id: str
    result: str


def render_pin_preview(report: PinReport, console: Console) -> None:
    """The account and every entry with its result, before anything is written."""
    details = account_grid(
        workspace_label(report.provider, report.workspace), report.identity
    )
    print_panel(
        console,
        details,
        title=heading("Pin preview", palette().preview),
        subtitle=(
            "Writes pins.yaml only after you confirm · nothing in the chat "
            "service changes"
        ),
        subtitle_style=palette().preview,
    )
    console.print()
    console.print(Text("# Pins", style=palette().header))
    print_table(
        console,
        [
            PinRow(
                list=entry.list,
                reference=entry.reference,
                name=entry.name or "",
                id=entry.id or "",
                result=entry.result if entry.renamed is None else "renamed",
            )
            for entry in report.entries
        ],
    )


def render_pins(report: PinReport, console: Console) -> None:
    """What was written, or that nothing needed writing, and what to correct."""
    summary = " · ".join(
        f"{sum(entry.result == result for entry in report.pins)} {label}"
        for result, label in _RESULTS.items()
    )
    if report.status == "pinned":
        console.print(
            escape_controls(
                f"Workspace {workspace_label(report.provider, report.workspace)} "
                f"pinned: {summary}."
            )
        )
    else:
        console.print(Text(f"Nothing to pin: {summary}.", style=palette().muted))
    # Renamed channels stay pinned by ID; their saved reference needs correcting.
    for entry in report.renamed:
        console.print(
            Text(escape_controls(f"{renamed_note(entry)}."), style=palette().warning)
        )
