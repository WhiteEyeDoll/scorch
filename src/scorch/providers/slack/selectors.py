"""Slack's bounded selector grammar; shared provider references remain opaque."""

from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from types import MappingProxyType
from typing import Literal

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.models import ReferenceKind
from scorch.providers.slack.validation import CHANNEL_ID, valid_channel_name
from scorch.providers.values import RefusedReferenceError, channel_references
from scorch.values import Choice, DisplayText

# Slack's conversation types, as conversations.list names them.
type ConversationType = Literal["public_channel", "private_channel", "im", "mpim"]
CONVERSATION_TYPES = Choice[ConversationType](ConversationType).values
NAMED_TYPES: frozenset[ConversationType] = frozenset(
    {"public_channel", "private_channel"}
)


class SetRule(Record):
    """Which conversations a set expands to: these types, in this archive
    state; and how its selector help describes it.

    ``archived`` None takes any state; otherwise each listed conversation of
    these types must report its state, or the set cannot be applied.
    """

    types: frozenset[ConversationType]
    archived: bool | None = None
    description: DisplayText


# Every set, in the order its help lists them.
SETS: Mapping[str, SetRule] = MappingProxyType(
    {
        "set:public_channels": SetRule(
            types=frozenset({"public_channel"}),
            description=(
                "Every public channel your credentials can see, including archived "
                "ones and ones you have not joined."
            ),
        ),
        "set:private_channels": SetRule(
            types=frozenset({"private_channel"}),
            description="Every private channel your credentials can see.",
        ),
        "set:direct_messages": SetRule(
            types=frozenset({"im"}), description="Your one-to-one direct messages."
        ),
        "set:group_direct_messages": SetRule(
            types=frozenset({"mpim"}),
            description="The group direct messages you are in.",
        ),
        "set:all": SetRule(
            types=frozenset(CONVERSATION_TYPES), description="All of the above."
        ),
        "set:archived": SetRule(
            types=NAMED_TYPES,
            archived=True,
            description="Archived public and private channels.",
        ),
    }
)


# How a selector names channels: a literal name or ID, a set, or a pattern.
type SelectorKind = Literal["literal", "set", "pattern"]
# The kinds that expand to channels the user did not name one by one.
_BROAD_KINDS: frozenset[SelectorKind] = frozenset({"set", "pattern"})


class Selector(Record):
    value: str
    kind: SelectorKind

    @property
    def types(self) -> frozenset[ConversationType]:
        if self.kind == "set":
            return SETS[self.value].types
        if self.kind == "pattern" or not CHANNEL_ID.matches(self.value):
            return NAMED_TYPES
        return frozenset()

    @property
    def reference_kind(self) -> ReferenceKind:
        """How it selects: a literal is a channel's ID or its name."""
        if self.kind != "literal":
            return self.kind
        return "id" if CHANNEL_ID.matches(self.value) else "name"

    @property
    def archived(self) -> bool | None:
        """The archive state a set requires, None when any state matches."""
        return SETS[self.value].archived if self.kind == "set" else None

    def matches(self, name: str, conversation_type: ConversationType) -> bool:
        if self.kind == "set":
            return conversation_type in self.types
        return conversation_type in NAMED_TYPES and fnmatchcase(name, self.value)


class ChannelSelection(Record):
    included: tuple[Selector, ...]
    excluded: tuple[Selector, ...]

    @property
    def selectors(self) -> tuple[Selector, ...]:
        return self.included + self.excluded

    @property
    def broad(self) -> bool:
        return any(selector.kind in _BROAD_KINDS for selector in self.selectors)

    @property
    def types(self) -> tuple[ConversationType, ...]:
        requested: set[ConversationType] = set()
        for selector in self.selectors:
            requested.update(selector.types)
        return tuple(kind for kind in CONVERSATION_TYPES if kind in requested)


def _selector(value: str) -> Selector:
    if value.startswith("set:"):
        if value not in SETS:
            raise RefusedReferenceError(
                value,
                before="Unknown Slack channel set",
                after=". Supported sets: " + ", ".join(SETS) + ".",
            )
        return Selector(value=value, kind="set")
    value = value.removeprefix("#")
    if "*" in value and valid_channel_name(value, pattern=True):
        if value != value.lower():
            # Slack's names are lowercase and patterns match case-sensitively:
            # such a pattern matches nothing, and as an exclusion protects nothing.
            raise RefusedReferenceError(
                value,
                before="A Slack channel pattern",
                after=" has uppercase letters and could never match; Slack channel "
                "names are lowercase.",
            )
        return Selector(value=value, kind="pattern")
    if valid_channel_name(value):
        return Selector(value=value, kind="literal")
    raise RefusedReferenceError(
        value,
        before="Invalid Slack selector",
        after="; only names, IDs, sets, and '*' name patterns are allowed.",
    )


def parse_references(references: Sequence[str]) -> tuple[Selector, ...]:
    """Each reference of either list, parsed before any request, one
    selector for each, in order; it may be empty."""
    if channel_references(references) is None:
        raise RefusedInputError("Invalid Slack channel references.")
    return tuple(_selector(reference.strip()) for reference in references)


def parse_selection(
    include: Sequence[str], exclude: Sequence[str] = ()
) -> ChannelSelection:
    """Validate explicit inclusion and exclusion lists before I/O: one
    selector for each reference, in order, so a match's position is its
    reference's (``subtract``)."""
    # The engine refuses an empty inclusion list before any provider call and
    # stays authoritative; this keeps a direct call from selecting nothing.
    if not include:
        raise RefusedInputError("No Slack selectors were given.")
    return ChannelSelection(
        included=parse_references(include), excluded=parse_references(exclude)
    )


def parse_exclusions(exclude: Sequence[str]) -> ChannelSelection:
    """Validate an exclusion list on its own, before I/O; it may be empty."""
    return ChannelSelection(included=(), excluded=parse_references(exclude))
