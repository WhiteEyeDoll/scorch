# Zulip provider design

[Zulip](README.md) · [Observed behaviour](behaviour.md) · [SDK integration](sdk-integration.md) · [Local server](local-server.md) · [Adding a provider](../../design/adding-a-provider.md) · [Architecture](../../design/architecture.md) · [Cleanup execution](../../design/cleanup-execution.md)

This note is the Zulip provider's design, as [adding a provider](../../design/adding-a-provider.md#how-one-is-added) asks: the SDK, authentication, identity, the supported scope, the endpoint behaviour classification relies on, and what stays unsupported. It is written against Zulip Server 13.3 and the observations in [observed behaviour](behaviour.md); the [SDK decisions](sdk-integration.md) cover the transport.

## Scope

It covers what Slack's provider does, with the same changes: `message_delete`, `message_redact`, `file_delete`, `file_share_remove`, and `reaction_delete`, with message, file, and reaction discovery, literal resolution for pins, exclusions resolved on their own, and labels for direct messages. It also lists and deletes the user's scheduled messages (`scheduled_message_delete`).

It supports Zulip Server 13.0 and later (feature level 517): the release it was tested against, the local server's 13.3 having the same feature level. `realm_uuid`, its workspace ID, arrived with 12.0. An older server is refused at the first account check, before anything is resolved or listed, as `server_too_old`.

Unsupported: selecting topics inside a channel, changing drafts, a browser sign-in (see [open questions](sdk-integration.md#open-questions)), and messages the user can no longer see, such as in private channels they left.

## Sign-in and credentials

Zulip's one sign-in method, `api-key`, takes the credentials as options, `--site`, `--email`, and `--ca-file`, with the API key on standard input (`--secrets-stdin`), and asks at prompts for any not given:

| Field | Secret | Holds |
| --- | --- | --- |
| `site` | No | The organisation's address, such as `https://chat.example.com`; `https` only |
| `email` | No | The account's login email |
| `api_key` | Yes | The account's API key, from Zulip's *Personal settings › Account & privacy* |
| `ca_file` | No, optional | A CA certificate file for a server whose certificate the system does not trust, such as a self-hosted one; it is then the only trust for the server |

The factory checks them without a request or a file read: an `https` address with no path beyond the organisation's, an email with an `@`, an API key without spaces, and a full path for `ca_file`. A `ca_file` that does not exist is refused when the provider's context opens, before any request (`request_failed`). A bot's API key acts as the bot, which can neither find nor change the user's messages, and is refused once identity shows a bot.

## Identity

`get_identity` reads `GET /users/me` and `POST /register`: the user ID, the organisation's `realm_uuid` as the workspace ID, and the user's own login email (its name without one) and the organisation's name as display labels. `register` is the only answer that names `realm_uuid`, and it opens an event queue even without event types; the provider deletes the queue at once (`DELETE /events`), and one it could not delete expires on its own ([observed](behaviour.md#identity-and-settings)). Every account check, before a resolution, a listing, or the first change, reads `GET /users/me` again and compares the user, while the organisation is read with the first and kept for the provider's life: it is the one the client's site serves, which the client never changes, and each `register` costs a request and a queue to delete. A run therefore registers once instead of at every check. The same `register` answer gives the feature level, checked against the minimum, the settings that decide whether a message can be deleted or edited, and whether the server keeps the user's drafts (`user_settings.enable_drafts_synchronization`), which upload listings need. With the user groups it also says whether the organisation lets the account delete anyone's messages (`realm_can_delete_any_message_group`), which the identity reports as `may_delete_others`; when the organisation does not, a channel's own setting can still allow that in one channel, so the identity says it cannot tell (`None`) rather than no. The provider binds to the account and organisation of its first identity or resolution and refuses any other before reading, as Slack's does; a change checks its target's owner against that account without asking again. Every ID an answer names must be a positive 64-bit integer, or the answer is invalid (`invalid_response`).

## Channel syntax

The syntax follows Slack's where the platforms agree, so a saved selection reads the same for either provider.

| Form | Selects |
| --- | --- |
| `general`, `#general` | One channel by its current name. The leading `#` is optional |
| `id:42` | One channel by its ID, which a name could otherwise look like |
| `dm:10`, `dm:10,12` | One direct message, or one group direct message, by the other participants' user IDs, which each user's Zulip profile shows. Not by email: Zulip shows other members only a placeholder address by default ([observed](behaviour.md#messages-and-channels)) |
| `project-*`, `*` | Channels whose whole name matches; `*` stands for any characters, and every other character, `?` and brackets included, for itself, since Zulip's channel names may hold them |
| `set:public_channels` | Every public channel the user can see, including archived ones and ones they have not joined |
| `set:private_channels` | Every private channel the user is subscribed to |
| `set:direct_messages`, `set:group_direct_messages` | The user's one-to-one and group direct messages |
| `set:all` | All four sets above |
| `set:archived` | Archived channels |

A reference that starts with `id:` or `dm:` is always one of those forms, so a channel whose name starts that way is named by its ID. Each conversation's ID in a plan is the reference that selects it, so that a pin, which sends the ID back, selects the same conversation: a channel's is `id:` and its Zulip ID, as in `id:42`, since a bare number could be a channel's name; a direct message's is `dm:` and its participants' sorted user IDs, including the user's own, so that the same conversation always has the same ID. The final scope is sorted by name without regard to case, then by ID. Channels are listed with one `GET /streams` request, archived channels included (`exclude_archived=false`); private channels the user is not in are not among them. The listing comes in one answer, so its completeness rests on that answer. Direct messages have no listing: `set:direct_messages` and `set:group_direct_messages` are read from the user's direct message history (`is:dm`), page by page to its end. A `dm:` reference selects the conversation with the users it names when `GET /users` lists them all, even one never written in; one naming a user the listing leaves out, such as one of Zulip's system bots, selects only a conversation with exactly those participants in that history, so a resolved direct message's ID selects it again. Zulip keeps channel names unique regardless of case ([observed](behaviour.md#messages-and-channels)); a name that matches two channels still fails as ambiguous rather than guess. Direct messages with Zulip's system bots, which `GET /users` does not list ([observed](behaviour.md#messages-and-channels)), get no label. The labels come from one `GET /users` listing, for the direct messages the latest resolution returned, from the participants it recorded, as Slack's are, and none before an account is bound; when the server refuses the listing, no direct message is labelled and the run goes on, as labels are display only.

## Message discovery

For each channel, one `GET /messages` narrow by `sender` and the channel (`channel` or `dm`), read from the oldest message, or from the time bounds' start through `anchor=date`, to `found_newest`, or to the first page that reaches the bounds' end, each later page anchored on the previous last ID without `anchor_date`. Both limits rely on IDs rising with send times ([observed](behaviour.md#messages-and-channels)). The narrow is a database query, not the full-text index, so the listing is itself the authoritative read: no search proposes candidates here. A page that does not advance or a missing flag stops discovery, and so does a row from another sender or conversation (`invalid_message`). `history_limited`, which the server sets where it hides older history from the user, is noted on the plan instead, once per conversation, as Slack's hidden history is: the user can neither see nor change what is hidden, and the rest is listed in full. Reaction scans and the listing of direct messages read their narrows the same way.

The settings come with the account the listing verifies, from the organisation the provider read once: the organisation's groups and time limits, and its user groups, whose subgroups decide membership. Each message is `deletable` unless its channel is archived, where Zulip refuses every change of a message or a reaction to everyone, the owner included ([observed](behaviour.md#messages-and-channels)); the user is in the organisation's or the channel's group allowed to delete anyone's messages, which lifts the time limit; or else in either's group allowed to delete their own, and the message is within the delete limit. `editable` needs editing allowed, the edit limit, and a channel that is not archived; it does not depend on deletion, so a redaction reaches a message past the deletion limit while the edit limit allows it. A message that is not editable carries its own reason (`archived_channel`, `editing_not_permitted`, or `edit_time_limit` naming the limit), which a redact-only plan counts instead of the deletion's. A message that is not deletable carries its reason (`archived_channel`, `deletion_not_permitted`, or `delete_time_limit` naming the limit), which the plan counts and its Notes row shows: on an organisation with Zulip's defaults, "15 older than the organization's 10-minute limit for deleting your own messages". Each conversation read is reported as discovery progress.

## Changes

Each change is one request, run in a worker thread after the reads the table's first rows and the paragraph below it describe, then classified by the change's rules (`MUTATIONS` in `errors.py`):

| Operation | Answer | Outcome |
| --- | --- | --- |
| delete, edit, reaction remove | Read by ID right before: the message is not returned, gone or hidden from the user | Refused (`item_unverifiable`): failed, the run continues, no fallback, no change sent |
| delete, edit, reaction remove | Read by ID right before: the message is in another conversation than the plan's | Refused (`message_moved`): failed, the run continues, no fallback, no change sent |
| delete, edit | `success` | Deleted, or redacted |
| delete, edit | `BAD_REQUEST`, and the read-back returns it, or fails | Refused (`change_refused`): failed, the run continues, and the selected fallback is allowed |
| delete, edit, reaction remove | `BAD_REQUEST`, and a read-back by ID does not return the message, which may be gone or hidden from the user | Refused (`item_unverifiable`): failed, the run continues, no fallback |
| edit | `EXPECTATION_MISMATCH` (the content changed since discovery) | Refused (`message_changed`): failed, the run continues, no fallback |
| reaction remove | `success` | Deleted |
| reaction remove | `REACTION_DOES_NOT_EXIST` | `already_gone` |
| reaction remove | `BAD_REQUEST`, and the read-back returns the message, or fails | Refused (`change_refused`): failed, the run continues |
| file delete | `success` | Deleted |
| file delete | `BAD_REQUEST`, and a fresh listing does not have the upload | `already_gone` |
| any | `RATE_LIMIT_HIT` | Waited out at most three times, each wait followed by the reads the change began with, which may refuse it, before it is sent again; then `ratelimited`, stop |
| any | `UNAUTHORIZED`, `INVALID_API_KEY`, `USER_DEACTIVATED`, `REALM_DEACTIVATED` | Failed, stop |
| any | another code, no answer, an answer that is not JSON, or a redirect | Uncertain, stop |

A message change and a reaction removal name only the message's ID, which Zulip keeps when someone moves the message to another channel, and Zulip then changes it there ([observed](behaviour.md#changes)): a change sent unread could reach a channel the plan left out or excluded. So each first reads the message by ID, a fallback's second change too, and refuses one no longer in the conversation the plan found it in (`message_moved`), even one moved into another selected channel. A change that waited out a rate limit reads the message again before it is sent again, so a move during the wait is seen; a move in the moment between a read and the change is not. A read by ID leaves out a message that is gone and one hidden from the user, as in a private channel they left, alike ([observed](behaviour.md#messages-and-channels)), so a message that read, or a read-back, does not return is never counted as already gone: the change is refused as `item_unverifiable`. A read-back follows only a refusal, which changed nothing, so one that fails counts the change as refused rather than uncertain, as does one whose rate-limit wait a caller's observer failed to report: the change was sent, so the observer's failure is dropped rather than counting the item as not attempted. Before any change is sent, a message, upload, or reaction with an ID no listing could have given is refused (`invalid_message_id`, `invalid_channel_id`, `invalid_file_id`, or `invalid_emoji_id`), one the plan did not mark deletable, or editable for a redaction, as `message_not_changeable`, `file_not_deletable`, or `reaction_not_removable`, and one another user wrote as `item_owner_mismatch`.

## Scheduled messages

`GET /scheduled_messages` lists every one of the user's scheduled messages, and nobody else's, in one answer ([observed](behaviour.md#changes)). Each is a `Message` with `scheduled` set, in the conversation it is to be sent to, a channel or the direct message of its recipients and the user, with its send time as `created_at`; one to be sent outside the selected conversations or the time bounds is left out, and a row Scorch cannot place, or an ID listed twice, stops discovery. Zulip lets the user change where and when one is sent, so a deletion first lists them again: one now to be sent to another conversation is refused (`message_moved`), and one now to be sent at another time as `message_changed`. The listing cannot tell a message that was sent from one deleted, and a sent one is a message the plan never showed, so one no longer listed is refused as `item_unverifiable`, never counted as already gone. `DELETE /scheduled_messages/{id}` answers `BAD_REQUEST` for one that is gone as for any refusal, so a refusal lists them once more, as a message's is read back, and one no longer listed is refused the same way. A deletion that waited out a rate limit lists them again, with the same checks, before it is sent again. The message changes refuse a scheduled message before any request, and a scheduled message's deletion has no fallback.

## Redaction

`PATCH /messages/{id}` with the marker and `prev_content_sha256` of the content discovery read, so a message edited since the plan is refused instead of overwritten. The server's `success` is the confirmation: with the hash, it says exactly which content the marker replaced, and reading the message back after a change could wait out a rate limit, which observers must never hear of after a request that changed something. Zulip keeps the original in the edit history, which other members can read by default, so redaction is not erasure; a limitation says so on every message plan.

## Files

`GET /attachments` lists the user's uploads in one answer, each with every message that references it and when it was made; an upload made outside the time bounds is left out before its messages are read. The provider reads those messages back by ID, a hundred at a time, to learn their conversations:

- An upload with no references the user can see is orphaned, including one linked only where the user cannot see, which is counted as hidden shares, but not one linked from the user's scheduled messages or synced drafts.
- The listing does not name scheduled messages or drafts ([observed](behaviour.md#changes)), so every listing also reads the user's scheduled messages and, when `enable_drafts_synchronization` is on, their drafts (`POST /register` returns the setting; with it off, `GET /drafts` is refused), and counts those whose content holds the upload's address, `/user_uploads/{path_id}`, as unsent shares (`File.unsent_shares`): Scorch cannot take an upload out of them, so they keep it from being orphaned and share it beyond any selected conversations. Each names the conversation it is to be sent to, but a draft without a recipient ([observed](behaviour.md#changes)), and the upload lists those conversations (`File.unsent_channel_ids`), so one to be sent to an excluded conversation keeps `--whole-files` from deleting the upload. Other people's, and drafts kept only on a device, cannot be read.
- An upload whose referencing messages are all readable is shared in their conversations.
- A reference the user cannot read, such as another user's message in a private channel, has no channel the plan can name. Zulip lets the owner delete the upload all the same ([observed](behaviour.md#changes)), so the provider counts such references as the upload's hidden shares; the upload stays deletable, and the plan warns about them.

The read-back also names each linking message and its sender (`File.share_messages`), so a plan can take an upload out of the selected conversations when it is also shared beyond them. For such an upload, the listing marks each of the user's messages in the selected conversations with whether Zulip would let Scorch take the upload out with it (`ShareMessage.removable`), from the content it read and the organisation's settings: an edit, which an archived channel, editing turned off, or the edit limit refuses, or, for a message holding nothing but the link, a deletion, which the deletion rules decide and which needs another sent message to link the upload, since deleting its last link would delete it; an address in a form Scorch does not edit out cannot be taken out either. A share it cannot take out is kept there and counted, never planned. Taking it out of one conversation lists the uploads again, which reads the user's message there again too, then edits every link to the upload out of it, keeping the rest of its text, with the hash of the content just read as `prev_content_sha256`; the address in code, which links nothing, is replaced with `<upload removed>`. Code is what Zulip's Markdown shows as code: a fenced block other than `quote`, `quoted`, and `spoiler`, whose content is Markdown, which ends only at a line equal to the fence that opened it; lines indented by four spaces or a tab that begin a block, after a blank line, a heading, or a rule, rather than continue a paragraph or a list item, also inside a quote and a list item, read after the quote's `>` and the item's indentation; and an inline code span, which does not reach past a blank line. A message that holds nothing but the link is deleted, but only while another message, seen or not, still links the upload: deleting its last link would delete it, so otherwise the change is refused as `file_changed` before any change is sent. The answers are judged as a message change's are, without a fallback, except that the read after a refusal lists the upload again. An upload gone, or no longer linked by that message in that conversation, counts as already gone; a message the upload's listing still names but the read leaves out, gone or hidden from the user alike, is refused as `item_unverifiable`; someone else's message is refused (`item_owner_mismatch`); an address left in another form refuses the change as `share_not_removable` before any change is sent: one without its scheme, which Zulip does not link; one joined to what comes before it, such as after a comma or inside another address, which is part of another link; and one in a link's text, which links another address. A removal that waited out a rate limit lists the upload and reads the message again before it is sent again, and refuses a message whose content changed in the meantime as `message_changed`, since a deletion sends no hash the server could check. Zulip keeps an upload open to every member once it was linked in a public channel ([observed](behaviour.md#changes)), so a limitation on plans that take uploads out says the link goes, not that access. `--whole-files` resolves the exclusions as resolution subtracts them.

Right before deleting, the provider judges the upload again: one no longer listed is already gone; one with a share the plan did not show, more references it cannot read, or more unsent shares, than the plan counted, an unsent share to be sent to a conversation the plan did not show, or no longer deletable is refused as `file_changed` (`File.changed_since`); one whose upload time changed stops the run. A deletion that waited out a rate limit judges the upload again, from a fresh listing, before it is sent again. `GET /attachments` names every upload in one answer as large as the user's uploads, so one listing, with the scheduled messages and drafts read beside it, serves the deletions of the next 10 seconds, its age counted from before its request, while the upload's linking messages are read again by ID right before each deletion: a message moved since is placed in its new channel, and one the user can no longer see counts as a hidden share. A link posted within those 10 seconds, after the listing, is therefore not seen. Zulip's attachment events cannot replace the listing: a link another member posts is reported only to them, and a moved, edited, or deleted message to no one ([observed](behaviour.md#changes)). Taking an upload out of a message, and the listing that follows a refused deletion, list the uploads afresh. `DELETE /attachments/{id}` deletes an upload whatever channels link it, archived ones included ([observed](behaviour.md#messages-and-channels)), and answers `BAD_REQUEST` for an upload that is gone and for one the user may not delete, so a refusal is followed by one more listing, as a message's is by a read-back. Deleting the last message that references an upload deletes the upload too ([observed](behaviour.md#changes)), so a message cleanup can remove uploads; a limitation on message plans that may delete a message linking one says so.

## Reactions

Zulip has no index of the user's reactions. Discovery always scans, with or without `--scan`: for each conversation, a `has:reaction` narrow within the time bounds, keeping the reactions whose `user_id` is the user's, and sending the `reaction_scan` note; progress counts the conversations. The narrow returns only messages that have reactions, so a scan needs no date limit, and it reads every topic of a channel, so no reply is missed. A row of another conversation, or a reaction of the user's own with an emoji type Scorch does not know, stops discovery; another user's reaction is skipped unread. A reaction is identified by its emoji code and type, because one user can hold two reactions of the same name on one message ([observed](behaviour.md#changes)); removal sends the name, code, and type. Zulip refuses to remove a reaction in an archived channel, so such a reaction is listed as not deletable, with the messages' reason `archived_channel`, and the plan counts it as not eligible. Removal reads the message by ID first, as a message change does, and refuses a reaction on a message moved to another conversation (`message_moved`) or one the read leaves out (`item_unverifiable`). `REACTION_DOES_NOT_EXIST` counts as already gone, and `BAD_REQUEST` is followed by the message read-back changes use: present, the removal was refused; left out, the message may be gone or hidden from the user, so the removal is refused as `item_unverifiable`.

## Limitations

| Code | Subjects | Stated on | States |
| --- | --- | --- | --- |
| `left_channels_unseen` | messages, reactions | every plan | Messages in private channels you left cannot be found |
| `deleted_messages_restorable` | messages | plans that may delete a message (`deletes`) | Server admins can restore deleted messages for 30 days |
| `edit_history_kept` | messages | plans that may redact a message (`redacts`) | Edit history keeps redacted text, visible to members |
| `uploads_follow_messages` | messages | plans that may delete a message that links an upload (`deletes_marked`) | Deleting a message also deletes uploads only it links |
| `scheduled_and_draft_links_unseen` | files | every plan, and the confirmation | Links in other people's scheduled messages and drafts, and in your drafts Zulip does not keep, are not reported: an upload only they link counts as orphaned, and deleting an upload breaks their links |
| `public_uploads_stay_open` | files | plans that take uploads out (`taken_out`), and the confirmation | An upload once linked in a public channel stays open to every member; taking it out removes only the link |

`left_channels_unseen` is on every plan: naming a private channel you left is refused at resolution, but a set or pattern misses it without a sign, and a plan does not record how its channels were matched. Message discovery marks each message whose content holds an upload's address, `/user_uploads/`, with `uploads_follow_messages` (`Message.marks`): which link is an upload's last is not known from one message, so every message that links one is marked.

## Shared contracts it relies on

- **Reaction identity.** `Reaction.emoji_id` identifies the emoji, because one user can hold two same-named reactions on one message; Zulip's provider sets it to the reaction type and emoji code.
- **Why an item is not eligible.** A not-deletable message, file, or reaction carries an `Ineligibility`, and the plan counts them by reason; Zulip's names the time limits and archived channels. A reaction is deletable unless its provider marks it, as Zulip's marks one in an archived channel.
- **Messages as an optional read.** `list_messages` is the `MessageLister` read protocol, like files' and reactions'.
- **Shared behaviour tests.** `tests/providers/test_provider_rules.py` holds every built-in provider to one write per change, an answer it cannot read leaving the change uncertain, observers notified only before a request is sent again, and a file whose shares it cannot all place deletable only when it counts the others as hidden shares; Zulip's profile supplies its harness.
- **Not shown gone.** `item_unverifiable`, a code every provider shares, refuses an item a read no longer returns without the service's word that it is gone, as Zulip's reads by ID cannot tell a message gone from one hidden from the user, nor its list of scheduled messages one deleted from one sent; it is never counted as already gone.
- **Proxy selection.** `environment_proxy` in `providers/transport.py` picks the environment proxy for an address and honours `NO_PROXY`.

## Modules

After Slack's division of responsibilities:

| Module | Responsibility |
| --- | --- |
| `provider.py` | Composes the rest into `ZulipProvider`, and binds it to one account |
| `session.py`, `boundary.py`, `registration.py` | The configured SDK client and its safeguards; the one request boundary, threads, rate-limit waits, answers parsed into payload models, and what a change's answer means by its rules; the factory and registration |
| `payloads.py`, `validation.py`, `errors.py` | Answer models, with the bounds of the times, sizes, and emoji names they hold; the shapes of Zulip's IDs, in answers and as Scorch writes them; codes, messages, and the refusal table (`MUTATIONS`), how each change's answers are judged |
| `identity.py`, `settings.py`, `groups.py` | The account, the organisation, the minimum version; who may delete and edit what, and until when, and what an archived channel refuses everyone; the user groups a user is in |
| `selectors.py`, `selector_help.py`, `catalog.py`, `channel_resolution.py` | Channel syntax and its help, channel and direct message listing, subtraction by ID |
| `people.py` | Users' names, and the labels of direct messages made from them |
| `history.py` | Reading a narrow within the time bounds, and messages by ID, a hundred to a request |
| `message_discovery.py`, `messages.py` | Finding the user's messages, each with whether it may be deleted and edited; deleting and redacting them |
| `files.py`, `file_shares.py`, `links.py`, `reactions.py` | Listing and deleting uploads; whether an upload can be taken out of a conversation, and taking it out; where a message's Markdown links an upload, and the message without those links; reaction scans and removal |

Each limitation is declared beside what causes it, such as `left_channels_unseen` in `catalog.py`, and `provider.py` lists them.

## Tests

Zulip's own suites, beside the shared ones the [test suite](../../testing.md#layout) describes:

| Directory | What it tests | Against |
| --------- | ------------- | ------- |
| [`tests/providers/zulip/`](../../../tests/providers/zulip/)                   | Zulip's registration and session safeguards, channel syntax and resolution, identity and the organisation's settings and groups, discovery, files and their shares, reactions, changes and how each answer is judged, error classification | The real `zulip` SDK against `ZulipServer`, a scripted Zulip server on the local server in `tests/support/wire.py`, from the `zulip`, `url`, `client`, and `provider` fixtures in its `conftest.py` |
| [`tests/scripts/zulip/test_seeding.py`](../../../tests/scripts/zulip/test_seeding.py) | Zulip's live seeding: every item kind recorded as pending before it is sent, unanswered, refused, and unrecordable requests left pending and never repeated, unconfirming answers, Zulip's shapes and their follow-ups, replies in a topic of their own, uploads confirmed linked by their message, the subscribed and unarchived preflight, nothing posted to what is not a channel's ID | `SeedingZulip` in [`support.py`](../../../tests/scripts/zulip/support.py), on the scripted Zulip server: records each request with the manifest on disk |
| [`tests/scripts/zulip/test_create_test_data.py`](../../../tests/scripts/zulip/test_create_test_data.py) | The test-data command for a Zulip alias: Zulip's seeding chosen by the alias's provider, its references and emoji names refused before any request, the manifest, the recorded account | `SeedingZulip` through the command's `seeding` seam |
| [`tests/scripts/zulip/test_target.py`](../../../tests/scripts/zulip/test_target.py) | The live suite's Zulip target and `sign-in`: `me`'s credentials saved under the alias from the server's state, the other user required to be someone else, channels made for both members, a channel that already exists refused rather than adopted, and archived by the owner unless the run keeps them, set-up sent as the person named, and read-backs | The scripted Zulip server through the target's `connect` seam |
| [`tests/scripts/zulip/test_server.py`](../../../tests/scripts/zulip/test_server.py) | The local Zulip server's command: every service from a pinned image, every password on standard input and never on a command line, the private certificate and state, waits that give up, a running pod refused, and `down` removing everything | A fake podman and a fake server; `fetch` against a loopback HTTP server |

Its test support:

- [`tests/support/zulip.py`](../../../tests/support/zulip.py): `ZulipServer`, a scripted Zulip server that answers each route with a fixed answer or a function of the request (`Sent`), and the answers Zulip sends (`success`, `error`, `rate_limited`, `own_user`, `registered`, `streams`, `members`, `message_row`, `pages`, `by_narrow`, `by_ids`, `attachments`, and others), the credentials a session sends (`credentials`, with `API_KEY`), the signed-in user (`USER_ID`, `REALM_UUID`), and Zulip's `PROFILE`.

Its [channel-selection tests](../../testing.md#channel-selection-regressions):

- [`tests/providers/zulip/test_selectors.py`](../../../tests/providers/zulip/test_selectors.py), [`test_channel_resolution.py`](../../../tests/providers/zulip/test_channel_resolution.py), [`test_literals.py`](../../../tests/providers/zulip/test_literals.py): Zulip's syntax refused before any request, each form and set, names in any case, archived channels, direct messages by user ID, those with users the organisation does not list (such as system bots) only from the user's history, subtraction by ID, what names nothing, and only the listings a selection needs; literals for pins in order, sets and patterns without a request.
- [`tests/providers/zulip/test_resolution_identity.py`](../../../tests/providers/zulip/test_resolution_identity.py): another account refused before anything is listed, and only the latest resolution's conversations listed.

Run them after a change to its channel selection:

```sh
uv run pytest tests/providers/zulip/test_selectors.py tests/providers/zulip/test_channel_resolution.py tests/providers/zulip/test_literals.py tests/providers/zulip/test_resolution_identity.py
```
