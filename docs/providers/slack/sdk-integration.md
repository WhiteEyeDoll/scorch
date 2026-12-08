# SDK integration decisions

[Slack](README.md) · [Architecture](../../design/architecture.md) · [Execution safety](../../design/cleanup-execution.md)

This document records how the Slack adapter uses `slack-sdk`, where Scorch had to add its own safeguards, and why. Each section states a decision, then the reason.

## Use the official SDK directly

The adapter uses `slack-sdk`'s `AsyncWebClient` with its `aiohttp` transport, and calls named SDK methods such as `auth_test`, `users_info`, `conversations_list`, `conversations_info`, `search_messages`, `chat_delete`, and `chat_update`. `SlackProvider` receives the SDK client itself.

Scorch has no endpoint allowlist, HTTP-verb dispatcher, parallel resource client, or mirrored response models. Those would duplicate the SDK and hide which API is called. The adapter's own modules each own a domain responsibility instead: identity mapping, channel resolution, guarded discovery, page loops, response validation, and sanitized errors. `SlackProvider` (`slack/provider.py`) only composes them; message, file, and reaction changes live in `messages.py`, `files.py`, and `reactions.py`.

Every request goes through one boundary in `slack/boundary.py`: `ok_response` and `read` for reads, `change` for changes, and `exchange` for sign-in's single-use OAuth exchange. Each takes the awaitable of a named SDK method, translates any failure into a sanitized `ProviderError`, and returns only a definitive `ok` answer (`read` parses it into a payload model). Only the SDK request sits inside the boundary: a failure of Scorch's own code afterwards is a bug and propagates unchanged, instead of being reported as a Slack failure.

Each response is parsed where it is received into small `SlackPayload` models (`slack/payloads.py`). A model declares only the fields the adapter reads, ignores the rest because Slack adds fields without notice, and types them strictly, so `1` never passes for `true` nor `true` for `1`. A malformed payload is refused with the code of the first failing field's check and nothing of the input. Some listings carry rows the adapter never acts on, such as other people's messages in a history span; those rows are held as `Malformed` with their code, so only what every row needs is checked up front and a malformed row stops discovery only if it is used.

The SDK does not decide policy. Authorization and eligibility checks stay in the cleanup engine; metadata classification, completeness checks, exact response matching, and redaction verification stay in the adapter.

## Version-sensitive assumptions

These decisions were evaluated against `slack-sdk` 3.48.0 and `aiohttp` 3.14.5. The transport tests in `tests/providers/slack/transport/` check the behaviour they rely on against local servers, and CI runs them both at the versions in `uv.lock`, the source of truth for what is installed, and at the lowest versions `pyproject.toml` allows (`slack-sdk` 3.22.0, `aiohttp` 3.14.1); behaviour those tests do not reach was evaluated only at the versions above. A minimum moves up when the tests fail below it. When upgrading either, read the upstream changes and the installed public API, rerun the transport tests, and reassess:

- secretless OAuth exchange and rotation, and how authorization URLs are encoded;
- the default retry handlers and transport-level retries;
- redirect behaviour, and when trace hooks fire;
- session ownership, cookies, proxy selection, `.netrc`, and logging;
- whether explicit empty `blocks` and `attachments` still reach `chat.update` unchanged;
- `conversations_list`'s workspace, type, and archive parameters, its scope headers, cursor semantics, and type metadata.

Upstream references: [Web client](https://docs.slack.dev/tools/python-slack-sdk/web), [OAuth helpers](https://docs.slack.dev/tools/python-slack-sdk/oauth), [desktop PKCE](https://docs.slack.dev/authentication/using-pkce/).

## Session ownership and public hooks

`open_client` is an async context factory, not a wrapper or subclass. It creates the session and yields the raw SDK client; the factory closes it, and `SlackProvider` never closes a client it was given. Slack's registration turns failures while opening or closing the session, which can carry credentials, into a sanitized `request_failed`. Exceptions raised by the caller inside the context are not Slack failures: they propagate unchanged while the session still closes, and the CLI sanitizes its own output.

| Concern                 | Choice                                                                                       | Reason                                                                                     |
| ----------------------- | -------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------ |
| Timeouts                | Per HTTP attempt                                                                             | Bounds each request; Scorch does not claim a whole-run deadline                            |
| Cookies                 | A dummy cookie jar; only a configured `d` cookie is sent                                     | No `Set-Cookie` state is kept, and no other browser cookie is sent                         |
| Redirects               | Rejected by a public aiohttp trace hook before any follow-up request                         | Credentials and mutations never go to a redirected destination; a redirect answering a change leaves it uncertain |
| SDK logging             | An isolated, disabled logger                                                                 | SDK debug output can contain tokens, cookies, and bodies                                   |
| Environment credentials | `trust_env=False`                                                                            | Prevents implicit `.netrc` origin authentication, including on OAuth requests              |
| Proxy routing           | Request middleware takes the proxy that `environment_proxy` (`providers/transport.py`) picks: the scheme's, unless `NO_PROXY` exempts the host               | Keeps proxy support without `trust_env`; the SDK's own proxy selection would not do this   |
| Proxy authentication    | Only credentials written in the proxy URL                                                    | Keeps proxy and origin authentication separate                                             |
| Extension points        | The SDK retry handler, aiohttp middleware, and public trace hooks                            | No private request overrides and no second HTTP stack                                      |

Error codes and messages:

- The SDK can raise exceptions that contain credentials. Provider operations translate them into safe errors; code that uses the raw client must not print SDK exceptions or responses.
- A Slack error code is kept as long as it is a plain identifier (`safe_code`: lowercase letters, digits, and underscores); anything else becomes `unknown_error`. Keeping a code does not make a refusal safe to continue past or fall back after: only the classification in `slack/errors.py` (`MutationRules` per change) does that. An unclassified code stops the run, and on a change it is uncertain unless `REFUSED_BEFORE_CHANGE` names it.
- Scorch's own codes are `AdapterCode` in `slack/errors.py`: the codes every provider shares (`CommonCode` in `scorch/errors.py`) and Slack's own (`SlackOnlyCode`), each with one message in its `MESSAGES` table, built by one constructor, `adapter_error`; the same table describes the Slack codes a user is likely to see. A message never names a CLI command or option; the CLI adds that hint from the code.
- Transport failures are `request_failed`, described by kind (could not connect, connection lost, no answer within the timeout, certificate not verified) and class name. Descriptions only change wording: the code stays in the message.
- Every failure of a change without a definitive answer (`request_failed`, an unexpected HTTP status as `http_error`, `invalid_response`, or an answer that does not confirm the target) is marked uncertain and stops the run, because a lost answer can follow a change Slack already made.

A definitive `missing_scope` answer names the user scope to add, in one wording built by `scope_refusal` in `slack/errors.py`. Reads and changes alike raise it as a stopping `missing_scope` `ProviderError`, so the CLI can map the code to its sign-in hint and cleanup records it against an item whose change Slack refused. A read names its scope through the `Scope` it passes to the boundary; a change takes it from its `MutationRules`. Both are the same `Scope` record in `slack/scopes.py`, whose scopes are `UserScope` values: the one list of user scopes, which sign-in requests in its order. Every request's `Scope` is defined there too, except the per-type read scopes of channel listing and of looking one conversation up, which the catalog holds with the permission evidence it checks. Already-gone answers are judged before the scope.

## Bounded retries only

The SDK retry handler Scorch installs retries only HTTP 429 responses:

- at most three retries after the first request;
- only with a single integer `Retry-After` from 0 to 60 seconds;
- a missing, malformed, duplicated, or too-long `Retry-After` stops the run; duplicates are rejected before the SDK merges headers and could hide them;
- a 429 whose body is labelled JSON but does not parse is not retried, because the SDK raises before the handler sees it; it still stops the run as `ratelimited`, a refusal that changed nothing.

There is no guessed delay and no exponential backoff, and no connection-error retry handler is installed. Timeouts, 5xx responses, invalid replies, and changes with an uncertain outcome are never replayed. aiohttp itself may retry a read-only GET once on a stale connection; POST mutations and OAuth exchanges never qualify, and no mutation may be sent as a GET to change that.

Cleanup and the test-data script send requests one at a time without artificial pacing; a fixed sleep would not make anything safer. Rate-limit events surround each actual wait through the provider-neutral observer. They carry only the delay, and a wait never counts as progress.

## Public-client PKCE instead of the SDK's OAuth helpers

Scorch is a desktop public client: it signs in with a client ID, a PKCE verifier and challenge, and a registered localhost callback, and never ships a client secret.

In the evaluated SDK version, `oauth_v2_access` and `AsyncTokenRotator` require a client secret, and `AuthorizeUrlGenerator` neither adds PKCE parameters nor encodes every allowed callback path safely. Scorch therefore:

1. takes the base authorization URL and user scopes from `AuthorizeUrlGenerator`;
2. re-encodes the query when adding the redirect URI and the PKCE fields;
3. generates fresh state and verifier values and runs a bounded loopback callback listener, or, with `auth login --no-browser`, reads the redirect address the user pastes instead;
4. exchanges codes and refresh tokens with one explicit `api_call("oauth.v2.access", http_verb="POST", data=form)` on a client opened with `open_client(retries=False)` and no token or cookie;
5. validates the returned user, workspace, and token metadata before handing the credentials to the CLI, which verifies and saves them.

The loopback listener:

- It is created with `asyncio.start_server(..., start_serving=False)`, so Scorch owns the bound server before it starts accepting.
- It listens on the port on both `127.0.0.1` and `::1`: the redirect names `localhost`, which a browser may resolve to `::1` first, and holding that port too keeps another local program from taking the code there. Without IPv6 loopback it listens on `127.0.0.1` alone; a `::1` port someone else holds fails like a busy port.
- It reads a request header of up to 64 KiB, because a browser sends every cookie it holds for `localhost` along with the redirect; a larger or unreadable request is closed unanswered and cannot finish the sign-in.
- It accepts a valid redirect before answering it, so a browser that closes the connection early has still delivered it. If no valid redirect arrives within three minutes, the sign-in stops with `oauth_callback_timeout`; its meaning, `callback_not_received`, lets the CLI suggest pasting the address instead.
- Teardown stops accepting, closes open streams, and cancels and awaits handler tasks before `server.wait_closed()`, which would otherwise wait for those connections.
- The real browser launch runs in a worker thread (`asyncio.to_thread(webbrowser.open, ...)`) so a blocking `xdg-open` cannot stall the listener; test openers run inline.

Slack documents no callback listener and `slack_sdk` ships none, so the listener is Scorch's own. It checks the `Host` header, the path, and `state`, and controls every byte it sends. A listener on `aiohttp.web` was the rejected alternative: at the evaluated version, aiohttp answers requests its parser rejects with its own error page, which names its version and can echo the request, without any application hook, and its connection count is only approximate.

The pasted path (`PastedAuthorization`, behind `start_pasted`) opens no socket. Checking a paste is synchronous so the CLI prompts outside the event loop, where a single Ctrl-C cancels; only the exchange is awaited. The listener and the pasted address share one query check (`redirect_query`): exactly one of `code` or `error`, no duplicates, printable ASCII. A pasted address must also match the registered scheme, host, port, and path, and carry no fragment; an unusable paste, including one whose `state` is missing or cut off, is asked for again with a fixed hint and never echoed. A complete redirect with another attempt's `state` ends the attempt (`oauth_state_mismatch`) without contacting Slack, so a stale or foreign address cannot be retried into success. Slack's codes live ten minutes, so the attempt has a ten-minute deadline, checked on each paste and again before the exchange; a late paste is refused before any request. The code is exchanged once, exactly as on the listener path.

The flow lives in `slack/oauth.py`, the listener in `slack/oauth_callback.py`, and the exchanges, which parse Slack's token answers into payload models, in `slack/oauth_tokens.py`. Records holding the state, verifier, code, or tokens leave them out of their `repr`.

This is one narrow exception, not a licence for a generic RPC client. Codes and refresh tokens can be single-use, so neither exchange is retried; a lost response can use up the token and require signing in again.

The exchange goes through the boundary's `exchange`, which judges it apart from reads and changes. Those pass on any safe Slack code and call an HTTP 429 `ratelimited`; a sign-in has neither a change to judge nor a run to continue, so `exchange` names only the refusals `oauth.v2.access` documents (`OAUTH_REFUSALS`), each with its fix, and reports every other answer, a 429 included, as `oauth_request_failed`. Its boundary also covers opening and closing the exchange's own session. The session's own refusals (`slack/session.py`) pass through as they are, and a network or certificate failure is still `request_failed`, described by kind. If the SDK gains a supported secretless PKCE exchange and rotation, switch to it after checking its wire behaviour.

Browser-session sign-in is a separate, manual path: an `xoxc-` token needs its matching `xoxd-` `d` cookie. OAuth never reads browser storage or creates session cookies.

## Selector expansion

### Grammar and subtraction

The adapter owns Slack's selector grammar: literal names and IDs, set selectors, and case-sensitive whole-name patterns with `*`. Slack's names are lowercase, so a pattern with an uppercase ASCII letter is refused: it could never match, and as an exclusion it would protect nothing. Patterns match only named public and private channels, never IDs or generated direct-message names. The inclusion list and `exclude` are parsed separately before any request. Resolution unions the inclusion matches and subtracts exclusion matches by channel ID, so spelling and order cannot bring an excluded channel back. The result is unique concrete channels sorted by `(name, id)`; selectors never reach the plan or the mutation layer.

Unmatched inclusion sets and patterns fail, because ignoring them could hide a typo or an access problem. Sets and patterns in `exclude` may match nothing, because an exclusion can legitimately have no current match. Missing or ambiguous literals fail in either list. An empty inclusion list or an empty final scope fails instead of falling back to all channels. See the [user grammar](channels.md) and the [channel-selection regression tests](../../testing.md#channel-selection-regressions).

### Enumeration

Broad expansion uses `conversations_list`, not the joined-only `users_conversations`: the scope is every conversation this credential can see in the selected workspace, archived ones included. That is not a claim that the credential sees the whole workspace. Archived channels stay in scope because Slack deletes an author's messages there while refusing edits with `is_inactive` ([observed](behaviour.md)). Messages in a channel known to be archived are marked not editable, which a redact-only plan leaves out. `set:archived` selects archived channels. It is an ordinary set: in either list it is expanded from the full public and private channel listing with the same scope evidence as the others, and it fails closed (`archived_state_unknown`) when a listed channel lacks a boolean `is_archived`.

Every resolution, literal-only or broad, first verifies the account with `auth.test`. Every page request passes the requested `types`, `exclude_archived=False`, `limit=200`, the cursor, and that verified `team_id`, and every row and page must name that workspace when it names one. Enumeration follows cursors through short and empty pages, rejects repeated or malformed cursors and limitation flags, and fails if it cannot finish within its bound. Each page read is reported as discovery progress; Slack does not say how many there are.

A broad expansion never stops early, because later pages can add channels a set or pattern selects or excludes. A literal-only lookup stops after the page on which the last of its names, from both lists, was found: a workspace can hold far more channels than a lookup of a few names should read. A name is therefore ambiguous only among the pages read, and an excluded name protects the channel the lookup found. That rests on Slack keeping a name to one channel, which its documentation states only as the `name_taken` refusal of `conversations.create` and `conversations.rename` ([observed behaviour](behaviour.md#messages-and-channels)). A name that is not found, such as a misspelt one, still costs the whole listing.

### Scope evidence

The categories used in both lists decide what is enumerated and which read scopes are needed. Each page must carry one usable `x-oauth-scopes` header proving the relevant `channels:read`, `groups:read`, `im:read`, or `mpim:read` grant, or the legacy grant described below. A scope field in the body, an accepted-scopes header on its own, or an empty category is not proof. `set:all` needs all four scopes even when `set:group_direct_messages` is excluded. Missing proof fails, so a category Slack filtered by permission is never presented as empty. Literal-only lookups need no such proof: they list only to find the names they give and check only those rows, so a credential without any proof still resolves names and IDs.

Browser sessions hold no granular grants: their `x-oauth-scopes` is the legacy `identify,read,post,client,apps`. The legacy `read` grant proves all four categories when the same page's `x-accepted-oauth-scopes` header also lists `read`, Slack's own statement that `conversations.list` accepts it. No other legacy grant is translated, and full category access is never inferred from a successful response alone. Slack documents [scope-filtered results](https://docs.slack.dev/apis/web-api/using-the-conversations-api/#permission-scopes) and [legacy scopes](https://docs.slack.dev/legacy/legacy-authentication/legacy-oauth-scopes/), but not that `read` lists every category. With a browser session, the live test `integration/slack/test_selectors.py::test_patterns_and_sets_select_exactly_the_matching_channels` finds a private channel through a pattern; that the listing matches a Slack-app token's of the same person rests on [observation](behaviour.md#messages-and-channels).

The assumption is safe to be wrong about. If Slack filtered a category for the legacy grant, the catalog would miss channels, and a run could only cover fewer of them: a channel named by ID is described with `conversations.info` and added to the same catalog the listing fills, and both lists are matched against that whole catalog, so a channel the listing missed can be neither selected by a set nor slip past an exclusion (`P/test_channel_selection.py::test_a_listing_that_omits_a_channel_never_lets_it_past_an_exclusion`). A name the listing missed stops with `channel_not_found`. If Slack stopped listing `read` as accepted, sets and patterns would stop with `missing_scope` again.

A definitive `conversations.list` refusal names every required read scope, and a usable header that lacks a required grant names the missing ones; both stop with `missing_scope` and say that exclusions add requirements. A missing or unusable header stops with `channel_scopes_unverified`. No message shows the raw header or Slack's `needed` and `provided` values. Every message comes from Scorch's own table and scope names, so none can carry a credential.

### Classification and search targets

Conversation types come from validated metadata, never from the `C` or `G` prefix of an ID. A named channel needs explicit boolean type flags, also when it is named literally. A one-to-one direct message may use Slack's sparse metadata with `is_im=True` and a verified peer ID. Conflicting or malformed flags fail. Group direct-message names are validated as metadata, never used in searches.

Labels for the plan's table come after discovery, in table mode only, and only for the channels the table lists, through the optional `ChannelLabeler` capability: one `users.info` per person, at most 100 for one plan, direct messages first because each costs one lookup and earns one label, and one `conversations.members` per group direct message read while lookups are left. A group direct message is labelled only when all its other members can be named within the lookups left. JSON runs read no names. A label is display only: it is never matched, saved, or written to JSON. A refusal about one person or conversation (`user_not_found`, `user_not_visible`, `channel_not_found`) or a malformed answer leaves that label out; any other refusal, such as a missing scope, revoked credentials, or rate limits that ran out, would refuse every lookup alike, so it ends the labelling after one request and keeps the labels found so far. `user_not_found` and `channel_not_found` are [observed](behaviour.md) for an unknown user and conversation; `user_not_visible` and the codes that end the labelling are taken from Slack's method documentation. Search targets are always IDs: `in:<#ID>` for channels and `in:<@peer>` for one-to-one direct messages, both [observed](behaviour.md) to work. For several channels, discovery first searches without `in:` and keeps only the hits whose channel ID is selected. Slack documents `in:` as a filter on the same search, but that the two find the same hits is not verified live (a channel excluded in the person's search preferences is [observed](behaviour.md#search-and-history) to stay in the search without `in:`); it is safe to be wrong about, because a hit the search misses only leaves that message alone, and every hit is still confirmed by reading the channel. Slack allows few searches a minute, so this saves most of the requests for a wide set. When its first page shows more pages than there are channels, or more results than search returns (`search_result_limit`), discovery searches each channel instead, at the cost of that one page. File listing uses one `files.list` of the user's files the same way, keeping files shared in a selected channel; its budget counts the listing's pages and the `files.info` re-reads that complete omitted shares together, because both are requests, and the re-reads are never skipped, since an omitted share may be a selected channel. Past the budget, the files are listed per channel, at the cost of at most as many requests as there are channels. With `--orphaned also` the one listing is always used, because orphans need it anyway, and serves both parts. Names never enter a query, because channel names may use any script and `search.messages` does not accept the ASCII `name_normalized` as a target. A supplied `context_team_id` must match the verified workspace; Slack Connect host or shared-team metadata is not a substitute. Invalid rows and conflicting duplicate metadata stop resolution even when an exclusion would remove them.

### Identity binding

The first resolution binds `SlackProvider` to the user and workspace IDs `auth.test` verifies. Every later resolution or pin lookup verifies the account again and is refused (`channel_identity_mismatch`) before any listing if it changed, and discovery compares the engine's identity with the bound one before any search or history request. This keeps resolution and discovery in one identity when an embedding application supplies a client whose token can change. A change is refused (`item_owner_mismatch`) before any request when its message, file, or reaction belongs to another user than the bound account; a provider that no read or identity request has bound learns the account with one `auth.test` first. The engine's identity check before the first change stays authoritative: this one keeps a direct library call, or an engine regression, from deleting someone else's item, which a token with admin rights could. Names and profile labels are never binding values.

### Group direct messages

Group direct messages are searched, verified, and changed like channels. Search scopes them by ID (`in:<#ID>`), and the search across every selected channel returns their hits with their ID, both [observed](behaviour.md) and checked by the live test `integration/slack/test_group_dms.py`; history, `chat.update`, and `chat.delete` work on the user's own messages there. Their generated `mpdm-…` names stay metadata: a search never uses them. The plan's table labels a group direct message with its other members' names, as above; JSON names it by its ID only.

## Pagination and metadata are Scorch's responsibility

The SDK moves the bytes; it cannot prove a search complete. Scorch detects repeated cursors, inconsistent totals and pages, truncation, and Slack's search cap.

- **History limits.** An explicit `is_limited=True` in history or thread metadata, as on free workspaces past the message cap, is reported on the plan as `history_limited` instead of stopping discovery, because each visible candidate is still verified individually. A candidate missing from both reads under that limit stays unverifiable and stops discovery. A non-boolean limitation flag is invalid metadata.
- **Search pagination.** The optional `messages.pagination` fields must have the right types, respect the search limits, and agree with `messages.paging` and the actual results. `per_page` is the page capacity (1–100), not the number of matches; it must equal `paging.count` when that is present and is used to check page counts and sizes otherwise. `first` and `last` must match the actual range of a nonempty page, including a partial last page; an empty page needs no particular pair.
- **Search after deletions.** `search.messages` keeps counting deleted messages in `total` for roughly 25–30 seconds while leaving them out of `matches`, and `pagination.total_count` can differ between pages ([observed](behaviour.md)). The adapter therefore treats `incomplete_listing`, `invalid_pagination`, and `listing_changed` from a search as possibly transient: it restarts the whole search from page 1 after waits of 10, 10, and 20 seconds, emits a `search_retry` note before each wait, and never merges pages from different attempts. Searching only reads, so a restart cannot replay a change. After the last attempt the code is raised as it was found; its message says search can take a minute to settle. The waits go through the provider's `wait` argument, so tests pass one that returns at once.
- **Date hints.** Slack's search dates are approximate, so the adapter widens an upper `before` date by one day and a lower `after` date by two, covering the excluded calendar day and time-zone offsets; file listing and the reaction scan do the same. A lower hint that would fall before the first supported date is left out. The engine applies the exact UTC limits to verified timestamps during discovery and again before any change. Widening can still hit Slack's search cap, which remains a failure.
- **Cursor listings.** `conversations.list`, `conversations.members`, `reactions.list`, and every history and replies read share one page loop (`cursor_pages` in `slack/pages.py`), over pages parsed as `CursorPage`. It checks and records each page's next cursor before the caller sees the page, so a malformed or repeated cursor fails even if the caller stops there, and it stops with `pagination_limit` after 1000 pages. History and replies reads, for candidate verification and for the reaction scan, go through `history_pages` in `slack/history.py`, which also checks the limited-history flag and the message list and names the missing scopes. Candidate verification stops as soon as every candidate is found, or when its per-read page budget runs out while another page follows.
- **Numbered listings.** `search.messages` and `files.list` share the other page loop, `numbered_pages` in `slack/pages.py`. Every page must describe one listing: its number, `total`, page count, and page size agree (`listing_changed` when they change between pages), no page exceeds its capacity (`invalid_pagination`), and, where the total is exact, the records received equal it when the last page arrives (`incomplete_listing`). Search's total is exact; `files.list`'s only bounds the listing, which is read to its last page ([observed](behaviour.md)). It stops with `pagination_limit` after 100 pages. Search adds its own checks on top: the secondary `pagination` block, exact page sizes and positions, and Slack's result cap.

Checking that a delete or update response names the exact target serves the same purpose: an SDK-level `ok` cannot resolve an uncertain outcome.

## Verifying redaction responses

`chat_update` sends the exact marker text with explicit empty `blocks` and `attachments`. Slack stores user-authored messages as [rich-text blocks](https://docs.slack.dev/reference/block-kit/blocks/rich-text-block/), so formatting in the response is not by itself evidence that original content remains. The adapter accepts either empty blocks or exactly one `rich_text` block with one `rich_text_section` holding one text element equal to the current `REDACTION_TEXT`; an optional `block_id` must be a printable string of 1–255 characters. Unknown keys or structures, extra elements, other text, and remaining attachments are unverified and stop the run.

The check applies to top-level and nested message fields alike. It does not relax the exact channel, timestamp, and text confirmation, the optional author and type checks, or the cancellation and no-replay rules. Transport tests cover empty-array serialization, marker-only formatting, already-redacted messages, and stops that keep confirmed counts without attempting the rest.

## Testing

Unit tests mock named SDK methods with real SDK response objects, including scope headers and strict conversation metadata; the builders live in `tests/support/slack.py`. Change behaviour shared by messages, files, and reactions is one table-driven module (`test_changes.py`). Sign-in tests run the real loopback listener with a fake browser and a fake token exchange. Waits are injected (`SlackProvider(wait=...)`, `open_client(wait=...)`) instead of replacing module globals. Transport tests run the real SDK against local HTTP servers: enumeration parameters through short and empty pages, per-page scope evidence, identity changes between resolution and discovery, encoding, cookies and authentication, redirects, proxy routing, retry limits, cancellation, and session closure. Neither needs Slack credentials.

[A new provider](../../design/adding-a-provider.md) evaluates its platform's SDK the same way: async behaviour, authentication, pagination, retries, and ownership first. A missing or unsuitable SDK capability needs a documented, bounded decision, not a universal client framework.
