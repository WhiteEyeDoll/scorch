"""Signing in as the application drives it, through a front end's fake
prompts: what it asks for, with what, and when it asks someone to approve.

The ``auth`` tests show the same through the CLI's own prompts; these show
the prompts' contract itself.
"""

from collections.abc import Callable, Sequence

import pytest

from scorch.application.credentials import load_sign_in
from scorch.application.sign_in import (
    SignInLink,
    SignInPrompts,
    SignInRequest,
    sign_in,
)
from scorch.providers.sign_in import CredentialField
from tests.support.cli_services import FakeBrowserSignIn, serve_sign_in
from tests.support.fake import FAKE, TOKEN_METHOD
from tests.support.secrets import COOKIE, TOKEN


class _RefusedError(Exception):
    """What the fake front end raises where nobody could answer."""


def _refuse(without_approval: Sequence[str]) -> None:
    raise _RefusedError(*without_approval)


def _prompts(
    value: Callable[[CredentialField, str | None], str | None] = lambda field, kept: (
        kept
    ),
    *,
    approver: Callable[[Sequence[str]], None] = _refuse,
) -> SignInPrompts:
    def paste(link: SignInLink, check: Callable[[str], str | None]) -> None:
        raise AssertionError("Nothing is approved on another device here.")

    return SignInPrompts(
        alias=lambda: pytest.fail("asked for the alias"),
        provider=lambda installed: pytest.fail("asked for the provider"),
        value=value,
        approver=approver,
        paste=paste,
        notice=lambda message: None,
    )


async def test_only_values_not_given_are_asked_for_starting_from_the_saved_one(
    tmp_path, isolated_registry
):
    serve_sign_in()
    asked: list[tuple[str, str | None]] = []

    def value(field: CredentialField, kept: str | None) -> str:
        asked.append((field.key, kept))
        return COOKIE

    request = SignInRequest(provider=FAKE, method=TOKEN_METHOD, values={"token": TOKEN})
    verified = await sign_in(
        tmp_path, "work", request, prompts=_prompts(value), timeout=5.0
    )
    assert asked == [("cookie", None)]
    saved = load_sign_in(tmp_path, verified.selection)
    assert saved is not None
    assert dict(saved.credentials) == {"token": TOKEN, "cookie": COOKIE}
    # Signing in again with the same method starts from the saved values.
    asked.clear()
    await sign_in(tmp_path, "work", request, prompts=_prompts(value), timeout=5.0)
    assert asked == [("cookie", COOKIE)]


async def test_nobody_to_approve_stops_before_the_browser_is_asked(
    tmp_path, isolated_registry
):
    browser = FakeBrowserSignIn(fields=(), granted={"token": TOKEN})
    serve_sign_in(approval=browser.approval())
    with pytest.raises(_RefusedError) as refused:
        await sign_in(
            tmp_path,
            "work",
            SignInRequest(provider=FAKE),
            prompts=_prompts(),
            timeout=5.0,
        )
    # The front end learns the methods that need no approval.
    assert refused.value.args == (TOKEN_METHOD,)
    assert browser.authorized == []
    assert browser.started == []
    # Someone there to approve is all it takes.
    await sign_in(
        tmp_path,
        "work",
        SignInRequest(provider=FAKE),
        prompts=_prompts(approver=lambda without_approval: None),
        timeout=5.0,
    )
    assert len(browser.authorized) == 1
