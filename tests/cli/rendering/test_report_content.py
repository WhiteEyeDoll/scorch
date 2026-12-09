"""What a plan report holds: a private summary unless verbose, counts by channel ID."""

import json

import pytest

from scorch.cli.output import emit
from scorch.providers.models import Channel, Identity
from tests.support.ansi import colour_styles
from tests.support.cli_harness import use_consoles
from tests.support.reports import (
    PREVIEW_REPORT,
    colour_console,
    message_report,
    rendered,
    sent,
)
from tests.support.secrets import MESSAGE_TEXT


@pytest.mark.parametrize("apply", [False, True])
def test_a_default_report_is_a_summary_without_message_ids_or_bodies(apply):
    document = message_report(apply=apply).model_dump(mode="json")
    assert document == {
        **PREVIEW_REPORT,
        "mode": "apply" if apply else "preview",
        "action": "delete",
        "messages_scope": "sent",
        "channels": [{"id": "C1", "count": 1}],
        "eligible": 1,
        "oldest": "2026-01-01T00:00:00+00:00",
        "newest": "2026-01-01T00:00:00+00:00",
    }
    assert MESSAGE_TEXT not in json.dumps(document)


@pytest.mark.usefixtures("xterm_environment")
@pytest.mark.parametrize("verbose", [False, True])
def test_json_output_is_the_report_whatever_the_verbose_flag(verbose, monkeypatch):
    report = message_report(
        sent("Exact body: 日本語 :smile: :warning:\n[bold]literal[/bold]"),
        identity=Identity(user_id="U1", workspace_id="T1", workspace="Lab :fire:"),
        verbose=True,
    )
    # Even a narrow colour terminal gets the bare document: no styles, no
    # wrapping, no logo or heading, and every character outside ASCII escaped.
    output = colour_console(width=20)
    use_consoles(monkeypatch, output=output)
    emit(report, "json", verbose=verbose)
    text = output.export_text(styles=True)
    assert text == json.dumps(report.model_dump(mode="json"), ensure_ascii=True) + "\n"
    assert not colour_styles(text)


@pytest.mark.parametrize("verbose", [False, True])
@pytest.mark.parametrize("apply", [False, True])
def test_channel_counts_use_eligible_messages_by_id_including_empty_channels(
    verbose, apply
):
    report = message_report(
        *(
            sent(identifier=f"{index}.0", channel=channel)
            for index, channel in enumerate(["C2", "C1", "C1"])
        ),
        channels=(
            Channel(id="C1", name="same-name"),
            Channel(id="C2", name="same-name"),
            Channel(id="C3", name="empty"),
        ),
        apply=apply,
        verbose=verbose,
    )
    assert report.model_dump(mode="json")["channels"] == [
        {"id": "C1", "count": 2},
        {"id": "C2", "count": 1},
        {"id": "C3", "count": 0},
    ]
    assert report.eligible == 3
    assert "Count" in rendered(report, verbose=verbose)
