# Python library reference

[Documentation index](README.md) · [CLI reference](cli.md) · [Design overview](design/README.md) · [Development](development.md)

The library discovers a cleanup plan and applies it only when the caller asks. It loads no configuration, asks no questions, and prints nothing: credentials, authorization, and presentation belong to your application. The CLI is one such application.

The flow is always the same:

1. Open a provider through the registry, or from its own package where it offers more; each provider's documents, listed under [providers](providers/README.md), say how.
2. `discover()` resolves the channels, verifies the account, and returns an immutable plan.
3. Your application shows the plan and obtains authorization.
4. `apply()` revalidates the plan and changes items one at a time, reporting each outcome.

## Providers from the registry

The registry builds a provider from a name and its credentials, a string mapping, and returns an async context that owns the provider's resources. In this example the name and the channel reference, `#general`, are Slack's:

```python
from collections.abc import Mapping

from scorch.cleanup import MessageCleanup
from scorch.providers.registry import create_provider, provider_names


async def preview(credentials: Mapping[str, str]):
    async with create_provider("slack", credentials, timeout=30) as provider:
        return await MessageCleanup(provider).discover(["#general"])


print(provider_names())  # Registered names, including "slack".
```

`create_provider` validates the name, the credentials, and the timeout (finite and positive; 30 seconds when omitted) before returning, and raises `RefusedInputError` for any input it refuses, such as an unknown name, a timeout out of range, or credentials the provider refuses before any request; the network is touched only when the context is entered. Inside the context, a provider converts a failure of its own session setup into a sanitized error, such as `request_failed`, and does the same for a failure to close it, which it never ignores, so the CLI can report that closing failed after a run's outcomes (`connection_close_failed`). Exceptions raised by your code pass through unchanged, and the session still closes.

## Discover a plan

```text
MessageCleanup(provider).discover(
    include: Sequence[str], *,
    bounds: TimeBounds = ALL_DATES,
    exclude: Sequence[str] = (),
    on_note: Callable[[DiscoveryNote], None] | None = None,
    request: MessageRequest = MessageRequest(),
) -> MessagePlan
```

| Argument           | Meaning                                                                                                                                                      |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `include`          | A nonempty sequence (such as a list or tuple, never a string) of channel references in the provider's syntax. An empty one fails; there is no "all channels" default |
| `exclude`          | References to subtract from the result, a sequence like `include`. The library loads no saved exclusions, so pass them yourself                              |
| `bounds`           | The date limits, a `TimeBounds`; the default `ALL_DATES` sets none (see below)                                                                               |
| `on_note`          | Synchronous callback for live discovery notes, each a `DiscoveryNote` (from `scorch.cleanup`) whose `kind` is `stale_candidate`, `history_limited`, or `search_retry` and whose `channel_id` is the channel, or `None` for a search across every channel, and `channel_name` its name when the provider has a readable one, for a display only, left out of the note's repr; its exceptions reach the caller unchanged |
| `request`          | What the run does, a `MessageRequest` (from `scorch.cleanup`), validated on construction. Its `action` is the `MessageAction` the plan is for, `"delete"` by default; the plan records it, and `apply()` changes the messages under it. The action decides which messages discovery keeps (step 4 below); under `redact`, those the platform will not let anyone edit but would let the user delete are counted as `not_editable`. Its `messages_scope` is a `MessageScope`: `"sent"`, the default, the messages the user sent; `"scheduled"`, those they scheduled and have not sent yet; or `"sent_and_scheduled"`. A scheduled message is only ever deleted, so `"sent_and_scheduled"` needs an action that deletes first, `"delete"` or `"delete_or_redact"`, and `"scheduled"` needs `"delete"`, whose fallback would have nothing to change; the request refuses any other with `pydantic.ValidationError` and the error type `scheduled_only_deleted`. Either scope needs a provider with `ScheduledMessageLister`, or discovery raises `ChatError` before any channel is read; `apply()` needs `ScheduledMessageDeleter` too ([scheduled messages](#scheduled-messages)). The plan records both fields under the same names |

`TimeBounds` holds the limits, validated together on construction. It is importable from `scorch.providers.models`, because the listing protocols take it too, and `scorch.cleanup` re-exports it:

| Field   | Meaning                                                                                       |
| ------- | --------------------------------------------------------------------------------------------- |
| `start` | Lower limit, included: items must be created at or after this instant                         |
| `end`   | Upper limit, excluded: items must be created before this instant                               |

Both are timezone-aware instants, normalized to UTC; naive or unrepresentable values fail with pydantic's own error types. A `start` that is not earlier than `end` raises `pydantic.ValidationError` with the error type `no_time_between`, so a caller can word the refusal for its own options. To exclude a whole UTC day, as the CLI's dates do, use midnight starting the day after it as `start`, or midnight starting the day itself as `end`. `bounds.contains(instant)` applies the limits. Providers receive the same record: a service that reads between exact times reads between these instants, and a provider whose service filters by day rounds them outwards itself, so that it never leaves out an instant inside the limits.

Discovery changes nothing. The engine checks the arguments (including limits built without validation, and the request, also one built without validation, which it then uses as it rebuilt it) before any provider call, then:

1. calls `provider.resolve_channels(include, exclude=...)`, always passing both as lists. The provider parses both lists, expands sets and patterns, subtracts the exclusions by channel ID, and returns the final channels, each of whose `id` is itself a reference to it. An empty result fails; it never widens to saved or default channels.
2. obtains the signed-in identity with `get_identity()`.
3. lists the candidates with one `list_messages(identity, channels, bounds=...)` call that receives every final channel, so a provider can search them all at once when that takes fewer requests. The bounds only narrow the provider's reads: it may return more than they hold.
4. groups every listed version of each message (by channel and message ID) before looking at the author, and keeps only messages by that user, in those channels, that the plan's action may change (`deletable` for a deletion; for a redaction `editable`, which follows `deletable` when the provider leaves it unknown; either for an action with a fallback), and inside the limits. A message listed more than once whose versions disagree, including on the author, is ineligible: disagreement never favours a change.

The engine never interprets reference syntax itself: `set:`, `#`, and `*` mean whatever the provider says; each provider's channel guide, listed under [providers](providers/README.md), describes its syntax. The `include` and `exclude` lists in Scorch's own `config.yaml` are plain reference strings as the user wrote them; the CLI's pins in `pins.yaml` are not part of this API.

The plan is an immutable snapshot:

| Field                       | Contents                                                                                                                         |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `provider`                  | The registered provider name                                                                                                     |
| `identity`                  | `Identity(user_id, workspace_id, user, workspace, may_delete_others)`; the IDs bind the plan, the labels are for display; `may_delete_others` says whether the service lets the account delete what other people wrote, `None` when the provider cannot tell, and changes nothing Scorch does; `same_account(other)` compares the IDs |
| `channels`                  | The final `Channel(id, name, kind)` objects. `kind` (`public`, `private`, `direct`, `group_direct`, or `None`) is display-only |
| `messages`                  | `Message(id, channel_id, author_id, created_at, deletable, editable, text)` objects, with UTC timestamps, the reasons a provider gives for a message it marks not `deletable` (`ineligible_reason`) or not `editable` (`not_editable_reason`), and the codes of its `deletes_marked` limitations that deleting the message meets (`marks`) |
| `bounds`                    | The `TimeBounds` used                                                                                                            |
| `action`                    | The `MessageAction` the messages were chosen for; `apply()` uses it                                                             |
| `messages_scope`            | The `MessageScope` the messages were chosen for                                                                                  |
| `ineligible`, `stale_candidates`, `history_limited` | Discovery notes: own items that do not qualify, stale candidates (found to be gone or not the user's), and whether the service hid older history |
| `ineligible_reasons` | `IneligibleCount(reason, count)` entries: how many of the `ineligible` items the provider said why for, by `Ineligibility(code, message)`, the reason a provider may give on a `Message`, `File`, or `Reaction` it marks not `deletable` (`ineligible_reason`); a `"redact"` plan counts a message by why it may not be edited instead (`Message.edit_reason`: `not_editable_reason`, or `ineligible_reason` when `editable` follows `deletable`) |
| `limitations`               | The `Limitation` records the provider declared for the plan's subject whose `condition` the plan meets: what it cannot check or do. Show them with the plan; the ones with `at_confirmation` belong where the change is confirmed. `apply()` refuses a plan whose limitations differ from what the provider declares then for such a plan |
| `not_editable`              | With `action="redact"`: own messages left out because the provider marked them not `editable` (Slack: archived channels). `apply()` refuses a plan holding a message its action cannot change |

IDs are opaque strings. A plan holds concrete channels, not the references that produced them, so `apply()` can never widen it; a new `discover()` call builds a new scope. A plan is not proof that the platform showed all history; a provider that knows its result is incomplete must fail instead.

Plans contain message text. Treat plans, progress snapshots, and anything derived from them as private.

## Apply a plan

```text
MessageCleanup(provider).apply(
    plan: MessagePlan, *,
    on_progress: Callable[[CleanupProgress], None] | None = None,
) -> CleanupResult
```

The plan's `action` decides how each message changes. Before the first change the engine rebuilds the plan through its model and checks the provider and its limitations, the items, the operations, and the signed-in account again; [revalidation](design/cleanup-execution.md#revalidation-before-the-first-change) lists the checks. A missing capability fails before the identity check, before any progress callback, and even for an empty plan; the operations are checked in the order the action uses them:

| `action`                 | Required capabilities                                                         |
| ------------------------ | ----------------------------------------------------------------------------- |
| `"delete"` (the default) | `"message_delete"`                                                            |
| `"redact"`               | `"message_redact"`                                                            |
| `"delete_or_redact"`     | `"message_delete"` and `"message_redact"`, checked before anything is deleted |
| `"redact_or_delete"`     | `"message_redact"` and `"message_delete"`, checked before anything is edited  |

A plan whose `messages_scope` covers scheduled messages also requires `"scheduled_message_delete"`; one of scheduled messages only requires that alone.

To refuse before discovering anything, call `MessageCleanup(provider).check_changes(request)`, with the `MessageRequest` you will discover with; `FileCleanup` and `ReactionCleanup` have `check_changes()`. It runs the same check and raises the same `ChatError`, and `apply()` still checks again.

`apply()` returns a `CleanupResult`, a frozen record:

| Field          | Meaning                                                          |
| -------------- | ---------------------------------------------------------------- |
| `eligible`     | Items in the validated plan, a file plan's shares included       |
| `deleted`      | Confirmed deletions (for reactions: removals)                    |
| `redacted`     | Confirmed redactions                                             |
| `removed`      | File shares confirmed taken out of a channel, the file kept elsewhere |
| `already_gone` | Items the provider reported as missing                           |
| `failed`       | Recorded failures, including the uncertain one a stop happened on |
| `failures`     | A tuple of `ItemFailure` entries with sanitized codes, each one of `MessageFailure(channel_id, message_id, code)`, with `scheduled=True` for a scheduled message, `FileFailure(file_id, code)`, `FileShareFailure(file_id, channel_id, message_id, code)`, or `ReactionFailure(channel_id, message_id, name, code)`; `isinstance` and `kind`, a `FailureKind` (`message`, `file`, `file_share`, or `reaction`), tell them apart. Every kind inherits `code`, `uncertain`, and `reason` from `FailureCause`; `reason` is the provider's own words for a refusal when they are readable text, otherwise `None` |
| `processed`    | Property: `deleted + redacted + removed + already_gone + failed`; items never attempted are not counted |
| `unattempted`  | Property: `eligible - processed`, the items never attempted because the run stopped first |

A result refuses counts that do not add up: a `failed` count other than the number of `failures`, or more outcomes than `eligible` items.

A failed or interrupted request may still have changed the item. Never replay it blindly; discover again instead.

### Message actions

`MessageAction` (from `scorch.cleanup`) is one of four values:

- `"delete"` deletes and never edits.
- `"redact"` edits every item and never deletes.
- `"delete_or_redact"` deletes, and edits only an item it may not delete, or one whose deletion the provider refused with `ProviderError(..., outcome="refused", fallback="redact")`.
- `"redact_or_delete"` edits, and deletes only an item it may not edit, or one whose edit the provider refused with `ProviderError(..., outcome="refused", fallback="delete")`. Deleting is a step up from editing, so a caller must choose this action explicitly.

Each action keeps the messages it may change: a `"redact"` plan leaves out messages it may not edit (`Message.can_edit`), counted as `not_editable` when they could be deleted. An action with a fallback sends the first change with its fallback only to a message it may both delete (`deletable`) and edit; any other gets the one change it allows, without a fallback, so a refusal of that change is recorded like any other. An ordinary per-item failure never permits a second operation.

A redaction replaces the text with `REDACTION_TEXT` ("Message content redacted by its author using Scorch."), and the provider returns `"redacted"` only once the service has confirmed that the marker replaced the planned content of that exact message; any other answer is an unconfirmed change and stops the run. How it confirms that is the provider's own: [Slack's redaction](providers/slack/design.md#redaction), for example, requires an answer showing that marker on that message. Redaction is an edit: it does not remove files, edit history, or copies elsewhere. Each redaction writes the current marker, also on a message an earlier run already redacted.

### Scheduled messages

A provider that implements `ScheduledMessageLister.list_scheduled_messages(identity, channels, *, bounds=ALL_DATES) -> list[Message]` lists the user's messages scheduled to be sent in the final channels and not sent yet, each a `Message` with `scheduled=True`, its `channel_id` the conversation it is to be sent to and its `created_at` its send time, which the bounds limit. `ScheduledMessageDeleter.delete_scheduled_message(Message) -> DeleteOutcome` deletes one; the provider reads its scheduled messages again first, refuses one no longer listed, which may have been sent, with `item_unverifiable`, and refuses one now to be sent to another conversation or at another time. A scheduled message's ID may equal a sent message's, so a plan tells them apart by `scheduled` too. It is only ever deleted: whatever the action, a refusal of its deletion is recorded and permits no fallback. `MessageDeleter` and `MessageRedactor` refuse a scheduled message before any request. A plan holds its scheduled messages before its sent ones, the soonest to be sent first, and `apply()` changes them in that order, so one left waiting is not sent before its deletion.

### Files

`FileCleanup(provider)` mirrors the message API:

```text
discover(include=(), *, bounds=ALL_DATES, exclude=(),
         request=FileRequest()) -> FilePlan
apply(plan, *, on_progress=None) -> CleanupResult
```

Deleting a file removes it from every share, so a channel-scoped plan deletes only own files whose every reported share is inside the final channels (`files`). A file whose every share lies outside the final channels is never in the plan, whatever its reach, even when a provider returns it: the plan admits only what `File.in_listing` says a listing returns. A file also shared elsewhere is taken out of the final channels instead: `shares` holds a `FileShare(file, message)` for each of the user's own `ShareMessage`s there, removed with `FileShareRemover.remove_file_share`, and `kept_in_channels` counts files kept in a final channel by a message there that is someone else's, or one whose `ShareMessage.removable` the provider set to `False` when listing: a share it cannot take the file out with is never planned. `None`, the default, means the provider did not check, and taking the share out checks either way. The plan records whether the provider has that capability as `removes_shares`; without it, or without the file's share messages, such a file is counted as `shared_elsewhere`. The `request` is a `FileRequest` (from `scorch.cleanup`) of a `files_scope` and a `file_reach`, which the plan records under the same names. Its `file_reach` is a `FileReach`, `"selected"` by default; `discover(..., request=FileRequest(file_reach="everywhere"))` deletes such files whole unless an exclusion holds them; it resolves `exclude` first through `ExclusionResolver.resolve_exclusions` and records the result as `protected`. The result counts `removed` shares apart from `deleted` files. Its `files_scope` is a `FileScope`: `"channels"`, the default; `"orphaned"`, where `include` must be empty and the plan keeps own files with no share the service places, hidden shares or not; or `"channels_and_orphaned"`, which keeps both. Orphaned files come from the whole workspace, because they belong to no channel. A provider may count shares it cannot place in `File.hidden_shares`; they do not keep a file out of a plan, and a caller should warn that deleting it removes it there too. It may count links from the user's own messages not sent yet, such as scheduled messages, in `File.unsent_shares`: Scorch cannot take a file out of one, so they count as shares beyond the final channels; such a file is never orphaned, is taken out of the final channels, and is deleted whole only with `reach="everywhere"`, when a caller should warn that its links there break. Where it knows the conversations those messages are to be sent to, it lists them in `File.unsent_channel_ids`, no more of them than `unsent_shares` counts; one that is `protected` keeps the file from being deleted whole, as a share there would (`File.kept_by`). A file listed several times is judged on all its versions: the union of their shares and of their unsent shares' conversations, the largest hidden-share and unsent-share counts, deletable only if every version says so. The plan also counts `ineligible` files. File listings send no discovery notes, so there is no `on_note`. Failures are `FileFailure(file_id, code)`, or `FileShareFailure(file_id, channel_id, message_id, code)` for a share.

Providers implement `FileLister.list_files(identity, channels, *, files_scope, bounds=ALL_DATES)` and `FileDeleter.delete_file(file)`, the `"file_delete"` capability. The engine calls `list_files` once per discovery with the request's `files_scope`: with every final channel, and with no channels for `"orphaned"`. For `"orphaned"` and `"channels_and_orphaned"` the provider also returns the user's own files shared nowhere; `File.in_listing(files_scope, channels)` says whether a listing returns a file. `FileScope` is importable from `scorch.providers.models`, and `scorch.cleanup` re-exports it. A provider that knows a file's share list is incomplete must mark it not deletable. Shares a platform hides without any sign (Slack: private conversations the user is not a member of) cannot be checked, so the provider declares them as a [limitation](#adapter-responsibilities), which every file plan carries.

### Reactions

`ReactionCleanup(provider)` mirrors it too:

```text
discover(include, *, bounds=ALL_DATES, exclude=(), on_note=None,
         request=ReactionRequest()) -> ReactionPlan
apply(plan, *, on_progress=None) -> CleanupResult
```

The `request` is a `ReactionRequest` (from `scorch.cleanup`). `ReactionRequest(scan=True)` asks the provider to read the channels' history instead of a reaction index, as a provider does on its own when its credentials cannot use one; `scan` must be a `bool`. A scan reads only within the date limits, so a provider may refuse one without them.

Removing a reaction never changes the message, and the limits apply to the reacted message's time, because platforms do not record when a reaction was added. The plan records `scanned` (history was read instead of a reaction index), `history_limited`, and `ineligible` reactions: those the provider marked not `deletable`, such as Zulip's in archived channels, counted by reason in `ineligible_reasons` when it gives one, and those whose listed versions disagreed. `Reaction.deletable` defaults to `True`, so a provider marks only a reaction the service will not let the user remove. Each user's reaction with one emoji on one message is its own item, and `Reaction.emoji_id` names the emoji: the provider's identifier, which tells apart two emoji with the same name, such as a Unicode emoji and a custom one. A provider whose emoji names are unique, such as Slack's, uses the name. Failures are `ReactionFailure(channel_id, message_id, name, code)`; serialization leaves out `name`, the emoji's name, because it is content.

Providers implement `ReactionLister.list_reactions(identity, channels, *, bounds=ALL_DATES, scan=False)` and `ReactionDeleter.delete_reaction(reaction)`, the `"reaction_delete"` capability. The engine calls `list_reactions` once per discovery with every selected channel, so a provider can read a workspace-wide index once; it must not keep that index for a later discovery. A provider that scans history instead emits the `reaction_scan` note once per channel.

### Progress callbacks

`on_progress(snapshot)` receives immutable `CleanupProgress` objects with `eligible`, `processed`, `deleted`, `redacted`, `removed`, `already_gone`, `failed`, `status`, and `item`: the `Message`, `File`, `FileShare`, or `Reaction` being changed, `None` at `starting` and `complete`. Failure codes are in the result's `failures`.

- Statuses are a `CleanupProgressStatus` (from `scorch.cleanup`): `starting`, `deleting`, `deleted`, `redacting`, `redacted`, `removing`, `removed`, `already_gone`, `failed`, `stopped`, `cancelled`, and `complete`. The five that report an item's outcome, and name the counts a result and a snapshot have, are an `Outcome` (from `scorch.cleanup`): `deleted`, `redacted`, `removed`, `already_gone`, and `failed`. Redact-only runs emit no `deleting` or `deleted`, and only a file plan's shares emit `removing` and `removed`.
- `processed` matches the result's `processed` property: items never attempted are not counted.
- The callback is synchronous and should be quick. If it raises, the run stops with the counts so far and the callback is not called again; the failure is not counted as a failed item.

`apply()` yields to the event loop at every progress step, with or without a callback. A pending cancellation therefore stops the run before the next change, keeping the known outcomes in `CleanupCancelledError.result`.

### Errors and cancellation

Expected failures are `ChatError` subclasses whose messages never contain credentials, response bodies, or payloads. `ProviderError` adds a normalized `code` and says what the engine does next. For a failure every provider can meet, such as a request without an answer, a listing whose pages do not add up, or a channel name nobody has, use the code from `CommonCode` in `scorch.errors`, with your own message in your platform's words, so reports and guides read it alike whichever provider ran; add codes of your own only for what your platform alone has. A shared code that asks something of the user also means the same from every provider: `ProviderError` gives it the meaning `COMMON_MEANINGS` names, such as `other_account` for `channel_identity_mismatch` and `item_owner_mismatch`, whatever `meaning=` says.

- `outcome` is a `FailureOutcome` from `scorch.errors`. `"stopped"`, the default, ends the run. `"refused"` marks a definitive refusal of one item that changed nothing, and the run continues. `"uncertain"` marks a change that was sent but neither confirmed nor refused (a timeout, a lost connection, an unexpected answer); it ends the run, and the engine records the item's failure with `uncertain: True`. Any other value counts as `"uncertain"`.
- `fallback="redact"` or `fallback="delete"` permits that fallback, on a `"refused"` item only; it is ignored otherwise, and so is any other value.
- `message=` adds guidance, which must already be safe to show. The engine records it, without its final full stop, as the failed item's `reason`, and only when it is one line of printable text. `str(error)` is that reason followed by the code in parentheses, such as Slack's `You are not a member of this channel (not_in_channel).`, or `The provider reported CODE.` without one.
- The engine reads these attributes back through the same rules when the error reaches it, because they are plain attributes a provider may change after raising. An error whose attributes cannot be read, such as a subclass that skips `ProviderError.__init__`, is recorded as an uncertain `request_failed` failure and stops the run, keeping every outcome already known.
- `meaning=` says what the failure asks of the user, in terms no provider owns: a `FailureMeaning` from `scorch.errors` (`"sign_in_failed"`, `"expired_during_run"`, `"setup_required"`, `"callback_unavailable"`, `"callback_not_received"`, `"dates_required"`, `"other_sign_in_required"`, `"other_account"`, or `"sign_in_other_account"`), or `None`. The CLI chooses its error code and advice from it and never from `code`, so a failure without a meaning is reported as a failed request. Any other value is dropped, and a shared code in `COMMON_MEANINGS` always has the meaning it names there, also when the engine reads the error back.
- `AuthenticationError`, a `ProviderError`, means the credentials themselves were refused (invalid, expired, or revoked), so callers can tell a sign-in problem from a failed request. Its meaning is `"sign_in_failed"` unless another is given.
- `RefusedInputError`, a `ChatError`, refuses the run's inputs or setup before any request, such as credentials a factory cannot use. A provider that refuses an input as it would refuse a request, such as Slack's bot token, may give it `provider_code=` its own code and `meaning=` a `FailureMeaning`; the code is made safe and an unknown meaning dropped, as for `ProviderError`, and a shared code in `COMMON_MEANINGS` has the meaning it names there. The CLI then reports it as it would that failure of a request: its code and advice from the meaning, `invalid_configuration` without one, and the code as `provider_code`.

The engine adds its own errors:

- `CleanupStoppedError` is a `ChatError` with the partial `CleanupResult` in `.result`. Catch it before a general `ChatError` handler.
- `PlanIdentityError` is a `ChatError` raised by `apply()` before any change when the provider now signs in as another user or workspace than the plan was made for.
- `CleanupCancelledError` has the same `.result` but subclasses `asyncio.CancelledError`, and is raised when the run's task was cancelled. It keeps asyncio's semantics: a task group or `asyncio.timeout` that cancelled the task handles it as its own, and a timeout's `TimeoutError` carries it as its `__cause__`.
- `CleanupInterruptedError` has the same `.result` but subclasses `KeyboardInterrupt`, and is raised when a `KeyboardInterrupt`, such as a second Ctrl-C, reaches the run. Nothing cancelled the task, so it is never taken for a cancellation: like any `KeyboardInterrupt` in a task, it ends the event loop, and `asyncio.run` raises it with the result, also from inside a task group.
- Neither is caught by `except Exception`. A change in flight when either arrived is in `.result` as an uncertain `interrupted` failure. Record the result, then re-raise.
- Cancellation during discovery or the pre-change identity check propagates as plain `asyncio.CancelledError`, because nothing has changed yet.

## Observing a run

Every event is a record from `scorch.providers.events`. To show rate-limit waits, wrap the work in `observe_rate_limits(callback)`: the callback receives a `RateLimitWait` whose `seconds` is the delay before a wait, and one whose `seconds` is `None` after it. A provider calls `notify_rate_limit` before it waits and before it sends the request again, never after sending, so a failing callback always means the request was not sent. `wait_out(seconds, wait)` does both around one wait, where `wait` is a `Wait`, such as `asyncio.sleep`: it tells the end even when the wait is cancelled or fails, and never lets that replace the original exception. `RateLimits(waits, longest)` bounds the waits for one request, and reads the wait a platform asks for: `seconds(value)` rounds a number of seconds up, and `header(values)` reads one `Retry-After` header of whole seconds; each is `None` for a wait longer than `longest` or one it cannot read, so a request is never sent again before the platform allows. `RATE_LIMITS`, three waits of at most 60 seconds, are the bounds every built-in provider uses. The observer is context-local. If it raises, the request is not sent again: during `apply()` the run stops with `CleanupStoppedError` and the counts so far, the item unattempted rather than failed; anywhere else the callback's own exception reaches the code that installed it.

To trace requests, wrap the work in `observe_requests(callback)`. The callback receives a `RequestTrace` once each request has ended, every attempt and retry included: `operation` (the provider's method, such as Slack's `search.messages`), `seconds`, `status` (the HTTP status, or `None` without an answer), `failure` (the exception's type name when there was no answer), and `retry_after` (the wait a rate-limited answer asked for). It holds nothing else of the request or the answer. A provider calls `notify_request` after the request was sent, so a callback's exception is dropped rather than raised: raised, it would make a change that may have happened look unattempted. `requests_observed()` says whether a callback is installed, so a provider can skip building traces nobody reads; building one must never raise into the request it describes. `trace_request(operation, seconds=..., status=..., failure=..., retry_after=...)` does all of this for a provider: it builds nothing while no callback is installed, names `failure`, an exception, by its type only, traces a value the record cannot hold as unknown (`"unknown"` for an operation or a type it cannot name, `None` for a status HTTP does not define), and never raises.

To show discovery progress, wrap discovery in `observe_discovery_progress(callback)`. The callback receives a `DiscoveryProgress` with the `step` (`channels` for listing the workspace's channels to find the selected ones, `search` for searching or listing, `confirm` for confirming candidates by authoritative reads, `read` for reading the user's own items directly, by a query whose answer is itself authoritative, `scan` for reading channel history in place of a search), the `unit` it counts (`pages` of a listing that covers every channel at once, `channels`, `candidates`, or the `messages` a scan has read), and `done` and `total`, `done` never past `total`. A provider reports each step as it starts, with `done` 0, before the step's first request, so a display or a trace shows the step before the requests it makes. `total` is `None` when the service does not say how many there are, as for a listing that only names its next page. `channel_id` names the channel a step that reads one channel at a time is reading now, and is `None` otherwise; `channel_name` is its name, when readable, for a display to show in place of the ID, and is left out of the record's repr, so a log that prints the record does not hold it. A provider that reads one channel at a time can leave the counting to `per_channel(channels, read, step=...)`, which awaits `read` for each channel in order, returns everything the reads found, and reports `channels` progress of `step` as each read starts, naming its channel by the `id` and the `name` of the provider's record, a name that is not readable text left out, and once more when every read has ended. The scope a provider's resolution selected arrives the same way, through `observe_scope(callback)`, as a `ResolvedScope` with the number of `channels` after exclusions and the number the exclusions took out (`excluded`), before anything is listed; the shared `subtract()` reports it. A sign-in method approved in the browser reports its wait for the approval through `notify_approval(ApprovalWait(seconds=...))` as the wait starts, and `ApprovalWait()` once it has ended, approved or not, which `observe_approvals(callback)` receives; a failing observer is dropped there, so showing the wait never changes the sign-in. Discovery notes travel the same way, through `observe_discovery_notes` and `notify_discovery_note`, as `DiscoveryNote` records; `discover(on_note=...)` installs that observer for you. It is context-local and informational, and its exceptions reach the code that installed it.

## Embed a custom provider

A provider is any object that satisfies `scorch.providers.base.ChatProvider` plus the operation protocols it supports. To add one:

1. Implement `name`, `limitations`, `get_identity()`, and `resolve_channels()`.
2. Implement the protocols you support (`MessageLister`/`MessageDeleter`/`MessageRedactor`, `ScheduledMessageLister`/`ScheduledMessageDeleter`, `FileLister`/`FileDeleter`/`FileShareRemover`, `ReactionLister`/`ReactionDeleter`, `LiteralResolver`, `ExclusionResolver`, `ParticipantNamer`, `InclusionMatcher`): implementing one is what makes the provider offer it.
3. Write a synchronous factory `factory(credentials, timeout)` that validates the credentials and returns an async context manager yielding the provider. `credential_text(credentials, key)` from `scorch.providers.values` reads one value as every provider does, as `CredentialText` from `scorch.providers.models`: nonblank text on one line, stripped, or a `RefusedInputError` that names the key and never the value; `optional_credential_text` reads one that may be left out or blank as `None`. `create_provider` validates the timeout before calling it, so the factory receives a finite, positive float. The context owns network resources; the provider object needs no `__aenter__` or `__aexit__`.
4. Register it with `register_provider(Registration(name=..., display_name=..., provider_class=..., factory=..., ...))`, from `scorch.providers.registry` and `scorch.providers.registration`, optionally with sign-in methods, channel-syntax help, and platform limits. `display_name` is the service's name as people know it, which `scorch providers NAME` heads its page with, and `provider_class` is the class of the providers the factory opens.

This in-memory example deletes only from its own list:

```python
from collections.abc import Sequence
from contextlib import asynccontextmanager

from scorch.cli.main import app
from scorch.errors import RefusedInputError
from scorch.providers.models import (
    ALL_DATES,
    Channel,
    DeleteOutcome,
    Identity,
    Message,
    TimeBounds,
)
from scorch.providers.registration import Registration
from scorch.providers.registry import register_provider
from scorch.providers.sign_in import CredentialField, EnteredValues, SignInMethod
from scorch.providers.values import credential_text


class MemoryProvider:
    name = "custom"
    limitations = ()

    def __init__(self):
        self.messages: list[Message] = []

    async def get_identity(self):
        return Identity(user_id="local-user", workspace_id="local-workspace")

    async def resolve_channels(
        self, include: Sequence[str], *, exclude: Sequence[str]
    ) -> list[Channel]:
        references = sorted(set(include) - set(exclude))
        if not references:
            raise RefusedInputError("Select at least one channel after exclusions.")
        return [Channel(id=ref, name=ref) for ref in references]

    async def list_messages(
        self, identity, channels, *, bounds: TimeBounds = ALL_DATES
    ):
        selected = {channel.id for channel in channels}
        return [message for message in self.messages if message.channel_id in selected]

    async def delete_message(self, message) -> DeleteOutcome:
        for stored in self.messages:
            if (stored.channel_id, stored.id) == (message.channel_id, message.id):
                self.messages.remove(stored)
                return "deleted"
        return "already_gone"


def factory(credentials, timeout):
    # Validate locally; a real adapter opens its transport on context entry.
    credential_text(credentials, "api_key")

    @asynccontextmanager
    async def context():
        yield MemoryProvider()

    return context()


register_provider(
    Registration(
        name="custom",
        display_name="Custom",
        provider_class=MemoryProvider,
        factory=factory,
        sign_in=(
            SignInMethod(
                name="api-key",
                summary="Paste the account's API key.",
                flow=EnteredValues(
                    fields=(CredentialField(key="api_key", label="API key"),)
                ),
            ),
        ),
    )
)

if __name__ == "__main__":
    app()
```

The example treats every reference as a literal ID; it does not inherit Slack's syntax. Registration lasts only for the running process, and there is no plugin discovery: run your embedding script instead of the `scorch` executable. To use it from that CLI, sign in with `--workspace ALIAS auth login --provider custom`, which asks for the API key with the provider's first sign-in method, then run `config` and the cleanup commands with `--workspace ALIAS`.

### Sign-in methods

A `Registration` lists the provider's sign-in methods in `sign_in`, the first its default. Without any, users must write the provider's credentials into `credentials.yaml` themselves, and Scorch never renews them. Each `SignInMethod(name=..., summary=..., flow=...)` has:

- a `name`: lowercase letters and digits, words joined by hyphens, at most 30 characters, unique within the provider. `scorch auth login --method METHOD` signs in with it, and plain `scorch auth login` with the first;
- a `summary`: one line of the provider's own facts about the method, which the CLI shows as its help; it names no CLI option;
- a `flow`, of a kind the CLI runs: values typed at prompts (`EnteredValues`), or an approval in the browser (`BrowserApproval`). A method renews its credentials when its flow is an approval (`SignInMethod.renews`), and can be approved on another device when that approval has `start_pasted` (`SignInMethod.approves_elsewhere`).

`EnteredValues(fields=(CredentialField(key=..., label=..., required=True, secret=True, prompt_when=None), ...))`, at least one field:

- The CLI asks for the fields in order, hides input for secret fields, and offers a saved non-secret value as the default. A `key` is lowercase letters and digits, starting with a letter, words joined by underscores, such as `client_id`: the CLI offers a field that is not secret as an option named after it (`--client-id`), and reads secret fields from standard input with `--secrets-stdin`, never as options.
- `prompt_when` receives the values entered so far; a field for which it returns `False` is skipped, not required, and its saved value dropped.
- The typed values are the provider's credentials, saved as they are and never renewed.

`BrowserApproval(fields=..., authorize=..., refresh=..., start_pasted=None)`:

- The CLI asks for `fields` (app settings such as a client ID), then awaits `authorize(settings, timeout)`. It returns a `Grant`: the provider's `credentials` (a nonempty string mapping that keeps any app setting a renewal needs), `expires_at` (when the access token stops working, or `None`), and optionally the `identity` the platform named while signing in.
- Before every command that signs in to the service, a cleanup run or `pin`, the CLI awaits `refresh(grant, timeout)` with the saved grant, whose `identity` is the account recorded at sign-in. It returns the grant unchanged until a renewal is due, then the renewed grant for the same account. If another command saved a renewal meanwhile, the CLI keeps that one when it belongs to the same account and expires later than the grant it started from.
- The optional `start_pasted(settings)` lets the approval happen in a browser on another device, which the CLI offers as `--no-browser` on that method. It returns a `PastedSignIn` with the approval `url`, the `redirect_uri` the browser will be sent to, and `valid_for` seconds. The CLI shows them, then prompts and calls the synchronous `check(pasted)` until it returns `None`: a string is a safe hint to show before asking again, and a `ChatError` ends the attempt. The CLI then awaits `finish(timeout)` once for the grant.
- Raise `BrowserUnavailableError` from `authorize` when no browser could be opened; the CLI then suggests `--no-browser` if `start_pasted` is set, and the provider's other methods.

The provider never prints or prompts. The CLI saves each sign-in as one record in `credentials.yaml` or the OS keychain: the name of the method that made it, the user and workspace IDs that `get_identity()` confirmed, the expiry, and the provider's credentials. Only the credentials reach the provider. A grant whose `identity` differs from the one `get_identity()` then reports is refused. A saved sign-in whose method the provider no longer offers is refused before the next command sends anything, with a request to sign in again; signing in again with another method keeps nothing of the old one but an approval's app settings.

`SignInMethod`, `EnteredValues`, `BrowserApproval`, `CredentialField`, and `Grant`, from `scorch.providers.sign_in`, are frozen pydantic models built with keyword arguments. They validate on construction and raise `pydantic.ValidationError` without echoing the values or accepting unknown fields, and a grant's credentials never appear in its `repr`. Keys, labels, and summaries must be nonblank printable strings, flags booleans, hooks callable, `fields` a tuple of `CredentialField` records with unique keys, and `sign_in` a tuple of `SignInMethod` records with unique names. `Registration` is built the same way and raises `pydantic.ValidationError` for anything else passed in their place, a look-alike such as a dict included; `register_provider` raises `RefusedInputError` for anything but a `Registration`. `Registration.method(name)` returns the method with that name, or `None`, and `Registration.default_method` the first, or `None` without any.

### Channel-syntax help

`Registration(..., selector_help=SelectorHelp(...))` attaches static text that `scorch providers NAME` shows, and `registration_of(name).selector_help` returns it, or `None`. None of these call the factory or read configuration.

These frozen pydantic models live in `scorch.providers.selector_help` and, like the sign-in metadata, take keyword arguments and validate on construction: every text is a nonblank printable string, collections are tuples, an example includes at least one channel, and set selectors are unique. A `Registration` refuses anything other than a `SelectorHelp`.

- `SelectorHelp(literals, patterns=None, sets=(), examples=())`, where `literals` is a required string. It describes the provider's own syntax only: the CLI states how exclusions combine with inclusions and which options pass them, the same for every provider, so the provider's text names no CLI option.
- `SelectorSet(selector, description)` describes one set such as `set:public_channels`. `selector_sets(sets)` builds them from a provider's mapping of set selectors to rules that each have a `description`, in its order, so a set is described where its rule is defined, as the built-in providers do. A rule is any object with a `description` (the `DescribedSet` protocol), so each provider keeps the rest of its rule, such as which conversations the set takes, to itself.
- `SelectorExample(description, include, exclude=())` holds channel references, not command strings; the CLI builds a quoted, read-only command from them that previews a cleanup's change, such as `messages delete`, with the placeholder alias `work`; `scorch providers NAME` shows them, each with the provider's next cleanup in turn, so a few examples show the usual run of each.

For the example above, replace its registration with:

```python
from scorch.providers.registration import Registration
from scorch.providers.registry import register_provider, registration_of
from scorch.providers.selector_help import SelectorExample, SelectorHelp
from scorch.providers.sign_in import CredentialField, EnteredValues, SignInMethod

help_details = SelectorHelp(
    literals="Opaque literal references, such as room-one.",
    examples=(
        SelectorExample(
            description="Preview one literal selector.", include=("room-one",)
        ),
    ),
)
register_provider(
    Registration(
        name="custom",
        display_name="Custom",
        provider_class=MemoryProvider,
        factory=factory,
        sign_in=(
            SignInMethod(
                name="api-key",
                summary="Paste the account's API key.",
                flow=EnteredValues(
                    fields=(CredentialField(key="api_key", label="API key"),)
                ),
            ),
        ),
        selector_help=help_details,
    )
)
assert registration_of("custom").selector_help is help_details
```

The help is documentation only: `patterns=None` advertises nothing and does not forbid patterns, and none of it grants permissions or affects resolution.

### Platform limits

`Registration(..., platform_limits=(...))` is a tuple of sentences, each one thing to know when running a cleanup, such as what makes a run slow or what a channel refuses, naming the cleanup it concerns when not every one. `scorch providers NAME` shows them, with or without selector help. Like the provider's other text, each is a nonblank printable string and names no CLI option. They never cover setup such as permissions, which the provider's documents cover, nor what a plan cannot do, which its limitations state on each plan.

Registrations last for the running process and are shared by everything in it, including the CLI. A name registers once: `register_provider` refuses a second registration of it with `RefusedInputError`. `registration_of(name)` returns the provider's `Registration` record (`name`, `display_name`, `provider_class`, `factory`, `sign_in`, `selector_help`, `platform_limits`) without calling the factory, its `cleanups()` the subjects the provider can preview, each with the changes it offers for it, `provider_names()` lists the registered names, and an unknown name raises `RefusedInputError`. The built-in providers are registered when `scorch.providers.registry` is first imported.

### Adapter responsibilities

Every real adapter must:

- Accept `resolve_channels(include, *, exclude)`, both sequences of strings, refuse a lone string, validate its own syntax in both before any network call, subtract exclusions by channel ID, and fail on an empty result or an unsupported reference. Never drop an exclusion or retry without it. `channel_references` in `scorch.providers.values` is the one check that a list is a sequence of nonempty references.
- Give every channel an `id` that is itself a reference to it: `resolve_channels([channel.id], exclude=[])`, and `resolve_literals([channel.id])`, return that one channel. The CLI's pins send a pinned entry as that ID, and reports name the scope by it, so an ID that reads as something else in the provider's syntax, such as a name, would select another channel or none.
- Accept `list_messages(identity, channels, *, bounds=ALL_DATES)`, one call with every final channel. The `TimeBounds` only narrow the read: return at least every eligible message inside the UTC interval, more if that is simpler, as when the service filters by whole days. The engine filters exactly.
- Return normalized models with timezone-aware UTC times, and keep a verified identity attached to cached channel data so that it cannot leak across accounts.
- Classify system notices, bot posts, and hidden records as not `deletable`, and leave `editable` unknown or false for them: `deletable` says the service lets the user delete it, `editable` that it lets them edit it, and an unknown `editable` follows `deletable`. Say why when you can: `ineligible_reason` for a message not `deletable`, and `not_editable_reason` for one not `editable`, such as past an edit time limit.
- Read every page, respect rate limits, and fail on any sign of an incomplete result.
- Raise only sanitized `ChatError`/`ProviderError` instances, and never print or prompt.
- Return `"already_gone"` for an item the service says is missing. Refuse one a read no longer returns without the service's word that it is gone, such as one that may be hidden from the user, left out of an answer the service says is incomplete, or, not sent yet when planned, sent since, with `ProviderError("item_unverifiable", outcome="refused")`. Use `outcome="refused"` only for a refusal that definitely changed nothing; mark a change that may have happened with `outcome="uncertain"`, which stops the run, and never retry it.
- Before any request, refuse a deletion of a message the plan did not mark `deletable`, or a redaction of one it may not edit (`Message.can_edit`), with `message_not_changeable`, a file it did not mark `deletable` with `file_not_deletable`, a reaction it did not mark `deletable` with `reaction_not_removable`, and a file share whose message your listing marked not `removable` with `share_not_removable`. Refuse a target whose IDs your listing could not have given with a code that says so, such as `invalid_channel_id`, `invalid_message_id`, or `invalid_file_id`.
- State every share of each `File` in `channel_ids`, which has no default: an empty tuple means the file is shared nowhere. A provider that takes shares out also names the messages that hold them in `share_messages`: every one in every channel, or none. Removing a share changes only the user's own message, never deletes the file, and reads the file again first: a share already gone returns `"already_gone"`, and one the read leaves out without telling it gone is refused with `item_unverifiable`. Right before each deletion, read the file again and refuse it with `ProviderError("file_changed", outcome="refused")` when `current.changed_since(planned)`: it now has a share the plan did not show, more hidden or unsent shares than the plan counted, an unsent share to be sent where the plan did not show, or is no longer deletable, as a file whose share list you cannot read in full is; a re-read that disagrees on the file itself, or fails, stops the run.

An adapter declares what it cannot check or do as `limitations`, a tuple of `Limitation(code, message, subjects, at_confirmation=False, condition="always")` records from `scorch.providers.models`, such as Slack's file shares in private conversations the user is not a member of. Each plan of a listed subject carries them; `at_confirmation=True` asks an application to repeat one where the change is confirmed, as the CLI does in its confirmation prompt. `condition="scanned"` limits one to reaction plans found by scanning history (`scanned`), such as Slack's threads a scan cannot reach; only a reaction limitation may have it. `condition="taken_out"` limits one to file plans that take files out of channels (`shares`), such as Zulip's uploads that stay open to every member once linked in a public channel, and `condition="orphaned"` to file plans that cover orphaned files (`files_scope` other than `"channels"`), such as Slack's files attached to messages not sent yet, which it lists as orphaned; only a file limitation may have either. `condition="deletes"` limits one to message plans that may delete one of their sent messages, and `condition="redacts"` to those that may redact one: a message the action, first or as its fallback, may change that way, by `deletable` or `Message.can_edit`; such as Zulip's deleted messages that administrators can restore, and its edit history that keeps redacted text. `condition="deletes_marked"` limits one to message plans that may delete a message whose `marks` hold the limitation's `code`, such as Zulip's uploads that go with the last message that links them, which its listing marks. Only a message limitation may have one of these three. The engine decides which plans meet the condition, and reads a condition Scorch does not define as applying. Every provider declares the attribute, `()` when it has none: a missing one, or a property that raises, cannot be read and is never taken for none. Anything but a tuple of `Limitation` records is refused when the provider opens, at discovery, and before the first change, and `apply()` refuses a plan whose limitations are not the ones the provider declares for its subject then.

An adapter may also report each request it sends through `trace_request` once the request has ended, for the debug trace, naming only the operation, the status or failure type, the time, and the Retry-After wait. Without it, `--debug` shows no requests for that provider; nothing else depends on it.

### Operation capabilities

A provider supports a change by implementing its protocol; the `ProviderCapability` below names it, in plans and reports. `Registration.cleanups()` reads them from `provider_class`, so an application can tell what a provider offers without signing in: each subject whose listing the class implements, which a preview needs, with the changes for it that the class implements, none for a subject it only previews; a subject it cannot list is left out. `create_provider` refuses, when the provider opens, a provider whose class is not its registration's `provider_class`.

| Capability        | Interface                                                     |
| ----------------- | ------------------------------------------------------------- |
| `message_delete`  | `MessageDeleter.delete_message(Message) -> DeleteOutcome`     |
| `message_redact`  | `MessageRedactor.redact_message(Message) -> RedactionOutcome` |
| `file_delete`     | `FileDeleter.delete_file(File) -> DeleteOutcome`              |
| `file_share_remove` | `FileShareRemover.remove_file_share(FileShare) -> RemovalOutcome` |
| `reaction_delete` | `ReactionDeleter.delete_reaction(Reaction) -> DeleteOutcome`  |
| `scheduled_message_delete` | `ScheduledMessageDeleter.delete_scheduled_message(Message) -> DeleteOutcome` |

`DeleteOutcome` is `"deleted"` or `"already_gone"`, `RedactionOutcome` is `"redacted"` or `"already_gone"`, and `RemovalOutcome` is `"removed"` or `"already_gone"`. The engine reads each outcome as these exact strings and fails safe on anything else: an answer that is not one of the operation's outcomes counts as a change whose outcome is unknown, recorded as an uncertain `invalid_delete_outcome`, `invalid_redaction_outcome`, or `invalid_removal_outcome`, which stops the run. An object that is not a string never counts as one of these values, however it compares.

`CHANGES` in `scorch.providers.capabilities` maps each capability to its `Change`: the `protocol` that implements it and the `subject` whose items it changes. `SUBJECT_LISTERS` maps each subject to its listing protocol, `READ_PROTOCOLS` lists every read's protocol, and `OPTIONAL_PROTOCOLS` every read's and change's. Capabilities exist only for changes; a provider implements the changes its service allows, read from its class, which `scorch providers NAME` shows for a registered provider and each provider's documents in the [providers index](providers/README.md) state. The interfaces are runtime-checkable protocols, so inheritance is optional: `apply()` requires a method under the protocol's name that is callable the way Scorch calls it, and fails closed without one. Code typed as `ChatProvider` must narrow to the protocol before calling a mutation. Unsupported operations get no placeholder methods.

Reads are named by their protocol alone, with no capability: `MessageLister`, `FileLister`, and `ReactionLister` for discovery, `ScheduledMessageLister` for a message discovery that covers scheduled messages, `ExclusionResolver` for a file discovery with `reach="everywhere"`, `ParticipantNamer` (below) for the names in direct messages' labels, `InclusionMatcher` (below) for the inclusion that selected each channel, and `LiteralResolver` (below) for the CLI's `pin` command. A read-only provider, implementing no change, can therefore preview every subject it lists; a change is refused by `check_changes()`, which the CLI calls before discovery for a change subcommand, and by `apply()`. Every protocol method is also checked against its signature (`scorch.providers.conformance.conforms`): it must be a coroutine function that accepts the protocol's parameters, positional ones by position and keyword-only ones by name, both all of them and only the required ones. Extra parameters with defaults, `*args`, and `**kwargs` are accepted; a method whose signature cannot be read is refused. `create_provider` refuses, when the provider opens, a provider whose core methods, reads, or changes do not conform; discovery refuses the same before any call, and `check_changes()` and `apply()` count a change method that does not conform as missing. Annotations are not compared, so type-check your provider against the protocols as well.

`LiteralResolver.resolve_literals(references: Sequence[ChannelReference]) -> list[Channel | None]` returns, in order, the one channel each literal name or ID denotes, or `None` for a set or pattern; a missing or ambiguous literal fails. It only reads. `LiteralResolver.reference_kinds(references) -> list[ReferenceKind]` says, in order and without a request, how each reference selects: `name` for a plain channel name, which resolution looks up as written and a pin could hold, `id` for any other reference that names one conversation, `set`, or `pattern`. An application lists a plan's references by these kinds and calls only a `name` looked up without a pin; it reads an answer it does not know as `name`.

A provider may also implement `ParticipantNamer.name_participants(channels) -> dict[OpaqueId, tuple[str, ...]]`, keyed by channel ID, which is a read and no capability: for each direct or group direct message it can name, the names of its other participants, or the user's own for a message to themselves. The CLI words a label from them and the channel's `kind`, the same for every provider, such as `DM with Bo` or `Group DM with Ann, Bo`, and shows it in place of the channel's name. It asks for them after discovery, in table mode only, for the channels its table lists, and never puts them in JSON. A provider leaves out any channel it cannot name and never fails for want of a name. The CLI drops the names of a channel when one is blank or holds control characters, or they are not a list or tuple of at least one, a key that is not a channel ID, and a result that is not a mapping, and a `ChatError` from `name_participants` only costs the labels, never the run.

A provider may also implement `InclusionMatcher.first_inclusions(channels) -> dict[OpaqueId, int]`, a read and no capability: for each of `channels` its latest `resolve_channels` returned, keyed by channel ID, the position in the `include` it received of the first inclusion that matched the channel, in list order when several did. It sends no request, and leaves out a channel that resolution did not return. The shared `subtract()` in `scorch.providers.resolution` returns each selected ID with that position, and `Resolution` keeps it with the latest channels when a provider's resolution returns a `Selected(items=..., first_inclusions=...)`, so a provider built on them inherits it from `ResolvedProvider` there. The positions count every reference as given, a repeated one too, so a provider keeps one selector per reference. The CLI asks for them after discovery and names, in the channel table only, the entry each position stands for; JSON never holds the references. Anything but a position among the inclusions sent, for a channel of the plan, and a `ChatError`, is left out instead of failing the run.

### Redaction capability

A provider that can really clear content has `"message_redact"` by implementing:

```python
async def redact_message(self, message: Message) -> RedactionOutcome: ...
```

It returns `"redacted"` or `"already_gone"` from `scorch.providers.models`; `REDACTION_TEXT` comes from `scorch.providers.values`. To allow the delete-then-redact fallback, raise `ProviderError(code, outcome="refused", fallback="redact")` from `delete_message` only for a refusal that leaves the message untouched and editable. To allow the redact-then-delete fallback, raise `ProviderError(code, outcome="refused", fallback="delete")` from `redact_message` only for a refusal that leaves the message untouched. Mark a message whose edits the platform refuses outright (such as in a read-only conversation) with `editable=False`. Redaction follows the same sanitization and stop rules as deletion and must not claim to erase copies or files.
