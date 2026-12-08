from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.text import Text

from scorch.application.config import (
    ConfigError,
    CredentialStore,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    default_config_dir,
    directory_lock,
    load_config,
    matching_workspaces,
    save_config,
    select_workspace,
    upsert_workspace,
    workspace_settings,
)
from scorch.application.credentials import (
    KEYCHAIN_SERVICE,
    credential_location,
    load_sign_in,
    save_sign_in,
    store_of,
    unreachable_entry,
)
from scorch.application.errors import SIGN_IN_AGAIN
from scorch.application.pins import LIST_ENTRIES, ListName, drop_unconfigured, load_pins
from scorch.cli import console as consoles
from scorch.cli._click import ParameterSource
from scorch.cli.commands.options import REFERENCE
from scorch.cli.commands.setup import (
    report_setup,
    require_terminal,
)
from scorch.cli.console import escape_controls, read_answer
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
    CodedMessage,
    ConfigKey,
    SettingReport,
    SetupOutcome,
    SharedKey,
    UsageExample,
    WorkspaceList,
    workspace_entry,
)
from scorch.cli.theme import palette
from scorch.models import Record
from scorch.providers.models import ChannelReference
from scorch.providers.values import DEFAULT_TIMEOUT, Timeout


def _move_credentials(
    config_dir: Path, selection: WorkspaceSelection, store: CredentialStore
) -> CodedMessage | None:
    """Move saved credentials into ``store``; a warning if none could be read.

    This touches no remote service. Credentials that cannot be read here (an
    absent keychain, or an entry that is gone) are left alone, so the workspace
    can be signed in again instead of being stuck. A locked keychain or a
    failed read stops here and changes nothing. The lock keeps a concurrent
    renewal from landing between read and save.
    """
    warning = None
    with directory_lock(config_dir):
        saved = credential_location(config_dir, selection) is not None
        # Read before the save, which drops the record's locator.
        unreachable = unreachable_entry(config_dir, selection)
        sign_in = load_sign_in(config_dir, selection, missing_ok=True)
        if sign_in is None and saved:
            message = (
                "No saved credentials could be read from the previous "
                f"credential store; {SIGN_IN_AGAIN}."
            )
            if unreachable is not None:
                message += (
                    " The OS keychain entry it was in (service "
                    f"'{KEYCHAIN_SERVICE}', account '{unreachable}') could not be "
                    "deleted from here; delete it where that keychain is."
                )
            warning = CodedMessage(code="credentials_unavailable", message=message)
        save_sign_in(config_dir, selection, sign_in, preference=store)
    return warning


class ListEdit(Record):
    """One saved list's change in this config run: cleared, removed, then added."""

    clear: bool = False
    remove: tuple[ChannelReference, ...] = ()
    add: tuple[ChannelReference, ...] = ()

    def applied(
        self, saved: Sequence[ChannelReference], *, list_name: ListName
    ) -> tuple[ChannelReference, ...]:
        """The list after this edit; removing an entry that is not saved fails."""
        if not self.clear and any(entry not in saved for entry in self.remove):
            raise ConfigError(
                f"A value to remove is not in the saved {LIST_ENTRIES[list_name]}, "
                "which 'config get' lists exactly as saved; nothing was written."
            )
        kept = [] if self.clear else [e for e in saved if e not in self.remove]
        return (*kept, *self.add)


def _checked(values: Sequence[str], *, list_name: ListName) -> tuple[str, ...]:
    return option_references(
        values,
        flag=list_name,
        advice=(
            f"To remove saved {LIST_ENTRIES[list_name]}, use 'config remove "
            f"{list_name}' or 'config clear {list_name}'."
        ),
    )


def _edit(
    saved: Sequence[str],
    *,
    list_name: ListName,
    flags: ListEdit,
    may_prompt: bool,
) -> ListEdit:
    """The edit the flags ask for; a bare config's prompt may add entries."""
    if not may_prompt:
        return flags
    if saved:
        consoles.error_console.print(
            Text(
                f"Saved {LIST_ENTRIES[list_name]}: {escape_controls(', '.join(saved))} "
                f"(kept; 'config remove {list_name}' or 'config clear {list_name}' "
                "removes them)",
                style=palette().muted,
            )
        )
    label = list_name.capitalize()
    answer = read_answer(
        f"{label}, adding to the saved list (comma-separated, Enter for none)"
    )
    if not answer.strip():
        return flags
    return ListEdit(add=_checked(answer.split(","), list_name=list_name))


def _updated(current: WorkspaceConfig, edits: ConfigEdits) -> WorkspaceConfig:
    """The workspace's settings after this config run.

    A run may not empty the inclusions a workspace has. One without any yet,
    as ``auth login`` adds it, may take exclusions or a credential store
    first; a cleanup refuses it until it has inclusions.
    """
    try:
        settings = WorkspaceConfig(
            include=edits.include.applied(current.include, list_name="include"),
            exclude=edits.exclude.applied(current.exclude, list_name="exclude"),
        )
    except ValidationError:
        raise ConfigError(
            "Invalid workspace configuration; check inclusions and exclusions."
        ) from None
    if current.include and not settings.include:
        raise ConfigError(
            "This change would leave no inclusions; replace them with "
            "'config set include REFERENCE' instead."
        )
    return settings


class ConfigEdits(Record):
    """What one config run changes in a workspace: its lists and its
    credential store, or, for a bare config, what its prompts add."""

    include: ListEdit = ListEdit()
    exclude: ListEdit = ListEdit()
    credential_store: CredentialStore | None = None
    may_prompt: bool = False


def _save(invocation: CliOptions, edits: ConfigEdits) -> SetupOutcome:
    """Apply the edits; every refusal of the edits comes before the first write."""
    if edits.may_prompt:
        require_terminal(
            "Interactive configuration requires a terminal; name the change "
            "instead, such as 'config add include REFERENCE'."
        )
    # A workspace starts with its sign-in, which names its provider.
    selection = invocation.saved_workspace()
    if edits.may_prompt:
        render_selector_hint(selection.provider)
    include = _edit(
        selection.settings.include,
        list_name="include",
        flags=edits.include,
        may_prompt=edits.may_prompt,
    )
    exclude = _edit(
        selection.settings.exclude,
        list_name="exclude",
        flags=edits.exclude,
        may_prompt=edits.may_prompt,
    )
    # Every change is committed under the directory's lock, after prompting.
    with directory_lock(invocation.config_dir):
        return _commit(
            invocation,
            selection,
            # Both lists are validated edits already.
            edits.model_copy(update={"include": include, "exclude": exclude}),
        )


def _commit(
    invocation: CliOptions, selection: WorkspaceSelection, edits: ConfigEdits
) -> SetupOutcome:
    """Save the edits, the lists' after any prompts, to the files as they are
    now; the directory is locked."""
    path = config_file(invocation.config_dir)
    # Re-read after prompting so other workspaces edited meanwhile survive.
    latest = load_config(path, missing_ok=True)
    settings = _updated(
        workspace_settings(latest, selection.provider, selection.workspace), edits
    )
    saved = upsert_workspace(
        latest, selection.provider, selection.workspace, settings=settings
    )
    # Read before anything is written: an unreadable or exposed pins file
    # must stop the command before credentials move or config.yaml changes.
    load_pins(invocation.config_dir, selection)
    warning = (
        None
        if edits.credential_store is None
        else _move_credentials(invocation.config_dir, selection, edits.credential_store)
    )
    # Read before config.yaml changes, so an unreadable or exposed credentials
    # file stops the command instead of surfacing after the save.
    store = store_of(invocation.config_dir, selection)
    # A run that changes nothing leaves the file as it is, comments and all.
    if saved != latest:
        save_config(path, saved)
    return SetupOutcome(
        selection=WorkspaceSelection(
            provider=selection.provider,
            workspace=selection.workspace,
            settings=settings,
        ),
        status="configured",
        credential_store=store,
        warning=warning,
        dropped_pins=drop_unconfigured(invocation.config_dir, selection, settings),
        removed_exclusions=tuple(
            entry
            for entry in workspace_settings(
                latest, selection.provider, selection.workspace
            ).exclude
            if entry not in settings.exclude
        ),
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
        selection=selection,
        status="shown",
        credential_store=store_of(invocation.config_dir, selection),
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
    settings = selection.settings
    return SettingReport(
        key=key, value=settings.include if key == "include" else settings.exclude
    )


def _saved_shared(
    invocation: CliOptions, key: SharedKey, value: Timeout | str | None
) -> SettingReport:
    """Save a setting every workspace shares, the request timeout or the
    default workspace, or with None, remove it; ``config.yaml`` changes only
    if it must. A default must name a saved workspace."""
    path = config_file(invocation.config_dir)
    with directory_lock(invocation.config_dir):
        latest = load_config(path, missing_ok=True)
        if key == "default" and value is not None:
            # Validated by naming a saved alias.
            value = select_workspace(latest, str(value)).workspace
        # A timeout is validated already, or None.
        saved = latest.model_copy(update={key: value})
        if saved != latest:
            save_config(path, saved)
    return _setting(invocation, key)


def _change(
    invocation: CliOptions,
    edits: Callable[[], ConfigEdits],
    *,
    with_credentials: bool = False,
) -> None:
    """Save the workspace edits ``edits`` builds, and show the workspace, with
    where its credentials are when ``with_credentials``."""
    # Built inside the guard: a malformed reference is refused there.
    outcome = guarded(invocation, _CONFIG_RUN, lambda: _save(invocation, edits()))
    report_setup(
        invocation, outcome, activity=_CONFIG_SAVED, with_credentials=with_credentials
    )


def _list_edit(key: ListName, edit: ListEdit) -> ConfigEdits:
    return ConfigEdits(include=edit) if key == "include" else ConfigEdits(exclude=edit)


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
    saved = (
        selection.settings.include if key == "include" else selection.settings.exclude
    )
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
    invocation: CliOptions = ctx.obj
    # In JSON output mode a bare config asks nothing.
    _change(
        invocation,
        lambda: ConfigEdits(may_prompt=invocation.output_format != "json"),
    )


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
            metavar=CONFIG_KEYS.metavar,
            autocompletion=_complete_keys(CONFIG_KEYS.values),
            show_default=False,
            help="The setting.",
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
        lambda: _list_edit(key, ListEdit(add=_checked(values, list_name=key))),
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
        lambda: _list_edit(key, ListEdit(remove=_checked(values, list_name=key))),
    )


@config_app.command("clear", cls=ScorchCommand)
def clear(ctx: typer.Context, key: _ListKey) -> None:
    """Empty a saved list."""
    invocation: CliOptions = ctx.obj
    _change(invocation, lambda: _list_edit(key, ListEdit(clear=True)))


@config_app.command("set", cls=SelectorHelpCommand)
def set_value(
    ctx: typer.Context,
    key: Annotated[
        ConfigKey,
        typer.Argument(
            parser=CONFIG_KEYS.parse,
            metavar=CONFIG_KEYS.metavar,
            autocompletion=_complete_keys(CONFIG_KEYS.values),
            show_default=False,
            help="The setting.",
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
            lambda: _list_edit(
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
        guarded(
            invocation,
            _CONFIG_RUN,
            lambda: emit(
                _saved_shared(invocation, shared, value), invocation.output_format
            ),
        )
        return
    store = _parsed(invocation, values[0], parse=CREDENTIAL_STORES.parse, key=key)
    _change(
        invocation,
        lambda: ConfigEdits(credential_store=store),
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
    guarded(
        invocation,
        _CONFIG_RUN,
        lambda: emit(_saved_shared(invocation, key, None), invocation.output_format),
    )
