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
from scorch.providers.registration import ProviderFactory
from scorch.providers.selector_help import SelectorHelp, SelectorSet
from scorch.providers.sign_in import (
    BrowserApproval,
    CredentialField,
    EnteredValues,
    SignInMethod,
)
from scorch.values import has_controls
from tests.support.registry import PROTECTED_EXAMPLE, build_registration, unregister

FAKE: ProviderName = "fake"
# The fake's sign-in methods: an approval in the browser, and a typed token.
APP_METHOD = "app"
TOKEN_METHOD = "token"

# A token, and a cookie that only some sign-ins have.
FAKE_FIELDS = (
    CredentialField(key="token", label="Access token"),
    CredentialField(key="cookie", label="Session cookie", required=False),
)

DISPLAY_NAME = "Fake service"
SELECTOR_HELP = SelectorHelp(
    literals="Room names such as general, or room IDs such as C1.",
    patterns="Use * to match whole room names, such as project-*.",
    sets=(SelectorSet(selector="rooms:all", description="Every room you can read."),),
    examples=(PROTECTED_EXAMPLE,),
)
PLATFORM_LIMITS = ("The fake service keeps no history beyond its rooms.",)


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
    provider_class: type,
    name: ProviderName = FAKE,
    fields: tuple[CredentialField, ...] = FAKE_FIELDS,
    approval: BrowserApproval | None = None,
    selector_help: SelectorHelp | None = SELECTOR_HELP,
    display_name: str = DISPLAY_NAME,
    platform_limits: tuple[str, ...] = PLATFORM_LIMITS,
) -> None:
    """Register ``factory``, which opens ``provider_class`` providers, with
    the fake's metadata unless told otherwise, in place of any registration
    under ``name`` earlier in the test.

    Its sign-in methods are ``app``, an approval in the browser, when
    ``approval`` is given, then ``token``, ``fields`` typed at prompts, when
    there are any; the first is the default, and with neither it has none.
    Only inside ``isolated_registry``. ``name`` registers the same fake under
    another name, for a test of several providers.
    """
    if name in registry.provider_names():
        unregister(name)
    methods = (
        *(
            ()
            if approval is None
            else (
                SignInMethod(
                    name=APP_METHOD, summary="Approve the app.", flow=approval
                ),
            )
        ),
        *(
            (
                SignInMethod(
                    name=TOKEN_METHOD,
                    summary="Paste the access token.",
                    flow=EnteredValues(fields=fields),
                ),
            )
            if fields
            else ()
        ),
    )
    registry.register_provider(
        build_registration(
            name,
            provider_class,
            display_name=display_name,
            factory=factory,
            sign_in=methods,
            selector_help=selector_help,
            platform_limits=platform_limits,
        )
    )
