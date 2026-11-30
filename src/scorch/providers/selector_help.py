"""Static provider-owned descriptions, not selector or permission enforcement.

Each type validates itself on construction (``pydantic.ValidationError``):
every text is nonblank and printable, and collections are tuples.
"""

from typing import Annotated

from pydantic import Field

from scorch.models import Record
from scorch.values import DisplayText, unique_by


class SelectorSet(Record):
    selector: DisplayText
    description: DisplayText


class SelectorExample(Record):
    description: DisplayText
    include: Annotated[tuple[DisplayText, ...], Field(min_length=1)]
    exclude: tuple[DisplayText, ...] = ()


class SelectorHelp(Record):
    """Human-oriented channel selector help without constructing a provider.

    It describes the provider's own syntax and platform limits only. What
    every provider shares, such as how exclusions combine with inclusions and
    the options that pass them, is the application's to state.
    """

    display_name: DisplayText
    literals: DisplayText
    patterns: DisplayText | None = None
    sets: Annotated[
        tuple[SelectorSet, ...],
        unique_by(lambda entry: entry.selector, "Set selectors must be unique."),
    ] = ()
    platform_limits: tuple[DisplayText, ...] = ()
    examples: tuple[SelectorExample, ...] = ()
