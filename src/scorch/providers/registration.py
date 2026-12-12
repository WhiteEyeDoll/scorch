"""What a provider registers: its name, its factory, and its metadata.

A built-in provider defines one ``Registration`` without importing the
registry, which adds every built-in when it is first imported; any other
provider passes its own to ``register_provider``.
"""

from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager

from pydantic import InstanceOf

from scorch.models import Record
from scorch.providers.base import ChatProvider
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.conformance import supported_changes
from scorch.providers.models import ProviderName, SubjectName
from scorch.providers.selector_help import SelectorHelp
from scorch.providers.sign_in import SignInMethod, SignInMethods
from scorch.values import DisplayText

# Builds a provider from its credentials and a request timeout; it validates
# them without I/O, and the context it returns opens the network resources.
type ProviderFactory = Callable[
    [Mapping[str, str], float], AbstractAsyncContextManager[ChatProvider]
]


class Registration(Record):
    """Everything registered for one provider: its factory and its metadata.

    ``display_name`` is the service's name as people know it, such as
    ``Slack``. ``provider_class`` is the class of the providers ``factory``
    opens, whose protocols say what they can list and change. ``sign_in`` lists the
    provider's sign-in methods, the first its default, and ``selector_help``
    drives an application's channel-syntax help. ``platform_limits`` are what
    to know when running a cleanup, each naming the cleanup it concerns when
    not every one; setup, such as the permissions a sign-in needs, belongs in
    the provider's documents, and what a plan cannot do in the provider's
    limitations, which each plan states. Looking any of them up never calls
    the factory. Built with keyword arguments, it raises
    ``pydantic.ValidationError`` for anything invalid.
    A provider without sign-in methods has its credentials written into
    credentials.yaml by hand.
    """

    name: ProviderName
    display_name: DisplayText
    provider_class: type
    factory: ProviderFactory
    sign_in: SignInMethods = ()
    # Instances only: a look-alike object, such as a dict, is refused.
    selector_help: InstanceOf[SelectorHelp] | None = None
    platform_limits: tuple[DisplayText, ...] = ()

    @property
    def default_method(self) -> SignInMethod | None:
        """The method a sign-in uses unless one is named: the first; None
        for a provider without sign-in methods."""
        return self.sign_in[0] if self.sign_in else None

    def method(self, name: str) -> SignInMethod | None:
        """The sign-in method named ``name``, if the provider has one."""
        return next((method for method in self.sign_in if method.name == name), None)

    def cleanups(self) -> dict[SubjectName, frozenset[ProviderCapability]]:
        """The cleanups the provider supports: each subject it can list, and
        so preview, with the changes it implements for it."""
        return supported_changes(self.provider_class)
