"""A local Zulip server for the live suite, run with rootless podman.

Usage: uv run python -m integration.zulip.server up [--port PORT] [--state-dir DIR]
       uv run python -m integration.zulip.server status|down [--state-dir DIR]

``up`` runs Zulip's official images (docker-zulip) as one podman pod: the
server and the PostgreSQL, memcached, RabbitMQ, and Redis it needs, reaching
each other on the pod's loopback. It creates one organisation with three
users: its owner, ``me`` (whose history a cleanup removes), and ``other``
(who shares, replies, and reacts where ``me`` cannot see). The server answers
on https://zulip.localhost:PORT with a self-signed certificate. ``up`` writes
that certificate and each user's email, password, and API key to the state
directory, privately, for the live tests to read.

Nothing persists: the services' passwords are new for every ``up``, held only
as podman secrets, and ``down`` removes the pod, the secrets, and the state.
"""

import argparse
import json
import os
import secrets
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import yaml
from pydantic import Field, JsonValue

from integration.support import eventually
from scorch.cli.config import write_private_atomically, write_private_yaml
from scorch.models import ReadOnlyMap, Record, StringMap

POD = "scorch-zulip"
HOST = "zulip.localhost"
DEFAULT_PORT = 8443
STATE_FILENAME = "server.yaml"
CA_FILENAME = "ca.crt"
# Zulip's own configuration inside its image, run as its service user.
MANAGE = ("/home/zulip/deployments/current/manage.py",)
CERTIFICATE = "/etc/ssl/certs/zulip.combined-chain.crt"

# The images docker-zulip's compose.yaml names, pinned to what was tested.
IMAGES: StringMap = {
    "zulip": "ghcr.io/zulip/zulip-server:13.3-0@sha256:"
    "58e376cc7f599dc3ab466c02015616cf10e7b5e4756b8774d2d28916a70d6ad4",
    "database": "docker.io/zulip/zulip-postgresql:14@sha256:"
    "d3ced1ce2473034ca67b6a125c8f274adcfe1196f9359d745d856b4da4c25d2e",
    "rabbitmq": "docker.io/library/rabbitmq:4.2@sha256:"
    "0b7d3c89232873db9efac8827086e3a886be3a44e5fd44ad6576988458e1925f",
    "redis": "docker.io/library/redis:alpine@sha256:"
    "87c61606a75b9881ae72965b6c1e3a6d676294877cad108035812c34b06b7434",
    "memcached": "docker.io/library/memcached:alpine@sha256:"
    "4c944bcaa0bb9b3462be90c840be51e2beba0c92a3626b251d2a1c263540f3a2",
}
SECRETS = (
    "postgres_password",
    "memcached_password",
    "rabbitmq_password",
    "redis_password",
    "secret_key",
    "email_password",
)
OWNER = "owner"
USERS = (OWNER, "me", "other")
ORGANISATION = "Scorch Test"
# Waits for a server that is still starting; a first start takes minutes.
READY_TIMEOUT = 600.0


class ServerError(RuntimeError):
    """A step failed; the message names it and holds no password."""


class Completed(Record):
    """A finished command: its exit status and standard output."""

    returncode: int
    stdout: str


class Run(Protocol):
    """Runs a podman command to completion, feeding ``input`` on stdin."""

    def __call__(
        self, args: Sequence[str], *, input: str | None = None
    ) -> Completed: ...


class Answer(Record):
    """An HTTP answer, or ``status`` None when nothing answered."""

    status: int | None
    body: JsonValue = None


class Fetch(Protocol):
    """Sends one HTTPS request, verified against ``ca_file``."""

    def __call__(
        self, url: str, *, ca_file: Path, form: StringMap | None = None
    ) -> Answer: ...


class Container(Record):
    """One service of the pod."""

    name: str
    secrets: tuple[str, ...]
    environment: StringMap
    command: tuple[str, ...] = ()
    options: tuple[str, ...] = ()


class User(Record):
    """A seeded user, as the live tests sign in."""

    email: str
    password: str
    api_key: str


class State(Record):
    """What ``up`` leaves for the live tests."""

    url: str
    # Read back from YAML, where a path is a string.
    ca_file: Path = Field(strict=False)
    users: ReadOnlyMap[str, User]


def podman(args: Sequence[str], *, input: str | None = None) -> Completed:
    """Run podman; its standard error passes through to the terminal."""
    done = subprocess.run(
        ["podman", *args], input=input, stdout=subprocess.PIPE, text=True, check=False
    )
    return Completed(returncode=done.returncode, stdout=done.stdout)


def fetch(url: str, *, ca_file: Path, form: StringMap | None = None) -> Answer:
    """GET, or POST ``form``; an HTTP error is an answer, a refused connection none."""
    data = None if form is None else urllib.parse.urlencode(form).encode()
    context = ssl.create_default_context(cafile=ca_file)
    try:
        # Only the https:// addresses this module builds.
        with urllib.request.urlopen(url, data=data, context=context) as response:  # noqa: S310
            return Answer(status=response.status, body=_json(response.read()))
    except urllib.error.HTTPError as error:
        with error:
            return Answer(status=error.code, body=_json(error.read()))
    except urllib.error.URLError, ConnectionError:
        return Answer(status=None)


def _json(raw: bytes) -> JsonValue:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _checked(run: Run, args: Sequence[str], *, input: str | None = None) -> str:
    done = run(args, input=input)
    if done.returncode != 0:
        raise ServerError(
            f"podman {args[0]} failed with exit status {done.returncode}."
        )
    return done.stdout


def _containers(port: int) -> tuple[Container, ...]:
    """The services, as docker-zulip's compose.yaml defines them."""
    target = "/run/secrets/zulip__"
    return (
        Container(
            name="database",
            secrets=("postgres_password",),
            environment={
                "POSTGRES_DB": "zulip",
                "POSTGRES_USER": "zulip",
                "POSTGRES_PASSWORD_FILE": f"{target}postgres_password",
            },
        ),
        Container(
            name="memcached",
            secrets=("memcached_password",),
            environment={
                "SASL_CONF_PATH": "/home/memcache/memcached.conf",
                "MEMCACHED_SASL_PWDB": "/home/memcache/memcached-sasl-db",
                "MEMCACHED_PASSWORD_FILE": f"{target}memcached_password",
            },
            command=(
                "sh",
                "-euc",
                (
                    'echo "mech_list: plain" > "$SASL_CONF_PATH"\n'
                    'echo "zulip@$HOSTNAME:$(cat "$MEMCACHED_PASSWORD_FILE")" '
                    '> "$MEMCACHED_SASL_PWDB"\n'
                    'echo "zulip@localhost:$(cat "$MEMCACHED_PASSWORD_FILE")" '
                    '>> "$MEMCACHED_SASL_PWDB"\n'
                    "exec memcached -S"
                ),
            ),
        ),
        Container(
            name="rabbitmq",
            secrets=("rabbitmq_password",),
            environment={
                "RABBITMQ_DEFAULT_USER": "zulip",
                "RABBITMQ_PASSWORD_FILE": f"{target}rabbitmq_password",
            },
            # RabbitMQ reads $(NAME) in its configuration file as a variable,
            # so the file gets those characters literally.
            command=(
                "sh",
                "-euc",
                (
                    'export RABBITMQ_DEFAULT_PASS="$(cat "$RABBITMQ_PASSWORD_FILE")"\n'
                    "echo 'default_user = $(RABBITMQ_DEFAULT_USER)' "
                    ">> /etc/rabbitmq/rabbitmq.conf\n"
                    "echo 'default_pass = $(RABBITMQ_DEFAULT_PASS)' "
                    ">> /etc/rabbitmq/rabbitmq.conf\n"
                    "exec docker-entrypoint.sh rabbitmq-server"
                ),
            ),
        ),
        Container(
            name="redis",
            secrets=("redis_password",),
            environment={"REDIS_PASSWORD_FILE": f"{target}redis_password"},
            command=(
                "sh",
                "-euc",
                (
                    "/usr/local/bin/docker-entrypoint.sh --requirepass "
                    '"$(cat "$REDIS_PASSWORD_FILE")"'
                ),
            ),
        ),
        Container(
            name="zulip",
            secrets=SECRETS,
            environment={
                # The pod shares one network, so every service is on loopback.
                "SETTING_REMOTE_POSTGRES_HOST": "127.0.0.1",
                "SETTING_MEMCACHED_LOCATION": "127.0.0.1:11211",
                "SETTING_RABBITMQ_HOST": "127.0.0.1",
                "SETTING_REDIS_HOST": "127.0.0.1",
                # Zulip refuses a host without a domain part, such as localhost.
                "SETTING_EXTERNAL_HOST": f"{HOST}:{port}",
                "SETTING_ZULIP_ADMINISTRATOR": f"{OWNER}@example.test",
                "CERTIFICATES": "self-signed",
            },
            # Zulip asks for about a million open files; a rootless container
            # can have at most the host's limit.
            options=("--ulimit", "host"),
        ),
    )


def _secret(name: str) -> str:
    return f"{POD}-{name}"


def _start(run: Run, port: int) -> None:
    for name in SECRETS:
        # The value goes on standard input, never on a command line.
        _checked(
            run,
            ["secret", "create", "--replace", _secret(name), "-"],
            input=secrets.token_urlsafe(32),
        )
    _checked(run, ["pod", "create", "--name", POD, "-p", f"127.0.0.1:{port}:443"])
    for container in _containers(port):
        mounts = [
            f"--secret={_secret(name)},type=mount,target=zulip__{name}"
            for name in container.secrets
        ]
        variables = [
            f"--env={key}={value}" for key, value in container.environment.items()
        ]
        _checked(
            run,
            [
                "run",
                "--detach",
                "--pod",
                POD,
                "--name",
                f"{POD}-{container.name}",
                *mounts,
                *variables,
                *container.options,
                IMAGES[container.name],
                *container.command,
            ],
        )


def _manage(run: Run, args: Sequence[str], *, input: str | None = None) -> str:
    return _checked(
        run,
        ["exec", "--interactive", "--user", "zulip", f"{POD}-zulip", *MANAGE, *args],
        input=input,
    )


def _certificate(run: Run, ca_file: Path) -> None:
    """Copy the server's certificate out once it has made one."""
    # A quiet test while the server has not made it yet.
    command = [
        "exec",
        f"{POD}-zulip",
        "sh",
        "-c",
        f"test -f {CERTIFICATE} && cat {CERTIFICATE}",
    ]
    done = eventually(
        lambda: run(command), lambda done: done.returncode == 0, timeout=READY_TIMEOUT
    )
    if done.returncode != 0:
        raise ServerError("The server made no certificate; see 'podman logs'.")
    ca_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_atomically(ca_file, done.stdout, prefix=".scorch-")


def _ready(fetch: Fetch, *, url: str, ca_file: Path) -> None:
    """Wait until the application answers; before any organisation, with 404."""
    answer = eventually(
        lambda: fetch(f"{url}/", ca_file=ca_file),
        lambda answer: answer.status in {200, 302, 404},
        timeout=READY_TIMEOUT,
    )
    if answer.status not in {200, 302, 404}:
        raise ServerError(f"The server did not answer at {url}; see 'podman logs'.")


def _seed(run: Run, fetch: Fetch, *, url: str, ca_file: Path) -> dict[str, User]:
    """Create the organisation and its users, and sign each one in."""
    passwords = {name: secrets.token_urlsafe(24) for name in USERS}
    emails = {name: f"{name}@example.test" for name in USERS}
    # Passwords are read from standard input, never from a command line.
    _manage(
        run,
        [
            "create_realm",
            "--password-file=/dev/stdin",
            ORGANISATION,
            emails[OWNER],
            "Test Owner",
        ],
        input=passwords[OWNER],
    )
    for name in USERS[1:]:
        _manage(
            run,
            [
                "create_user",
                "--realm=",
                "--password-file=/dev/stdin",
                emails[name],
                f"Test {name.capitalize()}",
            ],
            input=passwords[name],
        )
    users: dict[str, User] = {}
    for name in USERS:
        answer = fetch(
            f"{url}/api/v1/fetch_api_key",
            ca_file=ca_file,
            form={"username": emails[name], "password": passwords[name]},
        )
        key = answer.body.get("api_key") if isinstance(answer.body, dict) else None
        if answer.status != 200 or not isinstance(key, str):
            raise ServerError(f"Signing in {name} failed with status {answer.status}.")
        users[name] = User(email=emails[name], password=passwords[name], api_key=key)
    return users


def up(run: Run, fetch: Fetch, *, port: int, state_dir: Path) -> State:
    """Start and seed the server, then write its state; refuse a running one."""
    if run(["pod", "exists", POD]).returncode == 0:
        raise ServerError(f"The pod {POD} already exists; run 'down' first.")
    url = f"https://{HOST}:{port}"
    ca_file = state_dir / CA_FILENAME
    _start(run, port)
    _certificate(run, ca_file)
    _ready(fetch, url=url, ca_file=ca_file)
    state = State(
        url=url, ca_file=ca_file, users=_seed(run, fetch, url=url, ca_file=ca_file)
    )
    write_private_yaml(
        state_dir / STATE_FILENAME, state.model_dump(mode="json"), label="server state"
    )
    return state


def down(run: Run, *, state_dir: Path) -> None:
    """Remove the pod, its secrets, and the state; what is already gone is fine."""
    run(["pod", "rm", "--force", "--ignore", POD])
    for name in SECRETS:
        if run(["secret", "exists", _secret(name)]).returncode == 0:
            _checked(run, ["secret", "rm", _secret(name)])
    for filename in (STATE_FILENAME, CA_FILENAME):
        (state_dir / filename).unlink(missing_ok=True)


def status(run: Run, fetch: Fetch, *, state_dir: Path) -> str:
    """One line: whether the pod exists and, from the state, whether it answers."""
    if run(["pod", "exists", POD]).returncode != 0:
        return "stopped"
    state_file = state_dir / STATE_FILENAME
    if not state_file.exists():
        return "running, not seeded (no state file)"
    state = State.model_validate(yaml.safe_load(state_file.read_text(encoding="utf-8")))
    answer = fetch(f"{state.url}/", ca_file=state.ca_file)
    return f"running at {state.url}, answering {answer.status}"


def default_state_dir() -> Path:
    """``scorch-zulip-server`` in the XDG state directory."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "scorch-zulip-server"


def main(
    argv: Sequence[str] | None = None, *, run: Run = podman, fetch: Fetch = fetch
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("up", "down", "status"))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--state-dir", type=Path, default=None)
    options = parser.parse_args(argv)
    state_dir = options.state_dir or default_state_dir()
    try:
        if options.action == "up":
            state = up(run, fetch, port=options.port, state_dir=state_dir)
            print(f"Zulip is up at {state.url}; state in {state_dir}.")
        elif options.action == "down":
            down(run, state_dir=state_dir)
            print("Zulip is down.")
        else:
            print(status(run, fetch, state_dir=state_dir))
    except ServerError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
