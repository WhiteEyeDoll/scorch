"""``conforms`` checks that each protocol method is callable the way Scorch calls it.

Each case builds a provider whose methods all match their protocol except one,
whose signature is changed as the case says.
"""

import inspect
from collections.abc import Callable
from inspect import Parameter, Signature

import pytest

from scorch.providers.conformance import conforms
from tests.support.protocols import PROTOCOLS


def _methods(protocol: type) -> list[str]:
    return sorted(
        name
        for name in vars(protocol)
        if not name.startswith("_") and inspect.isfunction(vars(protocol)[name])
    )


def _parameters(protocol: type, name: str) -> list[Parameter]:
    """The method's parameters, without ``self``."""
    return list(inspect.signature(getattr(protocol, name)).parameters.values())[1:]


def _cases(where: Callable[[list[Parameter]], bool]) -> list[object]:
    """Each protocol method whose parameters satisfy ``where``."""
    return [
        pytest.param(protocol, name, id=f"{protocol.__name__}.{name}")
        for protocol in PROTOCOLS
        for name in _methods(protocol)
        if where(_parameters(protocol, name))
    ]


METHODS = _cases(lambda parameters: True)
WITH_PARAMETERS = _cases(bool)
WITH_KEYWORDS = _cases(
    lambda parameters: any(p.kind is Parameter.KEYWORD_ONLY for p in parameters)
)
WITH_POSITIONALS = _cases(
    lambda parameters: any(p.kind is not Parameter.KEYWORD_ONLY for p in parameters)
)


def _method(signature: object, *, sync: bool = False) -> Callable[..., object]:
    """A method that reports ``signature`` as its own."""
    if sync:

        def method(*args: object, **kwargs: object) -> None:
            return None

    else:

        async def method(*args: object, **kwargs: object) -> None:
            return None

    method.__dict__["__signature__"] = signature
    return method


def _provider(
    protocol: type, name: str, signature: object, *, sync: bool = False
) -> object:
    members = {
        other: _method(inspect.signature(getattr(protocol, other)))
        for other in _methods(protocol)
    }
    members[name] = _method(signature, sync=sync)
    return type("Provider", (), members)()


def _declared(protocol: type, name: str) -> Signature:
    return inspect.signature(getattr(protocol, name))


def _with(signature: Signature, parameters: list[Parameter]) -> Signature:
    return signature.replace(parameters=parameters)


def _keyword(name: str, *, default: object = Parameter.empty) -> Parameter:
    return Parameter(name, Parameter.KEYWORD_ONLY, default=default)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_method_as_declared_conforms(protocol, name):
    assert conforms(_provider(protocol, name, _declared(protocol, name)), protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_an_extra_parameter_with_a_default_conforms(protocol, name):
    declared = _declared(protocol, name)
    extra = _keyword("extra", default=None)
    widened = _with(declared, [*declared.parameters.values(), extra])
    assert conforms(_provider(protocol, name, widened), protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_method_taking_anything_conforms(protocol, name):
    anything = Signature(
        [
            Parameter("self", Parameter.POSITIONAL_ONLY),
            Parameter("args", Parameter.VAR_POSITIONAL),
            Parameter("kwargs", Parameter.VAR_KEYWORD),
        ]
    )
    assert conforms(_provider(protocol, name, anything), protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_an_extra_required_parameter_does_not_conform(protocol, name):
    declared = _declared(protocol, name)
    extra = _keyword("extra")
    narrowed = _with(declared, [*declared.parameters.values(), extra])
    assert not conforms(_provider(protocol, name, narrowed), protocol)


@pytest.mark.parametrize(("protocol", "name"), WITH_PARAMETERS)
def test_a_missing_parameter_does_not_conform(protocol, name):
    declared = _declared(protocol, name)
    parameters = list(declared.parameters.values())
    missing = _with(declared, parameters[:-1])
    assert not conforms(_provider(protocol, name, missing), protocol)


@pytest.mark.parametrize(("protocol", "name"), WITH_KEYWORDS)
def test_a_renamed_keyword_does_not_conform(protocol, name):
    declared = _declared(protocol, name)
    parameters = list(declared.parameters.values())
    keywords = [p for p in parameters if p.kind is Parameter.KEYWORD_ONLY]
    renamed = [
        p.replace(name=f"{p.name}_renamed") if p is keywords[-1] else p
        for p in parameters
    ]
    assert not conforms(_provider(protocol, name, _with(declared, renamed)), protocol)


@pytest.mark.parametrize(("protocol", "name"), WITH_POSITIONALS)
def test_a_positional_parameter_made_keyword_only_does_not_conform(protocol, name):
    declared = _declared(protocol, name)
    self, *parameters = declared.parameters.values()
    keywords = [p.replace(kind=Parameter.KEYWORD_ONLY) for p in parameters]
    moved = _with(declared, [self, *keywords])
    assert not conforms(_provider(protocol, name, moved), protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_synchronous_method_does_not_conform(protocol, name):
    provider = _provider(protocol, name, _declared(protocol, name), sync=True)
    assert not conforms(provider, protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_method_whose_signature_cannot_be_read_does_not_conform(protocol, name):
    assert not conforms(_provider(protocol, name, "unreadable"), protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_missing_method_does_not_conform(protocol, name):
    provider = _provider(protocol, name, _declared(protocol, name))
    setattr(type(provider), name, None)
    assert not conforms(provider, protocol)


@pytest.mark.parametrize(("protocol", "name"), METHODS)
def test_a_method_that_raises_when_looked_up_does_not_conform(protocol, name):
    provider = _provider(protocol, name, _declared(protocol, name))

    def broken(self: object) -> object:
        raise RuntimeError("private details")

    setattr(type(provider), name, property(broken))
    assert not conforms(provider, protocol)
