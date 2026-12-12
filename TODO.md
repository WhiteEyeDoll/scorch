# To do

Planned for a future release. Nothing here is implemented yet, unless an entry says which part is done.

## Reading saved reports: `scorch report FILE`

JSON cleanup reports hold only IDs, times, counts, and codes: no message text, file names, emoji, channel or workspace names, email, local alias, or selectors as typed. That keeps a saved or shared report free of what people wrote and what anything is called. A `report` command would read such reports back. Its modes are written below as options; whether they become subcommands instead, as the other commands' variations are, such as `messages delete` and `auth check`, is open.

`report` never changes anything. Every mode only reads the file and, where it says so, the workspace.

### First version

**`scorch --workspace work report FILE`**: show the report with names.

1. Read the file as a cleanup report, with the same strict model scripts and the live suite use, and refuse anything else.
2. Require the credentials to sign in to the report's `workspace_id` as its `user_id`, and refuse otherwise: other credentials cannot vouch for the IDs.
3. Look the names up again, read only: channel names, the labels of direct and group direct messages, and the account's and workspace's names. One lookup per channel ID, tolerant of each failing; a channel that no longer exists shows its ID and says so.
4. Show the plan or result table as the original run did, with Dates, Scope, Action, and the failure breakdown. Message text and emoji stay unrecoverable by design.

**`--offline`**: the same table from the file alone, with IDs where names would be. It signs in to nothing, so it works without credentials, on another machine, or for a workspace that is no longer reachable.

**`--check`**: compare the report with the workspace now. For each item the run planned or recorded as failed, read whether it still exists, and say so: for example, 117 of 120 deleted messages are gone and 3 still exist, and both failed messages are still there. It audits a past run, which matters after scheduled runs, after a service's search lag (Slack's, for one), and after an outcome the report records as unknown. Like `auth check`, it verifies without changing anything.

### Later

**Several files**: `scorch report runs/*.json` adds up what was deleted, redacted, already gone, and failed across many runs, such as a timer's, with the failures grouped by reason. It needs no credentials: the reports hold every count.

**`--check --verbose`**: also show the text of failed messages that still exist, read live and shown in the table only. It is the only way to see content again, and it needs the credentials, so saved reports still never hold any.

### Not in `report`

Retrying a report's failures is a change, and every change goes through a cleanup command's preview, confirmation, and fresh discovery. It belongs there, for example as `messages delete --from-report FILE`, which would plan only the report's failed items and confirm them as usual ([applying a saved preview](#applying-a-saved-preview---from-report-file)). `report` stays read-only.

Comparing two reports channel by channel is left out: a diff of IDs is rarely what someone needs, and totals across files cover most of it.

### Open questions

Whether `--offline` and `--check` stay options or become subcommands, such as `report check FILE`, as `auth check` is.

How much of the original run's context, such as the selectors as typed, is worth reconstructing from the current configuration, which may have changed since the run.

## Applying a saved preview: `--from-report FILE`

A large discovery is slow: wide selections, history scans, and a service's search lag and retries (Slack's, for one) can take many minutes, and today a change repeats all of it, because `messages delete` discovers afresh. A preview could save its plan as JSON instead, such as `scorch --output-format json messages delete --older-than 1y --verbose --preview > plan.json`, and a later run would change those items, such as `messages delete --from-report plan.json`, without searching again. One option would serve both this and retrying a result report's failed items.

What a saved plan holds already. A `--verbose` JSON preview lists every planned item by ID, with its channel ID and time, and holds no text, names, or emoji. Two things are missing:

- Reactions: an entry leaves out the emoji's name, which is content, so it cannot say which reaction to remove. Either the run removes every one of the user's reactions on the listed message that is still in scope, or the name is kept in JSON for saved plans only, which the privacy rule for reports would have to allow.
- Lean previews list no items, only counts. Saving a plan needs `--verbose` or an option of its own, such as `--save-plan FILE`, which also keeps the plan out of standard output.

What the run must still do, because a file is not a plan the engine can trust:

- Read every item again with an authoritative read before planning it (contract 5): it may be gone, edited, or shared somewhere new, and the file may have been edited. A saved plan replaces the search, not the confirmation. The run then previews, confirms with `DELETE`, and revalidates as now; nothing is changed from the file directly.
- Check the file against the run: its strict, versioned model, the same `workspace_id` and `user_id` as the signed-in account, and the subject and action.
- Apply today's scope to it (contracts 2 and 3): drop items in channels that are now excluded, or no longer resolved by the selection, and say how many.
- Decide what the date limits mean. The file's limits were computed when it was saved: `--older-than 1y` then is not `--older-than 1y` now. Either the file's limits stand, as a narrowing only, or the run's own limits must be given and the stricter of the two wins.
- Keep the three subjects alike: files already re-read each file before deleting it, and messages and reactions would need the same per-item reads.

Deferred beyond the next release: measured, the gain is too small to build it yet.

Measured live against a disposable Slack workspace with the Slack-app sign-in: 660 of the user's messages, thread replies included, and 20 uploads in 4 channels, timed after search had indexed them all. The probe ran the engine's discovery, and for the saved path the provider's own confirming reads (`_verified` for messages, `files.reread` for files) over the same items.

| Path                                                   | Time            | Requests                         |
| ------------------------------------------------------ | --------------- | -------------------------------- |
| Messages: full discovery, first and second run         | 10.3 s / 12.5 s | 66, of which 9 `search.messages` |
| Messages: resolving the scope only                     | 1.1 s           | 6                                |
| Messages: resolving, then confirming the saved items   | 8.5 s           | 57                               |
| Files: full discovery                                  | 1.9 s           | 11, of which 2 `files.list`      |
| Files: resolving, then re-reading each saved file      | 34.5 s          | 29, of which 20 `files.info`     |

- Messages: the search is a small part of the cost. The history and thread reads that confirm each item dominate, and a saved plan keeps them, so it saves seconds, not minutes, at this size.
- Files: re-reading each saved file is much slower than one listing, so a saved plan would make file runs slower. Files would need a batched read, such as the listing filtered to the saved IDs, before this helps them.
- Not measured: a very large history, where search pages of 100 hits at a low rate limit, and search lag with its retries, may dominate. Seeding such a history is impractical; time a read-only preview with `--debug` on a real large workspace first, and count the search requests in the trace, to see whether this is worth building.

Open questions:

- Cost. Settled by the measurement above for histories of hundreds of messages; open for very large ones.
- Age. Whether a file older than some limit should be refused, or only warned about, since everything in it is re-read anyway.
- Design. The [architecture](docs/design/architecture.md#goals-and-non-goals) says plans are never saved as authorizations or resumed later. This stays true only if the file is treated as a list of candidates, never as a confirmed plan, and the design documents must say so.

## Debug trace: what Scorch decided

`--debug` traces each request and where an unexpected error happened. The trace could also say why a run takes the path it does, so a slow or surprising run explains itself without reading the code:

- The provider's own error code beside a request that the service refused with HTTP 200, such as Slack's `missing_scope` or `not_in_channel` in an `"ok": false` answer. A provider's adapter reads that code where it turns the answer into an error (Slack's in `providers/slack/boundary.py`), so it would come from there, not from the HTTP layer, which never reads a body.
- Discovery decisions: why a provider chose one search across every selected channel or one per channel (for example "3 pages for 2 channels"); candidates found and confirmed per step, as counts; the permission evidence a channel listing carried for sets and patterns. Done: the trace names each discovery step as it starts, by what it counts (pages of one listing across every channel, or channels), the scope as counts, and the kind of each discovery note, a fallback to a reaction scan among them.
- How each refused change was classified: a definitive refusal that continues, a stop, a refusal that permits the fallback, or an outcome that is unknown, by code and never by item.
- Done: phase timings. The trace names each stage a run reaches with its time, and `--verbose` ends a table run with the time each phase took.

Each would be a new provider-neutral event in `providers/events.py`, carrying counts, codes, and kinds only, never IDs, names, or content, with the same privacy tests as the request trace. Like the request trace, an event a provider sends after a change was sent must drop its observer's failure.

## External provider plugins

The built-in providers are listed in `_BUILTINS` in `providers/registry.py`; any other provider has to be registered by an embedding script, which then runs the CLI itself. Installed plugins would let the `scorch` executable find providers that ship separately, through a `scorch.providers` entry-point group whose entries name a `Registration`.

Open questions:

- Trust. A plugin runs with the user's credentials and can delete their history, so loading one may need an explicit opt-in per plugin, such as a configured allow-list, rather than following whatever is installed.
- Name collisions. A plugin must not replace a built-in or another plugin; the registry already refuses a second registration under one name, but the CLI must say which plugin failed to load.
- Compatibility. A plugin written against another version of the protocols is refused by `conforms()` when it opens; the protocols may need a version the plugin declares, and protocol changes then need a note in the changelog for provider authors.
- Failure isolation. A plugin that fails to import, for example because its SDK is missing, should leave the other providers usable and be reported, unlike a broken built-in, which fails loudly.
- Optional built-ins. The same question arises if a built-in moves to an optional dependency group (`scorch[name]`).

## Pruning the test suite

The suite has about twice as many lines as the code it tests. Much of it was added one fix at a time, so one behaviour is often checked in several places and at several layers, and the suite costs more to run, read, and change than the protection it gives. Most of it is in two places: the CLI's tests, about two fifths of the suite, which also drive the application layer's flows because that layer has few tests of its own; and the Slack provider's tests, about three times the Zulip provider's. Prune it without losing what it guards:

- Start by recording which tests run which lines (per-test coverage contexts), to find the rules checked at several layers, instead of judging by line counts.
- Move the application layer's flows out of the CLI's tests into `tests/application/`, driven through fake callbacks as the [conventions](docs/conventions.md#component-responsibilities) say, and keep the CLI's tests to options, prompts, rendering, and exit statuses.
- Compare the Slack and Zulip tests topic by topic, and merge or parametrize where Slack checks one behaviour several ways.
- Keep each rule's test with the component that owns it ([component responsibilities](docs/conventions.md#component-responsibilities)), and drop the copies that check the same rule again through another layer, such as a provider's rule repeated through the CLI.
- Merge near-identical tests into parametrized ones, and run behaviour the three subjects share as one test parametrized across messages, files, and reactions.
- Drop tests that assert private attributes, internal call order, or long prose, which the [conventions](docs/conventions.md#tests) already rule out.
- Keep one snapshot per distinct layout rather than one per variant of it.
- Remove a test only when breaking the code it guards still fails another test, and say which. Safety-contract tests, such as the privacy canaries, revalidation, and outcome accounting, stay unless an equivalent one remains. The coverage threshold is never lowered to make a removal pass.

## Simplifying the code

Parts of the code are more complicated than the behaviour needs: features and fixes were added faster than the code around them was reshaped. Simplify it without changing what it does:

- Start with the largest modules and the functions closest to the size limits, and reshape them along their [responsibilities](docs/conventions.md#component-responsibilities) until the special cases, flags, and parallel paths are gone.
- Keep each simplification a behaviour-preserving change of its own, apart from any contract change, with every safety contract and its tests left in place.
- Do it alongside [pruning the test suite](#pruning-the-test-suite): tests bound to internals make a refactor look riskier than it is.

## Separating the application from the CLI

The application layer, `scorch.application`, holds what every front end does alike: the configuration, credential, and pin files (`config.py`, `credentials.py`, `pins.py`); choosing, adding, and changing a saved workspace (`workspaces.py`); signing in and checking the saved sign-in (`sign_in.py`); token renewal before a run and binding a sign-in to its account (`authentication.py`); pinning a workspace's channels (`pinning.py`); a cleanup run from the saved workspace to its outcomes (`runs.py`), with each subject's engine calls (`subjects.py`); and its refusals with their codes (`errors.py`). It asks and prints nothing: a sign-in asks the front end through `SignInPrompts` (a name, a value, someone to approve in a browser, an address pasted back, a notice), a run through `RunCallbacks` (showing discovery and its notes, authorizing the change, showing apply, a teardown failure to trace), pinning shows its lookup in a scope the front end gives, a wait for the configuration directory reaches the front end through an observer, and the front end lets a stop end a wait on the directory or the OS keychain through a scope it gives (`stoppable_waits`). Its entry points that reach a service are coroutines, which the CLI runs with `asyncio.run` while one handler for the whole command makes SIGTERM and SIGHUP act as Ctrl-C, and it returns plain records, from which the CLI builds its reports. It imports no front end, nor Typer, Click, or Rich, and a front end opens no provider and runs no engine cleanup but through it, which [`tests/test_architecture.py`](tests/test_architecture.py) enforces; it is internal, with no library promise. What remains:

- The callbacks are shaped by what the CLI needs. A TUI or a GUI may need them reshaped, such as a run that shows its plan apart from confirming it, or progress that is not a context manager; align them when the second front end lands.
- The CLI still words every subject (`cli/subjects.py`), builds the report models (`reports.py`), and turns a failure into a code and advice (`failures.py`); its table views, JSON output, exit statuses, and error codes stay its contract. The application layer's refusals still advise the CLI's commands, such as `scorch auth login`; each front end words its own advice.
- What the CLI's views read without changing anything, such as a setting's value, the saved workspaces, and where a workspace's credentials are, the CLI's commands read through the application's file functions themselves, and they resolve the request timeout from `--timeout` and `config.yaml`; a second front end would want these as application functions too.
- A cleanup command runs two event loops, one that signs in and one for the run; a front end with one loop decides how a stop during renewal ends. A stop ends a wait for the configuration directory or the OS keychain only where the front end gives the scope for it, and only a wait that returns to Python when the signal arrives: a keychain backend that waits inside native code finishes its wait first, as the save of a renewed sign-in does on purpose.
- The library guide gains the application layer beside the engine and providers, for scripts that want saved workspaces and credentials without the CLI, once its interface is settled.

Open questions:

- Confirmation. [Safety contract 1](AGENTS.md#safety-contracts) requires a change subcommand without `--preview` and the change's word typed in capitals, or `--no-confirm`. A GUI needs an equivalent that is just as deliberate, such as typing the word into a dialog, and the contract must say what counts for every front end rather than for the command line only.
- Error codes. The CLI gives every code its exit status, and the application layer names the codes of its own refusals; decide whether a GUI shows the same codes and advice or only the provider's meaning, and where the advice's wording lives when it names CLI commands.
- Install weight. If it matters, make Typer and Rich an optional extra (`scorch[cli]`), so a GUI or a script that embeds the library does not pull them in. It is a packaging change, separate from the package layout.

## Front ends: a TUI and a GUI

Each is a package beside `scorch.cli`, such as `scorch.tui` and `scorch.gui`, built on the application layer's flows and their callbacks, which [what remains of separating the application](#separating-the-application-from-the-cli) may reshape for it. Each is an optional extra, `scorch[tui]` and `scorch[gui]`, and the architecture rule that no library package imports a front end covers it.

**TUI: [Textual](https://textual.textualize.io/).** It is built on Rich, which the CLI already uses, so today's plan and result views can be shown inside its widgets while native screens replace them, and Scorch's palette maps onto a Textual theme. It runs on asyncio, as the engine and providers do, so its workers await the application layer directly; only blocking work, such as the keychain, needs a thread worker. It works over SSH, where approving a sign-in on another device and pasting the address back carries over as it is. Textual releases often and has changed its API between versions, so pin it. Tests drive the app headlessly with `App.run_test()` and cover screens with snapshot tests. Alternatives considered: urwid (lower level, no Rich), prompt_toolkit (better suited to improving the CLI's own interactive prompts), and curses (too low level).

**GUI: Qt through [PySide6](https://doc.qt.io/qtforpython-6/), with Qt Widgets.** PySide6 is LGPL, which an MIT-licensed application can depend on; PyQt is GPL or commercial, so a GUI using it would have to be GPL. Widgets cover what Scorch needs, forms with password fields for secrets, table views for plans and results, dialogs, and progress, all in Python. Qt Quick is for touch and animated interfaces and splits the UI between QML and Python. [Kirigami](https://develop.kde.org/frameworks/kirigami/) builds on Qt Quick for KDE's guidelines and Plasma, but comes from the distribution's KDE packages or a Flatpak runtime rather than pip, and is hard to ship on Windows and macOS: choose it only for a KDE- or Linux-first app distributed as a Flatpak. The engine runs on a worker thread with its own event loop; progress reaches the UI as Qt signals, and cancelling calls `loop.call_soon_threadsafe(task.cancel)`, so the engine's accounting stays exact. Sharing one loop through `QtAsyncio` would be simpler once it is mature, but a blocking call would then freeze the window. A browser sign-in opens the address with `QDesktopServices.openUrl`, and the provider's own loopback listener receives the answer. Tests use `pytest-qt`. Desktop bundles come from `pyside6-deploy`, PyInstaller, or Briefcase, and a Flatpak on Linux.

What holds for both:

- Confirmation. A change starts only after the user types the change's word, such as `DELETE`, in a dialog that shows the plan's summary and warnings: never on a default button or an empty Enter. The wording of [safety contract 1](AGENTS.md#safety-contracts) for front ends other than the command line is the [application layer's](#separating-the-application-from-the-cli) open question.
- Privacy. Message text and file names appear in the plan's views only, never in the framework's logs or developer consoles, saved state, or anything the app writes, with a test as the CLI has.
- Cancellation. Ctrl-C, a Cancel button, or closing the window cancels the run's task, so known outcomes are kept and nothing is replayed ([safety contract 7](AGENTS.md#safety-contracts)); Textual's default Ctrl-C binding quits, so it becomes cancel the run, then confirm quitting.
- Scripting stays the CLI's. Both front ends are for people; JSON output and exit statuses remain the CLI's contract.
- Concurrent runs, one per workspace alias, such as a window per workspace. Refuse a second run on an alias that is already running, before it signs in. The configuration directory's lock is reentrant per process (`directory_lock` counts its holders by path, not by thread), so runs on worker threads in one process would not exclude each other: guard it per thread, or run every run on one shared event loop. Each run keeps its own confirmation, with its own plan and typed word, and its own cancel, which ends that run only. Runs on one workspace's credentials share its rate limits, so their waits add up; show progress per run, and combined only as a sum of the runs' own counts.
- Python 3.14. Check that the chosen framework's current release supports it before starting.

## Checking what Slack's provider assumes

Slack's provider relies on five behaviours that no live test confirms. Each should end as a row in [Slack's observed behaviour](docs/providers/slack/behaviour.md) that names its basis:

- **Hidden history on a free plan.** [Verifying search hits](docs/providers/slack/design.md#verifying-search-hits) assumes Slack marks even an exact single-timestamp read of hidden history with `is_limited`. The test workspace is on a paid plan, so this was never observed. If Slack does not mark it, a hidden message is reported as gone from search instead of stopping the run.
- **One search for several channels.** Discovery across several channels uses one search without `in:`. That it finds what the per-channel searches would was observed for two channels, and the code says it is not verified live. Add a live test, then make the code and the document agree.
- **One channel per name.** A lookup of names alone stops at the page that finds them, which rests on Slack refusing a name another channel has (`name_taken`). Slack was observed to refuse the name of a public, a private, and an archived channel alike, but channels shared from another workspace were not tried, and no live test repeats the observation.
- **How long an app sign-in lasts.** The 30 days come from Slack's documentation. The live suite renews a token but cannot wait a month, so record what a sign-in older than that does.
- **Search counts that never settle.** Right after deletions, Slack's search counts hits it does not return for about half a minute, and Scorch retries, then stops ([observed behaviour](docs/providers/slack/behaviour.md)). Whether such a mismatch can last, for example for messages in channels the person has left or in hidden history, was never observed. If it can, discovery in that workspace never completes, and the search needs another way to settle.

## Slack failures that certainly changed nothing

Slack's provider judges a change uncertain unless Slack's answer proves it was refused, so the run stops with the item counted as possibly changed ([outcomes and fallbacks](docs/design/cleanup-execution.md#outcomes-and-fallbacks)). Two kinds of failure could be told apart without weakening that rule:

- A connection that fails while it is being set up (a DNS failure, a refused connection, a TLS error) has sent nothing. aiohttp raises `ClientConnectorError` only then, so such a failure could stop the run as unattempted rather than uncertain. A timeout or a dropped pooled connection must stay uncertain.
- `channel_not_found` and `access_denied` on a change are in none of the provider's tables, so they read as uncertain too. Check Slack's documentation of each change method, and list those it documents as refusals.

Either changes how outcomes are classified, so each needs the maintainer's decision first.

## Rights to delete others' messages in one channel

A plan warns when the account may delete what other people wrote, from what the provider says of the account as a whole. Zulip can also grant that right in one channel (`can_delete_any_message_group` on a channel), which the identity does not report, and Slack may have workspace settings that let members delete others' messages. Read such rights per selected channel during discovery, warn only for the channels where they apply, and settle whether an administrator should confirm once more or only be warned.

## Slack app tokens Scorch refuses or outlives

- **Revoking a token Scorch refuses.** A Slack app sign-in or renewal can end with a token Slack issued but Scorch refuses: an Enterprise Grid token, missing scopes, an invalid rotation, another account than the recorded one, or a save that fails. Scorch drops it, but it stays valid at Slack, up to 12 hours for an access token and 30 days for a refresh token, and after a refused renewal the old refresh token is already spent. Revoke such a token with `auth.revoke`, once, never retried, with its errors sanitized. First check live whether Slack hands the same token to an account that approves again, since revoking it would then end the saved sign-in as well, and whether revoking a rotating access token also ends its refresh token.
- **Renewing during a run.** Nothing renews a token during a run, so a run that outlasts a rotating token stops with `token_expired` ([sign-in](docs/providers/slack/sign-in.md)). The provider could renew when Slack answers `token_expired`, which refuses a change before making it, and the CLI save the renewed sign-in before the run goes on. A renewal must never resend a change whose outcome is unknown, and it changes OAuth and retries, so it needs the maintainer's decision first.

## Larger pages for Slack's channel list

Slack's channel list is read 200 channels at a time, as Slack recommends, and Slack accepts up to just under 1000. In the disposable workspace one request for 1000 returned all 720 channels where four pages of 200 were needed, the first of them short ([observed behaviour](docs/providers/slack/behaviour.md#messages-and-channels)). Larger pages would cut the requests of a set, a pattern, or a name far down the list to about a fifth. Before changing the size, test it:

- In a workspace with several thousand channels: that larger pages return the same channels, stay full, and are not answered more slowly, with a timeout, or with more rate-limit waits than the smaller ones; and with a browser session as well as a Slack app.
- That every page still carries the permission evidence a broad listing requires.
- Then give the channel list a page size of its own, apart from the member, history, and reaction listings that share the present one, with the bound on rows per page that goes with it, and record the result in the behaviour table.

## The second interrupt's known gaps

[Cancellation and teardown](docs/design/cleanup-execution.md#cancellation-and-teardown) lists two narrow gaps. A second Ctrl-C that lands between a provider call returning and its outcome being counted reports that item as unattempted rather than unknown, and such an interrupt never adds `connection_close_failed` to the report. Close both, or show why they cannot be closed and say so in the troubleshooting guide.

## An interrupt during a rate-limit wait

A Ctrl-C while a provider waits out a rate limit inside a change, or while it re-reads an item just before changing it, is recorded as a change whose outcome is unknown, although nothing was sent. The run still stops safely, but the report counts an item as possibly changed that was never touched. The provider could tell the engine that nothing of the change has been sent yet, for example through the rate-limit events it already reports, so the engine records such an interrupt as unattempted. It changes how outcomes are kept (safety contract 7), so it needs the maintainer's decision first.

## Keychain entries left behind

`config set credential-store` on a machine where the keychain is out of reach, such as over SSH without D-Bus, cannot delete the old entry, and the record it rewrites no longer names it; the warning names it instead, for deleting by hand. Keep such locators in `credentials.yaml` and delete them the next time a keychain is usable, which needs a field in the credentials file format and care that a locator still in use by another record is never deleted.

## Slack canvases and lists

Slack's file listing returns the user's canvases (mode `quip`) and lists (`list`) beside their uploads, and Scorch counts them as not deletable: only `hosted` and `snippet` files, whose shares were verified, are deleted ([observed](docs/providers/slack/behaviour.md)).

- **A live test.** Neither live sign-in can create them: a browser session gets `not_allowed_token_type` from `canvases.create` and `slackLists.create`, and Scorch's app has no canvas or list scope. Add a setup account to the live suite, such as a separate Slack app with `canvases:write` and `lists:write` used only through `--setup-workspace`, so the tested alias keeps exactly the documented scopes. Then test that a canvas and a list, unshared and shared into a channel, are listed and never planned for deletion, and record how their shares read in `files.list` and `files.info`.
- **Deleting them.** Canvases and lists are documents other people may edit, and their shares read differently from an upload's: the listing names the owner's own direct message, `files.info` does not, and a new channel share showed up only minutes later. Before deleting either, settle what the scope rule means for them (whose edits go with the document, and whether a share or an editor outside the scope protects it), verify their shares live, and decide whether they belong under `files` or a subject of their own. The same holds for any other kind of file skipped now.

## macOS and FreeBSD

The README lists both as [untested](README.md#os-support). Run the test suite and a first cleanup on each, fix what differs, and then either call the platform supported or say what does not work. The keychain, private file writes and locks, and terminal handling are where platforms differ most. A macOS job in CI keeps it working afterwards; FreeBSD needs a virtual machine or runs by hand.

## More providers

Each further provider shows where the boundary still leaks: by the [conventions' test](docs/conventions.md#provider-neutrality), adding it must need no change to a general document or shared module beyond the places providers are listed. Candidates:

- **Mattermost and Rocket.Chat.** Each can run in a container, as Zulip's does, so its live suite gets a disposable server instead of a hosted workspace.
- **Discord.** Its official API acts as a bot rather than as a person, so the design note must first answer whether it lets someone delete their own history with credentials it supports for that.

Each starts with the design note [adding a provider](docs/design/adding-a-provider.md#how-one-is-added) asks for, and nothing of it ships before it is complete.

## Scopes larger than a search returns

A service's search can cap its results, as Slack's does at about 10,000, and Scorch stops rather than work from a cut-off list, leaving the person to narrow the channels or the dates by hand. A provider could split the date range itself, into windows that each stay under the cap, with every hit still confirmed and the whole still one frozen plan. A window that cannot be split further must still stop the run, and the plan should say that the search was split.

## Raising the uv version automatically

The uv version every CI job installs is written in `ci.yml` and again in `release.yml`, and is raised by hand because Dependabot does not update it. Keep it in one place both workflows read, and have an automated pull request propose each new version, after the same waiting period as the other dependencies.

## Repository housekeeping

- Issue templates that ask for what the [security policy](SECURITY.md#reporting-a-vulnerability) asks for, and repeat that tokens, credential files, and real messages never go into an issue.
- A pull-request template that points to the [areas that need human review](SECURITY.md#areas-that-need-human-review).
- A `CODEOWNERS` file covering the workflows and `actions.lock`, so a change to them needs the owner's approval, and the "Require lockfile" Actions policy once the lockfile has proved itself.
