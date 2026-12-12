"""The files command: scoped and orphaned previews, authorization, privacy, reports."""

import re

import pytest

from scorch.cli.subjects import subject_named
from scorch.errors import ProviderError
from tests.support.cli_cleanup import (
    UNREPORTED_SHARES,
    file,
    merge_workspace_settings,
)
from tests.support.cli_harness import json_output
from tests.support.providers import file_deletion
from tests.support.reports import unwrapped
from tests.support.secrets import (
    PRIVATE_FILE_NAME,
    assert_private,
)


def _listings(provider) -> list[tuple[str, tuple[str, ...]]]:
    return [(listing.operation, listing.channel_ids) for listing in provider.listings]


def _deleted(provider) -> list[str]:
    return [deleted.id for deleted in provider.received("delete_file")]


@pytest.mark.parametrize("verbose", [False, True])
def test_preview_lists_ids_without_names_and_reports_skips(
    workspace_cli, with_files, verbose
):
    flags = ["--verbose"] if verbose else []
    result = workspace_cli.run(
        "files", "delete", "--preview", *flags, output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["mode"] == "preview"
    assert data["subject"] == "files"
    assert not {"include", "exclude"} & set(data)
    assert data["channels"] == [{"id": "C1", "count": 1}]
    assert data["eligible"] == 1
    assert data["shared_elsewhere"] == 1
    assert data["ineligible"] == 1
    # The files themselves are listed only with --verbose, by ID and never
    # by name.
    assert data.get("files") == (
        [
            {
                "id": "F1",
                "created_at": "2023-11-14T22:13:20+00:00",
                "file_type": "pdf",
                "size": 2048,
                "channel_ids": ["C1"],
            }
        ]
        if verbose
        else None
    )
    assert PRIVATE_FILE_NAME not in result.output
    assert _listings(with_files) == [("list_files", ("C1",))]
    assert _deleted(with_files) == []
    assert_private(result)


def test_verbose_table_preview_explains_the_skipped_files(workspace_cli, with_files):
    result = workspace_cli.run(
        "files", "delete", "--preview", "--verbose", terminal_width=140
    )
    assert result.exit_code == 0, result.output
    assert "1 eligible file" in result.stdout
    assert "also shared outside the scope" in result.stdout
    assert "not eligible (not deletable, or not fully described" in result.stdout


def test_table_preview_summarizes_size_and_the_unreported_share_limitation(
    workspace_cli, with_files
):
    result = workspace_cli.run("files", "delete", "--preview", terminal_width=140)
    assert result.exit_code == 0, result.output
    assert (
        "1 eligible file in 1 channel · 2.0 KiB · uploaded 2023-11-14 – 2023-11-14"
        in result.stdout
    )
    assert UNREPORTED_SHARES.message in result.stdout


def test_json_file_plans_and_reports_state_the_unreported_share_limitation(
    workspace_cli, with_files
):
    # Unattended runs never see the table note or the DELETE prompt.
    for args in (["delete", "--preview"], ["delete", "--no-confirm"]):
        result = workspace_cli.run("files", *args, output_format="json")
        assert result.exit_code == 0, result.output
        (limitation,) = json_output(result)["limitations"]
        assert limitation == {
            "code": UNREPORTED_SHARES.code,
            "message": UNREPORTED_SHARES.message,
        }
    # Nothing eligible: nothing that could be deleted, so no limitation.
    result = workspace_cli.run(
        "files", "delete", "--preview", "--before", "2000-01-01", output_format="json"
    )
    assert result.exit_code == 0, result.output
    assert "limitations" not in json_output(result)


HIDDEN_NOTE = "also shared where you cannot see"
UNSENT_NOTE = "also shared in messages not sent yet"
# The shares a file plan counts but cannot place in a chosen channel: those
# the service hides, and links from messages not sent yet, which only a run
# that reaches everywhere deletes.
UNPLACED = [
    pytest.param("hidden_shares", HIDDEN_NOTE, [], id="hidden"),
    pytest.param("unsent_shares", UNSENT_NOTE, ["--whole-files"], id="unsent"),
]


@pytest.fixture
def with_hidden_shares(with_files):
    with_files.files[0] = file("F1", "C1", hidden_shares=2)
    return with_files


def test_files_with_hidden_shares_are_planned_and_counted(
    workspace_cli, with_hidden_shares
):
    data = json_output(
        workspace_cli.run(
            "files", "delete", "--preview", "--verbose", output_format="json"
        )
    )
    assert data["eligible"] == 1
    assert data["hidden_shares"] == 1
    assert [(item["id"], item["hidden_shares"]) for item in data["files"]] == [
        ("F1", 2)
    ]
    shown = unwrapped(
        workspace_cli.run(
            "files", "delete", "--preview", "--verbose", terminal_width=160
        ).stdout
    )
    assert f"1 file is {HIDDEN_NOTE}; deleting it removes it there too" in shown
    assert "general, 2 where you cannot see" in shown


def test_files_with_unsent_shares_are_counted_and_reach_needs_everywhere(
    workspace_cli, with_files
):
    with_files.files[0] = file("F1", "C1", unsent_shares=2)
    preview = ["files", "delete", "--preview", "--verbose"]
    # Scorch cannot take a file out of an unsent message, so only a run that
    # reaches everywhere deletes it, and the plan counts it.
    selected = json_output(workspace_cli.run(*preview, output_format="json"))
    assert selected["eligible"] == 0
    data = json_output(
        workspace_cli.run(*preview, "--whole-files", output_format="json")
    )
    assert (data["eligible"], data["unsent_shares"]) == (1, 1)
    assert [(item["id"], item["unsent_shares"]) for item in data["files"]] == [
        ("F1", 2)
    ]
    shown = unwrapped(
        workspace_cli.run(*preview, "--whole-files", terminal_width=160).stdout
    )
    assert f"1 file is {UNSENT_NOTE}; deleting it removes it there too" in shown
    # The Reach row says how far the deletion goes, though no channel lies
    # beyond the chosen ones.
    assert "is deleted there too, unless an excluded channel holds it" in shown
    assert "general, 2 in messages not sent yet" in shown


def test_a_file_unsent_to_an_excluded_channel_is_only_taken_out_everywhere(
    workspace_cli, with_files
):
    # A message not sent yet is to take it to the protected C9: kept there,
    # as a share there would be, so not counted among the files deleted.
    with_files.files[0] = file(
        "F1", "C1", held=True, unsent_shares=1, unsent_to=("C9",)
    )
    data = json_output(
        workspace_cli.run(
            "files",
            "delete",
            "--preview",
            "--whole-files",
            "--verbose",
            output_format="json",
        )
    )
    assert (data["eligible"], data["shares_to_remove"]) == (1, 1)
    assert "unsent_shares" not in data
    assert [(item["id"], item["remove_from"]) for item in data["files"]] == [
        ("F1", ["C1"])
    ]


@pytest.mark.parametrize(("field", "note", "flags"), UNPLACED)
def test_files_without_unplaced_shares_say_nothing_of_them(
    workspace_cli, with_files, field, note, flags
):
    preview = ["files", "delete", "--preview", *flags]
    data = json_output(workspace_cli.run(*preview, "--verbose", output_format="json"))
    assert field not in data
    assert all(field not in item for item in data["files"])
    assert note not in workspace_cli.run(*preview, terminal_width=160).stdout


@pytest.mark.parametrize(("field", "note", "flags"), UNPLACED)
def test_the_delete_prompt_repeats_the_unplaced_shares(
    terminal, workspace_cli, with_files, field, note, flags
):
    with_files.files[0] = file(
        "F1",
        "C1",
        hidden_shares=2 if field == "hidden_shares" else None,
        unsent_shares=2 if field == "unsent_shares" else 0,
    )
    terminal.stdin = True
    result = workspace_cli.run(
        "files", "delete", *flags, input="DELETE\n", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    assert _deleted(with_files) == ["F1"]
    shown = unwrapped(result.stderr)
    # The note in the plan and the prompt, before the provider's limitation.
    assert shown.count(note) == 2
    assert (
        "permanently delete these files in fake/work. "
        f"1 file is {note}; deleting it removes it there too. "
        f"{UNREPORTED_SHARES.message}"
    ) in shown


def test_orphaned_mode_ignores_the_channels(workspace_cli, with_files):
    result = workspace_cli.run(
        "files",
        "delete",
        "--preview",
        "--orphaned",
        "only",
        "--verbose",
        output_format="json",
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["files_scope"] == "orphaned"
    assert "include" not in data
    assert data["channels"] == []
    assert [item["id"] for item in data["files"]] == ["F4"]
    assert [item["code"] for item in data["limitations"]] == [UNREPORTED_SHARES.code]
    assert _listings(with_files) == [("list_files", ())]
    assert with_files.listings[0].files_scope == "orphaned"
    assert with_files.resolutions == []

    result = workspace_cli.run(
        "files", "delete", "--preview", "--orphaned", "only", terminal_width=120
    )
    assert result.exit_code == 0, result.output
    assert "Orphaned · your uploads" in result.stdout
    assert "Channels" not in result.stdout
    # Orphan mode is where a file shared only where it is not reported shows up.
    assert UNREPORTED_SHARES.message in result.stdout


def test_confirmed_deletion_warns_about_every_share_and_deletes_only_the_plan(
    terminal, workspace_cli, with_files
):
    terminal.stdin = True
    result = workspace_cli.run("files", "delete", input="DELETE\n", terminal_width=120)
    assert result.exit_code == 0, result.output
    assert _deleted(with_files) == ["F1"]
    assert "Deleted 1 · of 1 eligible" in result.stdout
    assert "Redacted" not in result.stdout
    assert "redacted" not in result.stderr
    # The provider's limitation is repeated at the prompt, after the plan's
    # own note, and not in the Action row.
    shown = unwrapped(result.stderr)
    note = UNREPORTED_SHARES.message
    assert f"permanently delete these files in fake/work. {note}" in shown
    assert shown.count(note) == 2
    assert subject_named("files").words(None).summary in shown
    # Authorization shows the channel list; the file list needs --verbose.
    assert "# Channels" in result.stderr
    assert "🗎 Files" not in result.stderr
    assert not re.search(r"\bF1\b", result.stderr)
    assert PRIVATE_FILE_NAME not in result.output
    assert_private(result)


def test_json_delete_with_no_confirm_reports_outcomes_and_failures(
    workspace_cli, with_files
):
    with_files.files.append(file("F5", "C1"))
    with_files.replies[file_deletion("F5")] = ProviderError(
        "cant_delete_file", outcome="refused"
    )
    result = workspace_cli.run("files", "delete", "--no-confirm", output_format="json")
    assert result.exit_code == 1, result.output
    data = json_output(result)
    assert data["mode"] == "apply"
    # test_subjects checks the counts every command reports; a file's failure
    # names the file.
    assert (data["result"]["eligible"], data["result"]["deleted"]) == (2, 1)
    assert data["result"]["failures"] == [
        {"kind": "file", "file_id": "F5", "code": "cant_delete_file"}
    ]
    assert _deleted(with_files) == ["F1", "F5"]
    assert_private(result)


def test_files_require_a_scope_unless_orphaned(workspace_cli, with_files):
    merge_workspace_settings(include=[])
    result = workspace_cli.run("files", "delete", "--preview", output_format="json")
    assert result.exit_code == 2
    assert "--orphaned only" in result.output
    result = workspace_cli.run(
        "files", "delete", "--preview", "--orphaned", "only", output_format="json"
    )
    assert result.exit_code == 0, result.output


def test_table_apply_shows_discovery_on_stderr_and_results_on_stdout(
    workspace_cli, with_files
):
    result = workspace_cli.run(
        "files", "delete", "--no-confirm", "--verbose", terminal_width=120
    )
    assert result.exit_code == 0, result.output
    assert "Discovering your files" in result.stderr
    assert result.stdout.count("✓ Finished") == 1
    assert "Deleted 1" in result.stdout
    # The pre-confirmation scope and file table stay on stderr, names only with -v.
    assert PRIVATE_FILE_NAME in result.stderr
    assert PRIVATE_FILE_NAME not in result.stdout
    assert_private(result, verbose=True)


@pytest.mark.parametrize("apply", [False, True])
def test_with_orphaned_adds_files_shared_nowhere_to_the_channels_files(
    workspace_cli, with_files, apply
):
    verb = ["delete", "--no-confirm"] if apply else ["delete", "--preview"]
    result = workspace_cli.run(
        "files", *verb, "--orphaned", "also", "--verbose", output_format="json"
    )
    assert result.exit_code == 0, result.output
    data = json_output(result)
    assert data["files_scope"] == "channels_and_orphaned"
    # F1 is in scope and F4 is shared nowhere; F2 is also shared in the
    # protected channel and F3 cannot be deleted.
    assert [item["id"] for item in data["files"]] == ["F1", "F4"]
    assert (data["shared_elsewhere"], data["ineligible"]) == (1, 1)
    assert _listings(with_files) == [("list_files", ()), ("list_files", ("C1",))]
    # One list_files call serves both parts; its orphans are logged apart.
    assert {listing.files_scope for listing in with_files.listings} == {
        "channels_and_orphaned"
    }
    assert _deleted(with_files) == (["F1", "F4"] if apply else [])
    assert_private(result)


def test_with_orphaned_shows_both_parts_of_the_scope(workspace_cli, with_files):
    result = workspace_cli.run(
        "files", "delete", "--preview", "--orphaned", "also", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    plain = unwrapped(result.stdout)
    assert "2 eligible files · 1 in 1 channel · 1 orphaned" in plain
    assert "In these channels, and orphaned" in plain
    assert "Include 1 entry · 1 as written" in plain


@pytest.mark.parametrize(
    ("flags", "says"),
    [
        (["--orphaned", "only", "--include", "C1"], "--include"),
        (["--orphaned", "only", "--whole-files"], "--whole-files"),
        # An orphaned file is in no channel, so no exclusion can remove one.
        (["--orphaned", "only", "--exclude", "C1"], "--exclude"),
    ],
)
def test_the_orphan_options_refuse_contradicting_combinations(
    workspace_cli, with_files, flags, says
):
    result = workspace_cli.run(
        "files", "delete", "--preview", *flags, output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_options"
    assert says in error["message"]
    assert with_files.listings == []


def test_with_orphaned_still_needs_a_channel_scope(workspace_cli, with_files):
    merge_workspace_settings(include=[])
    result = workspace_cli.run(
        "files", "delete", "--preview", "--orphaned", "also", output_format="json"
    )
    assert result.exit_code == 2
    assert "--orphaned only" in result.output
    assert with_files.listings == []


TAKEN_OUT = "only taken out of the chosen channels"


@pytest.fixture
def with_held_files(with_files):
    # F2 is shared in C1 and the protected C9, by the user's own messages;
    # F5 in C1 and C7, a channel neither chosen nor excluded.
    with_files.files[1] = file("F2", "C1", "C9", held=True)
    with_files.files.append(file("F5", "C1", "C7", held=True))
    return with_files


def test_a_file_shared_beyond_the_chosen_channels_is_only_taken_out(
    workspace_cli, with_held_files
):
    data = json_output(
        workspace_cli.run(
            "files", "delete", "--preview", "--verbose", output_format="json"
        )
    )
    assert (data["eligible"], data["shares_to_remove"], data["file_reach"]) == (
        3,
        2,
        "selected",
    )
    assert "shared_elsewhere" not in data
    assert {item["id"]: item.get("remove_from") for item in data["files"]} == {
        "F1": None,
        "F2": ["C1"],
        "F5": ["C1"],
    }
    shown = unwrapped(
        workspace_cli.run(
            "files", "delete", "--preview", "--verbose", terminal_width=160
        ).stdout
    )
    assert "1 eligible file to delete · 2 shares to take out" in shown
    assert "is only taken out of them (--whole-files deletes it)" in shown
    assert f"2 shares are {TAKEN_OUT}" in shown
    assert "general (taken out), C9" in shown


def test_a_confirmed_run_takes_the_shares_out_and_says_so(
    terminal, workspace_cli, with_held_files
):
    terminal.stdin = True
    result = workspace_cli.run("files", "delete", input="DELETE\n", terminal_width=160)
    assert result.exit_code == 0, result.output
    assert _deleted(with_held_files) == ["F1"]
    assert [
        (share.file.id, share.message.channel_id)
        for share in with_held_files.received("remove_file_share")
    ] == [("F2", "C1"), ("F5", "C1")]
    shown = unwrapped(result.stderr)
    prompt = f"permanently delete these files in fake/work. 2 shares are {TAKEN_OUT}"
    assert prompt in shown
    assert "Deleted 1 · Taken out of channels 2" in result.stdout


def test_everywhere_deletes_whole_files_except_where_an_exclusion_protects(
    terminal, workspace_cli, with_held_files
):
    data = json_output(
        workspace_cli.run(
            "files",
            "delete",
            "--preview",
            "--whole-files",
            "--verbose",
            output_format="json",
        )
    )
    # F5 goes everywhere; F2 is in the excluded C9, so it is only taken out.
    assert (data["file_reach"], data["shared_beyond"], data["shares_to_remove"]) == (
        "everywhere",
        1,
        1,
    )
    assert {item["id"]: item.get("remove_from") for item in data["files"]} == {
        "F1": None,
        "F5": None,
        "F2": ["C1"],
    }
    terminal.stdin = True
    result = workspace_cli.run(
        "files", "delete", "--whole-files", input="DELETE\n", terminal_width=160
    )
    assert result.exit_code == 0, result.output
    assert _deleted(with_held_files) == ["F1", "F5"]
    shown = unwrapped(result.stderr)
    assert (
        "1 file is also shared in channels you did not choose; deleting it removes "
        "it there too"
    ) in shown


def test_everywhere_has_nothing_to_reach_for_orphaned_files(workspace_cli, with_files):
    result = workspace_cli.run(
        "files",
        "delete",
        "--preview",
        "--orphaned",
        "only",
        "--whole-files",
        output_format="json",
    )
    assert result.exit_code != 0
    assert json_output(result)["error"]["code"] == "invalid_options"
    assert with_files.listings == []
