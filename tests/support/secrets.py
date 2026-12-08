"""The credentials and private content tests plant, and the checks that none
of them reaches a command's output or an exception's traceback."""

import traceback

from typer.testing import Result

from tests.support.cli_harness import assert_hidden

# Every credential a test plants holds this marker, whatever form a
# provider's own test support gives it, such as Slack's token prefixes, so
# the checks below find each of them without a list of every provider's.
NEVER_PRINT = "never-print"

# Opaque text, as shared code and the fake provider treat every credential.
TOKEN = f"private-token-{NEVER_PRINT}"
COOKIE = f"private-cookie-{NEVER_PRINT}"
# Saved before a test signs in again, or by another workspace.
OLD_TOKEN = f"private-old-token-{NEVER_PRINT}"
OTHER_TOKEN = f"private-other-token-{NEVER_PRINT}"
UNINSTALLED_PROVIDER_TOKEN = f"private-archived-provider-secret-{NEVER_PRINT}"
# A renewing sign-in's refresh token.
REFRESH_TOKEN = f"private-refresh-token-{NEVER_PRINT}"

# Message text, file names, and reacted messages' text are as private as
# credentials; only --verbose shows them.
MESSAGE_TEXT = "A message to review before cleanup."
PRIVATE_FILE_NAME = "private-quarterly-report.pdf"
REACTED_TEXT = "private reacted message body"
CONTENT = (MESSAGE_TEXT, PRIVATE_FILE_NAME, REACTED_TEXT)


def assert_private(result: Result, *, verbose: bool = False) -> None:
    """No credential and no traceback; private content only with --verbose."""
    assert_hidden(result, values=(NEVER_PRINT, *(() if verbose else CONTENT)))


def assert_sanitized(error: BaseException, *values: str) -> None:
    """No credential and none of ``values`` appear anywhere in the traceback."""
    rendered = "".join(traceback.format_exception(error))
    for value in (NEVER_PRINT, *values):
        assert value not in rendered
