"""Regression checks for the suite's shared isolation guarantees."""

import socket
from pathlib import Path

import pytest
from pytest_socket import SocketConnectBlockedError

from tests.support.builtins import builtin_names, provider_modules
from tests.support.imports import imports_in, reaching
from tests.support.process import run_python


@pytest.mark.parametrize(
    ("family", "address"),
    [
        (socket.AF_INET, ("192.0.2.1", 443)),
        (socket.AF_INET6, ("2001:db8::1", 443)),
    ],
)
def test_external_connections_are_blocked_by_default(family, address):
    with socket.socket(family, socket.SOCK_STREAM) as connection:
        connection.settimeout(0.1)
        with (
            pytest.warns(
                UserWarning, match="A test tried to use socket.socket.connect"
            ),
            pytest.raises(SocketConnectBlockedError),
        ):
            connection.connect(address)


def test_loopback_connections_remain_available_for_transport_tests():
    with socket.socket() as listener, socket.socket() as client:
        listener.settimeout(1)
        client.settimeout(1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client.connect(listener.getsockname())
        accepted, _ = listener.accept()
        with accepted:
            assert accepted.getpeername()[0] == "127.0.0.1"


def test_unix_socket_pairs_remain_available_for_asyncio():
    first, second = socket.socketpair()
    with first, second:
        assert first.family == second.family == socket.AF_UNIX


def test_test_modules_do_not_import_other_test_modules():
    root = Path(__file__).parent
    offenders = [
        str(entry)
        for entry in imports_in(root, base=root.parent)
        if any(part.startswith("test_") for part in entry.module.split("."))
    ]
    assert not offenders, f"Move shared test code into support modules: {offenders}"


def test_shared_suites_reach_providers_only_through_the_registry():
    # The engine, application, and CLI suites and the shared support register
    # the neutral fake; a built-in provider's own modules, SDK, and test
    # support stay in its suite and its own support module.
    root = Path(__file__).parent
    supports = [f"tests.support.{name}" for name in builtin_names()]
    forbidden = (*provider_modules(), *supports)
    shared = [
        entry
        for suite in ("application", "cleanup", "cli", "support")
        for entry in imports_in(root / suite, base=root.parent)
        if entry.path.stem not in builtin_names()
    ]
    assert reaching(shared, forbidden) == []


def test_snapshots_are_never_rewritten_in_ci():
    result = run_python(
        "-m",
        "pytest",
        "--snapshot-update",
        "--collect-only",
        "-p",
        "no:cacheprovider",
        __file__,
        environment={"CI": "true"},
        timeout=60,
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--snapshot-update" in result.stderr
