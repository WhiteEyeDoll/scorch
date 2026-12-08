"""Zulip's channel syntax, parsed before any request.

Channel names are matched without regard to case, as Zulip keeps them
unique that way (docs/providers/zulip/behaviour.md). A channel's ID needs the
``id:`` prefix, because a name can be all digits; a direct message is named
by the other participants' user IDs, because Zulip hides other members' real
emails by default.
"""

import re
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Literal

from scorch.errors import RefusedInputError
from scorch.models import Record
from scorch.providers.models import ChannelKind
from scorch.providers.values import channel_references

# How a selector names conversations.
type SelectorKind = Literal["name", "id", "dm", "set", "pattern"]

# The kinds of conversation each set covers; set:archived covers channels
# that are archived.
_SET_KINDS: Mapping[str, frozenset[ChannelKind]] = MappingProxyType(
    {
        "set:public_channels": frozenset({"public"}),
        "set:private_channels": frozenset({"private"}),
        "set:direct_messages": frozenset({"direct"}),
        "set:group_direct_messages": frozenset({"group_direct"}),
        "set:all": frozenset({"public", "private", "direct", "group_direct"}),
        "set:archived": frozenset({"public", "private"}),
    }
)
CHANNEL_KINDS: frozenset[ChannelKind] = frozenset({"public", "private"})
DM_KINDS: frozenset[ChannelKind] = frozenset({"direct", "group_direct"})
_IDS = re.compile(r"[1-9][0-9]{0,18}")
# Zulip's longest channel name.
_LONGEST_NAME = 60


class Selector(Record):
    """One reference, parsed: ``value`` is a name, a pattern, or a set as
    written, and ``ids`` a channel's ID or a direct message's participants."""

    kind: SelectorKind
    value: str = ""
    ids: tuple[int, ...] = ()

    @property
    def kinds(self) -> frozenset[ChannelKind]:
        """The kinds of conversation a set or pattern can match."""
        if self.kind == "set":
            return _SET_KINDS[self.value]
        return CHANNEL_KINDS if self.kind == "pattern" else frozenset()

    @property
    def archived_only(self) -> bool:
        return self.kind == "set" and self.value == "set:archived"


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
            selector.kind in {"name", "id"} or selector.kinds & CHANNEL_KINDS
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
    if not all(_IDS.fullmatch(part.strip()) for part in parts):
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
    if text in _SET_KINDS:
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
    """``value`` as references, refused unless it is a sequence of them; a
    lone string would be read letter by letter."""
    checked = (
        None
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence)
        else channel_references(list(value))
    )
    if checked is None or (not checked and not empty):
        raise RefusedInputError("Invalid Zulip channel references.")
    return checked


def parse_exclusions(exclude: object) -> ChannelSelection:
    """An exclusion list on its own, checked before any request; it may be
    empty."""
    return ChannelSelection(
        included=(),
        excluded=tuple(
            parse_selector(reference) for reference in _references(exclude, empty=True)
        ),
    )


def parse_selection(include: object, exclude: object) -> ChannelSelection:
    """Both lists, checked before any request. The engine refuses an empty
    inclusion list too and stays authoritative; this keeps a direct call from
    selecting nothing."""
    return ChannelSelection(
        included=tuple(
            parse_selector(reference) for reference in _references(include, empty=False)
        ),
        excluded=tuple(
            parse_selector(reference) for reference in _references(exclude, empty=True)
        ),
    )
