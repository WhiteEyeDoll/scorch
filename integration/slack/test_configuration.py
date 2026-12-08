"""Pins, credential stores, and renewal, in the suite's own configuration directory."""

from datetime import UTC, datetime, timedelta

import pytest

from integration.slack.target import SlackTarget
from integration.support import eventually
from scorch.cli.config import (
    WorkspaceSelection,
    config_file,
    directory_lock,
    load_config,
    select_workspace,
)
from scorch.cli.credentials import (
    credentials_path,
    keychain_backend,
    load_sign_in,
    save_sign_in,
    store_of,
)
from scorch.cli.pins import WorkspacePins, load_pins
from scorch.cli.reports import PinReport, PinResult


def selection(live: SlackTarget) -> WorkspaceSelection:
    return select_workspace(
        load_config(config_file(live.config_dir)), "slack", live.alias
    )


def results(report: PinReport) -> dict[str, PinResult]:
    return {entry.reference: entry.result for entry in report.pins}


def check_before_pin(live: SlackTarget, prior: WorkspacePins | None) -> None:
    """Without a record the plan says so; earlier pins for other references,
    or from another workspace, no longer match and stop the run."""
    before = live.cli("messages", "delete", "--preview", "--all-dates")
    if prior is None:
        assert before.exit_code == 0, before
        assert before.report().unpinned, before
    elif (prior.include or prior.exclude) or prior.workspace_id != live.workspace_id:
        assert before.exit_code == 2, before
        assert before.error().code == "stale_pins", before
    else:
        assert before.exit_code == 0, before
        assert before.omits("unpinned"), before


def check_rename(live: SlackTarget, included: str, included_name: str) -> None:
    """A renamed channel stays in scope by ID, the run calls for the saved
    reference to be corrected, and config and pin move the pin to the new
    name. Skips when workspace policy forbids the rename."""
    try:
        renamed = live.rename_channel(included, "pin-moved")
    except PermissionError as refusal:
        pytest.skip(f"Slack refused the channel rename ({refusal}); pins checked")
    run = eventually(
        lambda: live.cli("messages", "delete", "--preview", "--all-dates"),
        lambda run: (
            run.exit_code == 0
            and [entry.id for entry in run.report().renamed] == [included]
        ),
    )
    assert run.exit_code == 0, run
    preview = run.report()
    assert [channel.id for channel in preview.channels] == [included], run
    # JSON names the renamed pin by ID; the names are for the table.
    assert [(entry.list, entry.id) for entry in preview.renamed] == [
        ("include", included)
    ], run
    checked = live.cli("pin", "--no-confirm")
    assert checked.exit_code == 0, checked
    pin = checked.pin()
    assert pin.status == "unchanged", checked
    assert [entry.reference for entry in pin.renamed] == [included_name], checked
    added = live.cli("config", "add", "include", renamed)
    assert added.exit_code == 0, added
    corrected = live.cli("config", "remove", "include", included_name)
    # The old reference's pin goes with it; the new name is looked up until pinned.
    assert corrected.exit_code == 0, corrected
    assert corrected.setup().dropped_pins == 1, corrected
    moved = live.cli("pin", "--no-confirm")
    assert moved.exit_code == 0, moved
    assert results(moved.pin()) == {renamed: "pinned"}, moved
    run = live.cli("messages", "delete", "--preview", "--all-dates")
    assert run.exit_code == 0, run
    assert run.omits("renamed"), run


def test_pins_bind_names_to_ids_through_renames_and_removals(live: SlackTarget):
    included = live.create_channel("pin-in")
    protected = live.create_channel("pin-out")
    included_name = live.channel_name(included)
    protected_name = live.channel_name(protected)
    prior = load_pins(live.config_dir, selection(live))
    for change in (
        ("set", "include", included_name),
        ("add", "exclude", protected_name),
    ):
        configured = live.cli("config", *change)
        assert configured.exit_code == 0, configured

    check_before_pin(live, prior)

    pinned = live.cli("pin", "--no-confirm")
    assert pinned.exit_code == 0, pinned
    assert pinned.pin().status == "pinned", pinned
    pins = load_pins(live.config_dir, selection(live))
    assert pins is not None
    assert pins.workspace_id == live.workspace_id
    assert pins.include == {included_name: included}
    assert pins.exclude == {protected_name: protected}

    # Runs send the pinned IDs, not the names written in config.yaml.
    run = live.cli("messages", "delete", "--preview", "--all-dates")
    assert run.exit_code == 0, run
    preview = run.report()
    assert [entry.id for entry in preview.channels] == [included], run
    assert not preview.unpinned, run

    # Removing a pinned exclusion drops its pin with it, so runs keep working.
    cleared = live.cli("config", "clear", "exclude")
    assert cleared.exit_code == 0, cleared
    assert cleared.setup().dropped_pins == 1, cleared
    run = live.cli("messages", "delete", "--preview", "--all-dates")
    assert run.exit_code == 0, run
    assert run.report().mode == "preview", run
    repinned = live.cli("pin", "--no-confirm")
    assert repinned.exit_code == 0, repinned
    assert results(repinned.pin()) == {included_name: "unchanged"}, repinned

    # Last, because workspace policy may forbid it.
    check_rename(live, included, included_name)


def test_credential_store_switches_and_verifies(live: SlackTarget):
    directory = live.config_dir
    original = store_of(directory, selection(live))
    try:
        moved = live.cli("config", "set", "credential-store", "file")
        assert moved.exit_code == 0, moved
        assert moved.setup().credential_store == "file", moved
        assert credentials_path(directory).stat().st_mode & 0o777 == 0o600
        checked = live.cli("auth", "--check")
        assert checked.exit_code == 0, checked
        assert checked.setup().credential_store == "file", checked
        if keychain_backend() is None:
            pytest.skip("no OS keychain on this host; file store verified")
        moved = live.cli("config", "set", "credential-store", "keychain")
        assert moved.exit_code == 0, moved
        assert moved.setup().credential_store == "keychain", moved
        checked = live.cli("auth", "--check")
        assert checked.exit_code == 0, checked
    finally:
        # Put the credentials back in the store they started in, through the
        # same CLI path, which removes the entry it replaces.
        restored = live.cli("config", "set", "credential-store", original)
        assert restored.exit_code == 0, restored


def test_an_app_token_due_for_renewal_is_renewed_in_place(
    live: SlackTarget, channel: str
):
    """A Slack-app sign-in renews itself before a command when its access token
    is within ten minutes of expiry, rotating both tokens.

    A fresh sign-in has about twelve hours left, so the saved expiry is moved
    forward to make the next command renew. The refresh token is single-use:
    if Slack refuses the refresh, sign the alias in again.
    """
    if live.browser_session:
        pytest.skip("browser sessions do not renew")
    store = selection(live)
    with directory_lock(live.config_dir):
        before = load_sign_in(live.config_dir, store)
        if (
            before is None
            or before.method != "browser"
            or "refresh_token" not in before.credentials
        ):
            pytest.skip("this alias has no renewable Slack-app sign-in")
        due = before.model_copy(
            update={"expires_at": datetime.now(UTC) + timedelta(seconds=60)}
        )
        save_sign_in(live.config_dir, store, due)

    run = live.cli(
        "messages", "delete", "--preview", "--all-dates", "--include", channel
    )
    assert run.exit_code == 0, run
    assert run.report().mode == "preview", run

    after = load_sign_in(live.config_dir, store)
    assert after is not None
    assert after.expires_at is not None
    # Compared without printing: a failure message must not show a token.
    renewed = after.credentials["token"] != before.credentials["token"]
    rotated = after.credentials["refresh_token"] != before.credentials["refresh_token"]
    assert renewed
    assert rotated
    assert after.expires_at > datetime.now(UTC) + timedelta(hours=1)
    assert after.account == before.account
    # The renewed sign-in works, and is not renewed again.
    checked = live.cli("auth", "--check")
    assert checked.exit_code == 0, checked
    current = load_sign_in(live.config_dir, store)
    assert current is not None
    assert current.credentials["token"] == after.credentials["token"]
