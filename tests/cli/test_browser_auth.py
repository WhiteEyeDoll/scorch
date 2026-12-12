import asyncio
from datetime import UTC, datetime
from functools import partial

import pytest
import typer
from rich.console import Console

from scorch.application.config import (
    ScorchConfig,
    WorkspaceConfig,
    save_config,
)
from scorch.application.credentials import RecordedAccount, SignIn, credentials_path
from scorch.cli.codes import EXIT_STATUS
from scorch.errors import (
    AuthenticationError,
    BrowserUnavailableError,
    RefusedInputError,
)
from scorch.providers import registry
from scorch.providers.models import Identity
from scorch.providers.sign_in import CredentialField, SignInMethod
from tests.support.cli_cleanup import FactoryCall
from tests.support.cli_harness import (
    ConfigDirCli,
    TtyStream,
    assert_hidden,
    forbid_provider_requests,
    json_output,
    use_consoles,
)
from tests.support.cli_services import (
    FakeBrowserSignIn,
    PastedAttempt,
    ServedSignIn,
    SignInCall,
    serve_sign_in,
)
from tests.support.fake import APP_METHOD, FAKE, TOKEN_METHOD
from tests.support.registry import reregister
from tests.support.reports import unwrapped
from tests.support.secrets import COOKIE, REFRESH_TOKEN, TOKEN
from tests.support.setup import (
    saved_credentials,
    saved_files,
    saved_settings,
    saved_sign_in,
    saved_store,
    seeded_config,
    write_credentials,
)

EXPIRES = datetime(2030, 1, 1, tzinfo=UTC)
ACCOUNT = RecordedAccount(user_id="U1", workspace_id="W1")
MANUAL_TOKEN = "private-manual-session-token"
MANUAL_COOKIE = "private-new-session-cookie"
SECRETS = (TOKEN, COOKIE, REFRESH_TOKEN, MANUAL_TOKEN, MANUAL_COOKIE)
PASTED = "http://localhost:8765/oauth/callback?code=one-use-code&state=s"
# The app settings a browser sign-in asks for: an app, and an optional callback.
APP_FIELDS = (
    CredentialField(key="application", label="Application", secret=False),
    CredentialField(key="callback", label="Callback", required=False, secret=False),
)


class Browser:
    """A provider with a browser sign-in, and the CLI signing in to it.

    ``sign_in`` is the browser sign-in; ``served`` verifies the account the
    resulting credentials sign in as.
    """

    def __init__(
        self,
        *,
        sign_in: FakeBrowserSignIn,
        served: ServedSignIn,
        cli: ConfigDirCli,
    ) -> None:
        self.sign_in = sign_in
        self.served = served
        self.cli = cli
        self.fields = sign_in.fields

    def with_hook(self, *, pasted: bool) -> None:
        """Register the same sign-in, with or without --no-browser support."""
        registered = registry.registration_of(FAKE)
        app = SignInMethod(
            name=APP_METHOD,
            summary="Approve the app.",
            flow=self.sign_in.approval(pasted=pasted),
        )
        rest = tuple(m for m in registered.sign_in if m.name != APP_METHOD)
        reregister(FAKE, registered.model_copy(update={"sign_in": (app, *rest)}))


@pytest.fixture
def browser(*, monkeypatch, tmp_path, isolated_registry, terminal) -> Browser:
    fields = APP_FIELDS
    sign_in = FakeBrowserSignIn(
        fields=fields,
        # The provider credentials the browser sign-in returns.
        granted={
            fields[0].key: "engine-app",
            fields[1].key: "http://localhost:8765/oauth/callback",
            "token": TOKEN,
            "refresh_token": REFRESH_TOKEN,
            "scope": "identity:read,history:read",
        },
    )
    # The account the platform names while signing in.
    sign_in.claimed = Identity(user_id="U1", workspace_id="W1")
    sign_in.expires_at = EXPIRES
    # Browser sign-in is interactive unless a test says otherwise.
    terminal.stdin = True
    forbid_provider_requests(monkeypatch, "Fake browser tests must not make requests")
    served = serve_sign_in(
        approval=sign_in.approval(),
        identity=Identity(
            user_id="U1", workspace_id="W1", user="bob@example.com", workspace="Team"
        ),
    )
    cli = ConfigDirCli(
        monkeypatch,
        config_dir=tmp_path,
        global_args=("--workspace", "work"),
        checks=(partial(assert_hidden, values=SECRETS),),
    )
    return Browser(sign_in=sign_in, served=served, cli=cli)


def settings(browser: Browser, workspace: str = "work") -> WorkspaceConfig:
    return saved_settings(browser.cli.config_dir, workspace)


def configured_workspaces(browser: Browser) -> ScorchConfig:
    """Configure the workspaces as config would; auth requires it."""
    config = seeded_config(multiple=True)
    save_config(browser.cli.config_file, config)
    return config


def seed_browser_sign_in(browser: Browser) -> ScorchConfig:
    config = configured_workspaces(browser)
    write_credentials(
        browser.cli.config_dir,
        {
            **browser.sign_in.granted,
            browser.fields[0].key: "saved-app",
            browser.fields[1].key: "http://localhost:9876/callback",
            "cookie": COOKIE,
            "stale-private-setting": "remove-on-browser-auth",
        },
        provider=FAKE,
        workspace="work",
        method="app",
        account=ACCOUNT,
        expires_at=EXPIRES,
    )
    return config


def saved_values(browser: Browser, workspace: str = "work") -> dict[str, str]:
    values = saved_credentials(browser.cli.config_dir, workspace)
    assert values is not None
    return values


def saved(browser: Browser) -> SignIn | None:
    return saved_sign_in(browser.cli.config_dir)


def verified(browser: Browser, credentials: dict[str, str]) -> list[FactoryCall]:
    """The one verification a sign-in or check makes, of ``credentials``."""
    return [FactoryCall(credentials=credentials, timeout=14)]


def test_default_browser_signs_in_without_token_or_cookie_prompts(browser):
    configured_workspaces(browser)
    result = browser.cli.invoke(
        ["--output-format", "table", "auth", "login"], input="new-app\n\n"
    )
    assert result.exit_code == 0, result.output
    assert browser.sign_in.authorized == [
        SignInCall(settings={browser.fields[0].key: "new-app"}, timeout=14)
    ]
    expected = {**browser.sign_in.granted, browser.fields[0].key: "new-app"}
    assert saved(browser) == SignIn(
        method="app", account=ACCOUNT, expires_at=EXPIRES, credentials=expected
    )
    assert saved_store(browser.cli.config_dir) == "keychain"
    assert browser.served.calls == verified(browser, expected)
    assert "Access token" not in result.output
    assert "Session cookie" not in result.output
    assert "secret" not in result.output.lower()
    assert "Credentials OS keychain" in unwrapped(result.stdout)
    assert credentials_path(browser.cli.config_dir).stat().st_mode & 0o777 == 0o600


def test_browser_sign_in_adds_a_new_workspace(browser):
    result = browser.cli.invoke(
        ["auth", "login", "--provider", FAKE], input="new-app\n\n"
    )
    assert result.exit_code == 0, result.output
    assert settings(browser).include == ()
    assert saved_values(browser)["token"] == TOKEN
    assert len(browser.sign_in.authorized) == len(browser.served.calls) == 1


def test_a_failed_browser_sign_in_adds_no_workspace(browser):
    browser.sign_in.error = AuthenticationError("authentication_failed")
    result = browser.cli.invoke(
        ["auth", "login", "--provider", FAKE], input="new-app\n\n"
    )
    assert result.exit_code == 1, result.output
    assert not browser.cli.config_file.exists()


@pytest.mark.parametrize("reset", [False, True])
def test_browser_reuses_visible_app_settings_but_replaces_entire_session(
    browser, reset
):
    seed_browser_sign_in(browser)
    config_before = browser.cli.config_file.read_bytes()
    result = browser.cli.invoke(
        ["--timeout", "7", "auth", "reset" if reset else "login"],
        input="\n\n",
    )
    assert result.exit_code == 0, result.output
    app_settings = {
        browser.fields[0].key: "saved-app",
        browser.fields[1].key: "http://localhost:9876/callback",
    }
    assert browser.sign_in.authorized == [SignInCall(settings=app_settings, timeout=7)]
    assert "saved-app" in result.output
    assert "http://localhost:9876/callback" in result.output
    assert saved_values(browser) == {**browser.sign_in.granted, **app_settings}
    # Signing in again leaves every workspace and the saved timeout as they were.
    assert browser.cli.config_file.read_bytes() == config_before


def test_browser_prompt_escapes_saved_app_settings_but_retains_raw_values(browser):
    seed_browser_sign_in(browser)
    app_settings = {
        browser.fields[0].key: "app\u202eabc\u202c\ud800",
        browser.fields[1].key: "http://localhost:9876/callback\x1b[2J",
    }
    write_credentials(
        browser.cli.config_dir,
        saved_values(browser) | app_settings,
        provider=FAKE,
        workspace="work",
        method="app",
        account=ACCOUNT,
    )
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 0, result.output
    assert browser.sign_in.authorized == [SignInCall(settings=app_settings, timeout=14)]
    saved = saved_values(browser)
    assert all(saved[key] == value for key, value in app_settings.items())
    assert r"app\u202eabc\u202c\ud800" in result.stderr
    assert r"http://localhost:9876/callback\x1b[2J" in result.stderr
    for control in ("\u202e", "\u202c", "\ud800", "\x1b"):
        assert control not in result.stderr


@pytest.mark.parametrize("reset", [False, True])
def test_a_typed_sign_in_after_an_approval_keeps_none_of_it_and_hides_input(
    browser, reset
):
    seed_browser_sign_in(browser)
    result = browser.cli.invoke(
        ["auth", "reset" if reset else "login", "--method", "token"],
        input=f"{MANUAL_TOKEN}\n{MANUAL_COOKIE}\n",
    )
    assert result.exit_code == 0, result.output
    sign_in = saved(browser)
    # Only the typed values stay: the approval's app settings and renewal
    # details belong to its own method, and the verified account is recorded
    # afresh.
    assert sign_in == SignIn(
        method="token",
        account=ACCOUNT,
        credentials={"token": MANUAL_TOKEN, "cookie": MANUAL_COOKIE},
    )
    assert browser.sign_in.authorized == []
    assert browser.served.calls == verified(browser, dict(sign_in.credentials))
    # Both prompts are hidden: the run's privacy check finds neither answer.
    assert "Access token" in result.output
    assert "Session cookie" in result.output


def test_manual_after_an_app_sign_in_never_keeps_the_renewing_token(browser):
    # Without its refresh token the app's token dies within hours; Enter must
    # not keep it.
    seed_browser_sign_in(browser)
    sign_in = saved(browser)
    assert sign_in is not None
    assert sign_in.method == "app"
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "login", "--method", "token"], input="\n\n")
    assert result.exit_code == 2, result.output
    assert "renews itself through its own method" in result.stderr
    assert "Enter to keep existing" not in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert browser.served.calls == []


def test_manual_reset_requires_new_token_and_clears_optional_cookie(browser):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "reset", "--method", "token"], input="\n\n")
    assert result.exit_code == 2
    assert saved_files(browser.cli.config_dir) == original
    assert browser.served.calls == browser.sign_in.authorized == []
    result = browser.cli.invoke(
        ["auth", "reset", "--method", "token"], input=f"{MANUAL_TOKEN}\n\n"
    )
    assert result.exit_code == 0, result.output
    assert "cookie" not in saved_values(browser)


def test_check_is_read_only_noninteractive_and_uses_saved_credentials(
    terminal, browser
):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    # Without a terminal, any prompt would cancel the check.
    terminal.stdin = False
    result = browser.cli.invoke(["--output-format", "json", "auth", "check"])
    assert result.exit_code == 0, result.output
    payload = json_output(result)
    assert payload["status"] == "verified"
    assert payload["identity"] == {
        "user_id": "U1",
        "workspace_id": "W1",
    }
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == []
    assert browser.served.calls == verified(browser, saved_values(browser))


@pytest.mark.parametrize(
    ("flags", "instead"),
    [
        (["login"], "give it with --application"),
        (
            ["login", "--method", "token"],
            "give them on standard input with --secrets-stdin",
        ),
        (["reset"], "give it with --application"),
        (
            ["login", "--method", "app", "--application", "engine-app"],
            "run it at a terminal, or sign in with --method token",
        ),
    ],
)
def test_json_auth_refuses_entry_without_prompts_or_browser(browser, flags, instead):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    # On a terminal with no input, a prompt would cancel instead.
    result = browser.cli.invoke(["--output-format", "json", "auth", *flags])
    assert result.exit_code == 2
    payload = json_output(result)
    assert payload["error"]["code"] == "input_required"
    assert payload["error"]["message"].endswith(f"; {instead}.")
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == browser.served.calls == []


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (
            RuntimeError(TOKEN),
            "unexpected_error",
            "The sign-in check failed due to an unexpected error (RuntimeError).",
        ),
        (
            RefusedInputError("Invalid provider settings."),
            "invalid_configuration",
            "Invalid provider settings",
        ),
        (
            AuthenticationError("invalid_auth", message="Verification denied"),
            "authentication_failed",
            # --check renews nothing, and says so.
            "The saved access token was refused",
        ),
        (asyncio.CancelledError(), "cancelled", "Cancelled"),
    ],
)
def test_json_auth_check_reports_safe_errors(*, browser, error, code, message):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    browser.served.fail(error)
    result = browser.cli.invoke(["--output-format", "json", "auth", "check"])
    assert result.exit_code == EXIT_STATUS[code]
    payload = json_output(result)
    assert payload["error"]["code"] == code
    assert message in payload["error"]["message"]
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == []


@pytest.mark.parametrize("method", ["browser", "manual"])
def test_check_explains_an_expired_browser_token_is_renewed_by_the_next_run(
    browser, method
):
    seed_browser_sign_in(browser)
    if method == "manual":
        write_credentials(
            browser.cli.config_dir,
            {"token": TOKEN},
            provider=FAKE,
            workspace="work",
        )
    original = saved_files(browser.cli.config_dir)
    browser.served.fail(AuthenticationError("token_expired", message="Expired"))
    result = browser.cli.invoke(["--output-format", "json", "auth", "check"])
    assert result.exit_code == 1
    error = json_output(result)["error"]
    assert error["code"] == "authentication_failed"
    assert error["provider_code"] == "token_expired"
    renewable = "The next command renews it automatically" in error["message"]
    assert renewable is (method == "browser")
    # One piece of advice: a renewable sign-in is not told to sign in first.
    assert error["message"].count("scorch auth") == 1
    assert saved_files(browser.cli.config_dir) == original


def test_check_requires_saved_token_not_browser_app_fields(browser):
    configured_workspaces(browser)
    write_credentials(
        browser.cli.config_dir,
        {browser.fields[0].key: "app"},
        provider=FAKE,
        workspace="work",
    )
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "check"])
    assert result.exit_code == 2
    assert "Required credentials" in result.output
    assert browser.served.calls == browser.sign_in.authorized == []
    assert saved_files(browser.cli.config_dir) == original


@pytest.mark.parametrize(
    ("args", "code"),
    [
        # Options only signing in takes.
        (["check", "--method", "token"], "usage_error"),
        (["check", "--no-browser"], "usage_error"),
        # Starting over is a command of its own, and auth itself takes none.
        (["login", "--reset"], "usage_error"),
        (["--reset", "login"], "usage_error"),
    ],
)
def test_options_of_another_command_are_refused_without_writes(browser, args, code):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["--output-format", "json", "auth", *args])
    assert result.exit_code == 2
    assert json_output(result)["error"]["code"] == code
    assert browser.sign_in.authorized == browser.served.calls == []
    assert browser.sign_in.finished == []
    assert saved_files(browser.cli.config_dir) == original


@pytest.mark.parametrize(
    ("args", "says"),
    [
        # Only an approval that can move to another device takes --no-browser.
        (["--method", "token", "--no-browser"], "has no approval to move"),
        (["--method", "nonsense"], "no sign-in method by that name"),
    ],
)
def test_a_method_that_does_not_fit_is_refused_before_any_prompt(browser, args, says):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "login", *args], input="")
    assert result.exit_code == 2
    assert says in unwrapped(result.output)
    assert "Enter to keep" not in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == browser.served.calls == []
    assert browser.sign_in.finished == []
    assert saved_files(browser.cli.config_dir) == original


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (
            RefusedInputError("Invalid browser app settings."),
            2,
            "Invalid browser app",
        ),
        (
            AuthenticationError(
                "oauth_authorization_denied", message="Browser request denied"
            ),
            1,
            "Sign-in failed: Browser request denied",
        ),
        (
            RuntimeError(TOKEN + COOKIE + REFRESH_TOKEN),
            1,
            "Sign-in failed due to an unexpected error (RuntimeError).",
        ),
        (
            ValueError(TOKEN),
            1,
            "Sign-in failed due to an unexpected error (ValueError).",
        ),
        (asyncio.CancelledError(), 1, "Cancelled"),
        (KeyboardInterrupt(), 1, "Cancelled"),
        (typer.Abort(), 1, "Cancelled"),
    ],
)
def test_browser_failure_and_cancellation_leave_original_bytes_unchanged(
    *, browser, error, code, message
):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    browser.sign_in.error = error
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == code, result.output
    assert message in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert browser.served.calls == []


@pytest.mark.parametrize(
    "claimed",
    [
        Identity(user_id="different-claim", workspace_id="W1"),
        Identity(user_id="U1", workspace_id="different-claim"),
    ],
    ids=["user", "workspace"],
)
def test_oauth_claim_mismatch_never_saves(browser, claimed):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    browser.sign_in.claimed = claimed
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 1
    assert "identity did not match" in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert len(browser.served.calls) == 1


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(TOKEN),
        AuthenticationError("invalid_auth", message="Verification denied"),
        asyncio.CancelledError(),
    ],
)
def test_browser_verification_failure_never_saves(browser, error):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    browser.served.fail(error)
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 1, result.output
    # The sign-in finished, and its verification is what failed.
    assert len(browser.sign_in.authorized) == len(browser.served.calls) == 1
    assert saved_files(browser.cli.config_dir) == original
    assert TOKEN not in result.output


@pytest.mark.parametrize("result", [[], {}, {"token": TOKEN}, "token"])
def test_invalid_browser_result_is_safe_and_never_saves_credentials(browser, result):
    configured_workspaces(browser)
    original = saved_files(browser.cli.config_dir)
    browser.sign_in.reply = result
    outcome = browser.cli.invoke(["auth", "login"], input="new-app\n\n")
    assert outcome.exit_code == 1
    assert saved_files(browser.cli.config_dir) == original
    assert browser.served.calls == []


def test_browser_prompt_eof_never_modifies_saved_config(browser):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "login"], input="new-app\n")
    assert result.exit_code == 1
    assert "Cancelled" in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == browser.served.calls == []


def test_missing_required_browser_app_setting_never_authorizes(browser):
    configured_workspaces(browser)
    original = saved_files(browser.cli.config_dir)
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 2
    assert "Required credentials" in result.output
    assert saved_files(browser.cli.config_dir) == original
    assert browser.sign_in.authorized == browser.served.calls == []


@pytest.mark.parametrize(
    "flag", ["--token", "--cookie", "--cookie-value", "--client-secret", "--client-id"]
)
def test_auth_rejects_credentials_on_command_line(browser, flag):
    result = browser.cli.invoke(["auth", "login", flag, "not-a-secret"])
    assert result.exit_code == 2
    assert not browser.cli.config_file.exists()
    assert browser.sign_in.authorized == browser.served.calls == []


def test_no_browser_shows_the_whole_link_and_finishes_from_a_paste(browser):
    seed_browser_sign_in(browser)
    result = browser.cli.invoke(
        ["auth", "login", "--no-browser"], input=f"\n\n{PASTED}\n"
    )
    assert result.exit_code == 0, result.output
    assert browser.sign_in.authorized == []
    assert len(browser.sign_in.finished) == 1
    assert browser.sign_in.pasted == [PASTED]
    # The link is printed whole on one line so it copies in one piece.
    assert "  " + PastedAttempt.url + "\n" in result.stderr
    assert "says it cannot connect" in result.stderr
    assert "works for 10 minutes" in result.stderr
    assert "Address from the browser" in result.stderr
    # stdout stays the machine-readable summary.
    assert PastedAttempt.url not in result.stdout
    assert PASTED not in result.stdout
    assert saved_values(browser)["token"] == TOKEN


def _raises(self: object) -> str:
    raise RuntimeError("PRIVATE_DETAIL")


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("url", "https://chat.example/\x1b[2J"),
        ("url", property(_raises)),
        ("redirect_uri", " "),
        ("redirect_uri", None),
        ("valid_for", float("inf")),
        ("valid_for", 0),
        ("valid_for", True),
    ],
)
def test_an_invalid_pasted_sign_in_is_refused_before_it_is_shown(
    browser, monkeypatch, attribute, value
):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    monkeypatch.setattr(PastedAttempt, attribute, value)
    result = browser.cli.invoke(
        ["auth", "login", "--no-browser"], input=f"\n\n{PASTED}\n"
    )
    assert result.exit_code == 1
    assert "invalid sign-in link" in result.stderr
    assert "Address from the browser" not in result.stderr
    assert "PRIVATE_DETAIL" not in result.output
    assert "\x1b[2J" not in result.output
    assert browser.sign_in.finished == []
    assert saved_files(browser.cli.config_dir) == original


def test_an_unusable_paste_is_explained_before_asking_again(browser):
    seed_browser_sign_in(browser)
    browser.sign_in.paste_attempts = 2
    result = browser.cli.invoke(
        ["auth", "login", "--no-browser"], input="\n\nnot it\n" + PASTED + "\n"
    )
    assert result.exit_code == 0, result.output
    assert browser.sign_in.pasted == ["not it", PASTED]
    assert "That is not the address the service sent you to." in result.stderr


def test_a_failed_pasted_sign_in_never_repeats_the_address(browser):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    browser.sign_in.error = AuthenticationError(
        "oauth_authorization_denied",
        message="The browser sign-in was cancelled or denied",
    )
    result = browser.cli.invoke(
        ["auth", "login", "--no-browser"], input=f"\n\n{PASTED}\n"
    )
    assert result.exit_code == 1
    assert "cancelled or denied" in result.stderr
    # Only the terminal's echo of the paste itself may show it, once.
    assert result.output.count(PASTED) <= 1
    assert saved_files(browser.cli.config_dir) == original


def test_no_browser_is_refused_before_prompting_when_unsupported(browser):
    configured_workspaces(browser)
    browser.with_hook(pasted=False)
    result = browser.cli.invoke(["auth", "login", "--no-browser"], input="")
    assert result.exit_code == 2
    # No method of the saved workspace's provider can use it, so login does
    # not offer it, whatever other installed providers offer.
    assert "Unknown option" in result.output
    assert "Address from the browser" not in result.output


def test_a_missing_browser_points_at_no_browser(browser):
    seed_browser_sign_in(browser)
    browser.sign_in.error = BrowserUnavailableError("Could not open a browser here.")
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 2
    hint = unwrapped(result.output)
    assert f"approve the {APP_METHOD} sign-in on another device" in hint
    assert f"sign in with the {TOKEN_METHOD} method" in hint
    assert hint.endswith("Use --no-browser or --method.")


def test_a_single_ctrl_c_at_the_paste_prompt_cancels(browser):
    seed_browser_sign_in(browser)
    original = saved_files(browser.cli.config_dir)
    # End of input at the prompt is how CliRunner delivers an abort.
    result = browser.cli.invoke(["auth", "login", "--no-browser"], input="\n\n")
    assert result.exit_code == 1
    assert "Cancelled" in result.output
    assert browser.sign_in.finished == []
    assert saved_files(browser.cli.config_dir) == original


def test_no_browser_without_any_approval_points_to_the_other_methods(browser):
    configured_workspaces(browser)
    registered = registry.registration_of(FAKE)
    typed = tuple(m for m in registered.sign_in if m.name != APP_METHOD)
    reregister(FAKE, registered.model_copy(update={"sign_in": typed}))
    result = browser.cli.invoke(["auth", "login", "--no-browser"], input="")
    assert result.exit_code == 2
    assert "Unknown option" in result.output
    help_ = browser.cli.invoke(["auth", "login", "--provider", FAKE, "--help"]).stdout
    assert "--no-browser" not in help_


def test_a_missing_browser_suggests_no_browser_only_when_supported(browser):
    seed_browser_sign_in(browser)
    browser.with_hook(pasted=False)
    browser.sign_in.error = BrowserUnavailableError("Could not open a browser here.")
    result = browser.cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 2
    hint = unwrapped(result.output)
    assert f"sign in with the {TOKEN_METHOD} method. Use --method." in hint
    assert "--no-browser" not in result.output


def test_a_terminal_shows_the_time_left_to_approve_in_the_browser(browser, monkeypatch):
    # Without a terminal, as in JSON mode, an approval is refused before it
    # starts, so only a terminal ever waits for one.
    configured_workspaces(browser)
    stream = TtyStream()
    use_consoles(
        monkeypatch,
        errors=Console(file=stream, force_terminal=True, color_system=None, width=100),
    )
    monkeypatch.setenv("TERM", "xterm")
    result = browser.cli.invoke(
        ["--output-format", "table", "auth", "login"], input="new-app\n\n"
    )
    assert result.exit_code == 0, result.output
    drawn = "\n".join(stream.frames())
    assert "▶ Waiting for you to approve the sign-in in the browser" in drawn
    assert "2:00 left; Ctrl-C stops waiting" in drawn
    assert "▶" not in stream.screen()
