"""The palette, and which role each part of a plan or result is shown in."""

import re
from io import StringIO
from pathlib import Path

import pytest
from rich.color import Color, ColorSystem, ColorType
from rich.color_triplet import ColorTriplet
from rich.console import Console
from rich.style import Style
from rich.text import Text

from scorch.cleanup import CleanupResult, MessagePlan
from scorch.cli.render.cleanup import render_cleanup
from scorch.cli.theme import (
    DARK,
    LIGHT,
    NEUTRAL,
    WORDMARK,
    Palette,
    drawing_in,
    palette,
    palette_for,
)
from scorch.providers.models import Channel
from tests.support.ansi import colour_styles
from tests.support.fake import FAKE
from tests.support.items import ME
from tests.support.reports import (
    assert_role,
    failure,
    finished,
    message_report,
    rendered,
    report_of,
    sent,
    styled,
    subject_report,
    timed,
)

pytestmark = pytest.mark.usefixtures("xterm_environment")


def _palette_rgb(style: str, color_system: ColorSystem) -> ColorTriplet:
    parsed = Style.parse(style)
    assert parsed.bgcolor is None, style
    assert parsed.color is not None, style
    assert not parsed.color.is_default, style
    return parsed.color.downgrade(color_system).get_truecolor()


def _contrast_ratio(foreground: ColorTriplet, background: ColorTriplet) -> float:
    """WCAG contrast from linearized sRGB relative luminance."""

    def luminance(color: ColorTriplet) -> float:
        linear = [
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
            for channel in color.normalized
        ]
        return sum(
            weight * channel
            for weight, channel in zip((0.2126, 0.7152, 0.0722), linear, strict=True)
        )

    darker, lighter = sorted((luminance(foreground), luminance(background)))
    return (lighter + 0.05) / (darker + 0.05)


def after(output: Text, marker: str) -> Text:
    """The part of ``output`` from ``marker`` on, with its styles."""
    return output[output.plain.index(marker) :]


def assert_roles(output: Text, roles: dict[str, str]) -> None:
    for value, role in roles.items():
        assert_role(output, value, role)


def test_brand_and_accent_match_the_canonical_logo_colors():
    logo = Path(__file__).resolve().parents[3] / "assets" / "scorch.svg"
    logo_colors = set(
        re.findall(r"#[0-9a-fA-F]{6}\b", logo.read_text(encoding="utf-8"))
    )
    for style, canonical in ((DARK.brand, "#ed822e"), (DARK.accent, "#bea04b")):
        assert Style.parse(style).color == Color.parse(canonical), style
        assert canonical in logo_colors


COLOUR_SYSTEMS = pytest.mark.parametrize(
    "color_system",
    [ColorSystem.TRUECOLOR, ColorSystem.EIGHT_BIT],
    ids=["truecolor", "256"],
)
# The palettes made for one background, and backgrounds of that kind.
BACKGROUNDS = pytest.mark.parametrize(
    ("palette", "background"),
    [
        *(
            pytest.param(DARK, colour, id=f"dark-on-{colour}")
            for colour in ("#151e22", "#242727", "#30363b")
        ),
        *(
            pytest.param(LIGHT, colour, id=f"light-on-{colour}")
            for colour in ("#ffffff", "#fdf6e3", "#eeeeee")
        ),
    ],
)
COLOURED = pytest.mark.parametrize("palette", [DARK, LIGHT], ids=["dark", "light"])


@COLOUR_SYSTEMS
@COLOURED
@pytest.mark.parametrize(
    "roles",
    [
        ("border", "header", "body", "label", "emphasis"),
        (
            "header",
            "table_header",
            "body",
            "label",
            "muted",
            "number",
            "emphasis",
        ),
        ("apply", "success", "warning", "error"),
    ],
    ids=["primary", "table", "functional"],
)
def test_palette_roles_keep_distinct_nondefault_colors(
    palette: Palette, roles: tuple[str, ...], color_system: ColorSystem
):
    styles = palette.model_dump(include=set(roles))
    colors = [_palette_rgb(style, color_system) for style in styles.values()]
    assert len(set(colors)) == len(roles), colors


@pytest.mark.parametrize(
    "palette", [DARK, LIGHT, NEUTRAL], ids=["dark", "light", "neutral"]
)
def test_key_text_roles_retain_bold_emphasis(palette: Palette):
    for style in (
        palette.header,
        palette.table_header,
        palette.number,
        palette.emphasis,
        palette.warning,
        palette.error,
    ):
        assert Style.parse(style).bold, style


def test_the_neutral_palette_keeps_text_in_the_terminals_own_colours():
    for style in (NEUTRAL.body, NEUTRAL.label, NEUTRAL.table_header, NEUTRAL.number):
        color = Style.parse(style).color
        assert color is None or color.is_default, style
    # Accents are the ANSI colours a terminal's theme adapts to its background.
    for style in (NEUTRAL.header, NEUTRAL.preview, NEUTRAL.success, NEUTRAL.error):
        color = Style.parse(style).color
        assert color is not None, style
        assert color.type == ColorType.STANDARD, style


@COLOUR_SYSTEMS
@BACKGROUNDS
@pytest.mark.parametrize(
    ("role", "minimum"),
    [
        *(
            pytest.param(role, 4.5, id=role)
            for role in (
                "header",
                "table_header",
                "label",
                "muted",
                "number",
                "emphasis",
                "brand",
                "accent",
                "preview",
                "apply",
                "success",
                "warning",
                "error",
            )
        ),
        pytest.param("body", 7.0, id="body"),
        *(pytest.param(role, 3.0, id=role) for role in ("border", "track", "progress")),
    ],
)
def test_palette_contrast_on_its_terminal_backgrounds(
    *,
    palette: Palette,
    role: str,
    minimum: float,
    background: str,
    color_system: ColorSystem,
):
    style = palette.model_dump()[role]
    foreground = _palette_rgb(style, color_system)
    ratio = _contrast_ratio(foreground, Color.parse(background).get_truecolor())
    assert ratio >= minimum, (
        f"{style} ({foreground.hex}) on {background}: {ratio:.2f}:1 < {minimum}:1"
    )


@pytest.mark.parametrize(
    ("mode", "colorfgbg", "chosen"),
    [
        ("dark", "0;15", DARK),
        ("light", "15;0", LIGHT),
        # rxvt's convention: the last field is the background's ANSI colour.
        ("auto", "15;0", DARK),
        ("auto", "7;default;8", DARK),
        ("auto", "0;15", LIGHT),
        ("auto", "0;default;7", LIGHT),
        # Nothing, or nothing a palette is made for: the terminal's own colours.
        ("auto", None, NEUTRAL),
        ("auto", "", NEUTRAL),
        ("auto", "default;default", NEUTRAL),
        ("auto", "0;16", NEUTRAL),
        ("auto", "0;-1", NEUTRAL),
    ],
)
def test_a_mode_chooses_its_palette(mode, colorfgbg, chosen):
    assert palette_for(mode, colorfgbg=colorfgbg) == chosen


def test_views_drawn_outside_an_invocation_use_the_dark_palette():
    assert palette() == DARK
    with drawing_in(LIGHT):
        assert palette() == LIGHT
    assert palette() == DARK


@pytest.mark.parametrize(
    ("apply", "title", "accent", "subtitle", "subtitle_role"),
    [
        (False, "Preview (no changes)", DARK.preview, "Read-only", DARK.preview),
        (True, "Deletion plan", DARK.apply, "⚠ Permanent deletion", DARK.warning),
    ],
    ids=["preview", "authorization"],
)
def test_plan_panel_frames_and_text_use_their_theme_roles(
    *, apply, title, accent, subtitle, subtitle_role
):
    report = message_report(sent("[red]literal body[/red]"), apply=apply, verbose=True)
    output = styled(report, verbose=True)
    assert_roles(
        output,
        {
            "SCORCH": f"bold {DARK.brand}",
            # Rich draws a panel title in bold.
            title: f"bold {accent}",
            subtitle: subtitle_role,
            "Configuration": DARK.label,
            "Workspace": DARK.label,
            f"{FAKE}/work": DARK.emphasis,
            ME.workspace_id: DARK.emphasis,
            "# Channels": DARK.header,
            "✉ Messages": DARK.header,
            # Every frame, the panel's and the tables', is drawn in one colour.
            "╭": DARK.border,
            "╰": DARK.border,
            "│": DARK.border,
        },
    )
    assert output.plain.count("╭") == 3
    assert "┏" not in output.plain
    # A message's body stands apart from its metadata.
    assert_roles(
        after(output, "✉ Messages"),
        {
            "Channel": DARK.table_header,
            "Sent at": DARK.table_header,
            "Text": DARK.table_header,
            "general": DARK.body,
            "[red]literal body[/red]": DARK.body,
            "2026-01-01 00:00:00Z": DARK.muted,
        },
    )


@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.parametrize("failed", [0, 1])
def test_result_keeps_frame_and_text_colors_separate_with_status_in_title(
    stopped, failed
):
    # A stopped run leaves its last item unattempted.
    result = CleanupResult(
        eligible=2 if stopped else 1,
        deleted=1 - failed,
        failed=failed,
        failures=(failure("messages"),) * failed,
    )
    report = finished(
        subject_report("messages", count=result.eligible, apply=True, verbose=True),
        result,
    )
    output = styled(report, verbose=True)
    title = (
        "⚠ Stopped before finishing"
        if stopped
        else "✗ Finished with failures"
        if failed
        else "✓ Finished"
    )
    assert_roles(
        output,
        {
            # The heading of every panel is bold.
            title: f"bold {DARK.error if stopped or failed else DARK.success}",
            "─────": DARK.border,
            f"of {result.eligible} eligible": DARK.muted,
        },
    )
    if failed:
        assert_roles(output, {"Failed ": DARK.body})
        count = output.plain.index("Failed ") + len("Failed ")
        assert_role(output[count : count + 1], "1", f"bold {DARK.error}")
    else:
        assert "Failed" not in output.plain
    # The result panel, then the verbose failure table when anything failed.
    assert output.plain.count("╭") == 1 + failed
    if failed:
        table = output[output.plain.rindex("╭") :]
        assert_roles(table, {"╭": DARK.border, "Code": DARK.table_header})


def test_channels_table_renders_semantic_roles_and_right_aligned_counts():
    report = message_report(
        *(sent(identifier=f"{index}.0", channel="room") for index in range(12)),
        *(sent(identifier=f"{index}.1", channel="next") for index in range(3)),
        channels=(
            Channel(id="room", name="[red]general[/red]"),
            Channel(id="next", name="random"),
        ),
    )
    channels = after(styled(report), "# Channels")
    assert_roles(
        channels,
        {
            "# Channels": DARK.header,
            "Name": DARK.table_header,
            "ID": DARK.table_header,
            "Count": DARK.table_header,
            "[red]general[/red]": DARK.body,
            "random": DARK.body,
            "room": DARK.muted,
            "next": DARK.muted,
            "12": DARK.number,
            "3": DARK.number,
        },
    )
    rows = channels.plain.splitlines()
    larger = next(line for line in rows if "room" in line).split("│")[-2]
    smaller = next(line for line in rows if "next" in line).split("│")[-2]
    assert larger.strip() == "12"
    assert smaller.strip() == "3"
    assert len(larger.rstrip()) == len(smaller.rstrip())


def test_an_empty_item_list_is_a_muted_no_results():
    plan = MessagePlan(
        provider=FAKE,
        identity=ME,
        channels=(Channel(id="C1", name="g"),),
        messages=(),
    )
    output = styled(report_of(plan, verbose=True), verbose=True)
    assert output.plain.count("No results.") == 1
    assert_role(output, "No results.", DARK.muted)


@pytest.mark.parametrize(
    ("subject", "identifiers"),
    [
        ("files", {"File ID": DARK.table_header, "F0": DARK.muted}),
        (
            "reactions",
            {
                "Reaction": DARK.table_header,
                "C1": DARK.muted,
                "0.0": DARK.muted,
                "fire": DARK.muted,
            },
        ),
        (
            "messages",
            {
                "Channel ID": DARK.table_header,
                "Message ID": DARK.table_header,
                "0.0": DARK.muted,
            },
        ),
    ],
)
def test_failure_tables_mute_identifiers_highlight_codes_and_drop_kind(
    subject, identifiers
):
    report = finished(
        subject_report(subject, apply=True, verbose=True),
        CleanupResult(eligible=1, failed=1, failures=(failure(subject),)),
    )
    output = styled(timed(report, 3.25), verbose=True)
    assert_roles(
        output,
        {
            **identifiers,
            "denied": DARK.error,
            "Why they failed:": DARK.label,
            "of 1 eligible": DARK.muted,
            "Time taken: 3.25 seconds": DARK.muted,
        },
    )
    assert_role(
        after(output, "File ID" if subject == "files" else "Channel ID"),
        "Code",
        DARK.table_header,
    )


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("width", [45, 80, 140])
def test_flames_and_section_icons_keep_readable_labels_without_color(apply, width):
    report = message_report(sent("Literal message"), apply=apply, verbose=True)
    output = rendered(report, width=width, verbose=True)
    assert f"{WORDMARK} · " in output
    assert "# Channels" in output
    assert "✉ Messages" in output
    assert ("⚠ Permanent deletion" if apply else "Read-only") in output
    message_cells = [
        line.split("│")[-2].strip()
        for line in output.split("✉ Messages", 1)[1].splitlines()
        if "│" in line
    ]
    assert "Literalmessage" in "".join(message_cells).replace(" ", "")
    assert "\x1b" not in output


@pytest.mark.parametrize("apply", [False, True])
@pytest.mark.parametrize("no_color", [False, True])
def test_logo_palette_respects_no_color_without_changing_content(
    apply, no_color, monkeypatch
):
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    stream = StringIO()
    console = Console(
        file=stream,
        width=140,
        force_terminal=True,
        color_system="truecolor",
        highlight=False,
    )
    report = message_report(
        sent("[red]literal message[/red]"), apply=apply, verbose=True
    )
    render_cleanup(report, console, verbose=True)
    output = stream.getvalue()
    assert Text.from_ansi(output).plain == rendered(report, verbose=True)
    colours = {style.color for style in colour_styles(output)}
    if no_color:
        assert not colours
    else:
        assert Style.parse(DARK.apply if apply else DARK.preview).color in colours
    assert "SCORCH" in output
    assert "[red]literal message[/red]" in output
