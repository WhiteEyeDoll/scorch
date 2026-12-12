from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated

import typer
from rich.text import Text

from scorch.application.config import (
    LIST_ENTRIES,
    ConfigError,
    ConfigKey,
    ListName,
    SharedKey,
    config_file,
    default_config_dir,
    load_config,
    matching_workspaces,
    select_workspace,
)
from scorch.application.credentials import credential_location, store_of
from scorch.application.errors import add_inclusions
from scorch.application.workspaces import (
    ListEdit,
    SavedWorkspace,
    WorkspaceEdits,
    edit_workspace,
    save_shared,
)
from scorch.cli import console as consoles
from scorch.cli._click import ParameterSource
from scorch.cli.codes import CliError
from scorch.cli.commands.options import REFERENCE
from scorch.cli.commands.setup import report_setup
from scorch.cli.console import escape_controls, interactive, read_answer
from scorch.cli.failures import Activity, guarded, report_error
from scorch.cli.invocation import CliOptions, ScorchCommand
from scorch.cli.output import emit
from scorch.cli.parsers import (
    CREDENTIAL_STORES,
    OptionChoice,
    OptionError,
    option_references,
    parse_timeout,
)
from scorch.cli.provider_help import (
    SelectorHelpCommand,
    SelectorHelpGroup,
    render_selector_hint,
)
from scorch.cli.reports import (
    SettingReport,
    SetupOutcome,
    UsageExample,
    WorkspaceList,
    workspace_entry,
)
from scorch.cli.theme import palette
from scorch.providers.values import DEFAULT_TIMEOUT

# What removes a list's saved entries: a change may not leave a workspace
# that has inclusions without any, so they are replaced instead of cleared.
_REMOVED_WITH: Mapping[ListName, str] = MappingProxyType(
    {
        "include": "'config remove include', or 'config set include' to replace them",
        "exclude": "'config remove exclude' or 'config clear exclude'",
    }
)


def _checked(values: Sequence[str], *, list_name: ListName) -> tuple[str, ...]:
    return option_references(
        values,
        flag=list_name,
        advice=(
            f"To remove saved {LIST_ENTRIES[list_name]}, use "
            f"{_REMOVED_WITH[list_name]}."
        ),
    )


def _prompted(saved: Sequence[str], *, list_name: ListName) -> ListEdit:
    """What a bare config's prompt adds to one saved list."""
    if saved:
        consoles.error_console.print(
            Text(
                f"Saved {LIST_ENTRIES[list_name]}: {escape_controls(', '.join(saved))} "
                f"(kept; to remove them, use {_REMOVED_WITH[list_name]})",
                style=palette().muted,
            )
        )
    # One reference per answer: a provider's reference may hold any
    # separator, such as a comma, so none is split.
    label = (
        f"{list_name.capitalize()}, adding to the saved list "
        "(one per line, Enter when done)"
    )
    answers: list[str] = []
    while (answer := read_answer(label)).strip():
        answers.append(answer)
    if not answers:
        return ListEdit()
    return ListEdit(add=_checked(answers, list_name=list_name))


def _save(
    invocation: CliOptions, edits: WorkspaceEdits, *, may_prompt: bool
) -> SetupOutcome:
    """Apply the edits, or for a bare config what its prompts add; every
    refusal of the edits comes before the first write."""
    # A workspace starts with its sign-in, which names its provider.
    selection = invocation.saved_workspace()
    if may_prompt:
        if invocation.output_format == "json" or not interactive():
            raise CliError(
                "Configuration cannot ask which channels to add in JSON mode or "
                f"without a terminal; {add_inclusions(selection.workspace)}.",
                code="input_required",
            )
        render_selector_hint(selection.provider)
        edits = WorkspaceEdits(
            include=_prompted(selection.settings.include, list_name="include"),
            exclude=_prompted(selection.settings.exclude, list_name="exclude"),
        )
    # Saved under the directory's lock, after prompting.
    saved = edit_workspace(invocation.config_dir, selection, edits)
    return SetupOutcome(
        status="configured" if saved.changed else "unchanged", workspace=saved
    )


_CONFIG_RUN = Activity(
    label="Configuration", cancelled_message="Cancelled; no configuration was written."
)
# Once config.yaml is saved, a failure can no longer say nothing was.
_CONFIG_SAVED = Activity(
    label="The configuration was saved, but showing it",
    cancelled_message="Cancelled after the configuration was saved.",
)

# The settings config names: the lists add, remove, and clear change, every
# key get and set take, and the shared ones, which unset removes.
LIST_KEYS = OptionChoice[ListName](ListName)
CONFIG_KEYS = OptionChoice[ConfigKey](ConfigKey)
SHARED_KEYS = OptionChoice[SharedKey](SharedKey)
# Named in help, not in the usage line, which would wrap inside a key.
_SETTING_HELP = f"The setting: {CONFIG_KEYS.listed}."


def _shared(ctx: typer.Context, invocation: CliOptions, key: str) -> None:
    """Refuse a workspace named on the command line for a setting every
    workspace shares, so it never reads as one workspace's. A workspace
    chosen in the environment is left out of it."""
    source = ctx.find_root().get_parameter_source("workspace")
    if source is ParameterSource.COMMANDLINE:
        report_error(
            invocation.output_format,
            "usage_error",
            f"{key} is shared by every workspace; leave out --workspace.",
        )


def _shown(invocation: CliOptions) -> SetupOutcome:
    """An existing workspace's saved settings; read-only and offline."""
    selection = invocation.saved_workspace()
    return SetupOutcome(
        status="shown",
        workspace=SavedWorkspace(
            selection=selection,
            credential_store=store_of(invocation.config_dir, selection),
        ),
    )


def _listed(invocation: CliOptions) -> WorkspaceList:
    """The saved workspaces, or the one --workspace names; read-only and
    offline. Without config.yaml there are none."""
    saved = load_config(config_file(invocation.config_dir), missing_ok=True)
    return WorkspaceList(
        directory=invocation.config_dir.absolute(),
        workspaces=tuple(
            workspace_entry(
                selection,
                location=credential_location(invocation.config_dir, selection),
                default=selection.workspace == saved.default,
            )
            for selection in matching_workspaces(saved, invocation.workspace)
        ),
    )


def _setting(invocation: CliOptions, key: ConfigKey) -> SettingReport:
    """One setting's value; read-only and offline. The timeout and the
    default workspace are every workspace's, so they need none selected."""
    if key in ("timeout", "default"):
        saved = load_config(config_file(invocation.config_dir), missing_ok=True)
        if key == "default":
            return SettingReport(key=key, value=saved.default)
        if saved.timeout is None:
            return SettingReport(key=key, value=DEFAULT_TIMEOUT, default=True)
        return SettingReport(key=key, value=saved.timeout)
    selection = invocation.saved_workspace()
    if key == "credential-store":
        return SettingReport(key=key, value=store_of(invocation.config_dir, selection))
    return SettingReport(key=key, value=selection.settings.of(key))


def _change(
    invocation: CliOptions,
    edits: Callable[[], WorkspaceEdits],
    *,
    may_prompt: bool = False,
    with_credentials: bool = False,
) -> None:
    """Save the workspace edits ``edits`` builds, or what a bare config's
    prompts add when ``may_prompt``, and show the workspace, with where its
    credentials are when ``with_credentials``."""
    # Built inside the guard: a malformed reference is refused there.
    outcome = guarded(
        invocation,
        _CONFIG_RUN,
        lambda: _save(invocation, edits(), may_prompt=may_prompt),
    )
    report_setup(
        invocation, outcome, activity=_CONFIG_SAVED, with_credentials=with_credentials
    )


def _shared_saved(
    invocation: CliOptions, key: SharedKey, value: float | str | None
) -> None:
    """Save or remove a setting every workspace shares, then print it."""
    guarded(
        invocation,
        _CONFIG_RUN,
        lambda: save_shared(invocation.config_dir, key, value),
    )
    guarded(
        invocation,
        _CONFIG_SAVED,
        lambda: emit(_setting(invocation, key), invocation.output_format),
    )


def _complete_keys(keys: Sequence[str]) -> Callable[[str], list[str]]:
    def complete(incomplete: str) -> list[str]:
        return [key for key in keys if key.startswith(incomplete)]

    return complete


def _complete_saved(ctx: typer.Context, incomplete: str) -> list[str]:
    """The saved entries of the list being edited, for shell completion: read
    from config.yaml, never from a service, and none when it cannot be read."""
    root = ctx.find_root().params
    key = LIST_KEYS.find(ctx.params.get("key"))
    if key is None:
        return []
    try:
        config = load_config(
            config_file(root.get("config_dir") or default_config_dir()),
            missing_ok=True,
        )
        selection = select_workspace(config, root.get("workspace"))
    except ConfigError:
        return []
    saved = selection.settings.of(key)
    return [entry for entry in saved if entry.startswith(incomplete)]


_ListKey = Annotated[
    ListName,
    typer.Argument(
        parser=LIST_KEYS.parse,
        metavar=LIST_KEYS.metavar,
        autocompletion=_complete_keys(LIST_KEYS.values),
        show_default=False,
        help="The saved list.",
    ),
]
_References = Annotated[
    list[str],
    typer.Argument(metavar=REFERENCE, help="What to add."),
]


class _ConfigHelp(SelectorHelpGroup):
    """``config``, whose help shows how its commands are used."""

    usage = (
        UsageExample(
            description="Choose the channels to clean up.",
            command=("config", "add", "include", "general", "random"),
        ),
        UsageExample(
            description="Keep a channel out of every cleanup.",
            command=("config", "add", "exclude", "announcements"),
        ),
        UsageExample(description="Show what is saved.", command=("config", "show")),
        UsageExample(
            description="Wait up to a minute for each request.",
            command=("config", "set", "timeout", "60"),
        ),
    )


config_app = typer.Typer(
    cls=_ConfigHelp,
    invoke_without_command=True,
    no_args_is_help=False,
    add_completion=False,
    short_help="Show and change the saved settings.",
    help=(
        "Show and change the saved settings. Without a subcommand, asks which "
        "channels to add."
    ),
)


@config_app.callback()
def config(ctx: typer.Context) -> None:
    """Save a workspace's own settings, or a setting every workspace shares."""
    if ctx.invoked_subcommand is not None:
        return
    _change(ctx.obj, WorkspaceEdits, may_prompt=True)


@config_app.command("list", cls=ScorchCommand)
def list_workspaces(ctx: typer.Context) -> None:
    """List the saved workspaces."""
    invocation: CliOptions = ctx.obj
    guarded(
        invocation,
        _CONFIG_RUN,
        lambda: emit(_listed(invocation), invocation.output_format),
    )


@config_app.command("show", cls=ScorchCommand)
def show(ctx: typer.Context) -> None:
    """Show a workspace's settings."""
    invocation: CliOptions = ctx.obj
    shown = guarded(invocation, _CONFIG_RUN, lambda: _shown(invocation))
    report_setup(invocation, shown, activity=_CONFIG_RUN)


@config_app.command("get", cls=ScorchCommand)
def get(
    ctx: typer.Context,
    key: Annotated[
        ConfigKey,
        typer.Argument(
            parser=CONFIG_KEYS.parse,
            metavar="KEY",
            autocompletion=_complete_keys(CONFIG_KEYS.values),
            show_default=False,
            help=_SETTING_HELP,
        ),
    ],
) -> None:
    """Print one setting."""
    invocation: CliOptions = ctx.obj
    if SHARED_KEYS.find(key) is not None:
        _shared(ctx, invocation, key)
    guarded(
        invocation,
        _CONFIG_RUN,
        lambda: emit(_setting(invocation, key), invocation.output_format),
    )


@config_app.command("add", cls=SelectorHelpCommand)
def add(ctx: typer.Context, key: _ListKey, values: _References) -> None:
    """Add to a saved list."""
    invocation: CliOptions = ctx.obj
    _change(
        invocation,
        lambda: WorkspaceEdits.of_list(
            key, ListEdit(add=_checked(values, list_name=key))
        ),
    )


@config_app.command("remove", cls=SelectorHelpCommand)
def remove(
    ctx: typer.Context,
    key: _ListKey,
    values: Annotated[
        list[str],
        typer.Argument(
            metavar=REFERENCE,
            help="What to remove, exactly as saved.",
            autocompletion=_complete_saved,
        ),
    ],
) -> None:
    """Remove from a saved list."""
    invocation: CliOptions = ctx.obj
    _change(
        invocation,
        lambda: WorkspaceEdits.of_list(
            key, ListEdit(remove=_checked(values, list_name=key))
        ),
    )


@config_app.command("clear", cls=ScorchCommand)
def clear(ctx: typer.Context, key: _ListKey) -> None:
    """Empty a saved list."""
    invocation: CliOptions = ctx.obj
    _change(invocation, lambda: WorkspaceEdits.of_list(key, ListEdit(clear=True)))


@config_app.command("set", cls=SelectorHelpCommand)
def set_value(
    ctx: typer.Context,
    key: Annotated[
        ConfigKey,
        typer.Argument(
            parser=CONFIG_KEYS.parse,
            metavar="KEY",
            autocompletion=_complete_keys(CONFIG_KEYS.values),
            show_default=False,
            help=_SETTING_HELP,
        ),
    ],
    values: Annotated[
        list[str],
        typer.Argument(
            metavar="VALUE",
            help="The new value; for a list, its entries.",
        ),
    ],
) -> None:
    """Replace a setting."""
    invocation: CliOptions = ctx.obj
    if key in ("include", "exclude"):
        list_key: ListName = "include" if key == "include" else "exclude"
        _change(
            invocation,
            lambda: WorkspaceEdits.of_list(
                list_key, ListEdit(clear=True, add=_checked(values, list_name=list_key))
            ),
        )
        return
    if len(values) != 1:
        report_error(invocation.output_format, "usage_error", f"{key} takes one value.")
    shared = SHARED_KEYS.find(key)
    if shared is not None:
        _shared(ctx, invocation, key)
        value = (
            _parsed(invocation, values[0], parse=parse_timeout, key=key)
            if shared == "timeout"
            else values[0]
        )
        _shared_saved(invocation, shared, value)
        return
    store = _parsed(invocation, values[0], parse=CREDENTIAL_STORES.parse, key=key)
    _change(
        invocation,
        lambda: WorkspaceEdits(credential_store=store),
        with_credentials=True,
    )


def _parsed[Value](
    invocation: CliOptions, value: str, *, parse: Callable[[str], Value], key: str
) -> Value:
    """``value`` parsed for ``key``, or the usage error a bad option gets."""
    try:
        return parse(value)
    except OptionError as error:
        report_error(invocation.output_format, "usage_error", f"{key} {error.message}")


@config_app.command("unset", cls=ScorchCommand)
def unset(
    ctx: typer.Context,
    key: Annotated[
        SharedKey,
        typer.Argument(
            parser=SHARED_KEYS.parse,
            metavar=SHARED_KEYS.metavar,
            autocompletion=_complete_keys(SHARED_KEYS.values),
            show_default=False,
            help="The setting to remove.",
        ),
    ],
) -> None:
    """Remove a saved setting."""
    invocation: CliOptions = ctx.obj
    _shared(ctx, invocation, key)
    _shared_saved(invocation, key, None)
