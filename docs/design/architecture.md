# Architecture

[Design overview](README.md) · [Cleanup execution](cleanup-execution.md) · [Providers](../providers/README.md)

## Goals and non-goals

Scorch finds and removes the signed-in user's own messages, files, and reactions in channels the user selected explicitly. It offers a Python API and a CLI built on it. Providers adapt each chat service; the cleanup engine and the CLI know nothing about any provider's identifiers, SDK, or error codes, and the engine nothing about the terminal.

Scorch is not a workspace-erasure service, a backup or export tool, or a job system. Plans live in memory: they are neither saved as authorizations nor resumed later. Changes happen one at a time, and nothing is rolled back.

## Dependency direction

Arrows mean "uses".

```mermaid
flowchart TD
    CLI[CLI commands, prompts, and confirmation] --> Application[Application layer: configuration, credentials, pins, sign-in, cleanup runs]
    CLI --> Engine[Cleanup engine]
    CLI --> Registry[Provider registry and factories]
    CLI --> Presentation[Human rendering and JSON reports]
    CLI --> Contracts[Shared provider contracts]
    Application --> Engine
    Application --> Registry
    Application --> Contracts
    Engine --> Contracts
    Registry --> Contracts
    Registry --> Registration[Provider registration]
    Registration --> Session[SDK session context]
    Registration --> Adapter[Provider adapter]
    Adapter --> Contracts
    Adapter --> Domain[Provider identity, channels, discovery, validation]
    Adapter --> SDK[The platform's official SDK]
    Domain --> SDK
    Session --> SDK
```

The registry is where providers are plugged in; the built-in ones are listed in `_BUILTINS`, Slack among them. Importing the cleanup API must not import any provider's composition, such as Slack's or `slack_sdk`, nor Rich, Typer, or the application layer; fresh-process tests in `tests/cleanup/test_architecture.py` enforce this, and `tests/test_architecture.py` keeps the CLI out of it, as out of every library package. Only a provider's own package and the registry import a provider's modules: the engine, the application layer, the shared contracts, the top-level modules, and the CLI reach providers only through the registry and the shared contracts.

The CLI is a front end: a package a person uses Scorch through, built on the rest. Every other package and top-level module is library code, the engine, the providers, the application layer, and `errors.py`, `models.py`, and `values.py` among them, and none imports a front end, except `scorch/__main__.py`, which only launches the CLI; the application layer also imports no Typer, Click, or Rich, so a terminal UI or a GUI could be a front end of its own. A front end opens no provider and runs no engine cleanup itself: it asks the application layer, and reads the engine's and the providers' records to show them. `tests/test_architecture.py` enforces all three from the source, by module and not only by name, together with the rule that only a provider's own package and the registry import a provider's modules and that no module imports another by a computed name; it lists the front ends in one place, `FRONT_ENDS`.

## Modules

Paths are under `src/scorch/`.

| Path                                   | Owns                                                                                                                          | Does not own                                            |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------- |
| `cleanup/`                             | Discovery, the shared eligibility rules, revalidation, message actions, progress, and partial outcomes for every subject      | Transport, configuration, prompts, rendering            |
| `providers/base.py`, `capabilities.py`, `conformance.py`, `models.py`, `values.py`, `transport.py`, `resolution.py`, `shares.py` | `ChatProvider`, the capabilities and their operation protocols, the checks that a provider conforms to the protocols it implements, the shared models and outcomes, with the rules a file's listing and its re-read before deletion apply, which of a file's share messages are in the selected channels and whether it is shared beyond them, which of them a file listing asks the provider to judge for taking the file out, and the checks before a share is taken out that need no request: that the listing judged it removable, and that the user owns its file and its message; and the contract's other values: the timeout rule, the redaction marker, the channel-reference check and how a refusal repeats a reference, the rule every credential value keeps, the environment proxy every transport uses and the redirect it refuses, and the rules every provider's channel resolution shares: inclusions minus exclusions by ID, each channel with the first inclusion that matched it, never an empty scope, listings of the latest resolution's channels only, and one bound account, the only one whose items change, with the steps that keep them (`Resolution`): checking the account before reading, binding it, replacing the latest channels, and checking a listing's identity and channels, each provider supplying its parsing, its catalog, and its errors  | SDK response schemas, provider-specific syntax          |
| `providers/events.py`                  | Context-local observers (`Observer`) and the event records they carry: rate-limit waits, discovery notes and progress, the scope a resolution selected, waits for an approval in the browser, and the debug trace's requests; the one way a provider waits out a rate limit, the shared bounds of those waits and how a wait asked for is read (`RateLimits`), and the one way it reports a discovery that reads one channel at a time and traces a request |                                                         |
| `providers/registry.py`, `registration.py`, `sign_in.py`, `selector_help.py` | The process-wide registrations and the `Registration` record: display names, factories, sign-in methods with their typed fields or browser approval hooks and the grants they return, channel-syntax help, and platform limits | Credential files, prompting, rendering, cleanup policy, the rules every provider shares |
| `providers/<name>/`                    | One provider, such as Slack's `providers/slack/`: its channel syntax and resolution, identity, discovery and verification, changes, pagination, SDK calls, error translation, sign-in | Configuration, persistence, output, authorization |
| `errors.py`, `models.py`, `values.py`  | `ChatError` and its subclasses; the shared `Record` base and its field types; the value rules records share: readable text, closed sets (`Choice`), deduplication |                                                         |
| `application/`                         | The application layer every front end shares: the configuration directory's three files, one module each (`config.py`, `credentials.py`, `pins.py`), with the private, atomic writes, YAML reads, and directory lock they share in `config.py`; choosing, adding, and changing a saved workspace (`workspaces.py`); signing in and checking the saved sign-in (`sign_in.py`); token renewal before a run and refusing credentials that sign in as another account (`authentication.py`); pinning a workspace's channels (`pinning.py`); a cleanup run from the saved workspace to its outcomes (`runs.py`), with each subject's engine calls (`subjects.py`), and the stages it reaches, such as signing in, waiting for the OS keychain, or confirming (`events.py`); and its refusals, each naming its code, with the advice they give (`errors.py`): commands as whole command lines, and the settings to give or leave out by key, which the CLI words as its options. What a front end decides, asking a person, showing progress, and confirming a change, reaches it as callbacks, and its entry points that reach a service are coroutines. Internal in v0.2.0: the [library reference](../library.md) does not document it, and it may change in any release | Options, prompts, the words of a confirmation, rendering, reports, exit statuses, the event loop, provider-specific branches |
| `cli/`                                 | The command line: options, prompts and the typed confirmation, the event loop, progress lines, reports, error codes and exit statuses, help | Provider transport, provider-specific branches, the configuration directory's files, the steps of a sign-in or a run |

Each provider's own modules are described in its design document, listed under [providers](../providers/README.md).

Inside the CLI:

| Module | Responsibility |
| --- | --- |
| `main.py`, `commands/`, `invocation.py` | The Typer application, the global options every command receives (`CliOptions`), the setup commands with their prompts, and `providers`; `commands/cleanup/` holds the three cleanup commands and what they share: their options, the callbacks a run reaches, and the report |
| `parsers.py` | Option values parsed once and refused without repeating what was typed: dates, durations, timeouts, choices, and channel references |
| `subjects.py` | How messages, files, and reactions are worded, once each, over the application's engine calls |
| `codes.py`, `failures.py` | The error codes with their exit statuses, the application layer's codes among them, and the one mapping from a failure to a code and a message, which words the settings an application refusal names as options |
| `debug.py` | The `--debug` trace: Scorch's own events and where an unexpected error happened, never what anyone wrote |
| `reports.py`, `output.py`, `render/` | The report models and their builders, the one place a result is printed, and the table views: `render/widgets.py` holds the cells, panels, and tables they are built from, and `render/items.py` how each kind of item is shown |
| `console.py`, `progress.py`, `theme.py` | The two consoles and prompts, saying that a command waits for the configuration directory's lock, the progress lines of a run's stages, discovery, and changes, discovery's live notes, and the colours |
| `pager.py` | Offering a plan's tables taller than the screen in `$PAGER`, after a pause that only chooses whether to look |
| `wording.py` | Wording messages share: clauses made sentences, and counts with their nouns |
| `provider_help.py` | Where command help points for what differs by provider, and the usage examples it shows |
| `release.py` | The release names `--version` shows |
| `_click.py` | The only import of Typer's bundled Click ([why](../development.md#typers-bundled-click)) |

The console entry point is `scorch.cli.main:app`, and `scorch/__main__.py` provides `python -m scorch`. The live suite's runner, `scripts/integration_tests.py`, its configuration directory, `integration/directory.py`, what every live target does to start and end a run, `integration/target.py`, the live tests every provider runs alike, and the test-data command, `integration/create_test_data.py`, with the seeding every provider's shares, `integration/seeding.py`, serve every provider; each provider's live target, seeder, and own tests live in its own package, such as Slack's `integration/slack/`.

Two rules cross every layer:

- Providers receive credentials from their factory and never look for them on disk. Display labels never authorize anything: workspace names and emails help the user review a plan, while the user and workspace IDs bind it.
- A sanitized error may name the type of an underlying exception, as in Slack's `Could not connect to Slack (ClientConnectorError); check the network connection (request_failed).`, never its message, a response body, or a credential.

## Operations and resource lifetime

`ChatProvider` covers identity, channel resolution, and the limitation declarations. Listing each subject and every change live in optional protocols, so a provider implements only what its service offers, and the protocol has no `__aenter__`, `__aexit__`, or `close`. Resource lifetime belongs to the factory's context instead, which keeps the policy independent of connections and lets applications pass in their own SDK clients. Requiring lifecycle methods on every provider would only produce empty methods and blur who closes what.

The path through the registry:

1. `create_provider` checks the name and the timeout, which it owns for every provider, and calls the provider's synchronous factory with the timeout as a finite, positive float.
2. The factory validates the credentials and returns an async context manager without opening anything.
3. On entry, the context opens the provider's session and yields the provider. Only failures of the session itself are sanitized; the caller's exceptions pass through.
4. The cleanup engine uses the provider inside the context.
5. On exit, the context closes the session, also after a failure or a cancellation. A failure to close it is the session's own too, sanitized and never ignored, so a run can report that closing failed after its outcomes ([teardown](cleanup-execution.md#cancellation-and-teardown)).

[Slack's path](../providers/slack/design.md#opening-a-provider) follows these steps around the SDK's client.

## Shared models and capabilities

- IDs are opaque strings. Slack's timestamp-like message IDs mean something only inside the Slack adapter.
- Times are timezone-aware and normalized to UTC; a date limit's start is included and its end excluded.
- `Channel.kind` (`public`, `private`, `direct`, `group_direct`, or `None`) is for display only. Neither the engine nor the CLI branches on it but to show it, and the CLI to word a direct message's label from the participants' names a provider gives (`ParticipantNamer`).
- Plans and progress snapshots are immutable, and a plan holds concrete channels, never channel references.
- A provider declares what it cannot check or do as `Limitation` records; each plan carries those of its subject, and the CLI states them, never a provider's limitation of its own.
- Each change is an optional protocol, named by a capability: `MessageDeleter` (`"message_delete"`), `MessageRedactor` (`"message_redact"`), `FileDeleter` (`"file_delete"`), `FileShareRemover` (`"file_share_remove"`), `ReactionDeleter` (`"reaction_delete"`), and `ScheduledMessageDeleter` (`"scheduled_message_delete"`). A provider supports a change by implementing its protocol, read from its class, so an application can tell what it offers without signing in; each provider implements the changes its service allows ([providers index](../providers/README.md)).
- Before applying, the engine checks that every operation the message action needs, fallback included, is implemented and callable the way Scorch calls it; one missing refuses the operation up front. The registry refuses a provider whose change methods do not conform, or whose class is not the one registered, as soon as the provider opens, and a run of a change subcommand runs the engine's check before discovery (`application/runs.py`), so neither a preview nor a typed confirmation is wasted; both only refuse earlier, and the check before the first change stays. A method opts a provider in only with the protocol's exact name and a signature that accepts the protocol's parameters, so a provider implements no change it does not make. A capability says what the code supports, not what the credential or the workspace allows.
- Reads need only their protocol, because they change nothing: `MessageLister`, `FileLister`, and `ReactionLister` for discovery, `ScheduledMessageLister` for a message plan that covers scheduled messages, `ExclusionResolver` for a file plan that reaches beyond the selected channels, `ParticipantNamer` for the names in the table's labels, `InclusionMatcher` for the inclusion that selected each channel in the table, and `LiteralResolver` for the `pin` command and the report's `unpinned` note. A read-only provider implements no change and can still preview every subject it lists; only the change is refused.
- Runtime protocols check only that a method exists, so `conforms()` in `providers/conformance.py` also checks that each method is a coroutine function callable the way Scorch calls it. The registry refuses a provider whose core methods or reads do not conform when it opens, and the engine applies the same check to the core methods and the subject's read at discovery and to every change before the first one; a method that does not conform counts as missing. Annotations are left to the type checker, which compares the shared fakes through `tests/providers/test_conformance.py` and each built-in provider through its own tests, such as `tests/providers/slack/test_conformance.py`.
- Rate-limit waits, discovery notes and progress, the resolved scope, and traced requests reach the caller as records through the context-local observers in `providers/events.py`, so the CLI can show a countdown or a debug trace without the SDK knowing about Rich. A wait is never counted as progress. The application layer reports the stage a run has reached the same way (`application/events.py`). Every such record holds counts, kinds, codes, and IDs, never anything anyone wrote, except the name of the channel a discovery event concerns: it is for a terminal's transient display only, left out of the record's repr, and never traced, logged, or written to a file.

### Models

The [coding conventions](../conventions.md#pydantic) give the rules for every model. How the shared ones apply them:

- The provider models, plans, progress snapshots, failures, and results inherit `Record` from `scorch/models.py`: strict, frozen, refusing unknown fields, and hiding input in validation errors. A provider's models of its service's answers inherit `Payload` from the same module, which ignores fields Scorch does not read, through a base of their own, such as Slack's `SlackPayload`.
- Field rules attach to types: identifiers are `OpaqueId`, provider timestamps and date limits `UtcTimestamp`, and channel references `ChannelReference`. The configuration, the CLI, and the engine check a list of references with the same type.
- The three plans share the base `Plan`: the provider, the identity, the `ineligible` count, and the date limits, one `TimeBounds` record (`start` and `end`) validated as a whole, the same record a provider's listing receives.
- A failure's `code` is sanitized on construction; anything but a short code becomes `unknown_error`.
- The apply loop holds its `CleanupResult` and replaces it with each outcome; each `CleanupProgress` takes its counts, `processed` included, from that result.
- Records that hold callables, such as each subject's `SubjectRules`, are models too. Objects that hold a live resource or mutable run state, such as an engine around its provider or the apply loop's tally, are ordinary classes.
- `apply()` rebuilds every plan it receives through its model, so a plan built or copied without validation is still checked; see [revalidation](cleanup-execution.md#revalidation-before-the-first-change).

## Channel selection belongs to the provider

The engine passes the inclusion list and `exclude` to `resolve_channels(include, *, exclude=...)` unchanged. It checks only that both are sequences of nonempty strings, and always passes both. The provider parses both lists, returns the final channels after exclusions, and fails on an empty result instead of widening it. Shared code never interprets reference syntax.

A resolved channel's `id` is itself a reference to that channel: `resolve_channels([channel.id], exclude=[])` returns that one channel, and so does `resolve_literals`. Pins depend on it, because a run sends a pinned entry as the channel ID it was pinned to, and so do reports, which name the scope by ID. A provider whose platform IDs could read as names writes its IDs in a form of its own syntax, as Zulip's `id:42` does.

[Slack's resolution](../providers/slack/design.md#channel-resolution) shows how one provider divides this work.

Which inclusion selected a channel is for display only and never reaches the engine: a provider that implements `InclusionMatcher` says, after the engine's resolution, the position of the first inclusion that matched each channel, and the application maps it to the reference it sent, which the CLI shows in its table and never in JSON.

Channel references are inputs to discovery, never part of a plan. Because only concrete channels and items are frozen, a confirmation can never cover a channel that a set or pattern would match later; the next invocation discovers its own scope.

Selector help is descriptive. `providers/selector_help.py` defines the records, and each provider supplies its own content (Slack's in `providers/slack/selector_help.py`): its syntax and examples as channel references, never CLI options. What to know when running a cleanup, such as what makes a run slow, is not selector help: each provider registers it as `Registration.platform_limits`. The CLI adds what every provider shares, how exclusions combine with inclusions and which options pass them, and builds the example commands. The registry returns the records without calling factories or sign-in hooks; they neither parse references nor grant permissions.

## Configuration and credentials

An invocation selects one provider, one workspace alias, and explicit channels. Each alias has its own settings and credentials. The configuration directory holds three files, each with its own writers:

| File               | Module               | Written by                                                    |
| ------------------ | -------------------- | ------------------------------------------------------------- |
| `config.yaml`      | `application/config.py`      | `config`; `auth` adds a new workspace                      |
| `credentials.yaml` | `application/credentials.py` | `auth`, token renewal, and `config set credential-store`     |
| `pins.yaml`        | `application/pins.py`        | `pin`; `config` drops the pins of entries it removes       |

The split keeps credentials and account-specific IDs out of a file users may share. Nothing is loaded on import; the application reads and saves them when a front end asks it to. A command that waits for the directory's lock says so through an observer the CLI scopes to the command (`observe_lock_waits`), so the application layer prints nothing itself, and every wait on the lock or the OS keychain runs in a scope the front end gives (`stoppable_waits`), which lets a stop end it: the thread is blocked in the call, where an event loop's own handling of a stop cannot reach it. The save of a renewed sign-in sets no scope, so a stop lets it finish. [Credentials and concurrent runs](cleanup-execution.md#credentials-and-concurrent-runs) covers how the credential and pin files are kept safe.

A run's channel lists are assembled without interpreting references:

- `include` and `exclude` default to empty and are trimmed and deduplicated; `exclude` is the only place saved exclusions live.
- `--include` on a cleanup command replaces the inclusion list for one run; `--exclude` adds to the saved exclusions, which no cleanup option can remove.
- `config` edits both saved lists the same way, clearing, then removing, then adding. `config add`, `remove`, and `set` take one reference per argument, and the interactive prompt one per answer; nothing splits commas, which a provider's reference may hold.
- A pin maps an entry, exactly as written in `config.yaml`, to the channel ID it was verified as, together with the workspace ID. A run sends a pinned entry as its ID, so the provider never sees pins; a per-run `--include` is sent as typed, and saved exclusions are always pinned.
- No name is stored in a pin: an entry that is neither the channel's ID nor its current name means the channel was renamed, and runs and `pin` ask for the entry to be corrected while the ID keeps the scope unchanged.
- A pin for an entry no longer in its list, or pins from another workspace than the credentials sign in to, stop the run with `stale_pins`. Silently ignoring an exclusion's pin would let a renamed channel slip back into scope.

Sign-in and token renewal are provider hooks. The application layer owns the persistence and the checks of the identity they produce, renews a due sign-in before a run, and runs a sign-in for the CLI's `auth` commands, asking the front end, through `SignInPrompts`, for what only a person can give: a name, a value not given as an option, someone to approve in a browser, an address pasted back. `credentials.yaml` keeps one sign-in record per workspace: how it was made, the account IDs `get_identity()` confirmed, the token's expiry, and the provider's credentials, inline or in one OS keychain entry. The CLI's facts and the provider's credentials are separate fields, so a provider receives only its credentials. Providers mark secret fields in their registered `CredentialField` metadata, which controls only prompting.

## Command flow and output

The front end owns the event loop. The application's entry points that reach a service are coroutines, `sign_in` and `check_sign_in`, `resolve_pins`, `prepare_run`, and `run_cleanup`, and the CLI runs each in an event loop of its own with `asyncio.run`. A cleanup command runs two loops: one that signs in, renewing a due sign-in, and one for the run. For the whole command, one handler (`terminations_as_interrupts` in `cli/console.py`) hands SIGTERM and SIGHUP, unless they are ignored or handled by someone else, to whatever handles SIGINT at that moment, so a stop is a Ctrl-C at every point: asyncio's runner inside a loop, which cancels the main task first and raises on the next, and Python's own elsewhere. A prompt, and a wait the application lets a stop end, installs Python's own handler for SIGINT while it waits (`interruptible`), so a single Ctrl-C or a stop interrupts it at once, also inside a loop.

- `application/subjects.py` describes each subject's engine calls and what its plans hold, once each, and `cli/subjects.py` how the CLI words it: its words, flags, cap option, the words for each message action, and report fields. The commands, the plan report, the renderer, and the progress line read the same description, so no view words a subject on its own.
- `application/runs.py` fixes the order of a run's steps for every subject: `prepare_run` selects the workspace, assembles the scope with the pins, and signs in; `run_cleanup` runs discovery, the front end's authorization, and apply. What the front end decides reaches the run as `RunCallbacks`: the scope discovery runs in and its notes, the authorization, the scope apply runs in, and a failure closing that scope or the provider after the outcomes, to trace. Only an authorization that returns `True` confirms; a change the person declines raises `Declined`, a cancellation. `cli/commands/cleanup/` holds the flow the three commands share, in `flow.py`. Each command checks only its own options; `request.py` resolves the date limits and refuses an unconfirmable change before any credential work, and `execution.py` gives the run its callbacks, among them the authorization: the cap, the plan, and the typed confirmation.
- `cli/reports.py` holds a frozen model for every JSON document the CLI prints, and the builders that fill them from typed values: the application returns plain records, a plan with its labels, outcomes, a pin resolution, a saved workspace, and the CLI builds its documents from them. Field order is key order, each optional field says when it is left out, and models that can hold private data are never dumped wholesale. `cli/output.py` prints a result once, as JSON or as the table view from `cli/render/`, which reads the same models, so the two views cannot drift apart.
- `cli/failures.py` is the one boundary between a command's failures and its output. The error code follows from the error's type and the failure's `meaning`, never from the command or the step where it surfaced; `cli/codes.py` defines each code with its exit status. Once the engine has announced its first change, a failure without recorded outcomes is `apply_incomplete`.
- A run's plan and outcomes live in the application's `RunState`, which the command creates before entering the event loop, so they survive teardown and runner finalization; the command builds its report from it afterwards. Whether apply has started lives there too, never in the report.
- `cli/commands/providers.py` shows what each provider registered, its sign-in methods, channel syntax, cleanups, limits, and examples, so each provider's facts appear in one place; the help of `auth`, `config`, and the cleanup commands stays the same for every provider and ends with a pointer to it (`cli/provider_help.py`). Neither reads configuration or credentials, constructs a provider, or uses the network, and the CLI builds the example commands itself; providers never supply command strings.

Human mode shows the plan before confirmation, a transient progress line while working, and one result at the end. JSON mode prints one document and nothing else.

## SOLID without a framework

- Keep policy, transport, persistence, and presentation apart, because they change for different reasons.
- Extend through registered factories and small capabilities, never provider-name branches in shared code.
- Keep shared behaviour identical across providers: opaque IDs, UTC times, truthful outcomes, sanitized errors, and the same cancellation semantics.
- Create concrete dependencies where they are needed, without service locators, parallel SDK layers, or class hierarchies for providers that do not exist.

Typed interfaces, provider-neutral contract tests, CLI fakes, SDK-method tests, and fresh-process import checks enforce these boundaries. The goal is simpler code, not one class per responsibility or a file-size limit.
