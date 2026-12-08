# Observed Zulip behaviour

[Design](design.md) · [SDK integration](sdk-integration.md) · [Local server](local-server.md) · [Cleanup execution](../../design/cleanup-execution.md)

What Zulip's provider relies on about Zulip's REST API, and what each point rests on. Only endpoints, status codes, error codes, and field names were recorded.

The **Basis** column says where each point comes from:

- **Zulip docs**: Zulip's [API reference](https://zulip.com/api/) or help center.
- **Local server**: seen on the [local test server](local-server.md), Zulip Server 13.3 (feature level 517), through the official `zulip` SDK 0.9.1 with users of the default member role, and with the organisation's default settings unless the row says otherwise. Recheck it before relying on it further; the live suite repeats the ones its tests cover.
- **Zulip Cloud**: seen by the live suite in a disposable Zulip Cloud organisation, with one account of the default member role and the organisation's default settings.

## Identity and settings

| Behaviour | Scorch's handling | Basis |
| --- | --- | --- |
| `POST /register` returns `realm_uuid`, `zulip_feature_level`, and the organisation's settings for deleting and editing messages: `realm_can_delete_own_message_group` (a group ID), `realm_message_content_delete_limit_seconds`, `realm_allow_message_editing`, `realm_message_content_edit_limit_seconds`, and `realm_message_edit_history_visibility_policy` | `realm_uuid` is the workspace ID; a server older than 13.0 (feature level 517, the oldest tested; 12.0 brought `realm_uuid`) is refused; a plan reads the settings once | Zulip docs ([register](https://zulip.com/api/register-queue)); local server |
| Every role is a system group: `role:nobody` (9), `role:owners`, `role:administrators`, `role:moderators`, `role:fullmembers`, `role:members`, `role:everyone` (15), `role:internet`. By default `role:everyone` may delete their own messages, and channels add their own `can_delete_own_message_group`, `role:nobody` by default | Whether a message is deletable combines the organisation's group with the channel's, by the user's membership | Local server |
| A delete or edit time limit of `None` means no limit; the default is 600 seconds for both | A message older than the limit is not deletable, or not editable | Zulip docs; local server |
| A user in the group allowed to delete anyone's messages (`role:administrators` by default, which includes owners) deletes their own past the time limit; a member is refused | Being allowed to delete anyone's messages lifts the limit | Local server (a 2-second limit; an owner and a member) |
| A group setting is a user group's ID, or an inline group: `{"direct_members": [...], "direct_subgroups": [...]}`. A user group lists its direct `members` and `direct_subgroup_ids`; the role groups nest, `role:everyone` holding `role:members` and so on down to `role:owners`. A member outside the group is refused: "You don't have permission to delete this message" | Membership follows subgroups; both shapes are read | Local server |
| Deleting a message older than the limit answers `BAD_REQUEST` "The time limit for deleting this message has passed". Editing is still accepted for a while after its limit (between 10 and 25 seconds after a 2-second limit) | Editability follows the plain limit, which is the safe side of the grace | Local server (both limits set to 2 seconds) |

## Messages and channels

| Behaviour | Scorch's handling | Basis |
| --- | --- | --- |
| `GET /messages` with a `sender` narrow, alone or with a `channel` or `dm` narrow, returns exactly the user's messages, oldest first, and pages from an anchor: each page anchored on the previous last ID with `include_anchor=false` reads every message once, and `found_oldest` and `found_newest` say when an end is reached. At most 5000 messages a request | Discovery reads each narrow to `found_newest`; a page that does not advance, or a missing flag, stops discovery | Zulip docs ([get messages](https://zulip.com/api/get-messages)); local server (seven messages in pages of three) |
| `anchor=date` with `anchor_date` starts a read at the first message from that time | Date hints start a read there; the engine still filters exactly | Local server |
| Direct messages carry their participants in `display_recipient` and a stable `recipient_id`; a `dm` narrow by the other participants' IDs, and `is:dm`, select them | A direct message's channel ID is made from its sorted participant IDs | Local server |
| Messages in an archived channel stay readable and are listed by a `sender` narrow, but deleting or editing one answers `BAD_REQUEST` "Invalid message(s)" | Messages in archived channels are not deletable and not editable | Local server (a public channel archived after the messages were sent) |
| After the user leaves a private channel, their own messages there are no longer returned, by ID or by narrow, and deleting one answers "Invalid message(s)" | Those messages cannot be found: a limitation every message plan states | Local server (a private channel without shared history, left by the user) |
| Other members' real emails are hidden by default: `GET /users` gives each member a placeholder `email` such as `user10@<host>` and no `delivery_email`; only the user's own `delivery_email` is shown | Direct messages are selected by user ID, never by email; labels use full names | Local server |
| Channel names are unique regardless of case: subscribing to `Probe-Paging` joins the existing `probe-paging` | Names and patterns match without regard to case | Local server |
| `GET /streams` lists archived channels only with `exclude_archived=false`, and leaves out private channels the user is not in | Resolution lists with it; a private channel the user is not in cannot be named | Local server |
| An unknown channel in a narrow answers an error naming it | Resolution refuses it before discovery | Local server |
| A member creates channels, posts, uploads, and reacts, and deletes, redacts, and takes uploads out of its own messages within the default limits; it may not archive a channel it created (`DELETE /streams/{id}` is refused) | Scorch never archives a channel; the live suite names the channels it could not archive | Zulip Cloud |

## Changes

| Behaviour | Scorch's handling | Basis |
| --- | --- | --- |
| `DELETE /messages/{id}` answers `BAD_REQUEST` for a message already deleted, one that never existed, one in a channel the user cannot see, someone else's ("You don't have permission to delete this message"), and one in an archived channel; only the translated `msg` differs | The provider reads the message back by ID after such an answer: absent counts as already gone, present as a refusal that changed nothing | Local server |
| `GET /messages` with `message_ids` returns the messages that exist and are visible, and leaves out deleted and unknown IDs | The read-back above | Zulip docs; local server |
| `PATCH /messages/{id}` answers success without the new content; `prev_content_sha256` that does not match answers `EXPECTATION_MISMATCH` | Redaction sends the hash of the content discovery read; the server's success answer is the confirmation, with no read-back after a change | Zulip docs ([update message](https://zulip.com/api/update-message)); local server |
| The edit history keeps the original content, and other members can read it (`realm_message_edit_history_visibility_policy` `all`, the default) | Redaction is not erasure: a limitation every redaction plan states | Zulip docs; local server |
| Deleted messages are archived for 30 days, and server administrators can restore them | A limitation every message deletion plan states | Zulip docs ([delete a message](https://zulip.com/help/delete-a-message)) |
| `GET /attachments` lists the user's own uploads with `message_ids`, every message that references each one, including another user's message in a private channel the user cannot see, once that user could see the upload when posting | A reference the user cannot read has no channel the plan can name, so it is counted as one of the upload's hidden shares, and the upload stays deletable; an upload with no references the user can see is orphaned | Zulip docs ([get attachments](https://zulip.com/api/get-attachments)); local server |
| `GET /attachments` gives `create_time` in seconds since the epoch, although Zulip's reference says milliseconds | Read as seconds; a value large enough to be milliseconds is read as those | Local server (an upload's `create_time` equal to the time it was made, in seconds) |
| Reading the messages that link an upload by `message_ids` returns those in channels and direct messages the user can see, and leaves out one in a private channel they are not in | A message left out is a hidden share | Local server |
| A message only adds itself to an upload's `message_ids` when its sender could see the upload; a link posted by someone who never could is not listed | Such a link was never a share: its readers could not open the upload | Local server |
| The owner's `DELETE /attachments/{id}` succeeds for an upload also linked from a private channel they are not in; the link there stays and points to nothing | The upload stays deletable; the plan counts its hidden shares and warns that deleting removes it there too | Local server |
| Editing the link out of a message (`PATCH /messages/{id}`), or deleting the message, drops it from the upload's `message_ids`; the upload stays while other messages link it. A member of a private channel who could open the upload only through that message then gets 403 for it; the edit history still shows the old link text | Taking an upload out of a channel edits every link to it out of the user's own message there, or deletes a message that holds nothing else | Local server (two private channels) |
| Once an upload was linked in a public channel, every member of the organisation can open it, and keeps that access after the link is edited out or its message deleted, while the upload exists | A limitation on plans that take uploads out: it removes the link, not that access; only deleting the upload ends it | Local server (a member in neither channel: 403 before, 200 while and after the public link) |
| A forwarded or quoted message (Zulip's forward and quote-and-reply post a new message quoting the original) that carries an upload's link is one of the upload's linking messages, the forwarder's, like any other | A forward counts as a share wherever it is: someone else's keeps the upload in a chosen channel, and one in a channel the user cannot see is a hidden share; the user's own is edited like any message of theirs | Local server |
| A message's raw content links an upload as `[name](/user_uploads/{path_id})`, with the server's address or without; `path_id` comes with each upload of `GET /attachments` | Every such link, an image's too, and a bare address with its scheme are edited out; an address left in any other form, such as in code, refuses the change as `share_not_removable` | Local server |
| Deleting the last message that references an upload deletes the upload at once | A message cleanup can delete uploads; the plan says so | Local server |
| `DELETE /attachments/{id}` answers `BAD_REQUEST` "Invalid attachment" for an upload already deleted and for someone else's; deleting an upload leaves the link in its messages | A fresh listing tells already gone from refused | Local server |
| A user can have two reactions with the same name on one message, a Unicode emoji and a custom emoji named alike; once a custom emoji takes a name, adding by that name adds the custom one. Removing by `emoji_name` alone answers `REACTION_DOES_NOT_EXIST` for a custom emoji's reaction; `emoji_name`, `emoji_code`, and `reaction_type` together remove exactly one. Aliases (`thumbs_up`, `+1`) name the same reaction | Reactions are identified by code and type, not by name; removal sends all three | Local server |
| Removing a reaction that is gone answers `REACTION_DOES_NOT_EXIST`; on a message that is gone, `BAD_REQUEST` "Invalid message(s)" | Both count as already gone after the read-back | Zulip docs ([remove reaction](https://zulip.com/api/remove-reaction)); local server |
| There is no index of the user's reactions; a `has:reaction` narrow returns messages with anyone's reactions, each listing `user_id` per reaction | Reaction discovery scans that narrow in each channel within the date limits | Zulip docs ([construct a narrow](https://zulip.com/api/construct-narrow)); local server |

## Rate limits

| Behaviour | Scorch's handling | Basis |
| --- | --- | --- |
| After 200 requests in a minute the server answers HTTP 429 with `Retry-After` and `X-RateLimit-*` headers and a body with `code` `RATE_LIMIT_HIT` and `retry-after` in seconds, before acting on the request | A bounded number of waits of the stated time, for reads and changes alike, each reported as a rate-limit wait | Zulip docs ([HTTP headers](https://zulip.com/api/http-headers)); local server |
