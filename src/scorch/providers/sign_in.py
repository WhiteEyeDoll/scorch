"""The sign-in contract between a provider and the CLI.

A provider declares what a manual sign-in asks for and, optionally, its
browser sign-in hooks; both produce a ``Grant``. Kept apart from the registry,
which registers the shipped providers on import, so a provider's sign-in code
can import these records first.
"""

from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Protocol

from pydantic import Field, InstanceOf

from scorch.models import Record
from scorch.providers.models import Credentials, Identity, UtcTimestamp
from scorch.values import DisplayText, unique_by


class CredentialField(Record):
    """One value a provider asks for when credentials are entered by hand.

    ``prompt_when`` makes a field conditional: it receives the values entered
    so far and says whether this one applies. A field that does not apply is
    neither asked for nor required, and a stale saved value is dropped.
    """

    key: DisplayText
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
    """One browser sign-in approved on another device (``auth --no-browser``).

    ``url`` is the approval link to show, ``redirect_uri`` the address the
    browser will be sent to, and ``valid_for`` how many seconds the attempt
    lasts. ``check(pasted)`` runs synchronously, so the CLI prompts outside the
    event loop: it returns None once the pasted address is usable, a safe hint
    to show before asking again, or raises ``ChatError`` when the attempt must
    end. ``finish(timeout)`` then exchanges it for credentials, once. The
    provider never prints or prompts.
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
    in, if it did; the CLI refuses a grant whose account differs from the one
    ``get_identity`` then reports.
    """

    credentials: Credentials = Field(repr=False)
    expires_at: UtcTimestamp | None = None
    identity: Identity | None = None


class BrowserAuth(Record):
    """A provider's browser sign-in: app fields to ask for, then the hooks.

    ``authorize`` receives the entered ``fields`` (app settings such as a
    client ID) and returns a grant whose credentials keep any of them a later
    sign-in or renewal needs. ``refresh`` is awaited before every later
    command with the saved grant, ``identity`` being the recorded account; it
    returns the grant unchanged until a renewal is due, then the renewed one
    for the same account. ``start_pasted`` is optional: providers that can
    finish sign-in from a pasted redirect address support ``auth --no-browser``.
    """

    fields: CredentialFields
    authorize: Callable[[Mapping[str, str], float], Awaitable[Grant]]
    refresh: Callable[[Grant, float], Awaitable[Grant]]
    start_pasted: Callable[[Mapping[str, str]], PastedSignIn] | None = None
