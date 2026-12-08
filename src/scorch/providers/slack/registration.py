"""Factory and authentication registration owned by the Slack integration."""

from collections.abc import AsyncGenerator, Awaitable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from pydantic import Field

from scorch.errors import ChatError, RefusedInputError
from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.registration import Registration
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    SignInMethod,
)
from scorch.providers.slack import oauth
from scorch.providers.slack.errors import adapter_error, transport_failure
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.selector_help import SELECTOR_HELP
from scorch.providers.slack.session import open_client
from scorch.values import has_controls


async def _sanitized[T](operation: Awaitable[T]) -> T:
    """Translate a session entry or exit failure, which may contain credentials."""
    try:
        return await operation
    except ChatError:
        raise
    except Exception as error:  # noqa: BLE001 - Sanitization boundary: session failures may contain credentials.
        raise transport_failure(error) from None


class SessionCredentials(Record):
    """What a Slack session sends: the token, and the ``d`` cookie a browser
    token needs, None when there is none; both kept out of the repr."""

    token: str = Field(repr=False)
    cookie: str | None = Field(default=None, repr=False)


@asynccontextmanager
async def _open(
    credentials: SessionCredentials, timeout: float
) -> AsyncGenerator[ChatProvider]:
    session = open_client(credentials.token, cookie=credentials.cookie, timeout=timeout)
    client = await _sanitized(session.__aenter__())
    try:
        yield SlackProvider(client)
    finally:
        # Only the session's own failures are sanitized here. Exceptions raised
        # by the consumer propagate unchanged; the CLI sanitizes its own output.
        await _sanitized(session.__aexit__(None, None, None))


def validate_credentials(credentials: Mapping[str, str]) -> SessionCredentials:
    """The token and the ``d`` cookie the saved credentials hold, checked."""
    token = credentials.get("token")
    if not isinstance(token, str) or has_controls(token):
        raise RefusedInputError("Credentials must contain a nonempty valid token.")
    cookie = credentials.get("cookie")
    # A semicolon would start another cookie in the Cookie header.
    if "cookie" in credentials and (
        not isinstance(cookie, str) or has_controls(cookie) or ";" in cookie
    ):
        raise RefusedInputError(
            "The cookie must be the raw d cookie value, not a Cookie header."
        )
    token = token.strip()
    cookie = (cookie.strip() or None) if isinstance(cookie, str) else None
    if not token or (_browser_token(token) and cookie is None):
        raise RefusedInputError(
            "Invalid Slack credentials; browser tokens require a matching d cookie."
        )
    # A bot token acts as the app, so it can neither find nor change the
    # user's own messages; auth.test refuses one without this prefix.
    if token.startswith("xoxb-"):
        raise adapter_error("bot_token_unsupported")
    return SessionCredentials(token=token, cookie=cookie)


def create(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[ChatProvider]:
    """The registry's factory; the registry has validated ``timeout``."""
    return _open(validate_credentials(credentials), timeout)


def _browser_token(token: str) -> bool:
    """A browser-session token (``xoxc-``), which needs its matching ``d`` cookie."""
    return token.startswith("xoxc-")


# What the registry adds for Slack.
REGISTRATION = Registration(
    name="slack",
    display_name="Slack",
    provider_class=SlackProvider,
    factory=create,
    selector_help=SELECTOR_HELP,
    platform_limits=(
        (
            "A set or pattern can cover hundreds of channels, and a run then "
            "takes longer than for a few names or IDs; narrow it, or the dates, "
            "to keep runs short."
        ),
        (
            "With a browser session, reactions are found by reading each "
            "channel's history in the date range, which is slow across many "
            "channels; keep the channels few and the dates short."
        ),
        (
            "Archived channels stay in scope, where Slack deletes your messages "
            "but refuses to edit them; exclude set:archived to leave them out."
        ),
    ),
    sign_in=(
        SignInMethod(
            name="app",
            summary=(
                "Approve Scorch's Slack app in a browser; the sign-in renews "
                "itself, and Slack supports it."
            ),
            flow=BrowserApproval(
                fields=(
                    CredentialField(
                        key="client_id", label="Slack app client ID", secret=False
                    ),
                    CredentialField(
                        key="redirect_uri",
                        label="Registered localhost redirect URI",
                        required=False,
                        secret=False,
                    ),
                ),
                authorize=oauth.authorize,
                start_pasted=oauth.PastedAuthorization,
                refresh=oauth.refresh,
            ),
        ),
        SignInMethod(
            name="browser-session",
            summary=(
                "Paste the token (xoxc-) and d cookie a Slack web browser session "
                "uses; it needs no app, but Slack does not support this use."
            ),
            flow=EnteredValues(
                fields=(
                    CredentialField(
                        key="token", label="Browser session token (xoxc-…)"
                    ),
                    CredentialField(
                        key="cookie",
                        label="Browser session cookie: the value of the d cookie "
                        "(xoxd-…)",
                    ),
                )
            ),
        ),
    ),
)
