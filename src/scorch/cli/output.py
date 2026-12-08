"""A command's result on standard output: one JSON document, or its table view."""

import json

from pydantic import BaseModel

from scorch.cli import console as consoles
from scorch.cli.invocation import OutputFormat
from scorch.cli.render.cleanup import render_cleanup
from scorch.cli.render.pins import render_pins
from scorch.cli.render.providers import (
    render_provider_list,
    render_provider_reference,
)
from scorch.cli.render.setup import render_setting, render_setup, render_workspaces
from scorch.cli.reports import (
    CleanupReport,
    PinReport,
    ProviderList,
    ProviderReference,
    SettingReport,
    SetupReport,
    WorkspaceList,
)


def emit_json(document: BaseModel) -> None:
    """Print a report as one line of ASCII JSON, keys in model field order.

    Rich must not wrap, highlight, or interpret the line: it is a single
    document for machines, and non-ASCII text is escaped by the encoder.
    """
    consoles.console.print(
        json.dumps(document.model_dump(mode="json"), ensure_ascii=True),
        soft_wrap=True,
        markup=False,
        highlight=False,
        emoji=False,
    )


def emit(
    report: CleanupReport
    | SetupReport
    | PinReport
    | WorkspaceList
    | SettingReport
    | ProviderList
    | ProviderReference,
    output_format: OutputFormat,
    *,
    verbose: bool = False,
    paging: bool = False,
) -> None:
    """Print a command's result: JSON, or the view of its kind of report.

    ``verbose`` lists a cleanup report's items and failures in the table view,
    and ``paging`` lets a long plan's tables be shown in the pager; the JSON
    document holds what the report holds.
    """
    if output_format == "json":
        emit_json(report)
        return
    console = consoles.console
    match report:
        case CleanupReport():
            render_cleanup(report, console, verbose=verbose, paging=paging)
        case SetupReport():
            render_setup(report, console)
        case PinReport():
            render_pins(report, console)
        case WorkspaceList():
            render_workspaces(report, console)
        case SettingReport():
            render_setting(report, console)
        case ProviderList():
            render_provider_list(report, console)
        case ProviderReference():
            render_provider_reference(report, console)
