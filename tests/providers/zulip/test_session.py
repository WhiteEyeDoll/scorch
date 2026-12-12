"""Zulip's session: configuration only from Scorch, never from the SDK's
environment variables or ~/.zuliprc; redirects refused; failures sanitized.

The real SDK runs against the local server in tests/support/wire.py.
"""

import base64
import logging
from pathlib import Path

import pytest
import requests.adapters
import requests.certs

from scorch.errors import ProviderError
from scorch.providers.zulip.boundary import read
from scorch.providers.zulip.payloads import OwnUser
from scorch.providers.zulip.session import USER_AGENT, open_client
from tests.support.secrets import assert_sanitized
from tests.support.wire import TEST_CA, Answer, json_answer, local_server, server_tls
from tests.support.zulip import API_KEY, EMAIL, ZulipServer, credentials, success

PLANTED_KEY = "planted-environment-api-key"


@pytest.fixture(autouse=True)
def planted_configuration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every source the SDK reads on its own, set to something else."""
    rc = tmp_path / ".zuliprc"
    rc.write_text(
        f"[api]\nemail=planted@example.test\nkey={PLANTED_KEY}\n"
        "site=https://planted.invalid\ninsecure=true\n"
    )
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine 127.0.0.1 login netrc-user password netrc-password\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ZULIP_CONFIG", str(rc))
    monkeypatch.setenv("ZULIP_EMAIL", "planted@example.test")
    monkeypatch.setenv("ZULIP_API_KEY", PLANTED_KEY)
    monkeypatch.setenv("ZULIP_SITE", "https://planted.invalid")
    monkeypatch.setenv("ZULIP_ALLOW_INSECURE", "true")
    monkeypatch.setenv("ZULIP_CERT_BUNDLE", str(tmp_path / "planted-bundle.pem"))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "planted-bundle.pem"))
    return tmp_path


def _basic(email: str, key: str) -> str:
    return "Basic " + base64.b64encode(f"{email}:{key}".encode()).decode()


async def test_only_the_given_credentials_and_scorchs_settings_are_used():
    server = ZulipServer()
    with local_server(server) as url:
        async with open_client(credentials(url), timeout=5) as client:
            session = client.session
            assert session is not None
            assert session.trust_env is False
            assert session.cert is None
            assert session.proxies == {}
    # The constructor's own request already went out through Scorch's session.
    assert server.routes() == ["GET /api/v1/server_settings"]
    [sent] = server.sent
    assert sent.headers["authorization"] == _basic(EMAIL, API_KEY)
    assert sent.headers["user-agent"] == USER_AGENT


def certifi_first() -> str:
    """The first certificate of the bundle requests trusts by default: a
    real authority, which never signed the tests' server."""
    bundle = Path(requests.certs.where()).read_text()
    begin, end = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
    return bundle[bundle.index(begin) : bundle.index(end)] + end + "\n"


@pytest.mark.parametrize(
    ("system", "given", "trusted"),
    [
        (True, None, True),
        (False, None, False),
        (False, "test", True),
        # A CA file is the only trust: the system's is set aside.
        (True, "other", False),
    ],
    ids=["system", "untrusted", "ca-file", "ca-file-alone"],
)
async def test_the_server_is_verified_against_the_systems_trust_or_the_ca_file(
    monkeypatch, tmp_path: Path, system, given, trusted
):
    for name, pem in {"test": TEST_CA, "other": certifi_first()}.items():
        (tmp_path / f"{name}.pem").write_text(pem)
    # The system's trusted certificates, as OpenSSL finds them: the tests'
    # CA, or none at all. requests' own bundle holds it, so a session that
    # trusted that bundle would accept the server where it must not.
    empty = tmp_path / "empty"
    empty.mkdir()
    system_file = tmp_path / ("test.pem" if system else "none.pem")
    monkeypatch.setenv("SSL_CERT_FILE", str(system_file))
    monkeypatch.setenv("SSL_CERT_DIR", str(empty))
    monkeypatch.setattr(
        requests.adapters, "DEFAULT_CA_BUNDLE_PATH", str(tmp_path / "test.pem")
    )
    ca_file = None if given is None else tmp_path / f"{given}.pem"
    with local_server(ZulipServer(), tls=server_tls(tmp_path)) as url:
        opened = open_client(credentials(url, ca_file=ca_file), timeout=5)
        if trusted:
            async with opened as client:
                assert client.zulip_version == "13.3"
        else:
            with pytest.raises(ProviderError, match="request_failed"):
                async with opened:
                    pass


async def test_a_proxied_connection_trusts_what_a_direct_one_does(tmp_path: Path):
    (tmp_path / "test.pem").write_text(TEST_CA)
    with local_server(ZulipServer(), tls=server_tls(tmp_path)) as url:
        ca_file = tmp_path / "test.pem"
        async with open_client(credentials(url, ca_file=ca_file), timeout=5) as client:
            assert client.session is not None
            adapter = client.session.get_adapter(url)
    assert isinstance(adapter, requests.adapters.HTTPAdapter)
    proxied = adapter.proxy_manager_for("http://127.0.0.1:9")
    context = proxied.connection_pool_kw["ssl_context"]
    assert context is adapter.poolmanager.connection_pool_kw["ssl_context"]


async def test_no_cookie_is_kept_between_requests():
    server = ZulipServer(
        {
            "GET /api/v1/server_settings": json_answer(
                success(zulip_version="13.3", zulip_feature_level=517),
                **{"Set-Cookie": "proxy=planted; Path=/"},
            )
        }
    )
    with local_server(server) as url:
        async with open_client(credentials(url), timeout=5) as client:
            await read(client, "users/me", OwnUser)
    assert [sent.headers.get("cookie") for sent in server.sent] == [None, None]


async def test_the_sdks_logger_records_nothing(caplog):
    with local_server(ZulipServer()) as url:
        async with open_client(credentials(url), timeout=5):
            pass
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("zulip").warning("planted SDK warning")
    assert caplog.records == []


async def test_the_environment_proxy_is_chosen_for_the_server_only(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with local_server(ZulipServer()) as url:
        async with open_client(credentials(url), timeout=5) as client:
            assert client.session is not None
            assert client.session.proxies == {}
            monkeypatch.setenv("NO_PROXY", "")
            monkeypatch.setenv("no_proxy", "")
            client.session.close()
            client.session = None
            client.ensure_session()
            assert client.session is not None
            assert client.session.proxies == {"http": "http://127.0.0.1:9"}


async def test_a_redirect_is_refused_before_it_is_followed():
    server = ZulipServer(
        {
            "GET /api/v1/server_settings": Answer(
                status=302, headers={"Location": "http://127.0.0.1:9/elsewhere"}
            )
        }
    )
    with local_server(server) as url, pytest.raises(ProviderError) as caught:
        async with open_client(credentials(url), timeout=5):
            pass
    assert caught.value.code == "redirect_rejected"
    assert server.routes() == ["GET /api/v1/server_settings"]


@pytest.mark.parametrize(
    "answer",
    [
        Answer(status=200, body=b"not json"),
        Answer(status=200, body=b'{"result": "error", "code": "BAD_REQUEST"}'),
    ],
    ids=["not-zulip", "no-version"],
)
async def test_a_server_that_is_not_zulip_is_refused_privately(answer):
    server = ZulipServer({"GET /api/v1/server_settings": answer})
    with local_server(server) as url, pytest.raises(ProviderError) as caught:
        async with open_client(credentials(url), timeout=5):
            pass
    assert caught.value.code == "request_failed"
    assert_sanitized(caught.value, url)


async def test_an_unreachable_server_is_described_without_its_address():
    with local_server(ZulipServer()) as url:
        pass
    with pytest.raises(ProviderError) as caught:
        async with open_client(credentials(url), timeout=5):
            pass
    assert caught.value.code == "request_failed"
    assert "Could not reach the Zulip server" in str(caught.value)
    assert_sanitized(caught.value, url)


async def test_the_session_closes_even_when_the_caller_fails(monkeypatch):
    closed = []

    async def fail_inside(url: str) -> None:
        async with open_client(credentials(url), timeout=5) as client:
            assert client.session is not None
            close = client.session.close

            def recorded_close() -> None:
                closed.append(1)
                close()

            monkeypatch.setattr(client.session, "close", recorded_close)
            raise RuntimeError("caller")

    with (
        local_server(ZulipServer()) as url,
        pytest.raises(RuntimeError, match="caller"),
    ):
        await fail_inside(url)
    assert closed == [1]


@pytest.mark.parametrize("inside", ["finished", "failed"])
async def test_a_failure_to_close_the_session_is_reported_sanitized(
    monkeypatch, inside
):
    async def close_failing(url: str) -> None:
        async with open_client(credentials(url), timeout=5) as client:
            assert client.session is not None
            close = client.session.close

            def failing_close() -> None:
                close()
                raise RuntimeError(API_KEY + url)

            monkeypatch.setattr(client.session, "close", failing_close)
            if inside == "failed":
                raise RuntimeError("caller")

    with local_server(ZulipServer()) as url, pytest.raises(ProviderError) as caught:
        await close_failing(url)
    # Closing failed after whatever ran inside, which a run reports as such.
    assert caught.value.code == "request_failed"
    assert caught.value.__cause__ is None
    assert_sanitized(caught.value, url)


async def test_a_session_already_dropped_is_not_closed_again():
    with local_server(ZulipServer()) as url:
        async with open_client(credentials(url), timeout=5) as client:
            assert client.session is not None
            client.session.close()
            client.session = None


async def test_a_zulip_cert_naming_a_missing_file_stops_before_any_request(
    monkeypatch, planted_configuration
):
    # The SDK reads ZULIP_CERT whenever no client certificate is passed, and
    # none can be passed to mean none; a missing file stops its constructor.
    monkeypatch.setenv("ZULIP_CERT", str(planted_configuration / "missing.pem"))
    server = ZulipServer()
    with local_server(server) as url, pytest.raises(ProviderError) as caught:
        async with open_client(credentials(url), timeout=5):
            pass
    assert caught.value.code == "request_failed"
    assert_sanitized(caught.value, str(planted_configuration))
    assert server.sent == []


@pytest.mark.parametrize("timeout", [0, -2.5, float("nan"), float("inf"), False])
async def test_a_timeout_a_library_caller_got_wrong_is_refused_before_any_request(
    timeout,
):
    server = ZulipServer()
    with local_server(server) as url, pytest.raises(ValueError, match="Zulip timeout"):
        async with open_client(credentials(url), timeout=timeout):
            pytest.fail("A client was opened with an invalid timeout")
    assert server.sent == []
