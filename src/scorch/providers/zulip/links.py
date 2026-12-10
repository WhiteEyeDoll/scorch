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
lines indented by four spaces or a tab that start a block, outside a list;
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
# A line that starts a list item.
_LIST_ITEM = re.compile(r"[ ]{0,3}(?:[*+-]|\d+\.)[ ]+")
# Indentation that makes a block code.
_INDENT = re.compile(r"(?: {4}|\t)")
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
    it starts a block, after a blank line, a fence, or the start; whether
    the block it would follow is a list, whose indented lines are its own;
    and whether an indented code block is open. Mutable, because each line
    read moves it on."""

    fresh: bool = True
    listed: bool = False
    indented: bool = False

    def read(self, line: str) -> LineKind:
        """How Zulip reads ``line``, the next line of Markdown."""
        if not line.strip():
            self.fresh = True
            return "markdown"
        if _INDENT.match(line) and (self.indented or (self.fresh and not self.listed)):
            self.fresh = False
            self.indented = True
            return "code"
        if self.fresh:
            self.listed = _LIST_ITEM.match(line) is not None
        self.fresh = False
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
            kinds.append(blocks.read(line))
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
