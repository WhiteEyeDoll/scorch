"""Static provider-owned descriptions, not selector or permission enforcement.

Each type validates itself on construction (``pydantic.ValidationError``):
every text is nonblank and printable, and collections are tuples.
"""

from typing import Annotated

from pydantic import Field

from scorch.models import Record
from scorch.providers.models import SubjectName
from scorch.values import DisplayText, unique_by


class SelectorSet(Record):
    selector: DisplayText
    description: DisplayText


class SelectorExample(Record):
    description: DisplayText
    include: Annotated[tuple[DisplayText, ...], Field(min_length=1)]
    exclude: tuple[DisplayText, ...] = ()


class PlatformLimit(Record):
    """One thing to know when running a cleanup, such as what makes a run slow
    or what a channel refuses. ``subjects`` are the cleanups it concerns;
    None, every one."""

    text: DisplayText
    subjects: Annotated[frozenset[SubjectName], Field(min_length=1)] | None = None


class SelectorHelp(Record):
    """Human-oriented channel selector help without constructing a provider.

    It describes the provider's own syntax and platform limits only. What
    every provider shares, such as how exclusions combine with inclusions and
    the options that pass them, is the application's to state.
    ``platform_limits`` are what to know when running a cleanup; setup, such
    as the permissions a sign-in needs, belongs in the provider's documents,
    and what a plan cannot do in the provider's limitations, which each plan
    states.
    """

    display_name: DisplayText
    literals: DisplayText
    patterns: DisplayText | None = None
    sets: Annotated[
        tuple[SelectorSet, ...],
        unique_by(lambda entry: entry.selector, "Set selectors must be unique."),
    ] = ()
    platform_limits: tuple[PlatformLimit, ...] = ()
    examples: tuple[SelectorExample, ...] = ()
