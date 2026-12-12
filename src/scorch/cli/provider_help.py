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
from scorch.cli.invocation import ScorchCommand, ScorchGroup
from scorch.cli.render.widgets import examples_panel, print_command
from scorch.cli.reports import UsageExample
from scorch.cli.theme import palette
from scorch.providers.models import ProviderName
from scorch.providers.registry import provider_names, registration_of
from scorch.values import prose_list


def render_selector_hint(provider: ProviderName) -> None:
    """Offer syntax help before interactive channel entry, keeping stdout quiet."""
    registration = registration_of(provider)
    details = registration.selector_help
    if details is None:
        return
    # The provider's own words for its literals, such as Zulip's dm: forms.
    hint = f"{registration.display_name} selectors: {details.literals}"
    offered = (("name patterns", details.patterns), ("sets", details.sets))
    others = [form for form, described in offered if described]
    if others:
        hint += f" Also {prose_list(others, conjunction='and')}."
    consoles.error_console.print(
        Text(
            f"{hint} For the syntax: scorch providers {provider}",
            style=palette().muted,
        )
    )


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


def _point_to_providers(console: Console, fact: str) -> None:
    """Say that ``fact`` differs by provider, name the installed ones, and
    give the command that shows one's."""
    console.print(
        Text(
            f"{fact}: {prose_list(provider_names(), conjunction='or')}. For one, run:",
            style=palette().muted,
        )
    )
    print_command(console, ["scorch", "providers", "NAME"])


# What the help of a command that takes channels, or signs in, points to.
_SELECTOR_FACT = "Selectors, limits, and examples differ by provider"
_SIGN_IN_FACT = "Sign-in methods differ by provider"


class SelectorHelpCommand(ScorchCommand):
    """A command that takes channels, whose help ends with where the
    provider's channel syntax is."""

    def format_help(self, ctx: Context, formatter: HelpFormatter) -> None:
        super().format_help(ctx, formatter)
        _append_rendered(formatter, partial(_point_to_providers, fact=_SELECTOR_FACT))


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
            _point_to_providers(console, _SELECTOR_FACT)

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
