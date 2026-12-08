# Your first cleanup in Zulip

[Zulip](README.md) · [Signing in](sign-in.md) · [Channel syntax](channels.md) · [README](../../../README.md)

This walk-through ends with a real deletion of two test messages. First create a Zulip channel just for testing, for example `scorch-test`, and post two short messages in it.

## 1. Sign in

```sh
scorch --provider zulip --workspace work auth login
```

Enter your organisation's address, your login email, and your API key, which Zulip shows under **Personal settings**, **Account & privacy**; the [sign-in guide](sign-in.md) explains each prompt. `work` is just a name you choose for this organisation. Scorch verifies the key, shows the account and organisation it belongs to, saves it, and adds `work` to `~/.config/scorch/config.yaml` with no channels chosen yet.

## 2. Choose the channels

```sh
scorch --workspace work config
```

Scorch asks two questions and saves the answers in `config.yaml`:

| Question | What to answer |
| -------- | -------------- |
| Include  | The channels to clean, separated by commas. For this walk-through, `scorch-test`. |
| Exclude  | Channels that must never be touched, even if a later command names them. Leave it empty if you have none. |

Nothing is sent to Zulip.

## 3. Pin the channels

```sh
scorch --workspace work pin
```

Scorch looks up the saved channels once, shows what it found, and after you confirm remembers their IDs in `~/.config/scorch/pins.yaml`, so a renamed channel stays in, or out, of what Scorch touches. Run `pin` again after changing channels with `config`.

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

The same command without `--preview` makes the change: Scorch reads the channel again, shows the same summary, and asks you to type `DELETE`. Anything else cancels. While it works you see a progress bar; at the end one result line counts each outcome: deleted, already gone, and failed. Open the channel in Zulip to see that the two messages are gone.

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

Your emoji reactions:

```sh
scorch --workspace work reactions remove --older-than 30d --preview
```

Each of these only previews. Without `--preview`, each makes its change after you type its subcommand's name: `DELETE` for files, `REMOVE` for reactions.
