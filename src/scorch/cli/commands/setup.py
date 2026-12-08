"""Offline workspace selection and output shared by the setup commands."""

from collections.abc import Callable

from pydantic import ValidationError

from scorch.cli.config import (
    INVALID_WORKSPACE,
    ConfigError,
    ScorchConfig,
    WorkspaceConfig,
    WorkspaceSelection,
    matching_workspaces,
    select_workspace,
)
from scorch.cli.console import interactive
from scorch.cli.credentials import credential_location, keychain_name
from scorch.cli.failures import Activity, guarded
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.reports import CredentialsEntry, SetupOutcome, setup_report
from scorch.providers.registry import provider_names, registration_of


def require_terminal(instruction: str) -> None:
    """Refuse to prompt without a terminal; ``instruction`` says what to do instead."""
    if not interactive():
        raise ConfigError(instruction)


def _new_provider(provider: str | None, ask: Callable[[str], str]) -> str:
    """A new workspace's provider: the one given, the only one installed, or
    the one ``ask`` returns."""
    if provider is not None:
        return provider
    registered = provider_names()
    if len(registered) == 1:
        return registered[0]
    return ask(f"Provider ({', '.join(registered)})")


# The refusal of a provider other than the one a saved workspace has.
ANOTHER_PROVIDER = (
    "The workspace is saved for another provider; leave out --provider, or "
    "sign in under a new alias."
)


def choose_workspace(
    config: ScorchConfig,
    invocation: CliOptions,
    *,
    provider: str | None,
    ask: Callable[[str], str],
) -> WorkspaceSelection:
    """The saved workspace a sign-in is for, or a new one to create.

    --workspace names it, else the saved default, else the only workspace
    saved, of ``provider`` when one is given, else the one ``ask`` returns.
    A saved workspace keeps its provider, which ``provider`` must match; a
    new one takes ``provider``, else the only one installed, else the one
    ``ask`` returns.
    """
    workspace = invocation.workspace
    if workspace is None and config.default is not None:
        workspace = select_workspace(config, None).workspace
    if workspace is None:
        candidates = [
            saved
            for saved in matching_workspaces(config, None)
            if provider in (None, saved.provider)
        ]
        workspace = (
            candidates[0].workspace if len(candidates) == 1 else ask("Workspace name")
        )
    for saved in matching_workspaces(config, workspace):
        if provider not in (None, saved.provider):
            raise ConfigError(ANOTHER_PROVIDER)
        # An installed provider is required even for an existing workspace.
        registration_of(saved.provider)
        return saved
    chosen = _new_provider(provider, ask)
    registration_of(chosen)
    # Validates the names before any credential entry or provider construction.
    try:
        return WorkspaceSelection(
            provider=chosen,
            workspace=workspace,
            settings=WorkspaceConfig(),
            timeout=config.timeout,
        )
    except ValidationError:
        raise ConfigError(INVALID_WORKSPACE) from None


def report_setup(
    invocation: CliOptions,
    outcome: SetupOutcome,
    *,
    activity: Activity,
    with_credentials: bool = False,
) -> None:
    """Print a setup command's report; ``with_credentials`` adds where the
    workspace's credentials are.

    Reading the files and printing happen inside ``activity``'s boundary, so a
    report that cannot be shown still ends as a coded error.
    """

    def show() -> None:
        location = credential_location(invocation.config_dir, outcome.selection)
        credentials = (
            CredentialsEntry(
                location=location,
                keychain=keychain_name() if location == "keychain" else None,
            )
            if with_credentials
            else None
        )
        report = setup_report(
            outcome,
            config_dir=invocation.config_dir,
            signed_in=location is not None,
            credentials=credentials,
        )
        emit(report, invocation.output_format)

    guarded(invocation, activity, show)
