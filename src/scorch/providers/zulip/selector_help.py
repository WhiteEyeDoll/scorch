"""Zulip's static selector help; the syntax itself is in ``selectors``."""

from scorch.providers.selector_help import (
    SelectorExample,
    SelectorHelp,
    selector_sets,
)
from scorch.providers.zulip.selectors import SETS

SELECTOR_HELP = SelectorHelp(
    literals=(
        "Channel names (general or #general, in any case), channel IDs as "
        "id:42, and direct messages by the other people's user IDs, which their "
        "profiles show, as dm:10 or dm:10,12."
    ),
    patterns=(
        "Use * as a wildcard, for example project-*; every other character, ? "
        "and brackets included, stands for itself. Patterns match whole channel "
        "names in any case; they never match IDs or direct messages."
    ),
    sets=selector_sets(SETS),
    examples=(
        SelectorExample(
            description="Two channels: one by name, one by its ID.",
            include=("general", "id:42"),
        ),
        SelectorExample(
            description="Your direct messages with the person whose user ID is 10.",
            include=("dm:10",),
        ),
        SelectorExample(
            description="Every channel and direct message, except archived channels.",
            include=("set:all",),
            exclude=("set:archived",),
        ),
    ),
)
