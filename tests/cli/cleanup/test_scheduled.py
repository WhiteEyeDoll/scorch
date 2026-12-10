"""``messages delete --scheduled``: the messages the user scheduled and has
not sent yet, alone or with the sent ones, and the providers that cannot
reach them. How each looks is in the snapshots."""

from datetime import timedelta

import pytest

from tests.support.cli_cleanup import (
    CREATED_AT,
    CleanupProvider,
    assert_untouched,
    message,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import assert_error, json_output
from tests.support.providers import DeleteOnlyProvider, deletion, scheduled_deletion
from tests.support.secrets import assert_private


@pytest.fixture
def scheduled(provider: CleanupProvider) -> CleanupProvider:
    """Alice's two sent messages, and one she scheduled for a day later."""
    provider.messages.append(
        message(3, created_at=CREATED_AT + timedelta(days=1), scheduled=True)
    )
    return provider


@pytest.mark.parametrize(
    ("choice", "scope", "deleted"),
    [
        (None, "sent", [deletion("opaque:1/α"), deletion("opaque:2/α")]),
        ("only", "scheduled", [scheduled_deletion("opaque:3/α")]),
        (
            "also",
            "sent_and_scheduled",
            # A scheduled message first: it may be sent while it waits.
            [
                scheduled_deletion("opaque:3/α"),
                deletion("opaque:1/α"),
                deletion("opaque:2/α"),
            ],
        ),
    ],
)
def test_the_option_chooses_which_messages_are_deleted(
    workspace_cli, served, scheduled, choice, scope, deleted
):
    flags = [] if choice is None else ["--scheduled", choice]
    result = workspace_cli.run(
        "messages", "delete", "--no-confirm", *flags, output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["messages_scope"] == scope
    assert data.get("scheduled", 0) == (0 if choice is None else 1)
    assert data["result"]["deleted"] == len(deleted)
    assert scheduled.changes == deleted
    assert_private(result)


@pytest.mark.parametrize("choice", ["only", "also"])
def test_a_provider_without_scheduled_messages_refuses_the_option(
    workspace_cli, isolated_registry, choice
):
    provider = workspace_provider(DeleteOnlyProvider)
    served = serve(provider)
    result = workspace_cli.run(
        "messages", "delete", "--preview", "--scheduled", choice, output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "refused_before_change"
    assert "does not support scheduled messages" in error["message"]
    assert provider.listings == []
    assert served.closed == 1


def test_a_redaction_takes_no_scheduled_messages(workspace_cli, served, scheduled):
    result = workspace_cli.run("messages", "redact", "--preview", "--scheduled", "also")
    assert result.exit_code == 2
    assert "--scheduled" in result.output
    assert scheduled.listings == []


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_fallback_for_scheduled_messages_alone_is_refused(
    workspace_cli, served, scheduled, output_format
):
    # A scheduled message is only ever deleted, so the fallback could never
    # run; the run is refused before anything is read.
    result = workspace_cli.run(
        "messages",
        "delete",
        "--preview",
        "--scheduled",
        "only",
        "--redact-on-failure",
        output_format=output_format,
    )
    assert_error(
        result,
        output_format,
        code="invalid_options",
        naming=["--scheduled", "--redact-on-failure"],
        exit_code=2,
    )
    assert_untouched(served)
