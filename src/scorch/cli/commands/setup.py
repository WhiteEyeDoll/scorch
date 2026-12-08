"""What the setup commands share: refusing a prompt without a terminal,
and printing their report."""

from scorch.application.config import ConfigError
from scorch.application.credentials import credential_location, keychain_name
from scorch.cli.console import interactive
from scorch.cli.failures import Activity, guarded
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.reports import CredentialsEntry, SetupOutcome, setup_report


def require_terminal(instruction: str) -> None:
    """Refuse to prompt without a terminal; ``instruction`` says what to do instead."""
    if not interactive():
        raise ConfigError(instruction)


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
        location = credential_location(
            invocation.config_dir, outcome.workspace.selection
        )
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
