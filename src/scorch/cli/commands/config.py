from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError
from rich.text import Text

from scorch.cli import console as consoles
from scorch.cli.commands.options import REFERENCE
from scorch.cli.commands.setup import (
    choose_workspace,
    report_setup,
    require_terminal,
)
from scorch.cli.config import (
    ConfigError,
    CredentialStore,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    matching_workspaces,
    save_config,
    upsert_workspace,
    workspace_settings,
)
from scorch.cli.console import escape_controls, read_answer
from scorch.cli.credentials import (
    KEYCHAIN_SERVICE,
    credential_location,
    load_sign_in,
    save_sign_in,
    store_of,
    unreachable_entry,
)
from scorch.cli.failures import Activity, guarded, report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.parsers import CREDENTIAL_STORES, option_references, parse_timeout
from scorch.cli.pins import LIST_ENTRIES, ListName, drop_unconfigured, load_pins
from scorch.cli.provider_help import render_selector_hint
from scorch.cli.reports import (
    CodedMessage,
    SetupOutcome,
    WorkspaceList,
    workspace_entry,
)
from scorch.cli.theme import palette
from scorch.cli.wording import SIGN_IN_AGAIN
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

    @property
    def given(self) -> bool:
        return self.clear or bool(self.remove) or bool(self.add)

    def applied(
        self, saved: Sequence[ChannelReference], *, list_name: ListName
    ) -> tuple[ChannelReference, ...]:
        """The list after this edit; removing an entry that is not saved fails."""
        if not self.clear and any(entry not in saved for entry in self.remove):
            raise ConfigError(
                f"A --remove-{list_name} value is not in the saved "
                f"{LIST_ENTRIES[list_name]}; nothing was written."
            )
        kept = [] if self.clear else [e for e in saved if e not in self.remove]
        return (*kept, *self.add)


def _checked(
    values: Sequence[str] | None, *, flag: str, list_name: ListName
) -> tuple[str, ...]:
    if values is None:
        return ()
    return option_references(
        values,
        flag=flag,
        advice=(
            f"To remove saved {LIST_ENTRIES[list_name]}, use --remove-{list_name} or "
            f"--clear-{list_name}."
        ),
    )


def _edit(
    saved: Sequence[str],
    *,
    list_name: ListName,
    flags: ListEdit,
    may_prompt: bool,
) -> ListEdit:
    """The edit the flags ask for; without any, the prompt may add entries."""
    if flags.given or not may_prompt:
        return flags
    if saved:
        consoles.error_console.print(
            Text(
                f"Saved {LIST_ENTRIES[list_name]}: {escape_controls(', '.join(saved))} "
                f"(kept; --remove-{list_name} or --clear-{list_name} removes them)",
                style=palette().muted,
            )
        )
    label = list_name.capitalize()
    answer = read_answer(
        f"{label}, adding to the saved list (comma-separated, Enter for none)"
    )
    if not answer.strip():
        return flags
    return ListEdit(add=_checked(answer.split(","), flag=label, list_name=list_name))


def _updated(
    current: WorkspaceConfig,
    *,
    include: ListEdit,
    exclude: ListEdit,
) -> WorkspaceConfig:
    """The workspace's settings after this config run."""
    try:
        settings = WorkspaceConfig(
            include=include.applied(current.include, list_name="include"),
            exclude=exclude.applied(current.exclude, list_name="exclude"),
        )
    except ValidationError:
        raise ConfigError(
            "Invalid workspace configuration; check inclusions and exclusions."
        ) from None
    if not settings.include:
        raise ConfigError(
            "Inclusions are required; supply one or more --include flags."
        )
    return settings


class ConfigEdits(Record):
    """What config's flags ask to change."""

    include: ListEdit
    exclude: ListEdit
    timeout: Timeout | None
    credential_store: CredentialStore | None
    may_prompt: bool


def _save(invocation: CliOptions, edits: ConfigEdits) -> SetupOutcome:
    """Apply the edits; every refusal of the edits comes before the first write."""
    if edits.may_prompt:
        require_terminal(
            "Interactive configuration requires a terminal; use --non-interactive "
            "with --include and explicit --provider/--workspace for a new "
            "workspace."
        )
    path = config_file(invocation.config_dir)
    selection = choose_workspace(
        load_config(path, missing_ok=True), invocation, may_prompt=edits.may_prompt
    )
    if edits.may_prompt and not (edits.include.given and edits.exclude.given):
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
        workspace_settings(latest, selection.provider, selection.workspace),
        include=edits.include,
        exclude=edits.exclude,
    )
    # Only an explicit config --timeout is saved; the root --timeout is for
    # one run, and no prompt asks, so the default stays out of the file.
    saved = upsert_workspace(
        latest,
        selection.provider,
        selection.workspace,
        settings=settings,
        timeout=edits.timeout,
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
            timeout=saved.timeout,
        ),
        status="configured",
        credential_store=store,
        warning=warning,
        dropped_pins=drop_unconfigured(invocation.config_dir, selection, settings),
    )


_CONFIG_RUN = Activity(
    label="Configuration", cancelled_message="Cancelled; no configuration was written."
)
# Once config.yaml is saved, a failure can no longer say nothing was.
_CONFIG_SAVED = Activity(
    label="The configuration was saved, but showing it",
    cancelled_message="Cancelled after the configuration was saved.",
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
    """The saved workspaces that --provider and --workspace name; read-only and
    offline. Without config.yaml there are none."""
    saved = load_config(config_file(invocation.config_dir), missing_ok=True)
    return WorkspaceList(
        directory=invocation.config_dir.absolute(),
        workspaces=tuple(
            workspace_entry(
                selection,
                location=credential_location(invocation.config_dir, selection),
            )
            for selection in matching_workspaces(
                saved, invocation.provider, invocation.workspace
            )
        ),
    )


def config(  # noqa: PLR0913 - Typer declares one parameter per option.
    ctx: typer.Context,
    *,
    include: Annotated[
        list[str] | None,
        typer.Option(
            "--include",
            metavar=REFERENCE,
            help="Add to the saved inclusions; repeat for several.",
        ),
    ] = None,
    exclude: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude",
            metavar=REFERENCE,
            help="Add to the saved exclusions; repeat for several.",
        ),
    ] = None,
    remove_include: Annotated[
        list[str] | None,
        typer.Option(
            "--remove-include",
            metavar=REFERENCE,
            help="Remove a saved inclusion, exactly as saved; repeat for several.",
        ),
    ] = None,
    remove_exclude: Annotated[
        list[str] | None,
        typer.Option(
            "--remove-exclude",
            metavar=REFERENCE,
            help="Remove a saved exclusion, exactly as saved; repeat for several.",
        ),
    ] = None,
    clear_include: Annotated[
        bool,
        typer.Option("--clear-include", help="Remove every saved inclusion first."),
    ] = False,
    clear_exclude: Annotated[
        bool,
        typer.Option("--clear-exclude", help="Remove every saved exclusion first."),
    ] = False,
    timeout: Annotated[
        float | None,
        typer.Option(
            "--timeout",
            parser=parse_timeout,
            metavar="SECONDS",
            help=(
                "Save the request timeout in seconds that every workspace and "
                "provider shares. Without it, requests wait "
                f"{DEFAULT_TIMEOUT:g} seconds and no timeout is saved."
            ),
        ),
    ] = None,
    credential_store: Annotated[
        CredentialStore | None,
        typer.Option(
            "--credential-store",
            parser=CREDENTIAL_STORES.parse,
            metavar=CREDENTIAL_STORES.metavar,
            help=(
                "Where to keep credentials: auto (the OS keychain if available, "
                "otherwise a private file), keychain, or file. Saved credentials "
                "are moved."
            ),
        ),
    ] = None,
    non_interactive: Annotated[
        bool,
        typer.Option(
            "--non-interactive", help="Apply the flags without asking questions."
        ),
    ] = False,
    show: Annotated[
        bool,
        typer.Option(
            "--show", help="Show the workspace's saved settings; change nothing."
        ),
    ] = False,
    list_saved: Annotated[
        bool,
        typer.Option(
            "--list",
            help=(
                "List the saved workspaces, or those --provider and --workspace "
                "name; change nothing."
            ),
        ),
    ] = False,
) -> None:
    """Save a workspace's inclusions, exclusions, credential store, and the timeout;
    or show them, or list the saved workspaces."""
    invocation: CliOptions = ctx.obj
    edits = (include, exclude, remove_include, remove_exclude)
    changing = (
        any(edit is not None for edit in edits)
        or clear_include
        or clear_exclude
        or timeout is not None
        or credential_store is not None
    )
    if show and list_saved:
        report_error(
            invocation.output_format,
            "invalid_options",
            "--show and --list cannot be combined.",
        )
    if show or list_saved:
        if changing:
            report_error(
                invocation.output_format,
                "invalid_options",
                f"{'--show' if show else '--list'} cannot be combined with options "
                "that change the configuration.",
            )
        if show:
            shown = guarded(invocation, _CONFIG_RUN, lambda: _shown(invocation))
            report_setup(invocation, shown, activity=_CONFIG_RUN)
        else:
            guarded(
                invocation,
                _CONFIG_RUN,
                lambda: emit(_listed(invocation), invocation.output_format),
            )
        return

    def config_edits() -> ConfigEdits:
        # Built inside the guard: a malformed reference is refused there.
        return ConfigEdits(
            include=ListEdit(
                clear=clear_include,
                remove=_checked(
                    remove_include, flag="--remove-include", list_name="include"
                ),
                add=_checked(include, flag="--include", list_name="include"),
            ),
            exclude=ListEdit(
                clear=clear_exclude,
                remove=_checked(
                    remove_exclude, flag="--remove-exclude", list_name="exclude"
                ),
                add=_checked(exclude, flag="--exclude", list_name="exclude"),
            ),
            timeout=timeout,
            credential_store=credential_store,
            may_prompt=not non_interactive and invocation.output_format != "json",
        )

    outcome = guarded(
        invocation, _CONFIG_RUN, lambda: _save(invocation, config_edits())
    )
    report_setup(
        invocation,
        outcome,
        activity=_CONFIG_SAVED,
        with_credentials=credential_store is not None,
    )
