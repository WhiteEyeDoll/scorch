import asyncio

import pytest
import typer
from keyring.errors import KeyringLocked
from pydantic import BaseModel, ValidationError
from typer.testing import CliRunner

from scorch.application import workspaces
from scorch.application.config import (
    ALIAS_RULE,
    WorkspaceConfig,
    load_config,
    matching_workspaces,
    save_config,
    upsert_workspace,
)
from scorch.application.credentials import RecordedAccount, SignIn, credentials_path
from scorch.application.errors import RESET_ACCOUNT, SIGN_IN, add_inclusions
from scorch.cli.console import read_answer
from scorch.errors import ProviderError, RefusedInputError
from scorch.providers import registry
from scorch.providers.models import Identity
from scorch.providers.sign_in import CredentialField, EnteredValues, SignInMethod
from tests.support.cli_cleanup import (
    FactoryCall,
    update_yaml,
)
from tests.support.cli_harness import json_output
from tests.support.cli_services import serve_sign_in
from tests.support.fake import FAKE, TOKEN_METHOD
from tests.support.items import LABELLED_ME
from tests.support.providers import GET_IDENTITY
from tests.support.registry import reregister
from tests.support.reports import unwrapped
from tests.support.secrets import (
    COOKIE,
    OLD_TOKEN,
    OTHER_TOKEN,
    TOKEN,
    assert_private,
)
from tests.support.setup import (
    SETUP_REPORT,
    bind,
    replace_config_with_workspace,
    saved_credentials,
    saved_files,
    saved_settings,
    saved_sign_in,
    saved_store,
    saved_timeout,
    seed_workspace,
    write_credentials,
)

pytestmark = pytest.mark.usefixtures("offline_registry")

# The account auth verifies and records with the saved credentials.
BOUND = RecordedAccount(
    user_id=LABELLED_ME.user_id, workspace_id=LABELLED_ME.workspace_id
)


def signed_in(values: dict[str, str]) -> SignIn:
    """A manual sign-in for the account the fake provider verifies."""
    return SignIn(method="token", account=BOUND, credentials=values)


def test_auth_check_is_noninteractive_read_only_and_only_fetches_identity(cli, served):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    # Without a terminal, any prompt would cancel the check.
    result = cli.invoke(["--output-format", "json", "--timeout", "7", "auth", "check"])
    assert result.exit_code == 0, result.output
    assert json_output(result) == {
        **SETUP_REPORT,
        "status": "verified",
        "credential_store": "file",
        "directory": str(cli.config_dir),
        "credentials": {"location": "file"},
        "identity": {
            "user_id": LABELLED_ME.user_id,
            "workspace_id": LABELLED_ME.workspace_id,
        },
    }
    assert saved_files(cli.config_dir) == original
    assert served.calls == [
        FactoryCall(credentials={"token": OLD_TOKEN, "cookie": COOKIE}, timeout=7)
    ]
    assert served.provider.log == [GET_IDENTITY]
    assert served.opened == served.closed == 1
    assert_private(result)


@pytest.mark.parametrize("secret", [False, True])
def test_a_prompt_escapes_its_label_and_keeps_raw_defaults_hidden_as_needed(secret):
    prompt_app = typer.Typer()
    answers = []
    default = TOKEN if secret else "value\u202eabc\u202c"

    @prompt_app.command()
    def enter():
        answers.append(read_answer("Label\u202e", default=default, secret=secret))

    result = CliRunner().invoke(prompt_app, [], input="\n")
    assert result.exit_code == 0, result.output
    assert answers == [default]
    assert result.stdout == ""
    assert r"Label\u202e" in result.stderr
    assert "\u202e" not in result.stderr
    assert "\u202c" not in result.stderr
    assert (r"value\u202eabc\u202c" in result.stderr) == (not secret)
    assert_private(result)


def test_auth_operational_verification_error_exits_one_without_saving(cli, served):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    served.fail(ProviderError("request_failed", message="Safe operational failure"))
    result = cli.invoke(["auth", "check"])
    assert result.exit_code == 1, result.output
    assert "Safe operational failure (request_failed)." in result.output
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    assert_private(result)


def test_auth_noninteractive_entry_refuses_even_with_the_provider_given(cli, served):
    result = cli.run("auth", "login", "--provider", FAKE)
    assert result.exit_code != 0
    assert "terminal" in result.output
    assert "--secrets-stdin" in result.output
    assert not cli.config_file.exists()
    assert served.calls == []


def test_auth_signs_in_a_configured_workspace_using_hidden_prompts(
    *, terminal, cli, served
):
    replace_config_with_workspace(cli.config_dir, FAKE)
    config_before = cli.config_file.read_bytes()
    terminal.stdin = True
    result = cli.run(
        "auth",
        "login",
        output_format="table",
        input=f"{TOKEN}\n{COOKIE}\n",
    )
    assert result.exit_code == 0, result.output
    # auth writes only the credential record, never config.yaml.
    assert cli.config_file.read_bytes() == config_before
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": TOKEN, "cookie": COOKIE}
    )
    assert saved_store(cli.config_dir) == "keychain"
    # A hidden prompt never echoes the answer, which assert_private checks.
    assert "Access token" in result.output
    assert "Session cookie" in result.output
    # The rest of the panel is test_snapshots.py's sign-in output.
    assert "Credentials OS keychain" in unwrapped(result.stdout)
    assert served.provider.log == [GET_IDENTITY]
    assert served.opened == served.closed == 1
    assert (cli.config_dir / "credentials.yaml").stat().st_mode & 0o777 == 0o600
    assert_private(result)


def test_auth_adds_a_new_workspace_once_signed_in(terminal, cli, served):
    terminal.stdin = True
    result = cli.run("auth", "login", "--provider", FAKE, input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 0, result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": TOKEN, "cookie": COOKIE}
    )
    assert load_config(cli.config_file).providers[FAKE].workspaces == {
        "work": WorkspaceConfig()
    }
    panel = unwrapped(result.stdout)
    advice = add_inclusions("work")
    assert f"Next {advice[:1].upper()}{advice[1:]}" in panel
    assert_private(result)


def test_a_new_workspace_without_a_provider_asks_for_one(terminal, cli, served):
    terminal.stdin = True
    others = [name for name in registry.provider_names() if name != FAKE]
    assert others, "the prompt needs several installed providers"
    result = cli.run("auth", "login", input=f"{FAKE}\n{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 0, result.output
    assert "Provider (" in result.output
    assert list(load_config(cli.config_file).providers) == [FAKE]
    assert_private(result)


def test_signing_in_without_a_workspace_named_uses_the_default(terminal, cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    update_yaml(cli.config_file, lambda data: data.update(default="personal"))
    terminal.stdin = True
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 0, result.output
    assert saved_credentials(cli.config_dir, workspace="personal") == {"token": TOKEN}
    assert saved_credentials(cli.config_dir) == {"token": OLD_TOKEN, "cookie": COOKIE}


def _offers_no_browser(cli, *arguments: str) -> bool:
    result = cli.invoke(["auth", "login", *arguments, "--help"])
    assert result.exit_code == 0, result.output
    return "--no-browser" in result.stdout


def test_login_offers_only_the_named_provider_s_options(cli, served):
    elsewhere = {
        name: any(
            method.approves_elsewhere
            for method in registry.registration_of(name).sign_in
        )
        for name in registry.provider_names()
    }
    assert set(elsewhere.values()) == {True, False}, "needs both kinds installed"
    for name, offered in elsewhere.items():
        assert _offers_no_browser(cli, "--provider", name) is offered
        assert _offers_no_browser(cli, f"--provider={name}") is offered
    # Without a provider, help offers no provider's own options.
    assert not _offers_no_browser(cli)
    lacking = next(name for name, offered in elsewhere.items() if not offered)
    result = cli.invoke(["auth", "login", "--provider", lacking, "--no-browser"])
    assert result.exit_code == 2, result.output
    assert "Unknown option" in result.output
    assert not cli.config_file.exists()


# A method whose values are partly secret, and another with none.
GIVEN_FIELDS = (
    CredentialField(key="account", label="Account name", secret=False),
    CredentialField(key="token", label="Access token"),
    CredentialField(key="cookie", label="Session cookie", required=False),
)
SITE_METHOD = "site"


@pytest.fixture
def given(offline_registry, terminal):
    """The fake provider with ``GIVEN_FIELDS`` first, then a method that
    takes only a site's address."""
    served = serve_sign_in(FAKE, fields=GIVEN_FIELDS, check=None)
    site = SignInMethod(
        name=SITE_METHOD,
        summary="Name the site.",
        flow=EnteredValues(
            fields=(CredentialField(key="site", label="Site address", secret=False),)
        ),
    )
    registered = registry.registration_of(FAKE)
    reregister(
        FAKE, registered.model_copy(update={"sign_in": (*registered.sign_in, site)})
    )
    return served


def test_login_offers_each_method_s_values_but_never_a_secret_s(cli, given):
    result = cli.invoke(["auth", "login", "--provider", FAKE, "--help"])
    assert result.exit_code == 0, result.output
    text = unwrapped(result.stdout)
    for shown in (
        f"{TOKEN_METHOD} sign-in (default)",
        "--account",
        f"{SITE_METHOD} sign-in",
        "--site",
        "--secrets-stdin",
    ):
        assert shown in text
    # Secrets never go on the command line: --secrets-stdin names them.
    assert "--token" not in text
    assert "--cookie" not in text
    assert f"{TOKEN_METHOD}: Access token then Session cookie" in text


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_login_takes_every_value_given_without_asking(cli, given, output_format):
    result = cli.run(
        "auth",
        "login",
        "--provider",
        FAKE,
        "--account",
        "acme",
        "--secrets-stdin",
        output_format=output_format,
        input=f"{TOKEN}\n{COOKIE}\n",
    )
    assert result.exit_code == 0, result.output
    assert "Access token" not in result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"account": "acme", "token": TOKEN, "cookie": COOKIE}
    )
    assert matching_workspaces(load_config(cli.config_file), "work")
    assert_private(result)


def test_secrets_given_apart_at_a_terminal_are_typed_hidden_from_nothing_saved(
    terminal, cli, given
):
    # Typed at a terminal, a secret is never echoed, and with the option
    # Enter keeps no saved one.
    seed_workspace(cli.config_dir)
    terminal.stdin = True
    result = cli.run(
        "auth",
        "login",
        "--account",
        "acme",
        "--secrets-stdin",
        output_format="table",
        input=f"{TOKEN}\n{COOKIE}\n",
    )
    assert result.exit_code == 0, result.output
    assert "Access token" in result.stderr
    assert "Enter to keep existing" not in result.stderr
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"account": "acme", "token": TOKEN, "cookie": COOKIE}
    )
    assert_private(result)


def test_secrets_given_apart_in_json_mode_at_a_terminal_need_redirected_input(
    terminal, cli, given
):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.run(
        "auth",
        "login",
        "--account",
        "acme",
        "--secrets-stdin",
        output_format="json",
        input=f"{TOKEN}\n{COOKIE}\n",
    )
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "input_required"
    assert saved_files(cli.config_dir) == original
    assert_private(result)


def test_login_asks_only_for_the_values_not_given(terminal, cli, given):
    terminal.stdin = True
    result = cli.run(
        "auth", "login", "--provider", FAKE, "--account", "acme", input=f"{TOKEN}\n\n"
    )
    assert result.exit_code == 0, result.output
    assert "Account name" not in result.output
    assert "Access token" in result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"account": "acme", "token": TOKEN}
    )
    assert_private(result)


def test_without_asking_only_the_values_given_count(cli, given):
    seed_workspace(cli.config_dir)  # saved token and cookie
    original = saved_files(cli.config_dir)
    result = cli.run("auth", "login", "--account", "acme", output_format="json")
    assert result.exit_code == 2, result.output
    assert json_output(result)["error"]["code"] == "input_required"
    assert saved_files(cli.config_dir) == original
    assert given.calls == []


@pytest.mark.parametrize(
    ("workspace", "args", "instead"),
    [
        (None, ["--provider", FAKE], "name it with --workspace"),
        ("work", [], "name it with --provider"),
        ("work", ["--provider", FAKE], "give it with --account"),
        (
            "work",
            ["--provider", FAKE, "--account", "acme"],
            "give them on standard input with --secrets-stdin",
        ),
    ],
)
def test_a_sign_in_that_cannot_ask_names_what_to_give_instead(
    cli, given, workspace, args, instead
):
    result = cli.run("auth", "login", *args, workspace=workspace, output_format="json")
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "input_required"
    assert error["message"].endswith(f"; {instead}.")
    assert not cli.config_file.exists()
    assert given.calls == []


@pytest.mark.parametrize(
    ("args", "says"),
    [
        (["--site", "https://chat.example"], "Leave out --site."),
        (["--method", SITE_METHOD, "--secrets-stdin"], "takes no secret values"),
    ],
)
def test_values_a_method_does_not_take_are_refused_before_any_prompt(
    terminal, cli, given, args, says
):
    terminal.stdin = True
    result = cli.run("auth", "login", "--provider", FAKE, *args, input="")
    assert result.exit_code == 2, result.output
    assert says in unwrapped(result.output)
    assert "Access token" not in result.output
    assert not cli.config_file.exists()
    assert given.calls == []


def test_a_saved_workspace_keeps_its_provider(terminal, cli, served):
    # A workspace is selected by its alias alone, so it cannot move to
    # another provider; another alias can.
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    other = next(name for name in registry.provider_names() if name != FAKE)
    terminal.stdin = True
    result = cli.run("auth", "login", "--provider", other, input=f"{TOKEN}\n")
    assert result.exit_code == 2, result.output
    assert "saved for another provider" in unwrapped(result.output)
    assert saved_files(cli.config_dir) == original
    assert served.calls == []


@pytest.mark.parametrize(
    ("interrupted", "said"),
    [
        (True, "Cancelled after the credentials were saved"),
        (False, "Configuration must be a YAML mapping."),
    ],
    ids=["interrupt", "failure"],
)
def test_a_failure_after_saving_never_claims_nothing_was_saved(
    *, terminal, cli, served, monkeypatch, interrupted, said
):
    terminal.stdin = True
    if interrupted:

        def interrupt(*args, **kwargs):
            raise KeyboardInterrupt

        # No seam lets an interrupt land between saving the credentials and
        # adding the workspace, so the one write in between is replaced.
        monkeypatch.setattr(workspaces, "save_config", interrupt)
    else:

        def unreadable_config() -> None:
            cli.config_dir.mkdir(exist_ok=True)
            cli.config_file.write_text("- not a mapping\n")

        # Another command leaves config.yaml unreadable during verification.
        served.provider.on_identity = unreadable_config
    result = cli.run("auth", "login", "--provider", FAKE, input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code in (1, 2), result.output
    assert credentials_path(cli.config_dir).exists()
    message = " ".join(result.stderr.split())
    assert said in message
    assert "no credentials were saved" not in message
    if interrupted:
        # config only changes a saved workspace, so signing in again adds it.
        assert f"Run {SIGN_IN} again" in message
    assert_private(result)


def test_an_invalid_alias_is_refused_with_the_rule(cli, served):
    result = cli.run(
        "auth", "login", "--provider", FAKE, workspace="a.b", output_format="json"
    )
    assert result.exit_code == 2, result.output
    error = json_output(result)["error"]
    assert error["code"] == "invalid_configuration"
    assert ALIAS_RULE in error["message"]
    assert served.calls == []
    assert not credentials_path(cli.config_dir).exists()


def test_a_failed_sign_in_adds_no_workspace(terminal, cli, served):
    terminal.stdin = True
    served.fail(ProviderError("request_failed", message="Safe operational failure"))
    result = cli.run("auth", "login", "--provider", FAKE, input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 1, result.output
    assert not cli.config_file.exists()
    assert not credentials_path(cli.config_dir).exists()


def test_signing_in_again_keeps_the_saved_channels(terminal, cli, served):
    seed_workspace(cli.config_dir)
    before = cli.config_file.read_bytes()
    terminal.stdin = True
    result = cli.run("auth", "login", input=f"{TOKEN}\n\n")
    assert result.exit_code == 0, result.output
    assert cli.config_file.read_bytes() == before
    assert "Next" not in result.stdout


def test_auth_blank_keeps_existing_hidden_values_and_preserves_other_workspaces(
    terminal, cli, served
):
    before = seed_workspace(cli.config_dir, multiple=True)
    terminal.stdin = True
    result = cli.run("auth", "login", "--provider", FAKE, input="\n\n")
    assert result.exit_code == 0, result.output
    # Kept values stay in the store the record already uses.
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": OLD_TOKEN, "cookie": COOKIE}
    )
    assert saved_store(cli.config_dir) == "file"
    assert saved_credentials(cli.config_dir, workspace="personal") == {
        "token": OTHER_TOKEN
    }
    latest = load_config(cli.config_file)
    assert (
        latest.providers[FAKE].workspaces["personal"]
        == before.providers[FAKE].workspaces["personal"]
    )
    assert latest.providers["uninstalled"] == before.providers["uninstalled"]
    assert served.calls == [
        FactoryCall(credentials={"token": OLD_TOKEN, "cookie": COOKIE}, timeout=14)
    ]
    assert_private(result)


def test_auth_reset_clears_optional_cookie_and_requires_fresh_token(
    terminal, cli, served
):
    seed_workspace(cli.config_dir)
    terminal.stdin = True
    result = cli.invoke(["auth", "reset"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 0, result.output
    assert saved_sign_in(cli.config_dir) == signed_in({"token": TOKEN})
    assert served.calls == [FactoryCall(credentials={"token": TOKEN}, timeout=14)]
    assert_private(result)


def test_auth_reset_does_not_fall_back_to_old_required_token(terminal, cli, served):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.invoke(["auth", "reset"], input="\n\n")
    assert result.exit_code == 2
    assert "Required credentials" in result.output
    assert saved_files(cli.config_dir) == original
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("check", [False, True])
def test_auth_failed_verification_does_not_write(*, terminal, cli, served, check):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    served.fail(ProviderError("invalid_auth"))
    result = cli.invoke(["auth", "check" if check else "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 1
    assert "invalid_auth" in result.output
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    assert_private(result)


@pytest.mark.parametrize("raw_error", [False, True])
def test_auth_hides_unexpected_provider_and_pydantic_errors(
    *, terminal, cli, served, raw_error
):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    if raw_error:

        class Data(BaseModel):
            count: int

        try:
            Data.model_validate({"count": TOKEN})
        except ValidationError as error:
            served.fail(error)
    else:
        served.fail(RuntimeError(TOKEN))
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 1
    error = "ValidationError" if raw_error else "RuntimeError"
    assert f"Sign-in failed due to an unexpected error ({error})." in result.output
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    assert_private(result)


def test_auth_eof_cancels_without_saving_entered_token(terminal, cli, served):
    # Click's prompt turns both Ctrl-C and end of input into the same abort.
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n")
    assert result.exit_code == 1
    # auth writes credentials, never configuration.
    assert "Cancelled; no credentials were saved." in result.output
    assert saved_files(cli.config_dir) == original
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("error", [KeyboardInterrupt(), asyncio.CancelledError()])
def test_auth_verification_cancellation_never_saves(*, terminal, cli, served, error):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    served.fail(error)
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 1
    assert "Cancelled" in result.output
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    assert_private(result)


def test_auth_fresh_read_preserves_changes_during_verification(terminal, cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    terminal.stdin = True

    def update_during_verification():
        config = load_config(cli.config_file)
        settings = WorkspaceConfig(include=("latest-channel",))
        config = upsert_workspace(
            config.model_copy(update={"timeout": 24.0}),
            FAKE,
            "work",
            settings=settings,
        )
        config = upsert_workspace(
            config, FAKE, "added", settings=WorkspaceConfig(include=("added",))
        )
        save_config(cli.config_file, config)

    served.provider.on_identity = update_during_verification
    result = cli.run("auth", "login", "--provider", FAKE, input=f"{TOKEN}\n\n")
    assert result.exit_code == 0, result.output
    settings = saved_settings(cli.config_dir)
    assert settings.include == ("latest-channel",)
    assert saved_timeout(cli.config_dir) == 24
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": TOKEN, "cookie": COOKIE}
    )
    config = load_config(cli.config_file)
    assert "added" in config.providers[FAKE].workspaces
    assert "uninstalled" in config.providers
    assert served.calls == [
        FactoryCall(credentials={"token": TOKEN, "cookie": COOKIE}, timeout=14)
    ]
    assert_private(result)


def test_no_schema_provider_supports_manual_yaml_check_but_not_interactive_entry(
    terminal, cli, served
):
    manual = serve_sign_in("manual", fields=(), check=None)
    replace_config_with_workspace(cli.config_dir, "manual")
    # Credentials written by hand into credentials.yaml.
    write_credentials(
        cli.config_dir, {"key": TOKEN}, provider="manual", workspace="work"
    )
    original = saved_files(cli.config_dir)
    result = cli.invoke(["auth", "check"])
    assert result.exit_code == 0, result.output
    assert saved_files(cli.config_dir) == original
    assert manual.calls == [FactoryCall(credentials={"key": TOKEN}, timeout=30)]
    assert manual.provider.log == [GET_IDENTITY]
    terminal.stdin = True
    result = cli.invoke(["auth", "login"])
    assert result.exit_code == 2
    assert "no interactive sign-in" in result.output
    assert "auth check" in result.output
    assert saved_files(cli.config_dir) == original
    assert_private(result)


@pytest.mark.parametrize(
    "args",
    [
        ["auth", "check", "--reset"],
        ["auth", "check", "--manual"],
        ["auth", "check"],
    ],
)
def test_auth_invalid_check_never_creates_files(cli, served, args):
    result = cli.invoke(args)
    assert result.exit_code != 0
    assert not cli.config_dir.exists()
    assert served.calls == []


def test_auth_check_ambiguous_selection_does_not_prompt(cli, served):
    seed_workspace(cli.config_dir, multiple=True)
    original = saved_files(cli.config_dir)
    result = cli.invoke(["auth", "check"])
    assert result.exit_code != 0
    message = " ".join(result.output.split())
    assert "choose one ('scorch config list' lists them). Use --workspace." in message
    assert "config list" in message  # Where to find the aliases.
    assert saved_files(cli.config_dir) == original
    assert served.calls == []


def test_auth_check_missing_credentials_does_not_construct_provider(cli, served):
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.invoke(["auth", "check"])
    assert result.exit_code != 0
    assert "No saved credentials" in result.output
    assert served.calls == []


@pytest.mark.parametrize("check", [False, True])
def test_auth_text_shows_the_account_names_beside_their_ids(
    *, terminal, cli, served, check
):
    seed_workspace(cli.config_dir)
    terminal.stdin = True
    served.provider.identity = Identity(
        user_id=LABELLED_ME.user_id,
        workspace_id=LABELLED_ME.workspace_id,
        user="mallory\x1b[2J",
    )
    original = saved_files(cli.config_dir)
    result = cli.invoke(["auth", "check" if check else "login"], input="\n\n")
    assert result.exit_code == 0, result.output
    # Names come from the service: escaped, and left out when missing.
    panel = unwrapped(result.stdout)
    assert f"User mallory\\x1b[2J · {LABELLED_ME.user_id}" in panel
    assert f"Workspace {LABELLED_ME.workspace_id}" in panel
    assert "\x1b" not in result.stdout
    if check:
        assert saved_files(cli.config_dir) == original
    else:
        assert saved_sign_in(cli.config_dir) == signed_in(
            {"token": OLD_TOKEN, "cookie": COOKIE}
        )
    assert_private(result)


@pytest.mark.parametrize("check", [False, True])
def test_auth_verification_invalid_configuration_exits_two_without_saving(
    *, terminal, cli, served, check
):
    seed_workspace(cli.config_dir)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    served.fail(RefusedInputError("Invalid provider settings."))
    result = cli.invoke(["auth", "check" if check else "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 2
    assert "Invalid provider settings." in result.output
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    assert_private(result)


def test_auth_check_fails_closed_when_the_keychain_holding_secrets_is_unavailable(
    cli, served, fake_keychain
):
    seed_workspace(cli.config_dir, store="keychain")
    fake_keychain.available = False
    result = cli.invoke(["--output-format", "json", "auth", "check"])
    assert result.exit_code == 2, result.output
    assert "invalid_configuration" in result.output
    assert "unavailable" in result.output
    assert served.calls == []
    assert_private(result)


@pytest.mark.parametrize("entry", ["deleted", "malformed"])
def test_switching_accounts_needs_reset_even_when_the_keychain_entry_is_unreadable(
    *, terminal, cli, served, fake_keychain, entry
):
    # As in a directory copied to another machine: the keychain entry, which
    # holds the sign-in, cannot be read, but credentials.yaml still names the
    # account the alias was signed in as.
    seed_workspace(cli.config_dir)
    write_credentials(
        cli.config_dir,
        {"token": "old-token"},
        provider=FAKE,
        workspace="work",
        store="keychain",
        account=RecordedAccount(user_id="someone-else", workspace_id="elsewhere"),
    )
    for key in list(fake_keychain.entries):
        if entry == "deleted":
            del fake_keychain.entries[key]
        else:
            fake_keychain.entries[key] = "not a sign-in"
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 2, result.output
    assert RESET_ACCOUNT in unwrapped(result.output)
    assert saved_files(cli.config_dir) == original
    result = cli.invoke(["auth", "reset"], input=f"{TOKEN}\n\n")
    assert result.exit_code == 0, result.output
    assert_private(result)


def test_auth_never_moves_a_keychain_workspace_to_disk_without_an_explicit_switch(
    *, terminal, cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    assert cli.invoke(["config", "set", "credential-store", "keychain"]).exit_code == 0
    fake_keychain.available = False
    terminal.stdin = True
    # Entering new credentials cannot silently fall back to the file store.
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 2, result.output
    assert "config set credential-store file" in " ".join(result.output.split())
    assert saved_store(cli.config_dir) == "keychain"
    # The explicit switch works even though the old keychain entry is unreadable.
    result = cli.invoke(["config", "set", "credential-store", "file"])
    assert result.exit_code == 0, result.output
    assert "No saved credentials could be read" in unwrapped(result.stdout)
    assert saved_store(cli.config_dir) == "file"
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 0, result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": TOKEN, "cookie": COOKIE}
    )
    assert served.calls == [
        FactoryCall(credentials={"token": TOKEN, "cookie": COOKIE}, timeout=14)
    ]
    assert_private(result)


def test_a_locked_keychain_is_never_mistaken_for_no_credentials(
    *, terminal, cli, served, fake_keychain
):
    seed_workspace(cli.config_dir)
    assert cli.invoke(["config", "set", "credential-store", "keychain"]).exit_code == 0
    original = saved_files(cli.config_dir)
    entries = dict(fake_keychain.entries)
    fake_keychain.error = KeyringLocked("locked")
    terminal.stdin = True
    # Moving to the file store while locked would orphan the entry: refuse.
    result = cli.invoke(["config", "set", "credential-store", "file"])
    assert result.exit_code == 2, result.output
    assert "locked or refused access" in " ".join(result.output.split())
    # Signing in stops before anything is sent: a single-use code would be lost.
    result = cli.invoke(["auth", "login"], input=f"{TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 2, result.output
    assert served.calls == []
    assert saved_files(cli.config_dir) == original
    assert fake_keychain.entries == entries
    assert_private(result)


@pytest.mark.parametrize(
    "recorded",
    [{"user_id": "someone-else"}, {"workspace_id": "another-workspace"}],
    ids=["user", "workspace"],
)
def test_credentials_whose_account_changed_need_reset(
    *, terminal, cli, served, recorded
):
    # Approving the wrong workspace in a browser must not silently move the
    # alias, and with it every saved selector, to that workspace.
    seed_workspace(cli.config_dir)
    bind(cli.config_dir, **recorded)
    original = saved_files(cli.config_dir)
    result = cli.invoke(["--output-format", "json", "auth", "check"])
    assert result.exit_code == 2, result.output
    assert "identity_mismatch" in result.output
    assert RESET_ACCOUNT in unwrapped(result.output)
    assert saved_files(cli.config_dir) == original
    assert served.opened == served.closed == 1
    terminal.stdin = True
    # A plain sign-in refuses to move the alias to another account...
    result = cli.invoke(["auth", "login"], input="\n\n")
    assert result.exit_code == 2, result.output
    assert "another account" in result.output
    assert RESET_ACCOUNT in unwrapped(result.output)
    # The table names the workspace the service gave; JSON, which may be
    # saved or shared, only its IDs.
    assert f"The service calls it {LABELLED_ME.workspace}." in unwrapped(result.output)
    assert saved_files(cli.config_dir) == original
    terminal.stdin = False
    piped = cli.invoke(
        ["--output-format", "json", "auth", "login", "--secrets-stdin"],
        input=f"{OLD_TOKEN}\n{COOKIE}\n",
    )
    assert piped.exit_code == 2, piped.output
    error = json_output(piped)["error"]
    assert error["code"] == "identity_mismatch"
    assert f"workspace ID {LABELLED_ME.workspace_id}" in error["message"]
    assert LABELLED_ME.workspace not in piped.output
    assert saved_files(cli.config_dir) == original
    terminal.stdin = True
    # ...and --reset records the account the credentials now belong to.
    result = cli.invoke(["auth", "reset"], input=f"{OLD_TOKEN}\n{COOKIE}\n")
    assert result.exit_code == 0, result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": OLD_TOKEN, "cookie": COOKIE}
    )
    assert cli.invoke(["auth", "check"]).exit_code == 0
    assert_private(result)


@pytest.fixture
def conditional_cookie(served):
    """A schema whose cookie applies only to session tokens, as some services'
    browser sessions need one."""
    fields = (
        CredentialField(key="token", label="Access token"),
        CredentialField(
            key="cookie",
            label="Session cookie",
            prompt_when=lambda values: values.get("token", "").startswith("session-"),
        ),
    )
    method = SignInMethod(
        name=TOKEN_METHOD, summary="Paste a token.", flow=EnteredValues(fields=fields)
    )
    reregister(
        FAKE, registry.registration_of(FAKE).model_copy(update={"sign_in": (method,)})
    )
    return fields


def test_auth_asks_for_the_cookie_only_after_a_browser_token(
    *, terminal, cli, served, conditional_cookie
):
    terminal.stdin = True
    replace_config_with_workspace(cli.config_dir, FAKE)
    result = cli.run("auth", "login", "--provider", FAKE, input="app-token\n")
    assert result.exit_code == 0, result.output
    assert "Access token" in result.output
    assert "Session cookie" not in result.output
    assert saved_sign_in(cli.config_dir) == signed_in({"token": "app-token"})
    assert served.calls == [
        FactoryCall(credentials={"token": "app-token"}, timeout=30.0)
    ]

    result = cli.invoke(["auth", "login"], input=f"session-token\n{COOKIE}\n")
    assert result.exit_code == 0, result.output
    assert "Access token (Enter to keep existing)" in result.output
    # No cookie was saved, so there is none to keep.
    assert "Session cookie:" in result.output
    assert saved_sign_in(cli.config_dir) == signed_in(
        {"token": "session-token", "cookie": COOKIE}
    )
    assert_private(result)


def test_auth_requires_the_cookie_for_a_browser_token(
    *, terminal, cli, served, conditional_cookie
):
    replace_config_with_workspace(cli.config_dir, FAKE)
    original = saved_files(cli.config_dir)
    terminal.stdin = True
    result = cli.run("auth", "login", "--provider", FAKE, input="session-token\n\n")
    assert result.exit_code == 2, result.output
    assert "Required credentials are missing" in result.output
    assert saved_files(cli.config_dir) == original
    assert served.calls == []


def test_auth_drops_a_saved_cookie_when_the_new_token_does_not_use_one(
    *, terminal, cli, served, conditional_cookie
):
    seed_workspace(cli.config_dir)  # saved token and cookie
    terminal.stdin = True
    result = cli.invoke(["auth", "login"], input="app-token\n")
    assert result.exit_code == 0, result.output
    assert saved_sign_in(cli.config_dir) == signed_in({"token": "app-token"})
    assert served.calls == [FactoryCall(credentials={"token": "app-token"}, timeout=14)]
    assert_private(result)
