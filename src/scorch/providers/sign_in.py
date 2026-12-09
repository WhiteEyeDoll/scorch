"""The sign-in contract between a provider and a front end.

A provider declares its sign-in methods: each has a name, a one-line summary,
and a flow of a kind a front end runs, values typed at prompts
(``EnteredValues``) or an approval in the browser (``BrowserApproval``). Both
produce a ``Grant``. Kept apart from the registry, which registers the
shipped providers on import, so a provider's sign-in code can import these
records first.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Protocol

from pydantic import AfterValidator, Field, InstanceOf

from scorch.models import Record
from scorch.providers.models import Credentials, Identity, UtcTimestamp
from scorch.values import DisplayText, unique_by

# A credential value's key: lowercase letters and digits, words joined by
# underscores, such as "client_id"; a front end may name its own input after
# it.
_CREDENTIAL_KEY = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def _credential_key(key: str) -> str:
    if not _CREDENTIAL_KEY.fullmatch(key):
        raise ValueError(
            "A credential key is lowercase letters and digits, starting with a "
            "letter, words joined by underscores."
        )
    return key


type CredentialKey = Annotated[
    str, Field(strict=True, max_length=40), AfterValidator(_credential_key)
]


class CredentialField(Record):
    """One value a provider asks for when credentials are entered by hand.

    ``prompt_when`` makes a field conditional: it receives the values entered
    so far and says whether this one applies. A field that does not apply is
    neither asked for nor required, and a stale saved value is dropped.
    """

    key: CredentialKey
    label: DisplayText
    required: bool = True
    secret: bool = True
    prompt_when: Callable[[Mapping[str, str]], bool] | None = None

    def applies(self, credentials: Mapping[str, str]) -> bool:
        return self.prompt_when is None or self.prompt_when(credentials)


# The fields a sign-in asks for, in order; each key once. Instances only: a
# look-alike object, such as a dict, is refused, as it is for the other
# registered metadata.
CredentialFields = Annotated[
    tuple[InstanceOf[CredentialField], ...],
    unique_by(lambda field: field.key, "Credential field keys must be unique."),
]


class PastedSignIn(Protocol):
    """One browser sign-in approved on another device, whose browser ends on
    an address the person pastes back.

    ``url`` is the approval link to show, ``redirect_uri`` the address the
    browser will be sent to, and ``valid_for`` how many seconds the attempt
    lasts. ``check(pasted)`` runs synchronously, so a front end can prompt
    outside the event loop: it returns None once the pasted address is usable,
    a safe hint to show before asking again, or raises ``ChatError`` when the
    attempt must end. ``finish(timeout)`` then exchanges it for credentials,
    once. The provider never prints or prompts.
    """

    url: str
    redirect_uri: str
    valid_for: float

    def check(self, pasted: str) -> str | None: ...

    async def finish(self, timeout: float) -> Grant: ...


class Grant(Record):
    """What a browser sign-in or a renewal produced.

    ``credentials`` are the provider's own: its factory receives exactly
    these. ``expires_at`` is when the access token stops working, None if it
    never does. ``identity`` is the account the platform named while signing
    in, if it did; a grant whose account differs from the one
    ``get_identity`` then reports is refused.
    """

    credentials: Credentials = Field(repr=False)
    expires_at: UtcTimestamp | None = None
    identity: Identity | None = None


class EnteredValues(Record):
    """A sign-in whose credentials are typed at prompts and saved as they
    are; it is never renewed."""

    fields: Annotated[CredentialFields, Field(min_length=1)]


class BrowserApproval(Record):
    """A sign-in approved in the browser: app fields to ask for, then the hooks.

    ``authorize`` receives the entered ``fields`` (app settings such as a
    client ID) and returns a grant whose credentials keep any of them a later
    sign-in or renewal needs. ``refresh`` is awaited with the saved grant,
    ``identity`` being the recorded account, each time the provider is opened
    with it, such as for a cleanup run; it returns the grant unchanged until a
    renewal is due, then the renewed one for the same account.
    ``start_pasted`` is optional: a provider that can finish sign-in from a
    pasted redirect address lets the approval happen in a browser on another
    device.
    """

    fields: CredentialFields
    authorize: Callable[[Mapping[str, str], float], Awaitable[Grant]]
    refresh: Callable[[Grant, float], Awaitable[Grant]]
    start_pasted: Callable[[Mapping[str, str]], PastedSignIn] | None = None


# A sign-in method's name: lowercase letters and digits, words joined by
# hyphens, such as "browser-session".
_METHOD_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _method_name(name: str) -> str:
    if not _METHOD_NAME.fullmatch(name):
        raise ValueError(
            "A sign-in method's name is lowercase letters and digits, words "
            "joined by hyphens."
        )
    return name


type MethodName = Annotated[
    str, Field(strict=True, max_length=30), AfterValidator(_method_name)
]


class SignInMethod(Record):
    """One way to sign in to a provider: its name, what it is, and its flow.

    ``summary`` states what the method is in the provider's own terms, for
    help; it names no CLI option. A method renews its credentials when its
    flow does: an approval in the browser does, typed values do not.
    """

    name: MethodName
    summary: DisplayText
    flow: InstanceOf[EnteredValues] | InstanceOf[BrowserApproval]

    @property
    def renews(self) -> bool:
        return isinstance(self.flow, BrowserApproval)

    @property
    def approves_elsewhere(self) -> bool:
        """Whether the approval can be given on another device, by pasting
        back the address its browser ends on."""
        return (
            isinstance(self.flow, BrowserApproval)
            and self.flow.start_pasted is not None
        )


# A provider's sign-in methods, the first its default; each name once.
SignInMethods = Annotated[
    tuple[InstanceOf[SignInMethod], ...],
    unique_by(lambda method: method.name, "Sign-in method names must be unique."),
]
