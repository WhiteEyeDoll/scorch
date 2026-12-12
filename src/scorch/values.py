"""The shared value rules records are built from: readable text, closed sets
of strings, and order-keeping deduplication.

``scorch.models`` holds the record base these values go into; this module
holds the rules every layer applies to the values themselves.
"""

from collections.abc import Callable, Hashable, Iterable, Sequence
from typing import Annotated, Any, Literal, TypeAliasType, get_args, get_origin

from pydantic import AfterValidator, TypeAdapter, ValidationError

from scorch.models import STRICT_ADAPTER_CONFIG


def has_controls(value: str) -> bool:
    """Whether ``value`` holds a control character: C0, DEL, or C1.

    C1 controls, such as CSI (U+009B), steer some terminals as their escaped
    C0 forms do.
    """
    return any(char < " " or "\x7f" <= char <= "\x9f" for char in value)


def _checked_display_text(value: str) -> str:
    if not value.strip() or not value.isprintable():
        raise ValueError("Display text must be nonblank and printable.")
    return value


# Text a person can read: nonblank and printable, so it can neither break a
# line nor steer a terminal.
DisplayText = Annotated[str, AfterValidator(_checked_display_text)]
_DISPLAY_TEXT = TypeAdapter[str](DisplayText, config=STRICT_ADAPTER_CONFIG)


def readable(value: object) -> str | None:
    """``value`` as ``DisplayText``, or None when it is not text a person can read.

    For what only helps a person, such as a provider's reason for a refusal or
    a label: anything else is dropped rather than failing what holds it.
    """
    try:
        return _DISPLAY_TEXT.validate_python(value)
    except ValidationError:
        return None


def prose_list(values: Sequence[str], *, conjunction: Literal["and", "or"]) -> str:
    """``values`` in a sentence: "a or b", or "a, b, or c", or with "and"."""
    *rest, last = values
    if len(rest) > 1:
        return f"{', '.join(rest)}, {conjunction} {last}"
    return f" {conjunction} ".join(values)


def _members(literal: object) -> tuple[Any, ...]:
    """The strings of a ``Literal``, or of a union of them and of aliases of
    such unions, in order."""
    if isinstance(literal, TypeAliasType):
        return _members(literal.__value__)
    if get_origin(literal) is Literal:
        return get_args(literal)
    return tuple(member for part in get_args(literal) for member in _members(part))


class Choice[Member: str]:
    """One value of a ``type X = Literal[...]`` alias, read from the alias, so
    no check or message can drift from the type. The alias may also join
    such literals and aliases of them, as ``Literal[...] | Other``.

    ``values`` are the members in order and ``listed`` names them as prose
    (``a, b, or c``); a caller words its own refusal around them. The one
    place a Literal's members are read: tests/test_conventions.py refuses
    ``get_args`` anywhere else. An ordinary class: it holds a
    ``TypeAdapter``, which a record cannot.
    """

    def __init__(self, members: TypeAliasType) -> None:
        literal = members.__value__
        self.values: tuple[Member, ...] = _members(literal)
        self.listed = prose_list(self.values, conjunction="or")
        self._adapter = TypeAdapter[Member](literal, config=STRICT_ADAPTER_CONFIG)

    def find(self, value: object) -> Member | None:
        """``value`` as one of the members, or None.

        Only a string is a member, read as the plain string it holds: the
        literal check matches by hash and equality, which an object of any
        type can imitate.
        """
        if not isinstance(value, str):
            return None
        try:
            return self._adapter.validate_python(str.__str__(value))
        except ValidationError:
            return None


def unique[T: Hashable](values: Iterable[T]) -> tuple[T, ...]:
    """``values`` without repeats, in first-seen order."""
    return tuple(dict.fromkeys(values))


def unique_by[T](key: Callable[[T], Hashable], refusal: str) -> AfterValidator:
    """A validator for a tuple field that refuses two entries with one ``key``,
    with ``refusal``."""

    def checked(entries: tuple[T, ...]) -> tuple[T, ...]:
        if len({key(entry) for entry in entries}) != len(entries):
            raise ValueError(refusal)
        return entries

    return AfterValidator(checked)
