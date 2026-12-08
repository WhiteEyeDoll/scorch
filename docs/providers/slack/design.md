# Slack provider design

[Slack](README.md) · [SDK integration](sdk-integration.md) · [Observed behaviour](behaviour.md) · [Architecture](../../design/architecture.md) · [Cleanup execution](../../design/cleanup-execution.md)

How the Slack provider implements the shared contracts in the [architecture](../../design/architecture.md) and [cleanup execution](../../design/cleanup-execution.md) documents. Its use of `slack-sdk` is in [SDK integration](sdk-integration.md), and the platform behaviour it relies on in [observed behaviour](behaviour.md).

## Modules

| Module                                       | Responsibility                                                                                     |
| -------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| `provider.py`                                | Composes the rest into `SlackProvider`, and binds it to one account                                |
| `boundary.py`, `pages.py`                    | The one request boundary for reads, changes, and sign-in's single-use exchange; the cursor and page-number loops, and the one listing across every channel |
| `payloads.py`, `validation.py`, `errors.py`, `scopes.py` | Response models and checks; Slack's ID, timestamp, token, emoji-name, and user-content rules; every error code with its one message, and how each change's refusals are judged; the user scopes sign-in asks for and the scope each request needs |
| `selectors.py`, `selector_help.py`, `catalog.py`, `channel_resolution.py` | Channel syntax and its help text, channel listing with permission evidence, and subtraction by ID |
| `identity.py`, `search.py`, `message_discovery.py`, `history.py`, `times.py` | The signed-in account; message search, its paging checks and retries, and the choice between one search and one per channel; confirming each hit against history and replies; history and replies reads and the rows they find; date hints widened for search's day-granular filters, or read as exact times |
| `people.py`                                  | Member names, and the labels of direct and group direct messages made from them, within a lookup budget |
| `messages.py`, `files.py`, `file_shares.py`, `reactions.py` | Message deletion and redaction; file listing and deletion; taking a file out of one conversation by editing or deleting the message that shares it; reaction listing and removal |
| `session.py`, `registration.py`              | The owned SDK session with its transport safeguards; the factory and the registration             |
| `oauth.py`, `oauth_callback.py`, `oauth_tokens.py` | The desktop sign-in with PKCE: the flow, the loopback listener, and the token exchange      |

## Opening a provider

`create_provider("slack", ...)` follows the [registry's path](../../design/architecture.md#operations-and-resource-lifetime): the registry validates the timeout and the factory the token and the cookie; entering its context opens the SDK session and yields a `SlackProvider` around the SDK client; leaving it closes the session.

An application can instead hand its own client to `SlackProvider`. It then owns the client's settings and teardown, and Scorch's session safeguards do not apply.

The identity comes from `auth.test`, which binds it, and `users.info`, read once per session, which labels it: the account's email, and whether it is a workspace admin or owner (`is_admin`, `is_owner`), whom Slack lets delete other members' messages. Without the `users:read` scope both stay unknown.

## Channel resolution

- `selectors.py` parses both lists before any request into literal names and IDs, sets, and `*` patterns.
- `catalog.py` lists conversations, checks the permission evidence on every page and the workspace, and classifies each conversation from its metadata. Broad listings include archived and unjoined channels and follow every cursor, even after short or empty pages; a lookup of names alone stops at the page that finds the last of them ([enumeration](sdk-integration.md#enumeration)).
- `channel_resolution.py` matches every reference against channel IDs, subtracts the union of exclusion matches from the union of inclusion matches, and sorts the result by `(name, id)`. Exclusions win whatever their order or spelling. Unknown or ambiguous names, inclusion sets or patterns that match nothing, and an empty result all fail; exclusion sets and patterns may match nothing.
- `provider.py` binds the provider to the account `auth.test` verified on its first resolution, and refuses any other before reading. Every listing calls `auth.test` again and refuses an identity that is not the account signed in now, also a listing without channels such as one of orphaned files, and it reads only channels the latest resolution returned.

Group direct messages are conversations like the others: selected by their set or ID, searched by ID, and cleaned up the same way. The [SDK notes](sdk-integration.md#group-direct-messages) say what that rests on, and the [channel syntax](channels.md) shows the user's view.

## Verifying search hits

For Slack, search only proposes candidates. `conversations.history`, and `conversations.replies` where needed, confirm each one's author, type, and timestamp:

- All candidates in a channel first share one history read from the oldest to the newest, which may take at most one page per candidate and is given up as soon as it is on course to take more. Many own messages spread over months in a quiet channel therefore cost one paginated read, not a read each.
- A shared read is also given up at the bound on a cursor listing, so more than a thousand candidates in one channel never fail as runaway pagination. The candidates a read given up did not reach fall back: those within a day of each other share a read on the same terms, and the rest, with any a shared read did not reach, are read exactly (`oldest` = `latest` = the timestamp). A single candidate is read exactly at once.
- Verification therefore takes about one page per candidate in a busy channel, one more for a thread reply, and never more than about three, instead of walking a busy channel's whole history.
- System events, hidden records, bot posts, and unknown subtypes do not qualify.
- A candidate that both a complete history read and an exact replies read show to be gone is a stale candidate: dropped, counted in `stale_candidates`, and never attempted. So is one whose history or replies row names another author, or none. Slack answers the replies read for a deleted top-level message with `thread_not_found`, which counts as gone only when the history read was complete and not limited.
- A candidate that cannot be confirmed, or any sign of truncated pagination, stops discovery instead of producing a plan that only looks complete. Search returns at most about 10,000 results; a larger scope must be narrowed.

Unverified assumption: on a free plan, this relies on Slack marking even an exact single-timestamp read of hidden history with `is_limited`. The test workspace is on a paid plan, so this was not observed. If Slack does not mark it, a hidden message could be counted as stale (not changed, but reported as gone from search) instead of stopping the run as unverifiable.

Date hints: search widens each hint by a day or two for time zones and omits a hint that cannot be widened; file listing and history reads take exact timestamps and read the hints as they are.

## Refusal codes

Slack's request boundary (`providers/slack/boundary.py`) classifies an `ok: false` answer by its code and the operation, with the rules in `providers/slack/errors.py`. Only the denials and the already-gone codes let a run continue; everything else stops it. On a change, every answer outside the denials, the already-gone codes, and the refusals Slack sends before it acts is uncertain: the item may have changed.

| Operation       | Slack `error`                                                | Outcome                                                         | Basis                                                                                                                                            |
| --------------- | ------------------------------------------------------------ | --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| delete          | `cant_delete_message`, `compliance_exports_prevent_deletion`, `message_too_old` | `failed`, continue; redaction fallback allowed  | [chat.delete](https://docs.slack.dev/reference/methods/chat.delete) documents `cant_delete_message` and `compliance_exports_prevent_deletion`; `message_too_old` is an administrator policy refusal |
| delete          | `edit_window_closed`                                         | `failed`, continue; no fallback                                 | Administrator edit-window policy: such messages cannot be edited either                                                                          |
| edit            | `cant_update_message`, `edit_window_closed`, `is_inactive`   | `failed`, continue; deletion fallback allowed                   | [chat.update](https://docs.slack.dev/reference/methods/chat.update); `is_inactive` means an archived, frozen, or deleted channel                 |
| delete or edit  | `message_not_found`                                          | `already_gone`                                                  | Both methods document it                                                                                                                         |
| file delete     | `cant_delete_file`; `file_changed` (Scorch's own re-read)    | `failed`, continue                                              | Scorch's classification: `MUTATIONS` in `providers/slack/errors.py`; the re-read in `providers/slack/files.py`                                   |
| file delete     | `file_not_found`, `file_deleted`, `file_is_deleted`          | `already_gone`                                                  | Scorch's classification: `MUTATIONS` in `providers/slack/errors.py`                                                                              |
| reaction remove | `no_reaction`, `message_not_found`                           | `already_gone`                                                  | Scorch's classification: `MUTATIONS` in `providers/slack/errors.py`                                                                              |
| any             | HTTP 429 after the bounded retries, whatever its body        | `ratelimited`, stop                                             | [SDK integration](sdk-integration.md#bounded-retries-only)                                                                                       |
| any             | `invalid_auth`, `not_authed`, `token_revoked`, `token_expired`, `account_inactive`, `missing_scope`, `ratelimited`, `two_factor_setup_required`, `not_allowed_token_type`, `not_in_channel`, `no_permission`, `restricted_action`, `file_deleting_disabled`, `delete_not_allowed` | `failed`, stop; no fallback | Each turns the request away before Slack attempts the change (`REFUSED_BEFORE_CHANGE` in `providers/slack/errors.py`) |
| any             | any other code, such as `internal_error`, `fatal_error`, `request_timeout`, or one Scorch does not know | `failed` and uncertain, stop; no fallback | Slack's method reference says of `internal_error` and `fatal_error` that part of the operation may have succeeded; `request_timeout` means Slack received the request incomplete, and an unknown code is no evidence of a safe refusal |
| any             | a non-200 status, a malformed body, no answer, or a redirect | `http_error`, `invalid_response`, `request_failed`, or `redirect_rejected`, uncertain; stop | Not evidence of a safe refusal; a redirect answers a request already sent |
| delete or edit  | an `ok: true` answer that does not name the message, or does not show only the marker | `invalid_delete_response` or `invalid_update_response`, uncertain; stop | The answer does not confirm the target ([verifying redaction responses](sdk-integration.md#verifying-redaction-responses)) |

Slack does not document deleting in archived channels, but `chat.delete` succeeds there for the author while `chat.update` returns `is_inactive` ([observed](behaviour.md)). Archived channels therefore stay in scope. The Slack adapter marks messages in a channel it knows is archived as not `editable`, so a redact-only plan leaves them out and counts them as `not_editable` instead of asking to authorize edits Slack is known to refuse; revalidation applies the same rule. A channel archived after discovery still gets a definitive `is_inactive` refusal per message.

## Redaction

Slack's redaction sends the exact marker text with explicit empty `blocks` and `attachments`, and the answer must confirm the exact channel, timestamp, and text; [verifying redaction responses](sdk-integration.md#verifying-redaction-responses) gives the rules. Redaction removes neither uploaded files nor edit history, exports, retention copies, or other people's copies.

## Files

- Slack flags a file whose shares it did not fully return with `has_more_shares` or `skipped_shares`. The adapter then reads `files.info`, and a file whose shares are still incomplete is not deletable in either mode. The re-read only adds evidence: shares the listing reported are kept even if `files.info` no longer shows them, the file stays undeletable if either read says so, and a re-read that disagrees on the file's ID, owner, or upload time is refused (`invalid_file`).
- Right before `files.delete`, the adapter reads `files.info` again. A file that is now shared somewhere the plan did not show, has an incomplete share list, or is no longer deletable is refused as `file_changed` (failed, nothing changed, the run continues); one already gone counts as `already_gone`; a re-read that disagrees on ID, owner, or upload time, or fails, stops the run. This narrows the window between preview and deletion without closing it.
- A file shares itself in a conversation with a message, which `shares` lists by timestamp with `share_user_id`, the sharer. The adapter names these share messages (`File.share_messages`) only when every conversation of the file has its entries with both; `files.list` sometimes leaves `shares` out, so a file shared both in and beyond the selected conversations without them is read again with `files.info`, counted in the listing's request budget.
- Taking a file out of one conversation (`file_share_remove`) reads `files.info` and the share message from `conversations.history` again, then edits the message with `chat.update`, sending its text and its rich-text `blocks` back and `file_ids` with its other files, so the message keeps its text and the file stays everywhere else ([observed](behaviour.md)). A message holding nothing but the file is deleted with `chat.delete`. A file now gone, a share no longer listed, or a message that no longer holds the file counts as `already_gone`; someone else's message is refused (`item_owner_mismatch`); a thread reply, which history does not hold, a message with other files but no text, and a message Slack lists as a share that does not hold the file among its own `files`, as a forwarded message may not, are refused as `share_not_removable` before any change. Listing applies the same rule first: for a file shared both in and beyond the selected conversations, it reads each of the user's share messages in them once (`file_shares.mark_removable`), so a share Scorch cannot take out is left out of the plan rather than refused when the run gets to it. A file passed on by posting its link is a listed share held in the posting message's own `files` ([observed](behaviour.md)); how Slack records a file forwarded with its Forward action is not verified, because that action's API is not public, so such a share is either edited like any other or refused.
- `resolve_exclusions` matches the exclusions against the same catalog resolution uses, so `--everywhere` protects exactly the conversations a run's exclusions subtract.
- Only modes `hosted` and `snippet`, uploads whose share lists were verified, are deletable. Every other mode is listed as not deletable: `tombstone` and `external` are not uploads, canvases (`quip`) and lists (`list`) are documents other people edit, and a mode not seen yet, or none, is not trusted.
- `files.list` pages must describe one listing: the total, page count, and page size may not change, and no page may exceed its size or carry the records past the total. Its total is only a bound: Slack counts files it no longer returns, for weeks after some deletions, and leaves their places on the pages empty ([observed](behaviour.md)), so every page up to the stated count is read and a short one is not an error. A file missing from the listing is only left out of the plan, never deleted. `files.delete` answers only `ok: true`, so the acknowledgement is the outcome.

**Limitation.** The provider declares this as `UNREPORTED_SHARES` in `slack/files.py`, a file limitation repeated at confirmation. Slack lists shares in private channels and direct messages only where the caller is a member. A share in a private conversation the user is not a member of, such as one they have left, is dropped without `has_more_shares` or `skipped_shares`, and no other field distinguishes such a file from a true orphan, while `files.delete` still removes the file there ([observed](behaviour.md)). The rule therefore protects only the conversations Slack reports. Because the gap cannot be detected, every file plan with eligible files carries a note, and the plan's Action row and confirmation prompt name private conversations the user is not a member of.

## Reactions

Slack has two discovery paths:

- `reactions.list` indexes everything the user reacted to and is tried first. Slack refuses it to browser-session tokens with `not_allowed_token_type` ([observed](behaviour.md)). It covers every channel at once and has no date filter, so its pages are read in full and reported as discovery progress; Slack does not say how many there are.
- The adapter then scans `conversations.history` and `conversations.replies` within the date limits, where each message carries its reactions and their users. History takes exact timestamps, so a scan reads from midnight after the day the `after` hint excludes to midnight starting the day the `before` hint excludes, never widened as search's dates are. A scan needs a date limit, reaches replies only through first messages inside the limits (stated on every scanned reaction plan as the `scan_reaches_threads_in_window` limitation, declared with `condition="scanned"`), and emits the `reaction_scan` note once per channel; `--scan` forces it. It reads everyone's messages in the window plus one `conversations.replies` listing per thread, and reports the messages read so far as discovery progress, a thread's first message counted once. The plan records `scanned`, and `history_limited` when a scan met hidden history.

Each reaction carries a `count` of the users who reacted, and Slack may list fewer users than that, notably in history rows. When a list is cut short and does not name the user, the adapter reads that message's reactions again with `reactions.get full=true` and uses that list; a re-read that names another message, is cut short itself, or is refused or malformed stops discovery, because a reaction the user may have cannot be ruled out. A reaction without a `count`, or with fewer than it lists, is malformed. `reactions.get` answers browser-session and Slack-app tokens alike ([observed](behaviour.md#reactions)).

`reactions.remove` answers only `ok: true`; `no_reaction` and `message_not_found` count as already gone, and every other error stops the run.

## Request trace

Slack's trace runs inside aiohttp's request, where a hook's exception becomes the request's own, so it goes through `trace_request` (`providers/events.py`), which builds a record only while an observer is installed, traces a value it cannot hold as unknown, and never raises ([debug trace](../../design/cleanup-execution.md#presentation-and-privacy)).
