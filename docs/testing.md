# Test suite

[Documentation index](README.md) · [Development](development.md) · [Design overview](design/README.md) · [Agent guidance](../AGENTS.md)

Scorch has one pytest suite, run with **pytest**, **pytest-asyncio**, **pytest-cov**, and **pytest-socket**. It uses synthetic data, fake providers, mocked SDK methods, and local HTTP servers, never a real account on a chat service. Passing it proves the behaviour it exercises and nothing more: it is not a security audit and not proof that a cleanup removes everything.

## Running tests

With Python 3.14 or newer and uv, from the repository root:

```sh
uv sync --locked
uv run pytest
```

Run the smallest relevant part while you work:

```sh
uv run pytest tests/cleanup/
uv run pytest tests/application/
uv run pytest tests/cli/cleanup/
uv run pytest tests/cli/rendering/
uv run pytest tests/providers/slack/
uv run pytest tests/providers/slack/transport/
uv run pytest tests/providers/zulip/
uv run pytest tests/scripts/
```

One module, a keyword, or a single test:

```sh
uv run pytest tests/cli/cleanup/test_teardown.py
uv run pytest tests/cleanup/test_plan_privacy.py -k copy
uv run pytest tests/test_harness.py::test_loopback_connections_remain_available_for_transport_tests
```

List the tests without running them:

```sh
uv run pytest --collect-only -q
```

Select tests by directory or name; there are no `unit` or `integration` markers. Test counts change with parametrization and are deliberately not documented.

## Layout

| Directory                                                               | What it tests                                                                                                                    | Against                                                       |
| ----------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| [`tests/cleanup/`](../tests/cleanup/)                                   | The engines for messages, files, and reactions: scope, identity, date limits, message actions, redaction, cancellation, partial outcomes | The real engines and in-memory providers                      |
| [`tests/application/`](../tests/application/)                           | The application layer's flows through a front end's fake callbacks: what a sign-in asks for and when it asks someone to approve, a declined change, and what a run records instead of raising | The real flows with fake prompts and run callbacks, the shared fakes, and temporary configuration directories |
| [`tests/cli/cleanup/`](../tests/cli/cleanup/)                           | The cleanup commands: channels and exclusions, preview, confirmation, frozen scope, reports, dates, progress and the stages it says, long plans in the pager, teardown, identity binding, runs with pins; shared behaviour once per subject | The Typer app with an isolated configuration and the engine's fake provider registered as `fake` |
| [`tests/cli/pin/`](../tests/cli/pin/)                                   | The `pin` command: resolution, the preview, confirmation, what it writes to `pins.yaml`                                          | The Typer app with a pinning fake provider                    |
| [`tests/cli/rendering/`](../tests/cli/rendering/)                       | Report models and payloads, identity labels, escaping, layout, colours, and result summaries                                    | Rich renderables and captured consoles                        |
| Other [`tests/cli/`](../tests/cli/) modules                             | `config`, `auth`, and the application layer's files, credential stores, and token renewal, through the commands; output-mode detection, usage privacy, every error code, the progress line, the CLI's module boundaries | `CliRunner`, fake sign-in hooks, temporary files and consoles |
| [`tests/providers/`](../tests/providers/)                               | Registration, provider factories and their resource contexts, credential metadata, observers, the shared rules of resolution and of the share messages a file listing judges; and every built-in provider held to the shared contracts once: its runtime conformance (`test_conformance.py`), the rules its changes, files, and resolution keep (`test_provider_rules.py`), and its own words (`test_provider_text.py`): no CLI option or command in anything it registers, declares, reports, or gives as a reason an item is not eligible, every code it reports worded and its own codes apart from the shared ones, and every example of its channel syntax accepted by its parser | The registry and factory contracts, each built-in provider's `PROFILE`, and the local server in `tests/support/wire.py` |
| [`tests/providers/slack/`](../tests/providers/slack/)                   | Slack's channel syntax and resolution, channel listing and permissions, identity binding, discovery, files, reactions, changes, error classification | Mocked SDK methods returning real SDK response objects        |
| [`tests/providers/slack/oauth/`](../tests/providers/slack/oauth/)       | PKCE settings, authorization, state and callback validation, token renewal, the callback server's lifetime                      | Mocked exchanges, a fake browser, a local callback server     |
| [`tests/providers/slack/transport/`](../tests/providers/slack/transport/) | What the SDK actually sends: encoding, rate-limit retries, search restarts, redirects, proxies, credentials, cancellation, sessions | The real SDK and aiohttp against local HTTP servers           |
| [`tests/providers/zulip/`](../tests/providers/zulip/)                   | Zulip's registration and session safeguards, channel syntax and resolution, identity and the organisation's settings and groups, discovery, files and their shares, reactions, changes and how each answer is judged, error classification | The real `zulip` SDK against `ZulipServer`, a scripted Zulip server on the local server in `tests/support/wire.py`, from the `zulip`, `url`, `client`, and `provider` fixtures in its `conftest.py` |
| [`tests/scripts/slack/test_seeding.py`](../tests/scripts/slack/test_seeding.py) | Slack's live seeding, and through it the order and the manifest every provider's seeding shares (`integration/seeding.py`): every item kind recorded as pending before it is sent, unanswered and unrecordable requests left pending and never repeated, unconfirming answers, an existing manifest kept, the joined and unarchived preflight | `FakeSlack` in [`support.py`](../tests/scripts/slack/support.py): named SDK-method mocks that record each request with the manifest on disk |
| [`tests/scripts/slack/test_create_test_data.py`](../tests/scripts/slack/test_create_test_data.py) | The test-data command through Slack's seeding: preview by default, `--apply` and its confirmation, the marked directory, the recorded account, option parsing, references refused before any request, saved credentials, failures without credentials, rate-limit notices | `FakeSlack` through the command's `seeding` seam |
| [`tests/scripts/zulip/test_seeding.py`](../tests/scripts/zulip/test_seeding.py) | Zulip's live seeding: every item kind recorded as pending before it is sent, unanswered, refused, and unrecordable requests left pending and never repeated, unconfirming answers, Zulip's shapes and their follow-ups, replies in a topic of their own, uploads confirmed linked by their message, the subscribed and unarchived preflight, nothing posted to what is not a channel's ID | `SeedingZulip` in [`support.py`](../tests/scripts/zulip/support.py), on the scripted Zulip server: records each request with the manifest on disk |
| [`tests/scripts/zulip/test_create_test_data.py`](../tests/scripts/zulip/test_create_test_data.py) | The test-data command for a Zulip alias: Zulip's seeding chosen by the alias's provider, its references and emoji names refused before any request, the manifest, the recorded account | `SeedingZulip` through the command's `seeding` seam |
| [`tests/scripts/slack/test_target.py`](../tests/scripts/slack/test_target.py) | The live suite's Slack target, and through it the start-up and close every provider's target shares (`integration/target.py`): it holds its own directory, the developer's `SCORCH_*` variables never reach its CLI calls, setup-alias calls use the verified account, an account change stops the call, read-backs cover every page or fail, renames refused by policy, and each CLI document is read into its report model, which refuses anything outside the contract | `FakeSlack` through the target's `connect` seam |
| [`tests/scripts/zulip/test_target.py`](../tests/scripts/zulip/test_target.py) | The live suite's Zulip target and `sign-in`: `me`'s credentials saved under the alias from the server's state, the other user required to be someone else, channels made for both members and archived by the owner unless the run keeps them, set-up sent as the person named, and read-backs | The scripted Zulip server through the target's `connect` seam |
| [`tests/scripts/zulip/test_server.py`](../tests/scripts/zulip/test_server.py) | The local Zulip server's command: every service from a pinned image, every password on standard input and never on a command line, the private certificate and state, waits that give up, a running pod refused, and `down` removing everything | A fake podman and a fake server; `fetch` against a loopback HTTP server |
| [`tests/scripts/test_integration_directory.py`](../tests/scripts/test_integration_directory.py) | The live suite's own directory: the real configuration directory, by default or as `SCORCH_CONFIG_DIR` names it, unmarked ones, and ones with linked files refused, one run at a time (in a real subprocess), leftover exclusions and pins cleared | Temporary directories |
| [`tests/cli/test_config_file.py`](../tests/cli/test_config_file.py)                       | The YAML schema, list normalization, workspace isolation, private atomic saves                                                   | Temporary files                                               |
| [`tests/test_architecture.py`](../tests/test_architecture.py) | That no library package imports a front end, with the front ends listed once as `FRONT_ENDS`, that the application layer imports no Typer, Click, or Rich, and that a front end opens no provider and runs no engine cleanup but through the application layer | The package's source |
| [`tests/test_harness.py`](../tests/test_harness.py)                     | The socket guard, local sockets, the rules that test modules do not import each other and that the engine, CLI, and shared support suites import no built-in provider's code or test support, and that CI never rewrites snapshots | The harness itself                                            |
| [`tests/test_imports.py`](../tests/test_imports.py) | That every module of the package imports as the first import of a fresh process, so no import cycle depends on import order | The package in child processes |
| [`tests/test_library_guide.py`](../tests/test_library_guide.py) | That every Python example in the [library reference](library.md) imports and runs offline, and the custom provider drives the engine | The examples themselves |
| [`tests/test_conventions.py`](../tests/test_conventions.py)             | What ruff cannot check: banned pydantic escape hatches, configuration only in the shared bases, the bases' settings, every model subclassing a base and keeping its settings, limit exemptions, no `pylint:` pragma, and no `get_args` outside `Choice`, in the tests too |
| [`tests/test_errors.py`](../tests/test_errors.py), [`tests/test_models.py`](../tests/test_models.py) | Provider errors: safe codes, stopping, and fallbacks; the record base refusing unknown fields without echoing them |
| [`tests/scripts/test_check_release.py`](../tests/scripts/test_check_release.py) | The release check: archive contents, documentation links, whitespace, stages, and process cleanup |
| [`tests/scripts/test_check_install.py`](../tests/scripts/test_check_install.py) | The clean-install checker: fresh environments, dependency health, and local CLI probes | Mocked environments and commands |
| [`tests/scripts/test_integration_runner.py`](../tests/scripts/test_integration_runner.py) | The live suite's runner: the acknowledgement, the directory, the cleared `SCORCH_*` variables, and its pytest arguments |
| [`integration/`](../integration/) (opt-in)                              | The real CLI against a disposable workspace: what every provider keeps alike, such as moving credentials between stores, in `integration/` itself, and each provider's own tests in its package, such as `integration/slack/`, which run only for an alias of that provider and skip otherwise; run only through `python -m scripts.integration_tests` | A real workspace of the provider |

Mocked-method tests and transport tests answer different questions. A mocked SDK method proves what the adapter decides; only a local HTTP server proves what the SDK puts on the wire. Both run without credentials. A few CLI tests deliberately connect the registry, credentials, and reference validation end to end; keep them narrow, and never add provider logic or SDK calls to CLI code to make them pass.

## Fixtures and fakes

Fixtures shared within a suite live in the nearest `conftest.py`. Code reused across suites lives in [`tests/support/`](../tests/support/); the OAuth, transport, and script suites keep theirs in a local `support.py`. The main shared pieces:

- [`tests/support/providers.py`](../tests/support/providers.py): the one typed fake provider for engine tests. `CoreProvider` only reads and lists nothing, and `FakeProvider` adds the message listing; each other read and change is a small mixin (`MessageDeleting`, `MessageRedacting`, `FileListing`, `FileDeleting`, `FileShareRemoving`, `ExclusionResolving`, `ReactionListing`, `ReactionRemoving`, `LiteralResolving`), and fakes such as `DeleteOnlyProvider` compose them, so a fake implements exactly the protocols of the mixins it names. It honours `include` and `exclude`, records every call as a typed `Call`, and takes per-item replies (outcomes, errors, invalid values, or cancellation). Plan builders, progress invariants, and `bypass_validation`, which builds a record past its validation as a careless caller could, live here too.
- [`tests/support/subjects.py`](../tests/support/subjects.py) and [`tests/support/items.py`](../tests/support/items.py): `SUBJECTS` and the `@subjects` mark, which run an engine test once each for messages, files, and reactions, and the one set of item builders, behind them and behind the CLI's and the reports' own items; `ME` is the signed-in identity of the engine and CLI fakes and builders, with its labels as `LABELLED_ME` (Slack's support keeps Slack-shaped IDs); `MESSAGE_SUBJECT` is the message subject, and `planned_messages` discovers a message plan under an action.
- [`tests/support/cli_harness.py`](../tests/support/cli_harness.py): `CliHarness`, the one way CLI tests run the app (`cli.run(*args, workspace=..., output_format=...)`); `json_output`, which parses a JSON result and requires an empty stderr; `assert_error`, the failure a run reports in either output format; and `TtyStream`, in-memory output that says it is a terminal, with the frames a progress line drew.
- [`tests/support/cli_cleanup.py`](../tests/support/cli_cleanup.py): the cleanup commands' test workspace: the configuration files, `workspace_cli`, the fakes `CleanupProvider`, `RedactingCleanupProvider`, and `PinningProvider` composed from the engine fakes' mixins, and `ReportingProvider`, which reports its scope and reads its channels one at a time as a real provider's discovery does, and `Served`, a registered factory that records what the CLI built and opened: `serve` registers a fake as `fake`, behind the fake's credential checks, and `serve_as` under a name of its own. `apply_change` runs a confirmed change, and `observer_failed` is a provider reply whose rate-limit observer failed before the request was sent. The cleanup and pin suites' conftests share its `workspace_cli`, `no_network`, and `served` fixtures, and the debug and error-code tests use `workspace_cli` too; elsewhere in `tests/cli/`, `cli` is the empty configuration directory's `ConfigDirCli`.
- [`tests/support/fake.py`](../tests/support/fake.py): `fake`, the neutral provider the shared CLI suites register through the public registry instead of leaning on a built-in one: its credential fields (`FAKE_FIELDS`), its local credential checks (`check_credentials`), its selector help, and `register_fake`, which registers a factory with that metadata in place of any earlier registration of the name. A built-in provider's registration, credential rules, and help are tested in its own suite.
- [`tests/support/cli_services.py`](../tests/support/cli_services.py): the sign-in and renewal fakes of the setup command and application sign-in tests, registered as `fake` by `serve_sign_in`.
- [`tests/support/setup.py`](../tests/support/setup.py): configuration and sign-ins written offline, what a workspace saved, and `saved_files`, the configuration directory's files, to prove what a command did not write.
- [`tests/support/registry.py`](../tests/support/registry.py): `isolated_registry`, which gives a test its own copy of the process-wide registrations (declared once, in [`tests/conftest.py`](../tests/conftest.py)); `unregister`, `reregister`, and `replace_factory` to take out or replace a registration inside it; and `unreachable_factory`, `unreachable_authorize`, and `unreachable_refresh` for registrations that must never build a provider, sign in, or renew.
- [`tests/support/wire.py`](../tests/support/wire.py): a local HTTP server on the standard library, with a neutral `Request` and `Answer`, which every provider's real SDK talks to in [`tests/providers/test_provider_rules.py`](../tests/providers/test_provider_rules.py): a change is one write, a request observer's failure never alters an outcome, a rate-limited change is sent again only after its wait and never once a rate-limit observer failed, a file whose shares are not reported in full is never deletable, a resolved channel's ID selects that channel again, and a resolution tells the first inclusion that matched each channel. Beside it, `json_answer`, a JSON `Answer`, and `RecordedWaits`, the wait every provider's tests pass to a client or provider instead of sleeping, which records each delay.
- [`tests/support/builtins.py`](../tests/support/builtins.py): `ProviderProfile`, what the shared suites learn about each built-in provider from its own support module: its SDK packages, which the cleanup library must never load; the SDK methods every request goes through, which `forbid_provider_requests` replaces; an offline instance for the conformance check and its limitations; its error for each code every provider shares, which must ask the same of the user from each; its own codes and its words for every code; every reason it gives an item it marks not deletable; its parser of a channel selection, for its syntax help's examples; and its harness for the rules every provider keeps: how to open it against a local server, a `ChangeCase` for each change it implements, a `ShareCase` with unreported file shares, and a `ResolutionCase` with a reference for each kind of conversation it resolves. `provider_modules()` lists every built-in provider's package and SDK packages, which the engine and CLI architecture tests forbid.
- [`tests/support/slack.py`](../tests/support/slack.py): `sdk_response`, the one real `AsyncSlackResponse` builder, and the Slack builders the suites share: SDK errors, payload rows and answers (`file_row`, `file_page`, `file_info`, `users_info`, and `info_by_id` for `conversations.info` by channel ID among them), the JSON bodies of answers for the local-server tests (`auth_test_body`, `search_body`, `file_page_body`), the OAuth exchange's JSON bodies (`oauth_access_body`, `rotated_access_body`), the credentials a session sends (`TOKEN_ONLY`, and `TOKEN_AND_COOKIE` as a browser session's), the signed-in `IDENTITY` (with its labels as `LABELLED_IDENTITY`) and its `#general` as `CHANNEL` and `CONVERSATION`, the arguments a redaction and a listing page send (`redaction_request` and `catalog_request`), a mocked SDK client, `resolve` and `discover` (resolution and message discovery as the provider runs them), and Slack's `PROFILE`, with the credentials Slack's suites plant in the forms Slack gives them (`TOKEN`, `COOKIE`, `REFRESH_TOKEN`, `ROTATING_TOKEN`, `CLIENT_SECRET`, `AUTHORIZATION_CODE`).
- [`tests/support/zulip.py`](../tests/support/zulip.py): `ZulipServer`, a scripted Zulip server that answers each route with a fixed answer or a function of the request (`Sent`), and the answers Zulip sends (`success`, `error`, `rate_limited`, `own_user`, `registered`, `streams`, `members`, `message_row`, `pages`, `by_narrow`, `by_ids`, `attachments`, and others), the credentials a session sends (`credentials`, with `API_KEY`), the signed-in user (`USER_ID`, `REALM_UUID`), and Zulip's `PROFILE`.
- [`tests/support/protocols.py`](../tests/support/protocols.py): `PROTOCOLS`, every provider protocol, and `typed_as_protocols`, through which `ty check` holds a provider or fake to the protocols' annotated signatures.
- [`tests/support/imports.py`](../tests/support/imports.py): `imports_in`, the one reading of what a directory's Python files import, recording `a` and `a.b` for `from a import b`, `reaching`, the imports of given packages, and each import's `importer`, the module that makes it; the architecture and harness tests check every boundary through them. `scorch_modules()` lists every module of the package.
- [`tests/support/process.py`](../tests/support/process.py): `run_python`, this interpreter in a fresh process with the tests' import path, for what one test process cannot show, such as which modules an import loads.
- [`tests/support/secrets.py`](../tests/support/secrets.py): the credentials and private content tests plant, `assert_private`, which keeps them out of a command's output, and `assert_sanitized`, which keeps them out of an exception's traceback. Every planted credential holds the marker `NEVER_PRINT`, those a provider's support module plants in its platform's forms too, such as Slack's tokens and Zulip's API key, so both checks find any of them without being given it.
- [`tests/support/keychain.py`](../tests/support/keychain.py): the in-memory keychain behind the autouse `fake_keychain` fixture, typed against the credential store's `KeychainBackend`.
- [`tests/support/ansi.py`](../tests/support/ansi.py): `colour_styles`, used by every colour-suppression assertion.
- [`tests/providers/slack/oauth/support.py`](../tests/providers/slack/oauth/support.py): `BrowserFlow`, a fake browser that drives the real loopback sign-in listener, and the fake token exchange.
- [`tests/providers/slack/transport/support.py`](../tests/providers/slack/transport/support.py): local HTTP servers.

A **fake provider** implements real operations and records their effects; a **mocked SDK method** controls what the service answers. Prefer a fake provider over replacing the engine in CLI tests, so the real policy runs. Small error-injection stubs are fine for lifecycle edges that are otherwise hard to reach.

Rules:

- Test modules never import other test modules. Move shared code to a support module.
- Use `isolated_registry` whenever a test registers or replaces a provider; to replace a built-in provider, use `replace_factory` (keeping its metadata) or `unregister` and register through the public API. The engine and CLI suites register the neutral `fake` and never depend on a built-in provider's registration; a case that needs one moves to that provider's suite.
- Redirect the CLI's output with `use_consoles` from `tests/support/cli_harness.py`: every module looks up the two consoles in `scorch.cli.console` when it prints, so no test patches a single module's console.
- Typer decides once, at first import, whether to force a terminal, based on `GITHUB_ACTIONS`, `FORCE_COLOR`, and `PY_COLORS`. The autouse `deterministic_terminal_detection` fixture in [`tests/conftest.py`](../tests/conftest.py) resets that decision and removes those variables, `NO_COLOR`, `TERMINAL_WIDTH`, Rich's `TTY_COMPATIBLE`, `TTY_INTERACTIVE`, `COLUMNS`, and `LINES`, and the palette's `SCORCH_THEME` and `COLORFGBG`, so results never depend on test order, on CI, or on your terminal; every CLI run, the snapshots' included, draws in `auto`'s neutral palette unless a test chooses another. A test that wants a width sets `COLUMNS` through `monkeypatch`. A test that wants colour sets it explicitly.
- Colour tests check colour spans with `colour_styles`, not the absence of every escape sequence: `--no-colour` keeps bold text on purpose.

## Async code and resource lifetime

- Write coroutine tests as plain `async def` functions; `pytest-asyncio` runs in auto mode with function-scoped loops, as configured in `pyproject.toml`.
- Keep `CliRunner` tests synchronous. The CLI starts its own event loop, and calling it from inside a test's loop fails for the wrong reason.
- Test teardown on success, failure, and cancellation, not only the happy path. Cancel and await background tasks in `finally`, and close servers and streams.
- Never wait out a rate-limit or retry delay: pass a wait, such as Slack's `SlackProvider(wait=...)` and `open_client(wait=...)`, or patch the owning module's wait function, without touching the event loop the local server runs on. Only tests of timeouts and child processes use short real deadlines.
- Captured terminal output from the progress line contains every frame plus erase sequences. Test the current renderable, the bar width, or the screen left after erasing, not the raw byte stream. Redirected and dumb terminals must get no progress at all, and JSON mode must print exactly one document with nothing on stderr.

## Isolation

The default options turn on strict configuration and markers, warnings as errors, and the socket guard: connections only to `127.0.0.1` and `::1`, plus Unix sockets for asyncio. Some suites also fail on any SDK request that should not happen at their level. Never disable these to make a test pass.

- Write files only under `tmp_path`, and change the environment or the registry only through `monkeypatch`.
- The autouse `no_proxy_variables` fixture in [`tests/conftest.py`](../tests/conftest.py) removes the proxy variables (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY`, in either case), so a proxy you set never receives the local servers' requests; a test of proxies sets its own.
- No test may read or write your real configuration or keychain, or open a browser: autouse fixtures in [`tests/conftest.py`](../tests/conftest.py) fail a test that reaches keyring's backend discovery or `webbrowser.open`, and a test of either replaces it with its own. Set `fake_keychain.available = False` to test the `credentials.yaml` fallback.
- The socket guard does not reach child processes. Subprocess tests, such as the fresh-process [import checks](../tests/cleanup/test_architecture.py) and the help tests, must stay local and read-only, and must never receive real credentials.

## Privacy sentinels

Many tests plant recognizable fake credentials and message text, then assert they never appear in output, warnings, exception text, or reports. They are synthetic values.

- Only tests know these strings. Production code must never look for them or special-case them.
- Engine and CLI tests treat provider errors as opaque values; the fake decides whether an error lets the run continue or allows redaction.
- Recognizing a provider's error codes, sanitizing unknown ones, and classifying refusals belong to that provider's adapter and its tests, such as Slack's.
- `--verbose` tests may see the synthetic message text, never the credentials.
- Tests of malformed models must show that serializer warnings are sanitized too; never silence an unexpected warning to reach the expected exception.

## The command matrix

[`tests/cli/test_command_matrix.py`](../tests/cli/test_command_matrix.py) runs every known command path in both output modes against configuration directories in named states (none, configured, signed in, stale pins, a keychain record without a keychain, and more), against the shared `fake`, whose factory and browser sign-in fail like an unreachable network. Every case must keep the shared contract: no traceback and no exception other than an exit, no `unexpected_error`, no planted credential in the output, one JSON document and an empty stderr in JSON mode, the exit status [docs/cli.md](cli.md#errors-and-exit-codes) documents for the error code, and no file written by a command that should not write. [`tests/cli/test_error_codes.py`](../tests/cli/test_error_codes.py) reaches every error code through a real command, checks that one failure gets the same code in every command, and requires docs/cli.md's table to list exactly the codes and exit statuses the CLI defines. Add a case when you add a command, an option, or a configuration state.

## Output snapshots

[`tests/cli/cleanup/test_snapshots.py`](../tests/cli/cleanup/test_snapshots.py), [`tests/cli/pin/test_snapshots.py`](../tests/cli/pin/test_snapshots.py), and [`tests/cli/test_snapshots.py`](../tests/cli/test_snapshots.py) record what each command shows its user (exit code, stdout, and stderr in both output modes) and the `config.yaml` and `pins.yaml` it leaves; every recorded run is also checked to show no planted credential, nor private content without `--verbose`. [syrupy](https://github.com/syrupy-project/syrupy) keeps each as one file under `__snapshots__/<module>/` beside the module, named after the test and its case, through the text extensions in [`tests/support/snapshots.py`](../tests/support/snapshots.py); the `snapshot` fixture in [`tests/conftest.py`](../tests/conftest.py) stores text. JSON documents are indented in the snapshot so a diff names the changed field. A snapshot is a change detector, not a freeze: a run fails on a changed or missing snapshot, and the full run, as CI's, also on a file no test uses any more. A run given test paths reports only the unused files of the tests it ran, so a removed case of a parametrized test shows up only in the full run. When output changes on purpose, rerun the suite with `uv run pytest --snapshot-update`, which rewrites the files and deletes the unused ones, read the diff, and say in the commit message what users now see differently. CI refuses `--snapshot-update`. Add a case when you add a command, an option, or an outcome; its pytest id names its file.

## Safety behaviour every change must keep

Refactors may change how the tests are organized, never what they prove. Every change keeps the coverage of the [safety contracts](../AGENTS.md#safety-contracts), each provider's transport safeguards, such as [Slack's](providers/slack/sdk-integration.md#session-ownership-and-public-hooks), and the [test-data command's safeguards](development.md#disposable-test-data). Reports and errors never reveal credentials, message text (without `--verbose`), raw SDK payloads, or invalid input values, and the tests check that with planted values.

When you fix a bug, add the regression test at the lowest level that shows it, and a higher-level test only when wiring or resource lifetime is part of the bug. Assert behaviour, not implementation details, line counts, removed wording, or old API names.

### Channel-selection regressions

Channel selection is specified in the [configuration guide](configuration.md#choosing-channels), the [discovery API](library.md#discover-a-plan), and each provider's notes, such as Slack's [selector expansion](providers/slack/sdk-integration.md#selector-expansion), and tested at several levels. When you change it, extend the matching tests:

- [`tests/cli/test_config_file.py`](../tests/cli/test_config_file.py), [`tests/cli/test_config_exclusions.py`](../tests/cli/test_config_exclusions.py): list defaults and normalization, private saves, replacing versus explicitly clearing exclusions, Enter keeping the saved answer, exclusions in setup reports.
- [`tests/cli/cleanup/test_selectors.py`](../tests/cli/cleanup/test_selectors.py): `--include` replacing the list, per-run exclusions only adding, repeated flags instead of commas, the selectors recorded apart from the resolved channels, nothing expanded after confirmation.
- [`tests/cleanup/test_exclusions.py`](../tests/cleanup/test_exclusions.py): the exclusion keyword always passed, opaque references, no wider retry after an empty or unsupported scope, items from outside the scope filtered out, only the frozen items changed, for messages, files, and reactions.
- [`tests/providers/slack/test_channel_selection.py`](../tests/providers/slack/test_channel_selection.py), [`test_catalog.py`](../tests/providers/slack/test_catalog.py): parsing both lists, invalid syntax, sets, case-sensitive whole-name patterns, subtraction by ID in any order, sorting, unmatched sets and patterns, ambiguous names, archived and unjoined channels, short and empty pages, permission evidence on every page, the verified workspace, strict classification, group direct messages selected by set or ID and searched by ID; `set:all` still needs all four read permissions.
- [`tests/providers/slack/test_resolution_identity.py`](../tests/providers/slack/test_resolution_identity.py): an identity change stops before any message is read, a renamed workspace or user does not, and later resolutions never erase or partially overwrite the recorded identity.
- [`tests/providers/slack/transport/test_channel_selection.py`](../tests/providers/slack/transport/test_channel_selection.py): the real SDK's parameters, permission headers, and credential changes between resolution and discovery, against a local server.
- [`tests/providers/zulip/test_selectors.py`](../tests/providers/zulip/test_selectors.py), [`test_channel_resolution.py`](../tests/providers/zulip/test_channel_resolution.py), [`test_literals.py`](../tests/providers/zulip/test_literals.py): Zulip's syntax refused before any request, each form and set, names in any case, archived channels, direct messages by user ID, those with users the organisation does not list (such as system bots) only from the user's history, subtraction by ID, what names nothing, and only the listings a selection needs; literals for pins in order, sets and patterns without a request.
- [`tests/providers/zulip/test_resolution_identity.py`](../tests/providers/zulip/test_resolution_identity.py): another account refused before anything is listed, and only the latest resolution's conversations listed.
- [`tests/providers/test_provider_rules.py`](../tests/providers/test_provider_rules.py): for every built-in provider, a resolved channel's ID selects that channel again, a direct message's too, and a resolution tells the first inclusion that matched each channel.
- [`tests/scripts/slack/test_create_test_data.py`](../tests/scripts/slack/test_create_test_data.py): the test-data command, through Slack's seeding, keeps each channel's count after resolution and ignores the saved cleanup channels.

```sh
uv run pytest tests/cleanup/test_exclusions.py tests/cli/test_config_exclusions.py tests/cli/cleanup/test_selectors.py
uv run pytest tests/providers/slack/test_channel_selection.py tests/providers/slack/test_catalog.py tests/providers/slack/test_resolution_identity.py tests/providers/slack/transport/test_channel_selection.py
uv run pytest tests/providers/zulip/test_selectors.py tests/providers/zulip/test_channel_resolution.py tests/providers/zulip/test_literals.py tests/providers/zulip/test_resolution_identity.py tests/providers/test_provider_rules.py::test_a_resolved_channels_id_resolves_to_that_channel
```

These tests prove how Scorch reacts to controlled responses, not that a service's real answers are complete. Never turn off a provider's permission evidence, the socket guard, or warnings-as-errors to pass a test.

## Coverage and CI

`pyproject.toml` is the source of truth. Coverage counts statements and branches in `src/scorch`, `scripts`, and the live suite's library modules and commands (`integration/directory.py`, `cli.py`, `target.py`, `seeding.py`, and `create_test_data.py`, Slack's `integration/slack/target.py` and `seeding.py`, and Zulip's `integration/zulip/server.py`, `target.py`, and `seeding.py`), including Python subprocesses, and must stay at or above **95%**; never lower the threshold or add exclusions to hide a gap. A high percentage does not mean the important failure cases are tested, so read the missing-lines report.

The [checks](development.md#checks) list the commands, coverage included.

[CI](../.github/workflows/ci.yml) runs the release helper's `quality` stage and `audit` first, then `tests` on Python 3.14 and 3.15, the suite at the [minimum dependency versions](development.md#dependency-versions), a container build, and `build` in parallel, and `packages` on the archives `build` made; the [release check](development.md#release-check) describes the stages.

`tests/scripts/test_check_release.py` covers the helper's stage selection, command order, the build apart from the checks of its archives, the refusal of an empty file list, failure handling, output directory, documentation links, and archive checks with synthetic archives and mocked commands, plus real tests that a timeout, an interruption, or a failure kills a command's child processes. It never runs the real pipeline or touches the network.

The clean-install check is a separate command, not a pytest test, because it downloads packages: it installs each built archive into a fresh virtual environment outside the checkout and runs the CLI's help and a missing-configuration JSON probe, without credentials or chat services. Its pytest tests mock the environments.

Tests against a real workspace are separate, explicitly authorized work; see [integration tests](development.md#integration-tests). Never put real credentials, workspace IDs, or message text into fixtures or reports.
