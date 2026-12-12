import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import typer
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

from scorch.application.config import (
    ConfigError,
    ThemeMode,
    WorkspaceSelection,
    config_file,
    load_config,
    saved_workspace,
)
from scorch.cli._click import Command, Context, Parameter, UsageError
from scorch.cli.theme import Palette, drawing_in, palette, palette_for
from scorch.models import Record
from scorch.providers.values import Timeout

type OutputMode = Literal["auto", "table", "json"]
type OutputFormat = Literal["table", "json"]


def _palette(mode: ThemeMode | None) -> Palette:
    """The palette of ``mode``, ``auto`` when none was chosen."""
    return palette_for(mode or "auto", colorfgbg=os.environ.get("COLORFGBG"))


class CliOptions(Record):
    """The root options of one invocation, as resolved before any command runs.

    ``workspace`` is looked up as typed; ``auth`` validates it as a name only
    when it creates a workspace.
    """

    config_dir: Path
    workspace: str | None = None
    timeout: Timeout | None = None
    output_format: OutputFormat = "table"
    # --theme or SCORCH_THEME; None when neither was given.
    theme: ThemeMode | None = None
    # Whether a long plan may be shown in the pager; --no-pager turns it off.
    paging: bool = True

    def request_timeout(self) -> float:
        """Seconds to wait for one request: the root --timeout, else
        config.yaml's ``timeout``, else the default."""
        if self.timeout is not None:
            return self.timeout
        return load_config(
            config_file(self.config_dir), missing_ok=True
        ).request_timeout

    def given_palette(self) -> Palette:
        """The palette --theme or SCORCH_THEME chooses, else ``auto``'s, without
        reading any file: the one help is drawn in."""
        return _palette(self.theme)

    def command_palette(self) -> Palette:
        """The palette a command is drawn in: --theme or SCORCH_THEME, else
        config.yaml's ``theme``, else ``auto``'s."""
        mode = self.theme
        if mode is None:
            try:
                mode = load_config(config_file(self.config_dir), missing_ok=True).theme
            except ConfigError:
                # The command reports a configuration it cannot read itself;
                # until then it is drawn as if none were saved.
                mode = None
        return _palette(mode)

    def saved_workspace(self) -> WorkspaceSelection:
        """The workspace config.yaml saves for this run's --workspace."""
        return saved_workspace(self.config_dir, self.workspace)


class UnknownCommandError(UsageError):
    """The command named is not one of Scorch's."""


def refuse_unknown(group: TyperGroup, ctx: Context, name: str) -> None:
    """Refuse ``name`` when it is neither one of ``group``'s commands nor an
    option, which Click reports itself, so the refusal says which it was."""
    if group.get_command(ctx, name) is None and not name.startswith("-"):
        raise UnknownCommandError("Unknown command.", ctx)


def help_without_arguments(group: TyperGroup, ctx: Context, args: list[str]) -> None:
    """Show ``group``'s help and exit 0, as ``--help`` does, when it is given no
    arguments and needs some.

    Click would show the help as a usage error, with exit status 2; asking a
    command what it does is not an error.
    """
    if not args and group.no_args_is_help and not ctx.resilient_parsing:
        typer.echo(ctx.get_help(), color=ctx.color)
        raise typer.Exit


def _drawn(ctx: Context, invoke: Callable[[Context], Any]) -> Any:
    """``invoke`` drawn in the palette the invocation chose.

    The root callback draws in the palette --theme or SCORCH_THEME gives, so
    help uses it too; config.yaml's ``theme`` applies once the command itself
    runs, so --help never reads the configuration.
    """
    invocation = ctx.find_object(CliOptions)
    # Without root options, as a command invoked on its own, the palette
    # stays as it is.
    chosen = palette() if invocation is None else invocation.command_palette()
    with drawing_in(chosen):
        return invoke(ctx)


class _UntypedArgument(TyperArgument):
    """An argument shown in help without a type: Typer labels one with its
    annotation, such as ``<list[str]>``, which says less than its name,
    such as ``REFERENCE``."""

    def display_type_rich(self, ctx: Context) -> str | None:
        return None


def untyped(params: list[Parameter]) -> list[Parameter]:
    """``params``, each flag and argument shown in help without a type:
    Typer labels a flag ``<bool>`` and an argument by its annotation, which
    say nothing the flag's or argument's name does not."""
    for param in params:
        if isinstance(param, TyperOption) and param.is_flag and param.metavar is None:
            param.metavar = ""
        elif isinstance(param, TyperArgument):
            # Only the help's type column differs; the argument keeps its state.
            param.__class__ = _UntypedArgument
    return params


class ScorchCommand(TyperCommand):
    """Every Scorch command: it runs drawn in the palette its invocation chose."""

    def get_params(self, ctx: Context) -> list[Parameter]:
        return untyped(super().get_params(ctx))

    def invoke(self, ctx: Context) -> Any:
        return _drawn(ctx, super().invoke)


class ScorchGroup(TyperGroup):
    """A Scorch command with subcommands, such as ``config``: it runs drawn in
    the palette its invocation chose, as each subcommand does."""

    def get_params(self, ctx: Context) -> list[Parameter]:
        return untyped(super().get_params(ctx))

    def parse_args(self, ctx: Context, args: list[str]) -> list[str]:
        help_without_arguments(self, ctx, args)
        return super().parse_args(ctx, args)

    def resolve_command(
        self, ctx: Context, args: list[str]
    ) -> tuple[str | None, Command | None, list[str]]:
        refuse_unknown(self, ctx, args[0])
        return super().resolve_command(ctx, args)

    def invoke(self, ctx: Context) -> Any:
        return _drawn(ctx, super().invoke)
