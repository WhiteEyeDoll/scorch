"""Factory and authentication registration owned by the Slack integration."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from scorch.errors import RefusedInputError
from scorch.providers.base import ChatProvider
from scorch.providers.registration import Registration
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    SignInMethod,
)
from scorch.providers.slack import oauth
from scorch.providers.slack.errors import adapter_error
from scorch.providers.slack.provider import SlackProvider
from scorch.providers.slack.selector_help import SELECTOR_HELP
from scorch.providers.slack.session import SlackCredentials, open_client
from scorch.providers.values import credential_text, optional_credential_text


@asynccontextmanager
async def _open(
    credentials: SlackCredentials, timeout: float
) -> AsyncGenerator[ChatProvider]:
    async with open_client(credentials, timeout=timeout) as client:
        yield SlackProvider(client)


def validate_credentials(credentials: Mapping[str, str]) -> SlackCredentials:
    """The token and the ``d`` cookie the saved credentials hold, checked."""
    token = credential_text(credentials, "token")
    cookie = optional_credential_text(credentials, "cookie")
    # A semicolon would start another cookie in the Cookie header.
    if cookie is not None and ";" in cookie:
        raise RefusedInputError(
            "The cookie must be the raw d cookie value, not a Cookie header."
        )
    if _browser_token(token) and cookie is None:
        raise RefusedInputError(
            "A Slack browser-session token (xoxc-) needs its matching d cookie."
        )
    # A bot token acts as the app, so it can neither find nor change the
    # user's own messages; auth.test refuses one without this prefix. The
    # refusal is the input's, worded and coded as auth.test's is.
    if token.startswith("xoxb-"):
        raise RefusedInputError(str(adapter_error("bot_token_unsupported")))
    return SlackCredentials(token=token, cookie=cookie)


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
