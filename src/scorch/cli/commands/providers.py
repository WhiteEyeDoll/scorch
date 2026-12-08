"""``providers``: what each installed provider offers, read from its
registration, so it needs no sign-in and reads no file."""

from collections.abc import Sequence
from typing import Annotated

import typer

from scorch.cli.failures import Activity, guarded, report_error
from scorch.cli.invocation import CliOptions
from scorch.cli.output import emit
from scorch.cli.reports import (
    CleanupEntry,
    ProviderEntry,
    ProviderList,
    ProviderReference,
    SelectorSyntax,
    SignInEntry,
    UsageExample,
)
from scorch.cli.subjects import subject_named
from scorch.providers.capabilities import ProviderCapability
from scorch.providers.models import ProviderName, SubjectName
from scorch.providers.registration import Registration
from scorch.providers.registry import provider_names, registration_of
from scorch.providers.selector_help import SelectorExample
from scorch.values import Choice, prose_list

_SUBJECTS = Choice[SubjectName](SubjectName)
_CHANGES = Choice[ProviderCapability](ProviderCapability)

_SHOW = Activity(
    label="Provider reference", cancelled_message="Cancelled; nothing was changed."
)


def _cleanups(registration: Registration) -> tuple[CleanupEntry, ...]:
    """The subjects the provider previews, in the order subjects are listed."""
    found = registration.cleanups()
    return tuple(
        CleanupEntry(
            subject=subject,
            changes=tuple(
                change for change in _CHANGES.values if change in found[subject]
            ),
        )
        for subject in _SUBJECTS.values
        if subject in found
    )


def _entry(name: ProviderName) -> ProviderEntry:
    registration = registration_of(name)
    return ProviderEntry(
        name=name,
        sign_in=tuple(method.name for method in registration.sign_in),
        cleanups=tuple(entry.subject for entry in _cleanups(registration)),
    )


def _examples(
    cleanups: Sequence[CleanupEntry], examples: Sequence[SelectorExample]
) -> tuple[UsageExample, ...]:
    """The provider's examples, each a run of the next cleanup in turn, so a
    few show the usual run of each."""
    subjects = [entry.subject for entry in cleanups]
    if not subjects:
        return ()
    return tuple(
        _example(subjects[index % len(subjects)], example)
        for index, example in enumerate(examples)
    )


def _example(subject: SubjectName, example: SelectorExample) -> UsageExample:
    """``example`` as a preview of ``subject``'s change, for a placeholder
    workspace. A selector stays the value of its option, even one starting
    with '--'; every run names its dates, and the example shows the cautious
    choice."""
    return UsageExample(
        description=example.description,
        command=(
            *("--workspace", "work", subject, subject_named(subject).change),
            *(f"--include={reference}" for reference in example.include),
            *(f"--exclude={reference}" for reference in example.exclude),
            *("--older-than", "30d", "--preview"),
        ),
    )


def _reference(name: ProviderName) -> ProviderReference:
    registration = registration_of(name)
    details = registration.selector_help
    cleanups = _cleanups(registration)
    return ProviderReference(
        name=name,
        display_name=registration.display_name,
        sign_in=tuple(
            SignInEntry(
                name=method.name,
                summary=method.summary,
                default=method is registration.default_method,
                no_browser=method.approves_elsewhere,
            )
            for method in registration.sign_in
        ),
        cleanups=cleanups,
        selectors=None
        if details is None
        else SelectorSyntax(
            literals=details.literals, patterns=details.patterns, sets=details.sets
        ),
        limits=registration.platform_limits,
        examples=() if details is None else _examples(cleanups, details.examples),
    )


def providers(
    ctx: typer.Context,
    name: Annotated[
        str | None,
        typer.Argument(
            metavar="NAME",
            help="An installed provider.",
            autocompletion=lambda: list(provider_names()),
            show_default=False,
        ),
    ] = None,
) -> None:
    """Show the installed providers, or what one offers."""
    invocation: CliOptions = ctx.obj
    if name is None:
        report = ProviderList(providers=tuple(map(_entry, provider_names())))
        guarded(invocation, _SHOW, lambda: emit(report, invocation.output_format))
        return
    if name not in provider_names():
        report_error(
            invocation.output_format,
            "usage_error",
            "Unknown provider; installed: "
            f"{prose_list(provider_names(), conjunction='or')}.",
        )
    reference = _reference(name)
    guarded(invocation, _SHOW, lambda: emit(reference, invocation.output_format))
