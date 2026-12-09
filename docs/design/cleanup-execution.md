# Cleanup execution and safety

[Design overview](README.md) · [Architecture](architecture.md) · [Providers](../providers/README.md)

## Why execution is conservative

Deletion cannot be undone, redaction is an edit rather than erasure, and a network failure can hide a change that succeeded. Scorch therefore keeps discovery, authorization, and execution separate, and reports what it knows instead of claiming that a run completed as a transaction.

An empty plan or a successful run does not prove that nothing matching is left. Search indexing, visibility, retention settings, edits made meanwhile, and copies elsewhere are outside Scorch's control.

## Authorization

A CLI preview changes nothing. A change needs a change subcommand, such as `messages delete`, without `--preview`, and then either its exact name typed in capitals, such as `DELETE` or `REDACT`, or `--no-confirm`; the subcommands and their options are the usage contract in [preview and confirmation](../cli.md#preview-and-confirmation) and [redaction](../cli.md#redaction). The design rules behind them:

- The change is the subcommand, so options cannot combine into a contradictory action: a fallback flag (`--redact-on-failure`, `--delete-on-failure`) is an option of the change it modifies only, and `--preview` refuses `--no-confirm`. A preview is the change's own command with `--preview`, so it shows what that command will do. No environment variable can set any of them, so a leftover variable cannot turn a preview into a change.
- The plan and the prompt name the actual action, including a deletion fallback. No error ever permits a change outside the selected message action.
- JSON mode cannot prompt, so a change there needs `--no-confirm`, checked before any credential work.
- Every invocation discovers a new plan; an earlier preview is never imported as an authorization.

Library callers call `apply()` themselves and own their authorization; the subcommands and the confirmation belong to the CLI. The application's run asks its front end to authorize a change through a callback before the first change; the CLI's shows the plan and reads the typed word, and a change the person declines is a cancellation that changed nothing.

## Discovery

1. One workspace and an explicit inclusion list are selected, plus `exclude`. There is no all-channels or all-workspaces mode. In the CLI, saved exclusions apply even when `--include` replaces the inclusion list, and `--exclude` only adds to them.
2. The engine checks its arguments locally first: both lists, the date limits, and each subject's own requirements (the message action; a file or reaction listing interface). Then the provider validates both lists and resolves the final channels after exclusions; [Slack's rules](../providers/slack/sdk-integration.md#selector-expansion) are one example.
3. The engine obtains the signed-in identity. A provider may bind itself to one account earlier, as Slack's does on its first resolution, and refuse a different identity before reading anything.
4. The provider lists candidates in the final channels only, verified against the platform's records.
5. The engine groups every listed version of an item by its key before looking at the author or owner, and judges the versions together: versions that disagree never favour a change, and the item counts as `ineligible` where one of the user's versions is in scope and inside the limits. A reaction's key includes the reacting user, so another user's reaction with the same emoji is a different item, not a disagreement.
6. It keeps only items by that user, in those channels, marked deletable, and inside the limits, and returns an immutable, sorted plan of concrete channels and items, each once. A message plan also records the action it was discovered for.

Resolution and discovery happen once, before confirmation. `apply()` uses that plan without expanding sets or patterns again or reloading exclusions, so neither membership nor configuration changes can enlarge it afterwards.

### Verifying search hits

Search only proposes candidates. The provider confirms each one with an authoritative read of the conversation itself, for its author, kind, and time; a candidate that cannot be confirmed, or any sign of a truncated read, stops discovery instead of producing a plan that only looks complete. A candidate the reads show to be gone, or not written by the user, is a stale candidate: dropped, counted in `stale_candidates`, and never attempted. [Slack's verification](../providers/slack/design.md#verifying-search-hits) shows how one provider bounds the reads.

### Date limits

`TimeBounds` in `providers/models.py` holds two exact UTC instants, and an item must satisfy `start <= created_at < end`; every engine, the plan models, the CLI, and the providers' listings use it, and `contains` is the test. It is a shared provider contract, so that providers receive it without importing the engine. The CLI turns its options into those instants before any credential work:

- `--before` and `--after` name a UTC calendar day or a time, and exclude what they name. As `end`, a date is midnight UTC at its start and a time is itself. As `start`, a date is midnight UTC at the start of the next day and a time is one microsecond later, the first instant Python's datetimes can tell apart from it. The option parsers produce these instants directly, and nothing keeps the text as typed. The plan keeps them exact; the plan view and the JSON report show them to the second.
- `--older-than` becomes one exact UTC instant, the `end`, and `--newer-than` a cutoff whose next microsecond is the `start`, as for an `--after` time. Both are computed from one reading of the clock, and stay fixed during the run.
- Every CLI run names its dates: at least one limit, or `--all-dates`, which has no environment variable, so a run never covers every date because a limit was left out or its variable went missing. The library keeps `ALL_DATES` as its default, because a caller states its bounds in code.
- The interval must not be empty, and an `--after` with nothing representable after it is rejected. The CLI rejects impossible combinations before signing in, and the engine and its models reject them before any provider call.
- Providers receive the same `TimeBounds` to narrow their reads: a service that reads between exact times reads between its instants, and a provider whose service filters by day rounds them outwards to whole days itself, so that it never leaves anything out. The engine filters on the exact timestamps itself. A provider may return more than asked, never less; its filtering is an optimization, not the authorization boundary.

## Revalidation before the first change

Before the first change, the engine refuses anything but its own plan type, rebuilds the plan through its validating model, even if the caller built or copied it without validation, and checks, in this order, that:

- the plan belongs to this provider, and states exactly the limitations the provider declares now for the plan's subject whose condition the plan meets (a `scanned` one only on a reaction plan that records a scan; a `deletes` or `redacts` one only on a message plan whose action may delete or redact one of its messages; a `deletes_marked` one only on a message plan that may delete a message the provider marked with its code), so a copy that dropped one, or a provider whose declaration changed, cannot confirm a change without its warning;
- every item is in a planned channel, by the planned user, eligible, and inside the limits, and no item appears twice; discovery and apply judge items with the same rules, so a plan holds exactly the items its own rules admit;
- the provider implements every operation the plan's action needs through its protocol, checked in the order the action uses them;
- the signed-in user and workspace still match the plan, compared by the plan's own rebuilt identity, never by the object the provider returns.

Every answer a provider gives the engine, its identity, its resolved channels, and its listed items, is rebuilt as exactly the shared record, so an answer of another type is refused with a `ChatError` before it is used, and a subclass cannot bring behaviour of its own, such as an identity that claims every account.

The selected operations are looked up, checked to be callable as their protocols say (`conforms()`: a coroutine function, under the protocol's name, accepting the protocol's parameters), and kept for the run. Anything missing or inconsistent fails with a sanitized error before the identity check, before progress, and even for an empty plan.

Two earlier checks only refuse sooner and replace none of this. The registry refuses a provider whose core methods, reads, or changes do not conform, or whose class is not the one registered, when the provider opens. For a change subcommand, the application's run (`application/runs.py`) makes the same operation check through `check_changes()` before discovery, so a provider that cannot make the change is refused before the preview and the typed `DELETE`.

Each action is judged by what the service lets the user do: a deletion needs `deletable`, a redaction needs `editable` (which, when the provider cannot tell, follows `deletable`, so content that is not the user's is never edited), and an action with a fallback needs either. A redact-only plan counts a message it cannot edit but could delete as `not_editable`, and one it can do neither to as `ineligible`, explained by why it cannot be edited (`Message.edit_reason`); every other plan explains an ineligible message by why it cannot be deleted. In a plan with a fallback, a message the first change cannot reach starts with the fallback, instead of a request the service is known to refuse. A message plan also records `ineligible` (own items that do not qualify), `stale_candidates` (candidates the authoritative reads showed to be gone or not the user's), and `history_limited` (the service hid older history). Providers emit the last two, and the transient `search_retry`, through `providers/events.py` as `DiscoveryNote` records; `discover(on_note=...)` forwards each note as it happens. Providers also report progress there, per page of a listing that covers every channel, per channel, naming the channel being read, per candidate confirmed, or per message a scan reads, and the scope a resolution selected, as counts, which the CLI shows while discovery runs. A candidate missing under limited history stays unverifiable and stops discovery.

Revalidation does not lock anything remotely: an item can still change after discovery.

## Outcomes and fallbacks

Changes happen one at a time. Providers return explicit outcomes or raise sanitized errors; an unknown exception or an invalid outcome stops the run instead of counting as success. Messages, files, and reactions each describe themselves once in `cleanup/_engine.py` and share one apply loop in `cleanup/_execution.py`, so the rules below cannot drift between subjects.

- `ProviderError(outcome="refused")` marks a definitive refusal of one item and lets the run continue. It does not by itself permit a second action.
- The delete-then-redact fallback needs the `delete_or_redact` action, the redaction capability, and `fallback="redact"` on the refusal. The redact-then-delete fallback needs `redact_or_delete`, the deletion capability, and `fallback="delete"`.
- A stopping or uncertain failure never permits either fallback.
- Each item gets exactly one outcome: a refused deletion followed by a successful edit counts once, as redacted.
- A `ProviderError`'s attributes are plain, so the engine reads them back with the rules the error applies when it is built: the code made safe, an unknown outcome uncertain, a fallback only for a refusal and only one a change can be, and a reason only when a person can read it. An error whose attributes cannot be read, such as a subclass that skips `ProviderError.__init__`, is an uncertain `request_failed` that stops the run. Recording a failure therefore never fails and never loses the outcomes already known.
- An answer that is none of the operation's outcomes is recorded as `invalid_delete_outcome`, `invalid_redaction_outcome`, or `invalid_removal_outcome`, uncertain, and stops the run.

Each provider classifies its platform's answers into these outcomes. Only a refusal the provider knows left the item unchanged lets a run continue; an answer that neither confirms nor refuses, such as a timeout, a lost connection, an unexpected status, or a malformed body, is uncertain and stops the run. [Slack's classification](../providers/slack/design.md#refusal-codes) lists its codes.

The result, a frozen record the run replaces with each outcome, counts `deleted` (confirmed deletions; for reactions, removals), `redacted`, `removed` (file shares taken out of a channel), `already_gone`, and `failed` with their `failures`, each a `MessageFailure`, `FileFailure`, `FileShareFailure`, or `ReactionFailure`. The processed count is their sum; items never attempted after a stop are not failures. A run can stop with no failed item, for example when a progress callback raises outside any request.

A redaction is confirmed only by an answer that shows the exact marker on the exact message ([Slack's rules](../providers/slack/design.md#redaction)). Redaction removes neither uploaded files nor edit history, exports, retention copies, or other people's copies.

## Files

`cleanup/files.py` follows the message engine with one extra rule: deleting a file removes it from every conversation it is shared in.

- A channel-scoped plan deletes a file whole only when every share it reports lies inside the final scope; a file the provider marks not deletable, such as Slack's placeholders and links to external files, counts as `ineligible`.
- A file also shared outside the scope is taken out of it instead: the plan holds a `FileShare` for each of the user's own messages that shares it in a selected channel (`File.share_messages`), each removed with one change (`"remove"`, outcome `removed`) that leaves the file wherever else it is shared. A share held by someone else's message stays, as does one of the user's messages the provider found it cannot take the file out with when listing (`ShareMessage.removable` false, such as Slack's link previews), and the plan counts such files (`kept_in_channels`). The provider refuses to take out a share it found it cannot, before any request (`share_not_removable`), and checks a planned one again either way. A provider without the optional `file_share_remove` capability, or a file whose share messages it cannot name, leaves the file skipped as `shared_elsewhere`, never attempted.
- With `reach="everywhere"` (`--everywhere`), such a file is deleted whole too, unless one of its shares is in an excluded channel: discovery first resolves the exclusions on their own (`ExclusionResolver`), records them as the plan's `protected` channels, and a file in one is only taken out, so saved and per-run exclusions keep protecting their channels (safety contract 3). The CLI counts the files a deletion reaches beyond the selected channels and repeats the count at the confirmation prompt.
- A `FilePlan`'s `files_scope` says which files it covers: `channels`; `orphaned` (`--orphaned only`), own files with no share the service places, hidden shares or not, which takes no channels; or `channels_and_orphaned` (`--orphaned also`), both from one discovery. Orphaned files come from the whole workspace. The scope rule, the re-read before each deletion, and the unreported-share limitation apply to every file alike. The date limits apply to the upload time.
- A provider may also count shares it cannot place (`File.hidden_shares`), such as Zulip's links from messages the user cannot see. They have no channel to judge, and the file is the user's own, so they do not keep it out of a plan; the plan counts the files that have them, and the CLI warns in the plan's notes and again at the confirmation prompt that deleting them removes them there too.
- A file listed through several channels is judged once, from every version the listings returned: its shares are the union of all of them, its share messages too, each message once, unless a version did not name its own or versions disagree on who wrote one, and a message one version marks not `removable` stays so, its hidden shares the largest count any version gave, it is deletable only if every version says so, and versions that disagree on owner or upload time make it `ineligible`. A later listing that shows an outside share therefore excludes a file an earlier listing made look safe.
- `apply()` revalidates the plan under the same rules, files and shares alike, and changes one item at a time, in upload order, with the message engine's stop, continue, cancellation, and no-replay rules. A failed deletion is a `FileFailure` carrying the file ID, as a file belongs to no single channel; a failed removal is a `FileShareFailure` naming the file, the channel, and the message.

The rule depends entirely on the share list, so a provider must not decide on an incomplete one: a file whose shares it cannot read in full is not deletable unless it counts the ones it cannot place as hidden shares, and right before each deletion the provider reads the file again and refuses it as `file_changed` if it now has a share the plan did not show, more hidden shares than the plan counted, or is no longer deletable (`File.changed_since`). Before taking a share out, it reads the file and the message again: a share already gone counts as `already_gone`, and only the user's own message is ever changed. [Slack's rules](../providers/slack/design.md#files) give the details.

**Limitation.** A platform may hide some shares without any sign, as Slack hides shares in private conversations the user is not a member of. The rule then protects only the conversations the platform reports. Because the gap cannot be detected, the provider declares it as a limitation of file plans, marked to be repeated at confirmation: every file plan with eligible files carries it, and the CLI states it in the plan's notes and again at the confirmation prompt. A missing or malformed declaration refuses the provider when it opens, discovery before any request, and `apply()` before the first change, which also refuses a plan that does not state the declaration as it is then, so the warning cannot silently go missing.

## Reactions

`cleanup/reactions.py` follows the message engine for the user's own emoji reactions. Removing a reaction never edits the message, so there is no redaction. Platforms do not record when a reaction was added, so the date limits apply to the time of the reacted message. Reactions are keyed by channel, message, emoji, and reacting user; versions of one reaction that disagree count as `ineligible`, as does one the provider marks not `deletable`, such as Zulip's in an archived channel, and a `ReactionFailure` names the channel, the message, and the emoji separately.

A provider may read an index of the user's reactions or scan the conversations' history within the date limits, and the plan records `scanned`. A provider whose scan reads everyone's messages may refuse one without a date limit, as Slack's does; [Slack's paths](../providers/slack/design.md#reactions) show both.

The engine calls `list_reactions` once per discovery with every selected channel, so the index is read once per discovery and never kept for a later one: reactions added or removed in between are always seen.

## Retries and waits

A timeout or a lost response is not a failure: the change may have happened. Scorch never repeats an uncertain change or a single-use OAuth exchange. A provider may send a request again only after a definitive rate-limit answer that names a valid, bounded wait, as Slack's does for an HTTP 429 with a `Retry-After` ([bounded retries](../providers/slack/sdk-integration.md#bounded-retries-only)).

A rate-limit wait is reported before it starts and is not progress: outcome counts do not move. The terminal shows a countdown without the provider depending on the terminal; JSON mode stays silent.

## Cancellation and teardown

In the engine:

- A cancellation during a change records that item as uncertain (`interrupted`) and raises `CleanupCancelledError` with the known results in `.result`, keeping `asyncio.CancelledError` semantics. A `KeyboardInterrupt` that reaches the run, such as a second Ctrl-C, does the same but raises `CleanupInterruptedError`, a `KeyboardInterrupt`: nothing cancelled the task, so a task group must not take it for a cancellation of its own and end as if the run had finished. The remaining items are not attempted, and nothing is rolled back.
- Progress callbacks are synchronous and run between requests. `apply()` yields to the event loop at every progress step, with or without a callback, so a pending cancellation stops the run before the next change or fallback, or before returning, without inventing an uncertain request.
- A callback that raises stops the run with the counts so far and is not called again; a pending cancellation takes precedence over it.
- A rate-limit observer that raises during a wait does the same. Providers notify before a wait and before sending the request again, never after sending, so the item is unattempted, never a failed or uncertain request. Its exception travels past the provider's error translation as an `ObserverFailure`. A read the provider makes after the change was sent, such as Zulip's read-back of a refused change, drops the observer's failure instead and counts as a read that could not tell, as a failing trace observer is dropped, so a sent change is never counted as unattempted.
- A cancellation during discovery or the pre-change identity check propagates without a result, because nothing has changed yet.

In the CLI:

- A stopped or interrupted run becomes the regular report, with `stopped: true` when items were left unattempted (the only thing `stopped` means), `interrupted: true` when it was interrupted, and a nonzero exit status. The application records the known outcomes in a run state the command owns (`RunState`) before presentation and the provider context end, so they survive a failure or a first interrupt while `asyncio.run` shuts down, and the command builds its report from it. A final checkpoint after teardown delivers a cancellation that a context exit requested without suspending.
- A failure or interruption during teardown keeps the known results as recorded and adds the fixed `connection_close_failed` error, with exit status `1`; it never turns the run into "nothing changed", and never marks a run that reached every item as stopped. That code means only a failure while closing the connection. Under `--debug`, the failure is traced like any unexpected error.
- An interruption that stopped execution itself is reported as `interrupted: true` with its interrupted item. SIGTERM and SIGHUP are interruptions too: while a cleanup command runs, the CLI lets each cancel the main task as asyncio's runner does on Ctrl-C, and at the confirmation prompt each counts as no answer. A signal someone set to be ignored, as `nohup` does with SIGHUP, stays ignored. A second interrupt raises `KeyboardInterrupt` in whichever frame is running; the engine treats it as cancellation, so it also ends with `interrupted: true` and the item in flight reported as `interrupted`. The CLI's own error code for a run cancelled before anything changed stays `cancelled`.
- The run marks its state, never the report, when the engine announces its first change (the `starting` progress event, sent after every check). A failure that escapes after that without recorded outcomes says that some changes may already have completed, never that nothing changed.
- `SIGKILL`, a broken pipe, a crash, or further interrupts while the runner shuts down can still prevent the report, so callers must check the exit status as well as the JSON.

Known gaps, both narrow: a second Ctrl-C landing in the few bytecodes between a provider call returning and its outcome being counted reports that item as unattempted rather than unknown; and such an interrupt never adds `connection_close_failed` to the report.

## Presentation and privacy

Interactive runs show one transient progress line, which says each stage the run is waiting on, and then one persistent result. While discovery reads one channel at a time, the line names the channel being read, and a live note about one channel, such as a restarted search, names it too: by the name the provider gives with the event (`channel_name`), or else its ID. Those names reach only the terminal, never a JSON document, the debug trace, or a file. Redirected output shows no progress. JSON mode prints one document and never prompts, opens a browser, or prints status.

Reports keep the local alias apart from the remote workspace, and the user's intent apart from the authorized scope: the table shows the alias and the inclusions and exclusions as given, while `channels` is the authoritative concrete scope, by ID, never expanded again.

Every plan shows the identity, the alias, the channel references and exclusions, the date limits, and what was found. Only a plan for a change shows the action, and for redaction also the marker and the warning that redaction is not erasure. The final human result shows only outcomes, processed and unattempted counts, the failure codes, applicable warnings, and then the time taken; failing items are listed only with `--verbose`. A change with nothing eligible asks nothing and shows its plan with a note that there is nothing to change. Printing happens inside the command's error boundary, and a character the terminal cannot encode is printed as a replacement, so no report ends in a raw traceback.

Ordinary plans contain metadata and the channel list. `--verbose` adds the items with their text or file names, in previews and before confirmation, but never repeats them in the final result. A JSON plan report keeps the account, the channels, and, with `--verbose`, the items by ID, with the date limits, the action, the counts, and the times, but never content or human-facing names: no message text, file names, emoji, channel or workspace names, local alias, or selectors as typed. Those are for the table only, so a saved or shared report never holds what people wrote or what anything is called. Setup and pin reports follow the same rule in JSON: accounts and channels by ID, saved lists by count, never a reference as saved, except the exclusions a `config` change removed, or a name the service gave; only a query of the configuration (`config show`, `config list`, `config get`) gives the saved references, which are what it asks for. Both kinds of report deserve protection. Errors never contain SDK payloads, credentials, message text, or tracebacks, and never repeat an invalid option or variable value. The one input an error repeats is an invalid selector from the user's own configuration or command line, so they can find it: in the table only, shortened to 80 characters, with control characters escaped. The provider raises one `RefusedReferenceError` holding the reference apart from its words, so a JSON error names the problem without the selector.

The debug trace (`--debug`) is opt-in and built only from Scorch's own events: `RequestTrace` records from `providers/events.py`, which name a request's operation, status, time, and Retry-After wait; the stages a run reaches (`application/events.py`), the scope as counts, the discovery steps, and the kinds of discovery notes, never the channels they concern; and the types and code locations of an unexpected error. It never reads the SDK's logger, a request's URL parameters, headers, or body, an answer's body or any header but a rate-limited answer's `Retry-After`, exception text, or a frame's locals. A request is traced after it was sent, so a failing trace observer is dropped instead of being carried past the provider: carried, it would count a change that may have happened as unattempted. A provider whose trace runs inside the request itself must also never let building a record fail the request ([Slack's trace](../providers/slack/design.md#request-trace)): a confirmed change is never turned into an unknown outcome, and a cancellation stays a cancellation.

`duration_seconds` is measured with a monotonic clock from the start of the command through teardown and event-loop shutdown, before the final rendering, and includes any wait for confirmation. It is not a service latency.

## Credentials and concurrent runs

`config.yaml`, `credentials.yaml`, and `pins.yaml` are written through a private temporary file and an atomic rename. Saved exclusions change only through `config`.

**Account binding.** `auth` records the verified user and workspace with the credentials. Every command compares that record with the account the credentials sign in as, and stops with `identity_mismatch` before using a provider that signs in as someone else. A record without those IDs binds nothing; the plan still binds the live identity.

**Keychain entries.** A sign-in's credentials are either inline in `credentials.yaml` or in one OS keychain entry, named by the record's random `locator` and reached through `keyring` only when a protected backend exists. A keychain record also keeps the account IDs, which are not secret, so `auth login` refuses switching an alias to another account, which takes `auth reset`, even when the entry cannot be read; a record that gives up its sign-in when the store changes keeps them too.

- Replacing an entry is staged: a new entry under a new locator, then the `credentials.yaml` commit, then best-effort removal of the old entry. If the commit fails before the file is replaced, the new entry is removed; if the file was replaced but its durability cannot be confirmed, or it cannot be read back, both entries are kept, because the file may already name the new one. Whichever record is current after a failure names an entry that exists.
- For a record or a chosen store that says `keychain`, an unavailable keychain is an error, never a fallback to the file; only the `auto` store picks the file when no keychain is available, and records that choice. A locked keychain, or a read the backend failed to answer, never counts as "nothing saved": the entry may exist, so nothing is replaced or deleted.
- A copied configuration directory names the same entries as the original, so a replacement by either directory leaves the other asking for `auth login`.

**The files and their lock.** A `credentials.yaml` that group or others can access, or that another user owns, is refused on every read, as `ssh` refuses an exposed key. The configuration directory, `config.yaml`, and `pins.yaml` decide what a run touches, so each is refused on every read when group or others can change it or another user owns it. One check, `refuse_exposed()` in `application/config.py`, applies both rules; Scorch never changes a mode itself. Every read-modify-write of `config.yaml`, `credentials.yaml`, or `pins.yaml` (sign-in, renewal's compare-and-save, moving stores, `config`, `auth` adding a workspace, `pin`, dropping pins) holds an advisory `flock` on the directory's `.lock`, reentrant within a process and freed by the kernel if the process dies, so concurrent commands cannot write back files they read before another committed. The lock is never held across a network call or a prompt.

**Renewal.** Token renewal writes only the sign-in record, and compares the saved credentials again before storing, so it never overwrites a newer sign-in. It refuses a renewal that proves to sign in as another account, but keeps one whose account check could not finish (a timeout, a dropped connection, an interruption): the old refresh token may already be spent, and every command checks the recorded IDs before using the credentials. Renewal is not a cross-process lock, so runs sharing a rotating token should not overlap.

**Pins.** Pins carry the workspace they were verified in. A run whose credentials sign in to another workspace, or whose saved lists no longer contain a pinned entry, stops with `stale_pins` before discovery. `pin` refuses to save when the channel lists changed while it was resolving them, so its pins always describe the lists they were computed from.

## Verification

The [test-suite guide](../testing.md) lists where each of these behaviours is tested, at the engine, CLI, provider, and wire levels. Changes against a real workspace are never part of the default suite.
