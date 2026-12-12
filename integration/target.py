"""What every provider's live target shares for the length of one run.

A target holds the suite's own configuration directory for the run, clears
what a killed run left there, signs the tested alias in as any command would,
renewing it in place when due, and refuses credentials that now act as
another account than the alias signed in as. It runs the ``scorch`` CLI
against the alias, and releases the directory when it closes, after cleaning
up what the run created unless the run keeps it. Each provider's target, such
as ``integration.slack.target``, reads the account through its own client and
does the rest of its work around Scorch itself.
"""

import asyncio
import os
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager

from integration import directory
from integration.cli import CliRun, run_cli
from integration.support import LiveRun
from scorch.application.authentication import check_identity, prepare_sign_in
from scorch.application.config import (
    WorkspaceSelection,
    config_file,
    load_config,
    select_workspace,
)
from scorch.application.credentials import SignIn
from scorch.providers.models import Channel, Identity

# Opens a provider's client for saved credentials, waiting ``timeout``
# seconds per request.
type Connect[Client] = Callable[
    [Mapping[str, str], float], AbstractAsyncContextManager[Client]
]


class LiveTarget[Client](ABC):
    """The workspace behind the tested alias, for the length of one run."""

    def __init__(self, run: LiveRun, *, connect: Connect[Client]) -> None:
        self.alias = run.alias
        self.tag = run.tag
        self.keep = run.keep
        self.config_dir = run.config_dir
        self._connect = connect
        self._lock = directory.claim(self.config_dir)
        try:
            config = load_config(config_file(self.config_dir))
            self._timeout = config.request_timeout
            self._selection = select_workspace(config, run.alias)
            directory.reset(self.config_dir, self._selection)
            # Renew a due token in place, as any command would.
            sign_in = asyncio.run(
                prepare_sign_in(self._selection, self.config_dir, self._timeout)
            )
            identity = asyncio.run(self.identity_of(sign_in.credentials))
            # Like the CLI, refuse credentials that now sign in as another
            # account before creating, posting, or archiving anything.
            check_identity(sign_in.account, identity)
            # Fixed for the whole run.
            self.account = identity
            self._started(sign_in)
        except BaseException:
            os.close(self._lock)
            raise

    @staticmethod
    @abstractmethod
    async def read_identity(client: Client) -> Identity:
        """The account ``client`` signs in as."""

    @abstractmethod
    def _started(self, sign_in: SignIn) -> None:
        """Start what else the provider's run needs, once the tested alias
        signed in, with ``sign_in``, as its account."""

    @abstractmethod
    def create_channel(self, suffix: str, *, private: bool = False) -> Channel:
        """A new channel of the run, named after ``suffix`` and the run's tag."""

    @abstractmethod
    def _clean_up(self) -> None:
        """Clean up what the run created, as the run closes without keeping it."""

    async def identity_of(self, credentials: Mapping[str, str]) -> Identity:
        """The account ``credentials`` sign in as."""
        async with self._connect(credentials, self._timeout) as client:
            return await self.read_identity(client)

    def selection(self) -> WorkspaceSelection:
        """The tested alias as the suite's directory saves it now."""
        return select_workspace(load_config(config_file(self.config_dir)), self.alias)

    def cli(self, *args: str) -> CliRun:
        """Run the CLI in JSON mode against the tested alias."""
        return run_cli(self.config_dir, self.alias, *args)

    def close(self) -> None:
        try:
            if not self.keep:
                self._clean_up()
        finally:
            os.close(self._lock)
