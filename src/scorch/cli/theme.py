"""The palettes the table views are drawn in, and the one this invocation uses.

Every view asks ``palette()`` for the style of a role when it draws, so one
choice per invocation recolours them all: ``--theme``, else ``SCORCH_THEME``,
else ``theme`` in config.yaml, else ``auto``. ``NO_COLOR`` and ``--no-colour``
turn colour off whatever the palette.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from scorch.models import Record

FLAME = "🔥"
WORDMARK = f"{FLAME} SCORCH"

# How the palette is chosen: for a dark or a light background, or from what
# the terminal says about its background.
type ThemeMode = Literal["auto", "dark", "light"]


class Palette(Record):
    """The Rich style of each role a view gives its text."""

    # The logo's flame and its gold.
    brand: str
    accent: str
    # Frames, headings, and the label and value columns of a panel.
    border: str
    header: str
    table_header: str
    body: str
    label: str
    muted: str
    number: str
    emphasis: str
    # The progress bar, and its track.
    progress: str
    track: str
    # What a plan or an outcome is: a preview, a change, and how it went.
    preview: str
    apply: str
    success: str
    warning: str
    error: str


# Armour-white and steel framing with visor-cyan HUD highlights, for dark
# backgrounds; the brand and accent are the logo's own colours.
DARK = Palette(
    brand="#ed822e",
    accent="#bea04b",
    border="#9aa9ad",
    header="bold #b8e4f0",
    table_header="bold #c6c6c6",
    body="#e8e8e2",
    label="#b2c4c9",
    muted="#a3a3a3",
    number="bold #e8c57c",
    emphasis="bold #79dfe8",
    progress="#79dfe8",
    track="#7d9099",
    preview="#91d6e8",
    apply="#ffa14f",
    success="#8fd6a5",
    warning="bold #ffd166",
    error="bold #ff8c86",
)

# The same roles darkened for light backgrounds. Each colour is one of the
# 256-colour cube's or close to it, so a terminal that downgrades keeps the
# roles apart and readable.
LIGHT = Palette(
    brand="#9a3a00",
    accent="#6b5a14",
    border="#767676",
    header="bold #005f87",
    table_header="bold #303030",
    body="#1c1c1c",
    label="#444444",
    muted="#5f5f5f",
    number="bold #5f5f00",
    emphasis="bold #005f5f",
    progress="#008787",
    track="#808080",
    preview="#005faf",
    apply="#870087",
    success="#005f00",
    warning="bold #875f00",
    error="bold #af0000",
)

# For a terminal whose background is unknown: text stays in the terminal's
# own foreground, and accents use the ANSI colours the terminal's theme
# adapts to its background.
NEUTRAL = Palette(
    brand="red",
    accent="yellow",
    border="bright_black",
    header="bold cyan",
    table_header="bold",
    body="default",
    label="default",
    muted="dim",
    number="bold",
    emphasis="bold cyan",
    progress="cyan",
    track="bright_black",
    preview="cyan",
    apply="magenta",
    success="green",
    warning="bold yellow",
    error="bold red",
)

# The ANSI background colours rxvt and its followers report as dark in
# COLORFGBG: black through cyan, and grey; white and the bright ones are light.
_DARK_BACKGROUNDS = frozenset({0, 1, 2, 3, 4, 5, 6, 8})
_LIGHT_BACKGROUNDS = frozenset({7, *range(9, 16)})


def _background(colorfgbg: str | None) -> Palette | None:
    """The palette for the background COLORFGBG names, or None if it names none.

    The variable is ``fg;bg`` or ``fg;default;bg``; its last field is the
    background's ANSI colour number.
    """
    last = (colorfgbg or "").rsplit(";", 1)[-1]
    if not last.isdecimal():
        return None
    number = int(last)
    if number in _DARK_BACKGROUNDS:
        return DARK
    if number in _LIGHT_BACKGROUNDS:
        return LIGHT
    return None


def palette_for(mode: ThemeMode, *, colorfgbg: str | None) -> Palette:
    """The palette ``mode`` chooses; ``auto`` reads the terminal's COLORFGBG."""
    match mode:
        case "dark":
            return DARK
        case "light":
            return LIGHT
        case "auto":
            return _background(colorfgbg) or NEUTRAL


# The palette of the running invocation, set by ``drawing_in``; views drawn
# outside one, as a library or a test draws them, use the dark palette.
# Context-local, like the debug trace, so one invocation never sees another's.
_current: ContextVar[Palette] = ContextVar("palette", default=DARK)


def palette() -> Palette:
    """The palette views draw in now."""
    return _current.get()


@contextmanager
def drawing_in(chosen: Palette) -> Generator[None]:
    """Draw every view in ``chosen`` until the block ends."""
    token = _current.set(chosen)
    try:
        yield
    finally:
        _current.reset(token)
