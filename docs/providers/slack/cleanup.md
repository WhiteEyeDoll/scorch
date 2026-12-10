# Cleaning up in Slack

[Slack](README.md) · [Channel syntax](channels.md) · [Troubleshooting](troubleshooting.md) · [CLI reference](../../cli.md)

What Slack adds to the commands in the [CLI reference](../../cli.md), which describes them for every provider.

## Messages

- Slack does not tell members a workspace's time limits for editing or deleting messages, so a preview cannot know them. They show in the result's failure breakdown, as `message_too_old` or `edit_window_closed`.
- Slack deletes your messages in archived channels but refuses to edit them (`is_inactive`), so a `messages redact` plan leaves them out and counts them as `not_editable`. Add `--delete-on-failure` to delete them instead.

## Files

- Slack reports a file's shares in private channels and direct messages only where you are a member. A share in a private conversation you are not a member of, such as one you have left, is missing without a sign: a file shared only there looks orphaned, and a file shared there and in your channels looks shared only in your channels. Every file plan with something to delete says so, as the CLI reference describes.
- A file also shared in conversations you did not choose is taken out of the chosen ones by editing your message that shares it there: the message keeps its text and any attachment of its own and loses the file, and the file stays everywhere else. A message that holds nothing but the file, with no text and no attachment, is deleted. The plan leaves alone the messages of yours Scorch cannot take the file out with, and counts their files as kept in a chosen conversation: a thread reply that shares the file, even one also sent to the channel, a message holding other files but no text, a link preview of another message or a forward of a message with text, which Slack lists as a share without holding the file, an older message without Slack's formatting data whose text holds a link, which the edit would turn into its raw markup, and, in an archived channel, where Slack refuses edits, any message with text or an attachment of its own. A message that changed that way after the preview is left alone too and reported as failed with `share_not_removable`.
- Slack lists an upload whose messages are gone the same way as one never shared ([observed](behaviour.md)), so `--orphaned only` finds both.
- A file attached to a message scheduled in Slack's app, or to a draft, has no share Slack reports, so it is listed as orphaned too, and deleting it leaves the scheduled message or draft without it. Every plan of orphaned files says so, and so does the confirmation.
- `messages delete --scheduled` is not available: Slack lets Scorch list only the messages its own app scheduled, and none with a browser session.
- Slack lists a new upload only after about half a minute, so a preview right after uploading can miss it.
- Only uploaded files and snippets are deleted. Canvases and lists you created are listed too, but they are documents other people may edit, so the plan counts them as not deletable; delete them in Slack if you mean to.
- Slack's file listing can keep counting files deleted long ago while leaving them out ([observed](behaviour.md)). Scorch reads every page it reports instead of relying on that count.
- A Slack app needs the `files:read` and `files:write` permissions, and `chat:write` to take a file out of a conversation.

## Reactions

- Slack does not record when a reaction was added, so date limits apply to the time of the message reacted to.
- Scorch reads Slack's index of your reactions. Browser-session credentials cannot use it, so with them Scorch scans the channels' history, as `--scan` does, which needs a date limit; a wide set such as `set:public_channels` can then take a long time.
- A scan reaches a reply only through its thread's first message, which Slack's history returns only inside the date limits, so it misses reactions on replies in threads started before them. Every scanned plan says so (`scan_reaches_threads_in_window`); the index has no such gap.
- A Slack app needs the `reactions:read` and `reactions:write` permissions.

## Limits

- Slack's search can lag and can miss messages, so an empty preview does not prove nothing is left. Right after deletions it returns inconsistent pages for about half a minute; Scorch retries three times, after 10, 10, and 20 seconds, then stops with `incomplete_listing`, `invalid_pagination`, or `listing_changed`. Nothing changes before discovery completes.
- Slack's search returns at most about 10,000 results. Scorch stops with `search_result_limit` rather than work from a cut-off list; narrow the channels or the dates.
- Free Slack workspaces hide older history. The plan then reports `history_limited`, and only visible messages can qualify. A search hit in the hidden part cannot be confirmed and stops the run with `message_metadata_unverified`; exclude the older dates with `--after`.
- Looking up channel names reads the workspace's channel list 200 entries at a time. IDs and pins are faster in large workspaces.
- A listing stops the run rather than work from a part of it (`pagination_limit`) when it runs past Scorch's page limit: 1,000 pages for the channel list, a channel's members, a history scan (200 entries a page each), and the reaction index (100 a page), and 100 pages of 100 for the file listing. Narrow the channels or the dates.
- Slack deletes your messages in archived channels but refuses to edit them.
- Slack limits how fast one account may send requests. Scorch waits when Slack asks it to, up to a minute at a time and at most three times for one request; a longer wait, or a fourth, stops the run (`ratelimited`).
