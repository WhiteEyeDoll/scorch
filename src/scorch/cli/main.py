import os
import sys
from collections.abc import Generator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from typer.core import TyperArgument, TyperGroup, TyperOption

from scorch.application.config import (
    ThemeMode,
    default_config_dir,
    observe_lock_waits,
    stoppable_waits,
)
from scorch.application.errors import ApplicationError
from scorch.cli._click import (
    BadOptionUsage,
    BadParameter,
    Command,
    MissingParameter,
    NoSuchOption,
    Parameter,
    ParameterSource,
    UsageError,
)
from scorch.cli._click import Context as ClickContext
from scorch.cli.codes import CliError
from scorch.cli.commands.auth import auth_app
from scorch.cli.commands.cleanup.files import files_app
from scorch.cli.commands.cleanup.messages import messages_app
from scorch.cli.commands.cleanup.reactions import reactions_app
from scorch.cli.commands.config import config_app
from scorch.cli.commands.pin import pin
from scorch.cli.commands.providers import providers
from scorch.cli.console import (
    announce_lock_wait,
    interactive,
    interruptible,
    quiet_error_console,
    replacing_unencodable,
    terminations_as_interrupts,
    unwritable_output_discarded,
    without_colour,
)
from scorch.cli.debug import to_error_console, to_file, tracing
from scorch.cli.failures import coded_failure, report_error, report_failure
from scorch.cli.invocation import (
    CliOptions,
    OutputFormat,
    OutputMode,
    ScorchCommand,
    UnknownCommandError,
    help_without_arguments,
    refuse_unknown,
    untyped,
)
from scorch.cli.parsers import (
    OUTPUT_MODES,
    THEME_MODES,
    OptionError,
    parse_config_dir,
    parse_timeout,
)
from scorch.cli.release import describe
from scorch.cli.subjects import FILES, MESSAGES, REACTIONS
from scorch.cli.theme import drawing_in
from scorch.errors import RefusedInputError
from scorch.values import prose_list


class MissingCommandError(UsageError):
    """Root options were given, but no command."""


def resolve_output_format(mode: OutputMode) -> OutputFormat:
    if mode == "auto":
        return "table" if interactive() and sys.stdout.isatty() else "json"
    return mode


# Typer's tab-completion options: set up once, they would take a quarter of
# --help at 80 columns. They still work, and docs/cli.md lists them.
_COMPLETION = frozenset({"install_completion", "show_completion"})
# The order --help lists the commands in: what the providers offer, setup in
# the order a new workspace needs it, then the three cleanup commands. Typer
# would list a plain command, such as pin, before every command with
# subcommands.
_HELP_ORDER = (
    "providers",
    "auth",
    "config",
    "pin",
    "messages",
    "files",
    "reactions",
)


class RootGroup(TyperGroup):
    """Sanitize parse failures in either mode, even before the root callback runs.

    Click parses the root options only after the whole command line parsed,
    so a parse error would come before any option is known. The output format
    and colour flags are therefore read from the arguments first, by the flags
    the root parameters declare, to report even that error in the right mode.
    """

    def main(self, *args: Any, **kwargs: Any) -> Any:
        for parameter in self.params:
            if parameter.name in _COMPLETION and isinstance(parameter, TyperOption):
                parameter.hidden = True
        with (
            unwritable_output_discarded(),
            replacing_unencodable(),
            terminations_as_interrupts(),
        ):
            return super().main(*args, **kwargs)

    def list_commands(self, ctx: ClickContext) -> list[str]:
        return sorted(super().list_commands(ctx), key=_HELP_ORDER.index)

    def get_params(self, ctx: ClickContext) -> list[Parameter]:
        return untyped(super().get_params(ctx))

    def _root_options(self, ctx: ClickContext) -> dict[str, tuple[TyperOption, bool]]:
        """Each root flag spelling, with its option and whether it switches it on.

        Secondary spellings (--colour/--color) switch a flag off.
        """
        options: dict[str, tuple[TyperOption, bool]] = {}
        for parameter in self.get_params(ctx):
            if isinstance(parameter, TyperOption):
                options.update(dict.fromkeys(parameter.opts, (parameter, True)))
                options.update(
                    dict.fromkeys(parameter.secondary_opts, (parameter, False))
                )
        return options

    @staticmethod
    def _mode_from_env(
        ctx: ClickContext, root_options: Mapping[str, tuple[TyperOption, bool]]
    ) -> OutputMode:
        for parameter, _enabled in root_options.values():
            if parameter.name == "output_format":
                return OUTPUT_MODES.find(parameter.resolve_envvar_value(ctx)) or "auto"
        return "auto"

    def parse_args(self, ctx: ClickContext, args: list[str]) -> list[str]:
        root_options = self._root_options(ctx)
        # SCORCH_OUTPUT_FORMAT sets the mode unless a flag below overrides it.
        mode = self._mode_from_env(ctx, root_options)
        no_colour = False
        index = 0
        while index < len(args):
            flag, separator, value = args[index].partition("=")
            entry = root_options.get(flag)
            if entry is None:
                if flag == "--" or self.get_command(ctx, args[index]) is not None:
                    break
                index += 1
                continue
            parameter, enabled = entry
            index += 1
            if not parameter.is_flag and not separator:
                value = args[index] if index < len(args) else ""
                index += 1
            if parameter.name == "output_format":
                mode = OUTPUT_MODES.find(value) or "auto"
            elif parameter.name == "no_colour":
                no_colour = enabled
        ctx.meta["output_format"] = resolve_output_format(mode)
        ctx.meta["no_colour"] = no_colour
        # The command line as typed after the program's name, for a preview
        # to name the command that makes its change.
        ctx.meta["arguments"] = tuple(args)
        with without_colour(disabled=no_colour):
            # The help screen is human-readable even in JSON mode.
            help_without_arguments(self, ctx, args)
            try:
                remaining = super().parse_args(ctx, args)
            except UsageError as error:
                self._report_usage_error(ctx, error)
            except (CliError, ApplicationError) as error:
                # An option's default that cannot be resolved, such as the
                # configuration directory without a home directory.
                report_failure(_output_format_of(ctx), coded_failure(error))
        return remaining

    def _refuse_empty_variables(self, ctx: ClickContext, args: Sequence[str]) -> None:
        """Refuse a Scorch variable that is set but empty when the root or
        the command ``args`` invoke takes its option.

        Click reads an empty variable as unset, so ``SCORCH_OLDER_THAN=`` from
        an unset shell variable would quietly run without a date limit. A
        command without the option ignores the variable, as it ignores one
        with a value. Root help and --version answer before this check.
        """
        for command in _invoked(self, ctx, args):
            for parameter in command.params:
                name = parameter.envvar
                if (
                    isinstance(parameter, TyperOption)
                    and isinstance(name, str)
                    and os.environ.get(name) == ""
                ):
                    error = OptionError(
                        f"is empty in {name}; unset the variable or give a value."
                    )
                    error.param = parameter
                    raise error

    def resolve_command(
        self, ctx: ClickContext, args: list[str]
    ) -> tuple[str | None, Command | None, list[str]]:
        refuse_unknown(self, ctx, args[0])
        # Before the root callback runs: the command and its arguments, which
        # parsing the root options left, are known only now.
        self._refuse_empty_variables(ctx, args)
        return super().resolve_command(ctx, args)

    def invoke(self, ctx: ClickContext) -> Any:
        with (
            without_colour(disabled=ctx.meta.get("no_colour", False)),
            quiet_error_console(enabled=ctx.meta.get("output_format") == "json"),
            observe_lock_waits(announce_lock_wait),
            stoppable_waits(interruptible),
        ):
            try:
                return super().invoke(ctx)
            except UsageError as error:
                self._report_usage_error(ctx, error)
            except (CliError, ApplicationError, RefusedInputError) as error:
                # The last boundary: a refusal a command did not report itself,
                # such as an unknown provider in help, still ends as a coded
                # error, never a traceback. Both carry only safe messages.
                report_failure(_output_format_of(ctx), coded_failure(error))

    @staticmethod
    def _report_usage_error(ctx: ClickContext, error: UsageError) -> NoReturn:
        # Click's formatted errors can contain raw argument/credential values.
        # Only Scorch's own value-free requirements, completed with the flag the
        # failing parameter declares, may cross this boundary.
        if isinstance(error, OptionError) and error.param and error.param.opts:
            message = f"{_named(error)} {error.requirement}"
        elif isinstance(error, BadParameter) and _variable_of(error) is not None:
            message = f"{_named(error)} is not a valid value. Use --help for usage."
        else:
            message = _structural_message(ctx, error)
        report_error(_output_format_of(ctx), "usage_error", message)


def _invoked(
    group: TyperGroup, ctx: ClickContext, args: Sequence[str]
) -> Generator[Command]:
    """``group`` and each command ``args`` name below it, in order, as far as
    they name one: what Click will invoke. ``args`` follow the root's
    options, and no other group takes any, so the names come first."""
    command: Command = group
    yield command
    for name in args:
        if not isinstance(command, TyperGroup):
            return
        found = command.get_command(ctx, name)
        if found is None:
            return
        command = found
        yield command


def _output_format_of(ctx: ClickContext) -> OutputFormat:
    """The invocation's output format, also when parsing never got that far."""
    if isinstance(ctx.obj, CliOptions):
        return ctx.obj.output_format
    return ctx.meta["output_format"]


def _variable_of(error: BadParameter) -> str | None:
    """The environment variable the refused option's value came from, if any."""
    parameter, failed = error.param, error.ctx
    if parameter is None or failed is None or parameter.name is None:
        return None
    if failed.get_parameter_source(parameter.name) != ParameterSource.ENVIRONMENT:
        return None
    return parameter.envvar if isinstance(parameter.envvar, str) else None


def _named(error: BadParameter) -> str:
    """The refused option by its first flag, and the variable that gave the value
    when one did, as in ``--timeout from SCORCH_TIMEOUT``."""
    flag = error.param.opts[0] if error.param and error.param.opts else "An option"
    variable = _variable_of(error)
    return flag if variable is None else f"{flag} from {variable}"


def _flags(params: Sequence[Parameter]) -> set[str]:
    return {flag for param in params for flag in (*param.opts, *param.secondary_opts)}


def _commands_taking(root: ClickContext, flag: str) -> list[str]:
    """The commands, after the program's name, that take the option
    ``flag``, such as ``messages delete``: names Scorch defines."""
    found: list[str] = []

    def visit(command: Command, path: tuple[str, ...]) -> None:
        if path and flag in _flags(command.params):
            found.append(" ".join(path))
        if isinstance(command, TyperGroup):
            for name in command.list_commands(root):
                subcommand = command.get_command(root, name)
                if subcommand is not None:
                    visit(subcommand, (*path, name))

    visit(root.command, ())
    return found


def _help_of(failed: ClickContext) -> str:
    """The help command of the command that failed, such as ``scorch
    messages delete --help``: names Scorch defines, never a value."""
    return " ".join(["scorch", *failed.command_path.split()[1:], "--help"])


def _subcommand_first(failed: ClickContext, command: str) -> str | None:
    """For a group below the root, such as ``config``, that a subcommand
    names what to do, listing them; None for any other command. It comes
    first: what an option given to a group was meant to change is most
    likely a subcommand's, as ``config add include`` changes the inclusions."""
    group = failed.command
    if not isinstance(group, TyperGroup) or failed.parent is None:
        return None
    subcommands = prose_list(group.list_commands(failed), conjunction="or")
    return (
        f"{command} names what to do with a subcommand, {subcommands}, and takes "
        "its options after it."
    )


def _where_it_belongs(
    root: ClickContext, failed: ClickContext, flag: str, *, command: str
) -> str | None:
    """Where an option Scorch takes elsewhere belongs; None for one it does
    not take anywhere."""
    if failed is not root and flag in _flags(root.command.get_params(root)):
        return (
            f"{flag} is an option for scorch itself; put it before the command, "
            f"as in: scorch {flag} ... {command}."
        )
    owners = [owner for owner in _commands_taking(root, flag) if owner != command]
    if not owners:
        return None
    here = command if failed is not root else "scorch itself"
    taking = prose_list(owners, conjunction="and")
    return f"{flag} is an option of {taking}, not of {here}."


def _unknown_option(root: ClickContext, failed: ClickContext, flag: str) -> str:
    """What a group's subcommands do, and where an option Scorch does not
    take here belongs, when it is one of Scorch's own; the option is
    repeated only then."""
    # The command as typed after the program's name, such as
    # "messages delete": names Scorch defines, never a value.
    command = " ".join(failed.command_path.split()[1:])
    said = [
        sentence
        for sentence in (
            _subcommand_first(failed, command),
            _where_it_belongs(root, failed, flag, command=command),
        )
        if sentence is not None
    ]
    if not said:
        return "Unknown option. Use --help to list the options."
    return " ".join([*said, f"Use '{_help_of(failed)}' to list the options here."])


def _structural_message(ctx: ClickContext, error: UsageError) -> str:
    """Describe a parse failure by its kind, never by the text that was typed.

    Only names Scorch defines (its flags, arguments, and command names) are
    repeated.
    """
    failed = error.ctx or ctx
    if isinstance(error, NoSuchOption):
        return _unknown_option(ctx.find_root(), failed, error.option_name)
    if isinstance(error, MissingParameter) and isinstance(error.param, TyperArgument):
        name = error.param.metavar or error.param.name
        return f"Missing {name}. Use '{_help_of(failed)}' for usage."
    # Click names no command for an option given without its value, so the
    # option is repeated only when it is one Scorch defines.
    root = ctx.find_root()
    flag = error.option_name if isinstance(error, BadOptionUsage) else None
    if flag is not None and (
        flag in _flags(root.command.get_params(root)) or _commands_taking(root, flag)
    ):
        return f"{flag} needs a value. Use --help for usage."
    if isinstance(error, MissingCommandError):
        return "Missing command. Use --help to list the commands."
    if isinstance(error, UnknownCommandError):
        return "Unknown command. Use --help to list the commands."
    return "Invalid command or options. Use --help for usage."


def _show_version(value: bool) -> None:
    """Answer --version from the installed package metadata and the release name."""
    if value:
        try:
            shown = describe(installed_version("scorch"))
        except PackageNotFoundError:
            # Run from a source tree that was never installed.
            shown = "scorch (version unknown)"
        typer.echo(shown)
        raise typer.Exit()


app = typer.Typer(
    cls=RootGroup,
    no_args_is_help=True,
    # The root callback then runs without a command too, and refuses that.
    invoke_without_command=True,
    # Inherited by every command's context, so -h works everywhere.
    context_settings={"help_option_names": ["-h", "--help"]},
    pretty_exceptions_enable=False,
    help=(
        "Clean up your own messages, files, and reactions: preview the plan, and "
        "change it only once you confirm."
    ),
)


@app.callback()
def main(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    config_dir: Annotated[
        Path,
        typer.Option(
            "--config-dir",
            envvar="SCORCH_CONFIG_DIR",
            parser=parse_config_dir,
            default_factory=default_config_dir,
            metavar="DIR",
            show_default=False,
            help=(
                "Where the settings and credentials are saved (default: "
                "~/.config/scorch, or $XDG_CONFIG_HOME/scorch)."
            ),
        ),
    ],
    workspace: Annotated[
        str | None,
        typer.Option(
            "--workspace",
            "-w",
            envvar="SCORCH_WORKSPACE",
            metavar="ALIAS",
            help="The saved workspace to use, by its alias.",
        ),
    ] = None,
    timeout: Annotated[
        float | None,
        typer.Option(
            envvar="SCORCH_TIMEOUT",
            parser=parse_timeout,
            metavar="SECONDS",
            help="Seconds to wait for each request, for this run only.",
        ),
    ] = None,
    output_format: Annotated[
        OutputMode,
        typer.Option(
            envvar="SCORCH_OUTPUT_FORMAT",
            parser=OUTPUT_MODES.parse,
            metavar=OUTPUT_MODES.metavar,
            help="Output format; auto is table in an interactive terminal, else json.",
        ),
    ] = "auto",
    theme: Annotated[
        ThemeMode | None,
        typer.Option(
            envvar="SCORCH_THEME",
            parser=THEME_MODES.parse,
            metavar=THEME_MODES.metavar,
            help="Colours for a dark or a light background; auto reads COLORFGBG.",
            show_default=False,
        ),
    ] = None,
    # RootGroup scopes this before callbacks so eager help and parse errors honour it.
    no_colour: Annotated[
        bool,
        typer.Option(
            "--no-colour/--colour",
            "--no-color/--color",
            help="Turn colours off; --colour turns detection back on.",
            # The default is detection, which "[default: colour]" misstates.
            show_default=False,
        ),
    ] = False,
    no_pager: Annotated[
        bool,
        typer.Option(
            "--no-pager",
            help="Print a long plan straight through instead of offering the pager.",
        ),
    ] = False,
    debug: Annotated[
        bool,
        typer.Option(
            "--debug",
            envvar="SCORCH_DEBUG",
            help=(
                "Trace requests and unexpected errors on standard error, without "
                "credentials, content, or names."
            ),
        ),
    ] = False,
    debug_file: Annotated[
        Path | None,
        typer.Option(
            "--debug-file",
            envvar="SCORCH_DEBUG_FILE",
            metavar="PATH",
            help="Write the --debug trace to this file instead.",
        ),
    ] = None,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Show the version and exit.",
        ),
    ] = False,
) -> None:
    """Read the root options; the app's help says what Scorch does."""
    ctx.obj = CliOptions(
        config_dir=config_dir,
        workspace=workspace,
        timeout=timeout,
        output_format=resolve_output_format(output_format),
        theme=theme,
        paging=not no_pager,
    )
    if ctx.invoked_subcommand is None:
        raise MissingCommandError("Missing command.", ctx)
    # Help is drawn in this palette; the command reads config.yaml's theme.
    ctx.with_resource(drawing_in(ctx.obj.given_palette()))
    if debug or debug_file is not None:
        ctx.with_resource(_debug_trace(ctx.obj, debug_file))


@contextmanager
def _debug_trace(invocation: CliOptions, path: Path | None) -> Generator[None]:
    """Trace the invocation to ``path``, else to standard error in table mode."""
    with ExitStack() as stack:
        if path is not None:
            try:
                trace = stack.enter_context(to_file(path))
            except OSError:
                report_error(
                    invocation.output_format,
                    "invalid_options",
                    "--debug-file must name a file you can create or overwrite, "
                    "not a symbolic link.",
                )
        elif invocation.output_format == "json":
            report_error(
                invocation.output_format,
                "invalid_options",
                "--debug needs --debug-file in JSON mode, which writes nothing to "
                "standard error.",
            )
        else:
            trace = to_error_console()
        stack.enter_context(tracing(trace))
        yield


app.command("providers", cls=ScorchCommand)(providers)
app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")
app.command("pin", cls=ScorchCommand)(pin)
app.add_typer(messages_app, name=MESSAGES.name)
app.add_typer(files_app, name=FILES.name)
app.add_typer(reactions_app, name=REACTIONS.name)

if __name__ == "__main__":
    app()
