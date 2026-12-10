"""Renewing a browser sign-in before a command uses it."""

import asyncio
import fcntl
import os
import signal
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scorch.application import authentication
from scorch.application.config import (
    LOCK_FILENAME,
    ConfigError,
    ScorchConfig,
    WorkspaceConfig,
    WorkspaceSelection,
    config_file,
    load_config,
    save_config,
    select_workspace,
    upsert_workspace,
)
from scorch.application.credentials import (
    RecordedAccount,
    SignIn,
    credentials_path,
    load_sign_in,
    store_of,
)
from scorch.application.errors import SIGN_IN_AGAIN, ApplicationError
from scorch.application.events import observe_stages
from scorch.cli import main
from scorch.errors import ChatError, ProviderError
from scorch.providers import registry
from scorch.providers.models import Identity
from scorch.providers.sign_in import Grant
from tests.support.cli_cleanup import FactoryCall
from tests.support.cli_harness import ConfigDirCli, assert_hidden, json_output
from tests.support.cli_services import (
    FakeRenewal,
    RenewalCall,
    ServedSignIn,
    serve_sign_in,
)
from tests.support.fake import APP_METHOD, FAKE, TOKEN_METHOD
from tests.support.keychain import FakeKeychain
from tests.support.registry import reregister
from tests.support.secrets import TOKEN
from tests.support.setup import saved_files, write_credentials

ACCOUNT = RecordedAccount(user_id="U1", workspace_id="T1")


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def browser_sign_in(
    token: str, refresh: str, *, expires: int, account: RecordedAccount = ACCOUNT
) -> SignIn:
    return SignIn(
        method="app",
        account=account,
        expires_at=at(expires),
        credentials={"token": token, "refresh_token": refresh},
    )


OLD = browser_sign_in("old-private", "old-refresh", expires=1000)
NEW = browser_sign_in("new-private", "new-refresh", expires=5000)


def renewal(sign_in: SignIn) -> Grant:
    """What the hook returns to renew into ``sign_in``."""
    return Grant(
        credentials=sign_in.credentials,
        expires_at=sign_in.expires_at,
        identity=sign_in.account.identity(),
    )


def save(directory: Path, sign_in: SignIn, *, store="file") -> None:
    write_credentials(
        directory,
        dict(sign_in.credentials),
        provider=FAKE,
        workspace="work",
        store=store,
        method=sign_in.method,
        account=sign_in.account,
        expires_at=sign_in.expires_at,
    )


class Flow:
    """The ``fake`` workspace with a browser sign-in due for renewal.

    ``renewal`` is the provider's renewal hook; ``served`` verifies the
    account the renewed credentials sign in as.
    """

    def __init__(
        self,
        config_dir: Path,
        selection: WorkspaceSelection,
        *,
        renewal: FakeRenewal,
        served: ServedSignIn,
    ) -> None:
        self.config_dir = config_dir
        self.selection = selection
        self.renewal = renewal
        self.served = served


@pytest.fixture
def flow(tmp_path: Path, isolated_registry: None) -> Flow:
    config = upsert_workspace(
        ScorchConfig(timeout=9),
        FAKE,
        "work",
        settings=WorkspaceConfig(include=("general",)),
    )
    config = upsert_workspace(
        config, FAKE, "personal", settings=WorkspaceConfig(include=("personal",))
    )
    save_config(config_file(tmp_path), config)
    save(tmp_path, OLD)
    write_credentials(
        tmp_path,
        {"token": "personal-private"},
        provider=FAKE,
        workspace="personal",
    )
    fake_renewal = FakeRenewal(renewal(NEW))
    served = serve_sign_in(
        FAKE,
        approval=fake_renewal.approval(),
        identity=Identity(user_id="U1", workspace_id="T1"),
    )
    return Flow(
        tmp_path,
        select_workspace(config, "work"),
        renewal=fake_renewal,
        served=served,
    )


def saved(flow: Flow, workspace="work") -> SignIn | None:
    config = load_config(config_file(flow.config_dir))
    return load_sign_in(flow.config_dir, select_workspace(config, workspace))


async def prepare(flow: Flow) -> SignIn:
    return await authentication.prepare_sign_in(flow.selection, flow.config_dir, 7)


async def test_rotated_credentials_verified_and_saved_before_use(flow: Flow):
    config_before = config_file(flow.config_dir).read_bytes()
    assert await prepare(flow) == NEW
    # Only the credential record changes; the portable settings file does not.
    assert config_file(flow.config_dir).read_bytes() == config_before
    assert saved(flow) == NEW
    personal = saved(flow, "personal")
    assert personal is not None
    assert personal.credentials == {"token": "personal-private"}
    assert store_of(flow.config_dir, flow.selection) == "file"
    # The hook receives the saved grant with the recorded account.
    assert flow.renewal.calls == [RenewalCall(grant=OLD.grant(), timeout=7)]
    assert flow.renewal.calls[0].grant.identity == Identity(
        user_id="U1", workspace_id="T1"
    )
    # The provider receives only its own credentials.
    assert flow.served.calls == [FactoryCall(credentials=NEW.credentials, timeout=7)]
    assert credentials_path(flow.config_dir).stat().st_mode & 0o777 == 0o600


async def test_unexpired_unchanged_credentials_do_not_verify_or_write(flow: Flow):
    flow.renewal.reply = OLD.grant()
    original = saved_files(flow.config_dir)
    assert await prepare(flow) == OLD
    assert saved_files(flow.config_dir) == original
    assert not flow.served.calls


@pytest.mark.parametrize(
    "error",
    [ProviderError("request_failed"), ValueError("new-private new-refresh")],
)
async def test_a_failed_refresh_is_raised_as_is_and_never_writes(flow: Flow, error):
    # The command reports it through its own sanitizing boundary.
    original = saved_files(flow.config_dir)
    flow.renewal.error = error
    with pytest.raises(type(error)) as caught:
        await prepare(flow)
    assert caught.value is error
    assert saved_files(flow.config_dir) == original
    assert not flow.served.calls


def test_a_command_reports_a_failed_refresh_without_its_text(
    flow: Flow, monkeypatch: pytest.MonkeyPatch
):
    original = saved_files(flow.config_dir)
    flow.renewal.error = ValueError("new-private new-refresh")
    cli = ConfigDirCli(monkeypatch, config_dir=flow.config_dir)
    result = cli.run("messages", "delete", "--preview", output_format="json")
    assert json_output(result)["error"]["code"] == "unexpected_error"
    assert result.exit_code == 1
    assert_hidden(result, values=("new-private", "new-refresh", "old-private"))
    assert saved_files(flow.config_dir) == original


@pytest.mark.parametrize(
    "identity",
    [
        Identity(user_id="U2", workspace_id="T1"),
        Identity(user_id="U1", workspace_id="T2"),
    ],
)
async def test_refresh_cannot_switch_user_or_workspace(flow: Flow, identity):
    original = saved_files(flow.config_dir)
    flow.served.provider.identity = identity
    with pytest.raises(ApplicationError, match="different user or workspace") as caught:
        await prepare(flow)
    assert caught.value.code == "identity_mismatch"
    assert saved_files(flow.config_dir) == original


async def test_a_renewal_naming_another_account_is_refused(flow: Flow):
    flow.renewal.reply = renewal(NEW).model_copy(
        update={"identity": Identity(user_id="U1", workspace_id="T2")}
    )
    with pytest.raises(ApplicationError, match="different user or workspace") as caught:
        await prepare(flow)
    assert caught.value.code == "identity_mismatch"
    assert saved(flow) == OLD


@pytest.mark.parametrize(
    "error",
    [
        ValueError("new-private new-refresh"),
        ProviderError("request_failed", message="Timed out"),
        KeyboardInterrupt(),
    ],
)
async def test_unconfirmed_rotation_is_kept_for_the_retry(flow: Flow, error):
    # The old refresh token may already be spent; losing the new one would
    # force a fresh sign-in, while every command re-checks the recorded IDs.
    flow.served.fail(error)
    with pytest.raises(type(error)) as caught:
        await prepare(flow)
    assert caught.value is error
    assert saved(flow) == NEW


ANOTHER_LOGIN = SignIn(method="token", credentials={"token": "another-login"})


@pytest.mark.parametrize("confirmed", [True, False], ids=["confirmed", "unconfirmed"])
async def test_a_rotation_never_overwrites_another_login(flow: Flow, confirmed: bool):
    flow.renewal.on_refresh = lambda: save(flow.config_dir, ANOTHER_LOGIN)
    if not confirmed:
        flow.served.fail(ValueError("offline"))
    with pytest.raises(ConfigError, match="changed during refresh"):
        await prepare(flow)
    assert saved(flow) == ANOTHER_LOGIN


async def test_refresh_keeps_settings_changed_meanwhile(flow: Flow):
    def change_scope():
        path = config_file(flow.config_dir)
        config = load_config(path)
        changed = WorkspaceConfig(include=("updated",))
        save_config(
            path,
            upsert_workspace(
                config.model_copy(update={"timeout": 42.0}),
                FAKE,
                "work",
                settings=changed,
            ),
        )

    flow.renewal.on_refresh = change_scope
    assert await prepare(flow) == NEW
    config = load_config(config_file(flow.config_dir))
    assert select_workspace(config, "work").settings.include == ("updated",)
    assert config.timeout == 42


@pytest.mark.parametrize("result", [None, {}, {"token": "new-private"}])
async def test_invalid_hook_result_is_rejected(flow: Flow, result):
    original = saved_files(flow.config_dir)
    flow.renewal.reply = result
    with pytest.raises(ChatError, match="invalid data"):
        await prepare(flow)
    assert saved_files(flow.config_dir) == original


async def test_manual_sign_ins_never_consult_browser_hooks(flow: Flow):
    manual = SignIn(method="token", credentials={"token": "session-a", "cookie": "d"})
    save(flow.config_dir, manual)
    assert await prepare(flow) == manual
    assert not flow.renewal.calls
    assert not flow.served.calls


async def test_a_workspace_without_a_sign_in_points_at_auth(flow: Flow):
    credentials_path(flow.config_dir).unlink()
    with pytest.raises(ConfigError, match="run 'scorch auth login'"):
        await prepare(flow)


async def test_a_sign_in_by_a_method_the_provider_dropped_asks_to_sign_in_again(
    flow: Flow,
):
    registered = registry.registration_of(FAKE)
    typed = tuple(m for m in registered.sign_in if m.name != APP_METHOD)
    reregister(FAKE, registered.model_copy(update={"sign_in": typed}))
    with pytest.raises(ConfigError, match=SIGN_IN_AGAIN):
        await prepare(flow)
    assert not flow.renewal.calls


@pytest.mark.parametrize("method", ["browser", "manual"])
async def test_a_sign_in_saved_before_methods_had_names_asks_to_sign_in_again(
    flow: Flow, method: str
):
    save(flow.config_dir, OLD.model_copy(update={"method": method}))
    with pytest.raises(ConfigError, match=SIGN_IN_AGAIN):
        await prepare(flow)
    assert not flow.renewal.calls
    assert not flow.served.calls


async def test_rotated_keychain_credentials_get_a_new_entry(
    flow: Flow, fake_keychain: FakeKeychain
):
    save(flow.config_dir, OLD, store="keychain")
    (old_entry,) = fake_keychain.entries
    assert await prepare(flow) == NEW
    (new_entry,) = fake_keychain.entries
    assert new_entry != old_entry
    assert saved(flow) == NEW
    assert "new-private" not in credentials_path(flow.config_dir).read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("store", "stages"),
    [
        ("file", ["renewing"]),
        # The keychain is read before the renewal, read again to compare,
        # and written.
        ("keychain", ["keychain", "renewing", "keychain", "keychain"]),
    ],
)
async def test_renewing_and_waiting_for_the_keychain_are_stages_of_their_own(
    flow: Flow, fake_keychain: FakeKeychain, store, stages
):
    save(flow.config_dir, OLD, store=store)
    reached: list[str] = []
    with observe_stages(lambda event: reached.append(event.stage)):
        assert await prepare(flow) == NEW
    assert reached == stages


THEIRS = browser_sign_in("their-private", "theirs", expires=9000)


@pytest.mark.parametrize("ours", ["fails", "succeeds"])
async def test_a_renewal_another_command_saved_first_is_adopted(flow: Flow, ours: str):
    # Two commands renewed one rotating token at once; whichever saved first
    # wins, and the other uses that saved renewal instead of failing.
    flow.renewal.on_refresh = lambda: save(flow.config_dir, THEIRS)
    if ours == "fails":
        flow.renewal.error = RuntimeError("refresh token already used")
    else:
        flow.renewal.reply = renewal(browser_sign_in("mine", "mine", expires=8000))
    assert await prepare(flow) == THEIRS
    assert saved(flow) == THEIRS


@pytest.mark.parametrize(
    "other",
    [
        THEIRS.model_copy(update={"account": RecordedAccount(user_id="U2")}),
        THEIRS.model_copy(update={"expires_at": at(500)}),
        ANOTHER_LOGIN,
    ],
    ids=["another-account", "not-later", "manual"],
)
async def test_anything_but_a_newer_renewal_of_the_same_account_still_stops(
    flow: Flow, other: SignIn
):
    flow.renewal.on_refresh = lambda: save(flow.config_dir, other)
    flow.renewal.error = RuntimeError("refresh token already used")
    with pytest.raises(RuntimeError, match="refresh token already used"):
        await prepare(flow)
    assert saved(flow) == other


async def test_a_renewal_without_an_account_keeps_the_recorded_one(flow: Flow):
    flow.renewal.reply = Grant(
        credentials={"token": "new-private"}, expires_at=at(5000)
    )
    renewed = await prepare(flow)
    assert renewed.account == ACCOUNT
    assert saved(flow) == renewed


@pytest.mark.parametrize("verified", [True, False], ids=["confirmed", "unconfirmed"])
async def test_a_renewal_that_cannot_be_saved_says_to_sign_in_again(
    flow: Flow, fake_keychain: FakeKeychain, verified: bool
):
    save(flow.config_dir, OLD, store="keychain")
    if not verified:
        flow.served.fail(TimeoutError())
    fake_keychain.write_error = RuntimeError("backend said new-private")
    with pytest.raises(ConfigError) as caught:
        await prepare(flow)
    message = str(caught.value)
    assert "run 'scorch auth login'" in message
    assert "nothing was changed" not in message
    assert "new-private" not in message


STOPS = pytest.mark.parametrize(
    "sent", [signal.SIGTERM, signal.SIGHUP], ids=lambda sent: signal.Signals(sent).name
)
# The commands that sign in with the saved sign-in, renewing a due one first.
SIGNED_IN = pytest.mark.parametrize(
    "args",
    [("messages", "delete", "--preview"), ("pin", "--no-confirm"), ("auth", "check")],
    ids=["cleanup", "pin", "auth-check"],
)
# A sign-in with a typed token, whose secrets arrive on standard input.
TYPED_SIGN_IN = ("--method", TOKEN_METHOD, "--secrets-stdin")


def _stop(sent: signal.Signals) -> None:
    """Send ``sent``, as a service manager's stop or a closed terminal does."""
    # Unhandled, the stop would end the process, and the test run with it.
    assert signal.getsignal(sent) not in (signal.SIG_DFL, signal.SIG_IGN)
    signal.raise_signal(sent)


@STOPS
@pytest.mark.parametrize(
    ("args", "renews"),
    [
        (("messages", "delete", "--preview"), True),
        (("pin", "--no-confirm"), True),
        (("auth", "check"), False),
        (("auth", "login", *TYPED_SIGN_IN), False),
        (("auth", "reset", *TYPED_SIGN_IN), False),
    ],
    ids=["cleanup", "pin", "auth-check", "auth-login", "auth-reset"],
)
def test_a_stop_while_signing_in_is_a_cancellation_that_keeps_the_rotation(
    flow: Flow, monkeypatch: pytest.MonkeyPatch, args, renews: bool, sent
):
    # A service manager's stop arrives while the account is verified: for a
    # renewal, after the old refresh token may have been spent.
    stops = [sent]

    async def stopped() -> None:
        if stops:
            _stop(stops.pop())
            await asyncio.sleep(60)

    flow.served.on_exit = stopped
    cli = ConfigDirCli(monkeypatch, config_dir=flow.config_dir)
    result = cli.run(*args, output_format="json", input=f"{TOKEN}\n\n")
    assert json_output(result)["error"]["code"] == "cancelled"
    assert result.exit_code == 1
    assert saved(flow) == (NEW if renews else OLD)
    assert signal.getsignal(sent) == signal.SIG_DFL


@STOPS
@SIGNED_IN
def test_a_stop_ends_a_wait_for_the_keychain_at_once(
    flow: Flow, fake_keychain: FakeKeychain, monkeypatch: pytest.MonkeyPatch, args, sent
):
    save(flow.config_dir, OLD, store="keychain")
    original = saved_files(flow.config_dir)
    answered: list[str] = []
    stops = [sent]

    def unlocking(locator: str) -> None:
        # The keychain waits for its user to unlock it, and the stop arrives.
        if stops:
            _stop(stops.pop())
            answered.append(locator)

    fake_keychain.on_get = unlocking
    cli = ConfigDirCli(monkeypatch, config_dir=flow.config_dir)
    result = cli.run(*args, output_format="json")
    assert json_output(result)["error"]["code"] == "cancelled"
    assert answered == []
    assert saved_files(flow.config_dir) == original
    assert not flow.renewal.calls


@STOPS
def test_a_stop_ends_a_wait_for_another_command_s_lock_at_once(
    flow: Flow, monkeypatch: pytest.MonkeyPatch, sent
):
    # Another command holds the configuration directory while a sign-in
    # would save; the stop reaches the thread blocked in the lock.
    original = saved_files(flow.config_dir)
    held = os.open(flow.config_dir / LOCK_FILENAME, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX)
    released = threading.Event()

    def release() -> None:
        # As the other command finishing would, should the stop not end
        # the wait.
        released.set()
        fcntl.flock(held, fcntl.LOCK_UN)

    blocked = threading.main_thread().ident
    assert blocked is not None

    def waiting() -> None:
        threading.Timer(0.05, signal.pthread_kill, (blocked, sent)).start()

    monkeypatch.setattr(main, "announce_lock_wait", waiting)
    cli = ConfigDirCli(monkeypatch, config_dir=flow.config_dir)
    safety = threading.Timer(5, release)
    safety.start()
    try:
        result = cli.run(
            "auth", "login", *TYPED_SIGN_IN, output_format="json", input=f"{TOKEN}\n\n"
        )
    finally:
        safety.cancel()
        os.close(held)
    assert not released.is_set()
    assert json_output(result)["error"]["code"] == "cancelled"
    assert saved_files(flow.config_dir) == original


@STOPS
def test_a_stop_lets_a_renewed_sign_in_finish_saving(
    flow: Flow, fake_keychain: FakeKeychain, monkeypatch: pytest.MonkeyPatch, sent
):
    save(flow.config_dir, OLD, store="keychain")
    stops = [sent]
    write = fake_keychain.set_password

    def unlocking(service: str, username: str, password: str) -> None:
        # The renewal's save waits for the keychain, and the stop arrives.
        if stops:
            _stop(stops.pop())
        write(service, username, password)

    monkeypatch.setattr(fake_keychain, "set_password", unlocking)
    cli = ConfigDirCli(monkeypatch, config_dir=flow.config_dir)
    result = cli.run("messages", "delete", "--preview", output_format="json")
    assert json_output(result)["error"]["code"] == "cancelled"
    assert saved(flow) == NEW
