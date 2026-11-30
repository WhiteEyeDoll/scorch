import aiohttp
import pytest


@pytest.fixture(autouse=True)
def no_external_proxy(monkeypatch):
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "ALL_PROXY",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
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
