"""The cleanup commands' test workspace: files on disk and a fake service.

The CLI tests run the real commands against a configuration directory under
the test's temporary directory and against the engine tests' fake provider,
registered as ``fake`` (``tests/support/fake.py``). Its factory checks the
credentials it is given before handing the provider out, as a real factory's
local checks do.
"""

from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from types import MappingProxyType
from typing import Literal, overload

import pytest
import yaml
from rich.console import Console
from typer.testing import Result

from scorch.application.pins import WorkspacePins, load_pins
from scorch.cli.subjects import subject_named
from scorch.models import Record
from scorch.providers import registry
from scorch.providers.base import ChatProvider
from scorch.providers.events import (
    ObserverFailure,
    ResolvedScope,
    notify_scope,
    per_channel,
)
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    ChannelReference,
    DeleteOutcome,
    File,
    FileShare,
    Identity,
    Limitation,
    Message,
    ProviderName,
    Reaction,
    TimeBounds,
)
from tests.support import items
from tests.support.cli_harness import (
    CliHarness,
    TtyStream,
    assert_error,
    forbid_provider_requests,
    use_consoles,
)
from tests.support.fake import FAKE, check_credentials, register_fake
from tests.support.items import GENERAL, LABELLED_ME
from tests.support.providers import (
    Call,
    CoreProvider,
    ExclusionResolving,
    FakeProvider,
    FileDeleting,
    FileListing,
    FileShareRemoving,
    InclusionMatching,
    Item,
    LiteralResolving,
    MessageDeleting,
    MessageRedacting,
    ReactionListing,
    ReactionRemoving,
    ScheduledDeleting,
    ScheduledListing,
    deletion,
    file_deletion,
    reaction_removal,
    share_removal,
)
from tests.support.registry import build_registration
from tests.support.secrets import (
    COOKIE,
    MESSAGE_TEXT,
    OTHER_TOKEN,
    PRIVATE_FILE_NAME,
    REACTED_TEXT,
    TOKEN,
    assert_private,
)
from tests.support.setup import selection_of

CREATED_AT = datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
# Relative to the temporary directory each CLI test runs in.
CONFIG_DIR = Path("xdg/scorch")
CONFIG_PATH = CONFIG_DIR / "config.yaml"
CREDENTIALS_PATH = CONFIG_DIR / "credentials.yaml"
PINS_PATH = CONFIG_DIR / "pins.yaml"

PROTECTED = Channel(id="C9", name="protected")
# How the pinning fake resolves each reference; None marks a dynamic entry.
RESOLUTION: Mapping[str, Channel | None] = {
    "room/general": GENERAL,
    "general": GENERAL,
    "C1": GENERAL,
    "C0123456789": Channel(id="C0123456789", name="announcements"),
    "C9": PROTECTED,
    "project-*": None,
    "set:archived": None,
}


# A limitation like a platform's unreported file shares, so the CLI's file plans
# show a declared one at the plan, in JSON, and where deletion is confirmed.
UNREPORTED_SHARES = Limitation(
    code="unreported_shares",
    message="Some shares are not reported; deleting a file removes it from them too",
    subjects=frozenset({"files"}),
    at_confirmation=True,
)


class _FileSharing(FileListing, FileShareRemoving, ExclusionResolving):
    """Lists files, takes them out of channels, resolves exclusions, and
    declares ``UNREPORTED_SHARES``."""

    limitations: tuple[Limitation, ...] = (UNREPORTED_SHARES,)


class _FileCleanup(_FileSharing, FileDeleting):
    """Also deletes files."""


class _ReactionCleanup(ReactionListing, ReactionRemoving):
    """Lists and removes reactions."""


class CleanupProvider(
    MessageDeleting,
    ScheduledListing,
    ScheduledDeleting,
    _FileCleanup,
    _ReactionCleanup,
    InclusionMatching,
):
    """Deletes messages, scheduled ones too, and files, takes files out of
    channels, removes reactions, resolves exclusions, says which inclusion
    selected each channel, and declares ``UNREPORTED_SHARES``."""


class _NoMessageDeletion(FakeProvider, _FileCleanup, _ReactionCleanup):
    """The cleanup fake, listing messages without deleting them."""


class _NoFileDeletion(MessageDeleting, _FileSharing, _ReactionCleanup):
    """The cleanup fake, listing files without deleting them."""


class _NoReactionRemoval(MessageDeleting, _FileCleanup, ReactionListing):
    """The cleanup fake, listing reactions without removing them."""


# The cleanup fake without each command's own change, by the command's name.
WITHOUT_CHANGE: Mapping[str, type[FakeProvider]] = MappingProxyType(
    {
        "messages": _NoMessageDeletion,
        "files": _NoFileDeletion,
        "reactions": _NoReactionRemoval,
    }
)


class ExpandingSelectors(FakeProvider):
    """Resolves selectors as a platform would, for tests of selector handling.

    ``set:public_channels`` selects every channel and a ``*`` pattern matches
    channel names; any other reference is an ID or a name. Exclusions are
    read the same way and subtracted. Calls are recorded as by ``FakeProvider``.
    """

    def selects(self, channel: Channel, reference: ChannelReference) -> bool:
        return reference in ("set:public_channels", channel.id) or fnmatchcase(
            channel.name, reference
        )


class RedactingCleanupProvider(CleanupProvider, MessageRedacting):
    """The cleanup fake that can also redact messages."""


class PinningProvider(CleanupProvider, LiteralResolving):
    """The cleanup fake that can also pin channel references."""


class ReportingProvider(PinningProvider):
    """Reports its scope, two channels taken out by exclusions among them,
    and reads its channels one at a time, as a real provider's discovery
    does."""

    async def resolve_channels(
        self,
        include: Sequence[ChannelReference],
        *,
        exclude: Sequence[ChannelReference],
    ) -> list[Channel]:
        channels = await super().resolve_channels(include, exclude=exclude)
        notify_scope(ResolvedScope(channels=len(channels), excluded=2))
        return channels

    async def list_messages(
        self,
        identity: Identity,
        channels: Sequence[Channel],
        *,
        bounds: TimeBounds = ALL_DATES,
    ) -> list[Message]:
        async def nothing(channel: Channel) -> list[Message]:
            return []

        await per_channel(channels, nothing, step="search")
        return await super().list_messages(identity, channels, bounds=bounds)


def message(
    index: int | str,
    *,
    text: str = MESSAGE_TEXT,
    channel: str = "C1",
    created_at: datetime = CREATED_AT,
    scheduled: bool = False,
) -> Message:
    """Alice's message ``opaque:<index>/α`` in general; ``scheduled`` makes
    it one she scheduled to be sent at ``created_at``."""
    return items.message(
        f"opaque:{index}/α",
        channel,
        author=LABELLED_ME.user_id,
        created_at=created_at,
        text=text,
        scheduled=scheduled,
    )


def file(
    identifier: str,
    *channels: str,
    deletable: bool = True,
    day: int = 14,
    name: str = PRIVATE_FILE_NAME,
    created_at: datetime | None = None,
    hidden_shares: int | None = None,
    unsent_shares: int = 0,
    unsent_to: tuple[str, ...] = (),
    held: bool = False,
) -> File:
    """One of Alice's PDF uploads, shared in ``channels`` (none: orphaned),
    its ``unsent_shares`` to be sent to ``unsent_to`` as far as known.

    It was uploaded on November ``day``, 2023, unless ``created_at`` says when.
    """
    return items.file(
        identifier,
        *channels,
        owner=LABELLED_ME.user_id,
        deletable=deletable,
        created_at=created_at or datetime(2023, 11, day, 22, 13, 20, tzinfo=UTC),
        file_type="pdf",
        size=2048,
        name=name,
        hidden_shares=hidden_shares,
        unsent_shares=unsent_shares,
        unsent_to=unsent_to,
        held=held,
    )


def reaction(
    message_id: str,
    name: str = "fire",
    *,
    channel: str = "C1",
    text: str = REACTED_TEXT,
    created_at: datetime = CREATED_AT,
) -> Reaction:
    """Alice's ``name`` reaction on a message in ``channel``."""
    return items.reaction(
        message_id,
        name,
        channel=channel,
        user=LABELLED_ME.user_id,
        created_at=created_at,
        text=text,
    )


class CommandSubject(Record):
    """One cleanup command, for the tests of behaviour all three share.

    Its items are Alice's, in general (C1), keyed by a short name: a
    message's or file's ID, the reacted message's ID.
    """

    name: Literal["messages", "files", "reactions"]
    # The subcommand that makes a change, the word that confirms it, the cap
    # option, and its variable.
    change: str
    confirm: str
    cap_flag: str
    cap_envvar: str
    # What the cap counts, as its refusal names it.
    capped: str
    # The label of the result's count of changed items, as the table shows it.
    done_label: str

    def item(
        self, key: str, created_at: datetime = CREATED_AT, *, channel: str = "C1"
    ) -> Item:
        """An eligible item of this subject in ``channel``, made at ``created_at``."""
        if self.name == "messages":
            return message(key, created_at=created_at, channel=channel)
        if self.name == "files":
            return file(key, channel, created_at=created_at)
        return reaction(key, created_at=created_at, channel=channel)

    def stock(self, provider: FakeProvider, items: Iterable[Item]) -> None:
        """Make ``items`` the provider's whole history of this subject."""
        items = list(items)
        if self.name == "messages":
            provider.messages = [item for item in items if isinstance(item, Message)]
        elif self.name == "files":
            provider.files = [item for item in items if isinstance(item, File)]
        else:
            provider.reactions = [item for item in items if isinstance(item, Reaction)]

    def stock_keys(self, provider: FakeProvider, *keys: str) -> list[Item]:
        """Stock one item per key, created at ``CREATED_AT``; returns them."""
        items = [self.item(key) for key in keys]
        self.stock(provider, items)
        return items

    def change_of(self, item: Item) -> Call:
        """The provider call that changes ``item``; a key for ``replies``."""
        match item:
            case Message():
                return deletion(item.id)
            case File():
                return file_deletion(item.id)
            case FileShare():
                return share_removal(item.file.id, item.message.message_id)
            case Reaction():
                return reaction_removal(item.message_id, item.name)

    def key(self, item: Item) -> str:
        """The ID the report and the provider's calls name ``item`` by."""
        match item:
            case Reaction():
                return item.message_id
            case FileShare():
                return item.file.id
            case Message() | File():
                return item.id

    def line(self, *flags: str, apply: bool = False) -> list[str]:
        """The arguments of a preview, or with ``apply`` of a change that
        asks nothing, then ``flags``."""
        if apply:
            return [self.name, self.change, "--no-confirm", *flags]
        return [self.name, self.change, "--preview", *flags]

    def planned_ids(self, document: Mapping[str, object]) -> list[str]:
        """The item IDs a JSON plan lists; messages are listed with --verbose."""
        entries = document[self.name]
        assert isinstance(entries, list)
        field = "id" if self.name == "files" else "message_id"
        return [entry[field] for entry in entries]


COMMANDS = (
    CommandSubject(
        name="messages",
        change="delete",
        confirm="DELETE",
        cap_flag="--max-messages",
        cap_envvar="SCORCH_MAX_MESSAGES",
        capped="eligible messages",
        done_label="Deleted",
    ),
    CommandSubject(
        name="files",
        change="delete",
        confirm="DELETE",
        cap_flag="--max-files",
        cap_envvar="SCORCH_MAX_FILES",
        capped="files to delete and shares to take out",
        done_label="Deleted",
    ),
    CommandSubject(
        name="reactions",
        change="remove",
        confirm="REMOVE",
        cap_flag="--max-reactions",
        cap_envvar="SCORCH_MAX_REACTIONS",
        capped="eligible reactions",
        done_label="Removed",
    ),
)
MESSAGES, FILES, REACTIONS = COMMANDS
# Runs a test once per cleanup command, as its ``command`` argument.
every_command = pytest.mark.parametrize(
    "command", COMMANDS, ids=[command.name for command in COMMANDS]
)


def assert_unexpected_error(
    result: Result, output_format: str, *, command: CommandSubject, error_type: str
) -> None:
    """``command`` failed with an ``error_type`` it did not expect, named by
    its type only, with nothing on stdout in the table view and nothing
    private anywhere."""
    label = subject_named(command.name).label
    message = f"{label} failed due to an unexpected error ({error_type})."
    assert_error(result, output_format, code="unexpected_error", message=message)
    if output_format != "json":
        assert result.stdout == ""
    assert_private(result)


def changed(provider: FakeProvider) -> list[str | None]:
    """The IDs of the items the provider was asked to change, in order."""
    return [call.target for call in provider.changes]


def apply_change(
    cli: CliHarness,
    command: CommandSubject,
    *flags: str,
    output_format: str | None = None,
) -> Result:
    """Run ``command``'s change with ``--no-confirm``, so nothing prompts."""
    return cli.run(*command.line(*flags, apply=True), output_format=output_format)


async def observer_failed() -> DeleteOutcome:
    """A reply whose rate-limit observer failed before the request was sent."""
    raise ObserverFailure(ValueError(f"{TOKEN} {MESSAGE_TEXT}"))


@overload
def workspace_provider() -> CleanupProvider: ...
@overload
def workspace_provider[P: CoreProvider](kind: type[P]) -> P: ...
def workspace_provider(
    kind: type[CoreProvider] = CleanupProvider,
) -> CoreProvider:
    """Alice's workspace: general with two of her messages."""
    provider = kind(
        identity=LABELLED_ME, channels=(GENERAL,), messages=(message(1), message(2))
    )
    provider.resolution = dict(RESOLUTION)
    return provider


def _protect_c9(provider: CleanupProvider) -> None:
    provider.channels.append(PROTECTED)
    merge_workspace_settings(include=["C1"], exclude=["C9"])


def add_files(provider: CleanupProvider) -> None:
    """Four files in scope C1 with C9 protected: one shared into C9, one not
    deletable, one orphaned."""
    provider.files = [
        file("F1", "C1"),
        file("F2", "C1", "C9"),
        file("F3", "C1", deletable=False),
        file("F4"),
    ]
    _protect_c9(provider)


def add_reactions(provider: CleanupProvider) -> None:
    """Two reactions on one message in scope C1, one in protected channel C9."""
    provider.reactions = [
        reaction("1.0"),
        reaction("1.0", "tada"),
        reaction("2.0", channel="C9"),
    ]
    _protect_c9(provider)


class FactoryCall(Record):
    """What the CLI built one provider with."""

    credentials: Mapping[str, str]
    timeout: float


type FactoryCheck = Callable[[Mapping[str, str], float], object]


class Served[P: ChatProvider]:
    """A fake provider handed out by a registered factory, and what the CLI did
    with it.

    Every factory call runs ``check``, standing in for a factory's local
    checks, is recorded in ``calls``, and hands out ``provider`` in a context
    of its own; ``opened`` and ``closed`` count those contexts. ``on_exit``
    runs as a context closes, after it counted; it may raise, as a failed
    teardown does.
    """

    def __init__(self, provider: P, *, check: FactoryCheck | None = None) -> None:
        self.provider = provider
        self.calls: list[FactoryCall] = []
        self.opened = 0
        self.closed = 0
        self.on_exit: Callable[[], Awaitable[None]] | None = None
        self._check = check

    def factory(
        self, credentials: Mapping[str, str], timeout: float
    ) -> AbstractAsyncContextManager[ChatProvider]:
        if self._check is not None:
            self._check(credentials, timeout)
        self.calls.append(FactoryCall(credentials=credentials, timeout=timeout))
        return self._context()

    @asynccontextmanager
    async def _context(self) -> AsyncGenerator[ChatProvider]:
        self.opened += 1
        try:
            yield self.provider
        finally:
            self.closed += 1
            if self.on_exit is not None:
                await self.on_exit()


def assert_untouched[P: FakeProvider](served: Served[P]) -> None:
    """No provider was built, so none was opened or asked anything."""
    assert served.calls == []
    assert served.opened == 0
    assert served.provider.log == []


def serve[P: ChatProvider](provider: P) -> Served[P]:
    """Register ``provider`` as ``fake``, behind the fake's credential checks;
    only inside ``isolated_registry``."""
    served = Served(provider, check=check_credentials)
    register_fake(served.factory, provider_class=type(provider))
    return served


def serve_as[P: FakeProvider](
    name: ProviderName, provider: P, *, check: FactoryCheck | None = None
) -> Served[P]:
    """Register ``provider`` as a provider of its own, named ``name``, with
    no metadata and only ``check``; only inside ``isolated_registry``."""
    provider.name = name
    served = Served(provider, check=check)
    registry.register_provider(
        build_registration(name, type(provider), factory=served.factory)
    )
    return served


def update_yaml(path: Path, update: Callable[[dict], None]) -> None:
    """Change a YAML file's data in place, writing it privately."""
    data = (
        yaml.safe_load(path.read_text(encoding="utf-8"))
        if path.exists()
        else {"version": 1}
    )
    update(data)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    # Scorch refuses a credentials file others can read; write it as auth does.
    path.chmod(0o600)


_UNSET = object()


def merge_workspace_settings(
    *,
    provider: str = FAKE,
    workspace: str = "work",
    credentials: object = _UNSET,
    account: Mapping[str, str] | None = None,
    method: str = "token",
    **settings: object,
) -> None:
    """Update config.yaml settings; ``credentials`` goes to credentials.yaml.

    ``credentials`` are the provider's own values, written as a file-store
    sign-in as is, malformed ones included; ``account`` is its recorded IDs.
    """

    def update(data: dict) -> None:
        workspaces = data.setdefault("providers", {}).setdefault(
            provider, {"workspaces": {}}
        )["workspaces"]
        workspaces.setdefault(workspace, {}).update(settings)

    update_yaml(CONFIG_PATH, update)
    if credentials is not _UNSET:
        sign_in: dict[str, object] = {"method": method, "credentials": credentials}
        if account is not None:
            sign_in["account"] = dict(account)
        _write_record(provider, workspace, {"store": "file", "sign_in": sign_in})


def save_remote_workspace(include: Sequence[str], exclude: Sequence[str] = ()) -> None:
    """Save the ``remote`` workspace of a provider registered as ``custom``,
    signed in with an API key, selecting ``include`` without ``exclude``."""
    merge_workspace_settings(
        provider="custom",
        workspace="remote",
        credentials={"api_key": TOKEN},
        include=list(include),
        exclude=list(exclude),
    )


def _write_record(provider: str, workspace: str, record: Mapping[str, object]) -> None:
    """Write one raw credential record into credentials.yaml."""

    def update(data: dict) -> None:
        data.setdefault("workspaces", {}).setdefault(provider, {})[workspace] = dict(
            record
        )

    update_yaml(CREDENTIALS_PATH, update)


def write_pins(
    include: Mapping[str, str] | None = None,
    exclude: Mapping[str, str] | None = None,
    *,
    workspace_id: str = LABELLED_ME.workspace_id,
    provider: str = FAKE,
    workspace: str = "work",
    dynamic: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """Write one workspace's pins.yaml record: reference -> channel ID per list,
    and, unless ``dynamic`` is None, the sets and patterns an older ``pin``
    recorded."""

    def update(data: dict) -> None:
        record = {
            "workspace_id": workspace_id,
            "include": dict(include or {}),
            "exclude": dict(exclude or {}),
        }
        if dynamic is not None:
            record["dynamic"] = {key: list(value) for key, value in dynamic.items()}
        data.setdefault("workspaces", {}).setdefault(provider, {})[workspace] = record

    update_yaml(PINS_PATH, update)


def write_cleanup_config() -> None:
    """Two signed-in workspaces of the fake: ``work`` (general) and ``personal``."""
    CONFIG_DIR.mkdir(parents=True)
    update_yaml(CONFIG_PATH, lambda data: data.update(timeout=30))
    merge_workspace_settings(
        credentials={"token": TOKEN, "cookie": COOKIE},
        include=["room/general", "C0123456789", "general", "room/general"],
    )
    merge_workspace_settings(
        workspace="personal",
        credentials={"token": OTHER_TOKEN},
        include=["private-room"],
    )


def saved_pins(workspace: str = "work") -> WorkspacePins | None:
    """One workspace's pins.yaml record; None without one."""
    return load_pins(CONFIG_DIR, selection_of(CONFIG_DIR, workspace))


@pytest.fixture
def workspace_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliHarness:
    """The CLI in a temporary directory holding ``write_cleanup_config``'s files.

    Output goes to 80-column consoles without colour unless a run sets a width.
    """
    # Rich captures COLUMNS at construction, independently of CliRunner's width.
    monkeypatch.setenv("COLUMNS", "80")
    output = Console(width=80, force_terminal=False, color_system=None)
    errors = Console(
        stderr=True,
        width=80,
        force_terminal=False,
        color_system=None,
        markup=False,
        highlight=False,
    )
    use_consoles(monkeypatch, output=output, errors=errors)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_cleanup_config()
    return CliHarness(monkeypatch, consoles=(output, errors))


# The cleanup and pin suites' conftests take these and ``workspace_cli``, and
# each defines the ``provider`` fixture ``served`` registers.
@pytest.fixture
def tty_errors(
    workspace_cli: CliHarness, xterm_environment: None, monkeypatch: pytest.MonkeyPatch
) -> TtyStream:
    """Standard error as a 120-column terminal, where the progress line is drawn.

    The plan and the prompt go there too; read it with ``Text.from_ansi``.
    """
    stream = TtyStream()
    errors = Console(file=stream, force_terminal=True, color_system=None, width=120)
    use_consoles(monkeypatch, errors=errors)
    return stream


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    forbid_provider_requests(monkeypatch, "CLI tests must not send network requests")


@pytest.fixture
def served(
    isolated_registry: None, provider: CleanupProvider
) -> Served[CleanupProvider]:
    """The suite's ``provider`` fixture registered as ``fake``."""
    return serve(provider)
