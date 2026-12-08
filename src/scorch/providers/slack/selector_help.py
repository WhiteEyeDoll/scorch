"""Slack's static selector help; selector enforcement stays in the adapter."""

from scorch.providers.selector_help import (
    PlatformLimit,
    SelectorExample,
    SelectorHelp,
    SelectorSet,
)

SELECTOR_HELP = SelectorHelp(
    display_name="Slack",
    literals=(
        "Channel names (general or #general) or conversation IDs such as C0123456789."
    ),
    patterns=(
        "Use * as a wildcard, for example project-*. Patterns match whole public or "
        "private channel names and are case-sensitive; they never match IDs or "
        "direct messages."
    ),
    sets=(
        SelectorSet(
            selector="set:public_channels",
            description=(
                "Every public channel your token can see, including archived ones and "
                "ones you have not joined."
            ),
        ),
        SelectorSet(
            selector="set:private_channels",
            description="Every private channel your token can see.",
        ),
        SelectorSet(
            selector="set:direct_messages",
            description="Your one-to-one direct messages.",
        ),
        SelectorSet(
            selector="set:group_direct_messages",
            description="The group direct messages you are in.",
        ),
        SelectorSet(
            selector="set:all",
            description="All of the above.",
        ),
        SelectorSet(
            selector="set:archived",
            description="Archived public and private channels.",
        ),
    ),
    platform_limits=(
        PlatformLimit(
            text=(
                "A set or pattern can cover hundreds of channels, and a run then "
                "takes longer than for a few names or IDs; narrow it, or the dates, "
                "to keep runs short."
            )
        ),
        PlatformLimit(
            text=(
                "With a browser session, reactions are found by reading each "
                "channel's history in the date range, which is slow across many "
                "channels; keep the channels few and the dates short."
            ),
            subjects=frozenset({"reactions"}),
        ),
        PlatformLimit(
            text=(
                "Archived channels stay in scope, where Slack deletes your messages "
                "but refuses to edit them; exclude set:archived to leave them out."
            ),
            subjects=frozenset({"messages"}),
        ),
    ),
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
