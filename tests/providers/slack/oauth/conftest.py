import pytest

from tests.providers.slack.oauth.support import install_sdk


@pytest.fixture
def sdk(monkeypatch):
    return install_sdk(monkeypatch)
