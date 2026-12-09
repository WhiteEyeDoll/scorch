# Troubleshooting

[README](../README.md) · [Configuration](configuration.md) · [CLI reference](cli.md) · [Providers](providers/README.md)

Scorch stops rather than guess. Each failure names an error code; when the provider gave a more specific one, the message and the JSON `provider_code` carry it too, and the provider's own troubleshooting guide, listed under [providers](providers/README.md), explains it. Every command also exits with a status: `0` for success, `1` when something failed or was stopped, `2` when the command, options, or configuration were wrong. The [CLI reference](cli.md#errors-and-exit-codes) lists every error code.

## Setup and sign-in

| What you see                                                              | What to do                                                                                                                                                                                                                 |
| ------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Configuration file not found` or `No matching workspace`                 | Run `scorch --workspace NAME auth login --provider PROVIDER` to add the workspace, or pass the `--config-dir` you used before. A workspace is added by signing in to it, never by `config`. Options for Scorch itself go before the command. |
| `Several workspaces are saved`                                            | Add `--workspace NAME`, or `-w NAME`; `scorch config list` lists the saved ones.                                                                                                                                           |
| `No saved credentials`                                                    | Run `scorch --workspace NAME auth login`, or another of its provider's sign-in methods, as `scorch providers NAME` lists them.                                                                                                                                                                   |
| `is an option for scorch itself`, `is an option of … not of …`, `names what to do with a subcommand`, `Unknown option`, `Unknown command`, `Missing …`, `needs a value` | An option of one of Scorch's commands given to another is named with the commands that take it. An option given to a group, such as `config --include general`, is refused with the group's subcommands first, since one of them makes the change: `config add include general`. Options for Scorch itself (`--workspace`, `--config-dir`, `--output-format`, `--timeout`, `--theme`, `--no-colour`, `--debug`, `--debug-file`) go before the command: `scorch --workspace work messages delete --preview`. A cleanup command's options go after its subcommand: `messages delete --older-than 30d --preview`, not `messages --older-than 30d`, which Scorch before v0.2.0 took. Run `scorch --help` or `scorch COMMAND --help` for the rest. |
| `input_required`: `Signing in cannot ask for …` or `Configuration cannot ask which channels to add in JSON mode or without a terminal` | Run `auth login` in a terminal, not in JSON mode, or give what the message names: `--workspace`, `--provider`, the value's option, or secrets with `--secrets-stdin`; an approval in the browser needs a terminal or another sign-in method. `auth check` works anywhere. For `config`, name the change instead, such as `config add include REFERENCE`; then it asks nothing. |
| `request_failed`: the service could not be reached, the connection was lost, or a request did not answer | A network problem, not a credential one. Check the connection or a proxy setting, and raise `--timeout` for a slow link. If it happened while changing items, preview again before retrying: a lost answer can follow a change the service already made. |
| `redirect_rejected`                                                       | The service answered with a redirect, which Scorch never follows, so the credentials go nowhere else. Check the service's address, as the provider's sign-in guide gives it, and any proxy in between. If it happened while changing items, preview again before retrying: the redirect answered a change already sent. |
| `The credentials file can be read or changed by other users`, `The credentials file belongs to another user` | Run `chmod 600` on `credentials.yaml` in your configuration directory, and make sure your own account owns it. If other people could read it, sign in again so the exposed credentials are replaced. |
| `The configuration directory`, `The configuration`, or `The pins file` followed by `can be changed by other users` or `belongs to another user` | Run `chmod go-w` on the directory or file the message names, and make sure your own account owns it; others may still read `config.yaml` and `pins.yaml`. For a directory another user owns, pass `--config-dir` with one of your own. |
| `Reading the OS keychain failed; nothing was changed` | The keychain service did not answer. Run the command again; if it keeps failing, restart the keychain service or sign out and back in. Scorch never treats this as missing credentials, so nothing was replaced or deleted. |
| The OS keychain `is locked or refused access`                              | Unlock the keychain, or allow Scorch access when asked, and run the command again; signing in again cannot help, and Scorch refuses to sign in or move credentials while the keychain is locked, so nothing is lost. For scheduled runs, keep the workspace's credentials in the file store: run `scorch --workspace NAME config set credential-store file` while the keychain is unlocked. |
| The OS keychain is `unavailable`                                          | You are on a machine without a keychain (for example over SSH). Run `scorch --workspace NAME config set credential-store file`, then `auth login`, or sign in where the keychain is available.                                   |
| `No credentials for this workspace in the OS keychain`                     | The entry `credentials.yaml` names is gone: usually a copy of this directory signed in again and replaced the entry both shared. Run `scorch --workspace NAME auth login` here. See [sharing the directory](configuration.md#sharing-and-copying-the-directory). |
| `The OS keychain entry for this workspace is malformed`                    | Run `scorch --workspace NAME auth login` to save the credentials again.                                                                                                                                                          |
| `identity_mismatch`                                                       | The saved credential now signs in as a different user or workspace than the one recorded at sign-in. If that is intended, run `auth reset` to record the new account; `auth login` refuses to switch accounts.        |
| `stale_pins`                                                              | `pins.yaml` no longer matches: a pinned entry was removed from the saved lists, or the credentials now sign in to another workspace. Run `scorch --workspace NAME pin` to review and update the pins.                      |
| Unexpected `scorch` after installing                                      | Run `command -v scorch` to see which executable the shell picks, and reinstall in the intended environment. For uv tools, `uv tool update-shell` adds the directory to your PATH.                                           |

## Choosing channels

| What you see                                                    | What to do                                                                                                                                                         |
| --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `Explicit inclusions are required`                              | The workspace has no saved inclusions. Run the `config add include` command the message names, pass `--include`, or for files use `--orphaned only`.                                                           |
| `channel_not_found`, `ambiguous_channel`                        | No visible channel, or more than one, has that name. Check the spelling, or use the channel's ID from the service. `pin` stores IDs for you. |
| `selector_no_matches`                                           | A set or pattern in `include` matched no channel. Check it against the provider's syntax: `scorch providers NAME`. |
| `The channel selection is empty`                                | The exclusions removed every included channel. Check the lists with `config show`. |

## Stops before any change

Nothing was changed when one of these stops a run.

| Code                                                        | Meaning                                                                                                                                                       | What to do                                                                                                      |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `incomplete_listing`, `invalid_pagination`, `listing_changed` | The service returned a listing whose pages do not add up, changed between its pages, or said it is incomplete. A service's search can be inconsistent for a while after deletions; the provider's guide says for how long. | Wait a minute and run again, or narrow the channels or dates. |
| `pagination_limit`                                          | A listing ran past Scorch's page limit, so it could not be read to the end. | Narrow the dates or the channels. |
| `repeated_cursor`, `repeated_message`, `repeated_file`, `invalid_response`, `invalid_message`, `invalid_file`, `http_error`, `invalid_channel_id`, `invalid_message_id`, `invalid_file_id`, `invalid_emoji_id` | The service repeated a page or an item, answered with something Scorch could not read, with a message or file it could not verify, such as one from another conversation than the one asked for, with an unexpected HTTP status, or with a malformed channel or file ID. A malformed ID, a message's or an emoji's too, also refuses an item a library caller handed a change that no listing gave. | Run again; if it persists, report the code (never the data). |
| `channel_identity_mismatch` (an `identity_mismatch` error)  | The credential now acts as another account or workspace than the one that resolved the channels in this run, or than the one a listing was asked for. | Check which credential the workspace uses, then run again. |
| `channel_not_resolved`                                      | A listing asked for a channel the provider's latest resolution did not return. The CLI lists only what it resolved, so this comes from a library caller that kept channels from an earlier resolution. | Resolve the channels again, and list those. |
| `invalid_dates`                                             | The run named no dates, or limits that cannot work together, such as `--all-dates` with `--older-than`. Every run, a preview too, needs a limit or `--all-dates`. Checked before signing in. | Add `--older-than`, `--newer-than`, `--before`, or `--after`, or `--all-dates` if you mean every date. In a timer, check that the variable holding the limit is still set. |
| `confirmation_required`                                     | JSON output, or a run without a terminal, cannot ask you to type the confirmation, such as `DELETE`. Checked before signing in.                                                         | Add `--no-confirm` to an unattended command, after reviewing a preview.                                         |
| `plan_too_large`                                            | A change was requested and more items qualified than the cap set with `--max-messages`, `--max-files`, or `--max-reactions`. A preview only records the cap. | Review the preview; raise the cap or narrow the scope deliberately.                                             |
| `refused_before_change`                                     | Scorch refused before any change: the provider cannot do what the command asks, the provider returned no channels, or the plan failed its checks before the first change. | Run a fresh preview. If the channels are the problem, check the saved lists with `config show`.            |
| `unexpected_error`                                          | Something failed that Scorch has no code for; the message names only the type of the error, never its text.                                                  | Run again; if it persists, report the command and the type name.                                                |

Ctrl-C or Ctrl-D at the line that offers a long plan's tables in the pager (`… Enter to page through them, q to skip`) cancels the run (`cancelled`); press `q` to skip the tables instead. The confirmation prompt ignores anything typed before it appeared, so type the word after it shows.

`history_limited` in a plan is not a stop: the service hid older history, and the plan covers only what it shows.

## Failures during a change

While a run changes items, each refusal is recorded against its item in the result's `failures`.

- **The run continues** after a definitive refusal that left the item unchanged, such as a workspace's time limit for deleting or editing, or `file_changed`, a file shared somewhere new since the preview, which is not deleted, or `item_unverifiable`, an item the service no longer shows in a way that cannot tell it gone from hidden from you or left out of an incomplete answer, which is left as it is. With `--redact-on-failure`, Scorch redacts a message whose deletion was refused that way; with `--delete-on-failure`, it deletes a message whose edit was refused that way.
- **Already gone is not a failure:** an item the service reports missing counts under already gone. One that is merely no longer shown, which the service cannot tell from one hidden from you, fails as `item_unverifiable` instead, so already gone never counts an item that may still be there.
- **Every other refusal stops the run** after recording it, for example a missing permission, an exhausted rate limit (`ratelimited`), or a refused sign-in. Workspace rules decide what you may delete or edit; Scorch cannot override them.
- **An uncertain failure** (`uncertain: true` in JSON) means the request was sent but never confirmed or refused: `interrupted` (Ctrl-C or a cancellation cut the request short), `request_failed` (also recorded when the provider's error could not be read), `redirect_rejected` (the service answered the change with a redirect), and similar. The run stops, and the item may already have changed.
- **`invalid_delete_outcome`, `invalid_redaction_outcome`, and `invalid_removal_outcome`** are uncertain too: the provider answered a deletion, a redaction, or taking a file out of a channel with something that is none of its outcomes. Scorch counts nothing for the item and stops; the answer points to a defect in the provider.

The codes above mean the same for every provider; each provider's troubleshooting guide, listed under [providers](providers/README.md), adds its own and says which of them mean which.

`ratelimited` means the service kept limiting the requests. Scorch waits as the service asks, within bounds the provider sets (every built-in provider's: at most three times per request and at most 60 seconds each), and stops after that, or at once when the service asks for a longer wait or gives none it can read. Run again later; items already deleted are then reported as already gone.

## After a stopped run

A run can stop in the middle: you pressed Ctrl-C, a service manager stopped it or the terminal closed (SIGTERM or SIGHUP, which Scorch handles like Ctrl-C), the network failed, the service refused a request, or a rate limit ran out. Scorch then prints what it knows and exits with status `1`.

1. Read the result. `Deleted` (`Removed` for reactions), `Redacted`, `Taken out of channels` (for files), `Already gone`, and `Failed` are counts of outcomes Scorch saw; a count of zero is left out. Items it never reached are counted as `Not attempted`, never as failed.
2. Treat an uncertain failure as unknown. The result warns about requests with an unknown outcome, and Scorch never sends such a request again.
3. Fix the cause if there is one: sign in again, add a permission, wait for the service's search to settle.
4. Run a fresh preview before deleting again. Messages that are already gone are reported as such and cost nothing.

There is no undo and no rollback. A successful run does not prove that no copy exists elsewhere: exports, retention systems, and other people's quotes are outside Scorch's reach.

### `output_failed`

The run finished or stopped, but its report could not be printed: the disk is full, the pipe or file it went to was closed, or printing failed otherwise. Scorch then writes one line to standard error with the outcomes, which were recorded and are exact, and exits with status `1`; a Ctrl-C while the report prints does the same with `cancelled`. Next to a `result` in a report, `output_failed` says the progress display failed as it closed, after the outcomes were recorded. Free the space or fix the redirection before the next run; preview again to see what is left.

### A second Ctrl-C, or `connection_close_failed`

Ctrl-C stops the run and reports the known outcomes. A second Ctrl-C is handled the same way, but one that lands while Scorch is shutting down can cut the report short, so check the exit status as well. If the report cannot list the outcomes, it says that some changes may already have completed. A failure while Scorch closes its connection afterwards adds an `error` with code `connection_close_failed` to the report, and exits with status `1`; the outcomes it lists are still correct. `stopped: true` appears only when items were left unattempted, so a run that reached every item shows its normal result and a warning about the connection. Check the service directly if the report is incomplete.

## Where things are

| Item                              | Location                                                                                      |
| --------------------------------- | --------------------------------------------------------------------------------------------- |
| Configuration                     | `config.yaml` in `~/.config/scorch/` (or `$XDG_CONFIG_HOME/scorch/`), unless you pass `--config-dir` |
| Credentials                       | `credentials.yaml` in the same directory, holding them or naming their OS keychain entry       |
| Pins                              | `pins.yaml` in the same directory                                                              |
| Reports                           | The result goes to standard output (in JSON mode, the one JSON document); plans awaiting confirmation, prompts, progress, and errors go to standard error |
| Test data created for development | `.cache/test-data/` in a source checkout                                                        |

Scorch keeps no logs of its own. If you keep table output from `--verbose`, remember that it contains message text; JSON reports never do, but they hold your account's, workspace's, channels', and items' IDs and times, so keep them private too.

For a bug report, run the command again with `--debug`, or with `--debug-file PATH` in JSON mode or under a timer, and attach the trace: it names each request, its status and time, and where an unexpected error happened, and holds no credentials, content, names, or IDs ([debug trace](cli.md#debug-trace)), so it is safe to attach where a report would not be. A run that seems stuck shows there whether requests are still being answered, or waiting out rate limits.
