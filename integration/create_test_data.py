"""Create disposable test data in a workspace of the live suite's directory.

Run with ``uv run python -m integration.create_test_data``. It previews by
default and creates only with ``--apply`` and a confirmation. It runs only
against a directory marked for the live suite, whose workspaces are
disposable, and reads credentials there as the CLI does. The alias's
provider decides how the data is made: ``SEEDING`` of
``integration.<provider>.seeding``, such as Slack's, over
``integration.seeding``, which keeps the manifest.
"""

import asyncio
import importlib
import os
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from integration.directory import AnotherRunError, claim, default_directory
from integration.seeding import (
    ChannelCount,
    Manifest,
    ManifestData,
    ProviderSeeding,
    SeededChannel,
    Seeder,
    SeedError,
    SeedPlan,
    planned,
    post_items,
)
from scorch.application.authentication import check_identity, prepare_sign_in
from scorch.application.config import (
    ConfigError,
    WorkspaceSelection,
    config_file,
    load_config,
    select_workspace,
)
from scorch.cli.console import escape_controls, interactive
from scorch.errors import ChatError
from scorch.models import Record
from scorch.providers.events import RateLimitWait, observe_rate_limits

console = Console(stderr=True, markup=False, highlight=False)

# The seeding of the provider a name names.
type SeedingOf = Callable[[str], ProviderSeeding[Any]]


class InvalidRequestError(SeedError):
    """A channel reference or emoji name the provider does not take; refused
    before any request."""


class SeedRequest(Record):
    """One run's options, as given on the command line."""

    config_dir: Path
    workspace: str | None
    # As typed: the provider checks each reference once the alias names it.
    channels: tuple[ChannelCount, ...]
    plan: SeedPlan
    # Without it the run is a preview.
    apply: bool
    skip_confirmation: bool
    # A new path for the manifest; by default one named after the batch.
    manifest: Path | None


def provider_seeding(provider: str) -> ProviderSeeding[Any]:
    """``SEEDING`` of ``integration.<provider>.seeding``, as the live suite
    finds each provider's target."""
    return importlib.import_module(f"integration.{provider}.seeding").SEEDING


def parse_pairs(pairs: Sequence[str]) -> tuple[ChannelCount, ...]:
    """CHANNEL:COUNT pairs, in the order given."""
    channels = []
    for pair in pairs:
        reference, separator, count = pair.rpartition(":")
        if (
            not separator
            or not reference.strip()
            or not re.fullmatch(r"[1-9][0-9]{0,5}", count)
        ):
            raise SeedError(
                "Use CHANNEL:COUNT pairs with channel names or IDs and counts from "
                "1 to 999999."
            )
        channels.append(ChannelCount(channel=reference.strip(), count=int(count)))
    if not channels:
        raise SeedError("Provide at least one CHANNEL:COUNT pair.")
    return tuple(channels)


def parse_plan(
    *, shapes: bool, threads: int, files: int, reactions: str | None
) -> SeedPlan:
    names = () if reactions is None else reactions.split(",")
    return SeedPlan(
        shapes=shapes,
        threads=threads,
        files=files,
        reactions=tuple(dict.fromkeys(name.strip() for name in names)),
    )


def _checked(
    request: SeedRequest, seeding: ProviderSeeding[Any]
) -> tuple[ChannelCount, ...]:
    """Each channel reference in the provider's one form, once the provider
    takes it and every emoji name."""
    channels: dict[str, ChannelCount] = {}
    for entry in request.channels:
        reference = seeding.channel(entry.channel)
        if reference is None:
            raise InvalidRequestError(
                "Name each channel by its name or ID; sets and patterns are not "
                "accepted."
            )
        if reference in channels:
            raise InvalidRequestError(
                "A channel was specified more than once; combine its counts into one "
                "pair."
            )
        channels[reference] = ChannelCount(channel=reference, count=entry.count)
    if not all(seeding.emoji(name) for name in request.plan.reactions):
        raise InvalidRequestError(
            "Reactions must be comma-separated emoji names such as fire,tada."
        )
    return tuple(channels.values())


def _label(name: str | None, identifier: str) -> str:
    return f"{escape_controls(name)} ({identifier})" if name else identifier


def _show_plan(
    selection: WorkspaceSelection,
    seeder: Seeder,
    *,
    channels: Sequence[SeededChannel],
    plan: SeedPlan,
) -> None:
    """Print what would be created."""
    identity = seeder.identity
    console.print(
        f"Workspace: {_label(identity.workspace, identity.workspace_id)}\n"
        f"User: {_label(identity.user, identity.user_id)}\n"
        f"Configuration: {selection.provider}/{selection.workspace}"
    )
    for channel in channels:
        parts = [f"{channel.count} messages"]
        if plan.shapes:
            parts.append("one of each shape")
        if plan.threads:
            parts.append(f"{plan.threads} replies")
        if plan.files:
            parts.append(f"{plan.files} files")
        if plan.reactions:
            parts.append(f"{channel.count * len(plan.reactions)} reactions")
        name = escape_controls(channel.name)
        console.print(f"  {name} ({channel.channel_id}): {', '.join(parts)}")
    total = plan.total(channels, shapes=seeder.shapes)
    console.print(f"Total: {total} items. Existing messages will not be modified.")


def _report_rate_limit(wait: RateLimitWait) -> None:
    if wait.seconds is not None:
        console.print(f"Rate limited · retrying in {wait.seconds}s")


def _report_progress(confirmed: int, requested: int) -> None:
    if confirmed % 10 == 0:
        console.print(f"Confirmed {confirmed}/{requested} items.")


def _batch_name() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"scorch-test-{stamp}-{uuid.uuid4().hex[:8]}"


async def _create(seeder: Seeder, manifest: Manifest) -> ManifestData:
    path = manifest.path
    console.print(f"Batch: {manifest.data.batch}\nManifest: {path}")
    try:
        await post_items(seeder, manifest, progress=_report_progress)
    except BaseException:
        console.print(
            f"Stopped after {len(manifest.data.confirmed)} confirmed items. Check "
            f"{path} before retrying; a pending request may already have created "
            "an item."
        )
        raise
    console.print(f"Created {len(manifest.data.confirmed)} items. Manifest: {path}")
    return manifest.data


async def _seed_with(
    request: SeedRequest,
    seeder: Seeder,
    *,
    selection: WorkspaceSelection,
    channels: Sequence[ChannelCount],
    confirm: Callable[[], bool],
) -> ManifestData | None:
    """Show the plan for ``channels``; create it after ``confirm``."""
    seeded = await seeder.resolve(channels)
    _show_plan(selection, seeder, channels=seeded, plan=request.plan)
    if not request.apply:
        console.print("Preview; nothing was created and no manifest written.")
        return None
    if not confirm():
        raise SeedError("Cancelled; nothing was created.")
    data = planned(
        seeder, seeded, request.plan, batch=_batch_name(), selection=selection
    )
    path = request.manifest or Path(".cache/test-data") / f"{data.batch}.json"
    return await _create(seeder, Manifest(path, data))


async def seed(
    request: SeedRequest,
    *,
    seeding: SeedingOf,
    confirm: Callable[[], bool],
) -> ManifestData | None:
    """Preview the request, or create it after ``confirm`` and record a manifest."""
    with observe_rate_limits(_report_rate_limit):
        directory = request.config_dir
        config = load_config(config_file(directory))
        selection = select_workspace(config, request.workspace)
        provider = seeding(selection.provider)
        channels = _checked(request, provider)
        timeout = config.request_timeout
        sign_in = await prepare_sign_in(selection, directory, timeout)
        async with provider.connect(sign_in.credentials, timeout) as client:
            seeder = await provider.seeder(client)
            check_identity(sign_in.account, seeder.identity)
            return await _seed_with(
                request,
                seeder,
                selection=selection,
                channels=channels,
                confirm=confirm,
            )


def _confirmation(request: SeedRequest) -> Callable[[], bool]:
    def confirm() -> bool:
        if request.skip_confirmation:
            return True
        if not interactive():
            raise SeedError(
                "Creation requires terminal confirmation; use --apply --no-confirm "
                "for noninteractive runs."
            )
        return typer.confirm("Create this test data?", default=False, err=True)

    return confirm


def run(request: SeedRequest, *, seeding: SeedingOf) -> int:
    """Run the request in the live suite's marked directory; the exit code."""
    try:
        lock = claim(request.config_dir)
    except (ConfigError, AnotherRunError) as error:
        console.print(f"Test data creation refused: {error}")
        return 2
    try:
        asyncio.run(seed(request, seeding=seeding, confirm=_confirmation(request)))
    except InvalidRequestError as error:
        console.print(f"Test data creation refused: {error}")
        return 2
    except ChatError as error:
        console.print(f"Test data creation failed: {error}")
        return 1
    except typer.Abort, KeyboardInterrupt, asyncio.CancelledError:
        console.print(
            "Cancelled. If creation had started, inspect the manifest before retrying."
        )
        return 1
    except Exception:  # noqa: BLE001 - Sanitization boundary: SDK and file errors may hold credentials or response bodies.
        console.print(
            "Test data creation failed due to invalid settings, response data, or a "
            "request or local file error."
        )
        return 1
    finally:
        os.close(lock)
    return 0


def command(seeding: SeedingOf = provider_seeding) -> typer.Typer:
    """The command, opening the alias's provider through ``seeding``."""
    app = typer.Typer(
        context_settings={"help_option_names": ["-h", "--help"]},
        pretty_exceptions_enable=False,
        pretty_exceptions_show_locals=False,
    )

    @app.command()
    def main(  # noqa: PLR0913 - Typer declares one parameter per option.
        pairs: Annotated[
            list[str],
            typer.Argument(
                help="Channel/count pairs, e.g. testing:100 testing-private:25."
            ),
        ],
        *,
        config_dir: Annotated[
            Path,
            typer.Option(
                "--config-dir",
                default_factory=default_directory,
                metavar="DIR",
                help=(
                    "The live suite's configuration directory, set up with "
                    "'python -m scripts.integration_tests --init'; never your "
                    "real one."
                ),
            ),
        ],
        workspace: Annotated[
            str | None,
            typer.Option(help="Workspace alias; must select exactly one workspace."),
        ] = None,
        shapes: Annotated[
            bool,
            typer.Option(
                "--shapes", help="Also post one message of every shape per channel."
            ),
        ] = False,
        threads: Annotated[
            int,
            typer.Option(
                "--threads",
                min=0,
                help="Replies to each channel's first numbered message.",
            ),
        ] = 0,
        files: Annotated[
            int,
            typer.Option(
                "--files",
                min=0,
                help="Small text uploads per channel, each shared with a message.",
            ),
        ] = 0,
        reactions: Annotated[
            str | None,
            typer.Option(
                "--reactions",
                help="Comma-separated emoji names to add to every numbered message.",
            ),
        ] = None,
        apply: Annotated[
            bool,
            typer.Option("--apply", help="Create the data after confirmation."),
        ] = False,
        skip_confirmation: Annotated[
            bool,
            typer.Option("--no-confirm", help="Skip confirmation; only with --apply."),
        ] = False,
        manifest: Annotated[
            Path | None,
            typer.Option(help="New manifest path; existing files are never replaced."),
        ] = None,
    ) -> None:
        """Preview or create disposable test data in explicitly selected channels."""
        try:
            request = SeedRequest(
                config_dir=config_dir,
                workspace=workspace,
                channels=parse_pairs(pairs),
                plan=parse_plan(
                    shapes=shapes, threads=threads, files=files, reactions=reactions
                ),
                apply=apply,
                skip_confirmation=skip_confirmation,
                manifest=manifest,
            )
        except SeedError as error:
            raise typer.BadParameter(str(error)) from None
        raise typer.Exit(run(request, seeding=seeding))

    return app


if __name__ == "__main__":
    command()()
