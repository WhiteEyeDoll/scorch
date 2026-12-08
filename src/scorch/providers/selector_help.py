"""Static provider-owned descriptions, not selector or permission enforcement.

Each type validates itself on construction (``pydantic.ValidationError``):
every text is nonblank and printable, and collections are tuples.
"""

from collections.abc import Mapping
from typing import Annotated, Protocol

from pydantic import Field

from scorch.models import Record
from scorch.values import DisplayText, unique_by


class SelectorSet(Record):
    selector: DisplayText
    description: DisplayText


class DescribedSet(Protocol):
    """A provider's rule for one set, which describes the set it defines."""

    @property
    def description(self) -> str: ...


def selector_sets(sets: Mapping[str, DescribedSet]) -> tuple[SelectorSet, ...]:
    """The help for each of a provider's ``sets``, by selector, in their
    order, so a set and its description are defined in one place."""
    return tuple(
        SelectorSet(selector=selector, description=rule.description)
        for selector, rule in sets.items()
    )


class SelectorExample(Record):
    description: DisplayText
    include: Annotated[tuple[DisplayText, ...], Field(min_length=1)]
    exclude: tuple[DisplayText, ...] = ()


class SelectorHelp(Record):
    """Human-oriented selector help without constructing a provider.

    It describes the provider's own syntax only. What every provider
    shares, such as how exclusions combine with inclusions and the options
    that pass them, is the application's to state.
    """

    literals: DisplayText
    patterns: DisplayText | None = None
    sets: Annotated[
        tuple[SelectorSet, ...],
        unique_by(lambda entry: entry.selector, "Set selectors must be unique."),
    ] = ()
    examples: tuple[SelectorExample, ...] = ()
