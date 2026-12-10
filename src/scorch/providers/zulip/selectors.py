"""Zulip's channel syntax, parsed before any request.

Channel names are matched without regard to case, as Zulip keeps them
unique that way (docs/providers/zulip/behaviour.md). A channel's ID needs the
``id:`` prefix, because a name can be all digits; a direct message is named
by the other participants' user IDs, because Zulip hides other members' real
emails by default. A pattern's only wildcard is ``*``: Zulip's channel names
may hold any other character, ``?`` and brackets included, and each stands
for itself.
"""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.models import ChannelKind, ReferenceKind
from scorch.providers.values import RefusedReferenceError, channel_references
from scorch.providers.zulip.catalog import Conversation
from scorch.providers.zulip.validation import ID
from scorch.values import DisplayText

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
    state, ``archived`` None taking either; and how its selector help
    describes it. Zulip reports every channel's state, and a direct message
    is never archived."""

    archived: bool | None = None
    description: DisplayText
    kinds: frozenset[ChannelKind]


# Every set, in the order its help lists them.
SETS: Mapping[str, SetRule] = MappingProxyType(
    {
        "set:public_channels": SetRule(
            kinds=frozenset({"public"}),
            description=(
                "Every public channel you can see, including archived ones and ones "
                "you have not joined."
            ),
        ),
        "set:private_channels": SetRule(
            kinds=frozenset({"private"}),
            description="Every private channel you are in.",
        ),
        "set:direct_messages": SetRule(
            kinds=frozenset({"direct"}),
            description="Your direct messages with one other person, or yourself.",
        ),
        "set:group_direct_messages": SetRule(
            kinds=frozenset({"group_direct"}),
            description="Your direct messages with two or more other people.",
        ),
        "set:all": SetRule(
            kinds=CHANNEL_KINDS | DM_KINDS, description="All of the above."
        ),
        "set:archived": SetRule(
            kinds=CHANNEL_KINDS, archived=True, description="Archived channels."
        ),
    }
)
# Zulip's longest channel name.
_LONGEST_NAME = 60


class Selector(Record):
    """One reference, parsed: ``value`` is a name, a pattern, or a set as
    written, None for a selector by IDs, and ``ids`` a channel's ID or a
    direct message's participants."""

    kind: SelectorKind
    value: str | None = None
    ids: tuple[int, ...] = ()

    @property
    def written(self) -> str:
        """The name, pattern, or set as written."""
        if self.value is None:
            raise ValueError("A selector by IDs has no name.")
        return self.value

    @property
    def broad(self) -> bool:
        """Whether it is a set or a pattern, which name no one conversation."""
        return self.kind in _BROAD_KINDS

    @property
    def reference_kind(self) -> ReferenceKind:
        """How it selects: a direct message is named by its participants' IDs."""
        return "id" if self.kind == "dm" else self.kind

    @property
    def kinds(self) -> frozenset[ChannelKind]:
        """The kinds of conversation a set or pattern can match."""
        if self.kind == "set":
            return SETS[self.written].kinds
        return CHANNEL_KINDS if self.kind == "pattern" else frozenset()

    def matches(self, conversation: Conversation) -> bool:
        """Whether a set or pattern covers ``conversation``; a pattern
        matches the whole name, without regard to case, each ``*`` standing
        for any characters and every other character for itself."""
        if conversation.kind not in self.kinds:
            return False
        if self.kind == "set":
            archived = SETS[self.written].archived
            return archived is None or conversation.archived == archived
        return _whole_match(self.written.casefold(), conversation.name.casefold())


def _whole_match(pattern: str, name: str) -> bool:
    """Whether ``pattern`` matches the whole of ``name``, each ``*`` for any
    characters: its first part starts the name, its last ends it, and each
    part between is found in order after the one before. Taking each part
    where it is first found never misses a match, and never tries the same
    part twice, as a backtracking match would for every ``*``."""
    first, *middle, last = pattern.split("*")
    end = len(name) - len(last)
    if end < len(first) or not (name.startswith(first) and name.endswith(last)):
        return False
    position = len(first)
    for part in middle:
        found = name.find(part, position, end)
        if found < 0:
            return False
        position = found + len(part)
    return True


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


def _refused(reference: str) -> RefusedReferenceError:
    if reference.startswith("set:"):
        return RefusedReferenceError(
            reference,
            before="Unknown Zulip channel set",
            after=". Supported sets: " + ", ".join(SETS) + ".",
        )
    return RefusedReferenceError(
        reference,
        before="Invalid Zulip channel reference",
        after="; only channel names, id:<channel ID>, dm:<user IDs>, sets, and "
        "'*' name patterns are allowed.",
    )


def parse_selector(reference: str) -> Selector:
    """One reference, or ``RefusedReferenceError`` repeating it."""
    text = reference.strip()
    if text in SETS:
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


def parse_references(references: Sequence[str]) -> tuple[Selector, ...]:
    """Each reference of either list, parsed before any request, one
    selector for each, in order; it may be empty."""
    if channel_references(references) is None:
        raise RefusedInputError("Invalid Zulip channel references.")
    return tuple(parse_selector(reference) for reference in references)


def parse_exclusions(exclude: Sequence[str]) -> ChannelSelection:
    """An exclusion list on its own, checked before any request; it may be
    empty."""
    return ChannelSelection(included=(), excluded=parse_references(exclude))


def parse_selection(include: Sequence[str], exclude: Sequence[str]) -> ChannelSelection:
    """Both lists, checked before any request. The engine refuses an empty
    inclusion list too and stays authoritative; this keeps a direct call from
    selecting nothing."""
    if not include:
        raise RefusedInputError("No Zulip channel references were given.")
    return ChannelSelection(
        included=parse_references(include), excluded=parse_references(exclude)
    )
