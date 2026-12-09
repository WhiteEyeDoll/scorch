"""Configuration and saved sign-ins, written offline, and the configuration
directory's files as they are on disk."""

from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from scorch.application.config import (
    CredentialStore,
    ScorchConfig,
    ThemeMode,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    load_config,
    save_config,
    upsert_workspace,
)
from scorch.application.credentials import (
    RecordedAccount,
    SignIn,
    credentials_path,
    load_sign_in,
    save_sign_in,
    store_of,
)
from scorch.application.pins import pins_path
from scorch.cli.invocation import CliOptions
from scorch.models import Record
from tests.support.fake import FAKE
from tests.support.items import LABELLED_ME
from tests.support.secrets import (
    COOKIE,
    OLD_TOKEN,
    OTHER_TOKEN,
    UNINSTALLED_PROVIDER_TOKEN,
)

# What every setup command's JSON report starts with for the fake's workspace.
SETUP_REPORT = MappingProxyType({"version": 1, "provider": FAKE, "workspace": "work"})


def write_credentials(
    directory: Path,
    values: dict[str, str],
    *,
    provider: str,
    workspace: str,
    store: CredentialStore = "file",
    # The name of the provider's sign-in method, the fake's typed token
    # unless a test says otherwise.
    method: str = "token",
    account: RecordedAccount | None = None,
    expires_at: datetime | None = None,
) -> None:
    """Save a sign-in as auth would, without contacting a provider."""
    selection = WorkspaceSelection(
        provider=provider, workspace=workspace, settings=WorkspaceConfig()
    )
    sign_in = SignIn(
        method=method,
        account=account or RecordedAccount(),
        expires_at=expires_at,
        credentials=values,
    )
    save_sign_in(directory, selection, sign_in, preference=store)


def replace_config_with_workspace(
    directory: Path,
    provider: str,
    workspace: str = "work",
    *,
    include: tuple[str, ...] = (),
    timeout: float | None = None,
    theme: ThemeMode | None = None,
) -> None:
    """Write a config.yaml that holds one workspace's inclusions alone, and
    the ``theme`` when one is given."""
    config = upsert_workspace(
        ScorchConfig(theme=theme, timeout=timeout),
        provider,
        workspace,
        settings=WorkspaceConfig(include=include),
    )
    save_config(config_file(directory), config)


def seeded_config(
    *, multiple=False, include=None, exclude: tuple[str, ...] = ()
) -> ScorchConfig:
    """The config.yaml ``seed_workspace`` writes: the fake's ``work`` workspace,
    and with ``multiple`` its ``personal`` one and an uninstalled provider's."""
    config = upsert_workspace(
        ScorchConfig(timeout=14.0),
        FAKE,
        "work",
        settings=WorkspaceConfig(
            include=tuple(include) if include is not None else ("old-channel",),
            exclude=exclude,
        ),
    )
    if multiple:
        config = upsert_workspace(
            config,
            FAKE,
            "personal",
            settings=WorkspaceConfig(include=("personal",)),
        )
        # Unknown providers may live in the same file and must survive edits.
        config = upsert_workspace(
            config,
            "uninstalled",
            "archive",
            settings=WorkspaceConfig(include=("archive",)),
        )
    return config


def seed_workspace(
    directory: Path,
    *,
    multiple=False,
    include=None,
    exclude: tuple[str, ...] = (),
    store: CredentialStore = "file",
):
    """Write config.yaml and the saved credentials in a configuration directory.

    ``exclude`` is the ``work`` workspace's saved exclusions, and ``store`` is
    where its sign-in is saved.
    """
    config = seeded_config(multiple=multiple, include=include, exclude=exclude)
    save_config(config_file(directory), config)
    write_credentials(
        directory,
        {"token": OLD_TOKEN, "cookie": COOKIE},
        provider=FAKE,
        workspace="work",
        store=store,
    )
    if multiple:
        write_credentials(
            directory, {"token": OTHER_TOKEN}, provider=FAKE, workspace="personal"
        )
        write_credentials(
            directory,
            {"custom": UNINSTALLED_PROVIDER_TOKEN},
            provider="uninstalled",
            workspace="archive",
        )
    return config


def selection_of(directory: Path, workspace="work") -> WorkspaceSelection:
    return CliOptions(config_dir=directory, workspace=workspace).saved_workspace()


def saved_settings(directory: Path, workspace="work"):
    return selection_of(directory, workspace).settings


def saved_timeout(directory: Path) -> float | None:
    """The request timeout config.yaml saves for every workspace."""
    return load_config(config_file(directory)).timeout


def saved_sign_in(directory: Path, workspace="work") -> SignIn | None:
    """The sign-in as the CLI loads it for this workspace."""
    return load_sign_in(directory, selection_of(directory, workspace))


def saved_credentials(directory: Path, workspace="work"):
    """The saved sign-in's credentials, or None when none is saved."""
    sign_in = saved_sign_in(directory, workspace)
    return None if sign_in is None else dict(sign_in.credentials)


def saved_store(directory: Path, workspace="work") -> CredentialStore:
    return store_of(directory, selection_of(directory, workspace))


def bind(
    directory: Path,
    *,
    user_id: str = LABELLED_ME.user_id,
    workspace_id: str = LABELLED_ME.workspace_id,
) -> None:
    """Record an account for the seeded credentials, as an earlier auth would.

    The defaults are the account the ``served`` fixture's provider verifies.
    """
    write_credentials(
        directory,
        saved_credentials(directory) or {},
        provider=FAKE,
        workspace="work",
        account=RecordedAccount(user_id=user_id, workspace_id=workspace_id),
    )


class SavedFiles(Record):
    """config.yaml, credentials.yaml, and pins.yaml as they are on disk; None
    for a missing file."""

    config: bytes | None
    credentials: bytes | None
    pins: bytes | None


def saved_files(directory: Path) -> SavedFiles:
    """The configuration directory's files, to prove what a command did not write."""
    config, credentials, pins = (
        path.read_bytes() if path.exists() else None
        for path in (
            config_file(directory),
            credentials_path(directory),
            pins_path(directory),
        )
    )
    return SavedFiles(config=config, credentials=credentials, pins=pins)


def seeded_files(directory: Path, *, multiple: bool = False) -> SavedFiles:
    """``seed_workspace``'s files, to prove what a command did not write."""
    seed_workspace(directory, multiple=multiple)
    return saved_files(directory)
