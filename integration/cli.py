"""Running the ``scorch`` CLI against a live run's alias, and reading what it
printed, for every provider's live tests."""

import os
from collections.abc import Callable
from pathlib import Path

from typer.testing import CliRunner

from integration.support import scorch_variables
from scorch.cleanup.models import CleanupResult
from scorch.cli.main import app
from scorch.cli.reports import (
    CleanupReport,
    CodedMessage,
    ErrorDocument,
    PinReport,
    SetupReport,
)
from scorch.models import Record


class CliRun(Record):
    """One run of the CLI in JSON mode: its exit code and the text it printed.

    Each reader parses the text into the CLI's own model of that document, as a
    JSON consumer would, so a document outside the contract fails the test
    that reads it. The repr shows the text, for assertion messages.
    """

    exit_code: int
    stdout: str

    def report(self) -> CleanupReport:
        """A cleanup command's plan report."""
        return CleanupReport.model_validate_json(self.stdout)

    def result(self) -> CleanupResult:
        """The outcomes in a cleanup report, which an applied run must have."""
        result = self.report().result
        assert result is not None, self
        return result

    def setup(self) -> SetupReport:
        """The report of ``config``, ``auth``, or ``auth check``."""
        return SetupReport.model_validate_json(self.stdout)

    def pin(self) -> PinReport:
        """The report of ``pin``."""
        return PinReport.model_validate_json(self.stdout)

    def error(self) -> CodedMessage:
        """The error of a run that failed without a report."""
        return ErrorDocument.model_validate_json(self.stdout).error

    def omits(self, key: str) -> bool:
        """Whether no object in the document has ``key``, at any depth.

        A parsed model cannot tell an omitted field from its default, and the
        JSON contract leaves empty fields out. A string value cannot match: its
        quotes are escaped.
        """
        return f'"{key}":' not in self.stdout


def run_cli(config_dir: Path, alias: str, *args: str) -> CliRun:
    """Run the CLI in JSON mode against ``alias`` in ``config_dir``.

    Scorch's own variables are cleared for the call (CliRunner removes a
    variable mapped to None), so only ``args`` steer the command.
    """
    result = CliRunner().invoke(
        app,
        [
            "--config-dir",
            str(config_dir),
            "--workspace",
            alias,
            "--output-format",
            "json",
            *args,
        ],
        env=dict.fromkeys(scorch_variables(os.environ)),
    )
    return CliRun(exit_code=result.exit_code, stdout=result.stdout)


def preview_of(subject: str, *channels: str) -> tuple[str, ...]:
    """The arguments of a preview of deleting ``subject`` from every date in
    ``channels``, such as ``messages delete --preview --all-dates --include C1``."""
    included = (argument for channel in channels for argument in ("--include", channel))
    return (subject, "delete", "--preview", "--all-dates", *included)


def planning(eligible: int) -> Callable[[CliRun], bool]:
    """Whether a run succeeded and planned ``eligible`` items, for
    ``eventually``."""
    return lambda run: run.exit_code == 0 and run.report().eligible == eligible
