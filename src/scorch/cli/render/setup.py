"""The outcome panel of ``config``, ``auth``, and ``auth check``, the
table of ``config list``, and the value ``config get`` prints."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType

from rich.console import Console
from rich.text import Text

from scorch.application.config import workspace_label
from scorch.application.errors import SIGN_IN, add_inclusions
from scorch.cli.console import escape_controls
from scorch.cli.render.widgets import (
    account_grid,
    cell_text,
    heading,
    lines_text,
    print_panel,
    print_table,
)
from scorch.cli.reports import (
    CredentialsEntry,
    NextStep,
    SettingReport,
    SetupReport,
    SetupStatus,
    WorkspaceList,
)
from scorch.cli.theme import palette
from scorch.cli.wording import counted
from scorch.models import Record

_TITLES: Mapping[SetupStatus, str] = MappingProxyType(
    {
        "configured": "Workspace configured",
        "unchanged": "Workspace unchanged",
        "shown": "Workspace configuration",
        "authenticated": "Signed in",
        "verified": "Sign-in verified",
    }
)
_SUBTITLES: Mapping[SetupStatus, str] = MappingProxyType(
    {
        "configured": "Saved locally · nothing in the chat service changed",
        "unchanged": "Nothing to change · nothing was written",
        "shown": "Read-only · nothing changed",
        "authenticated": (
            "Credentials saved locally · nothing in the chat service changed"
        ),
        "verified": "Read-only · nothing changed",
    }
)


def _next_step(step: NextStep, alias: str) -> str:
    """The setup step still to run for the workspace ``alias``."""
    if step == "auth":
        return f"Sign in with {SIGN_IN}"
    advice = add_inclusions(alias)
    return advice[:1].upper() + advice[1:]


def _shown_path(path: Path) -> str:
    """A local path, with the home directory shortened to ~."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    # ValueError: outside the home directory; RuntimeError: there is none.
    except ValueError, RuntimeError:
        return str(path)


def _path_cell(path: Path) -> Text:
    return cell_text(_shown_path(path))


def _credentials_words(credentials: CredentialsEntry) -> str:
    """Where the credentials are, as every view says it."""
    if credentials.location == "keychain":
        return (
            "OS keychain"
            if credentials.keychain is None
            else f"OS keychain ({escape_controls(credentials.keychain)})"
        )
    if credentials.location == "file":
        return "credentials.yaml in this directory"
    return "Not signed in"


def _credentials_cell(credentials: CredentialsEntry) -> Text:
    words = _credentials_words(credentials)
    return Text(words, style=palette().muted if credentials.location is None else "")


# A saved list without entries, as every view of it says.
_NO_ENTRIES = "None"


def _list_cell(references: Sequence[str]) -> Text:
    if not references:
        return Text(_NO_ENTRIES, style=palette().muted)
    return lines_text(references)


def render_setup(report: SetupReport, console: Console) -> None:
    """Which workspace and account, and what is saved for it."""
    details = account_grid(
        workspace_label(report.provider, report.workspace), report.identity
    )
    details.add_row("", "")
    if report.settings is not None:
        details.add_row("Include", _list_cell(report.settings.include))
        details.add_row("Exclude", _list_cell(report.settings.exclude))
    details.add_row("Directory", _path_cell(report.directory))
    if report.credentials is not None:
        details.add_row("Credentials", _credentials_cell(report.credentials))
    if report.removed_exclusions:
        details.add_row(
            "Unprotected",
            Text(
                "No longer excluded: "
                + escape_controls(", ".join(report.removed_exclusions)),
                style=palette().warning,
            ),
        )
    if report.dropped_pins:
        count = report.dropped_pins
        details.add_row(
            "Pins",
            Text(
                f"{counted(count, 'pin', 'pins')} removed with the entries they pinned"
            ),
        )
    if report.next_step is not None:
        details.add_row("", "")
        details.add_row(
            "Next",
            Text(
                escape_controls(_next_step(report.next_step, report.workspace)),
                style=palette().emphasis,
            ),
        )
    if report.warning is not None:
        details.add_row("", "")
        details.add_row(
            "Warning",
            Text(escape_controls(report.warning.message), style=palette().warning),
        )
    print_panel(
        console,
        details,
        title=heading(_TITLES[report.status], palette().preview),
        subtitle=_SUBTITLES[report.status],
        subtitle_style=palette().preview,
    )


class WorkspaceRow(Record):
    """A saved workspace in ``config list``."""

    configuration: str
    credentials: str
    include: str
    exclude: str


def render_workspaces(report: WorkspaceList, console: Console) -> None:
    """One row per saved workspace, then the directory they are saved in."""
    if report.workspaces:
        print_table(
            console,
            [
                WorkspaceRow(
                    configuration=workspace_label(entry.provider, entry.workspace)
                    + (" (default)" if entry.default else ""),
                    credentials=_credentials_words(entry.credentials),
                    include=", ".join(entry.include) or _NO_ENTRIES,
                    exclude=", ".join(entry.exclude) or _NO_ENTRIES,
                )
                for entry in report.workspaces
            ],
        )
    else:
        console.print(
            Text(
                f"No saved workspaces match; add one with {SIGN_IN}.",
                style=palette().muted,
            )
        )
    console.print(
        Text(
            escape_controls(
                f"Saved in {_shown_path(report.directory)} · read-only, nothing "
                "changed."
            ),
            style=palette().muted,
        )
    )


def render_setting(report: SettingReport, console: Console) -> None:
    """The value alone, one list entry per line, for a script to read."""
    value = report.value
    if value is None:
        lines = []
    elif isinstance(value, tuple):
        lines = [str(entry) for entry in value]
    elif isinstance(value, str):
        lines = [value]
    else:
        lines = [f"{value:g}"]
    for line in lines:
        console.print(escape_controls(line), markup=False, highlight=False)
