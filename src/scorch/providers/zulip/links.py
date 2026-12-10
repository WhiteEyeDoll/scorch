"""An upload's links in a message's raw content, and taking them out.

A message links an upload by its address, ``/user_uploads/`` and the
upload's ``path_id``: in a Markdown link or image, with the server's address
or without, or as a bare address with its scheme, which Zulip links only
after a space or one of a few marks, never glued to a word or another
address. Taking the upload out removes every such link and keeps the rest
of the text. Code links nothing, so there the address is replaced with
``UPLOAD_REMOVED`` and the code still reads as it did. Code is what Zulip
renders as code (docs/providers/zulip/behaviour.md): a fenced block other
than a quote or a spoiler, closed only by a line equal to its opening fence;
lines indented by four spaces or a tab that start a block, after a blank
line, a heading, or a rule, rather than continue a paragraph or a list item,
also inside a quote or a list item, read after its ``>`` or its indentation;
and inline code within one paragraph. An address left in any other form,
such as one glued to another address, is not one Scorch can take out, and
the message is refused.
"""

import re
from collections.abc import Callable, Sequence
from typing import Literal

from scorch.models import MutableRecord, Record

# What an upload's address in code becomes: code shows the address as
# written and links nothing, so the address is replaced, and the code still
# reads as it did.
UPLOAD_REMOVED = "<upload removed>"

# An upload's address, with the server's scheme and host or without, and
# with any query or fragment; not the start of a longer path, such as one
# ending in ".bak".
_ADDRESS = (
    r"(?:https?://[^\s<>()`\[\]/?#]*)?/user_uploads/{path}"
    r"(?:[?#][^\s<>()`]*)?(?![\w/%~+=&@-]|[.,;:!?]\S)"
)
# A link's text, which may hold brackets two deep, as in "[a [b [c]]]".
_TEXT = r"[^\[\]\n]"
_NESTED = rf"\[(?:{_TEXT}|\[{_TEXT}*\])*\]"
# A link to an upload, as Zulip writes one in Markdown: an image or not,
# with or without a title.
_LINK = (
    rf"!?\[(?:{_TEXT}|{_NESTED})*\]\(\s*<?{{address}}>?"
    r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?\s*\)"
)
# A bare address Zulip links: with its scheme, after the start of the text,
# a space, a quote, an opening parenthesis, a colon, or "<", or a table
# cell's "|". Glued to anything else, such as another address before a
# comma, it is part of something else.
_BARE = r"(?<![^\s'\"(:<|])<?(?=https?://){address}>?"
# What precedes a bare address inside a link's target, which the link
# pattern did not read, such as a link whose text nests brackets deeper.
_IN_TARGET = re.compile(r"\]\(\s*<?\Z")

# A fenced block's opening line, as Zulip reads one (``FENCE_RE`` in its
# ``zerver/lib/markdown/fenced_code.py``): the fence at the very start of
# the line, and a language, of the characters Zulip's own range
# ``[a-zA-Z0-9_+-./#]`` spells, which includes the comma.
_FENCE = re.compile(
    r"(`{3,}|~{3,})[ ]*"
    r"(?:\{?\.?([a-zA-Z0-9_+,\-./#]+)[ ]*(?:[^ ~`][^~`]*)?\}?)?$"
)
# Fenced blocks whose content Zulip reads as Markdown, not as code.
_MARKDOWN_FENCES = frozenset({"quote", "quoted", "spoiler"})
# A line that starts a list item, and the item's text.
_LIST_ITEM = re.compile(r"[ ]{0,3}(?:[*+-]|\d+\.)[ ]+")
# How far a list item's content is indented under it: Zulip nests by two.
_ITEM_INDENT = "  "
# A quote's marker, which Zulip takes off with one space after it; every
# later line of the block is the quote's, with its marker or without.
_QUOTE = re.compile(r"[ ]{0,3}>[ ]?")
# A line that is a block of its own, a heading or a horizontal rule, so the
# next line starts a block.
_SINGLE = re.compile(r"[ ]{0,3}(?:#{1,6}(?:[ \t]|$)|([-*_])(?:[ ]*\1){2,}[ ]*$)")
# Indentation that makes a block code. Zulip reads a tab as spaces to the
# next multiple of four.
_INDENT = re.compile(r"(?: {4}|\t)")
_TAB_SIZE = 4
# Inline code, within one paragraph.
_SPAN = re.compile(r"(?<!\\)(`+)(?!`)((?:(?!\n[ \t]*\n).)+?)(?<!`)\1(?!`)", re.DOTALL)

# How Zulip reads a line: as Markdown, as code, or as a fence that opens or
# closes a block.
type LineKind = Literal["markdown", "code", "fence"]


class _Fence(Record):
    """An open fenced block: its fence, and whether its content is
    Markdown, in which another block may open, or code."""

    fence: str
    markdown: bool


class _Blocks(MutableRecord):
    """Where a line of Markdown stands among the blocks before it: whether
    it starts a block, after a blank line, a fence, a heading or rule, or
    the start; whether the block it would follow is a list, whose indented
    lines are its last item's content; whether an indented code block is
    open; and the quote opened in the block, which takes the block's later
    lines. A quote and an item's content are blocks of their own, read
    alike. Mutable, because each line read moves it on."""

    fresh: bool = True
    listed: bool = False
    indented: bool = False
    item: _Blocks | None = None
    quoted: _Blocks | None = None

    def read(self, line: str) -> LineKind:
        """How Zulip reads ``line``, the next line of Markdown, its tabs
        already read as spaces."""
        if not line.strip():
            self.fresh = True
            self.quoted = None
            if self.item is not None:
                self.item.read(line)
            return "markdown"
        quote = _QUOTE.match(line)
        if self.quoted is not None:
            return self._inner(self.quoted, line[quote.end() :] if quote else line)
        if _INDENT.match(line) and (self.indented or (self.fresh and not self.listed)):
            self.fresh = False
            self.indented = True
            return "code"
        if self.listed and self.item is not None and line.startswith(_ITEM_INDENT):
            return self._inner(self.item, line.removeprefix(_ITEM_INDENT))
        if quote is not None:
            self.quoted = _Blocks()
            return self._inner(self.quoted, line[quote.end() :])
        return self._markdown(line)

    def _inner(self, blocks: _Blocks, line: str) -> LineKind:
        """How Zulip reads ``line`` in a quote's or a list item's blocks."""
        self.fresh = False
        self.indented = False
        return blocks.read(line)

    def _markdown(self, line: str) -> LineKind:
        """Read ``line``, which is Markdown at this level, and what it
        starts."""
        single = _SINGLE.match(line) is not None
        # A list starts a block, and goes on with its next item.
        starts = (self.fresh or self.listed) and not single
        item = _LIST_ITEM.match(line) if starts else None
        if item is not None:
            self.listed = True
            self.item = _Blocks()
            self.item.read(line[item.end() :])
        elif self.fresh:
            self.listed = False
            self.item = None
        self.fresh = single
        self.indented = False
        return "markdown"


def _kinds(lines: Sequence[str]) -> list[LineKind]:
    """How Zulip reads each of ``lines``."""
    kinds: list[LineKind] = []
    # Innermost last; nothing opens inside code.
    fences: list[_Fence] = []
    blocks = _Blocks()
    for line in lines:
        if fences and line.rstrip() == fences[-1].fence:
            fences.pop()
        elif fences and not fences[-1].markdown:
            kinds.append("code")
            continue
        elif opened := _FENCE.match(line):
            language = (opened[2] or "").lower()
            fences.append(
                _Fence(fence=opened[1], markdown=language in _MARKDOWN_FENCES)
            )
        else:
            kinds.append(blocks.read(line.expandtabs(_TAB_SIZE)))
            continue
        kinds.append("fence")
        # What follows a fence starts a block of its own.
        blocks = _Blocks()
    return kinds


def _in_code(content: str, replace: Callable[[str], str]) -> str:
    """``content`` with ``replace`` applied to its code."""
    lines = content.splitlines(keepends=True)
    done: list[str] = []
    prose: list[str] = []

    def spans() -> None:
        done.append(
            _SPAN.sub(lambda span: span[1] + replace(span[2]) + span[1], "".join(prose))
        )
        prose.clear()

    for line, kind in zip(lines, _kinds(lines), strict=True):
        if kind == "markdown":
            prose.append(line)
            continue
        spans()
        done.append(replace(line) if kind == "code" else line)
    spans()
    return "".join(done)


def _anywhere(pattern: str) -> str:
    """``pattern``, taking the spaces after it too where it starts a line,
    so that what is left of the line does not start indented."""
    return rf"(?m)^(?:{pattern})[ \t]*|(?:{pattern})"


def without_links(content: str, path_id: str) -> str | None:
    """``content`` with every link to the upload at ``path_id`` taken out,
    and its address in code replaced with ``UPLOAD_REMOVED``; or None when
    there is no link to take out, or the address is still in it some other
    way, as one Zulip does not link."""
    address = _ADDRESS.format(path=re.escape(path_id))
    kept = _in_code(content, lambda code: re.sub(address, UPLOAD_REMOVED, code))
    kept, links = re.subn(_anywhere(_LINK.format(address=address)), "", kept)
    bare = _BARE.format(address=address)
    if any(
        _IN_TARGET.search(kept, 0, found.start()) for found in re.finditer(bare, kept)
    ):
        return None
    kept, bares = re.subn(_anywhere(bare), "", kept)
    if not links + bares or f"/user_uploads/{path_id}" in kept:
        return None
    # Only the blank lines a link leaves at the start, and the space at the
    # end, go: a first line's indentation is what makes it code.
    return re.sub(r"\A(?:[ \t]*\n)+", "", kept).rstrip()
