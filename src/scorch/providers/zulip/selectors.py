"""Zulip's channel syntax, parsed before any request.

Channel names are matched without regard to case, as Zulip keeps them
unique that way (docs/providers/zulip/behaviour.md). A channel's ID needs the
``id:`` prefix, because a name can be all digits; a direct message is named
by the other participants' user IDs, because Zulip hides other members' real
emails by default.
"""

from collections.abc import Mapping, Sequence
from fnmatch import fnmatchcase
from types import MappingProxyType
from typing import Literal

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.models import ChannelKind
from scorch.providers.values import channel_references
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.validation import ID

# How a selector names conversations.
type SelectorKind = Literal["name", "id", "dm", "set", "pattern"]
# The kinds that name one channel each, which the channel listing holds.
_CHANNEL_LITERALS: frozenset[SelectorKind] = frozenset({"name", "id"})
# The kinds that expand to conversations the user did not name one by one.
_BROAD_KINDS: frozenset[SelectorKind] = frozenset({"set", "pattern"})

# Channels, which have names, and direct messages, which do not.
CHANNEL_KINDS: frozenset[ChannelKind] = frozenset({"public", "private"})
DM_KINDS: frozenset[ChannelKind] = frozenset({"direct", "group_direct"})


class SetRule(Record):
    """Which conversations a set expands to: these kinds, in this archive
    state; ``archived`` None takes either. Zulip reports every channel's
    state, and a direct message is never archived."""

    kinds: frozenset[ChannelKind]
    archived: bool | None = None


_SETS: Mapping[str, SetRule] = MappingProxyType(
    {
        "set:public_channels": SetRule(kinds=frozenset({"public"})),
        "set:private_channels": SetRule(kinds=frozenset({"private"})),
        "set:direct_messages": SetRule(kinds=frozenset({"direct"})),
        "set:group_direct_messages": SetRule(kinds=frozenset({"group_direct"})),
        "set:all": SetRule(kinds=CHANNEL_KINDS | DM_KINDS),
        "set:archived": SetRule(kinds=CHANNEL_KINDS, archived=True),
    }
)
# Zulip's longest channel name.
_LONGEST_NAME = 60


class Selector(Record):
    """One reference, parsed: ``value`` is a name, a pattern, or a set as
    written, and ``ids`` a channel's ID or a direct message's participants."""

    kind: SelectorKind
    value: str = ""
    ids: tuple[int, ...] = ()

    @property
    def broad(self) -> bool:
        """Whether it is a set or a pattern, which name no one conversation."""
        return self.kind in _BROAD_KINDS

    @property
    def kinds(self) -> frozenset[ChannelKind]:
        """The kinds of conversation a set or pattern can match."""
        if self.kind == "set":
            return _SETS[self.value].kinds
        return CHANNEL_KINDS if self.kind == "pattern" else frozenset()

    def matches(self, conversation: Conversation) -> bool:
        """Whether a set or pattern covers ``conversation``; names match
        without regard to case."""
        if conversation.kind not in self.kinds:
            return False
        if self.kind == "set":
            archived = _SETS[self.value].archived
            return archived is None or conversation.archived == archived
        return fnmatchcase(conversation.name.casefold(), self.value.casefold())


class ChannelSelection(Record):
    included: tuple[Selector, ...]
    excluded: tuple[Selector, ...]

    @property
    def selectors(self) -> tuple[Selector, ...]:
        return (*self.included, *self.excluded)

    @property
    def lists_channels(self) -> bool:
        """Whether resolving needs the channel listing."""
        return any(
            selector.kind in _CHANNEL_LITERALS or selector.kinds & CHANNEL_KINDS
            for selector in self.selectors
        )

    @property
    def lists_direct_messages(self) -> bool:
        """Whether resolving needs the direct message history."""
        return any(selector.kinds & DM_KINDS for selector in self.selectors)

    @property
    def names_people(self) -> bool:
        """Whether resolving needs the organisation's users."""
        return any(selector.kind == "dm" for selector in self.selectors)


def _ids(text: str) -> tuple[int, ...] | None:
    parts = text.split(",")
    if not all(ID.fullmatch(part.strip()) for part in parts):
        return None
    ids = tuple(int(part) for part in parts)
    return ids if len(set(ids)) == len(ids) else None


def _refused(reference: str) -> RefusedInputError:
    return RefusedInputError(
        "A Zulip channel reference is not a channel name, id:<channel ID>, "
        "dm:<user IDs>, a pattern with *, or a known set:… selector."
        if not reference.startswith("set:")
        else "Unknown Zulip channel set; see the channel syntax for the sets."
    )


def parse_selector(reference: str) -> Selector:
    """One reference, or ``RefusedInputError`` naming no part of it."""
    text = reference.strip()
    if text in _SETS:
        return Selector(kind="set", value=text)
    prefix, separator, rest = text.partition(":")
    # Always these forms: a channel whose name starts so is named by its ID.
    if prefix in {"id", "dm"} and separator:
        ids = _ids(rest)
        if ids is None or (prefix == "id" and len(ids) != 1):
            raise _refused(text)
        return Selector(kind=prefix, ids=ids)
    name = text.removeprefix("#").strip()
    if (
        text.startswith("set:")
        or not name
        or len(name) > _LONGEST_NAME
        or not name.isprintable()
    ):
        raise _refused(text)
    return Selector(kind="pattern" if "*" in name else "name", value=name)


def _references(value: object, *, empty: bool) -> list[str]:
    """``value``'s references, in order and each as often as given, refused
    unless it is a sequence of them; a lone string would be read letter by
    letter."""
    references = (
        None
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence)
        else list(value)
    )
    if (
        references is None
        or channel_references(references) is None
        or (not references and not empty)
    ):
        raise RefusedInputError("Invalid Zulip channel references.")
    return references


def parse_references(references: object) -> tuple[Selector, ...]:
    """Each reference, parsed before any request, one selector for each, in
    order; it may be empty."""
    return tuple(
        parse_selector(reference) for reference in _references(references, empty=True)
    )


def parse_exclusions(exclude: object) -> ChannelSelection:
    """An exclusion list on its own, checked before any request; it may be
    empty."""
    return ChannelSelection(included=(), excluded=parse_references(exclude))


def parse_selection(include: object, exclude: object) -> ChannelSelection:
    """Both lists, checked before any request. The engine refuses an empty
    inclusion list too and stays authoritative; this keeps a direct call from
    selecting nothing."""
    return ChannelSelection(
        included=tuple(
            parse_selector(reference) for reference in _references(include, empty=False)
        ),
        excluded=parse_references(exclude),
    )
