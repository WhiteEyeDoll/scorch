"""Static provider-owned descriptions, not selector or permission enforcement.

Each type validates itself on construction (``pydantic.ValidationError``):
every text is nonblank and printable, and collections are tuples.
"""

from collections.abc import Mapping
from typing import Annotated

from pydantic import Field

from scorch.models import Record
from scorch.values import DisplayText, unique_by


class SelectorSet(Record):
    selector: DisplayText
    description: DisplayText


class DescribedSet(Record):
    """A provider's rule for one set: the archive state of the conversations
    it takes, ``archived`` None taking any; and how its selector help
    describes it. Each provider's rule adds which conversations it takes."""

    archived: bool | None = None
    description: DisplayText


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
