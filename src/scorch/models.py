"""The shared pydantic base that Scorch's records take their configuration from,
and the field types and serialization rules records share.

docs/conventions.md#pydantic explains the rule: models inherit their
configuration from a shared base instead of declaring their own. The rules
for the values inside records live in ``scorch.values``.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    WrapSerializer,
)


class Record(BaseModel):
    """An immutable, strictly validated value.

    Unknown fields are refused, so a misspelled keyword fails instead of being
    dropped, and validation errors never echo the input, which can be private
    message text or a credential.
    """

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", hide_input_in_errors=True
    )


class MutableRecord(Record):
    """A record whose fields change after construction, each assignment
    validated as construction is.

    Only for state that must change while one operation runs; a subclass's
    docstring says why. Everything else is a ``Record``.
    """

    model_config = ConfigDict(
        frozen=False,
        validate_assignment=True,
        strict=True,
        extra="forbid",
        hide_input_in_errors=True,
    )


class Payload(BaseModel):
    """A record of a service's answer: the fields Scorch reads, strictly typed.

    Unlike ``Record``, unknown fields are ignored, because a platform adds
    fields without notice. Each provider subclasses it for its own answers,
    such as Slack's ``SlackPayload``.
    """

    model_config = ConfigDict(
        frozen=True, strict=True, extra="ignore", hide_input_in_errors=True
    )


def _array(value: object) -> object:
    # A JSON array, kept immutable; a strict tuple alone would refuse the list.
    if type(value) is not list:
        raise ValueError("Expected a JSON array.")
    return tuple(value)


# A JSON array in a ``Payload``, as an immutable tuple of its items.
type Array[Item] = Annotated[tuple[Item, ...], BeforeValidator(_array)]


# The configuration of a TypeAdapter over plain types, such as a tuple of
# records or a list of references: strict, input kept out of errors.
STRICT_ADAPTER_CONFIG = ConfigDict(strict=True, hide_input_in_errors=True)


def _read_only[K, V](value: Mapping[K, V]) -> Mapping[K, V]:
    return MappingProxyType(dict(value))


def _as_dict(value: Mapping[object, object], handler: SerializerFunctionWrapHandler):
    return handler(dict(value))


# A map a frozen model can hold: copied when validated, read-only afterwards,
# and serialized as a plain object.
type ReadOnlyMap[K, V] = Annotated[
    Mapping[K, V], AfterValidator(_read_only), WrapSerializer(_as_dict)
]
StringMap = ReadOnlyMap[str, str]


def empty_map[K, V]() -> Mapping[K, V]:
    """The default of a ``ReadOnlyMap`` field, as ``Field(default_factory=empty_map)``.

    A plain default would be deep-copied for each model, which a read-only
    mapping refuses.
    """
    return MappingProxyType({})


# Omission rules for a field serialized only when it is set: ``OMIT_NONE``
# leaves out a value that is not known, ``OMIT_FALSY`` also a false flag, a
# zero count, or an empty collection.
OMIT_NONE = Field(exclude_if=lambda value: value is None)
OMIT_FALSY = Field(exclude_if=lambda value: not value)
