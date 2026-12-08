"""Zulip's factory and registration."""

from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from scorch.errors import RefusedInputError
from scorch.providers.base import ChatProvider
from scorch.providers.registration import Registration
from scorch.providers.sign_in import CredentialField, EnteredValues, SignInMethod
from scorch.providers.values import credential_text, optional_credential_text
from scorch.providers.zulip.provider import ZulipProvider
from scorch.providers.zulip.selector_help import SELECTOR_HELP
from scorch.providers.zulip.session import ZulipCredentials, open_client


def _site(value: str) -> str:
    """The organisation's ``https`` address, with nothing but its host and
    port: Zulip serves an organisation at the root of its address."""
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        parts, port = None, None
    if (
        parts is None
        or parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise RefusedInputError(
            "The Zulip server address must be the organization's https:// "
            "address, such as https://chat.example.com."
        )
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"https://{host}" + (f":{port}" if port is not None else "")


def validate_credentials(credentials: Mapping[str, str]) -> ZulipCredentials:
    """The credentials, checked without any request or file read."""
    email = credential_text(credentials, "email")
    api_key = credential_text(credentials, "api_key")
    if "@" not in email or any(character.isspace() for character in api_key):
        raise RefusedInputError("Invalid Zulip email or API key.")
    ca_file = optional_credential_text(credentials, "ca_file")
    path = None if ca_file is None else Path(ca_file).expanduser()
    if path is not None and not path.is_absolute():
        raise RefusedInputError("The Zulip CA certificate file needs a full path.")
    return ZulipCredentials(
        site=_site(credential_text(credentials, "site")),
        email=email,
        api_key=api_key,
        ca_file=path,
    )


@asynccontextmanager
async def _open(
    credentials: ZulipCredentials, timeout: float
) -> AsyncGenerator[ChatProvider]:
    async with open_client(credentials, timeout=timeout) as client:
        yield ZulipProvider(client)


def create(
    credentials: Mapping[str, str], timeout: float
) -> AbstractAsyncContextManager[ChatProvider]:
    """The registry's factory; the registry has validated ``timeout``."""
    return _open(validate_credentials(credentials), timeout)


# What the API-key sign-in asks for.
_API_KEY_FIELDS = (
    CredentialField(
        key="site",
        label="Zulip organization address, such as https://chat.example.com",
        secret=False,
    ),
    CredentialField(key="email", label="Your Zulip login email", secret=False),
    CredentialField(
        key="api_key",
        label="Your Zulip API key (Personal settings, Account & privacy)",
    ),
    CredentialField(
        key="ca_file",
        label="CA certificate file for a self-hosted server, as a full path",
        required=False,
        secret=False,
    ),
)

REGISTRATION = Registration(
    name="zulip",
    display_name="Zulip",
    provider_class=ZulipProvider,
    factory=create,
    selector_help=SELECTOR_HELP,
    platform_limits=(
        (
            "Direct messages have no listing: their sets read your whole direct "
            "message history, which takes longer than naming one."
        ),
        (
            "Archived channels stay in scope. Uploads linked there can still be "
            "deleted, but Zulip refuses to delete or edit messages there and to "
            "remove reactions, so those are counted as not eligible; excluding "
            "set:archived skips them."
        ),
    ),
    sign_in=(
        SignInMethod(
            name="api-key",
            summary=(
                "Paste your account's API key, from Personal settings, Account & "
                "privacy; it is not renewed."
            ),
            flow=EnteredValues(fields=_API_KEY_FIELDS),
        ),
    ),
)
