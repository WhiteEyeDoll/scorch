"""Selecting the workspace, assembling the scope, and signing in, before any run."""

from contextlib import AbstractAsyncContextManager

from scorch.cleanup import TimeBounds
from scorch.cli.authentication import signed_in_provider_context
from scorch.cli.commands.cleanup.request import CleanupOptions, RunRequest
from scorch.cli.config import ConfigError
from scorch.cli.invocation import CliOptions
from scorch.cli.pins import apply_pins, load_pins
from scorch.cli.subjects import DiscoveryRequest, Subject
from scorch.providers.base import ChatProvider
from scorch.providers.values import channel_references
from scorch.values import unique


class PreparedRun:
    """A run's request and its provider, signed in but not yet opened."""

    def __init__(
        self,
        request: RunRequest,
        provider_context: AbstractAsyncContextManager[ChatProvider],
    ) -> None:
        self.request = request
        self.provider_context = provider_context


def prepare(
    invocation: CliOptions,
    subject: Subject,
    options: CleanupOptions,
    *,
    bounds: TimeBounds,
) -> PreparedRun:
    """Select the workspace, assemble the scope, prepare credentials, bind the provider.

    When this returns, nothing has touched the service beyond a credential
    refresh.
    """
    selection = invocation.saved_workspace()
    # Orphaned files have no channel to scope them, so the saved inclusions
    # do not apply; the files command refuses --include with --orphaned, and
    # the engine refuses any inclusion.
    orphaned = options.files_scope == "orphaned"
    # Pinned references go to the provider as their IDs; saved exclusions
    # are always pinned, an --include override is sent as typed.
    applied = apply_pins(
        load_pins(invocation.config_dir, selection),
        selection.settings,
        include=() if orphaned else options.channels.include,
    )
    # The engine checks the inclusions and exclusions again and stays
    # authoritative; this earlier check adds the config hint and the
    # invalid_configuration code, before any credential work.
    if not orphaned and (
        not applied.include or channel_references(list(applied.include)) is None
    ):
        raise ConfigError(
            "Explicit inclusions are required; run 'scorch config' for this "
            f"workspace{subject.scope_hint}."
        )
    timeout = invocation.request_timeout(selection)
    provider_context = signed_in_provider_context(
        selection, invocation.config_dir, timeout, pinned_workspace=applied.workspace_id
    )
    request = RunRequest(
        options=options,
        output_format=invocation.output_format,
        workspace=selection.workspace,
        discovery=DiscoveryRequest(
            include=applied.include,
            exclude=unique([*applied.exclude, *options.channels.exclude]),
            bounds=bounds,
            action=options.action,
            files_scope=options.files_scope,
            scan=options.scan,
        ),
        pinned_by=applied.pinned_by,
        pinned=applied.workspace_id is not None,
        unpinned=applied.unpinned,
        typed=applied.typed,
    )
    return PreparedRun(request, provider_context)
