"""Offline workspace selection and output shared by the setup commands."""

from pydantic import ValidationError

from scorch.cli.config import (
    INVALID_WORKSPACE,
    SEVERAL_WORKSPACES,
    ConfigError,
    ScorchConfig,
    WorkspaceSelection,
    matching_workspaces,
    workspace_settings,
)
from scorch.cli.console import interactive, read_answer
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


def _chosen_provider(invocation: CliOptions) -> str:
    """The --provider given, or the only one registered, or the one typed."""
    if invocation.provider is not None:
        return invocation.provider
    registered = provider_names()
    if len(registered) == 1:
        return registered[0]
    return read_answer(f"Provider ({', '.join(registered)})")


def choose_workspace(
    config: ScorchConfig, invocation: CliOptions, *, may_prompt: bool
) -> WorkspaceSelection:
    """Select an existing workspace, or identify one to create.

    Without ``may_prompt``, several matches are refused and a new workspace
    needs both --provider and --workspace; with it, the provider prompt
    chooses among several, such as one alias saved under two providers.
    """
    matches = matching_workspaces(config, invocation.provider, invocation.workspace)
    if len(matches) == 1:
        # An installed provider is required even for an existing workspace.
        registration_of(matches[0].provider)
        return matches[0]
    if not may_prompt and (invocation.provider is None or invocation.workspace is None):
        raise ConfigError(
            SEVERAL_WORKSPACES
            if matches
            else "No matching workspace; specify both --provider and --workspace "
            "to add one without prompts."
        )
    provider = _chosen_provider(invocation)
    registration_of(provider)
    workspace = invocation.workspace
    if workspace is None:
        names = config.aliases(provider)
        workspace = names[0] if len(names) == 1 else read_answer("Workspace name")
    # Validates the names before any credential entry or provider construction.
    try:
        return WorkspaceSelection(
            provider=provider,
            workspace=workspace,
            settings=workspace_settings(config, provider, workspace),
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
