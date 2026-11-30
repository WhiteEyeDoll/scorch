"""Credential records: keychain detection, file and keychain stores, isolation."""

import errno
import fcntl
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import keyring
import pytest
import yaml
from keyring.backend import KeyringBackend
from keyring.backends import SecretService, fail, kwallet, libsecret, macOS, null
from keyring.backends.chainer import ChainerBackend
from keyring.errors import KeyringLocked

from scorch.cli import config as config_module
from scorch.cli import credentials
from scorch.cli.config import ConfigError, WorkspaceConfig, WorkspaceSelection
from scorch.cli.console import quiet_error_console
from scorch.cli.credentials import (
    KEYCHAIN_SERVICE,
    KeychainLockedError,
    RecordedAccount,
    SignIn,
    check_store,
    credentials_path,
    load_sign_in,
    save_sign_in,
    store_of,
)
from scorch.cli.pins import WorkspacePins, load_pins, save_pins
from scorch.cli.wording import SIGN_IN_AGAIN
from tests.support.fake import FAKE
from tests.support.secrets import TOKEN

# Captured at import, before the autouse fixture replaces the module attribute.
REAL_BACKEND_LOOKUP = credentials.keychain_backend


def backend(cls: type[KeyringBackend]) -> KeyringBackend:
    """An instance of ``cls`` that never touches a real keyring service."""
    return cls.__new__(cls)


def chainer(*members: KeyringBackend) -> KeyringBackend:
    """A chainer backend holding exactly ``members``."""
    return backend(type("Chainer", (ChainerBackend,), {"backends": list(members)}))


class PlaintextBackend(KeyringBackend):
    """Stands in for any backend outside the allow-list, such as keyrings.alt."""

    priority = 1

    def get_password(self, service: str, username: str) -> str | None:
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        pass


class SubclassedSecretService(SecretService.Keyring):
    """A plugin's subclass of a trusted backend is not itself trusted."""


@pytest.mark.parametrize(
    ("cls", "accepted"),
    [
        (macOS.Keyring, True),
        (SecretService.Keyring, True),
        (libsecret.Keyring, True),
        (kwallet.DBusKeyring, True),
        (kwallet.DBusKeyringKWallet4, True),
        (fail.Keyring, False),
        (null.Keyring, False),
        (PlaintextBackend, False),
        (SubclassedSecretService, False),
    ],
)
def test_only_protected_os_backends_are_accepted(monkeypatch, cls, accepted):
    found = backend(cls)
    monkeypatch.setattr(keyring, "get_keyring", lambda: found)
    assert REAL_BACKEND_LOOKUP() is (found if accepted else None)


@pytest.mark.parametrize(
    ("members", "expected"),
    [
        ((macOS.Keyring,), True),
        ((macOS.Keyring, kwallet.DBusKeyring), True),
        ((macOS.Keyring, PlaintextBackend), False),
        ((), False),
    ],
)
def test_chainer_is_accepted_only_when_every_member_is_protected(
    monkeypatch, members, expected
):
    chained = chainer(*(backend(member) for member in members))
    monkeypatch.setattr(keyring, "get_keyring", lambda: chained)
    assert (REAL_BACKEND_LOOKUP() is chained) is expected


@pytest.mark.parametrize(
    ("backend", "name"),
    [
        (backend(SecretService.Keyring), "Secret Service"),
        (backend(macOS.Keyring), "macOS Keychain"),
        (
            chainer(
                backend(libsecret.Keyring),
                backend(SecretService.Keyring),
                backend(kwallet.DBusKeyring),
            ),
            "Secret Service, KWallet",
        ),
        (backend(PlaintextBackend), None),
    ],
)
def test_the_keychain_is_named_as_users_know_it(monkeypatch, backend, name):
    monkeypatch.setattr(credentials, "keychain_backend", REAL_BACKEND_LOOKUP)
    monkeypatch.setattr(keyring, "get_keyring", lambda: backend)
    assert credentials.keychain_name() == name


def test_backend_discovery_errors_mean_unavailable(monkeypatch):
    def explode():
        raise RuntimeError("dbus unavailable")

    monkeypatch.setattr(keyring, "get_keyring", explode)
    assert REAL_BACKEND_LOOKUP() is None


WORK = WorkspaceSelection(provider=FAKE, workspace="work", settings=WorkspaceConfig())
PERSONAL = WorkspaceSelection(
    provider=FAKE, workspace="personal", settings=WorkspaceConfig()
)
RECORD = SignIn(
    method="browser",
    account=RecordedAccount(user_id="U1", workspace_id="T1"),
    expires_at=datetime(2030, 1, 1, tzinfo=UTC),
    credentials={
        "client_id": "123.456",
        "token": TOKEN,
        "refresh_token": "private-refresh",
    },
)


def with_token(token: str) -> SignIn:
    return RECORD.model_copy(
        update={"credentials": {**RECORD.credentials, "token": token}}
    )


def loaded(directory: Path, selection: WorkspaceSelection) -> SignIn:
    sign_in = load_sign_in(directory, selection)
    assert sign_in is not None
    return sign_in


def manual(token: str) -> SignIn:
    return SignIn(method="manual", credentials={"token": token})


def raw(directory: Path) -> dict:
    return yaml.safe_load(credentials_path(directory).read_text(encoding="utf-8"))


def test_nothing_saved_means_no_credentials_and_an_automatic_store(tmp_path):
    assert load_sign_in(tmp_path, WORK) is None
    assert store_of(tmp_path, WORK) == "auto"
    assert not credentials_path(tmp_path).exists()


def test_the_file_store_keeps_the_complete_record_privately(tmp_path, fake_keychain):
    fake_keychain.available = False
    save_sign_in(tmp_path, WORK, RECORD)
    assert store_of(tmp_path, WORK) == "file"
    assert load_sign_in(tmp_path, WORK) == RECORD
    assert credentials_path(tmp_path).stat().st_mode & 0o777 == 0o600
    assert raw(tmp_path)["workspaces"][FAKE]["work"] == {
        "store": "file",
        "sign_in": RECORD.model_dump(mode="json", exclude_none=True),
    }
    assert fake_keychain.entries == {}


def test_a_symlinked_credentials_file_is_replaced_not_written_through(
    tmp_path, fake_keychain
):
    # Credentials never follow a link into, say, a tracked dotfiles directory.
    fake_keychain.available = False
    tracked = tmp_path / "dotfiles" / "credentials.yaml"
    tracked.parent.mkdir()
    tracked.write_text("version: 1\nworkspaces: {}\n")
    tracked.chmod(0o600)
    directory = tmp_path / "scorch"
    directory.mkdir()
    credentials_path(directory).symlink_to(tracked)
    save_sign_in(directory, WORK, RECORD)
    assert not credentials_path(directory).is_symlink()
    assert TOKEN not in tracked.read_text(encoding="utf-8")
    assert load_sign_in(directory, WORK) == RECORD


def test_the_keychain_store_keeps_only_a_random_locator_in_the_file(
    tmp_path, fake_keychain
):
    save_sign_in(tmp_path, WORK, RECORD)
    assert store_of(tmp_path, WORK) == "keychain"
    record = raw(tmp_path)["workspaces"][FAKE]["work"]
    # The account stays readable without the entry, for auth's switch guard.
    assert set(record) == {"store", "locator", "account"}
    assert record["account"] == RECORD.account.model_dump(exclude_none=True)
    assert record["locator"].startswith("credential/")
    assert TOKEN not in credentials_path(tmp_path).read_text(encoding="utf-8")
    # The entry label reveals neither the alias nor the remote account.
    ((service, account),) = fake_keychain.entries
    assert service == KEYCHAIN_SERVICE
    assert account == record["locator"]
    assert "work" not in account
    assert "T1" not in account
    assert SignIn.model_validate_json(fake_keychain.entries[(service, account)]) == (
        RECORD
    )
    assert load_sign_in(tmp_path, WORK) == RECORD


def test_workspaces_have_independent_records(tmp_path, fake_keychain):
    fake_keychain.available = False
    save_sign_in(tmp_path, WORK, manual(TOKEN))
    save_sign_in(tmp_path, PERSONAL, manual("personal-private"))
    save_sign_in(tmp_path, WORK, manual("replacement"))
    assert load_sign_in(tmp_path, PERSONAL) == manual("personal-private")
    assert load_sign_in(tmp_path, WORK) == manual("replacement")


def test_reauthentication_replaces_the_keychain_entry_staged(tmp_path, fake_keychain):
    save_sign_in(tmp_path, WORK, RECORD)
    first = raw(tmp_path)["workspaces"][FAKE]["work"]["locator"]
    save_sign_in(tmp_path, WORK, with_token("second"))
    second = raw(tmp_path)["workspaces"][FAKE]["work"]["locator"]
    assert second != first
    assert list(fake_keychain.entries) == [(KEYCHAIN_SERVICE, second)]
    assert loaded(tmp_path, WORK).credentials["token"] == "second"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only directory")
def test_a_failed_commit_keeps_the_previous_record_and_drops_the_new_entry(
    tmp_path, fake_keychain
):
    save_sign_in(tmp_path, WORK, RECORD)
    before = credentials_path(tmp_path).read_bytes()
    entries = dict(fake_keychain.entries)
    # The new entry is written; the file that would name it cannot be.
    tmp_path.chmod(0o500)
    try:
        with pytest.raises(ConfigError):
            save_sign_in(tmp_path, WORK, with_token("second"))
    finally:
        tmp_path.chmod(0o700)
    assert credentials_path(tmp_path).read_bytes() == before
    assert fake_keychain.entries == entries
    assert load_sign_in(tmp_path, WORK) == RECORD


def test_a_failure_after_the_file_was_replaced_keeps_the_new_entry(
    tmp_path, fake_keychain, monkeypatch
):
    save_sign_in(tmp_path, WORK, RECORD)
    old_entries = set(fake_keychain.entries)

    def failed_sync(directory):
        raise OSError("directory sync failed")

    # The replacement is visible; only its durability is unconfirmed. No test
    # file system fails a directory sync on demand, so the sync is replaced.
    monkeypatch.setattr("scorch.cli.config.sync_directory", failed_sync)
    with pytest.raises(ConfigError, match="could not be confirmed as durable"):
        save_sign_in(tmp_path, WORK, with_token("second"))
    monkeypatch.undo()
    # The file names the new entry, which must still exist; the old one stays
    # too, in case a crash restores the previous file.
    assert load_sign_in(tmp_path, WORK) == with_token("second")
    assert old_entries < set(fake_keychain.entries)


def test_a_copied_directory_shares_the_entry_until_one_replaces_it(
    tmp_path, fake_keychain
):
    original, copy = tmp_path / "original", tmp_path / "copy"
    original.mkdir()
    save_sign_in(original, WORK, RECORD)
    shutil.copytree(original, copy)
    # Moved, copied, or reached through another path: the record still works.
    assert load_sign_in(copy, WORK) == RECORD
    # Signing in again in the copy replaces the shared entry; the original is
    # then asked to sign in again instead of using a stale secret.
    save_sign_in(copy, WORK, with_token("copy"))
    assert len(fake_keychain.entries) == 1
    assert loaded(copy, WORK).credentials["token"] == "copy"
    with pytest.raises(ConfigError, match=SIGN_IN_AGAIN):
        load_sign_in(original, WORK)


def test_moving_between_stores_keeps_the_record_and_removes_the_old_copy(
    tmp_path, fake_keychain
):
    save_sign_in(tmp_path, WORK, RECORD, preference="file")
    assert fake_keychain.entries == {}
    save_sign_in(tmp_path, WORK, RECORD, preference="keychain")
    assert store_of(tmp_path, WORK) == "keychain"
    assert TOKEN not in credentials_path(tmp_path).read_text(encoding="utf-8")
    save_sign_in(tmp_path, WORK, RECORD, preference="file")
    assert store_of(tmp_path, WORK) == "file"
    assert fake_keychain.entries == {}
    assert load_sign_in(tmp_path, WORK) == RECORD


def test_saving_nothing_keeps_only_the_preference_and_the_account(
    tmp_path, fake_keychain
):
    save_sign_in(tmp_path, WORK, RECORD)
    save_sign_in(tmp_path, WORK, None, preference="file")
    assert raw(tmp_path)["workspaces"][FAKE]["work"] == {
        "store": "file",
        "account": RECORD.account.model_dump(exclude_none=True),
    }
    assert fake_keychain.entries == {}
    assert load_sign_in(tmp_path, WORK) is None


def test_keychain_preference_fails_without_a_backend(fake_keychain):
    fake_keychain.available = False
    with pytest.raises(ConfigError, match="unavailable"):
        check_store("keychain")
    # The others fall back to the file store, so neither refuses.
    check_store("auto")
    check_store("file")


def test_a_keychain_preference_is_checked_even_with_nothing_to_store(
    tmp_path, fake_keychain
):
    fake_keychain.available = False
    with pytest.raises(ConfigError, match="unavailable"):
        save_sign_in(tmp_path, WORK, None, preference="keychain")
    assert not credentials_path(tmp_path).exists()


def test_a_keychain_preference_without_an_entry_is_simply_not_signed_in(
    tmp_path, fake_keychain
):
    save_sign_in(tmp_path, WORK, None, preference="keychain")
    assert store_of(tmp_path, WORK) == "keychain"
    # Moving to a host without a keychain must not claim credentials exist.
    fake_keychain.available = False
    assert load_sign_in(tmp_path, WORK) is None


def test_an_unavailable_keychain_is_an_error_not_a_fallback(tmp_path, fake_keychain):
    save_sign_in(tmp_path, WORK, RECORD)
    fake_keychain.available = False
    with pytest.raises(ConfigError, match="unavailable") as caught:
        load_sign_in(tmp_path, WORK)
    assert TOKEN not in str(caught.value)
    assert load_sign_in(tmp_path, WORK, missing_ok=True) is None
    with pytest.raises(ConfigError, match="unavailable"):
        save_sign_in(tmp_path, WORK, RECORD, preference="keychain")
    assert TOKEN not in credentials_path(tmp_path).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "entry",
    [
        "not json",
        "[1]",
        json.dumps({"method": "manual"}),
        json.dumps({"method": "manual", "credentials": {}}),
        json.dumps({"method": "manual", "credentials": {"token": 1}}),
        json.dumps({"method": "manual", "credentials": ["token"]}),
        json.dumps({"method": "other", "credentials": {"token": "x"}}),
        json.dumps({"unknown": "private-elsewhere", **RECORD.model_dump(mode="json")}),
    ],
)
def test_malformed_keychain_entries_are_rejected_without_echo(
    tmp_path, fake_keychain, entry
):
    save_sign_in(tmp_path, WORK, RECORD)
    ((key, _),) = fake_keychain.entries.items()
    fake_keychain.entries[key] = entry
    with pytest.raises(ConfigError, match=f"malformed; {SIGN_IN_AGAIN}") as caught:
        load_sign_in(tmp_path, WORK)
    assert entry not in str(caught.value)
    assert "private-elsewhere" not in str(caught.value)
    assert TOKEN not in str(caught.value)


def test_a_locked_keychain_says_unlock_not_sign_in_again(tmp_path, fake_keychain):
    save_sign_in(tmp_path, WORK, RECORD)
    fake_keychain.error = KeyringLocked(f"backend said {TOKEN}")
    with pytest.raises(KeychainLockedError, match="locked or refused") as caught:
        load_sign_in(tmp_path, WORK)
    assert SIGN_IN_AGAIN not in str(caught.value)
    assert TOKEN not in str(caught.value)
    # Lenient reads still refuse: the credentials exist, they are just locked.
    with pytest.raises(KeychainLockedError):
        load_sign_in(tmp_path, WORK, missing_ok=True)
    with pytest.raises(
        KeychainLockedError, match="No credentials were saved"
    ) as caught:
        save_sign_in(tmp_path, WORK, RECORD)
    assert TOKEN not in str(caught.value)


def test_missing_entries_and_backend_errors_are_sanitized(tmp_path, fake_keychain):
    save_sign_in(tmp_path, WORK, RECORD)
    fake_keychain.entries.clear()
    with pytest.raises(ConfigError, match=SIGN_IN_AGAIN):
        load_sign_in(tmp_path, WORK)
    fake_keychain.error = RuntimeError(f"backend said {TOKEN}")
    with pytest.raises(ConfigError, match="Reading the OS keychain failed") as caught:
        load_sign_in(tmp_path, WORK)
    assert TOKEN not in str(caught.value)
    with pytest.raises(
        ConfigError, match="Writing to the OS keychain failed"
    ) as caught:
        save_sign_in(tmp_path, WORK, RECORD)
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize(
    "text",
    [
        "- not a mapping\n",
        "version: 2\nworkspaces: {}\n",
        (
            "workspaces: {fake: {work: {store: file, sign_in: {method: manual, "
            "credentials: {token: [PLANTED]}}}}}\n"
        ),
        (
            "workspaces: {fake: {work: {store: file, sign_in: {method: manual, "
            "credentials: {token: PLANTED}, account: {user_id: ''}}}}}\n"
        ),
        "workspaces: {fake: {work: {store: cloud}}}\n",
        "workspaces: {fake: {work: {store: keychain, locator: fake/work}}}\n",
        "a: 1\na: 2\n",
        "version: true\nworkspaces: {}\n",
        # Contradictory records: one place must hold the credentials.
        (
            "workspaces: {fake: {work: {store: file, sign_in: {method: manual, "
            "credentials: {token: PLANTED}}, "
            "locator: credential/0123456789abcdef0123456789abcdef}}}\n"
        ),
        (
            "workspaces: {fake: {work: {store: keychain, sign_in: {method: manual, "
            "credentials: {token: PLANTED}}, "
            "locator: credential/0123456789abcdef0123456789abcdef}}}\n"
        ),
        (
            "workspaces: {fake: {work: {store: auto, sign_in: {method: manual, "
            "credentials: {token: PLANTED}}}}}\n"
        ),
    ],
)
def test_malformed_credentials_files_are_rejected_without_echo(tmp_path, text):
    # PLANTED marks where a credential sits; the refusal never quotes it.
    text = text.replace("PLANTED", TOKEN)
    credentials_path(tmp_path).write_text(text, encoding="utf-8")
    # Private, so the refusal comes from the content, not the file mode.
    credentials_path(tmp_path).chmod(0o600)
    with pytest.raises(ConfigError) as caught:
        load_sign_in(tmp_path, WORK)
    assert TOKEN not in str(caught.value)


_HOLD_LOCK = """
import sys
from pathlib import Path

from scorch.cli.config import directory_lock

with directory_lock(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.read()
    # Written while the lock is still held: a save that waited sees it.
    Path(sys.argv[2]).touch()
"""


class _ObservedLocks:
    """``fcntl`` as the lock's module sees it, telling when a lock blocks.

    ``blocking`` is set once a caller, refused the lock without waiting, waits
    for it, so a test releases the lock only after a save is waiting.
    """

    LOCK_EX = fcntl.LOCK_EX
    LOCK_NB = fcntl.LOCK_NB

    def __init__(self) -> None:
        self.blocking = threading.Event()

    def flock(self, descriptor: int, operation: int) -> None:
        if not operation & fcntl.LOCK_NB:
            self.blocking.set()
        fcntl.flock(descriptor, operation)


# Each file's own read-modify-write, and what it saved.
_SAVES = {
    "credentials": (
        lambda directory: save_sign_in(
            directory, WORK, manual(TOKEN), preference="file"
        ),
        lambda directory: load_sign_in(directory, WORK) == manual(TOKEN),
    ),
    "pins": (
        lambda directory: save_pins(directory, WORK, PINS),
        lambda directory: load_pins(directory, WORK) == PINS,
    ),
}
PINS = WorkspacePins(workspace_id="T1", include={"general": "C1"})


@pytest.mark.parametrize("saved", sorted(_SAVES))
def test_a_save_waits_while_another_process_holds_the_directory_lock(
    tmp_path, monkeypatch, saved
):
    released = tmp_path / "released"
    seen: list[bool] = []
    locks = _ObservedLocks()
    monkeypatch.setattr(config_module, "fcntl", locks)
    write, written = _SAVES[saved]

    def save() -> None:
        write(tmp_path)
        seen.append(released.exists())

    # A local child process; it opens no socket.
    with subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(tmp_path), str(released)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as holder:
        assert holder.stdout is not None
        assert holder.stdin is not None
        try:
            assert holder.stdout.readline() == "held\n"
            writer = threading.Thread(target=save)
            writer.start()
            # The save found the lock taken and waits for it; only now does
            # the holder let go, writing its marker first.
            assert locks.blocking.wait(10)
            assert seen == []
            holder.stdin.close()
            assert holder.wait(10) == 0
            writer.join(10)
            assert not writer.is_alive()
        finally:
            holder.kill()
    assert seen == [True]
    assert written(tmp_path)


def test_the_directory_lock_is_reentrant_within_a_process(tmp_path):
    with config_module.directory_lock(tmp_path):
        save_sign_in(tmp_path, WORK, manual(TOKEN), preference="file")
        save_pins(tmp_path, WORK, PINS)
    assert (tmp_path / config_module.LOCK_FILENAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o644])
def test_a_credentials_file_others_can_access_is_refused(tmp_path, fake_keychain, mode):
    fake_keychain.available = False
    save_sign_in(tmp_path, WORK, RECORD)
    path = credentials_path(tmp_path)
    path.chmod(mode)
    for operation in (
        lambda: load_sign_in(tmp_path, WORK),
        lambda: load_sign_in(tmp_path, WORK, missing_ok=True),
        lambda: save_sign_in(tmp_path, WORK, RECORD),
    ):
        with pytest.raises(ConfigError, match="chmod 600") as caught:
            operation()
        assert str(tmp_path) not in str(caught.value)
    assert path.stat().st_mode & 0o777 == mode  # never silently "fixed"
    path.chmod(0o600)
    assert load_sign_in(tmp_path, WORK) == RECORD


def test_a_credentials_file_owned_by_someone_else_is_refused(
    tmp_path, fake_keychain, monkeypatch
):
    fake_keychain.available = False
    save_sign_in(tmp_path, WORK, RECORD)
    # A test cannot create a file owned by another user; the owner check
    # compares with getuid, so that is replaced instead.
    monkeypatch.setattr(config_module.os, "getuid", lambda: tmp_path.stat().st_uid + 1)
    with pytest.raises(ConfigError, match="belongs to another user"):
        load_sign_in(tmp_path, WORK)


def test_a_file_system_without_locks_gives_a_clean_error(
    tmp_path, fake_keychain, monkeypatch
):
    def refuse(descriptor, operation):
        raise OSError(errno.ENOLCK, "No locks available")

    # Only some network file systems refuse locks; flock stands in for one.
    monkeypatch.setattr(config_module.fcntl, "flock", refuse)
    with pytest.raises(ConfigError, match="may not support locks"):
        save_sign_in(tmp_path, WORK, manual(TOKEN), preference="file")
    assert not credentials_path(tmp_path).exists()


@pytest.mark.parametrize(
    ("terminal", "json_mode", "announced"),
    [(True, False, True), (False, False, False), (True, True, False)],
    ids=["terminal", "redirected", "json-on-a-terminal"],
)
def test_waiting_for_the_lock_is_announced_only_on_a_terminal_outside_json_mode(
    *, tmp_path, fake_keychain, monkeypatch, capsys, terminal, json_mode, announced
):
    calls = []

    def busy_once(descriptor, operation):
        calls.append(operation)
        if len(calls) == 1:
            raise BlockingIOError

    # A lock held once, without a second process, and a stderr that is or is
    # not a terminal: neither has a seam of its own.
    monkeypatch.setattr(config_module.fcntl, "flock", busy_once)
    monkeypatch.setattr(config_module.sys.stderr, "isatty", lambda: terminal)
    with quiet_error_console(enabled=json_mode):
        save_sign_in(tmp_path, WORK, manual(TOKEN), preference="file")
    assert len(calls) == 2
    err = capsys.readouterr().err
    assert ("Waiting for another Scorch command" in err) == announced
    if json_mode:
        assert err == ""


def test_a_read_racing_a_replacement_reads_the_new_entry(tmp_path, fake_keychain):
    # The reader saw the old record; meanwhile another command saved a new
    # entry and deleted the old one. One more look at the record finds it.
    # (A record that still names a missing entry after that look stops:
    # test_missing_entries_and_backend_errors_are_sanitized.)
    save_sign_in(tmp_path, WORK, RECORD)
    looked_up: list[str] = []

    def replace_meanwhile(locator: str) -> None:
        if not looked_up:
            save_sign_in(tmp_path, WORK, with_token("renewed"))
        looked_up.append(locator)

    fake_keychain.on_get = replace_meanwhile
    assert loaded(tmp_path, WORK).credentials["token"] == "renewed"
    first, second = looked_up
    assert first != second
