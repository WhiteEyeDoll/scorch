# Your first cleanup in Slack

[Slack](README.md) · [Signing in](sign-in.md) · [Channel syntax](channels.md) · [README](../../../README.md)

This walk-through ends with a real deletion of two test messages. First create a Slack channel just for testing, for example `scorch-test`, and post two short messages in it.

## 1. Sign in

There are two ways to sign in; the [Slack sign-in guide](sign-in.md) explains both and helps you choose:

- **Slack app (recommended):** you create a small Slack app once from a manifest you paste in (one app can serve everyone in the workspace), then approve it in your browser.
- **Browser session (alternative):** you give Scorch the token and cookie your browser already uses for Slack. It needs no app, but Slack does not support this use, and reaction cleanup then scans channel history instead of using Slack's index.

Then run one of these. With the Slack app, which opens the browser:

```sh
scorch --workspace work auth login --provider slack
```

With the Slack app on a server, approving on another device:

```sh
scorch --workspace work auth login --provider slack --no-browser
```

With a browser session, pasting the token, then the cookie:

```sh
scorch --workspace work auth login --provider slack --method browser-session
```

`work` is just a name you choose for this workspace; you can configure several. `--provider slack` is needed only to sign in a new workspace: later commands find it by its alias alone. Scorch verifies the credentials, shows the account and workspace they belong to, and saves them in your operating system's keychain when one is available, otherwise in `~/.config/scorch/credentials.yaml`. It also adds `work` to `~/.config/scorch/config.yaml`, with no channels chosen yet; [configuration](../../configuration.md#the-configuration-directory) describes the files Scorch uses. [Supported sign-in methods](sign-in.md#supported-sign-in-methods) lists every method.

## 2. Choose the channels

```sh
scorch --workspace work config
```

Scorch asks for two lists, one channel per line, and an empty line ends each; it saves the answers in `config.yaml`:

| Question | What to answer                                                                                                     |
| -------- | ------------------------------------------------------------------------------------------------------------------ |
| Include  | The channels to clean. For this walk-through, `scorch-test`. Channel IDs such as `C0123456789` work too.           |
| Exclude  | Channels that must never be touched, even if a later command names them. Press Enter alone if you have none.       |

Nothing is sent to Slack.

## 3. Pin the channels

```sh
scorch --workspace work pin
```

Scorch looks up the saved channels and protected channels once, shows what it found, and after you confirm remembers their channel IDs in `~/.config/scorch/pins.yaml`. From then on a renamed channel stays in, or out, of what Scorch touches. Without pins, names are looked up afresh on every run: a name no channel has any more stops the run with `channel_not_found`, but if another channel takes a protected channel's old name, the exclusion protects that one instead, and a renamed channel can leave an exclusion pattern without notice. Pins cover names and IDs, not patterns or sets. Run `pin` again after changing channels with `config`.

## 4. Preview

```sh
scorch --workspace work messages delete --all-dates --verbose --preview
```

With `--verbose`, this lists every one of your messages in the configured channels with their text. With `--preview`, **it deletes nothing.** Check the summary: the account and workspace you are signed in as, the channel, the count (two), and the two messages you posted. Slack's search can take a few seconds to show new messages, so run the preview again if they are missing.

Every run names its dates. `--all-dates` covers every date, which is right for a channel made for the test; with real channels give a limit instead, such as `--older-than 30d` for messages older than 30 days.

If the account or workspace is not the one you expected, stop here and sign in again.

## 5. Delete

```sh
scorch --workspace work messages delete --all-dates
```

The same command without `--preview` makes the change: Scorch searches again, shows the same summary, and asks you to type `DELETE`. Anything else cancels. While it works you see a progress bar; at the end one result line counts the outcomes that happened, such as deleted, already gone, or failed. Open the channel in Slack to see that the two messages are gone.

Every run searches afresh. A preview is a look, not a reservation.

## 6. Try the rest

Your uploads in the configured channels:

```sh
scorch --workspace work files delete --older-than 90d --preview
```

Uploads no longer shared anywhere:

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
