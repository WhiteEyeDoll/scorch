import aiohttp
import pytest


@pytest.fixture(autouse=True)
def loopback_bypasses_proxies(monkeypatch):
    """Loopback servers are reached directly unless a test clears NO_PROXY,
    so a test that names a proxy shows which requests bypass it."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture(params=["home", "override"])
def netrc_authorization(monkeypatch, tmp_path, request):
    path = tmp_path / (".netrc" if request.param == "home" else "alternate.netrc")
    path.write_text(
        "machine 127.0.0.1 login private-netrc-user password private-netrc-password\n"
    )
    path.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    if request.param == "home":
        monkeypatch.delenv("NETRC", raising=False)
    else:
        monkeypatch.setenv("NETRC", str(path))
    return aiohttp.encode_basic_auth("private-netrc-user", "private-netrc-password")
