"""Message redaction: opt-in, confirmed like deletion, and never a silent fallback.

--redact edits content without deleting; --redact-on-failure redacts a
message only after a refused deletion that permits it; --delete-on-failure
deletes a message only after a refused edit that permits it. The flags are
mutually exclusive where they would contradict each other, and each action
keeps its deleted, redacted, already-gone, and failed counts apart.
"""

import pytest

from scorch.errors import ProviderError
from scorch.providers.values import REDACTION_TEXT
from tests.support.cli_cleanup import (
    CONFIG_PATH,
    RedactingCleanupProvider,
    Served,
    message,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import CliHarness, Terminal, json_output
from tests.support.fake import FAKE
from tests.support.items import GENERAL, LABELLED_ME
from tests.support.providers import (
    RedactOnlyProvider,
    cancel_in_flight,
    deletion,
    redaction,
)
from tests.support.secrets import (
    MESSAGE_TEXT,
    assert_private,
)

FIRST, SECOND = "opaque:1/α", "opaque:2/α"
FALLBACK = ("delete", "--redact-on-failure")
CONSENT_NOTICE = "Redaction edits content; it is not erasure"


@pytest.fixture
def provider() -> RedactingCleanupProvider:
    """Alice's workspace, from a provider that can also redact."""
    return workspace_provider(RedactingCleanupProvider)


def _refuse_deletion(provider: RedactingCleanupProvider, *message_ids: str) -> None:
    for message_id in message_ids:
        provider.replies[deletion(message_id)] = ProviderError(
            "delete_refused", outcome="refused", fallback="redact"
        )


def _run(workspace_cli: CliHarness, *args: str, **options):
    """Run ``messages`` with ``args``, its subcommand first."""
    return workspace_cli.run("messages", *args, **options)


def _apply(workspace_cli: CliHarness, *args: str, **options):
    """Run a ``messages`` change, its subcommand first, without asking."""
    return workspace_cli.run("messages", *args, "--no-confirm", **options)


# Previews and consent.


@pytest.mark.parametrize("verbose", [False, True])
def test_a_preview_of_a_fallback_is_read_only(
    *, workspace_cli, served: Served, provider, verbose
):
    flags = ["--verbose"] if verbose else []
    result = _run(workspace_cli, *FALLBACK, "--preview", *flags)
    assert result.exit_code == 0, result.output
    assert provider.changes == []
    # A preview is read-only: the fallback is recorded, not displayed.
    assert "Action" not in result.stdout
    assert REDACTION_TEXT not in result.stdout
    assert CONSENT_NOTICE not in result.stdout
    assert "nothing will be deleted or edited" in result.stdout
    assert "2 eligible messages" in result.stdout
    assert_private(result, verbose=verbose)


CONSENTS = [
    pytest.param(
        FALLBACK,
        "Delete; redact content if deletion is refused",
        "Type DELETE to delete these messages in fake/work, with content redaction "
        "if deletion is refused",
        id="delete-or-redact",
    ),
    pytest.param(
        ("redact",),
        "Redact content only; never delete",
        "Type REDACT to redact these messages in fake/work without deleting them",
        id="redact",
    ),
    pytest.param(
        ("redact", "--delete-on-failure"),
        "Redact content; permanently delete messages that cannot be edited",
        "Type REDACT to redact these messages in fake/work, and to permanently "
        "delete any that cannot be edited",
        id="redact-or-delete",
    ),
]


@pytest.mark.parametrize(("flags", "action", "prompt"), CONSENTS)
@pytest.mark.parametrize("verbose", [False, True])
def test_the_consent_states_the_policy_and_lists_messages_once_before_the_prompt(
    *, terminal: Terminal, workspace_cli, served: Served, flags, action, prompt, verbose
):
    terminal.stdin = True
    extra = ["--verbose"] if verbose else []
    result = _run(workspace_cli, *flags, *extra, terminal_width=200, input="no\n")
    assert result.exit_code == 1, result.output
    consent, _, after = result.stderr.partition(prompt)
    assert after, result.stderr
    for notice in (action, REDACTION_TEXT, CONSENT_NOTICE):
        assert consent.count(notice) == 1
    assert consent.count(f"{FAKE}/work") == 1
    assert consent.count(MESSAGE_TEXT) == (2 if verbose else 0)
    assert FIRST not in result.stderr
    assert SECOND not in result.stderr
    assert_private(result, verbose=verbose)


@pytest.mark.parametrize("answer", ["no\n", "apply\n", ""])
@pytest.mark.parametrize(
    "flags", [FALLBACK, ("redact",), ("redact", "--delete-on-failure")]
)
def test_refusing_the_consent_never_changes_anything(
    *, terminal: Terminal, workspace_cli, served: Served, provider, answer, flags
):
    terminal.stdin = True
    result = _run(workspace_cli, *flags, input=answer)
    assert result.exit_code == 1, result.output
    assert CONSENT_NOTICE in result.stderr
    assert "Cancelled; no messages were deleted or redacted." in result.stderr
    assert provider.changes == []
    assert result.stdout == ""
    assert served.closed == 1
    assert_private(result)


@pytest.mark.parametrize("flags", [("redact",), ("redact", "--delete-on-failure")])
def test_delete_does_not_confirm_a_redaction(
    *, terminal: Terminal, workspace_cli, served: Served, provider, flags
):
    # The word to type is the subcommand's: a habit of typing DELETE never
    # confirms an edit, nor a deletion it falls back to.
    terminal.stdin = True
    result = _run(workspace_cli, *flags, input="DELETE\n")
    assert result.exit_code == 1, result.output
    assert "Type REDACT" in result.stderr
    assert provider.changes == []


def test_a_confirmed_fallback_deletes_then_redacts_the_refused_message(
    *, terminal: Terminal, workspace_cli, served: Served, provider
):
    terminal.stdin = True
    _refuse_deletion(provider, FIRST)
    result = _run(workspace_cli, *FALLBACK, input="DELETE\n")
    assert result.exit_code == 0, result.output
    assert provider.changes == [deletion(FIRST), redaction(FIRST), deletion(SECOND)]
    assert result.stdout.count("Cleanup result") == 1
    summary = " ".join(result.stdout.split())
    assert "Deleted 1 · Redacted 1 · Already gone 0 · Failed 0" in summary
    assert "Processed 2 of 2 eligible" in summary
    # The result repeats neither the plan nor its notices.
    for absent in ("Action", REDACTION_TEXT, CONSENT_NOTICE, "eligible messages"):
        assert absent not in result.stdout
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_redact_mode_never_attempts_deletion(
    *, workspace_cli, served: Served, provider, output_format
):
    result = _apply(workspace_cli, "redact", output_format=output_format)
    assert result.exit_code == 0, result.output
    assert provider.changes == [redaction(FIRST), redaction(SECOND)]
    if output_format == "json":
        data = json_output(result)
        assert (data["mode"], data["action"]) == ("apply", "redact")
        assert data["result"] == {
            "eligible": 2,
            "deleted": 0,
            "redacted": 2,
            "already_gone": 0,
            "failed": 0,
            "unattempted": 0,
            "failures": [],
        }
    else:
        assert "Redaction plan" in result.stderr
        assert "Permanent deletion" not in result.stderr
        # A count the action cannot produce is left out.
        assert result.stdout.count("\nRedacted 2 · Already gone 0 · Failed 0") == 1
    assert_private(result)


@pytest.fixture
def redact_only() -> RedactOnlyProvider:
    return RedactOnlyProvider(
        identity=LABELLED_ME, channels=(GENERAL,), messages=(message(1), message(2))
    )


def test_redact_mode_does_not_need_deletion(
    workspace_cli, isolated_registry: None, redact_only: RedactOnlyProvider
):
    served = serve(redact_only)
    result = _apply(workspace_cli, "redact", output_format="json")
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["result"]["redacted"] == 2
    assert redact_only.changes == [redaction(FIRST), redaction(SECOND)]
    assert served.closed == 1
    assert_private(result)


@pytest.mark.parametrize(
    "flags", [FALLBACK, ("redact",), ("redact", "--delete-on-failure")]
)
def test_redaction_needs_a_provider_that_redacts(
    workspace_cli, isolated_registry, flags
):
    provider = serve(workspace_provider()).provider
    result = _apply(workspace_cli, *flags, output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "refused_before_change"
    assert "does not support message redaction" in error["message"]
    # The engine checks again before the first change; refusing before
    # discovery spares the preview and the prompt of a run that cannot start.
    assert provider.listings == []
    assert provider.changes == []
    assert_private(result)


def test_a_preview_needs_no_change_capability(workspace_cli, isolated_registry):
    provider = serve(workspace_provider()).provider
    result = _run(workspace_cli, *FALLBACK, "--preview", output_format="json")
    assert result.exit_code == 0, result.output
    assert provider.listings != []


# The actions and their flags.


def test_redaction_is_off_by_default_even_for_a_capable_provider(
    workspace_cli, served: Served, provider
):
    _refuse_deletion(provider, FIRST)
    result = _apply(workspace_cli, "delete", output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["action"] == "delete"
    assert data["result"]["redacted"] == 0
    assert data["result"]["deleted"] == data["result"]["failed"] == 1
    assert redaction(FIRST) not in provider.changes
    assert_private(result)


@pytest.mark.parametrize(
    "error",
    [
        ProviderError("request_failed", outcome="uncertain"),
        ProviderError("ratelimited"),
        ProviderError("invalid_auth"),
        ProviderError("permission_denied", outcome="refused"),
    ],
)
def test_redaction_never_follows_an_unclassified_or_fatal_refusal(
    workspace_cli, served: Served, provider, error
):
    provider.replies[deletion(FIRST)] = error
    result = _apply(workspace_cli, *FALLBACK, output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["result"]["redacted"] == 0
    assert data["result"]["failed"] == 1
    assert redaction(FIRST) not in provider.changes
    assert bool(data.get("stopped")) == (error.outcome != "refused")
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    ("args", "code", "fragment"),
    [
        (
            ["delete", "--delete-on-failure"],
            "usage_error",
            "is an option of messages redact, not of messages delete",
        ),
        (
            ["redact", "--redact-on-failure"],
            "usage_error",
            "is an option of messages delete, not of messages redact",
        ),
        (["delete", "--preview", "--no-confirm"], "invalid_options", "choose one"),
        (["redact", "--no-confirm", "--preview"], "invalid_options", "choose one"),
    ],
)
def test_contradicting_options_fail_before_reading_the_configuration(
    *, workspace_cli, served: Served, provider, output_format, args, code, fragment
):
    # Each fallback is an option of the subcommand it modifies only, and a
    # preview has nothing to confirm.
    # Without a configuration file, any later step would fail differently.
    CONFIG_PATH.unlink()
    result = _run(
        workspace_cli, *args, "--after", "2023-01-01", output_format=output_format
    )
    assert result.exit_code == 2, result.output
    if output_format == "json":
        error = json_output(result)["error"]
        assert error["code"] == code
        message = error["message"]
    else:
        message = " ".join(result.stderr.split())
    assert fragment in message
    assert served.calls == []
    assert served.opened == 0
    assert provider.log == []
    assert_private(result)


def test_messages_that_cannot_be_edited_are_left_out_of_redaction(
    workspace_cli, served: Served, provider
):
    # As in an archived channel of some services: deletion works there,
    # editing does not.
    provider.messages[0] = provider.messages[0].model_copy(update={"editable": False})
    result = _apply(workspace_cli, "redact", output_format="json")
    assert result.exit_code == 0, result.output
    data = json_output(result)
    # A count of Scorch's own, not a limitation the provider declared.
    assert data["not_editable"] == 1
    assert "limitations" not in data
    assert provider.changes == [redaction(SECOND)]
    assert data["result"]["redacted"] == data["eligible"] == 1
    preview = json_output(
        _run(workspace_cli, "delete", "--preview", output_format="json")
    )
    assert "not_editable" not in preview


def test_delete_on_failure_deletes_messages_whose_edit_is_refused(
    workspace_cli, served: Served, provider
):
    provider.replies[redaction(FIRST)] = ProviderError(
        "edit_window_closed", outcome="refused", fallback="delete"
    )
    result = _apply(
        workspace_cli, "redact", "--delete-on-failure", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["action"] == "redact_or_delete"
    assert provider.changes == [redaction(FIRST), deletion(FIRST), redaction(SECOND)]
    assert (data["result"]["deleted"], data["result"]["redacted"]) == (1, 1)


# Outcomes.


@pytest.mark.parametrize("gone", [False, True])
def test_a_redaction_that_does_not_succeed_counts_once_and_the_run_continues(
    workspace_cli, served: Served, provider, gone
):
    _refuse_deletion(provider, FIRST)
    provider.replies[redaction(FIRST)] = (
        "already_gone" if gone else ProviderError("edit_refused", outcome="refused")
    )
    result = _apply(workspace_cli, *FALLBACK, output_format="json")
    assert result.exit_code == (0 if gone else 1), result.output
    counts = json_output(result)["result"]
    assert counts["deleted"] == 1
    assert counts["redacted"] == 0
    assert counts["already_gone"] == int(gone)
    assert counts["failed"] == int(not gone)
    assert provider.changes == [deletion(FIRST), redaction(FIRST), deletion(SECOND)]
    assert_private(result)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_an_empty_redaction_run_asks_nothing_and_changes_nothing(
    *, terminal: Terminal, workspace_cli, served: Served, provider, output_format
):
    provider.messages = []
    terminal.stdin = True
    # A terminal could answer, but nothing qualifies: no DELETE is asked for.
    # JSON mode cannot ask at all, so it still needs --no-confirm.
    run = _run if output_format == "table" else _apply
    result = run(workspace_cli, *FALLBACK, output_format=output_format)
    assert result.exit_code == 0, result.output
    if output_format == "json":
        data = json_output(result)
        assert (data["mode"], data["eligible"]) == ("apply", 0)
        assert "result" not in data
    else:
        assert "Type DELETE" not in result.output
        assert "Cleanup result" not in result.stdout
        assert "Nothing to change: no messages qualify." in result.stdout
    assert provider.changes == []


STOPS = [
    pytest.param(
        ProviderError("request_failed", outcome="uncertain"),
        "request_failed",
        id="failed",
    ),
    pytest.param(cancel_in_flight, "interrupted", id="cancelled"),
]


@pytest.fixture
def three(provider: RedactingCleanupProvider) -> RedactingCleanupProvider:
    """Three messages whose deletion is refused in favour of redaction."""
    provider.messages.append(message(3))
    _refuse_deletion(provider, FIRST, SECOND, "opaque:3/α")
    return provider


@pytest.mark.parametrize(("error", "code"), STOPS)
def test_a_stopped_fallback_counts_each_message_once_and_attempts_no_more(
    *, workspace_cli, served: Served, three: RedactingCleanupProvider, error, code
):
    three.replies[redaction(SECOND)] = error
    result = _apply(workspace_cli, *FALLBACK, output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["stopped"] is True
    assert data["result"] == {
        "eligible": 3,
        "deleted": 0,
        "redacted": 1,
        "already_gone": 0,
        "failed": 1,
        "unattempted": 1,
        "failures": [
            {
                "kind": "message",
                "code": code,
                "uncertain": True,
                "channel_id": "C1",
                "message_id": SECOND,
            }
        ],
    }
    assert three.changes == [
        deletion(FIRST),
        redaction(FIRST),
        deletion(SECOND),
        redaction(SECOND),
    ]
    assert_private(result)


@pytest.mark.parametrize("verbose", [False, True])
def test_a_stopped_fallback_shows_its_counts_and_failures(
    workspace_cli, served: Served, three: RedactingCleanupProvider, verbose
):
    three.replies[redaction(SECOND)] = ProviderError(
        "request_failed", outcome="uncertain"
    )
    flags = ["--verbose"] if verbose else []
    result = _apply(workspace_cli, *FALLBACK, *flags)
    assert result.exit_code == 1, result.output
    summary = " ".join(result.stdout.split())
    assert result.stdout.count("Cleanup stopped early") == 1
    assert "Deleted 0 · Redacted 1 · Already gone 0 · Failed 1" in summary
    assert "Processed 2 of 3 eligible · 1 not attempted" in summary
    assert "Why they failed: 1 request_failed" in summary
    assert "Remaining messages were not attempted." in summary
    assert "may already have changed a message; there is no rollback." in summary
    # The failed message is named by its ID only in a verbose result.
    assert (SECOND in result.stdout) == verbose
    assert FIRST not in result.stdout
    assert MESSAGE_TEXT not in result.stdout
    assert_private(result, verbose=verbose)


@pytest.mark.parametrize(("error", "code"), STOPS)
def test_a_stopped_redact_mode_keeps_its_counts_and_never_deletes(
    *, workspace_cli, served: Served, provider, error, code
):
    provider.messages.append(message(3))
    provider.replies[redaction(SECOND)] = error
    result = _apply(workspace_cli, "redact", output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["stopped"] is True
    assert data["action"] == "redact"
    assert data["result"]["deleted"] == 0
    assert data["result"]["redacted"] == data["result"]["failed"] == 1
    assert data["result"]["failures"][0]["code"] == code
    assert provider.changes == [redaction(FIRST), redaction(SECOND)]
    assert_private(result)


TEARDOWN_RUNS = [
    pytest.param(("redact",), None, {"redacted": 2}, id="redact"),
    pytest.param(
        ("redact",),
        redaction(SECOND),
        {"redacted": 1, "failed": 1},
        id="redact-cancelled",
    ),
    pytest.param(FALLBACK, None, {"deleted": 1, "redacted": 1}, id="fallback"),
]


@pytest.mark.parametrize(("flags", "cancelled", "counts"), TEARDOWN_RUNS)
def test_a_failed_teardown_keeps_redaction_outcomes(
    *, workspace_cli, served: Served, provider, flags, cancelled, counts
):
    async def teardown_fails() -> None:
        raise RuntimeError(MESSAGE_TEXT)

    served.on_exit = teardown_fails
    _refuse_deletion(provider, FIRST)
    if cancelled is not None:
        provider.replies[cancelled] = cancel_in_flight
    result = _apply(workspace_cli, *flags, output_format="json")
    assert result.exit_code == 1, result.output
    report = json_output(result)
    # Both messages were reached, so the run did not stop early.
    assert "stopped" not in report
    assert report["error"]["code"] == "connection_close_failed"
    expected = {
        "deleted": 0,
        "redacted": 0,
        "already_gone": 0,
        "failed": 0,
        "unattempted": 0,
    } | counts
    assert {key: report["result"][key] for key in expected} == expected
    assert served.closed == 1
    assert_private(result)
