"""``providers``: what each installed provider offers, read from its
registration, so it needs no sign-in and reads no file."""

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
from scorch.values import Choice, alternatives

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


def _reference(name: ProviderName, subject: SubjectName | None) -> ProviderReference:
    registration = registration_of(name)
    details = registration.selector_help
    cleanups = _cleanups(registration)
    if subject is not None:
        cleanups = tuple(entry for entry in cleanups if entry.subject == subject)
    selectors = (
        None
        if details is None
        else SelectorSyntax(
            literals=details.literals, patterns=details.patterns, sets=details.sets
        )
    )
    return ProviderReference(
        name=name,
        display_name=name if details is None else details.display_name,
        subject=subject,
        sign_in=()
        if subject is not None
        else tuple(
            SignInEntry(name=method.name, summary=method.summary, default=index == 0)
            for index, method in enumerate(registration.sign_in)
        ),
        cleanups=cleanups,
        selectors=selectors,
        limits=()
        if details is None
        else tuple(
            limit
            for limit in details.platform_limits
            if subject is None or limit.subjects is None or subject in limit.subjects
        ),
        examples=()
        if details is None or subject is None
        else tuple(_example(subject, example) for example in details.examples),
    )


def _checked_subject(
    invocation: CliOptions, name: ProviderName, subject: str | None
) -> SubjectName | None:
    """``subject``, when the provider previews it; else a usage error naming
    the ones it does. The value typed is never repeated."""
    if subject is None:
        return None
    offered = [entry.subject for entry in _cleanups(registration_of(name))]
    chosen = _SUBJECTS.find(subject)
    if chosen is None or chosen not in offered:
        report_error(
            invocation.output_format,
            "usage_error",
            f"{name} has no such cleanup; choose {alternatives(offered)}."
            if offered
            else f"{name} lists nothing to clean up.",
        )
    return chosen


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
    subject: Annotated[
        str | None,
        typer.Argument(
            metavar="SUBJECT",
            help="One cleanup: messages, files, or reactions.",
            autocompletion=lambda: list(_SUBJECTS.values),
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
            f"Unknown provider; installed: {alternatives(provider_names())}.",
        )
    reference = _reference(name, _checked_subject(invocation, name, subject))
    guarded(invocation, _SHOW, lambda: emit(reference, invocation.output_format))
