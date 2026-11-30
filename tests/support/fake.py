"""The neutral provider the shared CLI tests register as ``fake``.

The shared suites never lean on a built-in provider's registration: they
register ``fake`` through the public registry API, with credential fields,
local credential checks, and selector help of its own, in no real service's
syntax. Each built-in provider's own registration is tested in its suite.
"""

from collections.abc import Mapping

from scorch.errors import RefusedInputError
from scorch.providers import registry
from scorch.providers.models import ProviderName
from scorch.providers.registration import ProviderFactory, Registration
from scorch.providers.selector_help import SelectorHelp, SelectorSet
from scorch.providers.sign_in import BrowserAuth, CredentialField
from scorch.values import has_controls
from tests.support.registry import PROTECTED_EXAMPLE, unregister

FAKE: ProviderName = "fake"

# A token, and a cookie that only some sign-ins have.
FAKE_FIELDS = (
    CredentialField(key="token", label="Access token"),
    CredentialField(key="cookie", label="Session cookie", required=False),
)

SELECTOR_HELP = SelectorHelp(
    display_name="Fake service",
    literals="Room names such as general, or room IDs such as C1.",
    patterns="Use * to match whole room names, such as project-*.",
    sets=(SelectorSet(selector="rooms:all", description="Every room you can read."),),
    platform_limits=("The fake service keeps no history beyond its rooms.",),
    examples=(PROTECTED_EXAMPLE,),
)


def check_credentials(credentials: Mapping[str, str], timeout: float) -> None:
    """The fake's local checks, which its factory makes before any I/O.

    A nonblank token and an optional cookie, both one line of text; anything
    else is refused without echoing it, as a real factory refuses.
    """
    token = credentials.get("token")
    cookie = credentials.get("cookie", "")
    if not isinstance(token, str) or not token.strip() or has_controls(token):
        raise RefusedInputError("The fake service needs a nonblank one-line token.")
    if not isinstance(cookie, str) or has_controls(cookie):
        raise RefusedInputError("The fake service's cookie must be one line of text.")


def register_fake(
    factory: ProviderFactory,
    *,
    name: ProviderName = FAKE,
    credential_fields: tuple[CredentialField, ...] = FAKE_FIELDS,
    browser_auth: BrowserAuth | None = None,
    selector_help: SelectorHelp | None = SELECTOR_HELP,
) -> None:
    """Register ``factory`` with the fake's metadata unless told otherwise, in
    place of any registration under ``name`` earlier in the test.

    Only inside ``isolated_registry``. ``name`` registers the same fake under
    another name, for a test of several providers.
    """
    if name in registry.provider_names():
        unregister(name)
    registry.register_provider(
        Registration(
            name=name,
            factory=factory,
            credential_fields=credential_fields,
            browser_auth=browser_auth,
            selector_help=selector_help,
        )
    )
