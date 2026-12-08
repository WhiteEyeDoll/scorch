"""Slack's static selector help; selector enforcement stays in the adapter."""

from scorch.providers.selector_help import (
    SelectorExample,
    SelectorHelp,
    selector_sets,
)
from scorch.providers.slack.selectors import SETS

SELECTOR_HELP = SelectorHelp(
    literals=(
        "Channel names (general or #general) or conversation IDs such as C0123456789."
    ),
    patterns=(
        "Use * as a wildcard, for example project-*. Patterns match whole public or "
        "private channel names and are case-sensitive; they never match IDs or "
        "direct messages."
    ),
    sets=selector_sets(SETS),
    examples=(
        SelectorExample(description="One channel by name.", include=("general",)),
        SelectorExample(
            description="Project channels, except the protected ones.",
            include=("project-*",),
            exclude=("project-protected-*",),
        ),
        SelectorExample(
            description="Everything except group direct messages.",
            include=("set:all",),
            exclude=("set:group_direct_messages",),
        ),
    ),
)
