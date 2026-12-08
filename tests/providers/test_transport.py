"""The environment proxy every provider's transport uses, and NO_PROXY."""

import pytest

from scorch.providers.transport import environment_proxy

PROXY = "http://127.0.0.1:9080"


@pytest.fixture
def proxied(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(variable, PROXY)
    for variable in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(variable, raising=False)
    return monkeypatch


@pytest.mark.parametrize(
    ("origin_url", "exclusion", "expected_route"),
    [
        ("https://api.origin.invalid", "api.origin.invalid:443", "origin"),
        ("https://api.origin.invalid:443", "api.origin.invalid:443", "origin"),
        ("http://api.origin.invalid:8080", "api.origin.invalid:8080", "origin"),
        ("http://api.origin.invalid:8080", "api.origin.invalid:8081", "proxy"),
        ("https://api.origin.invalid", "api.origin.invalid:444", "proxy"),
        ("https://api.origin.invalid", "other.invalid:443", "proxy"),
        ("https://api.origin.invalid", "api.origin.invalid", "origin"),
        ("https://api.origin.invalid", "origin.invalid", "origin"),
        ("https://api.origin.invalid", ".origin.invalid", "origin"),
        ("https://api.origin.invalid", "origin.invalid:443", "origin"),
        ("http://notorigin.invalid:8080", "origin.invalid", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::1:8080", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::2", "proxy"),
        ("http://[2001:db8::1]:8080", "2001:db8::1", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]:8080", "origin"),
        ("http://[2001:db8::1]:8080", "[2001:db8::1]:8081", "proxy"),
        ("https://[2001:db8::1]", "[2001:db8::1]:443", "origin"),
    ],
)
def test_no_proxy_matches_effective_port_and_host_suffix(
    *, proxied, origin_url: str, exclusion: str, expected_route: str
):
    proxied.setenv("NO_PROXY", exclusion)
    proxied.setenv("no_proxy", exclusion)
    expected = None if expected_route == "origin" else PROXY
    assert environment_proxy(origin_url + "/api/endpoint") == expected


def test_the_proxy_follows_the_scheme(proxied):
    proxied.setenv("HTTPS_PROXY", "http://127.0.0.1:9081")
    proxied.setenv("https_proxy", "http://127.0.0.1:9081")
    assert environment_proxy("http://origin.invalid/") == PROXY
    assert environment_proxy("https://origin.invalid/") == "http://127.0.0.1:9081"


def test_no_proxy_or_no_host_means_none(monkeypatch):
    for variable in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(variable, raising=False)
    assert environment_proxy("https://origin.invalid/") is None
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("https_proxy", PROXY)
    assert environment_proxy("file:///etc/hosts") is None
