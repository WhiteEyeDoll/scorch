"""Cleanup reports the CLI could produce, and their table view as text.

Each report is built the way a cleanup command builds it: an engine plan and
a run's ``PlanContext`` go through the subject's ``report``; ``finished``
records outcomes, such as a ``failure`` of a planned item, as the command
adds them, and ``timed`` adds the duration the command measures. The items
carry planted private content, so a test can check where it appears.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from io import StringIO
from types import MappingProxyType

from rich.color import Color
from rich.color_triplet import ColorTriplet
from rich.console import Console
from rich.style import Style
from rich.text import Text

from scorch.application.pins import SentReferences
from scorch.cleanup import (
    ALL_DATES,
    CleanupResult,
    FileFailure,
    FilePlan,
    FileScope,
    MessageAction,
    MessageFailure,
    MessagePlan,
    ReactionFailure,
    ReactionPlan,
    TimeBounds,
)
from scorch.cleanup.models import AnyFailure
from scorch.cli.render.cleanup import render_cleanup
from scorch.cli.reports import CleanupReport, PlanContext, with_result
from scorch.cli.subjects import FILES, MESSAGES, REACTIONS
from scorch.providers.models import (
    Channel,
    File,
    Identity,
    Message,
    Reaction,
    SubjectName,
)
from tests.support import items
from tests.support.fake import FAKE
from tests.support.items import GENERAL, ME
from tests.support.secrets import MESSAGE_TEXT, PRIVATE_FILE_NAME, REACTED_TEXT

INCLUDE = ("room/general",)
# What a message preview's JSON report starts with, for ME on the fake.
PREVIEW_REPORT = MappingProxyType(
    {
        "version": 1,
        "mode": "preview",
        "subject": "messages",
        "provider": FAKE,
        "identity": {"user_id": ME.user_id, "workspace_id": ME.workspace_id},
    }
)

type AnyPlan = MessagePlan | FilePlan | ReactionPlan


def day(number: int) -> datetime:
    """Midnight UTC on a day of January 2026, when every planted item was made."""
    return datetime(2026, 1, number, tzinfo=UTC)


def sent(
    text: str = MESSAGE_TEXT,
    *,
    identifier: str = "1.0",
    channel: str = "C1",
    created_at: datetime | None = None,
) -> Message:
    """Your message in ``channel``, sent on January 1 unless given a time."""
    return items.message(
        identifier,
        channel,
        author=ME.user_id,
        created_at=created_at or day(1),
        text=text,
    )


def uploaded(
    identifier: str, *channels: str, size: int | None = 2048, on: int = 1
) -> File:
    """Your PDF upload shared in ``channels`` (none: orphaned), on day ``on``."""
    return items.file(
        identifier,
        *channels,
        owner=ME.user_id,
        created_at=day(on),
        file_type="pdf",
        size=size,
        name=PRIVATE_FILE_NAME,
    )


def reacted(message_id: str, name: str = "fire", *, on: int = 1) -> Reaction:
    """Your ``name`` reaction on a message in general sent on day ``on``."""
    return items.reaction(
        message_id,
        name,
        channel=GENERAL.id,
        user=ME.user_id,
        created_at=day(on),
        text=REACTED_TEXT,
    )


def report_of(
    plan: AnyPlan,
    *,
    apply: bool = False,
    verbose: bool = False,
    include: Sequence[str] = INCLUDE,
    exclude: Sequence[str] = (),
    older_than: str | None = None,
    newer_than: str | None = None,
    participants: Mapping[str, tuple[str, ...]] | None = None,
    selected_by: Mapping[str, str] | None = None,
) -> CleanupReport:
    """The plan's report, for the run that discovered it in workspace ``work``;
    ``selected_by`` is the inclusion that selected each channel, by its ID.

    As in the CLI, an orphaned file run is not scoped by selectors, and an
    empty exclusion list is left out.
    """
    orphaned = isinstance(plan, FilePlan) and plan.files_scope == "orphaned"
    included = () if orphaned else tuple(include)

    def context(subject: SubjectName) -> PlanContext:
        return PlanContext(
            subject=subject,
            mode="apply" if apply else "preview",
            workspace="work",
            include=included or None,
            exclude=None if orphaned or not exclude else tuple(exclude),
            sent=SentReferences(
                include=included,
                exclude=tuple(exclude),
                pinned_by={},
                workspace_id=ME.workspace_id,
            ),
            older_than=older_than,
            newer_than=newer_than,
            cap=None,
            participants=participants or {},
            selected_by=selected_by or {},
        )

    match plan:
        case MessagePlan():
            return MESSAGES.report(plan, context("messages"), verbose=verbose)
        case FilePlan():
            return FILES.report(plan, context("files"), verbose=verbose)
        case ReactionPlan():
            return REACTIONS.report(plan, context("reactions"), verbose=verbose)


def message_report(
    *messages: Message,
    channels: Sequence[Channel] = (GENERAL,),
    action: MessageAction = "delete",
    bounds: TimeBounds = ALL_DATES,
    identity: Identity = ME,
    apply: bool = False,
    verbose: bool = False,
    older_than: str | None = None,
    newer_than: str | None = None,
) -> CleanupReport:
    """The report of a message plan in ``channels``, by default general; one
    planted message by default."""
    return report_of(
        MessagePlan(
            provider=FAKE,
            identity=identity,
            channels=tuple(channels),
            messages=messages or (sent(),),
            bounds=bounds,
            action=action,
        ),
        apply=apply,
        verbose=verbose,
        older_than=older_than,
        newer_than=newer_than,
    )


def file_report(
    *files: File,
    apply: bool = False,
    verbose: bool = False,
    files_scope: FileScope = "channels",
) -> CleanupReport:
    """The report of a file plan in general, of orphaned files, or both."""
    return report_of(
        FilePlan(
            provider=FAKE,
            identity=ME,
            channels=() if files_scope == "orphaned" else (GENERAL,),
            files_scope=files_scope,
            files=files,
        ),
        apply=apply,
        verbose=verbose,
    )


def reaction_report(
    *reactions: Reaction,
    channels: Sequence[Channel] = (GENERAL,),
    apply: bool = False,
    verbose: bool = False,
) -> CleanupReport:
    """The report of a reaction plan in ``channels``."""
    return report_of(
        ReactionPlan(
            provider=FAKE,
            identity=ME,
            channels=tuple(channels),
            reactions=reactions,
        ),
        apply=apply,
        verbose=verbose,
    )


def subject_report(
    subject: SubjectName,
    *,
    count: int = 1,
    apply: bool = False,
    verbose: bool = False,
    action: MessageAction = "delete",
) -> CleanupReport:
    """``count`` eligible items of ``subject`` in general; ``action`` for messages."""
    match subject:
        case "messages":
            plan = MessagePlan(
                provider=FAKE,
                identity=ME,
                channels=(GENERAL,),
                messages=tuple(sent(identifier=f"{index}.0") for index in range(count)),
                action=action,
            )
            return report_of(plan, apply=apply, verbose=verbose)
        case "files":
            files = (uploaded(f"F{index}", "C1") for index in range(count))
            return file_report(*files, apply=apply, verbose=verbose)
        case "reactions":
            reactions = (reacted(f"{index}.0") for index in range(count))
            return reaction_report(*reactions, apply=apply, verbose=verbose)


def failure(
    subject: SubjectName,
    index: int = 0,
    *,
    code: str = "denied",
    uncertain: bool = False,
    reason: str | None = None,
) -> AnyFailure:
    """A failure of the ``index``-th item ``subject_report`` plans."""
    match subject:
        case "messages":
            return MessageFailure(
                channel_id="C1",
                message_id=f"{index}.0",
                code=code,
                uncertain=uncertain,
                reason=reason,
            )
        case "files":
            return FileFailure(
                file_id=f"F{index}", code=code, uncertain=uncertain, reason=reason
            )
        case "reactions":
            return ReactionFailure(
                channel_id="C1",
                message_id=f"{index}.0",
                name="fire",
                code=code,
                uncertain=uncertain,
                reason=reason,
            )


def finished(
    report: CleanupReport, result: CleanupResult, *, interrupted: bool = False
) -> CleanupReport:
    """The report once a run recorded ``result``, as the command adds it:
    stopped early when the result leaves items unattempted."""
    return with_result(report, result, interrupted=interrupted)


def timed(report: CleanupReport, seconds: float) -> CleanupReport:
    """The report with the run's duration, which the command adds last."""
    return report.model_copy(update={"duration_seconds": seconds})


def plain_console(width: int = 140) -> Console:
    """A recording console without colour, ``width`` columns wide."""
    return Console(
        file=StringIO(),
        record=True,
        width=width,
        force_terminal=False,
        color_system=None,
        highlight=False,
    )


def rendered(report: CleanupReport, *, verbose: bool = False, width: int = 140) -> str:
    """The table view of ``report``, as the command prints it, as plain text."""
    console = plain_console(width)
    render_cleanup(report, console, verbose=verbose)
    return console.export_text()


def colour_console(width: int = 140) -> Console:
    """A recording console of a colour terminal, ``width`` columns wide."""
    return Console(
        file=StringIO(),
        record=True,
        width=width,
        force_terminal=True,
        color_system="truecolor",
        no_color=False,
        highlight=False,
    )


def styled(report: CleanupReport, *, verbose: bool = False, width: int = 140) -> Text:
    """The table view of ``report`` with the styles a colour terminal shows."""
    console = colour_console(width)
    render_cleanup(report, console, verbose=verbose)
    return Text.from_ansi(console.export_text(styles=True))


def unwrapped(output: str) -> str:
    """The words of ``output`` on one line, without frames or wrapping."""
    return " ".join(output.replace("│", " ").split())


def failure_reasons(output: str) -> list[str]:
    """The rows under "Why they failed:" in the result panel, each as
    "COUNT REASON", spaces collapsed; empty when the panel has none."""
    if "Why they failed:" not in output:
        return []
    rows: list[str] = []
    for line in output.split("Why they failed:", 1)[1].splitlines()[1:]:
        row = line.strip().strip("│").strip()
        if not row or line.startswith("╰"):
            break
        rows.append(" ".join(row.split()))
    return rows


def _rows(output: str) -> list[list[str]]:
    """The header and data cells of the first table in ``output``."""
    rows: list[list[str]] = []
    for line in output.splitlines():
        if line.startswith("╰"):
            break
        if "│" in line:
            rows.append([cell.strip() for cell in line.split("│")[1:-1]])
    return rows


def table_rows(output: str, title: str) -> list[list[str]]:
    """The header and data cells of the table that follows ``title``."""
    return _rows(output.split(title, 1)[1])


def failure_table(output: str) -> list[list[str]]:
    """The header and data cells of the verbose failure table, which follows
    the result panel; empty without one."""
    # The result panel is the last panel the run prints.
    after_panel = output.rsplit("╭─ ", 1)[1].split("\n╰", 1)[1]
    return _rows(after_panel.split("\n", 1)[1]) if "\n" in after_panel else []


def styles_at(output: Text, value: str) -> list[Style]:
    """The style of every character of every occurrence of ``value``."""
    console = Console(color_system="truecolor")
    plain = output.plain
    styles: list[Style] = []
    start = plain.find(value)
    assert start >= 0, value
    while start >= 0:
        styles.extend(
            output.get_style_at_offset(console, offset)
            for offset in range(start, start + len(value))
        )
        start = plain.find(value, start + 1)
    return styles


def assert_role(output: Text, value: str, role: str) -> None:
    """Every occurrence of ``value`` has the colour and boldness of ``role``."""
    expected = Style.parse(role)
    for style in styles_at(output, value):
        assert _colour(style.color) == _colour(expected.color), value
        assert bool(style.bold) == bool(expected.bold), value


def _colour(color: Color | None) -> ColorTriplet | None:
    """What a colour shows, however it is named: ANSI output names a standard
    colour by number, a style by name. The default colour shows none."""
    if color is None or color.is_default:
        return None
    return color.get_truecolor()
