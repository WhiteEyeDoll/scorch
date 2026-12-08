"""`pin`: resolve the saved literals, preview, confirm, and write pins.yaml only."""

import pytest

from scorch.application.errors import add_inclusions
from scorch.application.pins import DynamicReferences, WorkspacePins
from scorch.errors import ProviderError
from scorch.providers.events import (
    DiscoveryProgress,
    RateLimitWait,
    notify_discovery_progress,
    notify_rate_limit,
)
from scorch.providers.models import Channel
from tests.support.cli_cleanup import (
    CONFIG_DIR,
    CONFIG_PATH,
    PINS_PATH,
    CleanupProvider,
    merge_workspace_settings,
    saved_pins,
    serve,
    workspace_provider,
    write_pins,
)
from tests.support.cli_harness import TtyStream, json_output
from tests.support.items import GENERAL, LABELLED_ME
from tests.support.secrets import (
    TOKEN,
    assert_private,
)
from tests.support.setup import saved_files, saved_settings


def pins(
    include: dict[str, str] | None = None,
    exclude: dict[str, str] | None = None,
    *,
    dynamic: DynamicReferences | None = None,
) -> WorkspacePins:
    """The pins.yaml record ``pin`` should leave for the signed-in workspace,
    with the sets and patterns it found in ``dynamic``."""
    return WorkspacePins(
        workspace_id=LABELLED_ME.workspace_id,
        include=include or {},
        exclude=exclude or {},
        dynamic=dynamic or DynamicReferences(),
    )


def run_json(workspace_cli, *arguments):
    return workspace_cli.run(*arguments, output_format="json")


def pin_results(result) -> list[tuple[str, str | None, str]]:
    """Each pin entry's list, channel ID, and result, in report order."""
    return [
        (entry["list"], entry.get("id"), entry["result"])
        for entry in json_output(result)["pins"]
    ]


def test_pin_without_a_terminal_refuses_before_signing_in(
    workspace_cli, served, provider
):
    merge_workspace_settings(
        include=["general", "project-*"], exclude=["C9", "set:archived"]
    )
    before = saved_files(CONFIG_DIR)
    result = workspace_cli.run("pin")
    assert result.exit_code == 2, result.output
    assert "--no-confirm" in result.stderr
    assert not served.calls
    assert provider.pin_calls == []
    assert saved_files(CONFIG_DIR) == before
    assert_private(result)


def test_a_confirmed_pin_writes_pins_and_never_touches_config(
    terminal, workspace_cli, served
):
    merge_workspace_settings(
        include=["general", "project-*", "C0123456789"],
        exclude=["C9", "set:archived"],
    )
    config_before = CONFIG_PATH.read_bytes()
    terminal.stdin = True
    result = workspace_cli.run("pin", input="y\n")
    assert result.exit_code == 0, result.output
    assert CONFIG_PATH.read_bytes() == config_before
    assert saved_pins() == pins(
        {"general": "C1", "C0123456789": "C0123456789"},
        {"C9": "C9"},
        dynamic=DynamicReferences(include=("project-*",), exclude=("set:archived",)),
    )
    assert PINS_PATH.stat().st_mode & 0o777 == 0o600
    assert "pinned: 3 pinned · 0 unchanged · 2 dynamic kept · 0 dropped" in (
        " ".join(result.stdout.split())
    )
    assert_private(result)


@pytest.mark.parametrize("answer", ["n\n", ""])
def test_a_declined_or_ended_confirmation_writes_nothing(
    *, terminal, workspace_cli, served, answer
):
    merge_workspace_settings(include=["general"])
    terminal.stdin = True
    before = saved_files(CONFIG_DIR)
    result = workspace_cli.run("pin", input=answer)
    assert result.exit_code == 1, result.output
    assert "Cancelled; no pins were written." in result.stderr
    assert saved_files(CONFIG_DIR) == before


@pytest.mark.parametrize("skip_confirmation", [False, True])
def test_json_pin_writes_only_with_no_confirm(workspace_cli, served, skip_confirmation):
    merge_workspace_settings(include=["general"], exclude=["project-*"])
    result = run_json(workspace_cli, "pin", *(["--no-confirm"] * skip_confirmation))
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["status"] == ("pinned" if skip_confirmation else "previewed")
    assert data["identity"] == {
        "user_id": LABELLED_ME.user_id,
        "workspace_id": LABELLED_ME.workspace_id,
    }
    assert data["pins"] == [
        {"list": "include", "id": "C1", "result": "pinned"},
        {"list": "exclude", "result": "dynamic"},
    ]
    expected = pins(
        {"general": "C1"}, dynamic=DynamicReferences(exclude=("project-*",))
    )
    assert saved_pins() == (expected if skip_confirmation else None)
    assert_private(result)


def test_pin_checks_existing_pins_by_id_and_reports_renamed_references(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=["old-general", "C0123456789"])
    write_pins({"old-general": "C1", "C0123456789": "C0123456789"}, dynamic={})
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    # The pinned ID is resolved, not the name the reference was written as.
    assert provider.pin_calls == [("C1", "C0123456789")]
    data = json_output(result)
    assert data["status"] == "unchanged"
    assert [entry["result"] for entry in data["pins"]] == ["unchanged", "unchanged"]
    # The binding is kept; the saved reference is what needs correcting.
    assert data["renamed"] == [{"list": "include", "id": "C1"}]
    assert saved_files(CONFIG_DIR) == before


def test_a_human_pin_says_how_to_correct_a_renamed_reference(workspace_cli, served):
    merge_workspace_settings(include=["old-general"])
    write_pins({"old-general": "C1"})
    result = workspace_cli.run("pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert (
        "old-general is now named general; run config add include general and "
        "config remove include old-general, then pin again."
    ) in " ".join(result.stdout.split())
    assert "renamed" in result.stderr  # The preview marks the entry.


def test_correcting_a_renamed_reference_then_pinning_moves_the_pin(
    workspace_cli, served
):
    merge_workspace_settings(include=["general"])
    write_pins({"old-general": "C1"})
    result = run_json(workspace_cli, "messages", "delete", "--preview")
    assert json_output(result)["error"]["code"] == "stale_pins"
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert sorted(pin_results(result)) == [
        ("include", "C1", "dropped"),
        ("include", "C1", "pinned"),
    ]
    assert saved_pins() == pins({"general": "C1"})
    result = run_json(workspace_cli, "messages", "delete", "--preview")
    assert result.exit_code == 0, result.output
    assert "renamed" not in json_output(result)


def test_pin_drops_pins_the_lists_no_longer_have(workspace_cli, served):
    merge_workspace_settings(include=["general"])
    write_pins({"general": "C1"}, {"safe": "C9"})
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "pinned"
    assert pin_results(result) == [
        ("include", "C1", "unchanged"),
        ("exclude", "C9", "dropped"),
    ]
    assert saved_pins() == pins({"general": "C1"})


def test_both_lists_are_looked_up_in_one_call(workspace_cli, served, provider):
    merge_workspace_settings(include=["general", "project-*"], exclude=["C9"])
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    # A provider that lists channels to find a name lists them once.
    assert provider.pin_calls == [("general", "project-*", "C9")]
    assert pin_results(result) == [
        ("include", "C1", "pinned"),
        ("include", None, "dynamic"),
        ("exclude", "C9", "pinned"),
    ]


def _slow_lookup(terminal: TtyStream, screens: list[str]):
    """A lookup that lists pages and waits on a rate limit, noting the screen."""

    async def reply(references: list[str]) -> list[Channel | None]:
        notify_discovery_progress(
            DiscoveryProgress(step="channels", unit="pages", done=7)
        )
        screens.append(terminal.screen())
        notify_rate_limit(RateLimitWait(seconds=3))
        screens.append(terminal.screen())
        notify_rate_limit(RateLimitWait())
        return [GENERAL]

    return reply


def test_a_long_lookup_shows_its_pages_and_waits_on_a_terminal(
    workspace_cli, served, provider, tty_errors
):
    merge_workspace_settings(include=["general"])
    screens: list[str] = []
    provider.pin_reply = _slow_lookup(tty_errors, screens)
    result = workspace_cli.run("pin", "--no-confirm", output_format="table")
    assert result.exit_code == 0, result.output
    listing, waiting = screens
    assert "Listing channels" in listing
    assert "7 pages" in listing
    assert "Rate limited · 3s" in waiting
    assert "Rate limited" not in result.stdout
    assert_private(result)


def test_a_json_pin_shows_no_progress(workspace_cli, served, provider, tty_errors):
    merge_workspace_settings(include=["general"])
    provider.pin_reply = _slow_lookup(tty_errors, [])
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert tty_errors.getvalue() == ""


def test_pin_starts_over_for_pins_from_another_workspace(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=["general"])
    write_pins({"general": "C7"}, workspace_id="T2")
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    # The other workspace's ID is never looked up here.
    assert provider.pin_calls == [("general",)]
    data = json_output(result)
    assert [(entry.get("id"), entry["result"]) for entry in data["pins"]] == [
        ("C1", "pinned"),
        ("C7", "dropped"),
    ]
    assert saved_pins() == pins({"general": "C1"})


def test_pin_with_nothing_to_change_does_not_write(workspace_cli, served):
    merge_workspace_settings(include=["general", "project-*"])
    write_pins({"general": "C1"}, dynamic={"include": ["project-*"]})
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "unchanged"
    assert saved_files(CONFIG_DIR) == before


def test_a_human_pin_with_nothing_to_change_says_so(workspace_cli, served):
    merge_workspace_settings(include=["general", "project-*"])
    write_pins({"general": "C1"}, dynamic={"include": ["project-*"]})
    result = workspace_cli.run("pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert (
        "Nothing to pin: 0 pinned · 1 unchanged · 1 dynamic kept · 0 dropped"
        in " ".join(result.stdout.split())
    )


def test_pin_drops_the_pins_left_behind_by_emptied_lists(workspace_cli, served):
    merge_workspace_settings(include=["general"], exclude=["C9"])
    write_pins({"general": "C1"}, {"C9": "C9"})
    merge_workspace_settings(include=[], exclude=[])
    stale = run_json(
        workspace_cli, "messages", "delete", "--preview", "--include", "general"
    )
    assert json_output(stale)["error"]["code"] == "stale_pins"

    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "pinned"
    assert pin_results(result) == [
        ("include", "C1", "dropped"),
        ("exclude", "C9", "dropped"),
    ]
    assert saved_pins() == pins()
    assert (
        run_json(
            workspace_cli, "messages", "delete", "--preview", "--include", "general"
        ).exit_code
        == 0
    )


def test_pinning_only_dynamic_entries_records_the_workspace(workspace_cli, served):
    merge_workspace_settings(include=["project-*"], exclude=["set:archived"])
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "pinned"
    assert saved_pins() == pins(
        dynamic=DynamicReferences(include=("project-*",), exclude=("set:archived",))
    )
    result = run_json(workspace_cli, "messages", "delete", "--preview")
    # Nothing is left to pin, so the run does not say there are no pins.
    assert "unpinned" not in json_output(result)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert json_output(result)["status"] == "unchanged"


@pytest.mark.parametrize(
    "recorded",
    [None, {"include": ["project-*"]}],
    ids=["record-without-sets", "set-added-since"],
)
def test_pin_records_a_set_added_to_existing_pins(workspace_cli, served, recorded):
    # Only the sets and patterns change: the pins themselves stay as they are.
    merge_workspace_settings(include=["general", "project-*"], exclude=["set:archived"])
    write_pins({"general": "C1"}, dynamic=recorded)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 0, result.output
    assert json_output(result)["status"] == "pinned"
    assert saved_pins() == pins(
        {"general": "C1"},
        dynamic=DynamicReferences(include=("project-*",), exclude=("set:archived",)),
    )
    assert "unpinned" not in json_output(
        run_json(workspace_cli, "messages", "delete", "--preview")
    )


def test_pin_requires_saved_references(workspace_cli, served, provider):
    merge_workspace_settings(include=[], exclude=[])
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 2, result.output
    message = json_output(result)["error"]["message"]
    assert "No saved channels or exclusions to pin" in message
    assert add_inclusions("work") in message
    assert provider.pin_calls == []


def test_pin_refuses_a_provider_that_cannot_pin(workspace_cli, isolated_registry):
    # Pinning only reads, so a provider that lacks the protocol cannot pin
    # whatever it declares.
    without_pinning = workspace_provider(CleanupProvider)
    serve(without_pinning)
    merge_workspace_settings(include=["general"])
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "refused_before_change"
    assert "does not support pinning" in result.output
    assert without_pinning.log == []
    assert not PINS_PATH.exists()


@pytest.mark.parametrize(
    "resolved",
    [Channel(id="C2", name="general"), None],
    ids=["another-conversation", "dynamic"],
)
def test_pin_refuses_a_pinned_id_that_does_not_resolve_to_its_conversation(
    workspace_cli, served, provider, resolved
):
    merge_workspace_settings(include=["general"])
    write_pins({"general": "C1"})
    # An ID names one conversation: never another, and never a set or pattern.
    provider.resolution["C1"] = resolved
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 1, result.output
    assert json_output(result)["error"]["code"] == "invalid_provider_data"
    assert "did not resolve to its own conversation" in result.output
    assert saved_files(CONFIG_DIR) == before


def test_pin_fails_closed_on_a_literal_the_provider_cannot_find(workspace_cli, served):
    merge_workspace_settings(include=["general", "ghost"])
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 1, result.output
    error = json_output(result)["error"]
    assert (error["code"], error["provider_code"]) == (
        "service_failed",
        "channel_not_found",
    )
    assert saved_files(CONFIG_DIR) == before
    assert_private(result)


async def _raises_with_a_token(references: list[str]) -> list[Channel | None]:
    raise RuntimeError(f"transport failure with {TOKEN}")


async def _interrupted(references: list[str]) -> list[Channel | None]:
    raise KeyboardInterrupt


async def _refused(references: list[str]) -> list[Channel | None]:
    raise ProviderError("fatal_error")


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (_raises_with_a_token, "unexpected_error"),
        (_interrupted, "cancelled"),
        (_refused, "service_failed"),
    ],
)
def test_a_failed_resolution_is_reported_and_writes_nothing(
    *, workspace_cli, served, provider, reply, code
):
    merge_workspace_settings(include=["general"])
    provider.pin_reply = reply
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 1, result.output
    assert json_output(result)["error"]["code"] == code
    assert "transport failure" not in result.output
    assert saved_files(CONFIG_DIR) == before
    assert_private(result)


def _answers(resolution: object):
    async def reply(references: list[str]) -> object:
        return resolution

    return reply


@pytest.mark.parametrize("resolution", [[GENERAL], "general", [GENERAL, "C9"]])
def test_a_malformed_resolution_is_refused(
    *, workspace_cli, served, provider, resolution
):
    merge_workspace_settings(include=["general", "C9"])
    provider.pin_reply = _answers(resolution)
    before = saved_files(CONFIG_DIR)
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 1, result.output
    assert json_output(result)["error"]["code"] == "invalid_provider_data"
    assert "invalid pin resolution" in result.output
    assert saved_files(CONFIG_DIR) == before


def test_pin_refuses_to_write_for_lists_that_changed_meanwhile(
    workspace_cli, served, provider
):
    merge_workspace_settings(include=["general"])

    async def resolve_and_change(references: list[str]) -> list[Channel | None]:
        # Another invocation protects a channel while resolution is in flight.
        merge_workspace_settings(exclude=["protected"])
        return [GENERAL]

    provider.pin_reply = resolve_and_change
    result = run_json(workspace_cli, "pin", "--no-confirm")
    assert result.exit_code == 2, result.output
    assert "changed while pinning" in result.output
    assert saved_settings(CONFIG_DIR).exclude == ("protected",)
    assert not PINS_PATH.exists()
    assert_private(result)


def test_pin_refuses_credentials_whose_account_changed(workspace_cli, served, provider):
    merge_workspace_settings(
        credentials={"token": TOKEN},
        account={"user_id": "U9", "workspace_id": LABELLED_ME.workspace_id},
        include=["general"],
    )
    result = run_json(workspace_cli, "pin")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "identity_mismatch"
    assert provider.pin_calls == []
    assert served.opened == served.closed == 1
    assert not PINS_PATH.exists()
    assert_private(result)


@pytest.mark.parametrize("output_format", ["json", "table"])
def test_only_the_table_names_the_saved_references_and_channels(
    *, workspace_cli, served, provider, output_format
):
    """A pin report's JSON gives lists, IDs, and results; the reference as
    saved, the channel's current name, and the account's labels are the
    table's alone."""
    merge_workspace_settings(include=["planted-saved-name"])
    write_pins({"planted-saved-name": "C1"})

    async def renamed(references: list[str]) -> list[Channel | None]:
        return [Channel(id="C1", name="planted-current-name")]

    provider.pin_reply = renamed
    result = workspace_cli.run("pin", "--no-confirm", output_format=output_format)
    assert result.exit_code == 0, result.output
    named = [
        "planted-saved-name",
        "planted-current-name",
        LABELLED_ME.user,
        LABELLED_ME.workspace,
    ]
    if output_format == "json":
        assert json_output(result)["renamed"] == [{"list": "include", "id": "C1"}]
        assert not [name for name in named if name in result.output]
    else:
        assert all(name in result.output for name in named)
