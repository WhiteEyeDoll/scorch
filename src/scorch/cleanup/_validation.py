"""The local checks every engine makes before its first provider call.

They raise ``ChatError`` with a message safe to show. Library callers can pass
anything past the type checker, so each check accepts any object.
"""

from collections.abc import Callable, Sequence
from typing import TypeAliasType, cast

from pydantic import BaseModel, ValidationError
from pydantic_core import PydanticSerializationError

from scorch.cleanup.models import ItemNoun
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.models import TimeBounds
from scorch.providers.values import channel_references
from scorch.values import Choice


class DiscoveryArguments(Record):
    """A discovery's arguments once checked: the references are passed to the
    provider as given, and the bounds were revalidated."""

    include: tuple[str, ...]
    exclude: tuple[str, ...]
    bounds: TimeBounds


def _references(value: object) -> tuple[str, ...] | None:
    """``value`` as a tuple of nonempty strings, as given, or None: the
    provider receives the references as the caller wrote them."""
    if channel_references(value) is None:
        return None
    return tuple(cast("Sequence[str]", value))


def checked_arguments(
    include: object, exclude: object, bounds: object, *, noun: ItemNoun | None
) -> DiscoveryArguments:
    """The checked arguments of a discovery of the user's ``noun``s.

    ``noun`` is None for a discovery that needs no inclusion (orphaned
    files); its caller refuses one it does not take.
    """
    included = _references(include)
    if included is None:
        raise ChatError("Channel inclusions must be a sequence of nonempty strings.")
    if noun is not None and not included:
        raise ChatError(f"A {noun} cleanup needs at least one inclusion.")
    excluded = _references(exclude)
    if excluded is None:
        raise ChatError("Channel exclusions must be a sequence of nonempty strings.")
    if not isinstance(bounds, TimeBounds):
        raise ChatError("Cleanup bounds must be TimeBounds.")
    # Discovery must not plan from limits that would have been refused.
    checked = revalidated(
        bounds, TimeBounds, refusal="Invalid cleanup bounds.", explained=True
    )
    return DiscoveryArguments(include=included, exclude=excluded, bounds=checked)


def checked_request[Request: Record](
    request: object,
    model: type[Request],
    *,
    noun: ItemNoun,
    check: Callable[[Request], object],
) -> Request:
    """``request`` rebuilt through ``model``, the request a discovery of the
    user's ``noun``s takes, even if a caller built it without validation, or
    ``ChatError``.

    ``check`` refuses, through the subject's ``RefusingChoice``s, a value its
    closed sets do not hold: a rebuild alone would take a ``str`` subclass
    that equals every member for one. The engine then uses the rebuilt
    request, never the caller's object, and the model checks every field
    and the rules across them.
    """
    refusal = f"{noun.capitalize()} cleanup options must be a {model.__name__}."
    if not isinstance(request, model):
        raise ChatError(refusal)
    try:
        # An object made without its fields, such as through ``__new__``,
        # would rebuild as the defaults.
        for name in model.model_fields:
            getattr(request, name)
    except AttributeError:
        raise ChatError(refusal) from None
    check(request)
    return revalidated(request, model, refusal=refusal, explained=True)


def revalidated[Model: BaseModel](
    value: Model, model: type[Model], *, refusal: str, explained: bool = False
) -> Model:
    """``value`` rebuilt through ``model``, even if a caller built it without
    validation (``model_construct``, ``model_copy``), or ``ChatError``.

    The engine's one deliberate model rebuild: what it was handed decides what
    it changes. The refusal is ``refusal``, or with ``explained`` the first
    validation message, which is static because every model hides its input
    from errors. Serializer diagnostics can contain private inputs, so they
    raise ``PydanticSerializationError`` instead of being emitted as warnings,
    and are refused with ``refusal``.
    """
    try:
        return model.model_validate(value.model_dump(mode="python", warnings="error"))
    except ValidationError as error:
        raise ChatError(error.errors()[0]["msg"] if explained else refusal) from None
    except PydanticSerializationError:
        raise ChatError(refusal) from None


def provided[Model: BaseModel](
    value: object, model: type[Model], *, noun: str
) -> Model:
    """A provider's answer rebuilt as exactly ``model``, or ``ChatError``.

    The engine does not own provider code: an answer of another type must not
    surface as a raw error, and a subclass must not bring its own behaviour,
    such as an ``Identity`` that decides by itself whose account it is.
    """
    refusal = f"The provider returned an invalid {noun}."
    if not isinstance(value, model):
        raise ChatError(refusal)
    return revalidated(value, model, refusal=refusal)


def provided_all[Model: BaseModel](
    values: object, model: type[Model], *, noun: str
) -> tuple[Model, ...]:
    """A provider's list of ``model``s, each rebuilt as in ``provided``."""
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ChatError(f"The provider returned an invalid list of {noun}s.")
    return tuple(provided(value, model, noun=noun) for value in values)


class RefusingChoice[Member: str](Choice[Member]):
    """A choice the engine refuses with ``ChatError``, naming its ``label``."""

    def __init__(self, members: TypeAliasType, *, label: str) -> None:
        super().__init__(members)
        self._refusal = f"Unknown {label}; use {self.listed}."

    def checked(self, value: object) -> Member:
        """``value`` as one of the members, or ``ChatError``: a caller can pass
        any value past the type checker."""
        chosen = self.find(value)
        if chosen is None:
            raise ChatError(self._refusal)
        return chosen
