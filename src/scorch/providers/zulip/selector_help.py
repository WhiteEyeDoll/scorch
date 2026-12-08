"""Zulip's static selector help; the syntax itself is in ``selectors``."""

from scorch.providers.selector_help import SelectorExample, SelectorHelp, SelectorSet

SELECTOR_HELP = SelectorHelp(
    display_name="Zulip",
    literals=(
        "Channel names (general or #general, in any case), channel IDs as "
        "id:42, and direct messages by the other people's user IDs as dm:10 or "
        "dm:10,12."
    ),
    patterns=(
        "Use * as a wildcard, for example project-*. Patterns match whole channel "
        "names in any case; they never match IDs or direct messages."
    ),
    sets=(
        SelectorSet(
            selector="set:public_channels",
            description=(
                "Every public channel you can see, including archived ones and ones "
                "you have not joined."
            ),
        ),
        SelectorSet(
            selector="set:private_channels",
            description="Every private channel you are in.",
        ),
        SelectorSet(
            selector="set:direct_messages",
            description="Your direct messages with one other person, or yourself.",
        ),
        SelectorSet(
            selector="set:group_direct_messages",
            description="Your direct messages with two or more other people.",
        ),
        SelectorSet(selector="set:all", description="All of the above."),
        SelectorSet(
            selector="set:archived",
            description=(
                "Archived channels. Zulip refuses to delete or edit messages there."
            ),
        ),
    ),
    platform_limits=(
        (
            "Direct messages have no listing: their sets read your whole direct "
            "message history, which takes longer than naming one."
        ),
        (
            "Zulip shows other people's real emails only to administrators by "
            "default, so direct messages are named by user ID, which each "
            "person's profile shows."
        ),
        (
            "Private channels you have left are not listed, and Scorch cannot "
            "find your messages there."
        ),
    ),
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
