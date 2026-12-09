"""Applying a plan: behaviour every cleanup command shares, checked once per command.

A preview changes nothing: only the command's change subcommand, followed by
its exact confirmation word or --no-confirm, changes anything, and nothing
else ever does.
The commands also share their run limits, reports of a stop or an interrupt,
and how discovery and capability failures end a run. Subject-specific
behaviour stays in test_files, test_reactions, and test_redaction.
"""

import asyncio
import re
import signal
from collections.abc import Sequence

import pytest
import typer

from scorch.cli.subjects import subject_named
from scorch.errors import ProviderError, RefusedInputError
from scorch.providers.models import DeleteOutcome
from tests.support.cli_cleanup import (
    COMMANDS,
    WITHOUT_CHANGE,
    CleanupProvider,
    CommandSubject,
    Item,
    Served,
    apply_change,
    changed,
    every_command,
    observer_failed,
    serve,
    workspace_provider,
)
from tests.support.cli_harness import Terminal, assert_error, json_output
from tests.support.fake import FAKE
from tests.support.items import LABELLED_ME
from tests.support.providers import cancel_in_flight
from tests.support.reports import failure_reasons, unwrapped
from tests.support.secrets import (
    COOKIE,
    MESSAGE_TEXT,
    PRIVATE_FILE_NAME,
    REACTED_TEXT,
    TOKEN,
    assert_private,
)

# Each command's item field that only --verbose reports, and its private value.
PRIVATE = {
    "messages": ("text", MESSAGE_TEXT),
    "files": ("name", PRIVATE_FILE_NAME),
    "reactions": ("text", REACTED_TEXT),
}


def _cancelled(command: CommandSubject) -> str:
    return subject_named(command.name).words(None).cancelled_message


def _keys(command: CommandSubject, items: Sequence[Item]) -> list[str]:
    return [command.key(item) for item in items]


@pytest.fixture
def items(
    served: Served, provider: CleanupProvider, command: CommandSubject
) -> list[Item]:
    """Two eligible items of the command's subject in general."""
    return command.stock_keys(provider, "K1", "K2")


@every_command
def test_a_preview_changes_nothing(
    *, workspace_cli, provider, items, command: CommandSubject
):
    result = workspace_cli.run(
        command.name, command.change, "--preview", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == "preview"
    assert data["eligible"] == 2
    assert "result" not in data
    assert provider.changes == []
    assert_private(result)


@every_command
@pytest.mark.parametrize(
    "answer", ["", "yes\n", "{lower}\n", "NO\n", " {word}\n", "CONFIRM\n"]
)
def test_only_the_exact_word_confirms(
    *,
    workspace_cli,
    terminal: Terminal,
    served: Served,
    provider,
    items,
    command: CommandSubject,
    answer: str,
):
    terminal.stdin = True
    typed = answer.format(word=command.confirm, lower=command.confirm.lower())
    result = workspace_cli.run(
        command.name, command.change, "--after", "2023-01-01", input=typed
    )
    assert result.exit_code == 1, result.output
    assert f"Type {command.confirm}" in result.stderr
    # The plan shown for consent states the exact date limit.
    assert "From 2023-01-02 00:00 UTC" in result.stderr
    assert _cancelled(command) in result.stderr
    assert provider.changes == []
    assert served.closed == 1
    assert_private(result)


# Every command's change, and messages' other one.
CHANGES = [
    *(pytest.param(command, id=command.name) for command in COMMANDS),
    pytest.param(
        COMMANDS[0].model_copy(update={"change": "redact"}), id="messages-redact"
    ),
]


@pytest.mark.parametrize("command", CHANGES)
@pytest.mark.parametrize(
    ("output_format", "tty"), [("table", False), ("json", False), ("json", True)]
)
def test_a_change_that_cannot_be_confirmed_needs_no_confirm_before_sign_in(
    *,
    workspace_cli,
    terminal: Terminal,
    served: Served,
    provider,
    items,
    command: CommandSubject,
    output_format: str,
    tty: bool,
):
    # JSON mode never prompts, and a prompt needs a terminal on standard input.
    terminal.stdin = tty
    result = workspace_cli.run(
        command.name,
        command.change,
        output_format=output_format,
        input=f"{command.confirm}\n",
    )
    assert result.exit_code == 2, result.output
    # The refusal names the subject and the option that skips the prompt.
    naming = (subject_named(command.name).label, "--no-confirm")
    assert_error(result, output_format, code="confirmation_required", naming=naming)
    assert f"Type {command.confirm}" not in result.output
    assert served.calls == []
    assert served.opened == 0
    assert provider.log == []
    assert_private(result)


@every_command
def test_an_exact_delete_in_a_terminal_changes_the_whole_plan(
    *, workspace_cli, terminal: Terminal, provider, items, command: CommandSubject
):
    terminal.stdin = terminal.stdout = True
    result = workspace_cli.run(
        command.name, command.change, output_format="auto", input=f"{command.confirm}\n"
    )
    assert result.exit_code == 0, result.output
    # The plan and the prompt go to stderr; the result alone to stdout.
    plan = result.stderr.split(f"Type {command.confirm}", 1)[0]
    assert f"{LABELLED_ME.workspace} · {LABELLED_ME.workspace_id}" in plan
    assert f"{LABELLED_ME.user} · {LABELLED_ME.user_id}" in plan
    assert f"{FAKE}/work" in plan
    assert "✓ Finished" in result.stdout
    assert f"{command.done_label} 2 · of 2 eligible" in result.stdout
    assert subject_named(command.name).words(None).title not in result.stdout
    assert changed(provider) == _keys(command, items)
    assert_private(result)


@every_command
@pytest.mark.parametrize("verbose", [False, True])
def test_table_preview_lists_items_only_with_verbose(
    *, workspace_cli, provider, items, command: CommandSubject, verbose: bool
):
    flags = ["--verbose"] if verbose else []
    result = workspace_cli.run(
        command.name, command.change, "--preview", *flags, terminal_width=140
    )
    assert result.exit_code == 0, result.output
    subject = subject_named(command.name)
    assert f"2 eligible {command.name}" in result.stdout
    assert subject.words(None).preview in result.stdout
    assert "# Channels" in result.stdout
    assert "Action" not in result.stdout
    # The item table is written for a person: private details, never item IDs.
    private = PRIVATE[command.name][1]
    assert (subject.heading in result.stdout) == verbose
    assert (private in result.stdout) == verbose
    assert private not in result.stderr
    for key in _keys(command, items):
        assert not re.search(rf"(?<![\w.]){re.escape(key)}(?![\w.])", result.stdout)
    assert provider.changes == []
    assert_private(result, verbose=verbose)


@every_command
@pytest.mark.parametrize("verbose", [False, True])
def test_json_lists_items_but_never_their_private_details(
    *, workspace_cli, items, command: CommandSubject, verbose: bool
):
    flags = ["--verbose"] if verbose else []
    result = workspace_cli.run(
        command.name, command.change, "--preview", *flags, output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    field, private = PRIVATE[command.name]
    # Items are listed only with -v. Text and file names are for the table,
    # never for a saved report.
    if verbose:
        listed = data[command.name]
        assert command.planned_ids(data) == _keys(command, items)
        assert all(field not in item for item in listed)
    else:
        assert command.name not in data
    assert private not in result.stdout
    assert_private(result, verbose=verbose)


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_the_cap_refuses_a_larger_plan_before_any_prompt_or_change(
    *,
    workspace_cli,
    terminal: Terminal,
    served: Served,
    provider,
    items,
    command: CommandSubject,
    output_format: str,
):
    terminal.stdin = True
    result = apply_change(
        workspace_cli, command, command.cap_flag, "1", output_format=output_format
    )
    assert result.exit_code == 1, result.output
    assert provider.changes == []
    assert served.opened == served.closed == 1
    # The refusal names the plan's size and the cap it exceeds.
    naming = (f"2 eligible {command.name}", f"{command.cap_flag} 1")
    assert_error(result, output_format, code="plan_too_large", naming=naming)
    if output_format != "json":
        assert f"Type {command.confirm}" not in result.output
    assert_private(result)


@every_command
def test_a_cap_at_or_above_the_plan_applies_and_previews_report_it(
    workspace_cli, provider, items, command: CommandSubject
):
    preview = workspace_cli.run(
        *command.line(command.cap_flag, "1"), output_format="json"
    )
    assert preview.exit_code == 0, preview.output
    payload = json_output(preview)
    assert payload["mode"] == "preview"
    assert "error" not in payload
    assert payload["cap"] == 1
    applied = apply_change(
        workspace_cli, command, command.cap_flag, "2", output_format="json"
    )
    assert applied.exit_code == 0, applied.output
    assert json_output(applied)["cap"] == 2
    assert json_output(applied)["result"]["deleted"] == 2
    assert changed(provider) == _keys(command, items)


@every_command
@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_an_invalid_cap_is_a_specific_usage_error(
    *,
    workspace_cli,
    served: Served,
    provider,
    items,
    command: CommandSubject,
    value: str,
):
    result = workspace_cli.run(
        command.name, command.change, command.cap_flag, value, output_format="json"
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"] == {
        "code": "usage_error",
        "message": f"{command.cap_flag} must be a positive whole number.",
    }
    assert served.calls == []
    assert provider.log == []


@every_command
@pytest.mark.parametrize(
    ("options", "fragment"),
    [
        (["--before", "2024-01-10", "--older-than", "30d"], "mutually exclusive"),
        (["--after", "2024-01-10", "--newer-than", "30d"], "mutually exclusive"),
        (["--after", "2024-01-10", "--before", "2024-01-10"], "leave no time"),
        (["--newer-than", "1d", "--older-than", "7d"], "leave no time"),
        (["--newer-than", "1d", "--before", "2024-01-10"], "leave no time"),
    ],
    ids=["before-older", "after-newer", "after-before", "newer-older", "newer-before"],
)
def test_invalid_dates_fail_before_sign_in_or_discovery(
    *,
    workspace_cli,
    served: Served,
    provider,
    items,
    command: CommandSubject,
    options: list[str],
    fragment: str,
):
    result = apply_change(workspace_cli, command, *options, output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_dates"
    assert fragment in error["message"]
    assert served.calls == []
    assert provider.log == []


@every_command
def test_already_gone_items_are_a_success(
    workspace_cli, provider: CleanupProvider, items, command: CommandSubject
):
    for item in items:
        provider.replies[command.change_of(item)] = "already_gone"
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 0, result.output
    assert json_output(result)["result"]["already_gone"] == 2


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize("verbose", [False, True])
def test_a_refused_item_is_reported_and_the_run_exits_nonzero(
    *,
    workspace_cli,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    output_format: str,
    verbose: bool,
):
    first, second = items
    provider.replies[command.change_of(first)] = "already_gone"
    provider.replies[command.change_of(second)] = ProviderError(
        "delete_refused", outcome="refused"
    )
    flags = ["--verbose"] if verbose else []
    result = apply_change(workspace_cli, command, *flags, output_format=output_format)
    assert result.exit_code == 1, result.output
    if output_format == "json":
        data = json_output(result)
        assert "stopped" not in data
        assert data["result"]["already_gone"] == data["result"]["failed"] == 1
        assert [entry["code"] for entry in data["result"]["failures"]] == [
            "delete_refused"
        ]
    else:
        assert failure_reasons(result.stdout) == ["1 delete_refused"]
        assert "Already gone 1 · Failed 1 · of 2 eligible" in result.stdout
    assert changed(provider) == _keys(command, items)
    assert_private(result, verbose=verbose)


STOPS = [
    pytest.param(ProviderError("ratelimited"), "ratelimited", False, id="stop"),
    pytest.param(
        ProviderError("request_failed", outcome="uncertain"),
        "request_failed",
        True,
        id="uncertain",
    ),
    pytest.param(
        ValueError(TOKEN + COOKIE + MESSAGE_TEXT),
        "request_failed",
        True,
        id="unexpected",
    ),
]


@every_command
@pytest.mark.parametrize(("error", "code", "uncertain"), STOPS)
def test_a_stop_keeps_known_counts_and_leaves_the_rest_unattempted(
    *,
    workspace_cli,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    error: Exception,
    code: str,
    uncertain: bool,
):
    first, _ = items
    provider.replies[command.change_of(first)] = error
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["stopped"] is True
    assert "interrupted" not in data
    assert isinstance(data["duration_seconds"], float)
    assert data["result"]["deleted"] == 0
    assert data["result"]["failed"] == 1
    failure = data["result"]["failures"][0]
    assert failure["code"] == code
    assert failure.get("uncertain", False) == uncertain
    assert changed(provider) == _keys(command, items)[:1]
    assert_private(result)


@every_command
def test_a_stopped_run_says_what_was_not_attempted(
    workspace_cli, provider: CleanupProvider, items, command: CommandSubject
):
    provider.replies[command.change_of(items[0])] = ProviderError(
        "request_failed", outcome="uncertain"
    )
    result = apply_change(workspace_cli, command)
    assert result.exit_code == 1, result.output
    assert result.stdout.count("⚠ Stopped before finishing") == 1
    summary = unwrapped(result.stdout)
    assert "Failed 1 · Not attempted 1 · of 2 eligible" in summary
    assert "Nothing was rolled back. Preview again before retrying." in summary
    # The time taken is the panel's bottom edge, after the warning.
    assert summary.index("Nothing was rolled back") < summary.index("Time taken")
    # The progress line and the failure diagnostics never repeat the result.
    assert "Stopped before finishing" not in result.stderr
    assert "failed:" not in result.stderr
    assert_private(result)


@every_command
@pytest.mark.parametrize(
    "reply",
    [cancel_in_flight, KeyboardInterrupt()],
    ids=["cancelled", "keyboard-interrupt"],
)
def test_an_interrupt_during_a_change_is_reported_as_cancelled(
    *, workspace_cli, provider: CleanupProvider, items, command: CommandSubject, reply
):
    # A second Ctrl-C raises KeyboardInterrupt inside the request; the run
    # ends as cancellation does, with the in-flight item reported uncertain.
    provider.replies[command.change_of(items[0])] = reply
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    assert changed(provider) == _keys(command, items)[:1]
    data = json_output(result)
    assert data["stopped"] is True
    assert data["interrupted"] is True
    assert data["result"]["deleted"] == 0
    assert data["result"]["failed"] == 1
    assert data["result"]["failures"][0]["code"] == "interrupted"
    assert data["result"]["failures"][0]["uncertain"] is True


async def _cancelled_after_success() -> DeleteOutcome:
    # The cancellation is delivered after the change completed.
    task = asyncio.current_task()
    assert task is not None
    task.cancel()
    return "deleted"


@every_command
@pytest.mark.parametrize(
    ("reply", "deleted", "interrupted"),
    [(observer_failed, 1, False), (_cancelled_after_success, 2, True)],
    ids=["observer-failed", "cancelled-after-success"],
)
def test_a_stop_without_a_failed_item_still_exits_nonzero(
    *,
    workspace_cli,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    reply,
    deleted: int,
    interrupted: bool,
):
    # Nothing failed, yet the run did not finish: never infer success from
    # zero failures.
    provider.replies[command.change_of(items[1])] = reply
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    # Stopped early only when an item was left unattempted.
    assert data.get("stopped", False) == (deleted < len(items))
    assert data["result"]["unattempted"] == len(items) - deleted
    assert data.get("interrupted", False) == interrupted
    assert data["result"]["deleted"] == deleted
    assert data["result"]["failed"] == 0
    assert_private(result)


class Escape(BaseException):
    """What a misbehaving provider raises that the engine does not catch."""


async def _escape() -> DeleteOutcome:
    raise Escape


@every_command
@pytest.mark.parametrize("output_format", ["table", "json"])
def test_a_failure_once_applying_never_claims_nothing_changed(
    *,
    workspace_cli,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    output_format,
):
    provider.replies[command.change_of(items[1])] = _escape
    result = apply_change(workspace_cli, command, output_format=output_format)
    assert result.exit_code == 1, result.output
    action = subject_named(command.name).words(None)
    if output_format == "json":
        error = json_output(result)["error"]
        assert error["code"] == "apply_incomplete"
        message = error["message"]
    else:
        message = " ".join(result.stderr.split())
    assert f"Some {action.changed_noun} may already have completed" in message
    assert action.cancelled_message not in message
    assert changed(provider) == _keys(command, items)
    assert_private(result)


@every_command
def test_ctrl_c_at_the_prompt_cancels_at_once(
    *,
    workspace_cli,
    terminal: Terminal,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    monkeypatch: pytest.MonkeyPatch,
):
    # The prompt runs inside asyncio.run, whose SIGINT handler only cancels the
    # main task; a blocked input() must still be interrupted by one Ctrl-C.
    # A test cannot type Ctrl-C into the runner's input, so the answer is read
    # by a stand-in that raises SIGINT as the user would, mid-read.
    interrupted = []

    def blocking_answer(label: str, **options: object) -> str:
        # The default handler raises here, in the prompt; the runner's handler
        # would return and let this answer confirm.
        try:
            signal.raise_signal(signal.SIGINT)
        except KeyboardInterrupt:
            interrupted.append(label)
            raise typer.Abort from None
        return command.confirm

    monkeypatch.setattr("scorch.cli.console.read_answer", blocking_answer)
    terminal.stdin = True
    result = workspace_cli.run(command.name, command.change)
    assert len(interrupted) == 1
    assert result.exit_code == 1, result.output
    assert result.stderr.count("Cancelled") == 1
    assert _cancelled(command) in result.stderr
    assert provider.changes == []
    assert_private(result)


DISCOVERY_ERRORS = [
    pytest.param(ProviderError("not_in_channel"), 1, "service_failed", id="provider"),
    pytest.param(
        RefusedInputError("history:read is required"),
        2,
        "invalid_configuration",
        id="configuration",
    ),
    pytest.param(RuntimeError(REACTED_TEXT), 1, "unexpected_error", id="unexpected"),
]


@every_command
@pytest.mark.parametrize(("error", "exit_code", "code"), DISCOVERY_ERRORS)
def test_discovery_errors_end_the_run_without_changes(
    *,
    workspace_cli,
    served: Served,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
    error: Exception,
    exit_code: int,
    code: str,
):
    provider.listing_error = error
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == exit_code, result.output
    reported = json_output(result)["error"]
    assert reported["code"] == code
    if code == "unexpected_error":
        # Unexpected errors name their type, never their private text.
        assert "RuntimeError" in reported["message"]
    else:
        assert str(error) in reported["message"]
    assert provider.changes == []
    assert served.opened == served.closed == 1
    assert_private(result)


@every_command
def test_a_provider_without_the_change_refuses_it(
    *, workspace_cli, isolated_registry, command: CommandSubject
):
    # The provider makes the other subjects' changes, which do not stand in
    # for this one's.
    provider = workspace_provider(WITHOUT_CHANGE[command.name])
    command.stock_keys(provider, "K1", "K2")
    served = serve(provider)
    result = apply_change(workspace_cli, command, output_format="json")
    assert result.exit_code == 2, result.output
    data = json_output(result)
    assert data["error"]["code"] == "refused_before_change"
    noun = command.name.removesuffix("s")
    verb = "removal" if command.name == "reactions" else "deletion"
    assert f"does not support {noun} {verb}" in data["error"]["message"]
    assert provider.changes == []
    assert served.closed == 1
    assert_private(result)


@every_command
def test_the_confirmed_plan_is_applied_without_discovering_again(
    *,
    workspace_cli,
    terminal: Terminal,
    provider: CleanupProvider,
    items,
    command: CommandSubject,
):
    # An item that appears after confirmation is not in the authorized plan.
    async def history_grows() -> DeleteOutcome:
        command.stock(provider, [*items, command.item("K3")])
        return "deleted"

    provider.replies[command.change_of(items[0])] = history_grows
    terminal.stdin = True
    result = workspace_cli.run(
        command.name, command.change, input=f"{command.confirm}\n"
    )
    assert result.exit_code == 0, result.output
    assert changed(provider) == _keys(command, items)
    assert len(provider.resolutions) == 1
    first_change = provider.log.index(command.change_of(items[0]))
    assert not any(
        call.operation.startswith("list_") for call in provider.log[first_change:]
    )


# What the plan and the prompt say of an account that may delete others' items.
_OTHERS = "This account may delete what other people wrote"


@every_command
@pytest.mark.parametrize("may_delete_others", [True, False, None])
def test_an_account_that_may_delete_others_items_is_warned_about(
    *,
    workspace_cli,
    terminal: Terminal,
    provider,
    items,
    command: CommandSubject,
    may_delete_others,
):
    provider.identity = LABELLED_ME.model_copy(
        update={"may_delete_others": may_delete_others}
    )
    # Removing a reaction takes only the account's own, whatever its rights.
    warned = may_delete_others is True and command.name != "reactions"
    preview = workspace_cli.run(*command.line(), output_format="json")
    assert preview.exit_code == 0, preview.output
    assert json_output(preview).get("may_delete_others", False) is warned
    terminal.stdin = True
    result = workspace_cli.run(
        command.name, command.change, input="no\n", terminal_width=200
    )
    plan, _, prompt = result.stderr.partition(f"Type {command.confirm}")
    # In the plan's notes, and again where the change is confirmed.
    assert (_OTHERS in unwrapped(plan), _OTHERS in unwrapped(prompt)) == (
        warned,
        warned,
    )
    assert provider.changes == []
