"""ANSI inspection helpers shared by colour-suppression assertions."""

from rich.style import Style
from rich.text import Text


def colour_styles(output: str) -> list[Style]:
    """Return the styles carrying a foreground or background colour.

    ``--no-colour`` and ``NO_COLOR`` suppress colours but deliberately keep bold
    emphasis, so suppression tests must check colour spans, never the absence of
    every escape sequence.
    """
    return [
        span.style
        for span in Text.from_ansi(output).spans
        if isinstance(span.style, Style)
        and (span.style.color is not None or span.style.bgcolor is not None)
    ]
