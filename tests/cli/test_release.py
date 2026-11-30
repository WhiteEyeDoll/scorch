from importlib.metadata import version

import pytest

from scorch.cli.release import RELEASE_NAMES, describe, release_name


def test_the_installed_minor_release_has_a_name():
    # Bumping the minor version in pyproject.toml needs a new volcano here.
    assert release_name(version("scorch")) is not None


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("0.1.0", "Surtsey"),
        ("0.1.7", "Surtsey"),
        ("0.1.0rc1", "Surtsey"),
        ("0.10.0", None),
        ("1.1.0", None),
        ("0", None),
    ],
)
def test_names_belong_to_minor_releases(given, expected):
    assert release_name(given) == expected


def test_description_names_the_release_only_when_it_has_one():
    assert describe("0.1.0") == "scorch v0.1.0 (Surtsey)"
    assert describe("9.9.0") == "scorch v9.9.0"


def test_each_volcano_names_one_minor_release():
    assert len(set(RELEASE_NAMES.values())) == len(RELEASE_NAMES)
    for key in RELEASE_NAMES:
        major, minor = key.split(".")
        assert f"{int(major)}.{int(minor)}" == key


def test_names_are_read_only():
    with pytest.raises(TypeError):
        RELEASE_NAMES["0.2"] = "Other"  # ty: ignore[invalid-assignment]
