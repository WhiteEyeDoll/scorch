"""The credentials and private content tests plant, and the checks that none
of them reaches a command's output or an exception's traceback."""

import traceback

from typer.testing import Result

from tests.support.cli_harness import assert_hidden

# Shaped like Slack's tokens and cookie, because Slack's suite plants the same
# values; shared code and the fake treat every value as opaque text.
TOKEN = "xoxp-private-token-never-print"
COOKIE = "xoxd-private-cookie-never-print"
# Saved before a test signs in again, or by another workspace.
OLD_TOKEN = "xoxp-private-old-token-never-print"
OTHER_TOKEN = "xoxp-private-other-token-never-print"
UNINSTALLED_PROVIDER_TOKEN = "private-archived-provider-secret"
# A rotating sign-in's refresh token, and an app's client secret.
REFRESH_TOKEN = "xoxe-1-private-refresh-token-never-print"
CLIENT_SECRET = "private-client-secret-never-print"
# An app sign-in's single-use authorization code, and the access token a
# rotating sign-in receives for it.
AUTHORIZATION_CODE = "private-one-use-code"
ROTATING_TOKEN = "xoxe.xoxp-private-rotating-token"
CREDENTIALS = (
    TOKEN,
    COOKIE,
    OLD_TOKEN,
    OTHER_TOKEN,
    UNINSTALLED_PROVIDER_TOKEN,
    REFRESH_TOKEN,
    CLIENT_SECRET,
    AUTHORIZATION_CODE,
    ROTATING_TOKEN,
)

# Message text, file names, and reacted messages' text are as private as
# credentials; only --verbose shows them.
MESSAGE_TEXT = "A message to review before cleanup."
PRIVATE_FILE_NAME = "private-quarterly-report.pdf"
REACTED_TEXT = "private reacted message body"
CONTENT = (MESSAGE_TEXT, PRIVATE_FILE_NAME, REACTED_TEXT)


def assert_private(result: Result, *, verbose: bool = False) -> None:
    """No credential and no traceback; private content only with --verbose."""
    assert_hidden(result, values=(*CREDENTIALS, *(() if verbose else CONTENT)))


def assert_sanitized(error: BaseException, *values: str) -> None:
    """No credential and none of ``values`` appear anywhere in the traceback."""
    rendered = "".join(traceback.format_exception(error))
    for value in (*CREDENTIALS, *values):
        assert value not in rendered
