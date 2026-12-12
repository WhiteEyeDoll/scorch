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

from scorch.application.config import LOCK_FILENAME
from scorch.cli.codes import EXIT_STATUS
from scorch.errors import ProviderError
from scorch.models import Record
from scorch.providers.sign_in import BrowserApproval, CredentialField, Grant
from tests.support.cli_harness import ConfigDirCli, assert_hidden, json_output
from tests.support.fake import FAKE, register_fake
from tests.support.providers import FakeProvider
from tests.support.secrets import COOKIE, NEVER_PRINT, TOKEN

# A sign-in that was saved with a session's token and cookie.
SESSION_TOKEN = f"matrix-session-token-{NEVER_PRINT}"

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
      sign_in: {{method: token, credentials: {{token: {TOKEN}}}}}
"""
SESSION = f"""version: 1
workspaces:
  fake:
    work:
      store: file
      sign_in:
        method: token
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
    "unnamed": {
        "config.yaml": CONFIG,
        "credentials.yaml": SIGNED.replace("method: token", "method: manual"),
    },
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
    # Given no subcommand, the command shows its help, in either mode.
    shows_help: bool = False

    def __str__(self) -> str:
        return f"{self.state}:{' '.join(self.args) or '(none)'}"


WS = ("--workspace", "work")


def _cases() -> list[Case]:
    cases: list[Case] = []
    for command, change in (
        ("messages", "delete"),
        ("files", "delete"),
        ("reactions", "remove"),
    ):
        preview = (command, change, "--preview")
        cases += [
            Case(state="signed", args=(*WS, *preview)),
            Case(state="signed", args=(*WS, command), shows_help=True),
            Case(state="signed", args=(*WS, *preview, "--no-confirm")),
            Case(state="signed", args=(*WS, command, "preview")),
            Case(state="signed", args=(*WS, command, change)),
            Case(state="signed", args=(*WS, command, change, "--no-confirm")),
            Case(state="signed", args=(*WS, command, "--older-than", "30d")),
            Case(state="signed", args=(*WS, command, "nonsense")),
            Case(
                state="signed",
                args=(*WS, *preview, "--before", "2024-01-01", "--after", "2024-01-01"),
            ),
            Case(state="signed", args=(*WS, *preview, "--before", "not-a-date")),
            Case(state="signed", args=(*WS, *preview, "--older-than", "soon")),
            Case(
                state="signed",
                args=(*WS, *preview, "--older-than", "30d", "--before", "2024-01-01"),
            ),
            Case(state="signed", args=(*WS, *preview, "--include", "")),
            Case(state="signed", args=(*WS, *preview, "--exclude", " ")),
            Case(state="configured", args=(*WS, *preview)),
            Case(state="stale", args=(*WS, *preview)),
            Case(state="keychain", args=(*WS, *preview)),
            Case(state="none", args=(*WS, *preview)),
            Case(state="two", args=preview),
            Case(state="signed", args=("--workspace", "missing", *preview)),
            Case(state="signed", args=("--provider", "matrix", *preview)),
            Case(state="session", args=(*WS, *preview)),
            Case(state="none", args=(*preview, "--workspace", "work")),
        ]
    cases += [
        Case(state="signed", args=(*WS, "messages", "delete", "--delete-on-failure")),
        Case(
            state="signed",
            args=(*WS, "messages", "delete", "--preview", "--redact-on-failure"),
        ),
        Case(
            state="signed",
            args=(*WS, "messages", "redact", "--preview", "--delete-on-failure"),
        ),
        Case(state="signed", args=(*WS, "messages", "redact", "--redact-on-failure")),
        Case(state="signed", args=(*WS, "messages", "delete", "--max-messages", "0")),
        *(
            Case(
                state=state,
                args=(*WS, "messages", "delete", "--preview", "--scheduled=only"),
            )
            for state in ("signed", "none", "stale", "keychain")
        ),
        Case(
            state="signed",
            args=(*WS, "messages", "redact", "--preview", "--scheduled=also"),
        ),
        Case(
            state="signed",
            args=(
                *WS,
                "messages",
                "delete",
                "--preview",
                "--scheduled=only",
                "--redact-on-failure",
            ),
        ),
        Case(
            state="signed",
            args=(
                *WS,
                "files",
                "delete",
                "--preview",
                "--orphaned=only",
                "--include",
                "general",
            ),
        ),
        Case(
            state="signed",
            args=(
                *WS,
                "files",
                "delete",
                "--preview",
                "--orphaned=only",
                "--exclude",
                "x",
            ),
        ),
        Case(state="signed", args=(*WS, "reactions", "remove", "--preview", "--scan")),
        Case(
            state="none",
            args=(
                "--provider",
                FAKE,
                *WS,
                "config",
                "--include",
                "general",
            ),
            writes=True,
        ),
        Case(
            state="none",
            args=(*WS, "config", "add", "include", "general"),
        ),
        Case(
            state="none",
            args=("--provider", FAKE, *WS, "config"),
        ),
        # Nothing to change: config.yaml is left as it is.
        Case(state="configured", args=(*WS, "config", "set", "timeout", "5")),
        Case(
            state="configured",
            args=(*WS, "config", "set", "timeout", "0"),
        ),
        Case(
            state="configured",
            args=(*WS, "config", "set", "timeout", "abc"),
        ),
        Case(
            state="configured",
            args=(
                *WS,
                "config",
                "--clear-exclude",
                "--exclude",
                "x",
            ),
            writes=True,
        ),
        Case(
            state="configured",
            args=(*WS, "config", "add", "exclude", " "),
        ),
        Case(
            state="configured",
            args=(
                *WS,
                "config",
                "--credential-store",
                "keychain",
            ),
        ),
        # The store already in use: nothing to move.
        Case(
            state="signed",
            args=(*WS, "config", "set", "credential-store", "file"),
        ),
        Case(
            state="keychain",
            args=(*WS, "config", "set", "credential-store", "file"),
            writes=True,
        ),
        Case(state="two", args=("config", "list")),
        Case(state="keychain", args=("config", "list")),
        Case(state="none", args=("config", "list")),
        Case(state="two", args=("config", "list", "--show")),
        Case(state="two", args=("config", "list", "--include", "general")),
        Case(state="none", args=(*WS, "auth", "login")),
        Case(state="configured", args=(*WS, "auth", "login")),
        Case(state="configured", args=(*WS, "auth", "check")),
        Case(state="signed", args=(*WS, "auth", "check")),
        Case(state="signed", args=(*WS, "auth", "check", "--reset")),
        Case(state="signed", args=(*WS, "auth", "--token", TOKEN)),
        Case(state="signed", args=(*WS, "auth", "login", "--method", "token")),
        Case(
            state="signed",
            args=(*WS, "auth", "login", "--method", "app", "--no-browser"),
        ),
        Case(
            state="signed",
            args=(*WS, "auth", "login", "--method", "token", "--no-browser"),
        ),
        Case(state="signed", args=(*WS, "auth", "reset", "token")),
        Case(state="signed", args=(*WS, "auth", "login", "nonsense")),
        # A saved sign-in from before methods had names.
        Case(state="unnamed", args=(*WS, "auth", "check")),
        Case(state="unnamed", args=(*WS, "messages", "delete", "--preview")),
        Case(state="configured", args=(*WS, "pin")),
        Case(state="signed", args=(*WS, "pin")),
        Case(state="stale", args=(*WS, "pin")),
        Case(state="none", args=(*WS, "pin")),
        Case(state="none", args=("providers",)),
        Case(state="none", args=("providers", FAKE)),
        Case(state="none", args=("providers", "nonsense")),
        Case(state="none", args=("--frobnicate",)),
        Case(state="none", args=("nonsense",)),
        Case(state="none", args=()),
        Case(
            state="none",
            args=("--output-format", "yaml", "messages", "delete", "--preview"),
        ),
        Case(state="none", args=("--timeout", "-1", "messages", "delete", "--preview")),
    ]
    for command in (
        ("messages",),
        ("messages", "delete"),
        ("messages", "redact"),
        ("files",),
        ("files", "delete"),
        ("reactions",),
        ("reactions", "remove"),
        ("config",),
        (
            "auth",
            "login",
        ),
        ("auth", "check"),
        ("auth", "login", "--method", "token"),
        ("auth", "login", "--method", "app"),
        ("pin",),
    ):
        cases += [
            Case(state="none", args=(*command, "--help")),
            Case(state="none", args=("--provider", FAKE, *command, "--help")),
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
        provider_class=FakeProvider,
        approval=BrowserApproval(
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
    assert_hidden(result, values=(NEVER_PRINT,))
    assert result.exit_code in (0, 1, 2), output
    is_help = case.shows_help or "--help" in case.args or "--version" in case.args
    if mode == "json" and not is_help and case.args:
        # Exactly one JSON document, and nothing on stderr, which starts
        # with its format version.
        document = json_output(result)
        assert next(iter(document)) == "version", document
        assert document["version"] == 1
        error = document.get("error")
        if error is not None:
            # Each case runs in both modes; JSON names the failure's code.
            assert error["code"] != "unexpected_error", error
            assert result.exit_code == EXIT_STATUS[error["code"]], error
    after = _snapshot(directory)
    if not case.writes:
        assert after == before, "a command that should not write changed files"
    elif result.exit_code == 0:
        assert after != before, "a successful write left the files unchanged"
