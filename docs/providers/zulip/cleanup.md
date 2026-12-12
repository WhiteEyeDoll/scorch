# Cleaning up in Zulip

[Zulip](README.md) · [Channel syntax](channels.md) · [Troubleshooting](troubleshooting.md) · [CLI reference](../../cli.md)

What Zulip adds to the cleanup commands, and its limits. Plans state the limitations the provider declares; the list below also holds limits of the reads.

## Messages

- Scorch reads your messages in each selected channel and direct message conversation directly, with no search index, so a preview right after posting sees everything.
- Your organisation decides whether, and until when, you may delete and edit your own messages. Scorch reads those settings and counts a message it may not change as not eligible, with the reason, such as a time limit that has passed.
- Zulip refuses to delete or edit messages in archived channels, even for the organisation's owner; they are counted as not eligible. Exclude `set:archived` to leave those channels out.
- Your messages in a private channel you have left cannot be found.
- An organisation whose plan limits how much history members can read hides the older messages. The plan then reports `history_limited` and covers only what Zulip shows, as Scorch cannot change what you cannot see.
- Server administrators can restore deleted messages for 30 days; a plan that deletes says so.
- A redaction replaces the text, but Zulip keeps the original in the message's edit history, which other members can read; a plan that redacts says so. A message edited since the preview is left as it is (`message_changed`).
- A message someone moved to another channel since the preview is left where it is now, deleted or redacted in neither (`message_moved`), even when the channel it moved to is one you chose.
- Deleting the last message that links an upload deletes the upload too; a plan that deletes such a message says so.
- `messages delete --scheduled only` or `also` deletes your scheduled messages, those Zulip has not sent yet, to be sent in the chosen channels and direct messages, within the date limits on their send time. One rescheduled since the preview, to another conversation or another time, is left as it is (`message_moved` or `message_changed`). One sent or deleted since cannot be told apart, so it is counted as failed (`item_unverifiable`), never as already gone. Deleting one does not delete the uploads it links. Drafts are never deleted.

## Files

`files` covers your uploads. An upload is shared in a conversation by the messages that link it.

- An upload linked only in the chosen channels is deleted.
- An upload also linked in channels you did not choose is taken out of the chosen ones: each of your messages there loses its links to it and keeps the rest of its text, with its address in code replaced by `<upload removed>`, and a message that holds nothing but the link is deleted, as long as another message still links the upload. A link Scorch cannot take out without changing the rest of the message, such as one joined to the text before it, is left there, and the removal is refused (`share_not_removable`). A link in someone else's message stays, and so does one in a message of yours Zulip would not let you change, such as in an archived channel or past your organisation's time limit; the plan says so. With `--whole-files`, such an upload is deleted instead, unless an excluded channel links it, or a scheduled message or draft of yours to be sent there does.
- An upload linked in archived channels can still be deleted.
- Zulip counts links from messages you cannot see, such as in private channels you are not in, without saying where. Your uploads are yours to delete, so such an upload is not skipped: the plan counts it, and deleting it breaks those links too.
- Once an upload has been linked in a public channel, every member of the organisation can open it, and keeps that access after the link is taken out, while the upload exists. Only deleting the upload ends it.
- `--orphaned only` finds uploads no message you can see links, including ones never posted. One linked only in messages you cannot see is among them: deleting it breaks those links, and the plan counts and warns about them.
- Zulip's list of uploads does not name scheduled messages or drafts that link them, so Scorch reads your scheduled messages, and your drafts when Zulip keeps them (the setting that syncs drafts across devices, on by default), and counts their links to an upload. An upload they link is never orphaned: it is only taken out of the chosen channels, and with `--whole-files` it is deleted, after the plan and the confirmation say how many such uploads it deletes, and those messages later post a link to nothing; one of them to be sent to an excluded channel keeps it, as a link there would.
- Other people's scheduled messages and drafts, and drafts Zulip does not keep, cannot be read. An upload only they link counts as orphaned, and deleting any upload breaks such links. Every file plan says so, and so does the confirmation.
- Date limits apply to when an upload was made; an upload made outside them is left out before its messages are read.

## Reactions

Zulip keeps no list of your reactions, so `reactions` always reads each selected conversation's messages that have reactions, within the date limits, and keeps yours; the plan says it scanned. A scan needs no date limit in Zulip. Two reactions of the same name, such as a standard emoji and a custom one, are told apart and removed one at a time. Zulip refuses to remove reactions in archived channels, so they are counted as not eligible. A reaction on a message moved to another channel since the preview stays (`message_moved`).

## Limits

- Zulip limits how fast one account may send requests. Scorch waits when the server asks it to, up to a minute at a time and at most three times for one request; a longer wait, or a fourth, stops the run (`ratelimited`). After a wait, a change checks its item again before it is sent again.
- Scorch reads a conversation's history in pages of 1,000 messages, up to 1,000 pages, a million messages, within the date limits; a read that needs more stops the run rather than work from a part of it (`pagination_limit`). Narrow the dates.
- Date limits rely on Zulip giving messages IDs in the order they are sent, so a read starts at the first message from the start date and ends after the end date. History whose IDs do not follow its send times could be missed at either end.
