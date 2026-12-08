"""Offline rendering of provider-owned channel selector help."""

import shlex

from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli._click import Context, HelpFormatter
from scorch.cli.invocation import CliOptions, ScorchCommand, ScorchGroup
from scorch.cli.subjects import subject_named
from scorch.cli.theme import palette
from scorch.models import Record
from scorch.providers.models import ProviderName, SubjectName
from scorch.providers.registry import provider_names, registration_of
from scorch.providers.selector_help import SelectorExample, SelectorHelp
from scorch.values import Choice

# The commands whose preview an example can show; config's help shows a
# preview of messages, the command its channels are usually set up for.
# Each cleanup command is named after its subject.
_SUBJECTS = Choice[SubjectName](SubjectName)

# The same for every provider, so the CLI states it rather than each
# provider's help: the engine subtracts exclusions, and the CLI keeps saved
# ones (safety contracts 2 and 3).
_EXCLUSIONS = (
    "Exclusions use the same forms and always win: an excluded channel stays out "
    "even if a selector names it. Saved exclusions remain when you pass --include; "
    "--exclude only adds more."
)


def _example_command(
    provider: ProviderName, subject: SubjectName, example: SelectorExample
) -> str:
    # Values stay attached to their option, even if a provider's opaque ID starts
    # with '--'. Examples can describe selectors, never enable an execution mode.
    arguments = [
        *("scorch", "--provider", provider, "--workspace", "work"),
        *(subject, subject_named(subject).change),
    ]
    command = shlex.join(arguments)
    for option, references in (
        ("--include", example.include),
        ("--exclude", example.exclude),
    ):
        for reference in references:
            command += f" {option}={shlex.quote(reference)}"
    # Every run names its dates; an example shows the cautious choice, and
    # only previews.
    return f"{command} --older-than 30d --preview"


def render_selector_help(
    provider: ProviderName,
    details: SelectorHelp,
    *,
    console: Console,
    subject: SubjectName = "messages",
) -> None:
    """Render static guidance without resolving channels or checking credentials.

    Example commands preview ``subject``.
    """
    targets = Table.grid(padding=(0, 2), expand=True)
    targets.add_column(style=palette().label, no_wrap=True)
    targets.add_column(ratio=1)
    targets.add_row("Literals", Text(details.literals, style=palette().body))
    if details.patterns is not None:
        targets.add_row("Patterns", Text(details.patterns, style=palette().body))
    if details.sets:
        sets = Text("\n").join(
            Text.assemble(
                (entry.selector, palette().emphasis),
                (f" — {entry.description}", palette().body),
            )
            for entry in details.sets
        )
        targets.add_row("Sets", sets)
    targets.add_row("Exclusions", Text(_EXCLUSIONS, style=palette().body))
    console.print(
        Panel(
            targets,
            title=Text(
                f"{details.display_name} channel selectors", style=palette().header
            ),
            title_align="left",
            border_style=palette().border,
        )
    )
    if details.platform_limits:
        console.print(
            Panel(
                Group(
                    *(
                        Text(f"• {note}", style=palette().body)
                        for note in details.platform_limits
                    )
                ),
                title=Text("Limits", style=palette().warning),
                title_align="left",
                border_style=palette().border,
            )
        )
    if details.examples:
        examples = Table.grid(expand=True)
        examples.add_column(ratio=1)
        for index, example in enumerate(details.examples):
            if index:
                examples.add_row(Text(""))
            examples.add_row(Text(example.description, style=palette().label))
            examples.add_row(
                Text(_example_command(provider, subject, example), style=palette().body)
            )
        examples.add_row(
            Text("Replace work with your workspace alias.", style=palette().muted)
        )
        console.print(
            Panel(
                examples,
                title=Text("Preview examples", style=palette().header),
                title_align="left",
                border_style=palette().border,
            )
        )
    console.print(
        Text(
            "This help describes the syntax only; your credentials and permissions "
            "were not checked.",
            style=palette().muted,
        )
    )


def render_selector_hint(provider: ProviderName) -> None:
    """Offer syntax help before interactive channel entry, keeping stdout quiet."""
    details = registration_of(provider).selector_help
    if details is None:
        return
    forms = ["channel names and IDs"]
    if details.patterns is not None:
        forms.append("name patterns")
    if details.sets:
        forms.append("sets")
    consoles.error_console.print(
        Text(
            f"{details.display_name} channel selectors accept {', '.join(forms)}. "
            f"For syntax and limits: scorch --provider {provider} config --help",
            style=palette().muted,
        )
    )


class _SelectorHelp(Record):
    """What a command's help ends with: the provider's channel syntax, read
    before any help is written so an unknown provider is refused first."""

    provider: ProviderName | None
    details: SelectorHelp | None


def _selector_help(ctx: Context) -> _SelectorHelp:
    invocation = ctx.find_object(CliOptions)
    provider = None if invocation is None else invocation.provider
    # An unknown provider is refused before any help is written.
    details = None if provider is None else registration_of(provider).selector_help
    return _SelectorHelp(provider=provider, details=details)


def _append_selector_help(
    ctx: Context, formatter: HelpFormatter, help_: _SelectorHelp
) -> None:
    """Append selector help to a command's help, using Click's help hook, not
    command execution."""
    provider, details = help_.provider, help_.details
    # Typer can render Rich help directly or use Click's formatter. Appending
    # captured output to the formatter preserves ordering for either mode.
    # The command as typed after the program's name, such as "config add".
    command = ctx.command_path.split()[1:]
    subject = _SUBJECTS.find(command[0]) if command else None
    with consoles.console.capture() as captured:
        if details is not None and provider is not None:
            render_selector_help(
                provider,
                details,
                console=consoles.console,
                subject=subject or "messages",
            )
        elif provider is not None:
            consoles.console.print(
                Text(
                    "No selector help is registered for this provider.",
                    style=palette().muted,
                )
            )
        else:
            consoles.console.print(
                Text(_provider_hint(" ".join(command)), style=palette().muted)
            )
    formatter.write_paragraph()
    formatter.write(captured.get())


class ProviderHelpCommand(ScorchCommand):
    """A command whose help ends with the provider's channel syntax."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        selector_help = _selector_help(ctx)
        super().format_help(ctx, formatter)
        _append_selector_help(ctx, formatter, selector_help)


class ProviderHelpGroup(ScorchGroup):
    """A command with subcommands whose help ends with the provider's channel
    syntax, such as ``config``."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        selector_help = _selector_help(ctx)
        super().format_help(ctx, formatter)
        _append_selector_help(ctx, formatter, selector_help)


def _provider_hint(command: str) -> str:
    """How to ask for selector help, naming a registered provider when there is one."""
    hint = "For channel selector syntax, add --provider NAME before the command"
    names = provider_names()
    if not names:
        return f"{hint}."
    return f"{hint} (e.g. scorch --provider {names[0]} {command} --help)."
