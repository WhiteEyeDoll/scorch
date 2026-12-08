"""Slack's bounded selector grammar; shared provider references remain opaque."""

from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from types import MappingProxyType
from typing import Literal

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.slack.validation import CHANNEL_ID, valid_channel_name
from scorch.values import Choice, unique

# How much of a configuration entry a message shows, and the mark of a cut.
_SHOWN = 80
_CUT = "..."

# Slack's conversation types, as conversations.list names them.
type ConversationType = Literal["public_channel", "private_channel", "im", "mpim"]
CONVERSATION_TYPES = Choice[ConversationType](ConversationType).values
NAMED_TYPES: frozenset[ConversationType] = frozenset(
    {"public_channel", "private_channel"}
)


class SetRule(Record):
    """Which conversations a set expands to: these types, in this archive state.

    ``archived`` None takes any state; otherwise each listed conversation of
    these types must report its state, or the set cannot be applied.
    """

    types: frozenset[ConversationType]
    archived: bool | None = None


_SETS: Mapping[str, SetRule] = MappingProxyType(
    {
        "set:public_channels": SetRule(types=frozenset({"public_channel"})),
        "set:private_channels": SetRule(types=frozenset({"private_channel"})),
        "set:direct_messages": SetRule(types=frozenset({"im"})),
        "set:group_direct_messages": SetRule(types=frozenset({"mpim"})),
        "set:all": SetRule(types=frozenset(CONVERSATION_TYPES)),
        "set:archived": SetRule(types=NAMED_TYPES, archived=True),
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
            return _SETS[self.value].types
        if self.kind == "pattern" or not CHANNEL_ID.matches(self.value):
            return NAMED_TYPES
        return frozenset()

    @property
    def archived(self) -> bool | None:
        """The archive state a set requires, None when any state matches."""
        return _SETS[self.value].archived if self.kind == "set" else None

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


def _describe(value: str) -> str:
    # The user's own configuration entry, shortened and with control characters
    # escaped by repr so a terminal or log cannot be steered by it.
    return repr(value if len(value) <= _SHOWN else value[: _SHOWN - len(_CUT)] + _CUT)


def _selector(value: str) -> Selector:
    if value.startswith("set:"):
        if value not in _SETS:
            raise RefusedInputError(
                f"Unknown Slack channel set {_describe(value)}. Supported sets: "
                + ", ".join(_SETS)
                + "."
            )
        return Selector(value=value, kind="set")
    value = value.removeprefix("#")
    if "*" in value and valid_channel_name(value, pattern=True):
        if value != value.lower():
            # Slack's names are lowercase and patterns match case-sensitively:
            # such a pattern matches nothing, and as an exclusion protects nothing.
            raise RefusedInputError(
                f"Slack channel pattern {_describe(value)} has uppercase letters "
                "and could never match; Slack channel names are lowercase."
            )
        return Selector(value=value, kind="pattern")
    if valid_channel_name(value):
        return Selector(value=value, kind="literal")
    raise RefusedInputError(
        f"Invalid Slack channel selector {_describe(value)}; only names, IDs, "
        "sets, and '*' name patterns are allowed."
    )


def parse_selector(value: str) -> Selector:
    """Validate one saved reference from either list."""
    if not isinstance(value, str):
        raise RefusedInputError("Invalid Slack channel selector.")
    return _selector(value.strip())


def is_selector_list(value: object) -> bool:
    """A sequence of selectors; a lone string would be read letter by letter."""
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def parse_selection(
    include: Sequence[str], exclude: Sequence[str] = ()
) -> ChannelSelection:
    """Validate explicit inclusion and exclusion lists before I/O."""
    # The engine refuses an empty inclusion list before any provider call and
    # stays authoritative; this keeps a direct call from selecting nothing.
    if not is_selector_list(include) or not include:
        raise RefusedInputError("No Slack channel selectors were given.")
    if not is_selector_list(exclude):
        raise RefusedInputError("Invalid Slack channel exclusions.")
    return ChannelSelection(
        included=unique(parse_selector(entry) for entry in include),
        excluded=unique(parse_selector(entry) for entry in exclude),
    )


def parse_exclusions(exclude: Sequence[str]) -> ChannelSelection:
    """Validate an exclusion list on its own, before I/O; it may be empty."""
    if not is_selector_list(exclude):
        raise RefusedInputError("Invalid Slack channel exclusions.")
    return ChannelSelection(
        included=(), excluded=unique(parse_selector(entry) for entry in exclude)
    )
