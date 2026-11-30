"""Every known command path, in both output modes, keeps the CLI's shared contract.

Each case runs against a fresh configuration directory in a named state. The
provider is the shared fake, whose factory and sign-in hooks fail like an
unreachable network, so no case can leave the machine even past the socket
guard. The checks are the ones every command shares: no traceback and no
unexpected error, no credential in the output, one JSON document and an empty
stderr in JSON mode, the exit status of the error code, and no file written by
a command that should not write.
"""

import hashlib
from collections.abc import Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Never

import pytest

from scorch.cli.codes import EXIT_STATUS
from scorch.cli.config import LOCK_FILENAME
from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.sign_in import BrowserAuth, CredentialField, Grant
from tests.support.cli_harness import ConfigDirCli, assert_hidden, json_output
from tests.support.fake import FAKE, register_fake
from tests.support.secrets import COOKIE, CREDENTIALS, TOKEN

# A sign-in that was saved with a session's token and cookie.
SESSION_TOKEN = "matrix-session-token"
SECRETS = (*CREDENTIALS, SESSION_TOKEN)

CONFIG = """version: 1
timeout: 5
providers:
  fake:
    workspaces:
      work:
        include: ["general"]
        exclude: ["protected"]
"""
TWO = (
    CONFIG
    + """      personal:
        include: ["random"]
        exclude: []
"""
)
SIGNED = f"""version: 1
workspaces:
  fake:
    work:
      store: file
      sign_in: {{method: manual, credentials: {{token: {TOKEN}}}}}
"""
SESSION = f"""version: 1
workspaces:
  fake:
    work:
      store: file
      sign_in:
        method: manual
        credentials: {{token: {SESSION_TOKEN}, cookie: {COOKIE}}}
"""
KEYCHAIN = """version: 1
workspaces:
  fake:
    work:
      store: keychain
      locator: credential/0123456789abcdef0123456789abcdef
"""
STALE = """version: 1
workspaces:
  fake:
    work:
      workspace_id: T1
      exclude: {removed: C9}
"""
STATES: dict[str, dict[str, str] | None] = {
    "none": None,
    "configured": {"config.yaml": CONFIG},
    "signed": {"config.yaml": CONFIG, "credentials.yaml": SIGNED},
    "session": {"config.yaml": CONFIG, "credentials.yaml": SESSION},
    "two": {"config.yaml": TWO, "credentials.yaml": SIGNED},
    "stale": {"config.yaml": CONFIG, "credentials.yaml": SIGNED, "pins.yaml": STALE},
    "keychain": {"config.yaml": CONFIG, "credentials.yaml": KEYCHAIN},
}


class Case(Record):
    state: str
    args: tuple[str, ...]
    # The command is meant to save files.
    writes: bool = False

    def __str__(self) -> str:
        return f"{self.state}:{' '.join(self.args) or '(none)'}"


WS = ("--workspace", "work")


def _cases() -> list[Case]:
    cases: list[Case] = []
    for command in ("messages", "files", "reactions"):
        change = "--remove" if command == "reactions" else "--delete"
        cases += [
            Case(state="signed", args=(*WS, command)),
            Case(state="signed", args=(*WS, command, "--no-confirm")),
            Case(state="signed", args=(*WS, command, change)),
            Case(
                state="signed",
                args=(*WS, command, "--before", "2024-01-01", "--after", "2024-01-01"),
            ),
            Case(state="signed", args=(*WS, command, "--before", "not-a-date")),
            Case(state="signed", args=(*WS, command, "--older-than", "soon")),
            Case(
                state="signed",
                args=(*WS, command, "--older-than", "30d", "--before", "2024-01-01"),
            ),
            Case(state="signed", args=(*WS, command, "--include", "")),
            Case(state="signed", args=(*WS, command, "--exclude", " ")),
            Case(state="configured", args=(*WS, command)),
            Case(state="stale", args=(*WS, command)),
            Case(state="keychain", args=(*WS, command)),
            Case(state="none", args=(*WS, command)),
            Case(state="two", args=(command,)),
            Case(state="signed", args=("--workspace", "missing", command)),
            Case(state="signed", args=("--provider", "matrix", command)),
            Case(state="session", args=(*WS, command)),
            Case(state="none", args=(command, "--workspace", "work")),
        ]
    cases += [
        Case(state="signed", args=(*WS, "messages", "--delete", "--redact")),
        Case(state="signed", args=(*WS, "messages", "--redact-on-failure")),
        Case(state="signed", args=(*WS, "messages", "--redact", "--redact-on-failure")),
        Case(state="signed", args=(*WS, "messages", "--max-messages", "0")),
        Case(state="signed", args=(*WS, "files", "--orphaned", "--include", "general")),
        Case(state="signed", args=(*WS, "files", "--orphaned", "--exclude", "x")),
        Case(state="signed", args=(*WS, "reactions", "--scan")),
        Case(
            state="none",
            args=(
                "--provider",
                FAKE,
                *WS,
                "config",
                "--non-interactive",
                "--include",
                "general",
            ),
            writes=True,
        ),
        Case(
            state="none",
            args=(*WS, "config", "--non-interactive", "--include", "general"),
        ),
        Case(
            state="none",
            args=("--provider", FAKE, *WS, "config", "--non-interactive"),
        ),
        # Nothing to change: config.yaml is left as it is.
        Case(state="configured", args=(*WS, "config", "--non-interactive")),
        Case(
            state="configured",
            args=(*WS, "config", "--non-interactive", "--timeout", "0"),
        ),
        Case(
            state="configured",
            args=(*WS, "config", "--non-interactive", "--timeout", "abc"),
        ),
        Case(
            state="configured",
            args=(
                *WS,
                "config",
                "--non-interactive",
                "--clear-exclude",
                "--exclude",
                "x",
            ),
            writes=True,
        ),
        Case(
            state="configured",
            args=(*WS, "config", "--non-interactive", "--exclude", " "),
        ),
        Case(
            state="configured",
            args=(
                *WS,
                "config",
                "--non-interactive",
                "--credential-store",
                "keychain",
            ),
        ),
        Case(
            state="signed",
            args=(*WS, "config", "--non-interactive", "--credential-store", "file"),
            writes=True,
        ),
        Case(
            state="keychain",
            args=(*WS, "config", "--non-interactive", "--credential-store", "file"),
            writes=True,
        ),
        Case(state="two", args=("config", "--list")),
        Case(state="keychain", args=("config", "--list")),
        Case(state="none", args=("config", "--list")),
        Case(state="two", args=("config", "--list", "--show")),
        Case(state="two", args=("config", "--list", "--include", "general")),
        Case(state="none", args=(*WS, "auth")),
        Case(state="configured", args=(*WS, "auth")),
        Case(state="configured", args=(*WS, "auth", "--check")),
        Case(state="signed", args=(*WS, "auth", "--check")),
        Case(state="signed", args=(*WS, "auth", "--check", "--manual")),
        Case(state="signed", args=(*WS, "auth", "--check", "--reset")),
        Case(state="signed", args=(*WS, "auth", "--token", TOKEN)),
        Case(state="configured", args=(*WS, "pin")),
        Case(state="signed", args=(*WS, "pin")),
        Case(state="stale", args=(*WS, "pin")),
        Case(state="none", args=(*WS, "pin")),
        Case(state="none", args=("--frobnicate",)),
        Case(state="none", args=("nonsense",)),
        Case(state="none", args=()),
        Case(state="none", args=("--output-format", "yaml", "messages")),
        Case(state="none", args=("--timeout", "-1", "messages")),
    ]
    for command in ("messages", "files", "reactions", "config", "auth", "pin"):
        cases += [
            Case(state="none", args=(command, "--help")),
            Case(state="none", args=("--provider", FAKE, command, "--help")),
        ]
    cases += [
        Case(state="none", args=("--help",)),
        Case(state="none", args=("--version",)),
    ]
    return cases


CASES = _cases()


def _unreachable() -> ProviderError:
    return ProviderError("request_failed", message="The service could not be reached")


@asynccontextmanager
async def _unreachable_provider(credentials: Mapping[str, str], timeout: float):
    raise _unreachable()
    yield


async def _unreachable_sign_in(settings: Mapping[str, str], timeout: float) -> Never:
    raise _unreachable()


async def _unreachable_renewal(grant: Grant, timeout: float) -> Never:
    raise _unreachable()


@pytest.fixture
def offline_fake(isolated_registry):
    """The fake, with a browser sign-in, failing on entry like an unreachable host."""
    register_fake(
        _unreachable_provider,
        browser_auth=BrowserAuth(
            fields=(CredentialField(key="app", label="App", secret=False),),
            authorize=_unreachable_sign_in,
            refresh=_unreachable_renewal,
        ),
    )


def _snapshot(directory: Path) -> dict[str, bytes]:
    # The empty lock file a credential save takes is not saved state.
    if not directory.exists():
        return {}
    return {
        p.name: hashlib.sha256(p.read_bytes()).digest()
        for p in directory.iterdir()
        if p.name != LOCK_FILENAME
    }


def _write_state(directory: Path, state: str) -> None:
    files = STATES[state]
    if files is None:
        return
    directory.mkdir(mode=0o700)
    for name, text in files.items():
        path = directory / name
        path.write_text(text, encoding="utf-8")
        # Scorch refuses a credentials file others can read.
        path.chmod(0o600)


@pytest.mark.parametrize("mode", ["table", "json"])
@pytest.mark.parametrize("case", CASES, ids=str)
def test_every_command_path_keeps_the_shared_contract(
    *, tmp_path, monkeypatch, offline_fake, fake_keychain, case, mode
):
    fake_keychain.available = False
    directory = tmp_path / "scorch"
    _write_state(directory, case.state)
    before = _snapshot(directory)
    cli = ConfigDirCli(monkeypatch, config_dir=directory)
    result = cli.invoke(["--output-format", mode, *case.args])
    output = result.stdout + result.stderr
    # Every failure is one the CLI handled: an exit, never an escaped exception.
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert_hidden(result, values=SECRETS)
    assert result.exit_code in (0, 1, 2), output
    is_help = "--help" in case.args or "--version" in case.args
    if mode == "json" and not is_help and case.args:
        # Exactly one JSON document, and nothing on stderr.
        error = json_output(result).get("error")
        if error is not None:
            # Each case runs in both modes; JSON names the failure's code.
            assert error["code"] != "unexpected_error", error
            assert result.exit_code == EXIT_STATUS[error["code"]], error
    after = _snapshot(directory)
    if not case.writes:
        assert after == before, "a command that should not write changed files"
    elif result.exit_code == 0:
        assert after != before, "a successful write left the files unchanged"
