# Your first cleanup in Zulip

[Zulip](README.md) · [Signing in](sign-in.md) · [Channel syntax](channels.md) · [README](../../../README.md)

This walk-through ends with a real deletion of two test messages. First create a Zulip channel just for testing, for example `scorch-test`, and post two short messages in it.

## 1. Sign in

```sh
scorch --workspace work auth login --provider zulip
```

Enter your organisation's address, your login email, and your API key, which Zulip shows under **Personal settings**, **Account & privacy**; the [sign-in guide](sign-in.md) explains each prompt. `work` is just a name you choose for this organisation. Scorch verifies the key, shows the account and organisation it belongs to, saves it, and adds `work` to `~/.config/scorch/config.yaml` with no channels chosen yet.

## 2. Choose the channels

```sh
scorch --workspace work config
```

Scorch asks for two lists, one channel per line, and an empty line ends each; it saves the answers in `config.yaml`:

| Question | What to answer                                                                                                     |
| -------- | ------------------------------------------------------------------------------------------------------------------ |
| Include  | The channels to clean. For this walk-through, `scorch-test`. Channel IDs such as `id:42` work too.                 |
| Exclude  | Channels that must never be touched, even if a later command names them. Press Enter alone if you have none.       |

Nothing is sent to Zulip.

## 3. Pin the channels

```sh
scorch --workspace work pin
```

Scorch looks up the saved channels and protected channels once, shows what it found, and after you confirm remembers their channel IDs in `~/.config/scorch/pins.yaml`. From then on a renamed channel stays in, or out, of what Scorch touches. Without pins, names are looked up afresh on every run: a name no channel has any more stops the run with `channel_not_found`, but if another channel takes a protected channel's old name, the exclusion protects that one instead, and a renamed channel can leave an exclusion pattern without notice. Pins cover names and IDs, not patterns or sets. Run `pin` again after changing channels with `config`.

## 4. Preview

```sh
scorch --workspace work messages delete --all-dates --verbose --preview
```

With `--verbose`, this lists every one of your messages in the configured channels with their text. With `--preview`, **it deletes nothing.** Check the summary: the account and organisation you are signed in as, the channel, the count (two), and the two messages you posted.

Every run names its dates. `--all-dates` covers every date, which is right for a channel made for the test; with real channels give a limit instead, such as `--older-than 30d` for messages older than 30 days.

If the account or organisation is not the one you expected, stop here and sign in again.

## 5. Delete

```sh
scorch --workspace work messages delete --all-dates
```

The same command without `--preview` makes the change: Scorch reads the channel again, shows the same summary, and asks you to type `DELETE`. Anything else cancels. While it works you see a progress bar; at the end one result line counts the outcomes that happened, such as deleted, already gone, or failed. Open the channel in Zulip to see that the two messages are gone.

Every run reads afresh. A preview is a look, not a reservation.

Zulip only lets you delete your messages within the limits your organisation sets, such as a time limit; a message past one is counted as not eligible, with the reason. [Cleaning up in Zulip](cleanup.md) describes the limits.

## 6. Try the rest

Your uploads in the configured channels:

```sh
scorch --workspace work files delete --older-than 90d --preview
```

Uploads no message you can see links:

```sh
scorch --workspace work files delete --orphaned only --older-than 90d --preview
```

Both, of every date, in one run:

```sh
scorch --workspace work files delete --orphaned also --all-dates --preview
```

Your emoji reactions:

```sh
scorch --workspace work reactions remove --older-than 30d --preview
```

Each of these only previews. Without `--preview`, each makes its change after you type its subcommand's name: `DELETE` for files, `REMOVE` for reactions.
