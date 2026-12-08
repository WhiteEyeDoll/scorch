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
from scorch.providers.models import ProviderName
from scorch.providers.selector_help import SelectorHelp
from scorch.providers.sign_in import SignInMethod, SignInMethods

# Builds a provider from its credentials and a request timeout; it validates
# them without I/O, and the context it returns opens the network resources.
type ProviderFactory = Callable[
    [Mapping[str, str], float], AbstractAsyncContextManager[ChatProvider]
]


class Registration(Record):
    """Everything registered for one provider: its factory and its metadata.

    ``sign_in`` lists the provider's sign-in methods, the first its default,
    and ``selector_help`` drives an application's channel-syntax help.
    Looking any of them up never calls the factory. Built with keyword
    arguments, it raises ``pydantic.ValidationError`` for anything invalid.
    A provider without sign-in methods has its credentials written into
    credentials.yaml by hand.
    """

    name: ProviderName
    factory: ProviderFactory
    sign_in: SignInMethods = ()
    # Instances only: a look-alike object, such as a dict, is refused.
    selector_help: InstanceOf[SelectorHelp] | None = None

    def method(self, name: str) -> SignInMethod | None:
        """The sign-in method named ``name``, if the provider has one."""
        return next((method for method in self.sign_in if method.name == name), None)
