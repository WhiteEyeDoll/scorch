"""Saved workspaces: choosing the one a sign-in is for, adding it once
signed in, and changing what ``config.yaml`` saves for one workspace or for
every workspace.

Every change is a read-modify-write under the configuration directory's
lock, made after any prompt, so other workspaces and settings edited
meanwhile survive.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from scorch.application.config import (
    ALIAS_RULE,
    DEFAULT_UNKNOWN,
    LIST_ENTRIES,
    ConfigError,
    CredentialStore,
    ListName,
    ScorchConfig,
    SharedKey,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    matching_workspaces,
    named_workspace,
    save_config,
    upsert_workspace,
    workspace_settings,
)
from scorch.application.credentials import (
    KEYCHAIN_SERVICE,
    credential_location,
    kept_as,
    load_sign_in,
    save_sign_in,
    store_of,
    unreachable_entry,
)
from scorch.application.errors import SIGN_IN_AGAIN, SettingAdvice
from scorch.application.pins import drop_unconfigured, load_pins
from scorch.models import Record
from scorch.providers.models import ChannelReference
from scorch.providers.registry import provider_names, registration_of
from scorch.providers.values import Timeout

# The refusal of a provider other than the one a saved workspace has.
ANOTHER_PROVIDER = (
    "The workspace is saved for another provider; keep its provider, or sign "
    "in under a new alias."
)


def _new_provider(
    provider: str | None, ask_provider: Callable[[Sequence[str]], str]
) -> str:
    """A new workspace's provider: the one given, the only one installed, or
    the one ``ask_provider`` chooses among the installed ones."""
    if provider is not None:
        return provider
    registered = provider_names()
    if len(registered) == 1:
        return registered[0]
    return ask_provider(registered)


def choose_workspace(
    config: ScorchConfig,
    workspace: str | None,
    *,
    provider: str | None,
    ask_alias: Callable[[], str],
    ask_provider: Callable[[Sequence[str]], str],
) -> WorkspaceSelection:
    """The saved workspace a sign-in is for, or a new one to create.

    ``workspace`` names it, else the saved default, else the only workspace
    saved, of ``provider`` when one is given, else the alias ``ask_alias``
    returns. A saved workspace keeps its provider, which ``provider`` must
    match; a new one takes ``provider``, else the only one installed, else
    the one ``ask_provider`` chooses.
    """
    alias = named_workspace(config, workspace)
    if alias is None:
        candidates = [
            saved
            for saved in matching_workspaces(config, None)
            if provider in (None, saved.provider)
        ]
        only = len(candidates) == 1
        alias = candidates[0].workspace if only else ask_alias()
    for saved in matching_workspaces(config, alias):
        if provider not in (None, saved.provider):
            raise ConfigError(
                ANOTHER_PROVIDER, advice=SettingAdvice(leave_out=("provider",))
            )
        # An installed provider is required even for an existing workspace.
        registration_of(saved.provider)
        return saved
    chosen = _new_provider(provider, ask_provider)
    registration_of(chosen)
    # Validates the names before any credential entry or provider construction.
    try:
        return WorkspaceSelection(
            provider=chosen, workspace=alias, settings=WorkspaceConfig()
        )
    except ValidationError:
        raise ConfigError(
            f"The workspace alias is not valid. {ALIAS_RULE}; nothing was saved."
        ) from None


def add_workspace(config_dir: Path, selection: WorkspaceSelection) -> None:
    """Add a newly signed-in workspace to config.yaml, with nothing selected yet.

    Called after the credentials are saved, so a failed sign-in leaves no
    workspace behind; a workspace already saved stays as it is.
    """
    path = config_file(config_dir)
    try:
        with directory_lock(config_dir):
            latest = load_config(path, missing_ok=True)
            if matching_workspaces(latest, selection.workspace):
                return
            save_config(
                path,
                upsert_workspace(
                    latest,
                    selection.provider,
                    selection.workspace,
                    settings=WorkspaceConfig(),
                ),
            )
    except ConfigError as error:
        # The credentials are saved: say so, whatever stopped config.yaml.
        raise ConfigError(
            "The credentials were saved, but the workspace could not be added "
            f"to config.yaml: {error}"
        ) from None


class ListEdit(Record):
    """One saved list's change: cleared, removed, then added."""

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


class WorkspaceEdits(Record):
    """What one change of a workspace's settings does to its lists, and the
    store its credentials move to."""

    include: ListEdit = ListEdit()
    exclude: ListEdit = ListEdit()
    credential_store: CredentialStore | None = None

    @classmethod
    def of_list(cls, list_name: ListName, edit: ListEdit) -> WorkspaceEdits:
        """``edit`` of one list, the other left as it is."""
        return cls(include=edit) if list_name == "include" else cls(exclude=edit)

    def edit_of(self, list_name: ListName) -> ListEdit:
        return self.include if list_name == "include" else self.exclude


# What a warning is about: saved credentials that could not be read, so a
# change of store left them behind.
type NoticeCode = Literal["credentials_unavailable"]


class Notice(Record):
    """Something the person must act on, though the change was made."""

    code: NoticeCode
    message: str


class SavedWorkspace(Record):
    """A workspace as a setup step leaves it: its settings, the store its
    credentials are in, and, after a change, whether it changed anything, a
    notice if any, how many pins went with the entries they pinned, and the
    saved exclusions it removed, protection taken away."""

    selection: WorkspaceSelection
    credential_store: CredentialStore
    changed: bool = False
    notice: Notice | None = None
    dropped_pins: int = 0
    removed_exclusions: tuple[ChannelReference, ...] = ()


def _move_credentials(
    config_dir: Path, selection: WorkspaceSelection, store: CredentialStore
) -> Notice | None:
    """Move saved credentials into ``store``; a notice if none could be read.

    This touches no remote service. Credentials that cannot be read here (an
    absent keychain, or an entry that is gone) are left alone, so the workspace
    can be signed in again instead of being stuck. A locked keychain or a
    failed read stops here and changes nothing. The lock keeps a concurrent
    renewal from landing between read and save.
    """
    notice = None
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
            notice = Notice(code="credentials_unavailable", message=message)
        save_sign_in(config_dir, selection, sign_in, preference=store)
    return notice


def _updated(current: WorkspaceConfig, edits: WorkspaceEdits) -> WorkspaceConfig:
    """The workspace's settings after the edits.

    An edit may not empty the inclusions a workspace has. One without any yet,
    as ``add_workspace`` adds it, may take exclusions or a credential store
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


def edit_workspace(
    config_dir: Path, selection: WorkspaceSelection, edits: WorkspaceEdits
) -> SavedWorkspace:
    """Save ``edits`` of a saved workspace to the files as they are now.

    Every refusal of the edits comes before the first write: an unreadable
    or exposed pins or credentials file stops the change before credentials
    move or config.yaml changes. A change that changes nothing leaves
    config.yaml as it is, comments and all.
    """
    path = config_file(config_dir)
    with directory_lock(config_dir):
        # Read again, so other workspaces edited since ``selection`` survive.
        latest = load_config(path, missing_ok=True)
        before = workspace_settings(latest, selection.provider, selection.workspace)
        settings = _updated(before, edits)
        saved = upsert_workspace(
            latest, selection.provider, selection.workspace, settings=settings
        )
        load_pins(config_dir, selection)
        store = store_of(config_dir, selection)
        location = credential_location(config_dir, selection)
        requested = edits.credential_store
        notice = (
            None
            if requested is None or kept_as(config_dir, selection, requested)
            else _move_credentials(config_dir, selection, requested)
        )
        moved = (
            store_of(config_dir, selection) != store
            or credential_location(config_dir, selection) != location
        )
        if saved != latest:
            save_config(path, saved)
        dropped = drop_unconfigured(config_dir, selection, settings)
        return SavedWorkspace(
            selection=WorkspaceSelection(
                provider=selection.provider,
                workspace=selection.workspace,
                settings=settings,
            ),
            credential_store=store_of(config_dir, selection),
            changed=saved != latest or moved or notice is not None or dropped > 0,
            notice=notice,
            dropped_pins=dropped,
            removed_exclusions=tuple(
                entry for entry in before.exclude if entry not in settings.exclude
            ),
        )


def save_shared(config_dir: Path, key: SharedKey, value: Timeout | str | None) -> None:
    """Save a setting every workspace shares, the request timeout or the
    default workspace, or with None, remove it; ``config.yaml`` changes only
    if it must. A default must name a saved workspace."""
    path = config_file(config_dir)
    with directory_lock(config_dir):
        latest = load_config(path, missing_ok=True)
        # A default is validated by naming a saved alias.
        if (
            key == "default"
            and value is not None
            and not matching_workspaces(latest, str(value))
        ):
            raise ConfigError(DEFAULT_UNKNOWN)
        # A timeout is validated already, or None.
        saved = latest.model_copy(update={key: value})
        if saved != latest:
            save_config(path, saved)
