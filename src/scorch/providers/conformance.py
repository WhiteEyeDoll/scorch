"""Whether a provider is what it declares: its name, capabilities, and
limitations read safely, and its methods callable the way Scorch calls them.

Providers are pluggable through the public registry, so each check here reads
a provider as an untyped object and never lets its errors through.
"""

import inspect
from collections.abc import Sequence
from functools import partial
from inspect import Parameter, Signature
from typing import TypeIs, get_protocol_members

from pydantic import TypeAdapter, ValidationError

from scorch.models import STRICT_ADAPTER_CONFIG
from scorch.providers.capabilities import (
    CHANGE_PROTOCOLS,
    CHANGE_SUBJECTS,
    SUBJECT_LISTERS,
    ProviderCapability,
)
from scorch.providers.models import Limitation, ProviderName, SubjectName
from scorch.values import Choice

_POSITIONAL = (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD)
_CAPABILITIES = Choice[ProviderCapability](ProviderCapability)
_NAME = TypeAdapter[str](ProviderName, config=STRICT_ADAPTER_CONFIG)

# The refusal of capabilities that are malformed or cannot be read.
INVALID_CAPABILITIES = "Invalid provider capabilities."
# The refusal of limitations that are malformed or cannot be read.
INVALID_LIMITATIONS = "Invalid provider limitations."


def declared_name(provider: object) -> ProviderName | None:
    """``provider``'s name; None when it is not a provider name or cannot be
    read."""
    try:
        name = getattr(provider, "name")  # noqa: B009 - Typed as object.
    except Exception:  # noqa: BLE001 - Sanitization boundary: provider metadata may raise private errors.
        return None
    try:
        return _NAME.validate_python(name)
    except ValidationError:
        return None


def declared_capabilities(provider: object) -> frozenset[ProviderCapability] | None:
    """``provider``'s declared capabilities, each read as its
    ``ProviderCapability``; None when they are not a ``frozenset`` of members
    or cannot be read.

    Providers are pluggable through the public registry, so a broken one must
    not leak a private error or pass off malformed metadata as a declaration.
    """
    # The members as Scorch spells them, never the provider's own objects.
    members: set[ProviderCapability] = set()
    try:
        capabilities = getattr(provider, "capabilities")  # noqa: B009 - Typed as object.
        if not isinstance(capabilities, frozenset):
            return None
        # A frozenset subclass can raise while it is iterated.
        for capability in capabilities:
            member = _CAPABILITIES.find(capability)
            if member is None:
                return None
            members.add(member)
    except Exception:  # noqa: BLE001 - Sanitization boundary: provider metadata may raise private errors.
        return None
    return frozenset(members)


def declared_limitations(provider: object) -> tuple[Limitation, ...] | None:
    """``provider``'s declared limitations, ``()`` when it declares none; None
    when they are not a tuple of ``Limitation`` records or cannot be read.

    Every provider declares them, so a missing attribute, or one whose
    property raises, cannot be read and is not "none". A malformed
    declaration is refused rather than read as none, because a limitation can
    be a warning the user must see before a change.
    """
    try:
        limitations = getattr(provider, "limitations")  # noqa: B009 - Typed as object.
        if not isinstance(limitations, tuple):
            return None
        # A tuple subclass can raise while it is iterated; the copy is a
        # plain tuple of the records themselves.
        declared = tuple(limitations)
    except Exception:  # noqa: BLE001 - Sanitization boundary: provider metadata may raise private errors.
        return None
    if any(not isinstance(limitation, Limitation) for limitation in declared):
        return None
    return declared


def implements(provider: object, capability: ProviderCapability) -> bool:
    """Whether ``provider`` implements ``capability``'s protocol (``conforms``)."""
    return conforms(provider, CHANGE_PROTOCOLS[capability])


def supported_changes(
    provider_class: type,
) -> dict[SubjectName, frozenset[ProviderCapability]]:
    """The changes ``provider_class`` declares and implements, by subject, for
    each subject whose items it can list, which a preview needs; a subject it
    cannot list is left out, and one it can only preview has none.

    Read from the class, so no provider is constructed; the registry refuses
    a provider whose declaration differs from its class's.
    """
    declared = declared_capabilities(provider_class) or frozenset()
    supported: dict[SubjectName, frozenset[ProviderCapability]] = {}
    for subject, lister in SUBJECT_LISTERS.items():
        changes = frozenset(
            capability
            for capability in declared
            if CHANGE_SUBJECTS[capability] == subject
            and _conforms(provider_class, CHANGE_PROTOCOLS[capability], unbound=True)
        )
        if _conforms(provider_class, lister, unbound=True):
            supported[subject] = changes
    return supported


def conforms[P](provider: object, protocol: type[P]) -> TypeIs[P]:
    """Whether ``provider`` has each method of ``protocol``, callable the way
    Scorch calls it.

    Runtime protocols check only that a name exists. Each method must also be a
    coroutine function that accepts the protocol's parameters, both all of them
    and only the required ones: the positional ones by position, the
    keyword-only ones by name. Extra parameters with defaults, ``*args``, and
    ``**kwargs`` are accepted. Annotations are not compared; the type checker
    compares them for typed code. A method whose signature cannot be read does
    not conform. Attributes are not checked here.
    """
    return _conforms(provider, protocol, unbound=False)


def _conforms(target: object, protocol: type, *, unbound: bool) -> bool:
    """``conforms`` for a provider, or, ``unbound``, for its class, whose
    methods take the instance first."""
    try:
        return all(
            _conforming(
                getattr(target, name, None),
                _parameters(protocol, name),
                unbound=unbound,
            )
            for name in get_protocol_members(protocol)
            if inspect.isfunction(getattr(protocol, name, None))
        )
    except Exception:  # noqa: BLE001 - Sanitization boundary: provider descriptors may raise private errors.
        return False


def not_implemented_message(protocol: type) -> str:
    """The refusal of a provider that does not conform to ``protocol``."""
    return f"This provider does not support the {protocol.__name__} interface."


def _parameters(protocol: type, name: str) -> list[Parameter]:
    """The parameters of ``protocol``'s method ``name``, without ``self``."""
    return list(inspect.signature(getattr(protocol, name)).parameters.values())[1:]


def _conforming(
    method: object, expected: Sequence[Parameter], *, unbound: bool
) -> bool:
    if not inspect.iscoroutinefunction(method):
        return False
    # A class's method is called on an instance, which fills its first
    # parameter.
    actual = inspect.signature(partial(method, None) if unbound else method)
    required = [
        parameter for parameter in expected if parameter.default is Parameter.empty
    ]
    return _binds(actual, expected) and _binds(actual, required)


def _binds(signature: Signature, parameters: Sequence[Parameter]) -> bool:
    """Whether a call passing ``parameters`` binds to ``signature``."""
    positional = [object() for parameter in parameters if parameter.kind in _POSITIONAL]
    keywords = {
        parameter.name: object()
        for parameter in parameters
        if parameter.kind is Parameter.KEYWORD_ONLY
    }
    try:
        signature.bind(*positional, **keywords)
    except TypeError:
        return False
    return True
