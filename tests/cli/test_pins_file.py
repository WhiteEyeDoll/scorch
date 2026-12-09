"""pins.yaml: loading, saving, applying pins to a run, and stale pins."""

import pytest
import yaml

from scorch.application.config import ConfigError, WorkspaceConfig, WorkspaceSelection
from scorch.application.pins import (
    WorkspacePins,
    apply_pins,
    load_pins,
    needs_correction,
    pins_path,
    save_pins,
)
from tests.support.fake import FAKE

SETTINGS = WorkspaceConfig(
    include=("general", "project-*", "C0123456789"),
    exclude=("protected", "set:archived"),
)
WORK = WorkspaceSelection(provider=FAKE, workspace="work", settings=SETTINGS)
PINS = WorkspacePins(
    workspace_id="T1",
    include={"general": "C1", "C0123456789": "C0123456789"},
    exclude={"protected": "C9"},
)


def test_no_pins_sends_references_as_written():
    applied = apply_pins(None, SETTINGS)
    assert applied.include == tuple(SETTINGS.include)
    assert applied.exclude == tuple(SETTINGS.exclude)
    assert applied.pinned_by == {}
    assert applied.workspace_id is None


def test_pinned_references_are_sent_as_ids_with_the_reference_that_pinned_them():
    applied = apply_pins(PINS, SETTINGS)
    assert applied.include == ("C1", "project-*", "C0123456789")
    assert applied.exclude == ("C9", "set:archived")
    assert applied.pinned_by == {
        "C1": "general",
        "C0123456789": "C0123456789",
        "C9": "protected",
    }
    assert applied.workspace_id == "T1"


def test_a_channel_override_is_sent_as_typed_but_protections_stay_pinned():
    applied = apply_pins(PINS, SETTINGS, include=["general"])
    assert applied.include == ("general",)
    assert applied.exclude == ("C9", "set:archived")
    assert applied.pinned_by == {"C9": "protected"}


@pytest.mark.parametrize(
    ("list_name", "named"),
    [
        ("include", "saved inclusions (include)"),
        ("exclude", "saved exclusions (exclude)"),
    ],
)
def test_a_pin_for_a_removed_reference_is_stale(list_name, named):
    mapping = {**PINS.of(list_name), "gone": "C7"}
    stale = PINS.model_copy(update={list_name: mapping})
    with pytest.raises(ConfigError, match="run 'scorch pin'") as caught:
        apply_pins(stale, SETTINGS)
    assert caught.value.code == "stale_pins"
    assert f"no longer in the {named};" in str(caught.value)


def test_a_pin_counts_only_for_its_own_list():
    swapped = WorkspacePins(workspace_id="T1", exclude={"general": "C1"})
    with pytest.raises(ConfigError) as caught:
        apply_pins(swapped, SETTINGS)
    assert caught.value.code == "stale_pins"


@pytest.mark.parametrize(
    ("reference", "channel_id", "name", "expected"),
    [
        ("general", "C1", "general", False),
        ("C1", "C1", "renamed", False),  # An ID never needs correcting.
        ("old-general", "C1", "general", True),
        ("room/general", "C1", "general", True),  # The saved text should be the name.
    ],
)
def test_a_reference_needs_correction_when_it_no_longer_names_its_channel(
    *, reference, channel_id, name, expected
):
    assert needs_correction(reference, channel_id, name) is expected


def test_pins_round_trip_privately_as_reference_to_id_maps(tmp_path):
    other = WorkspaceSelection(
        provider=FAKE, workspace="personal", settings=WorkspaceConfig()
    )
    # Without a pins file there are no pins.
    assert load_pins(tmp_path, WORK) is None
    save_pins(tmp_path, WORK, PINS)
    save_pins(tmp_path, other, WorkspacePins(workspace_id="T2"))
    assert load_pins(tmp_path, WORK) == PINS
    assert load_pins(tmp_path, other) == WorkspacePins(workspace_id="T2")
    assert pins_path(tmp_path).stat().st_mode & 0o777 == 0o600
    written = yaml.safe_load(pins_path(tmp_path).read_text(encoding="utf-8"))
    assert written["workspaces"][FAKE]["work"] == {
        "workspace_id": "T1",
        "include": {"general": "C1", "C0123456789": "C0123456789"},
        "exclude": {"protected": "C9"},
    }


def test_the_sets_and_patterns_an_older_pin_recorded_are_read_and_dropped(tmp_path):
    record = (
        "workspaces: {fake: {work: {workspace_id: T1, include: {general: C1}, "
        "dynamic: {include: [project-*], exclude: [set:archived]}}}}\n"
    )
    pins_path(tmp_path).write_text(record, encoding="utf-8")
    loaded = load_pins(tmp_path, WORK)
    assert loaded == WorkspacePins(workspace_id="T1", include={"general": "C1"})
    assert loaded is not None
    save_pins(tmp_path, WORK, loaded)
    written = yaml.safe_load(pins_path(tmp_path).read_text(encoding="utf-8"))
    assert "dynamic" not in written["workspaces"][FAKE]["work"]


@pytest.mark.parametrize(
    "text",
    [
        "- not a mapping\n",
        "version: 2\nworkspaces: {}\n",
        "version: true\nworkspaces: {}\n",
        "version: 1.0\nworkspaces: {}\n",
        "workspaces: {fake: {work: {include: {a: C1}}}}\n",
        # A reference pinned twice in one list is a duplicate YAML key.
        "workspaces: {fake: {work: {workspace_id: T1, include: {a: C1, a: C2}}}}\n",
        "workspaces: {fake: {work: {workspace_id: T1, include: {a: ''}}}}\n",
        "workspaces: {fake: {work: {workspace_id: T1, include: {a: ' '}}}}\n",
        "workspaces: {fake: {work: {workspace_id: T1, include: {' ': C1}}}}\n",
        "workspaces: {fake: {work: {workspace_id: ' ', include: {a: C1}}}}\n",
        'workspaces: {fake: {work: {workspace_id: T1, include: {a: "C\\x07"}}}}\n',
        "workspaces: {fake: {work: {workspace_id: T1, other: {a: C1}}}}\n",
        "workspaces: {fake: {work: {workspace_id: T1, include: [a]}}}\n",
    ],
)
def test_malformed_pins_files_are_rejected(tmp_path, text):
    pins_path(tmp_path).write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_pins(tmp_path, WORK)
    # Schema problems say how to start over; the
    # YAML reader names non-mappings and duplicate keys itself.
    if text.startswith("workspaces") and "a: C1, a: C2" not in text:
        assert "delete pins.yaml" in str(caught.value)
