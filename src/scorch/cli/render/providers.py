"""The views of ``providers``."""

from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType

from pydantic import Field
from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scorch.cli.render.widgets import (
    examples_panel,
    heading,
    help_panel,
    print_command,
    print_table,
)
from scorch.cli.reports import (
    CleanupEntry,
    ProviderList,
    ProviderReference,
    SelectorSyntax,
)
from scorch.cli.theme import palette
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability

# The same for every provider, so the CLI states it rather than each
# provider's help: the engine subtracts exclusions, and the CLI keeps saved
# ones (safety contracts 2 and 3).
_EXCLUSIONS = (
    "Exclusions use the same forms and always win: an excluded channel stays out "
    "even if a selector names it. Saved exclusions remain when you pass --include; "
    "--exclude only adds more."
)

# What each change does, as a cleanup's row names it.
_CHANGE_WORDS: Mapping[ProviderCapability, str] = MappingProxyType(
    {
        "message_delete": "delete",
        "message_redact": "redact",
        "file_delete": "delete",
        "file_share_remove": "take out of channels",
        "reaction_delete": "remove",
        "scheduled_message_delete": "delete scheduled",
    }
)


# Each section's title, after its symbol.
_SIGN_IN = "🔒 Sign-in methods"
_CLEANUPS = "🧹 Cleanups"
_SELECTORS = "🔍 Selectors"
_LIMITS = "⚠ Limits"

# How a reference's examples are used: each previews, and the change itself
# is the same command without --preview.
_PREVIEW_FIRST = (
    "Replace work with your workspace alias. Each example previews; run it "
    "again without --preview to make the change, which asks first."
)


def label_grid(
    rows: Iterable[tuple[RenderableType, RenderableType]], *, spaced: bool = True
) -> Table:
    """Rows of a label and what it means, such as a selector form or a method,
    each after a blank line unless not ``spaced``."""
    grid = Table.grid(padding=(0, 2), expand=True)
    grid.add_column(no_wrap=True)
    grid.add_column(ratio=1)
    for index, (label, meaning) in enumerate(rows):
        # A box-less grid draws no gap between rows on its own.
        if spaced and index:
            grid.add_row()
        grid.add_row(label, meaning)
    return grid


class _ProviderRow(Record):
    """An installed provider in ``providers``."""

    provider: str
    sign_in_methods: str = Field(title="Sign-in methods")
    cleanups: str


def render_provider_list(report: ProviderList, console: Console) -> None:
    """One row per installed provider, then how to see one's reference."""
    print_table(
        console,
        [
            _ProviderRow(
                provider=entry.name,
                # The first is the provider's default.
                sign_in_methods=", ".join(
                    f"{name} (default)" if index == 0 else name
                    for index, name in enumerate(entry.sign_in)
                )
                or "none",
                cleanups=", ".join(entry.cleanups) or "none",
            )
            for entry in report.providers
        ],
    )
    console.print(
        Text(
            "For one provider's sign-in methods, selectors, and limits, run:",
            style=palette().muted,
        )
    )
    print_command(console, ["scorch", "providers", "NAME"])


def render_provider_reference(report: ProviderReference, console: Console) -> None:
    """A provider's reference, under its name: its sign-in methods and
    cleanups, then its channel syntax, limits, and examples."""
    console.print(heading(report.display_name, palette().header))
    if report.sign_in:
        console.print(_sign_in_panel(report))
    if report.cleanups:
        console.print(_cleanups_panel(report.cleanups))
    if report.selectors is not None:
        console.print(_forms_panel(report.selectors))
    if report.limits:
        console.print(_limits_panel(report.limits))
    if report.examples:
        console.print(examples_panel(report.examples, note=_PREVIEW_FIRST))


def _sign_in_panel(report: ProviderReference) -> Panel:
    colours = palette()
    rows = []
    for method in report.sign_in:
        name = Text(method.name, style=colours.label)
        if method.default:
            name.append(" (default)", style=colours.muted)
        summary = Text(method.summary, style=colours.body)
        if method.no_browser:
            summary.append(
                " With --no-browser, approve on another device.", style=colours.muted
            )
        rows.append((name, summary))
    return help_panel(label_grid(rows), _SIGN_IN)


def _cleanups_panel(cleanups: Sequence[CleanupEntry]) -> Panel:
    colours = palette()
    rows = (
        (
            Text(entry.subject, style=colours.label),
            Text(
                ", ".join(_CHANGE_WORDS[change] for change in entry.changes)
                or "preview only",
                style=colours.body,
            ),
        )
        for entry in cleanups
    )
    return help_panel(label_grid(rows, spaced=False), _CLEANUPS)


def _forms_panel(syntax: SelectorSyntax) -> Panel:
    """The provider's selector forms, then how exclusions combine with them."""
    colours = palette()
    forms: list[tuple[RenderableType, RenderableType]] = [
        (
            Text("Literals", style=colours.label),
            Text(syntax.literals, style=colours.body),
        )
    ]
    if syntax.patterns is not None:
        forms.append(
            (
                Text("Patterns", style=colours.label),
                Text(syntax.patterns, style=colours.body),
            )
        )
    if syntax.sets:
        # Each set's name in a column of its own, so a wrapped description
        # never runs under the next name.
        sets = label_grid(
            (
                (
                    Text(entry.selector, style=colours.emphasis),
                    Text(entry.description, style=colours.body),
                )
                for entry in syntax.sets
            ),
            spaced=False,
        )
        forms.append((Text("Sets", style=colours.label), sets))
    forms.append(
        (Text("Exclusions", style=colours.label), Text(_EXCLUSIONS, style=colours.body))
    )
    return help_panel(label_grid(forms), _SELECTORS)


def _limits_panel(limits: Sequence[str]) -> Panel:
    colours = palette()
    rows = []
    for limit in limits:
        text = Text(limit, style=colours.body)
        # A bullet in a column of its own, so wrapped lines hang under the text.
        rows.append((Text("•"), text))
    return help_panel(label_grid(rows, spaced=False), _LIMITS, style=colours.warning)
