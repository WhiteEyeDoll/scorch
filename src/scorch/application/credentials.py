"""Local sign-in records: ``credentials.yaml`` and, optionally, the OS keychain.

Each configured workspace has at most one record in ``credentials.yaml`` beside
``config.yaml``. The record holds one ``SignIn`` (how it was made, the account
it is for, when its token expires, and the provider's credentials) either
inline (``store: file``) or in one OS keychain entry it names by a random
``locator`` (``store: keychain``), beside the account IDs. Nothing about sign-in
lives in ``config.yaml``.

A copied directory names the same keychain entries as the original; when
either replaces one, the other is asked to run ``auth``. Replacing a keychain
entry is staged: write a new entry under a new locator, commit
``credentials.yaml``, then delete the old entry. For a record or a chosen store
that says ``keychain``, an unavailable keychain is an error, never a fallback
to the file; only ``auto`` picks the file when no keychain is available, and
records that choice. No error prints a secret.

Every read-modify-write of ``credentials.yaml`` holds the configuration
directory's lock, so concurrent commands (a sign-in and a scheduled renewal)
cannot write back records they read before another one committed.
"""

import secrets
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Protocol, Self

import keyring
from keyring.backend import KeyringBackend
from keyring.backends import SecretService, kwallet, libsecret, macOS
from keyring.backends.chainer import ChainerBackend
from keyring.errors import KeyringLocked
from pydantic import Field, ValidationError, model_validator

from scorch.application.config import (
    OPEN_TO_OTHERS,
    ConfigError,
    ConfigModel,
    CredentialStore,
    WorkspaceFile,
    WorkspaceSelection,
    check_shared,
    directory_lock,
    load_yaml_model,
    outside_wait,
    refuse_exposed,
    write_private_yaml,
)
from scorch.application.errors import SIGN_IN, SIGN_IN_AGAIN, command
from scorch.application.events import notify_stage
from scorch.models import Record
from scorch.providers.models import Credentials, Identity, OpaqueId, UtcTimestamp
from scorch.providers.sign_in import Grant, MethodName

KEYCHAIN_SERVICE = "scorch"
CREDENTIALS_FILENAME = "credentials.yaml"
# The keyring backends trusted as an OS keychain, and what users call them.
# Only these exact classes count: the fail and null backends, keyrings.alt's
# plaintext files, and subclasses are never acceptable.
_SECURE_BACKENDS: Mapping[type[KeyringBackend], str] = MappingProxyType(
    {
        macOS.Keyring: "macOS Keychain",
        SecretService.Keyring: "Secret Service",
        libsecret.Keyring: "Secret Service",
        kwallet.DBusKeyring: "KWallet",
        kwallet.DBusKeyringKWallet4: "KWallet",
    }
)
_LABEL = "credentials file"
_INVALID_FILE = "Invalid YAML credentials file; no credentials were printed."
_LOCATOR = r"^credential/[0-9a-f]{32}$"
_LOCKED = (
    "The OS keychain is locked or refused access; unlock it or allow access, then "
    "try again. Where nobody can, such as scheduled runs, keep this workspace's "
    "credentials in the file store instead: run 'scorch config set "
    "credential-store file' while the keychain is unlocked."
)


class _MissingEntryError(ConfigError):
    """The keychain has no entry under the locator the record names."""


class KeychainReadError(ConfigError):
    """The keychain failed to answer a read; the entry may well still exist.

    Like a locked keychain, this never reads as "nothing saved": treating a
    brief backend failure as empty would replace or delete working credentials.
    """


class KeychainLockedError(ConfigError):
    """The keychain holding the credentials is locked or refused access.

    Unlike an absent keychain, this never reads as "nothing saved": the
    credentials exist, and replacing them would orphan the entry.
    """


class KeychainBackend(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...

    def set_password(self, service: str, username: str, password: str) -> None: ...

    def delete_password(self, service: str, username: str) -> None: ...


class RecordedAccount(Record):
    """The account IDs a sign-in was confirmed for; None where none is recorded.

    A record written by hand may leave them out; the cleanup plan still shows
    and binds the live identity. A partial record is still a record: every ID
    it contains is checked.
    """

    user_id: OpaqueId | None = None
    workspace_id: OpaqueId | None = None

    @classmethod
    def of(cls, identity: Identity) -> RecordedAccount:
        return cls(user_id=identity.user_id, workspace_id=identity.workspace_id)

    @property
    def has_ids(self) -> bool:
        return self.user_id is not None or self.workspace_id is not None

    def identity(self) -> Identity | None:
        """The complete account, or None when either ID is missing."""
        if self.user_id is None or self.workspace_id is None:
            return None
        return Identity(user_id=self.user_id, workspace_id=self.workspace_id)

    def conflicts_with(self, other: RecordedAccount) -> bool:
        """Whether an ID known on both sides differs."""
        return any(
            mine is not None and theirs is not None and mine != theirs
            for mine, theirs in (
                (self.user_id, other.user_id),
                (self.workspace_id, other.workspace_id),
            )
        )


class SignIn(Record):
    """One workspace's saved sign-in.

    ``method`` names the provider's sign-in method that made it, which says
    whether it renews. ``credentials`` are the provider's own, the only part a
    provider sees. ``account`` is what ``get_identity`` confirmed at sign-in;
    every command checks the live account against it.
    """

    method: MethodName
    account: RecordedAccount = RecordedAccount()
    expires_at: UtcTimestamp | None = None
    credentials: Credentials = Field(repr=False)

    def grant(self) -> Grant:
        """What the provider's ``refresh`` receives."""
        return Grant(
            credentials=self.credentials,
            expires_at=self.expires_at,
            identity=self.account.identity(),
        )

    def renewed(self, grant: Grant) -> SignIn:
        """This sign-in with a renewal's credentials and expiry."""
        return SignIn(
            method=self.method,
            account=self.account,
            expires_at=grant.expires_at,
            credentials=grant.credentials,
        )


class _CredentialsRecord(ConfigModel):
    store: CredentialStore = "auto"
    sign_in: SignIn | None = None
    locator: str | None = Field(default=None, pattern=_LOCATOR)
    # The account of a sign-in not held inline: a keychain entry, or one that
    # was given up when the store changed. The entry may be unreadable, as in
    # a directory copied to another machine, and a sign-in still needs the
    # account to refuse switching it without starting over.
    account: RecordedAccount | None = None

    @property
    def recorded_account(self) -> RecordedAccount | None:
        account = self.sign_in.account if self.sign_in is not None else self.account
        return account if account is not None and account.has_ids else None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        """One place holds the credentials, and it is the one ``store`` names.

        A hand-edited record naming both would load the inline values, and the
        next save would then delete the keychain entry it also names.
        """
        if self.store != "keychain" and self.locator is not None:
            raise ValueError("Only a keychain record names a keychain entry.")
        if self.store != "file" and self.sign_in is not None:
            raise ValueError("Only a file record holds an inline sign-in.")
        if self.sign_in is not None and self.account is not None:
            raise ValueError("An inline sign-in keeps its own account.")
        return self


class _CredentialsFile(WorkspaceFile[_CredentialsRecord]):
    """``credentials.yaml``: one sign-in record per workspace."""


def credentials_path(config_dir: Path) -> Path:
    """The private credentials file of a configuration directory."""
    return config_dir / CREDENTIALS_FILENAME


def _members(backend: object) -> tuple[object, ...]:
    """The backends that hold the secrets: a chainer's members, or ``backend``."""
    if isinstance(backend, ChainerBackend):
        return tuple(backend.backends)
    return (backend,)


def keychain_backend() -> KeychainBackend | None:
    """The OS keychain, or None when no trusted backend is usable here."""
    try:
        backend = keyring.get_keyring()
    except Exception:  # noqa: BLE001 - backend discovery is environment-specific and secret-free
        return None
    members = _members(backend)
    if members and all(type(member) in _SECURE_BACKENDS for member in members):
        return backend
    return None


def keychain_name() -> str | None:
    """What the OS keychain in use is called, such as Secret Service."""
    backend = keychain_backend()
    if backend is None:
        return None
    names = [_SECURE_BACKENDS.get(type(member)) for member in _members(backend)]
    known = dict.fromkeys(name for name in names if name is not None)
    return ", ".join(known) if known else None


def _store_backend(preference: CredentialStore) -> KeychainBackend | None:
    """The keychain a save under ``preference`` uses here, or None for the file."""
    if preference == "file":
        return None
    backend = keychain_backend()
    if backend is None and preference == "keychain":
        raise ConfigError(
            "The OS keychain is unavailable here; run 'scorch config set "
            "credential-store file' (or auto) first."
        )
    return backend


# Where a sign-in's credentials are kept: in the OS keychain or inline in the file.
type CredentialLocation = Literal["keychain", "file"]


def kept_as(
    config_dir: Path, selection: WorkspaceSelection, preference: CredentialStore
) -> bool:
    """Whether the record already keeps the workspace's credentials as a save
    under ``preference`` would here, so choosing it would change nothing.

    With credentials saved, that is where ``preference`` resolves on this
    machine; without any, the preference itself. A keychain this machine
    lacks is refused, as a save under it is.
    """
    backend = _store_backend(preference)
    location = credential_location(config_dir, selection)
    if location is None:
        return store_of(config_dir, selection) == preference
    resolved: CredentialLocation = "file" if backend is None else "keychain"
    return resolved == location


def check_store(preference: CredentialStore) -> None:
    """Refuse a store preference this machine cannot use, before any prompt."""
    _store_backend(preference)


def _read_file(config_dir: Path) -> _CredentialsFile:
    check_shared(config_dir, label="configuration directory")
    # Others may not even read it, which ssh refuses for a private key too.
    refuse_exposed(
        credentials_path(config_dir),
        label=_LABEL,
        mode_bits=OPEN_TO_OTHERS,
        owner_fix=f"Sign in again with {SIGN_IN} in your own directory.",
        exposed_fix=f"If others could read it, {SIGN_IN_AGAIN}.",
    )
    parsed = load_yaml_model(
        credentials_path(config_dir),
        _CredentialsFile,
        label=_LABEL,
        invalid=_INVALID_FILE,
        # Lax for the file only: YAML holds the expiry as an ISO string.
        strict=False,
    )
    return _CredentialsFile() if parsed is None else parsed


def _write_file(config_dir: Path, parsed: _CredentialsFile) -> None:
    document: dict = parsed.model_dump(mode="json", exclude_none=True)
    document["workspaces"] = {
        provider: aliases
        for provider, aliases in document["workspaces"].items()
        if aliases
    }
    write_private_yaml(credentials_path(config_dir), document, label=_LABEL)


def _record(
    config_dir: Path, selection: WorkspaceSelection
) -> _CredentialsRecord | None:
    return _read_file(config_dir).record_of(selection)


def _read_entry(backend: KeychainBackend, locator: str) -> SignIn:
    """The sign-in one keychain entry holds."""
    # The backend may wait for its user to unlock it, which a run says.
    notify_stage("keychain")
    try:
        with outside_wait():
            raw = backend.get_password(KEYCHAIN_SERVICE, locator)
    except KeyringLocked:
        # Signing in again cannot help: it needs the same locked keychain.
        raise KeychainLockedError(_LOCKED) from None
    except Exception:  # noqa: BLE001 - backend errors may quote the lookup; keep them out of output
        raise KeychainReadError(
            "Reading the OS keychain failed; nothing was changed. Try again; if it "
            "keeps failing, check the keychain service."
        ) from None
    if raw is None:
        raise _MissingEntryError(
            f"No credentials for this workspace in the OS keychain; {SIGN_IN_AGAIN}."
        )
    try:
        return SignIn.model_validate_json(raw)
    except ValidationError:
        raise ConfigError(
            f"The OS keychain entry for this workspace is malformed; {SIGN_IN_AGAIN}."
        ) from None


def store_of(config_dir: Path, selection: WorkspaceSelection) -> CredentialStore:
    """The store that holds, or will hold, this workspace's credentials."""
    record = _record(config_dir, selection)
    return record.store if record is not None else "auto"


def credential_location(
    config_dir: Path, selection: WorkspaceSelection
) -> CredentialLocation | None:
    """Where the record keeps the credentials; None when nothing is saved.

    It says nothing about whether a keychain entry can still be read.
    """
    record = _record(config_dir, selection)
    if record is None:
        return None
    if record.locator is not None:
        return "keychain"
    return "file" if record.sign_in is not None else None


def unreachable_entry(config_dir: Path, selection: WorkspaceSelection) -> str | None:
    """The keychain entry the record names when no keychain is usable here, so
    it can be neither read nor deleted; None otherwise.

    The locator is random and names no secret, so a warning may show it.
    """
    record = _record(config_dir, selection)
    if record is None or record.locator is None or keychain_backend() is not None:
        return None
    return record.locator


def recorded_account(
    config_dir: Path, selection: WorkspaceSelection
) -> RecordedAccount | None:
    """The account the workspace was last signed in as, from ``credentials.yaml``
    alone; readable even when the keychain entry it names is not."""
    record = _record(config_dir, selection)
    return None if record is None else record.recorded_account


def load_sign_in(
    config_dir: Path, selection: WorkspaceSelection, *, missing_ok: bool = False
) -> SignIn | None:
    """The workspace's saved sign-in; None when none is saved.

    ``missing_ok`` turns an unreadable record (an absent keychain, or a missing
    or malformed entry) into None instead of an error. A locked keychain, or
    one whose read failed, is never treated as empty: its credentials may
    still exist.
    """
    # Another command may replace the entry (new locator, then the old one
    # deleted) between reading the record and reading the entry; reading the
    # record once more then finds the new one.
    for attempt in range(2):
        # Errors in credentials.yaml itself are never "missing".
        record = _record(config_dir, selection)
        try:
            return _from_record(record)
        except _MissingEntryError:
            if attempt == 0:
                continue
            if missing_ok:
                return None
            raise
        except KeychainLockedError, KeychainReadError:
            raise
        except ConfigError:
            if missing_ok:
                return None
            raise
    raise AssertionError("unreachable")


def _from_record(record: _CredentialsRecord | None) -> SignIn | None:
    if record is None or record.store == "auto":
        return None
    if record.store == "file":
        return record.sign_in
    locator = record.locator
    if locator is None:
        # A store preference saved before the first sign-in: nothing to read.
        return None
    backend = keychain_backend()
    if backend is None:
        raise ConfigError(
            "This workspace's credentials are in the OS keychain, which is "
            "unavailable here. Run 'scorch config set credential-store file', "
            f"then {SIGN_IN} to sign in again on this machine."
        )
    return _read_entry(backend, locator)


def _discard(previous: _CredentialsRecord | None, keep: str | None) -> None:
    """Delete a replaced keychain entry; best effort.

    An entry left behind stays in protected storage, and the committed
    credentials file no longer names it.
    """
    if previous is None or previous.locator is None or previous.locator == keep:
        return
    backend = keychain_backend()
    if backend is None:
        return
    # Backends raise their own exception types, which may quote the entry.
    with suppress(Exception):
        backend.delete_password(KEYCHAIN_SERVICE, previous.locator)


def save_sign_in(
    config_dir: Path,
    selection: WorkspaceSelection,
    sign_in: SignIn | None,
    *,
    preference: CredentialStore | None = None,
) -> None:
    """Store the sign-in and commit the record.

    With no sign-in, only the store preference is saved.

    A keychain save writes a new entry first and commits ``credentials.yaml``
    afterwards, so a failure in between leaves the previous record intact.
    """
    with directory_lock(config_dir):
        _save(config_dir, selection, sign_in, preference=preference)


def _save(
    config_dir: Path,
    selection: WorkspaceSelection,
    sign_in: SignIn | None,
    *,
    preference: CredentialStore | None,
) -> None:
    parsed = _read_file(config_dir)
    previous = parsed.record_of(selection)
    if preference is None:
        preference = previous.store if previous is not None else "auto"
    backend = _store_backend(preference)
    if sign_in is None:
        # Nothing to store: keep only the preference, which is usable here.
        record = _CredentialsRecord(
            store=preference,
            account=None if previous is None else previous.recorded_account,
        )
        _write_file(config_dir, parsed.with_record(selection, record))
        _discard(previous, None)
        return
    if backend is None:
        record = _CredentialsRecord(store="file", sign_in=sign_in)
    else:
        locator = f"credential/{secrets.token_hex(16)}"
        entry = sign_in.model_dump_json()
        notify_stage("keychain")
        try:
            with outside_wait():
                backend.set_password(KEYCHAIN_SERVICE, locator, entry)
        except KeyringLocked:
            raise KeychainLockedError(_LOCKED + " No credentials were saved.") from None
        except Exception:  # noqa: BLE001 - backend errors may echo the secret
            raise ConfigError(
                "Writing to the OS keychain failed; no credentials were printed."
            ) from None
        record = _CredentialsRecord(
            store="keychain",
            locator=locator,
            account=sign_in.account if sign_in.account.has_ids else None,
        )
    try:
        _write_file(config_dir, parsed.with_record(selection, record))
    except ConfigError:
        if record.locator is None:
            raise
        if not _may_refer_to(config_dir, selection, record.locator):
            # The new entry was never committed; nothing refers to it.
            _discard(record, None)
            raise
        # The file was replaced but its directory entry could not be confirmed
        # as durable (or the file cannot be read back). It may name the new
        # entry, and a crash could restore the old file: keep both entries.
        raise ConfigError(
            "The credentials were saved, but the save could not be confirmed as "
            "durable; both keychain entries were kept. Run "
            f"{command('auth', 'check')}."
        ) from None
    _discard(previous, record.locator)


def _may_refer_to(
    config_dir: Path, selection: WorkspaceSelection, locator: str
) -> bool:
    """Whether the credentials file might name ``locator`` after a failed write."""
    try:
        current = _record(config_dir, selection)
    except ConfigError:
        return True  # unreadable: assume it might, rather than delete a live entry
    return current is not None and current.locator == locator
