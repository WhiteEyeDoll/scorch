import fcntl
import os
import tempfile
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from contextvars import ContextVar
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
)
from yaml.resolver import BaseResolver

from scorch.application.errors import (
    SIGN_IN,
    ApplicationCode,
    ApplicationError,
    SettingAdvice,
)
from scorch.models import OMIT_FALSY, OMIT_NONE, ReadOnlyMap, Record, empty_map
from scorch.providers.models import ChannelReference, ProviderName
from scorch.providers.values import DEFAULT_TIMEOUT, Timeout
from scorch.values import Choice, unique

WorkspaceAlias = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
# The rule ``WorkspaceAlias`` keeps, as a refusal of an alias states it.
ALIAS_RULE = (
    "An alias is 1 to 64 letters, digits, hyphens, and underscores, starting "
    "with a letter or a digit"
)


def _exact_version(value: object) -> object:
    # Literal[1] alone also accepts True and 1.0, even in strict mode.
    if type(value) is not int or value != 1:
        raise ValueError("Unsupported file version.")
    return value


def _tuple_from_list(value: object) -> object:
    # YAML gives a list; a strict tuple refuses one, and a lax tuple takes a set.
    return tuple(value) if isinstance(value, list) else value


# The format version of every file Scorch writes.
FormatVersion = Annotated[Literal[1], BeforeValidator(_exact_version)]
# A saved channel list: a YAML list of references, kept without repeats.
SavedReferences = Annotated[
    tuple[ChannelReference, ...],
    BeforeValidator(_tuple_from_list),
    Field(strict=True),
    AfterValidator(unique),
]
# How a front end's palette is chosen: for a dark or a light background, or
# from what the terminal says about its background.
type ThemeMode = Literal["auto", "dark", "light"]
# Where a workspace's credentials live: "auto" until the first save chooses
# the OS keychain or the private credentials file beside the configuration.
type CredentialStore = Literal["auto", "keychain", "file"]


class ConfigError(ApplicationError, ValueError):
    """A configuration failure whose message never contains parsed values.

    It is ``invalid_configuration`` unless the refusal names a more specific
    code of the local state, such as ``stale_pins``.
    """

    def __init__(
        self,
        message: str,
        *,
        code: ApplicationCode = "invalid_configuration",
        advice: SettingAdvice | None = None,
    ) -> None:
        super().__init__(message, code=code, advice=advice)


class ConfigModel(BaseModel):
    """The base of the models parsed from Scorch's local files.

    Lax, because YAML needs coercion; a field that must not be coerced says so.
    Nested models are validated again when a parent is built, so a copy made
    without validation cannot reach a saved file.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
        revalidate_instances="always",
    )


# The two saved channel lists of a workspace, which config edits and pins
# cover, and what each holds, as messages name the saved entries.
type ListName = Literal["include", "exclude"]
LISTS = Choice[ListName](ListName).values
LIST_ENTRIES: Mapping[ListName, str] = MappingProxyType(
    {"include": "inclusions", "exclude": "exclusions"}
)
# A setting ``config`` names: a workspace's own lists and credential store,
# or a setting every workspace shares (``SharedKey``): the request timeout,
# and the workspace a command uses when none is named.
type SharedKey = Literal["timeout", "default"]
type ConfigKey = ListName | Literal["credential-store"] | SharedKey


class WorkspaceConfig(ConfigModel):
    """One workspace's portable settings: what to clean and what to protect.

    Credentials and channel pins live in their own local files beside this
    one. An empty list is left out of the file: an absent list is empty, and
    YAML has no one-entry-per-line form for an empty one.
    """

    include: Annotated[SavedReferences, OMIT_FALSY] = ()
    exclude: Annotated[SavedReferences, OMIT_FALSY] = ()

    def of(self, list_name: ListName) -> tuple[ChannelReference, ...]:
        """The saved references of one list."""
        return self.include if list_name == "include" else self.exclude


class ProviderConfig(ConfigModel):
    workspaces: ReadOnlyMap[WorkspaceAlias, WorkspaceConfig] = Field(
        default_factory=empty_map
    )


def _one_provider_per_alias(
    providers: ReadOnlyMap[ProviderName, ProviderConfig],
) -> ReadOnlyMap[ProviderName, ProviderConfig]:
    """``providers``, when no alias is saved under two of them: a workspace
    is selected by its alias alone."""
    aliases = [alias for saved in providers.values() for alias in saved.workspaces]
    if len(aliases) != len(set(aliases)):
        raise ValueError("A workspace alias is saved under several providers.")
    return providers


# The refusal of a workspace whose names or settings are invalid.
INVALID_WORKSPACE = "Invalid provider/workspace name or settings."
SEVERAL_WORKSPACES = (
    "Several workspaces are saved; choose one ('scorch config list' lists them)."
)


class ScorchConfig(ConfigModel):
    """The whole configuration file.

    ``timeout`` is the request timeout every provider and workspace shares. It
    is None until ``config set timeout`` sets it; requests then use
    DEFAULT_TIMEOUT, and nothing is written to the file. ``default`` is the
    workspace a command uses when none is named, until ``config unset
    default``; it may name a workspace no longer saved, which selection then
    refuses. ``theme`` is written by hand; Scorch keeps it when it saves the
    file.
    """

    version: FormatVersion = 1
    default: Annotated[WorkspaceAlias | None, OMIT_NONE] = None
    # Only a configured timeout is written; the default stays implicit.
    timeout: Annotated[Timeout | None, OMIT_NONE] = None
    # The colours of the table views, unless --theme or SCORCH_THEME says.
    theme: Annotated[ThemeMode | None, OMIT_NONE] = None
    # Each alias under one provider only.
    providers: Annotated[
        ReadOnlyMap[ProviderName, ProviderConfig],
        AfterValidator(_one_provider_per_alias),
    ] = Field(default_factory=empty_map)

    @property
    def request_timeout(self) -> float:
        """Seconds to wait for one request: the saved timeout or the default."""
        return DEFAULT_TIMEOUT if self.timeout is None else self.timeout


def workspace_label(provider: ProviderName, workspace: WorkspaceAlias) -> str:
    """A saved workspace as people read it, such as ``slack/work``."""
    return f"{provider}/{workspace}"


class WorkspaceSelection(Record):
    """The workspace a command works on, with its own saved settings."""

    provider: ProviderName
    workspace: WorkspaceAlias
    settings: WorkspaceConfig

    @property
    def label(self) -> str:
        return workspace_label(self.provider, self.workspace)


class WorkspaceFile[RecordT: ConfigModel](ConfigModel):
    """A local file that keeps at most one record per provider and workspace
    alias, such as ``credentials.yaml`` and ``pins.yaml``."""

    version: FormatVersion = 1
    workspaces: ReadOnlyMap[ProviderName, ReadOnlyMap[WorkspaceAlias, RecordT]] = Field(
        default_factory=empty_map
    )

    def record_of(self, selection: WorkspaceSelection) -> RecordT | None:
        """The selected workspace's record; None when it has none."""
        return self.workspaces.get(selection.provider, {}).get(selection.workspace)

    def with_record(self, selection: WorkspaceSelection, record: RecordT) -> Self:
        """This file with ``record`` saved for the selected workspace."""
        aliases = self.workspaces.get(selection.provider, {})
        return type(self)(
            version=self.version,
            workspaces={
                **self.workspaces,
                selection.provider: {**aliases, selection.workspace: record},
            },
        )


CONFIG_FILENAME = "config.yaml"
# The sidecar every read-modify-write of the directory's files locks.
LOCK_FILENAME = ".lock"


def default_config_dir() -> Path:
    """``$XDG_CONFIG_HOME/scorch`` when that is absolute, else ``~/.config/scorch``.

    Without either, such as for an account with no home directory, there is no
    default, and the directory must be given.
    """
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if xdg.is_absolute():
        return xdg / "scorch"
    try:
        return Path.home() / ".config" / "scorch"
    except RuntimeError:
        raise ConfigError(
            "The home directory cannot be determined; choose the configuration "
            "directory.",
            advice=SettingAdvice(give=("config_dir",)),
        ) from None


def config_file(directory: Path) -> Path:
    """The portable settings file in a configuration directory."""
    return directory / CONFIG_FILENAME


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _unique_mapping(loader, node, deep=False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ConfigError(
                "Duplicate keys are not allowed in the YAML configuration."
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping)


# Mode bits that let other users change a path, and that let them use it at all.
CHANGEABLE_BY_OTHERS = 0o022
OPEN_TO_OTHERS = 0o077


def refuse_exposed(
    path: Path,
    *,
    label: str,
    mode_bits: int,
    owner_fix: str,
    exposed_fix: str = "",
) -> None:
    """Refuse ``path``, the ``label`` such as the "pins file", when another
    user owns it or its mode has any of ``mode_bits``; a missing path is fine.

    Like ssh with a private key: a file others can change could change what a
    run deletes, and credentials others can read are exposed. Scorch creates
    its own privately and never changes a mode itself; a copied or hand-made
    one may differ. ``owner_fix`` says what to do about another user's path,
    which a configuration directory of one's own avoids, and ``exposed_fix``
    what else to do after fixing the mode.
    """
    try:
        status = path.stat()
    except FileNotFoundError:
        return
    except OSError:
        raise ConfigError(f"Cannot check who may use the {label}.") from None
    if status.st_uid != os.getuid():
        raise ConfigError(
            f"The {label} belongs to another user; Scorch uses only your own. "
            f"{owner_fix}",
            advice=SettingAdvice(give=("config_dir",)),
        )
    if status.st_mode & mode_bits:
        can = "read or changed" if mode_bits & 0o044 else "changed"
        mode = "600" if mode_bits == OPEN_TO_OTHERS else "go-w"
        where = "it" if path.is_dir() else f"{path.name} in the configuration directory"
        message = (
            f"The {label} can be {can} by other users; run 'chmod {mode}' on "
            f"{where}, then try again."
        )
        raise ConfigError(f"{message} {exposed_fix}".rstrip())


def check_shared(path: Path, *, label: str) -> None:
    """Refuse the configuration directory, or a file in it that holds no
    credentials, when another user owns it or others can change it."""
    refuse_exposed(
        path,
        label=label,
        mode_bits=CHANGEABLE_BY_OTHERS,
        owner_fix="Choose a configuration directory of your own.",
    )


def unreadable(label: str) -> ConfigError:
    """The refusal of a local file, such as the ``credentials file``, that
    exists but cannot be read."""
    return ConfigError(f"Cannot read the YAML {label}.")


def _read_yaml_mapping(path: Path, *, label: str, invalid: str) -> dict | None:
    """Read a private YAML mapping: None when absent, sanitized errors otherwise."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None
    except OSError, UnicodeError:
        raise unreadable(label) from None
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - A SafeLoader that also refuses duplicate keys.
    except ConfigError:
        raise
    except yaml.YAMLError, TypeError, ValueError, RecursionError:
        # Unhashable or malformed keys surface as TypeError/ValueError.
        raise ConfigError(invalid) from None
    if not isinstance(data, dict):
        raise ConfigError(f"{label[:1].upper()}{label[1:]} must be a YAML mapping.")
    return data


def load_yaml_model[Model: ConfigModel](
    path: Path,
    model: type[Model],
    *,
    label: str,
    invalid: str,
    strict: bool | None = None,
) -> Model | None:
    """The local file at ``path`` parsed into ``model``; None when it is absent.

    The directory and the file are refused first when others can change them
    or another user owns them. Every failure is a ``ConfigError`` that names
    the file by ``label``, and a file that does not fit the model is refused
    with ``invalid``. ``strict`` overrides the model's strictness, as for a
    file whose nested records are strict but that YAML can only hold as text.
    """
    check_shared(path.parent, label="configuration directory")
    check_shared(path, label=label)
    data = _read_yaml_mapping(path, label=label, invalid=invalid)
    if data is None:
        return None
    try:
        return model.model_validate(data, strict=strict)
    except ValidationError, TypeError, ValueError:
        raise ConfigError(invalid) from None


_INVALID_CONFIGURATION = (
    "Invalid YAML configuration; check for unknown or misspelled keys, the "
    "version, provider and workspace names, each alias under one provider "
    "only, the include and exclude lists, "
    "positive timeouts, and the theme (auto, dark, or light)."
)


def load_config(path: Path, *, missing_ok: bool = False) -> ScorchConfig:
    config = load_yaml_model(
        path, ScorchConfig, label="configuration", invalid=_INVALID_CONFIGURATION
    )
    if config is not None:
        return config
    if missing_ok:
        return ScorchConfig()
    raise ConfigError(
        f"Configuration file not found; run {SIGN_IN} to add a workspace."
    )


# Held locks of this process, by lock file: nested holders (a renewal's
# compare-and-save around a save of the sign-in, or config moving the
# credentials while it saves config.yaml) must not wait on themselves. Module
# state, because the lock is the process's own resource.
_held: dict[Path, int] = {}
_held_guard = threading.RLock()

# Who is told that another command holds the directory's lock and this one
# waits: the front end's callback, or nobody. Context-local, as the
# providers' observers are, so a front end scopes it to its own work.
_lock_waits: ContextVar[Callable[[], None] | None] = ContextVar(
    "lock_waits", default=None
)

# What lets a stop end a wait on something outside this process, another
# command's hold on the directory's lock or the OS keychain, which may wait
# for its user to unlock it: the front end's scope, entered around each such
# wait, or nothing. The thread is blocked in the call, so a stop that only
# cancels a task, as an event loop's does, would wait as long.
_stoppable_waits: ContextVar[Callable[[], AbstractContextManager[object]] | None] = (
    ContextVar("stoppable_waits", default=None)
)


@contextmanager
def _holding[T](slot: ContextVar[T], value: T) -> Generator[None]:
    """``slot`` holds ``value`` within this scope."""
    token = slot.set(value)
    try:
        yield
    finally:
        slot.reset(token)


def observe_lock_waits(
    callback: Callable[[], None] | None,
) -> AbstractContextManager[None]:
    """Call ``callback`` whenever a lock is held elsewhere and is waited for,
    within this scope; None tells nobody."""
    return _holding(_lock_waits, callback)


def stoppable_waits(
    scope: Callable[[], AbstractContextManager[object]] | None,
) -> AbstractContextManager[None]:
    """Enter ``scope`` around each wait on another command's lock or on the
    OS keychain within this scope, so that a stop can end it; None lets each
    wait end by itself, as a save that must not be lost does."""
    return _holding(_stoppable_waits, scope)


@contextmanager
def outside_wait() -> Generator[None]:
    """The scope of one wait on something outside this process, which a stop
    may end where the front end lets it."""
    scope = _stoppable_waits.get()
    with nullcontext() if scope is None else scope():
        yield


_OTHER_DIRECTORY = SettingAdvice(give=("config_dir",))
_LOCK_UNAVAILABLE = (
    "Cannot lock the configuration directory; its file system may not support "
    "locks. Choose a local directory."
)


@contextmanager
def directory_lock(config_dir: Path) -> Generator[None]:
    """Hold the configuration directory's lock; reentrant within this process.

    Every read-modify-write of config.yaml, credentials.yaml, or pins.yaml
    holds it, so concurrent commands cannot write back files they read before
    another committed. The kernel frees it if the process dies. Hold it around
    a load and the save that depends on it, never across a network call or a
    prompt. Keychain calls can still show the backend's own unlock or access
    dialog while it is held, so a waiting command says what it is waiting for.
    """
    path = (config_dir / LOCK_FILENAME).absolute()
    with _held_guard:
        if path in _held:
            _held[path] += 1
            try:
                yield
            finally:
                _held[path] -= 1
            return
        try:
            config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(
                path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
            )
        except OSError:
            raise ConfigError("Cannot lock the configuration directory.") from None
        try:
            _acquire(descriptor)
            _held[path] = 1
            try:
                yield
            finally:
                del _held[path]
        finally:
            os.close(descriptor)


def _acquire(descriptor: int) -> None:
    """Take the lock; tell the observer when another command holds it."""
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        pass
    except OSError:
        raise ConfigError(_LOCK_UNAVAILABLE, advice=_OTHER_DIRECTORY) from None
    else:
        return
    with outside_wait():
        waiting = _lock_waits.get()
        if waiting is not None:
            waiting()
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError:
            raise ConfigError(_LOCK_UNAVAILABLE, advice=_OTHER_DIRECTORY) from None


def sync_directory(path: Path) -> None:
    """Persist a directory's entries."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def save_config(path: Path, config: ScorchConfig) -> None:
    """Atomically replace the private configuration file.

    The YAML is normalized on save; comments are not preserved. A symlinked
    ``config.yaml`` is written through to its target, so a file tracked in a
    dotfiles repository stays linked. The local files beside it are not.
    """
    try:
        # Validated once more as a whole: a copy made without validation
        # anywhere inside it must not reach the file.
        config = ScorchConfig.model_validate(config)
    except ValidationError:
        raise ConfigError("Cannot safely write the YAML configuration.") from None
    target = path.resolve() if path.is_symlink() else path
    write_private_yaml(target, config.model_dump(mode="json"), label="configuration")


def write_private_yaml(path: Path, payload: dict, *, label: str) -> None:
    """Write a 0600 YAML file by atomic replacement and sync its directory entry."""
    try:
        text = yaml.safe_dump(payload, allow_unicode=True, sort_keys=False)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_atomically(path, text, prefix=".scorch-", suffix=".yaml")
    except OSError, yaml.YAMLError, ValueError:
        raise ConfigError(
            f"Cannot safely write the YAML {label}; no credentials were printed."
        ) from None


def write_private_atomically(
    path: Path, text: str, *, prefix: str, suffix: str = ""
) -> None:
    """Replace ``path`` with a 0600 UTF-8 file, then sync its directory entry.

    The parent directory must already exist. Errors are raised unchanged, so
    callers decide how to sanitize them; a failed directory sync fails after
    the replacement.
    """
    temporary: Path | None = None
    try:
        descriptor, filename = tempfile.mkstemp(
            prefix=prefix, suffix=suffix, dir=path.parent
        )
        temporary = Path(filename)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        if temporary is not None:
            # A failed cleanup must not replace the write error, which callers
            # sanitize. Any leftover temporary file is private.
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def matching_workspaces(
    config: ScorchConfig, workspace: str | None
) -> tuple[WorkspaceSelection, ...]:
    """The saved workspace the alias ``workspace`` names, at most one, or without
    it every saved one; in file order."""
    return tuple(
        WorkspaceSelection(
            provider=provider_name,
            workspace=name,
            settings=settings,
        )
        for provider_name, provider_config in config.providers.items()
        for name, settings in provider_config.workspaces.items()
        if workspace is None or workspace == name
    )


# The refusal of a workspace that is not saved.
NO_SUCH_WORKSPACE = (
    f"No matching workspace; run {SIGN_IN} to add one, or check the workspace's "
    "alias against 'scorch config list'."
)


# What a refusal that a workspace named for the command answers advises.
_NAME_WORKSPACE = SettingAdvice(give=("workspace",))

# The refusal of a default being saved that names no saved workspace.
DEFAULT_UNKNOWN = (
    "No workspace is saved under that alias; only a saved one can be the "
    "default, and 'scorch config list' lists them."
)
# The refusal of a saved default that names no saved workspace; never a
# fall-through to another workspace.
DEFAULT_NOT_SAVED = (
    "The default workspace is no longer saved; choose another with 'scorch "
    "config set default ALIAS', or name one for this command."
)


def named_workspace(config: ScorchConfig, workspace: str | None) -> str | None:
    """The alias ``workspace`` names, else the saved default, which must be
    saved; None when neither names one."""
    if workspace is not None or config.default is None:
        return workspace
    if not matching_workspaces(config, config.default):
        raise ConfigError(DEFAULT_NOT_SAVED, advice=_NAME_WORKSPACE)
    return config.default


def select_workspace(config: ScorchConfig, workspace: str | None) -> WorkspaceSelection:
    """The saved workspace the alias ``workspace`` names, else the saved default, else
    the only one saved."""
    matches = matching_workspaces(config, named_workspace(config, workspace))
    if not matches:
        raise ConfigError(NO_SUCH_WORKSPACE)
    if len(matches) != 1:
        raise ConfigError(SEVERAL_WORKSPACES, advice=_NAME_WORKSPACE)
    return matches[0]


def saved_workspace(config_dir: Path, workspace: str | None) -> WorkspaceSelection:
    """The workspace ``config.yaml`` in ``config_dir`` saves for ``workspace``,
    as ``select_workspace`` chooses it."""
    return select_workspace(load_config(config_file(config_dir)), workspace)


def workspace_settings(
    config: ScorchConfig, provider: ProviderName, workspace: WorkspaceAlias
) -> WorkspaceConfig:
    """One workspace's saved settings; empty ones for a workspace not saved yet."""
    saved = config.providers.get(provider)
    if saved is None:
        return WorkspaceConfig()
    return saved.workspaces.get(workspace, WorkspaceConfig())


def upsert_workspace(
    config: ScorchConfig,
    provider: ProviderName,
    workspace: WorkspaceAlias,
    *,
    settings: WorkspaceConfig,
) -> ScorchConfig:
    """``config`` with one workspace's settings added or replaced."""
    saved = config.providers.get(provider)
    workspaces = {} if saved is None else dict(saved.workspaces)
    workspaces[workspace] = settings
    try:
        return ScorchConfig(
            version=config.version,
            default=config.default,
            timeout=config.timeout,
            theme=config.theme,
            providers={
                **config.providers,
                provider: ProviderConfig(workspaces=workspaces),
            },
        )
    except ValidationError:
        raise ConfigError(INVALID_WORKSPACE) from None
