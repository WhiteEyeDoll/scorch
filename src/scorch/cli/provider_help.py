"""Where command help sends a reader for what depends on the provider, and
the usage examples a command's help shows.

A provider's own facts, its channel syntax, sign-in methods, limits, and
examples, live in one place, ``providers NAME``; command help stays the same
for every provider and points there.
"""

from collections.abc import Callable
from functools import partial

from rich.console import Console
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli._click import Context, HelpFormatter
from scorch.cli.invocation import CliOptions, ScorchCommand, ScorchGroup
from scorch.cli.render.providers import examples_panel
from scorch.cli.render.widgets import print_command
from scorch.cli.reports import UsageExample
from scorch.cli.theme import palette
from scorch.providers.models import ProviderName, SubjectName
from scorch.providers.registry import provider_names, registration_of
from scorch.values import Choice, alternatives

# Each cleanup command is named after its subject.
_SUBJECTS = Choice[SubjectName](SubjectName)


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
            f"For the syntax: scorch providers {provider}",
            style=palette().muted,
        )
    )


def selected_provider(ctx: Context) -> ProviderName | None:
    """The --provider given. An unknown one is refused here, so help reads it
    before writing anything."""
    invocation = ctx.find_object(CliOptions)
    provider = None if invocation is None else invocation.provider
    if provider is not None:
        registration_of(provider)
    return provider


def _append_rendered(
    formatter: HelpFormatter, render: Callable[[Console], None]
) -> None:
    """Append Rich output to a command's help, using Click's help hook, not
    command execution."""
    # Typer can render Rich help directly or use Click's formatter. Appending
    # captured output to the formatter preserves ordering for either mode.
    with consoles.console.capture() as captured:
        render(consoles.console)
    formatter.write_paragraph()
    formatter.write(captured.get())


def _point_to_providers(
    console: Console, fact: str, *, subject: SubjectName | None = None
) -> None:
    """Say that ``fact`` differs by provider, name the installed ones, and
    give the command that shows one's, for ``subject`` when given."""
    console.print(
        Text(
            f"{fact}: {alternatives(provider_names())}. For one, run:",
            style=palette().muted,
        )
    )
    print_command(
        console, ["scorch", "providers", "NAME", *([subject] if subject else [])]
    )


def _point_for_command(ctx: Context, console: Console) -> None:
    """A cleanup command's pointer names its subject, whose limits and
    examples the reference adds; any other command's, such as ``config``'s,
    only the syntax."""
    typed = ctx.command_path.split()[1:]
    subject = _SUBJECTS.find(typed[0]) if typed else None
    if subject is None:
        _point_to_providers(console, "Channel selectors differ by provider")
    else:
        _point_to_providers(
            console,
            "Selectors, limits, and examples differ by provider",
            subject=subject,
        )


_SIGN_IN_FACT = "Sign-in methods differ by provider"


class SelectorHelpCommand(ScorchCommand):
    """A command that takes channels, whose help ends with where the
    provider's channel syntax is."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        super().format_help(ctx, formatter)
        _append_rendered(formatter, partial(_point_for_command, ctx))


class SelectorHelpGroup(ScorchGroup):
    """A command with subcommands that take channels, such as ``config``,
    whose help ends with the examples of its ``usage``, if any, then where
    the provider's channel syntax is."""

    usage: tuple[UsageExample, ...] = ()

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        super().format_help(ctx, formatter)

        def render(console: Console) -> None:
            if self.usage:
                console.print(
                    examples_panel(
                        self.usage,
                        note=(
                            "With several workspaces saved, add --workspace ALIAS "
                            "after scorch."
                        ),
                    )
                )
            _point_for_command(ctx, console)

        _append_rendered(formatter, render)


class SignInHelpCommand(ScorchCommand):
    """A command that signs in, such as ``auth login``, whose help ends with
    where the provider's sign-in methods are."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        super().format_help(ctx, formatter)
        _append_rendered(formatter, partial(_point_to_providers, fact=_SIGN_IN_FACT))


class SignInHelpGroup(ScorchGroup):
    """``auth``, whose help ends with where the provider's sign-in methods
    are."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        super().format_help(ctx, formatter)
        _append_rendered(formatter, partial(_point_to_providers, fact=_SIGN_IN_FACT))
