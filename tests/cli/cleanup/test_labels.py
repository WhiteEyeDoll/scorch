"""Channel labels are looked up for the table only, for the channels it
lists, and worded from the names of a direct message's participants."""

from collections.abc import Sequence

import pytest

from scorch.errors import ChatError, ProviderError
from scorch.providers.models import Channel
from tests.support.cli_cleanup import (
    CleanupProvider,
    merge_workspace_settings,
    serve_as,
    workspace_provider,
)
from tests.support.cli_harness import json_output
from tests.support.secrets import TOKEN


class _Labelling(CleanupProvider):
    """Names a participant of every channel it is asked about, and records
    each request.

    ``reply``, when set, answers instead: an exception to raise, or any
    result, however malformed, to return.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.labelled: list[list[str]] = []
        self.reply: object = None

    async def name_participants(
        self, channels: Sequence[Channel]
    ) -> dict[str, tuple[str, ...]]:
        self.labelled.append([channel.id for channel in channels])
        if isinstance(self.reply, BaseException):
            raise self.reply
        if self.reply is not None:
            return self.reply  # ty: ignore[invalid-explicit-return]
        return {channel.id: (f"Name of {channel.id}",) for channel in channels}


def _setup() -> _Labelling:
    provider = workspace_provider(_Labelling)
    serve_as("custom", provider)
    provider.channels = [
        Channel(id="C1", name="one", kind="direct"),
        Channel(id="C2", name="two", kind="direct"),
    ]
    provider.messages = [provider.messages[0]]
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=["C1", "C2"],
    )
    return provider


def test_the_table_labels_only_the_channels_it_lists(workspace_cli, isolated_registry):
    provider = _setup()
    result = workspace_cli.run(
        "messages", "delete", "--preview", workspace="remote", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    # C2 has nothing to change, so it is neither listed nor labelled.
    assert provider.labelled == [["C1"]]
    assert "DM with Name of C1" in result.stdout


def test_json_never_looks_labels_up(workspace_cli, isolated_registry):
    provider = _setup()
    result = workspace_cli.run(
        "messages", "delete", "--preview", workspace="remote", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert provider.labelled == []
    assert "Name of" not in result.stdout
    assert json_output(result)["channels"][0] == {
        "id": "C1",
        "kind": "direct",
        "count": 1,
    }


@pytest.mark.parametrize(
    "error", [ProviderError("request_failed"), ChatError("Labels are unavailable.")]
)
def test_a_labeller_that_fails_costs_only_the_labels(
    workspace_cli, isolated_registry, error
):
    provider = _setup()
    provider.reply = error
    result = workspace_cli.run(
        "messages", "delete", "--preview", workspace="remote", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    assert provider.labelled == [["C1"]]
    assert "one" in result.stdout


@pytest.mark.parametrize(
    "reply",
    [
        ["C1", ("Name of C1",)],
        "Name of C1",
        {"C1": "Name of C1"},
        {"C1": ()},
        {"C1": ("Name of C1", "bad\nname")},
        {7: ("Name of C1",)},
        {"C1\n": ("Name of C1",)},
        {"": ("Name of C1",)},
    ],
    ids=[
        "list",
        "text",
        "text-names",
        "no-names",
        "control-name",
        "number-key",
        "control-key",
        "empty-key",
    ],
)
def test_a_malformed_label_result_is_dropped(workspace_cli, isolated_registry, reply):
    provider = _setup()
    provider.reply = reply
    result = workspace_cli.run(
        "messages", "delete", "--preview", workspace="remote", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    assert "Name of C1" not in result.stdout
    assert "one" in result.stdout


def test_only_the_readable_labels_of_a_mixed_result_are_shown(
    workspace_cli, isolated_registry
):
    provider = _setup()
    provider.reply = {7: ("Seven",), "C1\n": ("Wrong",), "C1": ("Name of C1",)}
    result = workspace_cli.run(
        "messages", "delete", "--preview", workspace="remote", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    assert "DM with Name of C1" in result.stdout
    assert "Seven" not in result.stdout
    assert "Wrong" not in result.stdout
