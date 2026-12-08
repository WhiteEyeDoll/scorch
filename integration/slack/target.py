"""The live suite's Slack workspace: a disposable one, selected by its alias.

The target owns the connection to the workspace and the operations the suite
needs around Scorch itself: creating, renaming, and archiving channels,
seeding them through ``integration.slack.seeding``, reading what remains, and running
the ``scorch`` CLI against the alias in the suite's own configuration
directory.
"""

import asyncio
import os
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path

from pydantic import JsonValue, StrictBool, StrictStr
from slack_sdk.web.async_client import AsyncWebClient
from typer.testing import CliRunner

from integration import directory
from integration.slack.seeding import (
    ChannelCount,
    Connect,
    Manifest,
    ManifestData,
    SeedPlan,
    SlackSeeder,
    Upload,
    connect,
    post_items,
)
from integration.support import LiveRun, scorch_variables
from scorch.cleanup.models import CleanupResult
from scorch.cli.authentication import check_identity, prepare_sign_in
from scorch.cli.config import (
    ConfigError,
    WorkspaceSelection,
    config_file,
    load_config,
    select_workspace,
)
from scorch.cli.credentials import SignIn
from scorch.cli.main import app
from scorch.cli.reports import (
    CleanupReport,
    CodedMessage,
    ErrorDocument,
    PinReport,
    SetupReport,
)
from scorch.errors import ProviderError
from scorch.models import Array, Record
from scorch.providers.models import Identity
from scorch.providers.slack.boundary import ok_response, read
from scorch.providers.slack.errors import FILE_GONE
from scorch.providers.slack.files import FilePage, FileRecord
from scorch.providers.slack.history import HistoryPage, HistoryWindow, history_pages
from scorch.providers.slack.identity import get_identity
from scorch.providers.slack.pages import numbered_pages
from scorch.providers.slack.payloads import (
    ChannelId,
    Count,
    FileId,
    SlackPayload,
    SlackTimestamp,
    UserId,
)
from scorch.providers.slack.registration import needs_cookie

# Definitive conversations.rename refusals that leave the channel unchanged.
_RENAME_REFUSALS = frozenset(
    {"not_authorized", "restricted_action", "user_is_restricted", "missing_scope"}
)


# Numbered messages only.
NOTHING_ELSE = SeedPlan()


class _Reaction(SlackPayload):
    name: StrictStr
    users: Array[StrictStr] = ()


class Row(SlackPayload):
    """A message read back from a channel: the fields the live tests compare."""

    ts: SlackTimestamp
    user: StrictStr | None = None
    text: StrictStr | None = None
    blocks: JsonValue = None
    attachments: JsonValue = None
    reactions: Array[_Reaction] = ()
    reply_count: Count = 0


class _NewChannel(SlackPayload):
    id: ChannelId


class _UploadedFile(SlackPayload):
    id: FileId


class _Uploaded(SlackPayload):
    files: Array[_UploadedFile]


class _SharedFile(SlackPayload):
    file: FileRecord


class _Created(SlackPayload):
    channel: _NewChannel


class _Person(SlackPayload):
    id: UserId
    deleted: StrictBool = False
    is_bot: StrictBool = False


class _People(SlackPayload):
    members: Array[_Person]


class CliRun(Record):
    """One run of the CLI in JSON mode: its exit code and the text it printed.

    Each reader parses the text into the CLI's own model of that document, as a
    JSON consumer would, so a document outside the contract fails the test
    that reads it. The repr shows the text, for assertion messages.
    """

    exit_code: int
    stdout: str

    def report(self) -> CleanupReport:
        """A cleanup command's plan report."""
        return CleanupReport.model_validate_json(self.stdout)

    def result(self) -> CleanupResult:
        """The outcomes in a cleanup report, which an applied run must have."""
        result = self.report().result
        assert result is not None, self
        return result

    def setup(self) -> SetupReport:
        """The report of ``config``, ``auth``, or ``auth --check``."""
        return SetupReport.model_validate_json(self.stdout)

    def pin(self) -> PinReport:
        """The report of ``pin``."""
        return PinReport.model_validate_json(self.stdout)

    def error(self) -> CodedMessage:
        """The error of a run that failed without a report."""
        return ErrorDocument.model_validate_json(self.stdout).error

    def omits(self, key: str) -> bool:
        """Whether no object in the document has ``key``, at any depth.

        A parsed model cannot tell an omitted field from its default, and the
        JSON contract leaves empty fields out. A string value cannot match: its
        quotes are escaped.
        """
        return f'"{key}":' not in self.stdout


def _renewal_near(sign_in: SignIn) -> bool:
    """Whether a renewing sign-in may be due within the next few minutes.

    Only decides when to ask; the provider's renewal hook decides whether to
    renew, so this margin is deliberately wider than its own.
    """
    if sign_in.method != "browser" or sign_in.expires_at is None:
        return False
    return sign_in.expires_at.timestamp() < time.time() + 900


class SlackTarget:
    """The workspace behind one alias, for the length of one run.

    The run holds its configuration directory and checks every credential it
    loads against the account the tested alias signed in as.
    """

    def __init__(self, run: LiveRun, *, connect: Connect = connect) -> None:
        """Test ``run.alias``; ``run.setup_alias`` makes the suite's own calls.

        The suite creates, renames, archives, and seeds channels directly,
        which needs write scopes a Slack app made for Scorch does not have. A
        setup alias (for example a browser session of the same person) does
        that work, so the tested alias keeps exactly the documented scopes.
        """
        self.alias = run.alias
        self.tag = run.tag
        self.keep = run.keep
        self.config_dir = run.config_dir
        self._connect = connect
        self.created: list[str] = []
        self._names: dict[str, str] = {}
        self._setup: SignIn | None = None
        self._lock = directory.claim(self.config_dir)
        try:
            identity = self._start(run)
        except BaseException:
            os.close(self._lock)
            raise
        self.user_id = identity.user_id
        self.workspace_id = identity.workspace_id

    def _start(self, run: LiveRun) -> Identity:
        if run.setup_alias == run.alias:
            raise ConfigError("The setup alias must differ from the tested one.")
        config = load_config(config_file(self.config_dir))
        self._selection = select_workspace(config, "slack", run.alias)
        self._setup_selection = (
            None
            if run.setup_alias is None
            else select_workspace(config, "slack", run.setup_alias)
        )
        directory.reset(self.config_dir, self._selection)
        self._timeout = self._selection.request_timeout
        # Renew a due token in place, as any command would.
        sign_in = asyncio.run(
            prepare_sign_in(self._selection, self.config_dir, self._timeout)
        )
        self._credentials = sign_in.credentials
        # Browser sessions scan history for reactions and do not renew.
        self.browser_session = needs_cookie(sign_in.credentials)
        identity = asyncio.run(self._identity(self._credentials))
        # Like the CLI, refuse credentials that now sign in as another account
        # before creating, posting, or archiving anything.
        check_identity(sign_in.account, identity)
        # Fixed for the whole run; every credential load is checked against it.
        self._account = identity
        if self._setup_selection is not None:
            asyncio.run(self._setup_credentials(self._setup_selection))
        return identity

    # -- plumbing -----------------------------------------------------------

    async def _identity(self, credentials: Mapping[str, str]) -> Identity:
        async with self._connect(credentials, self._timeout) as client:
            return await get_identity(client)

    async def _require_account(
        self, credentials: Mapping[str, str], refusal: str
    ) -> None:
        """Refuse credentials that sign in as another account than the run's."""
        seen = await self._identity(credentials)
        if not seen.same_account(self._account):
            raise ConfigError(refusal)

    async def _setup_credentials(
        self, selection: WorkspaceSelection
    ) -> Mapping[str, str]:
        """The setup alias's credentials, checked against the run's account.

        The setup alias is not under test. It is (re)loaded, and renewed in
        place, only when its expiry is near. Each load is verified before use:
        seeded data must be the tested person's own, and the alias may have
        been signed in again meanwhile.
        """
        if self._setup is None or _renewal_near(self._setup):
            sign_in = await prepare_sign_in(selection, self.config_dir, self._timeout)
            await self._require_account(
                sign_in.credentials,
                "The setup alias must sign in as the same person in the same "
                "workspace as the tested alias.",
            )
            self._setup = sign_in
        return self._setup.credentials

    async def _tested_credentials(self) -> Mapping[str, str]:
        """The tested alias's credentials, renewed in place when due.

        The CLI may have renewed them meanwhile; credentials that changed are
        checked against the run's account before anything is changed with them.
        """
        sign_in = await prepare_sign_in(self._selection, self.config_dir, self._timeout)
        if sign_in.credentials != self._credentials:
            await self._require_account(
                sign_in.credentials,
                "The tested alias now signs in as another user or workspace than "
                "this run's; nothing was changed.",
            )
            self._credentials = sign_in.credentials
        return self._credentials

    def _run[T](self, operation: Callable[[AsyncWebClient], Awaitable[T]]) -> T:
        """Run one operation with the setup alias, or else the tested one."""

        async def go() -> T:
            if self._setup_selection is not None:
                credentials = await self._setup_credentials(self._setup_selection)
            else:
                credentials = await self._tested_credentials()
            async with self._connect(credentials, self._timeout) as client:
                return await operation(client)

        return asyncio.run(go())

    def cli(self, *args: str) -> CliRun:
        """Run the CLI in JSON mode against the tested alias.

        Scorch's own variables are cleared for the call (CliRunner removes a
        variable mapped to None), so only ``args`` steer the command.
        """
        result = CliRunner().invoke(
            app,
            [
                "--config-dir",
                str(self.config_dir),
                "--workspace",
                self.alias,
                "--output-format",
                "json",
                *args,
            ],
            env=dict.fromkeys(scorch_variables(os.environ)),
        )
        return CliRun(exit_code=result.exit_code, stdout=result.stdout)

    # -- channels -------------------------------------------------------------

    def create_channel(self, suffix: str, *, private: bool = False) -> str:
        name = f"scorch-it-{self.tag}-{suffix}".lower()

        async def create(client: AsyncWebClient) -> str:
            created = await read(
                client.conversations_create(name=name, is_private=private),
                _Created,
                "invalid_channel",
            )
            return created.channel.id

        channel_id = self._run(create)
        self.created.append(channel_id)
        self._names[channel_id] = name
        return channel_id

    def open_group_dm(self) -> str | None:
        """A group direct message with two other people; None without them.

        Slack needs two members besides the tested person for one, so a
        workspace with fewer cannot test group direct messages. Slack cannot
        archive a group direct message, so a test empties it instead.
        """

        async def open_group(client: AsyncWebClient) -> str | None:
            people = await read(
                client.users_list(limit=200), _People, "invalid_user_list"
            )
            others = [
                person.id
                for person in people.members
                if not (person.deleted or person.is_bot)
                and person.id not in ("USLACKBOT", self.user_id)
            ][:2]
            if len(others) < 2:
                return None
            opened = await read(
                client.conversations_open(users=",".join(others)),
                _Created,
                "invalid_channel",
            )
            return opened.channel.id

        return self._run(open_group)

    def channel_name(self, channel_id: str) -> str:
        """The current name of a channel this target created or renamed."""
        return self._names[channel_id]

    def rename_channel(self, channel_id: str, suffix: str) -> str:
        """Rename a channel this target created; returns the new name.

        Raises ``PermissionError`` when workspace policy refuses the rename.
        """
        if channel_id not in self._names:
            raise ValueError("Only channels created by this run may be renamed.")
        name = f"scorch-it-{self.tag}-{suffix}".lower()

        async def rename(client: AsyncWebClient) -> None:
            try:
                await ok_response(
                    client.conversations_rename(channel=channel_id, name=name)
                )
            except ProviderError as error:
                if error.code in _RENAME_REFUSALS:
                    raise PermissionError(error.code) from None
                raise

        self._run(rename)
        self._names[channel_id] = name
        return name

    def archive(self, channel_id: str) -> None:
        self._run(
            lambda client: ok_response(client.conversations_archive(channel=channel_id))
        )

    # -- data -----------------------------------------------------------------

    def seed(
        self, channel_id: str, *, count: int = 1, plan: SeedPlan = NOTHING_ELSE
    ) -> ManifestData:
        """Create ``count`` messages and ``plan``'s items; returns the manifest."""

        async def create(client: AsyncWebClient) -> ManifestData:
            identity = await get_identity(client)
            # Seeded data must be the tested person's own, as the manifest says.
            if not identity.same_account(self._account):
                raise ConfigError(
                    "Seeding would post as another account than this run's; "
                    "nothing was posted."
                )
            seeder = SlackSeeder(client, identity)
            channels = await seeder.resolve(
                [ChannelCount(channel=channel_id, count=count)]
            )
            path = Path(".cache/integration") / f"{self.tag}-{channel_id}.json"
            manifest = Manifest(
                path,
                ManifestData(
                    batch=f"scorch-it-{self.tag}",
                    workspace=self.alias,
                    team_id=identity.workspace_id,
                    user_id=identity.user_id,
                    channels=tuple(channels),
                    plan=plan,
                    requested=plan.total(channels),
                ),
            )
            await post_items(seeder, manifest)
            return manifest.data

        return self._run(create)

    def upload_shared(self, channel_ids: list[str], *, comment: str) -> str:
        """Upload one file shared in every one of ``channel_ids`` with
        ``comment``; returns its ID."""

        async def upload(client: AsyncWebClient) -> str:
            identity = await get_identity(client)
            if not identity.same_account(self._account):
                raise ConfigError(
                    "The upload would be another account's than this run's; "
                    "nothing was uploaded."
                )
            uploaded = await read(
                client.files_upload_v2(
                    channels=channel_ids,
                    content=f"scorch-it-{self.tag}",
                    filename=f"scorch-it-{self.tag}.txt",
                    title=f"scorch-it-{self.tag}",
                    initial_comment=comment,
                ),
                _Uploaded,
                "invalid_file",
            )
            return uploaded.files[0].id

        return self._run(upload)

    def shared_in(self, file_id: str) -> set[str] | None:
        """The conversations ``files.info`` lists the file in now, or None
        once it is gone."""

        async def info(client: AsyncWebClient) -> set[str] | None:
            try:
                current = await read(
                    client.files_info(file=file_id), _SharedFile, "invalid_file"
                )
            except ProviderError as error:
                if error.code in FILE_GONE:
                    return None
                raise
            return set(current.file.shared_in())

        return self._run(info)

    def history(self, channel_id: str) -> list[Row]:
        """Every message in the channel, including thread replies."""

        async def messages(client: AsyncWebClient, window: HistoryWindow) -> list[Row]:
            return [
                row
                async for page in history_pages(
                    client,
                    window,
                    HistoryPage[Row],
                    limit=200,
                    purpose="the live suite's read-back",
                )
                for row in page.messages
            ]

        async def read_all(client: AsyncWebClient) -> list[Row]:
            rows = await messages(client, HistoryWindow(channel_id=channel_id))
            for parent in [row for row in rows if row.reply_count]:
                thread = HistoryWindow(channel_id=channel_id, thread_ts=parent.ts)
                # Every page of replies starts with the parent again.
                rows.extend(
                    reply
                    for reply in await messages(client, thread)
                    if reply.ts != parent.ts
                )
            return rows

        return self._run(read_all)

    def file_ids(self) -> set[str]:
        """The IDs of every file the tested user uploaded, through the last page."""

        async def read_all(client: AsyncWebClient) -> set[str]:
            async def page(number: int) -> FilePage[Upload]:
                return await read(
                    client.files_list(user=self.user_id, count=100, page=number),
                    FilePage[Upload],
                    "invalid_file_list",
                )

            return {
                upload.id
                async for listed in numbered_pages(page)
                for upload in listed.page.files
            }

        return self._run(read_all)

    def delete_message(self, channel_id: str, ts: str) -> None:
        self._run(
            lambda client: ok_response(client.chat_delete(channel=channel_id, ts=ts))
        )

    def close(self) -> None:
        try:
            if not self.keep:
                for channel_id in self.created:
                    # Uncertain-outcome boundary: a failed archive may or may
                    # not have taken effect and is never retried. The channel
                    # is disposable test data either way, and the remaining
                    # channels are still archived before the lock is released.
                    with suppress(Exception):
                        self.archive(channel_id)
        finally:
            os.close(self._lock)
