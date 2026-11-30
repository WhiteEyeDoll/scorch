"""Shared registry isolation for provider and CLI fixtures.

The registrations are process-wide, so these helpers are the one place tests
reach the registry's private table: to give each test its own copy, and to
take a registration out so that a test can replace it.
"""

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Never

import pytest

from scorch.providers import registry
from scorch.providers.registration import ProviderFactory, Registration
from scorch.providers.registry import register_provider
from scorch.providers.selector_help import SelectorExample
from scorch.providers.sign_in import Grant

# A selector-help example in no provider's syntax, for help a test registers.
PROTECTED_EXAMPLE = SelectorExample(
    description="A protected selection.", include=("!room/one",), exclude=("!room/two",)
)


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the test its own copy of the registrations, restored on teardown."""
    monkeypatch.setattr(registry, "_registrations", dict(registry._registrations))


def register_builtins(
    monkeypatch: pytest.MonkeyPatch, builtins: Sequence[Registration]
) -> None:
    """Register ``builtins`` as the shipped providers, into an empty registry."""
    monkeypatch.setattr(registry, "_registrations", {})
    monkeypatch.setattr(registry, "_BUILTINS", tuple(builtins))
    registry._register_builtins()


def unregister(name: str) -> None:
    """Remove a registration; only inside ``isolated_registry``."""
    del registry._registrations[name]


def reregister(name: str, replacement: Registration) -> None:
    """Replace ``name``'s registration; only inside ``isolated_registry``."""
    unregister(name)
    register_provider(replacement)


def replace_factory(name: str, factory: ProviderFactory) -> None:
    """Register ``factory`` under ``name``, keeping the registered metadata.

    Only inside ``isolated_registry``.
    """
    reregister(
        name, registry.registration_of(name).model_copy(update={"factory": factory})
    )


def unreachable_factory(credentials: Mapping[str, str], timeout: float) -> Never:
    """A provider factory for registrations that must never construct a provider."""
    pytest.fail("This test must not construct a provider")


async def unreachable_authorize(settings: Mapping[str, str], timeout: float) -> Never:
    """A browser sign-in hook for registrations that must never sign in."""
    pytest.fail("This test must not start browser authentication")


async def unreachable_refresh(grant: Grant, timeout: float) -> Never:
    """A renewal hook for registrations that must never renew."""
    pytest.fail("This test must not renew credentials")


@asynccontextmanager
async def recording[T](opened: T, events: list[str]) -> AsyncGenerator[T]:
    """A factory's context handing out ``opened``, recording its entry and exit."""
    events.append("enter")
    try:
        yield opened
    finally:
        events.append("exit")
