import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from typer.core import TyperCommand, TyperGroup

from scorch.cli._click import Context
from scorch.cli.config import (
    ConfigError,
    WorkspaceSelection,
    config_file,
    load_config,
    select_workspace,
)
from scorch.cli.theme import Palette, ThemeMode, drawing_in, palette, palette_for
from scorch.models import Record
from scorch.providers.values import Timeout

type OutputMode = Literal["auto", "table", "json"]
type OutputFormat = Literal["table", "json"]


def _palette(mode: ThemeMode | None) -> Palette:
    """The palette of ``mode``, ``auto`` when none was chosen."""
    return palette_for(mode or "auto", colorfgbg=os.environ.get("COLORFGBG"))


class CliOptions(Record):
    """The root options of one invocation, as resolved before any command runs.

    ``provider`` and ``workspace`` are looked up as typed; a command validates
    them as names only when it creates a workspace.
    """

    config_dir: Path
    provider: str | None = None
    workspace: str | None = None
    timeout: Timeout | None = None
    output_format: OutputFormat = "table"
    # --theme or SCORCH_THEME; None when neither was given.
    theme: ThemeMode | None = None

    def request_timeout(self, selection: WorkspaceSelection) -> float:
        """This run's request timeout: the root --timeout, else the saved one."""
        return selection.request_timeout if self.timeout is None else self.timeout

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
        """The workspace config.yaml saves for this run's --provider and
        --workspace."""
        return select_workspace(
            load_config(config_file(self.config_dir)), self.provider, self.workspace
        )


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


class ScorchCommand(TyperCommand):
    """Every Scorch command: it runs drawn in the palette its invocation chose."""

    def invoke(self, ctx: Context) -> Any:
        return _drawn(ctx, super().invoke)


class ScorchGroup(TyperGroup):
    """A Scorch command with subcommands, such as ``config``: it runs drawn in
    the palette its invocation chose, as each subcommand does."""

    def invoke(self, ctx: Context) -> Any:
        return _drawn(ctx, super().invoke)
