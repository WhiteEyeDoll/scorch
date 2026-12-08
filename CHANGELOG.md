# Changelog

## v0.2.0 (Payachata), unreleased

A second provider: Zulip, beside Slack. Files a run's channels share with others are now taken out of those channels instead of skipped.

- **New provider: Zulip** (`--provider zulip`), for Zulip Server 13.0 and later, Zulip Cloud included. Sign in with your own account's API key, and a CA certificate file for a self-hosted server with its own certificate. Every command works as with Slack: messages deleted or redacted within your organisation's limits, uploads deleted or taken out of channels, and reactions removed, found by scanning each conversation because Zulip keeps no list of them. Channels are named, given as `id:42`, or direct messages as `dm:10`; sets and patterns work as for Slack. See the [Zulip documents](docs/providers/zulip/README.md). Scorch now depends on the `zulip` and `requests` packages.
- **Breaking:** `config` names each setting by its key instead of an option per change: `config add include general random`, `config remove exclude old`, `config set include general` (replaces the list), `config clear exclude`, `config set credential-store file`, `config set timeout 45`, `config unset timeout`, `config get exclude` (one entry per line, for scripts), `config show`, and `config list`. A bare `config` still asks which channels to add. The options `--include`, `--exclude`, `--remove-include`, `--remove-exclude`, `--clear-include`, `--clear-exclude`, `--timeout`, `--credential-store`, `--show`, and `--list` are removed from `config`; scripts that used them fail with a usage error. Removing saved exclusions now names them, in the panel's `Unprotected` row and in JSON `removed_exclusions`. Shell completion completes the keys and, for `config remove`, the saved entries. The request timeout every workspace shares is a setting of its own: `config set|unset|get timeout` refuses `--provider` and `--workspace`, and workspace reports, such as `config show` and the JSON of `config` changes, no longer include `timeout`.
- With two providers installed, `auth` for a new workspace asks which provider it is unless `--provider` names it, as in `scorch --provider slack --workspace work auth`. Commands for a workspace already signed in still need only `--workspace`.
- A plan says why items are not eligible when the provider can: the Notes row counts them by reason, such as Slack's canvases and lists, files with shares Slack did not list in full, and system notices, and JSON reports add `ineligible_reasons`, each a `reason` (`code` and `message`) with its `count`. Items without a reason keep the general explanation.
- **Behaviour change:** `files` takes a file that is also shared in channels you did not choose out of the chosen ones instead of skipping it: each of your messages that shares it there is edited to drop it and keep its text, and a message that holds nothing but the file is deleted. The file stays everywhere else. Before, such a file was skipped as `shared_elsewhere`, which now counts only files a service cannot take out. Slack does this by editing the message (`chat.update`, which needs `chat:write`). A share held by someone else's message stays, and the plan notes it. New `--everywhere` deletes such files whole instead, except where an excluded channel holds one: exclusions keep protecting their channels. Plans and the `DELETE` prompt say how many shares are only taken out and how many files a deletion reaches beyond the chosen channels. JSON reports add `file_reach`, `shares_to_remove`, `shared_beyond`, `held_by_others`, each verbose file's `remove_from`, the result's `removed`, and failures of `kind` `file_share`.
- A file plan counts files the service says are also shared where you cannot see, without saying where, and warns in its notes and at the `DELETE` prompt that deleting them removes them there too. Such files are not skipped: your files are yours to delete. JSON reports add `hidden_shares`, the number of such files, and with `--verbose` each file's `hidden_shares`. Slack's provider never reports them; its limitation about unreported shares stays.
- Library: `File` has an optional `hidden_shares`, the shares a provider counts but cannot place. A file discovery does not skip a file for them; versions of one file keep the largest count.
- Library: a file plan holds `shares` beside `files`: `FileShare(file, message)` items a provider removes through the optional `FileShareRemover.remove_file_share` (capability `"file_share_remove"`, outcome `"removed"`), using the `ShareMessage`s it lists in `File.share_messages`. `FileCleanup.discover` takes `reach` (`FileReach`), and for `"everywhere"` resolves exclusions through the optional `ExclusionResolver.resolve_exclusions`. `CleanupResult` and `CleanupProgress` count `removed`, progress has the statuses `removing` and `removed`, and `FileShareFailure` records a failed removal. `share_not_removable` is a code every provider shares, for a share held by a message Scorch does not edit, and a `Limitation` may have `condition="taken_out"`, stated only on file plans that take files out.
- Library: a `KeyboardInterrupt` that reaches `apply()`, such as a second Ctrl-C, raises the new `CleanupInterruptedError`, a `KeyboardInterrupt` with the same `.result`, instead of `CleanupCancelledError`. Before, a library caller running `apply()` in an asyncio task group saw the group end without an error and the run's stop went unnoticed. `CleanupCancelledError` is still raised when the run's task is cancelled.
- `--redact` reaches a message the service lets you edit but not delete, such as a Zulip message past its organisation's deletion limit. Each action is now judged by what the service allows for it, and in a plan with a fallback, a message the first change cannot reach starts with the fallback instead of a request the service would refuse.
- Library: `Message.deletable` says the service lets the user delete the message, and `editable` that it lets them edit it; `editable` defaults to `None`, unknown, which follows `deletable` (`Message.can_edit`). Discovery and `apply()` judge each action by its own flag, and a provider's pre-request check refuses a redaction only when the message may not be edited.
- Library: `item_owner_mismatch` is a code every provider shares (`CommonCode`) rather than Slack's own.
- Library: `list_messages` is no longer part of `ChatProvider` but the optional `MessageLister` read protocol, as file and reaction listing are, so a provider for a service without message listing needs no placeholder. Message discovery refuses a provider without it, as file and reaction discovery do.
- Library: a provider may give a `Message` or `File` it marks not `deletable` an `ineligible_reason`, an `Ineligibility(code, message)`, and every plan counts them in `ineligible_reasons`, `IneligibleCount` records.
- Library: `Reaction` has a required `emoji_id`, the provider's identifier for the emoji, and a reaction plan tells reactions apart by it instead of by name, because two emoji can share a name. Slack's provider sets it to the name and refuses a reaction whose `emoji_id` is not its name.

## v0.1.3 (Surtsey), 2026-12-06

Fixes from real use: `pin` records sets and patterns added to existing pins, a file deletion plan warns about unreported shares once in the plan and once at the prompt, and `config` asks nothing when options say what to change.

- `pin` now writes `pins.yaml` when only the sets and patterns changed: a set or pattern saved since the last `pin`, or a record written before `pins.yaml` had `dynamic`. Before, it reported `unchanged` and wrote nothing, so runs kept naming those entries as not pinned.
- A file plan states the warning about shares in private conversations you are not a member of twice instead of three times: in its notes and at the `DELETE` prompt, no longer also in the Action row.
- The `files` confirmation reads `Type DELETE to permanently delete these files`, without `from every conversation they are shared in`, which did not fit `--orphaned` files; the Action row still says a deleted file leaves every conversation.
- **Breaking:** `config` asks nothing when given an option that changes something, such as `--exclude`, `--include`, `--timeout`, or `--credential-store`, and `--non-interactive` is removed. Before, it went on to ask for entries to add to each list no option changed, and to choose a workspace, unless `--non-interactive` was given. Only a bare `config` prompts now. Remove `--non-interactive` from scripts: `config` refuses it as an unknown option.

## v0.1.2 (Surtsey), 2026-12-02

Hardening after a review of v0.1.1: every run names its dates, a stopped run still reports what it did, and `files` deletes only uploads.

- **Breaking:** every `messages`, `files`, and `reactions` run, a preview too, must name its dates: `--older-than`, `--before`, or `--after`, or the new `--all-dates` for every date. A run with neither stops with `invalid_dates` before signing in. Before, leaving the limits out meant every date, so an unattended run whose `SCORCH_OLDER_THAN` went missing covered your whole history. `--all-dates` has no variable, for the same reason. Add `--all-dates` to scripts and timers that relied on the old default.
- Slack: `files` deletes only uploaded files and snippets. Canvases, lists, and any kind of file Slack has not been seen to describe fully are listed as not deletable; before, every file but deleted placeholders and external links could be deleted, canvases and lists included.
- SIGTERM and SIGHUP stop a cleanup run as Ctrl-C does: the report with the known outcomes is still printed, in JSON too, marked `interrupted`, with exit status `1`. Before, `systemctl stop`, a container shutdown, or a closed SSH session ended the process at once with no report. At the `DELETE` prompt, either counts as no answer. A SIGHUP that `nohup` ignores stays ignored.
- A cleanup report that cannot be printed, on a full disk or a closed pipe, no longer says the outcomes are unknown, or ends in a traceback or a silent exit: one line on standard error gives the exact counts, with the new code `output_failed` and exit status `1`.
- `pin` also records which saved entries are sets or patterns, in a new `dynamic` section of `pins.yaml`. A run's plan then names any saved name added after `pin` ran, and any `--include` entry, as looked up by name, not pinned, and JSON `unpinned` is `true` for those runs too. Until `pin` runs again, an older `pins.yaml` names sets and patterns that way as well.
- `config --credential-store` reads `pins.yaml` before it moves any credentials, so an unreadable pins file no longer leaves the credentials moved while the command reports a failure.
- `config --credential-store` on a machine without a usable keychain now names, in its `credentials_unavailable` warning, the keychain entry it could not delete, so you can delete it where that keychain is.
- An account without a home directory gets an `invalid_configuration` error naming `--config-dir` instead of a traceback, and `config --show` prints the directory in full there. `--version` prints `scorch (version unknown)` when Scorch runs from a source tree that was never installed.
- The date options' help says what they date: `reactions --older-than` dates the message you reacted to, not the reaction.
- Reactions: the progress line counts the pages of your reaction list while Scorch reads it, and the messages a scan of channel history has read, so a long reaction discovery no longer shows only rate-limit waits. A scan no longer counts channels.
- Slack: `files --orphaned`, and any file listing reaching back past old deletions, no longer stops with `incomplete_listing` every time. Slack's file listing can keep counting files deleted weeks ago; Scorch now reads every page it reports instead of requiring the count to add up.
- Slack: a reaction scan no longer stops with `invalid_message` on someone else's message whose text Slack sends in an unexpected form; only messages you reacted to need readable text.
- Slack: an HTTP 429 whose body cannot be read is reported as `ratelimited`, a refusal that changed nothing, instead of `invalid_response` with an unknown outcome.
- Slack sign-in: a browser with many cookies for `localhost` no longer makes the sign-in time out, because the local listener now reads requests of up to 64 KiB instead of 8 KiB. A redirect is accepted even when the browser closes the connection before the answer.
- Slack sign-in: when the browser's redirect never reaches Scorch, the error code is now `oauth_callback_timeout` (it was `oauth_authorization_timeout`), and the message suggests `auth --no-browser`. `oauth_authorization_timeout` now means only a pasted address that came too late.
- Library: `DiscoveryProgress` has a new unit, `messages`, which a scan of channel history counts, with no `total`.
- Library: `SlackProvider` refuses to change a message, file, or reaction of another user than the signed-in account, with `item_owner_mismatch`, before sending anything. The engine already refused such a plan; this also covers a direct call.
- Library: the engine rebuilds every provider answer (the identity, the resolved channels, and the listed items) as the shared record, and refuses one of another type with a `ChatError` instead of a raw error. Before the first change, it compares the account through the plan's own identity, so an `Identity` subclass cannot vouch for itself. `FailureMeaning` has a new value, `callback_not_received`.

## v0.1.1 (Surtsey), 2026-12-01

Fixes for large and long-lived workspaces ([#4](https://github.com/WhiteEyeDoll/scorch/issues/4)).

- Slack: finding your messages no longer fails with `pagination_limit` after a long wait when one busy channel holds more than a thousand of them.
- Slack: confirming the messages a search found takes about half the requests in a busy channel, because a read across all of them is given up as soon as it will not pay off.
- Slack: looking up channel names stops once every name is found, instead of always reading the workspace's whole channel list. A second channel with the same name further down the list is no longer noticed; sets and patterns still read the whole list.
- `pin` looks up both lists in one pass, and shows a progress line with rate-limit waits while it does.
- The progress line now counts the pages of the channel list and the messages confirmed, so a long discovery no longer shows only rate-limit waits.
- Library: `DiscoveryProgress` has a new step, `channels`, and a new unit, `candidates`, and its `total` is `None` when the service does not say how many there are.
- Versions are written with a leading `v`: `scorch --version` prints `scorch v0.1.1 (Surtsey)`, and this changelog's headings and the release titles read the same way.

## v0.1.0 (Surtsey), 2026-11-30

Years of chat history pile up: old messages gathering dust, files you shared once and forgot, reactions nobody remembers. Most chat services let you delete these only one at a time. Scorch does it in bulk. It covers your own messages, files, and reactions, in the channels you choose, and it shows you exactly what it found before it touches anything.

This first release supports Slack.

### Ugly, but it works

This is an early release, and it looks like one.

It does what it promises. It has been tested at length, including against a real, disposable Slack workspace, and the safety rules are built in rather than bolted on. Nothing changes until you have seen the plan and typed `DELETE`. Channels you protect stay protected, and Scorch stops rather than guesses when the service gives it incomplete answers.

It is not pretty. Parts of the code are more complicated than they need to be, the test suite is bloated, and a lot will be reshuffled before v1.0.0. Scorch was written with large language models as a tool, under one person's direction and review, and nobody has audited it independently yet. Deletion cannot be undone, so try it on a channel you do not care about first.

### Get started

The [README](README.md) has the install command and walks you through a first cleanup. The archives attached to the [release](https://github.com/WhiteEyeDoll/scorch/releases/tag/v0.1.0) can be [verified](docs/packaging.md#verify-a-release).

### Tell me how it went

Bug reports and rough edges are welcome as [issues](https://github.com/WhiteEyeDoll/scorch/issues). Report anything security-related privately, as the [security policy](SECURITY.md) explains, and never include tokens or real messages.
