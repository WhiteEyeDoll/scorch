"""The local Zulip server's command: what it asks podman to run, the passwords
it never puts on a command line, the private state it leaves, and its waits.

Podman and the server are fakes; ``fetch`` and ``podman`` themselves run
against a loopback HTTP server and a stand-in ``podman`` executable.
"""

import json
import stat
import threading
from collections.abc import Callable, Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from integration import support
from integration.zulip import server
from scorch.models import StringMap

# A self-signed certificate, valid until 2126, with no key anywhere: enough
# for a context to load, and only ``fetch`` builds one.
CERTIFICATE = """\
-----BEGIN CERTIFICATE-----
MIIBYjCCAQigAwIBAgIUF5HZt8E1NaPOIKK31y9ghxHqRYUwCgYIKoZIzj0EAwIw
FjEUMBIGA1UEAwwLc2NvcmNoIHRlc3QwIBcNMjYxMjA2MDQwNDQyWhgPMjEyNjEx
MTIwNDA0NDJaMBYxFDASBgNVBAMMC3Njb3JjaCB0ZXN0MFkwEwYHKoZIzj0CAQYI
KoZIzj0DAQcDQgAE93nv+F7SrBXcWMkgD5V7z3SQyh5FBsJtN/BiyPPckuybixNq
0S3ttxHTYRyYObneREsnkMdU0CLrse4NtWyKmqMyMDAwHQYDVR0OBBYEFJO6oiTY
YuMv/ILgn3Dm8XByIT3eMA8GA1UdEwEB/wQFMAMBAf8wCgYIKoZIzj0EAwIDSAAw
RQIhAKcMwqpgfcjNv4tThuZQo4aSw8ODs1l4GfxwQMEOjJ5cAiBvtVW83Po4jIyx
LV1B5mgO1r/fsxvOXQrqBvMqHhw/ew==
-----END CERTIFICATE-----
"""


class Podman:
    """Records every podman command and its standard input, and answers them.

    ``failing`` names the first argument of commands that fail; the pod exists
    only when ``running``, and the certificate appears after ``certificate_after``
    reads.
    """

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.inputs: list[str] = []
        self.running = False
        self.failing: set[str] = set()
        self.secrets: set[str] = set()
        self.certificate_after = 0

    def __call__(
        self, args: Sequence[str], *, input: str | None = None
    ) -> server.Completed:
        args = list(args)
        self.commands.append(args)
        if input is not None:
            self.inputs.append(input)
        return server.Completed(returncode=self._status(args), stdout=self._out(args))

    def _status(self, args: list[str]) -> int:
        if args[0] in self.failing:
            return 125
        if args[:2] == ["pod", "exists"]:
            return 0 if self.running else 1
        if args[:2] == ["secret", "exists"]:
            return 0 if args[2] in self.secrets else 1
        if args[:2] == ["secret", "create"]:
            self.secrets.add(args[3])
        if args[:2] == ["pod", "create"]:
            self.running = True
        if args[-1].startswith("test -f"):
            self.certificate_after -= 1
            return 0 if self.certificate_after < 0 else 1
        return 0

    def _out(self, args: list[str]) -> str:
        return CERTIFICATE if args[-1].startswith("test -f") else ""


class Server:
    """Answers ``fetch`` like Zulip: 404 at the root before it has an
    organisation, and an API key for each user's password."""

    def __init__(self) -> None:
        self.answers: list[server.Answer] = [server.Answer(status=404)]
        self.requests: list[tuple[str, StringMap | None]] = []
        self.sign_in = 200

    def __call__(
        self, url: str, *, ca_file: Path, form: StringMap | None = None
    ) -> server.Answer:
        assert ca_file.read_text() == CERTIFICATE
        self.requests.append((url, form))
        if url.endswith("/fetch_api_key"):
            assert form is not None
            return server.Answer(
                status=self.sign_in,
                body={"api_key": f"key-{form['username']}"}
                if self.sign_in == 200
                else {"result": "error"},
            )
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Clock:
    """Stands in for ``time`` in ``integration.support``: sleeping advances it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps = 0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds


@pytest.fixture
def podman() -> Podman:
    return Podman()


@pytest.fixture
def zulip() -> Server:
    return Server()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(support, "time", clock)
    return clock


def _main(podman: Podman, zulip: Server, *argv: str) -> int:
    return server.main(argv, run=podman, fetch=zulip)


def _runs(podman: Podman) -> list[list[str]]:
    return [command for command in podman.commands if command[0] == "run"]


def test_up_starts_every_service_from_pinned_images(
    podman: Podman, zulip: Server, clock: Clock, tmp_path: Path
):
    assert (
        _main(podman, zulip, "up", "--port", "9443", "--state-dir", str(tmp_path)) == 0
    )
    runs = _runs(podman)
    names = [command[command.index("--name") + 1] for command in runs]
    assert names == [
        f"{server.POD}-{name}"
        for name in ("database", "memcached", "rabbitmq", "redis", "zulip")
    ]
    for command in runs:
        assert any("@sha256:" in argument for argument in command)
        assert command[command.index("--pod") + 1] == server.POD
    assert ["pod", "create", "--name", server.POD, "-p", "127.0.0.1:9443:443"] in (
        podman.commands
    )
    zulip_run = runs[-1]
    assert "--env=SETTING_EXTERNAL_HOST=zulip.localhost:9443" in zulip_run
    mounts = [argument for argument in zulip_run if argument.startswith("--secret=")]
    assert len(mounts) == len(server.SECRETS)


def test_up_keeps_every_password_off_the_command_line(
    podman: Podman, zulip: Server, clock: Clock, tmp_path: Path
):
    assert _main(podman, zulip, "up", "--state-dir", str(tmp_path)) == 0
    state = yaml.safe_load((tmp_path / server.STATE_FILENAME).read_text())
    passwords = {user["password"] for user in state["users"].values()}
    # Six service secrets and three user passwords, each on standard input.
    assert len(podman.inputs) == len(server.SECRETS) + len(server.USERS)
    assert passwords <= set(podman.inputs)
    arguments = " ".join(" ".join(command) for command in podman.commands)
    assert not any(value in arguments for value in podman.inputs)
    assert len(set(podman.inputs)) == len(podman.inputs)


def test_up_writes_the_certificate_and_the_users_privately(
    podman: Podman, zulip: Server, clock: Clock, tmp_path: Path
):
    state_dir = tmp_path / "state"
    podman.certificate_after = 2
    zulip.answers = [
        server.Answer(status=None),
        server.Answer(status=502),
        server.Answer(status=404),
    ]
    assert _main(podman, zulip, "up", "--state-dir", str(state_dir)) == 0
    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700
    for name in (server.STATE_FILENAME, server.CA_FILENAME):
        assert stat.S_IMODE((state_dir / name).stat().st_mode) == 0o600
    assert (state_dir / server.CA_FILENAME).read_text() == CERTIFICATE
    state = server.State.model_validate(
        yaml.safe_load((state_dir / server.STATE_FILENAME).read_text())
    )
    assert state.url == "https://zulip.localhost:8443"
    assert state.ca_file == state_dir / server.CA_FILENAME
    assert set(state.users) == set(server.USERS)
    assert state.users["me"].api_key == "key-me@example.test"
    # It waited for the certificate, then for the application.
    assert clock.sleeps == 4


def test_up_refuses_a_pod_that_already_exists(
    podman: Podman, zulip: Server, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    podman.running = True
    assert _main(podman, zulip, "up", "--state-dir", str(tmp_path)) == 1
    assert podman.commands == [["pod", "exists", server.POD]]
    assert "run 'down' first" in capsys.readouterr().err


@pytest.mark.parametrize(
    "stall",
    [
        pytest.param(
            lambda podman, zulip: setattr(podman, "certificate_after", 10**6),
            id="no certificate",
        ),
        pytest.param(
            lambda podman, zulip: setattr(
                zulip, "answers", [server.Answer(status=502)]
            ),
            id="no answer",
        ),
    ],
)
def test_up_gives_up_on_a_server_that_never_starts(
    *,
    podman: Podman,
    zulip: Server,
    clock: Clock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    stall: Callable[[Podman, Server], None],
):
    stall(podman, zulip)
    assert _main(podman, zulip, "up", "--state-dir", str(tmp_path)) == 1
    assert "see 'podman logs'" in capsys.readouterr().err
    assert clock.now >= server.READY_TIMEOUT
    assert not (tmp_path / server.STATE_FILENAME).exists()


def test_a_failed_step_is_named_without_what_it_was_given(
    podman: Podman, zulip: Server, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    podman.failing = {"secret"}
    assert _main(podman, zulip, "up", "--state-dir", str(tmp_path)) == 1
    error = capsys.readouterr().err
    assert "podman secret failed with exit status 125" in error
    assert podman.inputs[0] not in error


def test_up_stops_when_a_user_cannot_sign_in(
    podman: Podman,
    zulip: Server,
    clock: Clock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    zulip.sign_in = 401
    assert _main(podman, zulip, "up", "--state-dir", str(tmp_path)) == 1
    assert "Signing in owner failed with status 401" in capsys.readouterr().err
    assert not (tmp_path / server.STATE_FILENAME).exists()


def test_down_removes_the_pod_the_secrets_and_the_state(
    podman: Podman, zulip: Server, tmp_path: Path
):
    podman.secrets = {server._secret("secret_key")}
    for name in (server.STATE_FILENAME, server.CA_FILENAME):
        (tmp_path / name).write_text("x")
    assert _main(podman, zulip, "down", "--state-dir", str(tmp_path)) == 0
    assert ["pod", "rm", "--force", "--ignore", server.POD] in podman.commands
    removed = [
        command[2] for command in podman.commands if command[:2] == ["secret", "rm"]
    ]
    assert removed == [server._secret("secret_key")]
    assert list(tmp_path.iterdir()) == []
    # Again, with nothing left: still fine.
    assert _main(podman, zulip, "down", "--state-dir", str(tmp_path)) == 0


def test_status_says_whether_the_server_runs_and_answers(
    podman: Podman,
    zulip: Server,
    clock: Clock,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    def status() -> str:
        assert _main(podman, zulip, "status", "--state-dir", str(tmp_path)) == 0
        return capsys.readouterr().out.strip()

    assert status() == "stopped"
    podman.running = True
    assert status() == "running, not seeded (no state file)"
    podman.running = False
    _main(podman, zulip, "up", "--state-dir", str(tmp_path))
    capsys.readouterr()
    assert status() == "running at https://zulip.localhost:8443, answering 404"


def test_the_state_directory_follows_xdg(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert server.default_state_dir() == tmp_path / "scorch-zulip-server"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert server.default_state_dir() == tmp_path / ".local/state/scorch-zulip-server"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<html>not json</html>" if self.path == "/page" else b'{"ok": true}'
        self.send_response(404 if self.path == "/missing" else 200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.send_response(200)
        self.end_headers()
        self.wfile.write(
            json.dumps({"form": self.rfile.read(length).decode()}).encode()
        )

    def log_message(self, format: str, *args: object) -> None:
        del format, args


@pytest.fixture
def local_server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def test_fetch_answers_json_errors_and_silence(local_server: str, tmp_path: Path):
    ca_file = tmp_path / "ca.crt"
    ca_file.write_text(CERTIFICATE)
    assert server.fetch(f"{local_server}/", ca_file=ca_file) == server.Answer(
        status=200, body={"ok": True}
    )
    assert server.fetch(f"{local_server}/missing", ca_file=ca_file).status == 404
    assert server.fetch(f"{local_server}/page", ca_file=ca_file).body is None
    posted = server.fetch(f"{local_server}/", ca_file=ca_file, form={"a": "b c"})
    assert posted.body == {"form": "a=b+c"}
    closed = local_server.rsplit(":", 1)[0] + ":1"
    assert server.fetch(closed, ca_file=ca_file) == server.Answer(status=None)


def test_podman_runs_the_command_with_its_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    stand_in = tmp_path / "podman"
    stand_in.write_text('#!/bin/sh\necho "$@"; cat; exit 3\n')
    stand_in.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    done = server.podman(["pod", "exists"], input="secret-value")
    assert done == server.Completed(returncode=3, stdout="pod exists\nsecret-value")
