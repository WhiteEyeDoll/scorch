"""The plan view: the plan panel, the channel table, and the verbose item list."""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Literal

from rich.console import Console
from rich.table import Table
from rich.text import Text

from scorch.cleanup import MessageScope
from scorch.cli.pager import show_tables
from scorch.cli.render.items import item_rows
from scorch.cli.render.widgets import (
    KindedCell,
    account_grid,
    cell_text,
    heading,
    human_size,
    lines_text,
    print_panel,
    print_table,
    renamed_note,
)
from scorch.cli.reports import CleanupReport, ReferenceEntry
from scorch.cli.subjects import Subject, subject_named
from scorch.cli.theme import palette
from scorch.cli.wording import counted, word
from scorch.models import Record
from scorch.providers.models import ChannelKind, FileReach, OpaqueId, ReferenceKind
from scorch.providers.values import REDACTION_TEXT

_KIND_CELLS: Mapping[ChannelKind, str] = MappingProxyType(
    {
        "public": "public",
        "private": "private",
        "direct": "direct message",
        "group_direct": "group direct message",
    }
)


def _size_text(report: CleanupReport) -> str | None:
    """The size of the files to delete; a share taken out frees nothing, so a
    plan that deletes no file has none."""
    unknown = report.unknown_sizes
    deleted = report.eligible - report.shares_to_remove
    if not deleted:
        return None
    if unknown == deleted:
        return "size unknown"
    text = human_size(report.total_size)
    if unknown:
        text += f" (+{unknown:,} of unknown size)"
    return text


# What a message plan's span dates, where it is not only when messages were
# sent: a scheduled message is dated by when it is to be sent.
_SPAN_VERBS: Mapping[MessageScope | None, str] = MappingProxyType(
    {"scheduled": "to be sent", "sent_and_scheduled": "dated"}
)


def _span_phrase(report: CleanupReport, verb: str) -> str:
    """``sent 2026-01-03 – 2026-01-09``; always a range, even within one day."""
    oldest, newest = report.oldest, report.newest
    if oldest is None or newest is None:
        return ""
    return f"{verb} {oldest.date().isoformat()} – {newest.date().isoformat()}"


def _channels_phrase(report: CleanupReport) -> str:
    """Where the items are: " in X of Y channels", or " in Y channels" when
    every channel discovery covered has some.

    Orphaned files have no channel: they are counted apart, and a run of
    orphaned files only names no channels.
    """
    if report.files_scope == "orphaned":
        return ""
    covered = len(report.channels)
    noun = word(covered, "channel", "channels")
    with_items = sum(1 for channel in report.channels if channel.count)
    where = (
        f"{with_items:,} of {covered:,} {noun}"
        if 0 < with_items < covered
        else f"{covered:,} {noun}"
    )
    if report.files_scope == "channels_and_orphaned":
        orphaned = report.orphaned
        return f" · {report.eligible - orphaned:,} in {where} · {orphaned:,} orphaned"
    if report.messages_scope == "sent_and_scheduled":
        return f" in {where} · {report.scheduled:,} scheduled"
    return f" in {where}"


def _scope_suffix(report: CleanupReport, subject: Subject) -> str:
    """After the eligible count: the reacted messages, the channels, the size,
    and the date span, as far as the subject counts them."""
    channels = _channels_phrase(report)
    if not report.eligible:
        return channels
    if subject.scope_detail == "reacted_messages":
        messages = counted(report.reacted_messages, "message", "messages")
        channels = f" on {messages}{channels}"
    size = _size_text(report) if subject.scope_detail == "size" else None
    parts = [] if size is None else [size]
    verb = _SPAN_VERBS.get(report.messages_scope, subject.span_verb)
    span = _span_phrase(report, verb)
    if span:
        parts.append(span)
    return channels + "".join(f" · {part}" for part in parts)


def _instant_text(instant: datetime) -> str:
    """A UTC instant to the minute, or to the second when it has seconds."""
    precision = "seconds" if instant.second else "minutes"
    shown = instant.replace(tzinfo=None).isoformat(" ", timespec=precision)
    return f"{shown} UTC"


def _dates_text(report: CleanupReport) -> str:
    """The effective UTC interval: from its start, up to its excluded end."""
    parts: list[str] = []
    if report.start:
        rolling = f"Newer than {report.newer_than} · " if report.newer_than else ""
        parts.append(f"{rolling}From {_instant_text(report.start)}")
    if report.end:
        retention = f"Older than {report.older_than} · " if report.older_than else ""
        parts.append(f"{retention}Until {_instant_text(report.end)}")
    elif parts:
        parts.append("no upper limit")
    return " · ".join(parts) if parts else "All dates"


# Said in the plan and again where the change is confirmed.
_MAY_DELETE_OTHERS = (
    "This account may delete what other people wrote. Scorch changes only "
    "what the service reports as yours, but the service would not refuse a "
    "mistake"
)


def _notes(report: CleanupReport, subject: Subject) -> list[str]:
    """What the plan leaves out or cannot check, one note per line."""
    # Every note is escaped when printed.
    notes = [_MAY_DELETE_OTHERS] if report.may_delete_others else []
    notes.extend(renamed_note(entry) for entry in report.renamed)
    if report.ineligible:
        notes.append(_ineligible_note(report, subject))
    notes.extend(_file_notes(report))
    if report.not_editable:
        count = report.not_editable
        notes.append(
            f"{count:,} of your {word(count, 'message is', 'messages are')} where "
            "the service refuses edits and left out; redact with "
            "--delete-on-failure to delete them instead"
        )
    notes.extend(limitation.message for limitation in report.limitations)
    if report.stale_candidates:
        count = report.stale_candidates
        notes.append(f"{counted(count, 'stale candidate', 'stale candidates')} dropped")
    if report.history_limited:
        notes.append("Older history is hidden by the service")
    if report.scanned:
        notes.append(
            "Channel history was scanned within the date limits instead of "
            "listing your reactions directly"
        )
    return notes


def _file_notes(report: CleanupReport) -> list[str]:
    """What a file plan leaves where it is, and what it reaches beyond the
    chosen channels."""
    notes: list[str] = []
    if report.shared_elsewhere:
        count = report.shared_elsewhere
        notes.append(
            f"{counted(count, 'file is', 'files are')} also shared outside the "
            f"scope and {word(count, 'was', 'were')} skipped"
        )
    if report.kept_in_channels:
        count = report.kept_in_channels
        notes.append(
            f"{counted(count, 'file stays', 'files stay')} in a chosen channel "
            "where someone else's message holds it, or one Scorch cannot edit"
        )
    notes.extend(_confirmation_warnings(report, limitations=False))
    return notes


def _shared_further_note(count: int, where: str) -> str:
    """That ``count`` files to delete are also shared ``where``, such as "in
    channels you did not choose", and are removed there too."""
    return (
        f"{counted(count, 'file is', 'files are')} also shared {where}; deleting "
        f"{word(count, 'it', 'them')} removes {word(count, 'it', 'them')} there too"
    )


def _taken_out_note(count: int) -> str:
    return (
        f"{counted(count, 'share is', 'shares are')} only taken out of the chosen "
        "channels; those files stay wherever else they are shared"
    )


def _confirmation_warnings(
    report: CleanupReport, *, limitations: bool = True
) -> tuple[str, ...]:
    """What the prompt that confirms the change repeats from the plan: that
    the account may delete what others wrote, where a file plan reaches
    beyond the chosen channels, and what it leaves there, then the provider's
    limitations marked for it, unless ``limitations`` is false."""
    warnings = [_MAY_DELETE_OTHERS] if report.may_delete_others else []
    if report.shared_beyond:
        warnings.append(
            _shared_further_note(report.shared_beyond, "in channels you did not choose")
        )
    if report.shares_to_remove:
        warnings.append(_taken_out_note(report.shares_to_remove))
    if report.hidden_shares:
        warnings.append(
            _shared_further_note(report.hidden_shares, "where you cannot see")
        )
    if report.unsent_shares:
        warnings.append(
            _shared_further_note(report.unsent_shares, "in messages not sent yet")
        )
    if limitations:
        warnings.extend(report.at_confirmation)
    return tuple(warnings)


# How long after its plan was found a prompt says how old the plan is: long
# enough for the plan to have been read, such as page by page.
_PLAN_AGE_SHOWN_AFTER = 180


def confirmation_prompt(
    report: CleanupReport, request: str, *, planned_seconds_ago: float = 0
) -> str:
    """``request``, such as ``Type DELETE to ...``, then each warning the
    plan repeats where the change is confirmed, the provider's limitations
    in their own words; first how long ago the plan was found, when that is
    a few minutes or more."""
    parts = [request, *_confirmation_warnings(report)]
    if planned_seconds_ago >= _PLAN_AGE_SHOWN_AFTER:
        minutes = int(planned_seconds_ago // 60)
        parts.insert(0, f"Planned {minutes} min ago; nothing has been found again")
    return ". ".join(parts)


def _ineligible_note(report: CleanupReport, subject: Subject) -> str:
    """How many items are not eligible, and why: the provider's reasons, and
    the subject's general one for the rest."""
    count = report.ineligible
    lead = f"{count:,} of your {subject.plural} {word(count, 'is', 'are')} not eligible"
    if not report.ineligible_reasons:
        # The provider decides what cannot be changed; a listing that
        # contradicted itself makes an item ineligible too.
        return f"{lead} ({subject.ineligible_reason})"
    parts = [
        f"{entry.count:,} {entry.reason.message}" for entry in report.ineligible_reasons
    ]
    rest = count - sum(entry.count for entry in report.ineligible_reasons)
    if rest:
        parts.append(f"{rest:,} for another reason ({subject.ineligible_reason})")
    return f"{lead}: {'; '.join(parts)}"


# How the plan counts inclusions and exclusions, and the channel table words
# the one that selected a channel: by the way it selects, in this order, a
# pinned entry as pinned whatever it was saved as, and one the provider does
# not classify as written. Each kind's words for one and for several.
type _EntryGroup = ReferenceKind | Literal["pinned", "as_written"]
_GROUP_WORDS: Mapping[_EntryGroup, tuple[str, str]] = MappingProxyType(
    {
        "pinned": ("pinned", "pinned"),
        "name": ("by name", "by name"),
        "id": ("ID", "IDs"),
        "set": ("set", "sets"),
        "pattern": ("pattern", "patterns"),
        "as_written": ("as written", "as written"),
    }
)
# Said once under the lists, only when an entry is looked up by its name.
_BY_NAME_HINT = "By name entries follow renames · scorch pin keeps them"


def _entry_group(entry: ReferenceEntry) -> _EntryGroup:
    if entry.pinned_as is not None:
        return "pinned"
    return "as_written" if entry.kind is None else entry.kind


def _entries_text(entries: Sequence[ReferenceEntry]) -> Text:
    """``15 entries · 11 pinned, 1 by name, 1 ID``: the entries of one list
    counted by kind; the entries themselves are left out, so a long list
    cannot push the scope off the screen."""
    counts = Counter(_entry_group(entry) for entry in entries)
    kinds = ", ".join(
        counted(counts[group], *words)
        for group, words in _GROUP_WORDS.items()
        if counts[group]
    )
    return Text(f"{counted(len(entries), 'entry', 'entries')} · {kinds}")


def _selected_by_cell(entry: ReferenceEntry) -> KindedCell | str:
    """The inclusion that selected a channel, its kind before its selector,
    such as ``pinned · general`` or ``pattern · project-*``; a name or an ID
    alone, since the row shows the channel's."""
    group = _entry_group(entry)
    if group in {"name", "id"}:
        return KindedCell(kind=_GROUP_WORDS[group][0])
    if group == "as_written":
        return entry.reference
    shown = entry.pinned_as if entry.pinned_as is not None else entry.reference
    return KindedCell(kind=_GROUP_WORDS[group][0], value=shown)


def _add_request_rows(details: Table, report: CleanupReport) -> None:
    """What was asked: the dates, and the inclusions and exclusions counted."""
    details.add_row("Dates", cell_text(_dates_text(report)))
    if report.files_scope == "orphaned":
        # A run of orphaned files only is not scoped by inclusions.
        details.add_row(
            "Files", Text("Orphaned · your uploads with no share you can see")
        )
    lists = (("Include", report.include or ()), ("Exclude", report.exclude or ()))
    for label, entries in lists:
        if entries:
            details.add_row(label, _entries_text(entries))
    if any(_entry_group(entry) == "name" for _, entries in lists for entry in entries):
        details.add_row("", Text(_BY_NAME_HINT, style=palette().muted))
    if report.files_scope == "channels_and_orphaned":
        details.add_row(
            "Files",
            Text(
                "In these channels, and orphaned: your uploads with no share you "
                "can see, from the whole workspace"
            ),
        )
    if report.messages_scope is not None and report.messages_scope != "sent":
        details.add_row("Messages", Text(_MESSAGES_SCOPES[report.messages_scope]))
    # Said only where a file reaches beyond the chosen channels.
    if report.file_reach is not None and (
        report.shares_to_remove or report.shared_beyond or report.unsent_shares
    ):
        details.add_row("Reach", Text(_REACH[report.file_reach]))


# Which messages a run covers besides the ones sent in these channels.
_MESSAGES_SCOPES: Mapping[MessageScope, str] = MappingProxyType(
    {
        "sent": "Sent in these channels",
        "scheduled": (
            "Scheduled · your messages scheduled to be sent in these channels, "
            "not sent yet"
        ),
        "sent_and_scheduled": (
            "Sent in these channels, and those you scheduled to be sent there"
        ),
    }
)


# What happens to a file also shared in channels outside the chosen ones.
_REACH: Mapping[FileReach, str] = MappingProxyType(
    {
        "selected": (
            "A file also shared beyond the chosen channels is only taken out of "
            "them (--whole-files deletes it)"
        ),
        "everywhere": (
            "A file also shared beyond the chosen channels is deleted there too, "
            "unless an excluded channel holds it, or will once a message of yours "
            "not sent yet is sent"
        ),
    }
)


def _add_found_rows(details: Table, report: CleanupReport, subject: Subject) -> None:
    """What was found: the scope, and notes on what it leaves out."""
    scope = Text()
    emphasis = palette().emphasis
    shares = report.shares_to_remove
    eligible = report.eligible - shares
    scope.append(f"{eligible:,}", style=emphasis)
    scope.append(f" eligible {word(eligible, subject.singular, subject.plural)}")
    if shares:
        scope.append(" to delete · ")
        scope.append(f"{shares:,}", style=emphasis)
        scope.append(f" {word(shares, 'share', 'shares')} to take out")
    scope.append(_scope_suffix(report, subject))
    details.add_row("Scope", scope)
    notes = _notes(report, subject)
    if notes:
        details.add_row("Notes", lines_text(notes))


def _add_action_rows(details: Table, report: CleanupReport, subject: Subject) -> None:
    """What will be done; only an authorization plan states it.

    A preview is read-only and implies neither deletion nor redaction.
    """
    words = subject.words(report.action)
    # The Notes row states every limitation and the confirmation prompt repeats the
    # ones marked for confirmation, so the Action row does not.
    summary = words.summary
    # A scheduled message is only ever deleted, whatever the fallback.
    if words.redacts and report.messages_scope == "sent_and_scheduled":
        summary += " · scheduled messages are only deleted"
    details.add_row("Action", Text(summary))
    if words.redacts:
        details.add_row("Marker", Text(REDACTION_TEXT))
        details.add_row(
            "Warning",
            Text(
                "Redaction edits content; it is not erasure. Original content "
                "may remain in retained history, exports, uploads, or other "
                "users’ quotes/replies.",
                style=palette().warning,
            ),
        )


def render_plan_panel(report: CleanupReport, console: Console) -> None:
    """The plan panel: who and where, what was asked, what was found, and—on
    authorization plans only—what will be done."""
    subject = subject_named(report.subject)
    words = subject.words(report.action)
    preview = report.mode == "preview"
    details = account_grid(report.configuration, report.identity)
    details.add_row("", "")
    _add_request_rows(details, report)
    details.add_row("", "")
    _add_found_rows(details, report, subject)
    if not preview:
        details.add_row("", "")
        _add_action_rows(details, report, subject)
    print_panel(
        console,
        details,
        title=heading(
            "Preview (no changes)" if preview else words.title,
            palette().preview if preview else palette().apply,
        ),
        subtitle=words.preview if preview else words.warning,
        subtitle_style=palette().preview if preview else palette().warning,
    )


class ChannelRow(Record):
    """A channel in the channel table; ``type`` is a column only when the
    provider gave any channel's kind, and ``selected_by`` only when it said
    which inclusion selected any channel."""

    name: str
    type: str | None = None
    id: OpaqueId
    selected_by: KindedCell | str | None = None
    count: int


def _render_channels(report: CleanupReport, console: Console) -> None:
    """The channels with something to change, one row each with its count.

    A set can cover hundreds of channels, so the Scope row counts the others;
    the JSON report lists every channel in scope.
    """
    listed = [channel for channel in report.channels if channel.count]
    if not listed:
        return
    console.print()
    console.print(Text("# Channels", style=palette().header))
    typed = any(channel.kind is not None for channel in listed)
    selected = any(channel.selected_by is not None for channel in listed)
    rows: list[ChannelRow] = []
    for channel in listed:
        name = channel.label or channel.name or channel.id
        if typed:
            kind = "unknown" if channel.kind is None else _KIND_CELLS[channel.kind]
        if selected:
            by = channel.selected_by
            selected_by = "unknown" if by is None else _selected_by_cell(by)
        rows.append(
            ChannelRow(
                name=name
                if channel.renamed is None
                else f"{name} (pinned as {channel.pinned_as})",
                type=kind if typed else None,
                id=channel.id,
                selected_by=selected_by if selected else None,
                count=channel.count,
            )
        )
    print_table(console, rows)


def _render_items(report: CleanupReport, console: Console) -> None:
    """The verbose item list; a report holds only what its subject may show."""
    console.print()
    console.print(Text(subject_named(report.subject).heading, style=palette().header))
    names = {
        channel.id: channel.label or channel.name or channel.id
        for channel in report.channels
    }
    print_table(console, item_rows(report, names), lines=True)


def _render_tables(report: CleanupReport, console: Console, *, verbose: bool) -> None:
    """The channel table; ``verbose`` adds the item list with content."""
    _render_channels(report, console)
    if verbose:
        _render_items(report, console)


def _listed(report: CleanupReport, *, verbose: bool) -> str:
    """What the tables list: ``12 channels and 340 messages``."""
    listed = counted(
        sum(1 for channel in report.channels if channel.count), "channel", "channels"
    )
    if verbose:
        subject = subject_named(report.subject)
        listed += f" and {counted(report.eligible, subject.singular, subject.plural)}"
    return f"{listed} to list"


def render_plan(
    report: CleanupReport, console: Console, *, verbose: bool, paging: bool = False
) -> None:
    """Plan panel and channel list; ``verbose`` adds the item list with
    content. With ``paging``, tables taller than a terminal's screen are
    offered in the pager (``show_tables``)."""
    render_plan_panel(report, console)
    show_tables(
        console,
        partial(_render_tables, report, verbose=verbose),
        summary=_listed(report, verbose=verbose),
        paging=paging,
    )
