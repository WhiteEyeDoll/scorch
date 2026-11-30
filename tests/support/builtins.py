"""What the shared suites learn about each built-in provider.

Each built-in provider's own test support module, ``tests/support/<name>.py``,
defines ``PROFILE``. The shared suites iterate the built-in registrations and
read those profiles, so adding a provider changes no shared test.
"""

import importlib
from collections.abc import Callable

from scorch.models import Record
from scorch.providers import registry


class ProviderProfile(Record):
    """What shared tests need to know about one built-in provider."""

    # The provider's SDK and transport packages, which the cleanup library must
    # never load.
    sdk_packages: tuple[str, ...]
    # The dotted paths of the SDK methods every request goes through, which
    # suites that must not reach the network replace.
    request_methods: tuple[str, ...]
    # Builds the provider without credentials or network, for conformance.
    offline: Callable[[], object]


def builtin_names() -> tuple[str, ...]:
    """The built-in providers, as the registry registers them."""
    return tuple(builtin.name for builtin in registry._BUILTINS)


def package(name: str) -> str:
    """The built-in provider's package, from the module of its factory."""
    (builtin,) = [entry for entry in registry._BUILTINS if entry.name == name]
    parts = builtin.factory.__module__.split(".")
    assert parts[:2] == ["scorch", "providers"], parts
    assert len(parts) > 2, parts
    return ".".join(parts[:3])


def profile(name: str) -> ProviderProfile:
    """The built-in provider's profile, from ``tests/support/<name>.py``."""
    found = importlib.import_module(f"tests.support.{name}").PROFILE
    assert isinstance(found, ProviderProfile), name
    return found


def provider_modules() -> tuple[str, ...]:
    """Every built-in provider's package and SDK packages, which shared code
    reaches only through the registry."""
    return tuple(
        module
        for name in builtin_names()
        for module in (package(name), *profile(name).sdk_packages)
    )
