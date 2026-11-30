"""The app manifest users paste from the docs matches what sign-in requests."""

import json
import re
from pathlib import Path

from scorch.providers.slack import oauth, scopes

DOCS = Path(__file__).resolve().parents[4] / "docs" / "providers" / "slack"


def manifest(guide: str = "sign-in.md") -> dict:
    (block,) = re.findall(
        r"```json\n(.*?\"display_information\".*?)```",
        (DOCS / guide).read_text(encoding="utf-8"),
        re.DOTALL,
    )
    return json.loads(block)


def test_manifest_requests_exactly_the_user_scopes_sign_in_asks_for():
    config = manifest()["oauth_config"]
    user = config["scopes"]["user"]
    assert len(user) == len(set(user))
    assert set(user) == set(scopes.USER_SCOPES)
    assert "bot" not in config["scopes"]


def test_manifest_enables_pkce_rotation_and_the_default_redirect():
    data = manifest()
    assert data["oauth_config"]["pkce_enabled"] is True
    assert data["oauth_config"]["redirect_urls"] == [oauth.DEFAULT_REDIRECT_URI]
    assert data["settings"]["token_rotation_enabled"] is True


def test_the_integration_setup_app_adds_only_what_seeding_needs():
    data = manifest("live-tests.md")
    user = data["oauth_config"]["scopes"]["user"]
    assert len(user) == len(set(user))
    # Channel management, and pins.add for the pinned message shape.
    assert set(user) == set(scopes.USER_SCOPES) | {
        "channels:write",
        "groups:write",
        "pins:write",
    }
    assert data["oauth_config"]["pkce_enabled"] is True
    assert data["oauth_config"]["redirect_urls"] == [oauth.DEFAULT_REDIRECT_URI]
