"""The views of ``providers``, and the panels help shares with them."""

import shlex
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType

from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scorch.cli.render.widgets import print_command, print_table
from scorch.cli.reports import (
    CleanupEntry,
    ProviderList,
    ProviderReference,
    SelectorSyntax,
    UsageExample,
)
from scorch.cli.theme import palette
from scorch.models import Record
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import SubjectName
from scorch.providers.selector_help import PlatformLimit
from scorch.values import Choice, alternatives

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
    }
)

_SUBJECTS = Choice[SubjectName](SubjectName)

_UNCHECKED = "Your credentials and permissions were not checked."


def help_panel(body: RenderableType, title: str, *, style: str | None = None) -> Panel:
    """A titled panel, like the panels of a command's help."""
    return Panel(
        body,
        title=Text(title, style=style or palette().header),
        title_align="left",
        border_style=palette().border,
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


def examples_panel(examples: Iterable[UsageExample], *, note: str) -> Panel:
    """An Examples panel: each example's description over its command line,
    then ``note``."""
    colours = palette()
    grid = Table.grid(expand=True)
    grid.add_column(ratio=1)
    for example in examples:
        grid.add_row(Text(example.description, style=colours.label))
        grid.add_row(Text(shlex.join(("scorch", *example.command)), style=colours.body))
        grid.add_row()
    grid.add_row(Text(note, style=colours.muted))
    return help_panel(grid, "Examples")


class _ProviderRow(Record):
    """An installed provider in ``providers``."""

    provider: str
    methods: str
    cleanups: str


def render_provider_list(report: ProviderList, console: Console) -> None:
    """One row per installed provider, then how to see one's reference."""
    print_table(
        console,
        [
            _ProviderRow(
                provider=entry.name,
                methods=", ".join(entry.sign_in) or "none",
                cleanups=", ".join(entry.cleanups) or "none",
            )
            for entry in report.providers
        ],
    )
    console.print(
        Text(
            "For one provider's sign-in methods, channel selectors, and limits, run:",
            style=palette().muted,
        )
    )
    print_command(console, ["scorch", "providers", "NAME"])


def render_provider_reference(report: ProviderReference, console: Console) -> None:
    """A provider's reference: its sign-in methods and cleanups, or the one
    cleanup asked for, then its channel syntax, limits, and examples."""
    if report.sign_in:
        console.print(_sign_in_panel(report))
    if report.cleanups:
        console.print(_cleanups_panel(report.cleanups, report.display_name))
    if report.selectors is not None:
        console.print(_forms_panel(report.selectors, report.display_name))
    if report.limits:
        console.print(_limits_panel(report.limits, tagged=report.subject is None))
    if report.examples:
        console.print(
            examples_panel(
                report.examples, note="Replace work with your workspace alias."
            )
        )
    console.print(Text(_UNCHECKED, style=palette().muted))
    subjects = [entry.subject for entry in report.cleanups]
    if report.subject is None and subjects:
        console.print(
            Text(
                "For the limits and examples of one cleanup "
                f"({alternatives(subjects)}), run:",
                style=palette().muted,
            )
        )
        print_command(console, ["scorch", "providers", report.name, "SUBJECT"])


def _sign_in_panel(report: ProviderReference) -> Panel:
    colours = palette()
    rows = []
    for method in report.sign_in:
        name = Text(method.name, style=colours.label)
        if method.default:
            name.append(" (default)", style=colours.muted)
        rows.append((name, Text(method.summary, style=colours.body)))
    return help_panel(label_grid(rows), f"{report.display_name} sign-in methods")


def _cleanups_panel(cleanups: Sequence[CleanupEntry], display_name: str) -> Panel:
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
    return help_panel(label_grid(rows, spaced=False), f"{display_name} cleanups")


def _forms_panel(syntax: SelectorSyntax, display_name: str) -> Panel:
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
    return help_panel(label_grid(forms), f"{display_name} channel selectors")


def _limits_panel(limits: Sequence[PlatformLimit], *, tagged: bool) -> Panel:
    """The limits; ``tagged`` names the cleanups a limit concerns, when not
    every one."""
    colours = palette()
    rows = []
    for limit in limits:
        text = Text(limit.text, style=colours.body)
        if tagged and limit.subjects is not None:
            concerned = [name for name in _SUBJECTS.values if name in limit.subjects]
            text.append(f" ({', '.join(concerned)})", style=colours.muted)
        # A bullet in a column of its own, so wrapped lines hang under the text.
        rows.append((Text("•"), text))
    return help_panel(label_grid(rows, spaced=False), "Limits", style=colours.warning)
