# CLI reference

[README](../README.md) · [Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [Python library](library.md)

Every command, option, and report field. For a guided start read the [README](../README.md#your-first-cleanup); for error codes and recovery read the [troubleshooting guide](troubleshooting.md).

## Command layout

```text
scorch [ROOT OPTIONS] COMMAND [SUBCOMMAND] [COMMAND OPTIONS]
```

Root options select the configuration, workspace, and output style and go before the command. `-h` or `--help` after any command or subcommand shows its options. From a source checkout, prefix commands with `uv run`; `python -m scorch` also works. For example, preview deleting the messages of workspace `work` older than 30 days, as JSON:

```sh
scorch --workspace work --output-format json messages delete --older-than 30d --preview
```

Show what Slack's provider offers:

```sh
scorch providers slack
```

### Root options

| Option                              | Default                   | Purpose                                                                                                                                     |
| ----------------------------------- | ------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `--config-dir DIR`                  | `~/.config/scorch`        | Use another [configuration directory](configuration.md#the-configuration-directory); `$XDG_CONFIG_HOME/scorch` when that variable is an absolute path |
| `--workspace ALIAS`, `-w ALIAS`     | The saved `default`       | Select the workspace by the alias you gave it; needed when several are saved and none is the default                                       |
| `--timeout SECONDS`                 | The saved timeout         | Wait this long for one request, for this run only; never saved (use `config set timeout` to save one)                                    |
| `--output-format auto\|table\|json` | `auto`                    | `table` for people, `json` for programs, `auto` picks `table` only when both input and output are a terminal                                 |
| `--theme auto\|dark\|light`         | The saved `theme`, else `auto` | Colours for a dark or a light terminal background; `auto` reads `COLORFGBG`, see [colours](#colours) |
| `--no-colour`, `--no-color`         | Automatic detection                         | Turn colours off; `NO_COLOR=1` does the same. `--colour`/`--color` turns detection back on (the last flag wins) without forcing colour       |
| `--no-pager`                        | Off                       | Print a long plan's tables straight through instead of offering them in the pager ([paging](#long-plans-in-the-pager)) |
| `--debug`                           | Off                       | Trace each request and where an unexpected error happened, on standard error ([debug trace](#debug-trace)); refused in JSON mode without `--debug-file` |
| `--debug-file PATH`                 | None                      | Write the debug trace to `PATH` instead, owner-only; turns `--debug` on and works in every output mode                                      |
| `--version`                         | —                         | Print the installed version and exit; reads nothing                                                                                        |
| `--install-completion`, `--show-completion` | —                 | Install, or print, tab completion for the current shell; left out of `--help`, see [shell completion](packaging.md#shell-completion)       |

A workspace is selected by its alias alone: an alias is saved under one provider only, which the workspace keeps. Without `--workspace`, a command uses the saved default workspace (`config set default ALIAS`), or else the only workspace saved; a default no longer saved is refused with `invalid_configuration`.

### Environment variables

Some options can also be set with a variable, which is convenient for [scheduled runs](systemd.md). A flag on the command line always wins over its variable, and `--help` lists each option's variable.

| Variable                                                        | Same as                                                |
| --------------------------------------------------------------- | ------------------------------------------------------ |
| `SCORCH_CONFIG_DIR`                                             | `--config-dir`                                         |
| `SCORCH_WORKSPACE`                                              | `--workspace`                                          |
| `SCORCH_TIMEOUT`                                                | `--timeout`                                            |
| `SCORCH_OUTPUT_FORMAT`                                          | `--output-format`                                      |
| `SCORCH_THEME`                                                  | `--theme`                                              |
| `SCORCH_DEBUG`, `SCORCH_DEBUG_FILE`                             | `--debug` (`1`, `true`, `yes`, or `on`), `--debug-file` |
| `SCORCH_BEFORE`, `SCORCH_AFTER`, `SCORCH_OLDER_THAN`, `SCORCH_NEWER_THAN` | `--before`, `--after`, `--older-than`, `--newer-than` |
| `SCORCH_MAX_MESSAGES`, `SCORCH_MAX_FILES`, `SCORCH_MAX_REACTIONS` | `--max-messages`, `--max-files`, `--max-reactions`   |
| `SCORCH_VERBOSE`                                                | `--verbose` (`1`, `true`, `yes`, or `on`)              |

Variables combine with flags as the flags would: `SCORCH_OLDER_THAN` together with `--before` is refused, for example, as is `SCORCH_NEWER_THAN` with `--after`. An invalid value is refused like an invalid flag, naming the variable it came from but without repeating the value, as in `--timeout from SCORCH_TIMEOUT must be a finite positive number.` A variable that is set but empty, as `SCORCH_OLDER_THAN="$RETENTION"` leaves it when `RETENTION` is unset, is refused by every command that takes its option, root options by every command, instead of read as unset, so a timer never runs without the limit it was given; unset a variable you do not want. A command without the option ignores the variable, empty or not, as `config list` ignores `SCORCH_OLDER_THAN`. `--help` and `--version` on `scorch` itself still answer. `NO_COLOR` keeps its usual meaning: empty counts as unset.

Nothing that changes data has a variable. A change is a subcommand, such as `messages delete`, and the subcommand, `--preview`, `--redact-on-failure`, `--delete-on-failure`, and `--no-confirm` only work on the command line, so a variable left in an environment can never turn a preview into a change. `--include`, `--exclude`, `--scheduled`, `--orphaned`, `--whole-files`, and `--scan` have no variable either: what a run covers lives in `config.yaml`. Nor does `--all-dates`: a run whose limit variable is missing is refused instead of covering every date. Credentials are never read from the environment.

### Commands

| Command        | Does                                                                              | Changes anything?                                    |
| -------------- | --------------------------------------------------------------------------------- | ---------------------------------------------------- |
| `providers`    | Lists the installed providers, or shows what one offers: sign-in methods, channel syntax, cleanups, limits, and examples | Nothing                                              |
| `auth login`, `auth reset` | Sign in with one of the provider's sign-in methods and save verified credentials, or start over | `credentials.yaml` and the keychain; `config.yaml` for a new workspace |
| `auth check`   | Verifies the saved credentials                                                    | Nothing                                              |
| `config`       | Saves a workspace's channels, exclusions, and credential store, and the timeout every workspace shares; works offline | `config.yaml`; `pins.yaml` when it removes pinned entries; `credentials.yaml` and the keychain with `set credential-store` |
| `config get`, `config show`, `config list` | Print one setting, show one workspace's saved settings, or list the saved workspaces | Nothing                                              |
| `pin`          | Records the channel ID behind each saved name                                     | `pins.yaml`, after confirmation                      |
| `messages delete`, `messages redact` | Deletes your messages, or replaces their text with a marker | Messages, after `DELETE` or `REDACT`, or `--no-confirm`     |
| `files delete` | Deletes your uploads, or takes them out of the selected channels                  | Files, after `DELETE` or `--no-confirm`                     |
| `reactions remove` | Removes your emoji reactions                                                  | Reactions, after `REMOVE` or `--no-confirm`                 |

With `--preview`, each cleanup subcommand only shows its plan and changes nothing. `messages`, `files`, and `reactions` on their own show their help, as `--help` does, with exit status `0`; so does `scorch` with no arguments.

### Command help

The help of every command describes its options the same way for every provider; a channel option takes a `REFERENCE` in the provider's syntax. What differs by provider, its channel syntax, sign-in methods, limits, and examples, is in [`providers`](#providers), and the help of `auth`, `config`, and the cleanup commands ends with the installed providers and the command that shows one's. Help is offline: it never reads the configuration or credentials, and stays human-readable even with `--output-format json`.

## providers

`providers` lists the installed providers, each with its sign-in methods and the cleanups it offers. `providers NAME` shows one provider's sign-in methods, the default marked, its cleanups and the changes each can make, its channel syntax and how exclusions combine with it, its limits, such as Slack's slow reaction scan, and a few examples of the usual run: each previews one of its cleanups, in turn, and the same command without `--preview` makes the change, asking first.

```sh
scorch providers slack
```

What a provider offers is read from what it registered, without signing in: a cleanup is offered when the provider can list its items, which a preview needs, and a provider that cannot change them only previews. An unknown provider is a `usage_error` naming the installed ones. The examples are read-only previews with the placeholder alias `work`; running one still needs a configured, signed-in workspace. In JSON, `providers` prints `{"version": 1, "providers": [{"name", "sign_in", "cleanups"}]}`, and `providers NAME` prints `version`, `name`, `display_name`, `sign_in` (`name`, `summary`, `default`, and `no_browser`, which is true for a method that takes `--no-browser`), `cleanups` (`subject` and its `changes`, as capabilities such as `message_delete`), `selectors` (`literals`, `patterns`, `sets`), `limits` (strings), and `examples` (`description`, `command` after `scorch`).

## auth

`auth` signs in to a workspace with one of its provider's sign-in methods, starts over, or checks the saved sign-in. Each provider offers its own methods: `scorch providers NAME` lists one provider's, with what each is. Each provider's sign-in guide, listed under [providers](providers/README.md), explains its methods. `auth` on its own shows its help.

| Command        | Effect                                                                                                           |
| -------------- | ---------------------------------------------------------------------------------------------------------------- |
| `auth login`   | Sign in, with the provider's first method unless `--method` names another                                         |
| `auth reset`   | Sign in from nothing: ignore the saved credentials (an approval in the browser keeps its app settings), and let the alias switch to another account |
| `auth check`   | Verify the saved credentials and show the account they belong to; asks nothing, renews and writes nothing        |

| Option of `login` and `reset` | Effect |
| ----------------------------- | ------ |
| `--provider NAME`             | A new workspace's provider, such as `slack`; a saved workspace keeps its own. `scorch providers` lists the installed ones |
| `--method METHOD`             | The sign-in method, such as Slack's `browser-session`; the default is the provider's first, such as Slack's `app` or Zulip's `api-key` |
| `--no-browser`                | For a method approved in the browser that allows it, such as Slack's `app`: Scorch prints the approval link, you approve on any device, and paste back the address the browser ends on. Offered only when one of the provider's methods allows it: the provider `--provider` names, else the saved workspace's; `auth login --help` without `--provider` does not show it, and `scorch providers NAME` says which methods take it |
| `--FIELD VALUE`               | A value the method would ask for, such as Slack's `--client-id` or Zulip's `--site` and `--email`: one option per value that is not secret, named after the provider's key with hyphens. `auth login --provider NAME --help` lists them in a panel per method; a value the chosen method does not take is refused with `invalid_options` |
| `--secrets-stdin`             | Read the method's secret values, such as Zulip's API key, from standard input, one per line in the order the help names them by their labels, instead of asking. Secrets have no option of their own, which would leave them in the shell's history and the process list. When standard input is a terminal, each secret is asked for at a prompt that hides what you type, and Enter keeps no saved one; in JSON mode at a terminal the command fails with `input_required`, so redirect standard input. Offered only when one of the provider's methods has a secret |

A method is approved in the browser and then renews itself, or takes values you type, which are saved as they are and never renewed. While Scorch waits for an approval in the browser, a line on a terminal says so and counts down the time left before it gives up; Ctrl-C stops waiting. `login` and `reset` take a saved workspace's provider from `config.yaml`; for a new workspace, `--provider NAME` after `login` or `reset` names it, and without it a terminal asks unless only one provider is installed. A saved workspace keeps its provider: another one is refused with `invalid_configuration`. A method the provider does not offer, `--no-browser` with one of its methods that cannot use it, or `--secrets-stdin` with one that has no secret, is refused with `invalid_options` before any prompt.

Signing in asks only for what was not given: the workspace without `--workspace`, a new workspace's provider without `--provider`, and each value without its option or `--secrets-stdin`, Enter keeping a saved one. Where Scorch cannot ask, in JSON output mode or without a terminal (as with `--secrets-stdin`), only the values given count, never the saved ones: a missing one, or an approval in the browser, fails with `input_required` before anything is sent, naming what to give instead: `--workspace`, `--provider`, the value's option, `--secrets-stdin` for a secret, or, for an approval, a terminal or a method that needs none. For example, to sign in to a new Zulip workspace with the API key in a file:

```sh
scorch --workspace work auth login --provider zulip --site https://chat.example.com --email me@example.com --secrets-stdin < api-key.txt
```

`auth login` comes first for a new workspace: once the credentials are verified and saved, it adds the workspace to `config.yaml` with no channels chosen, and its summary suggests `config` next. A failed sign-in adds nothing, and signing in again never changes the saved lists. For an existing workspace it changes nothing in `config.yaml`. `auth check` asks nothing, anywhere. Because `auth check` renews nothing, an expired token from a sign-in that renews, such as a Slack app's, fails it with `authentication_failed` and the provider's own code in `provider_code` (Slack: `token_expired`); the next command renews the token, so sign in again only if that fails.

`auth` saves the credentials only after the service has confirmed them, and records the method that made them and the user and workspace they belong to. From then on every command compares that record with the account the credentials sign in as and stops with `identity_mismatch` if they differ. `auth login` refuses a sign-in for another account than the recorded one, for example the wrong workspace approved in a browser, and saves nothing; switching an alias to another account takes `auth reset`. The recorded account stays in `credentials.yaml` even for the keychain store, so this holds when the keychain entry cannot be read, as in a directory copied to another machine. Signing in with another method replaces the saved sign-in: nothing of the old one stays but an approval's app settings, such as a Slack app's client ID. A saved sign-in whose method the provider does not offer, as every sign-in saved before Scorch v0.2.0, stops the next command with a request to sign in again.

## config

`config` saves two kinds of settings, each named by a key: a workspace's own, for the workspace `--workspace` selects, and settings every workspace shares, which take no workspace. A bare `config` asks which channels to add to the workspace.

### Workspace settings

`include` and `exclude` are the workspace's lists, and `credential-store` where its credentials live.

| Subcommand | Effect |
| --- | --- |
| `config` | Shows each saved list and asks for entries to add, one reference per answer, asking again until an empty answer; a reference may hold commas, such as Zulip's `dm:10,12`. Enter alone adds none. Before the prompts it prints a one-line reminder of the provider's channel syntax. It needs a terminal and table mode: in JSON mode, or without a terminal, it fails with `input_required` and writes nothing |
| `config add include\|exclude REFERENCE...` | Add entries to the saved list; repeats and surrounding spaces are dropped |
| `config remove include\|exclude REFERENCE...` | Remove entries exactly as saved; removing one that is not saved fails and writes nothing |
| `config clear include\|exclude` | Remove every entry. A change may not leave a workspace that has inclusions without any, so clearing `include` is refused; `set include` replaces them |
| `config set include\|exclude REFERENCE...` | Replace the saved list with these entries |
| `config set credential-store auto\|keychain\|file` | Choose where credentials live and move saved ones there; see [credential storage](configuration.md#credential-storage) |
| `config get include\|exclude\|credential-store` | Print one setting: a list's entries one per line, or the credential store; asks nothing and writes nothing. In JSON, `{"key", "value"}` |
| `config show` | Show the workspace's saved inclusions and exclusions, and in JSON its credential store setting; asks nothing, writes nothing, and never creates a workspace. `auth check` reports where the credentials are |
| `config list` | List the saved workspaces in file order, with each one's saved inclusions and exclusions and where its credentials are; asks nothing, writes nothing, and contacts nothing. `--workspace`, when given, keeps only the workspace it names. The default is marked, in JSON `default: true`. Without `config.yaml` the list is empty |

### Shared settings

`timeout` is the request timeout every workspace and provider shares, and `default` the workspace a command uses when none is named. A shared setting takes no workspace: `--workspace` on the command line is refused with `usage_error`, and a workspace chosen in the environment (`SCORCH_WORKSPACE`) is left out of it. Workspace reports, such as `config show`, do not show it.

| Subcommand | Effect |
| --- | --- |
| `config set timeout SECONDS` | Save the request timeout. Without one, requests wait 30 seconds and no timeout is written |
| `config unset timeout` | Remove the saved timeout, so requests wait 30 seconds |
| `config set default ALIAS` | Use this saved workspace when none is named; an alias not saved is refused, and `config list` lists the saved ones |
| `config unset default` | Remove the default, so a command needs `--workspace` when several are saved |
| `config get default` | Print the default's alias, or nothing; in JSON `{"key", "value"}`, with `value: null` when none is saved |
| `config get timeout` | Print the timeout in seconds; in JSON `{"key", "value"}`, with `default: true` when nothing is saved |

A root `--timeout` applies to one run only and is never saved.

### Changes

A change that removes saved exclusions, by `remove`, `clear`, or `set`, names them exactly as they were saved: the panel's `Unprotected` row and the JSON `removed_exclusions` list. Only those three remove an exclusion; a bare `config` only adds. `config` changes only a saved workspace, which `auth login` adds; a workspace not saved is refused with `invalid_configuration`. A change that would leave a workspace that has inclusions without any is refused. A workspace without inclusions, as `auth login` adds it, may take exclusions or a credential store first, but a cleanup refuses it until one is added, such as with `scorch --workspace work config add include general`. `config` writes `config.yaml` when anything in it changes, leaving it untouched otherwise and reporting `unchanged` when the change changed nothing at all, and removes from `pins.yaml` the pins of entries it removed (its summary and the JSON `dropped_pins` count say how many); it never adds a pin. It reads `credentials.yaml` and `pins.yaml` before it saves anything, so a file it cannot use stops it before `config.yaml` changes. It checks only the shape of the lists; channel names, syntax, and access are checked when a cleanup command resolves them. [Shell completion](packaging.md#shell-completion) completes the keys, and for `remove` the entries saved in `config.yaml`.

See [configuration](configuration.md) for the file format, exclusions, and channel syntax.

## pin

| Option  | Effect                                                               |
| ------- | -------------------------------------------------------------------- |
| `--no-confirm` | Write the pins without asking; required to write in JSON output mode |

`pin` signs in, looks up every saved name and ID in `include` and `exclude` in one pass, and shows what it would store in `pins.yaml`: each entry's current name and ID, marked `pinned`, `unchanged`, `renamed` (an existing pin whose channel now has another name; the pin is kept), `dynamic` (a set or pattern, which is looked up on every run), or `dropped` (a pin for an entry no longer saved, or from another workspace). Existing pins are looked up by their ID. For a renamed channel, `pin` asks you to save the new name with `config` and run `pin` again; see [when a pinned channel is renamed](configuration.md#when-a-pinned-channel-is-renamed). A workspace with only dynamic entries is still recorded, so later runs know `pin` has checked it. When anything would change, it then asks `Write these pins to pins.yaml? [y/N]`; otherwise it reports `unchanged`. It changes nothing in the service or in `config.yaml`; see [pinned channels](configuration.md#pinned-channels).

While the lookup runs, a progress line shows how far it has come and any rate-limit wait, as during a cleanup; JSON output mode shows nothing.

`pin` stops without writing when a pinned ID now belongs to a different channel, or when the saved lists changed while it was looking them up, for example because another command saved an exclusion; run it again in that case. In JSON output mode, the default without a terminal, it reports `"status": "previewed"` and writes nothing unless `--no-confirm` is given. With `--output-format table` but no terminal, it fails with `confirmation_required` before signing in unless `--no-confirm` is given.

## Cleanup commands

Each cleanup command has subcommands that change what their plan holds: `messages delete` and `messages redact`, `files delete`, and `reactions remove`. Each shows the plan and asks you to type its name in capitals first, such as `DELETE` ([confirmation](#preview-and-confirmation)). With `--preview`, it shows the same plan and changes nothing, so the preview of a command is that command with `--preview` added, fallback flags included. The command on its own shows its help. A preview, which changes nothing:

```sh
scorch messages delete --older-than 30d --preview
```

The same run as a change, which asks you to type `DELETE`:

```sh
scorch messages delete --older-than 30d
```

`--preview` cannot be combined with `--no-confirm`. A preview records a cap in its report but is not stopped by it. A table preview with something to change ends with the command that makes the change, which is the command line as you typed it without `--preview`, on a line of its own so it can be copied whole. Each subcommand checks its options before Scorch signs in, and an option of another subcommand, such as `--delete-on-failure` on `messages delete`, is a usage error.

## messages

`messages delete` and `messages redact` take these options; one that only one of them takes says which.

| Option                  | Default           | Effect                                                                                         |
| ----------------------- | ----------------- | ---------------------------------------------------------------------------------------------- |
| `--include REFERENCE`         | Saved `include`   | Clean these instead, for this run; repeat for several. Saved exclusions still apply. Surrounding spaces are removed and repeats dropped, as for saved entries |
| `--exclude REFERENCE` | Saved exclusions | Protect these channels too, for this run; repeat for several                                   |
| `--scheduled only\|also` | Off             | `delete` only: your messages scheduled to be sent in the selected channels and not sent yet: `only` those, instead of the messages you sent, or `also` those as well ([scheduled messages](#scheduled-messages)) |
| `--before DATE\|TIME`   | No upper limit    | Only messages from before this UTC date or this time; the date or time itself is excluded      |
| `--after DATE\|TIME`    | No lower limit    | Only messages from after this UTC date or this time; the date or time itself is excluded       |
| `--older-than DURATION` | No upper limit    | Only messages older than `24h`, `30d`, `4w`, `6m`, `1y`, and so on; cannot be combined with `--before` |
| `--newer-than DURATION` | No lower limit    | Only messages newer than a duration written as for `--older-than`, such as `2h`; cannot be combined with `--after` |
| `--all-dates`           | Off               | Messages of every date; a run needs this or at least one of the four limits ([dates](#dates)) |
| `--redact-on-failure`   | Off               | `delete` only: redact a message whose deletion the service refuses, or that it lets you edit but not delete |
| `--delete-on-failure`   | Off               | `redact` only: permanently delete a message the service refuses to edit, or lets you delete but not edit |
| `--preview`             | Off               | Show the plan and change nothing; cannot be combined with `--no-confirm`                       |
| `--max-messages COUNT`  | No cap            | Change nothing if more than `COUNT` messages qualify (`plan_too_large`); a preview only records the cap |
| `--no-confirm`          | Off               | Skip typing the subcommand's name, such as `DELETE`, to confirm                               |
| `--verbose`, `-v`       | Off               | Show the messages' text in the plan and while working                                          |

`--after` or `--newer-than` works with `--before` or `--older-than` but must be the earlier limit: `--newer-than 30d --older-than 7d` covers what you sent between 30 and 7 days ago.

A message qualifies when you wrote it, it is in one of the selected channels, it falls inside the date limits, and the service reports it as an ordinary message. Thread replies qualify like any other message. System notices such as "joined the channel", messages posted by bots or apps, and hidden records do not qualify; the plan counts them as `ineligible`.

### Scheduled messages

`messages delete --scheduled only` deletes the messages you scheduled to be sent later and have not sent yet, instead of the messages you sent; `--scheduled also` deletes both. A scheduled message qualifies when it is to be sent to one of the selected channels, after exclusions, and its send time falls inside the date limits; `--all-dates` covers every send time. The plan counts the scheduled messages apart (`scheduled`), and the table marks each one. A scheduled message is only ever deleted: with `--scheduled also`, `--redact-on-failure` applies to the sent messages only, as the plan's Action row says; `--scheduled only` refuses it with `invalid_options`, and `messages redact` does not take the option. Scheduled messages are deleted first, the soonest to be sent first, so none is sent while it waits for the sent ones. One no longer scheduled since the preview, sent or deleted, fails as `item_unverifiable`, because it may have been sent, and one now to be sent to another conversation or at another time is refused and left as it is. Drafts are never deleted. A provider that cannot read or delete scheduled messages refuses the option before any channel is read (`refused_before_change`); [each provider's page](providers/README.md) says whether it can.

## files

`files delete` takes these options.

| Option                                | Default           | Effect                                                                                     |
| ------------------------------------- | ----------------- | ------------------------------------------------------------------------------------------ |
| `--include REFERENCE`                       | Saved `include`   | Look in these instead, for this run; saved exclusions still apply                         |
| `--exclude REFERENCE`               | Saved exclusions | Protect these channels too, for this run                                                   |
| `--orphaned only\|also`              | Off               | Your uploads shared in no channel you can see: `only` those, instead of the selected channels' files, or `also` those as well |
| `--before`, `--after`, `--older-than`, `--newer-than` | No limits         | Date limits on the upload time, as for `messages`                                          |
| `--all-dates`                         | Off               | Files of every date; a run needs this or a date limit                                      |
| `--whole-files`                       | Off               | Delete a file whole even when it is also shared beyond the selected channels, unless an excluded channel holds it or a message of yours not sent yet is to be sent there with it, instead of only taking it out of the selected channels |
| `--preview`                           | Off               | Show the plan and change nothing; cannot be combined with `--no-confirm`                   |
| `--max-files COUNT`                       | No cap            | Change nothing if the plan has more than `COUNT` items, files to delete and shares to take out together (`plan_too_large`); a preview only records the cap |
| `--no-confirm`                               | Off               | Skip the typed confirmation                                                               |
| `--verbose`, `-v`                     | Off               | Show file names and titles in the plan and while working                                   |

Deleting a file removes it from every conversation it is shared in. `files delete` therefore deletes a file only when every share the service reports is inside the selected channels. A file also shared elsewhere is instead taken out of the selected channels and kept wherever else it is shared: each message of yours that shares it there is edited to drop it, keeping its text, and a message that holds nothing but the file is deleted. Each such share is an item of its own in the plan (`shares_to_remove`) and in the result (`removed`, shown as "Taken out of channels"). A share cannot be taken out when someone else's message holds it, or one of yours the provider found Scorch cannot edit, such as a link preview of another message (Slack); the plan notes the files that stay in a chosen channel that way (`kept_in_channels`). A service that cannot take a file out of one conversation skips such a file and counts it as `shared_elsewhere`. With `--whole-files`, a file also shared elsewhere is deleted whole instead, unless an excluded channel holds it: your exclusions keep protecting their channels, so such a file is still only taken out of the chosen ones. The plan counts the files deleted beyond the chosen channels (`shared_beyond`), and the `DELETE` prompt repeats both counts. A file also linked from a message of yours not sent yet, such as a scheduled message, counts as shared beyond the chosen channels, because Scorch cannot take it out of such a message: it is only taken out of the chosen channels, and with `--whole-files` it is deleted whole, its links there left pointing at nothing; the plan counts such files (`unsent_shares`), and the `DELETE` prompt repeats the count. Where the provider knows the conversation such a message is to be sent to, as Zulip does for a scheduled message or a draft with a recipient, a message to be sent to an excluded channel protects the file there as a share there would, so `--whole-files` only takes it out of the chosen channels. Whether a provider can read those messages, and which, is on [its page](providers/README.md). Right before deleting each file, or taking it out, Scorch reads it again; a file shared somewhere new since the preview is not deleted and is reported as failed with `file_changed`. A service may not report every share: Slack, for one, reports shares in private conversations only where you are a member ([files in Slack](providers/slack/cleanup.md#files)). A share it does not report is simply missing, with nothing to say that it is: a file shared only there looks orphaned, and a file shared there and in your channels looks shared only in your channels. Deleting such a file removes it from that conversation too, for everyone still in it. Scorch cannot detect this, so the provider declares it as a limitation: every file plan and report with something to delete says so (in JSON, in `limitations`), and the `DELETE` prompt repeats it. If files you want to keep may be shared in private conversations you are not a member of, protect them by date limits or review the plan with `--verbose`.

A service may instead report that a file has shares without saying where, as Zulip does for links in messages you cannot see. Your files are yours to delete, so such a file is not skipped: the plan counts the files that have such hidden shares, says deleting them removes them there too, and the `DELETE` prompt repeats it. With `--verbose`, each file's channels end with how many shares are where you cannot see. A file with more hidden shares right before deletion than the preview showed is not deleted and is reported as failed with `file_changed`.

`--orphaned only` finds your uploads that the service reports no share you can see for: those whose messages are gone, and those never shared at all, which a service may list the same way (Slack does). A service that counts shares it does not place, as Zulip does for links in messages you cannot see, lists such an upload here too: it is yours to delete, and the plan counts its hidden shares and warns about them. An upload linked from a message of yours not sent yet that the provider reads is never orphaned. Review the preview before deleting. It needs no channels and cannot be combined with `--include`, `--exclude`, or `--whole-files`. `--orphaned also` adds those uploads to a channel run instead: the channels' files under the usual rule, plus your files shared nowhere, from the whole workspace, since they belong to no channel. It needs the channels as any `files` run does, and the Scope row counts both parts, such as `17 eligible files · 12 in 3 channels · 5 orphaned`. A date limit narrows the orphaned part too. Placeholders for deleted files, links to files hosted elsewhere, and files whose complete share list the service does not return are counted as `ineligible`.

## reactions

`reactions remove` takes these options.

| Option                                | Default           | Effect                                                                                    |
| ------------------------------------- | ----------------- | ----------------------------------------------------------------------------------------- |
| `--include REFERENCE`                       | Saved `include`   | Look in these instead, for this run; saved exclusions still apply                        |
| `--exclude REFERENCE`               | Saved exclusions | Protect these channels too, for this run                                                  |
| `--scan`                              | Off               | Read the channels' history within the date limits instead of the service's reaction index |
| `--before`, `--after`, `--older-than`, `--newer-than` | No limits         | Date limits on the time of the message you reacted to                                     |
| `--all-dates`                         | Off               | Reactions on messages of every date; a run needs this or a date limit                     |
| `--preview`                           | Off               | Show the plan and change nothing; cannot be combined with `--no-confirm`                  |
| `--max-reactions COUNT`                   | No cap            | Change nothing if more than `COUNT` reactions qualify (`plan_too_large`); a preview only records the cap |
| `--no-confirm`                               | Off               | Skip the typed confirmation                                                              |
| `--verbose`, `-v`                     | Off               | Show the text of the messages you reacted to, in the plan and while working               |

Removing a reaction never changes the message. Date limits apply to the time of the message, because a service may not record when a reaction was added (Slack does not).

Scorch normally reads the service's index of your reactions. Where the provider has none, or the credentials cannot use it, or with `--scan`, Scorch reads each selected channel's history within the date limits instead, says so once on screen, shows its progress, and marks the report with `"scanned": true`. A scan reads every selected channel, so a wide set can take a long time; narrow the channels and the dates. A provider may need at least one date limit for a scan and miss some replies, as Slack's does: it finds replies only in threads whose first message is inside the limits, and with `--after` the plan notes that reactions on replies in older threads are not covered, so widen `--after` to reach them. Each provider's cleanup guide, listed under [providers](providers/README.md), says when its index is used.

## Dates

- `--before` and `--after` take a real date written `YYYY-MM-DD`, read as a UTC calendar day whatever your local time zone, and both exclude the day they name. `--after 2025-01-01 --before 2025-01-03` selects January 2 only: from `2025-01-02T00:00:00Z`, included, until `2025-01-03T00:00:00Z`, excluded. The preview shows this interval in its Dates row.
- They also take a time: the date, `T`, then `HH:MM` with optional `:SS`, such as `2025-03-14T13:00` or `2025-03-14T13:00:30`. A time is UTC unless it ends in `Z` (also UTC) or an offset written `+HH:MM` or `-HH:MM`, so `2025-03-14T13:00+02:00` is 11:00 UTC. A time excludes only itself: `--after 2025-03-14T13:00` starts just after 13:00:00 UTC, and `--before 2025-03-14T17:00` ends just before 17:00:00 UTC. The preview's Dates row shows the limits in UTC, to the minute, or to the second when they have seconds, and the JSON report exactly: `--after 2025-03-14T13:00+02:00` is shown as `From 2025-03-14 11:00 UTC`. Dates and times can be mixed, and a time works with `--older-than` as `--after` does, and with `--newer-than` as `--before` does.
- Only those forms are accepted. A space instead of `T`, hours without minutes, fractions of a second, `24:00`, offsets such as `+02` or `+0200`, and time zone names such as `Europe/Helsinki` are refused, as is a time that UTC cannot represent.
- `--older-than` and `--newer-than` take a whole number followed by `h` (hours), `d` (days), `w` (weeks), `m` (months), or `y` (years). Hours, days, and weeks are fixed lengths: a day is 24 hours and a week 7 days, so `30d` is exactly 720 hours. Months and years follow the calendar from the current UTC time: `6m` on 15 August at 10:00 is 15 February at 10:00, and `1y` is the same date a year earlier. When the earlier month is too short for the day, neither limit selects more than the duration: `--older-than` uses that month's last day, so `1m` on 31 March ends at the same time on the last day of February and `1y` on 29 February at 28 February, while `--newer-than` starts at midnight on the first of the next month, so `1m` on 31 March starts just after 1 March 00:00. `12m` and `1y` are the same. `m` is months, not minutes. Fractions, zero, and negative numbers are rejected.
- `--older-than` sets the end and `--newer-than` the start, each a cutoff that far back from now: `--newer-than 2h` covers what you sent in the last two hours. Scorch computes both cutoffs from one moment, before signing in, and keeps them for the whole run. An item exactly at a limit is left alone.
- A service's search may lag behind what was just sent, so a run straight after sending, such as `--newer-than 1h`, can miss the newest items; run it again a few minutes later. Each provider's cleanup guide, listed under [providers](providers/README.md), says whether its search lags.
- Every run, a preview included, names its dates: at least one of the four limits, or `--all-dates` for every date. A run with neither is refused, so a run never covers every date because a limit was forgotten or the variable holding it went missing. `--all-dates` has no variable for the same reason, and cannot be combined with a limit.
- A malformed date, time, or duration, or `--after 9999-12-31`, is a `usage_error`. No dates, `--all-dates` together with a limit, `--before` together with `--older-than`, `--after` together with `--newer-than`, limits that leave no time between them (such as `--after 2025-01-01 --before 2025-01-02`), or a cutoff outside the supported range are `invalid_dates`. Both exit with status `2` before Scorch signs in.

## Preview and confirmation

Every cleanup command first shows a plan in four parts:

- **Who and where:** the local configuration alias, and the workspace and user the service reports, with their IDs. When a name or email is not available, the ID is shown instead. When the service lets the account delete what other people wrote, as it does for administrators, the notes say so, and the confirmation prompt repeats it: Scorch still changes only what the service reports as yours, but the service would not refuse a mistake.
- **What you asked for:** the date limits, the inclusions, and the exclusions. Each list is one line that counts its entries by kind, only for the kinds it has, such as `15 entries · 11 pinned, 1 by name, 1 ID, 1 set, 1 pattern`: `pinned`, saved entries that `pin` keeps, as the channel ID it pinned; `by name`, channel names looked up as written; `ID`; `set`; and `pattern`. An `--include` entry is never pinned: it counts under its kind as written. A provider that cannot pin does not classify entries, and its lists count them `as written`. The entries themselves are not listed, because a set or a long list would push the scope off the screen; `config get include` lists the saved ones, and the channel table names the one that selected each channel. When an entry is looked up by name, a line below the lists says `By name entries follow renames · scorch pin keeps them`.
- **What was found:** how many items qualify, the dates they span, the total size for files, and notes such as how many of your messages were not eligible. Each limitation the provider declares appears only on plans it concerns, such as a note about deleted messages only on a plan that deletes.
- **What will happen:** shown only before a change. It names the action, and for redaction it adds the marker text and the warning that redaction is not erasure.

Below the summary, the channel table lists each selected channel with something to change: its name, ID, type, the inclusion that selected it, and number of qualifying items. The `Selected by` column words the inclusion by its kind, muted, before its selector: `pinned · general` for a saved entry `pin` keeps, `by name` or `ID` for an entry that names the channel the row already shows, `set · set:all`, `pattern · project-*`, or the entry as written for a provider that does not classify its entries. A channel several inclusions select shows the first of them, in the order the list gives them. The column is there only when the provider says which inclusion selected each channel, and JSON never holds it, since it would repeat the references as typed. Channels with nothing to change are left out, because a set can select hundreds of them. The summary's Scope row counts both, such as `322 eligible messages in 40 of 577 channels`, and the JSON report's `channels` lists every selected channel. A direct message shows the other member's name, such as `DM with Bo Example`, and a group direct message the other members', such as `Group DM with Ann, Bo`, when the provider gives them; the JSON report names every channel by its ID only, so saved reports hold no channel names and no other people's names. A pinned channel whose saved name is out of date shows as `current-name (pinned as saved-name)`, and the notes ask for the saved name to be corrected. With `--verbose`, a second table lists the items themselves; IDs and full timestamps stay in the JSON report.

Without `--preview`, a cleanup subcommand, such as `messages delete`, shows the plan and asks you to type the subcommand's name in capitals: `DELETE`, `REDACT`, or `REMOVE`. The prompt names the workspace, as in `Type DELETE to permanently delete these messages in slack/work`, so a run that took the default workspace says which one at the last step. When the prompt comes three minutes or more after the plan was found, as after paging through a long plan, it starts by saying how old the plan is, such as `Planned 4 min ago; nothing has been found again`: the plan is not refreshed, and the change covers what it shows. Anything else cancels and changes nothing, `DELETE` for a redaction included. The word counts only when typed after the prompt appears: on a terminal that can discard input not yet read, as on Linux and macOS, Scorch discards anything typed while the plan was being found or shown, so an answer typed ahead never confirms a plan you had not seen. When nothing qualifies there is nothing to confirm: Scorch prints the plan with the note `Nothing to change`, asks nothing, and exits with status `0`; the JSON report has `mode: "apply"` and no `result`. The channels and items in that plan are exactly what the run touches; sets and patterns are not expanded again after you confirm. Each invocation builds a new plan, so a preview from earlier is not a reservation.

While Scorch works, a progress line shows the count and the elapsed time, and beneath them the outcomes so far on the left and, at the right edge, what Scorch is doing, or a rate-limit wait in its place, such as `Rate limited · 12s`, so nothing moves when a wait starts or ends. After the first Ctrl-C it says that Scorch is stopping while the run ends; the outcomes so far are kept. It disappears at the end and leaves one result panel. Its title says whether the run finished (`✓ Finished`), finished with failures (`✗ Finished with failures`), stopped early after an error (`⚠ Stopped before finishing`), or was interrupted (`⚠ Interrupted before finishing`), and its bottom edge the time taken. Inside, one line counts the outcomes that happened, leaving out any of zero: deleted (or removed), redacted, taken out of channels, already gone, failed, and not attempted, of how many were eligible, such as `Deleted 221 · Failed 1 · Not attempted 816 · of 1,038 eligible`. A warning follows when the result cannot vouch for something: how many failed requests have an unknown outcome, whose items may already have changed; that nothing was rolled back, after a run that stopped or was interrupted; and to preview again before retrying. Under "Why they failed", the failures are grouped by reason, most frequent first, in the service's words with the code, for example `110 The workspace's time limit for changing this message has passed (message_too_old)`; when every failure has an unknown outcome for one reason, such as `interrupted`, the warning names that reason instead. A service may not tell members a workspace's time limits for editing or deleting messages, as Slack does not, so a preview cannot know them; this breakdown is where they show. `--verbose` also lists the failed items. Redirected output shows no progress line. Before that, a line says what the run is waiting for: signing in, the OS keychain, which may ask you to unlock it, renewing a sign-in that renews itself, and checking the account. While Scorch looks for what qualifies, a similar line first says it is resolving the channels, then how many it reads, such as `12 channels (2 excluded) · reading…`, then names the step, briefly, since the command already says what it looks for, and counts it: searching in all channels at once (pages), or channel by channel (channels, with the name of the channel being read, such as `4 of 12 channels · general`, or its ID when the service gives no readable name, and beneath it, on a second line kept for the whole loop, the step that channel's read is on, such as confirming its candidates, or a rate-limit wait); reading channel by channel, where the service lists the items directly instead of searching; confirming against history (channels with hits); listing files; or scanning history for reactions. Listing the workspace's channels to find the selected ones shows as listing channels. A step counted in pages or channels shows its count alone, such as `3 pages` when the service gives no total, and the channel's name gets the rest of the line, cut short only when the terminal is too narrow for it; a step counted in candidates or messages also has a bar. It also shows how long a rate-limit wait has left, in place of the step's name outside a channel-by-channel step, so the lines do not jump as steps and waits come and go. With `--verbose`, a table run ends with the time each phase took on standard error, such as `Time by phase: signing in 0.8 s · finding 3.2 s · waiting for you 12.0 s · changing 45.1 s`.

### Long plans in the pager

In table mode on a terminal, when the channel table, and with `--verbose` the item list, would be taller than the screen, Scorch prints the plan's panel and then one line instead of the tables, such as `12 channels and 340 messages to list · Enter to page through them, q to skip`. Enter shows the tables in your pager, `$PAGER`, by default `less -R`, which uses a screen of its own: quitting it returns to the panel. A less of version 600 or later keeps a summary line pinned at the top. `q` skips the tables. Either way the run then goes on as it would have: a preview ends, and a change asks for its typed word, as above. The keypress only chooses what you look at; it never confirms anything. Ctrl-C or Ctrl-D at that line, or Ctrl-C in the pager, cancels the run before the prompt, and nothing is changed; so does a terminal that can be read no more, such as one that was closed. Previews page the same way. `--no-pager`, or `PAGER` set to `cat` or to nothing, prints the tables straight through, as does `--no-confirm`, since a run that asks nothing waits for nothing, and every run in JSON mode, with output or input redirected, or on a terminal that cannot move its cursor (`TERM=dumb`). When the pager cannot start, such as a `PAGER` program that is not installed, Enter prints the tables straight through instead. A pager that keeps the tables on the screen, such as less with `-X` in `LESS`, works as well.

## Redaction

| Command                                 | `action`           | What happens                                                    |
| --------------------------------------- | ------------------ | --------------------------------------------------------------- |
| `messages delete`                       | `delete`           | Delete; nothing is edited                                       |
| `messages redact`                       | `redact`           | Replace the text with the marker; nothing is deleted            |
| `messages delete --redact-on-failure`   | `delete_or_redact` | Delete, and redact only a message whose deletion the service definitively refused, or that it lets you edit but not delete |
| `messages redact --delete-on-failure`   | `redact_or_delete` | Redact, and permanently delete only a message whose edit the service definitively refused (Slack: an edit time limit, an archived channel), or that it lets you delete but not edit |

Add `--preview` to any of them to see its plan; the JSON report records its `action`.

Redaction replaces the text with **`Message content redacted by its author using Scorch.`** and removes the original formatting and attachments. It does not delete files attached to the message, and it cannot reach edit history, exports, retention copies, or other people's quotes and replies. Workspace rules can forbid edits, and a service may refuse them in some places, as Slack does in archived channels. A `messages redact` plan therefore leaves out your messages the provider marks as not editable and says how many (`not_editable`); add `--delete-on-failure` to delete them instead, where the service allows deleting.

Only a message the service lets you both delete and edit gets the first change with its fallback. A message it lets you only delete, or only edit, gets that one change, without a fallback, so no request goes out that the service is known to refuse, and a refusal of it is recorded like any other. After a refused deletion, Scorch redacts only when the service's answer shows that the message was not changed. It never redacts after a timeout, a lost connection, an exhausted rate limit, or a sign-in or permission error. A refused redaction falls back to deleting only with `--delete-on-failure`, and only when the service's answer shows the message was not changed; the plan, its title, and the confirmation prompt then name the permanent deletion. Each redaction writes the current marker, also on a message that an earlier run already redacted.

## Output modes

| `--output-format` | Behaviour                                                                                           |
| ----------------- | --------------------------------------------------------------------------------------------------- |
| `auto` (default)  | `table` when both standard input and standard output are terminals, `json` otherwise                |
| `table`           | Human-readable plan and result; confirmation still needs a terminal unless `--no-confirm` is given         |
| `json`            | One JSON document on standard output; no prompts, no progress, no pager, nothing on standard error, no browser |

Pipes, redirected input or output, and systemd services therefore get JSON automatically: `scorch … | less` receives JSON unless you pass `--output-format table`. Help is always human-readable.

In table mode, a command's result goes to standard output: a preview, the final result of a change, and what `config`, `auth`, or `pin` did. Everything said on the way goes to standard error: status lines, the plan shown before you confirm, prompts, the progress line, notes, and errors. Redirecting standard output therefore keeps the result and still shows the prompts.

In JSON mode, or without a terminal on standard input, a change needs `--no-confirm`, as in `messages delete --no-confirm`. Without it the command fails with `confirmation_required` before signing in, even if the confirmation arrives on standard input. `config` and its subcommands ask nothing in JSON mode. `auth check` asks nothing anywhere, and `auth login` and `auth reset` work there only when they need not ask: the workspace and a new workspace's provider are named, every value is given as an option or with `--secrets-stdin`, and the method is not approved in the browser; otherwise they fail with `input_required`. A bare `config`, which only asks, fails with it in JSON mode or without a terminal.

### Debug trace

`--debug` prints what Scorch did, for a bug report: one line per request a provider sent; for a cleanup, each stage the run reached with the time since the trace started, the scope as counts, each discovery step once, as it starts, by what it counts, and the kind of each discovery note; and, when a command fails with `unexpected_error`, where in Scorch's code it happened. For example, with Slack:

```text
debug: stage discovering at 0.84 s
debug: scope 12 channels, 2 taken out by exclusions
debug: discovery search by pages
debug: request search.messages: 200 in 0.42 s
debug: request search.messages: 429 in 0.08 s, retry after 30 s
debug: request chat.delete: no answer (TimeoutError) after 30.00 s
debug: unexpected RuntimeError
debug:   at scorch/cleanup/_engine.py:120 in _scope
debug:   at code outside Scorch
```

A request line names the provider's method, the HTTP status or the type of the failure, the time it took, and any wait the service asked for; every attempt is its own line, retries included. An error is named by its type, with its causes, and located by file, line, and function in Scorch's own code. A discovery step counted by `pages` is one listing across every selected channel, and one counted by `channels` reads each channel on its own. The trace never holds credentials, URLs or their parameters, answers, exception text, local variables, message text, file names, names of channels or people, or channel and user IDs. The command's own output and exit status are the same with and without it.

In table mode the trace goes to standard error, above the progress line. JSON mode writes nothing to standard error, so there `--debug` needs `--debug-file PATH`, which writes the lines as they happen to a file only you can read, replacing what it held. A `--debug-file` that cannot be opened for writing, or that is a symbolic link, fails with `invalid_options` before the command runs; a trace that later cannot be written stops without failing the command.

### Colours

Table output comes in three palettes. `--theme dark` and `--theme light` choose the one made for a dark or a light background. `auto`, the default, reads the background colour the terminal reports in `COLORFGBG`, as rxvt, Konsole, and some others set it; when that is not set, it keeps text in the terminal's own colour and colours only the accents, with the terminal's ANSI colours, which its theme adapts to its background. Scorch never asks the terminal for its colours. `--theme` beats `SCORCH_THEME`, which beats the `theme` key in [config.yaml](configuration.md#the-configuration-directory), which beats `auto`; help uses only the first two, because it never reads the configuration. `--no-colour` and `NO_COLOR` turn colours off whatever the theme; the layout and bold text stay.

Human output shows control characters and invisible Unicode formatting characters in names and messages as escapes, so they cannot rearrange the terminal; the joiners that hold emoji sequences and some scripts' letters together (U+200C and U+200D) are kept. A character the terminal's encoding cannot show is printed as `?`. JSON keeps the original text.

## JSON report contract

Every JSON document Scorch prints, a report or an error, starts with `"version": 1`, like the configuration files. The version increases only when a change would break a script that reads the documents; a script should check it and refuse a version it does not know.

JSON documents split by purpose. A report of a run or its outcome (plan reports, `pin`, `auth`, `auth check`, and `config` changes, and every error) holds IDs, states, times, codes, and counts, never a channel reference as saved or typed, with one deliberate exception: a `config` change names the exclusions it removed, in `removed_exclusions`, so a script sees exactly which protection went; a query of the configuration (`config show`, `config list`, `config get`) gives your saved references exactly as in `config.yaml`, names, sets, and patterns, because that is what it asks for. No JSON document holds a name the service gave: no channel's current name, no person's or workspace's name, no label; the table shows those. Reports still contain metadata even without `--verbose`: plan reports hold account, channel, and item IDs and times, and setup and pin reports account and channel IDs; protect them: a user and workspace ID tie a report to one person in one organisation, and item times say when they wrote. Keep reports private and never paste one publicly; for a bug report, attach the [debug trace](#debug-trace) instead. No report ever contains credentials. `--verbose` shows message text, file names, and the text of messages you reacted to in the table only: JSON reports never contain them, so a saved or shared report holds identifiers and times, never what people wrote.

### Setup reports

`config`, `auth`, and `auth check` print one object. In table mode they show the same facts, from the same report, in a panel titled `Workspace configured`, `Workspace unchanged` (a `config` change that changed nothing), `Workspace configuration` (`config show`), `Signed in`, or `Sign-in verified`.

| Field                   | Meaning                                                                                                                                     |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `provider`, `workspace` | The provider and the local alias                                                                                                            |
| `status`                | `configured`, `unchanged` (a `config` change that changed nothing, such as adding an entry already saved; nothing was written), `shown` (`config show`), `authenticated`, or `verified` |
| `include`               | `config show` only: the saved inclusions as written (not what they expand to)                                                             |
| `exclude`               | `config show` only: the saved exclusions as written, only when there are any                                                              |
| `inclusions`, `exclusions` | A `config` change only: how many inclusions and exclusions are saved; the panel lists them                                             |
| `credential_store`      | The chosen store, `auto`, `keychain`, or `file`; `credentials` says where they actually are                                                  |
| `directory`             | The configuration directory as an absolute path; it holds `config.yaml`, `pins.yaml`, and `credentials.yaml` when one is used              |
| `credentials`           | `auth`, `auth check`, and `config set credential-store` only: `location` where they are saved, `keychain` or `file`, or null when not signed in; `keychain` names the OS keychain when known |
| `identity`              | The verified account by ID: `user_id`, `workspace_id`, and `may_delete_others` when the provider can tell; `auth` and `auth check` only; the panel names it |
| `warning`               | `code` and `message` of something you must act on; `config` reports `credentials_unavailable` when it could not read the previous store |
| `dropped_pins`          | `config` only, when nonzero: how many pins it removed together with the entries they pinned                                               |
| `removed_exclusions`    | `config` only, when any: the saved exclusions this change removed, exactly as they were saved |
| `next_step`             | When setup is incomplete: `auth` after configuring a workspace that is not signed in, `config` after signing in one with no inclusions; the table names the command, such as `scorch --workspace work config add include REFERENCE` |

```json
{
  "version": 1,
  "provider": "slack",
  "workspace": "work",
  "status": "configured",
  "inclusions": 1,
  "exclusions": 1,
  "credential_store": "keychain",
  "directory": "/home/user/.config/scorch"
}
```

These reports come from local files and prove nothing about access: a configured channel may still fail to resolve.

### Workspace lists

`config list`, a query of the configuration, prints `directory`, the configuration directory as an absolute path, and `workspaces`, one entry per saved workspace in file order, empty when none match. Each entry has `provider`, `workspace`, `default: true` on the default workspace, `include` (the saved inclusions as written, possibly empty), `exclude` when there are any, `credentials` with its `location` (`keychain`, `file`, or null when not signed in), and `next_step` when setup is incomplete, as in setup reports. In table mode it shows one row per workspace, under the `configuration` column as `provider/workspace`, the configuration every panel names, and the directory below them.

```json
{
  "version": 1,
  "directory": "/home/user/.config/scorch",
  "workspaces": [
    {
      "provider": "slack",
      "workspace": "work",
      "default": true,
      "include": ["general"],
      "exclude": ["archive-*"],
      "credentials": {"location": "keychain"}
    }
  ]
}
```

Like setup reports, it comes from local files alone: `auth check` verifies that saved credentials still work.

### Pin reports

`pin` prints `provider`, `workspace`, `status` (`pinned`, `previewed`, or `unchanged`), `identity` (`user_id`, `workspace_id`, and `may_delete_others` when the provider can tell), `pins`, and `renamed` when any pinned channel's saved name is out of date. Each entry in `pins` has `list` (`include` or `exclude`), `id` except for dynamic entries, and `result` (`pinned`, `unchanged`, `dynamic`, or `dropped`). `renamed` lists the pinned channels whose saved reference is neither their ID nor their current name, by `list` and `id`, as in a plan report. JSON never holds the references or the channels' names; the table shows both, with the commands that correct a renamed one.

### Plan reports

Every preview and run of `messages`, `files`, and `reactions` prints one plan object. Its keys come in this order: who ran what, what was asked for, what discovery found, and what happened; absent keys are left out. A plan object names everything by ID and never holds content or human-facing names: no message text, file names, emoji, channel or workspace names, email, local alias, or selectors as typed. Someone with the credentials can check every ID against the workspace; the table shows the names. This preview uses made-up IDs:

```json
{
  "version": 1,
  "mode": "preview",
  "subject": "messages",
  "provider": "slack",
  "identity": { "user_id": "U0123456789", "workspace_id": "T0123456789" },
  "end": "2025-01-01T00:00:00+00:00",
  "action": "delete",
  "messages_scope": "sent",
  "channels": [{ "id": "C0123456789", "kind": "public", "count": 2 }],
  "eligible": 2,
  "oldest": "2024-03-04T09:15:00+00:00",
  "newest": "2024-12-30T17:40:12+00:00",
  "duration_seconds": 1.234
}
```

| Field                                                  | Meaning                                                                                                                                                         |
| ------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mode`                                                 | `preview` with `--preview`, otherwise `apply`                                                                                                                   |
| `subject`                                              | `messages`, `files`, or `reactions`                                                                                                                             |
| `provider`                                             | The provider                                                                                                                                                    |
| `identity`                                             | The signed-in account by ID: `user_id` and `workspace_id`                                                                                                      |
| `may_delete_others`                                    | Messages and files, when `true`: the service lets this account delete what other people wrote, as it does for a workspace's administrators. Scorch still changes only what the service reports as yours, but the service would not refuse a mistake; the plan's notes and the confirmation prompt say so |
| `renamed`                                              | Pinned channels in scope whose saved reference no longer names them: `list` and `id`; the table names them. Present only when there are any                   |
| `unpinned`                                             | `true` when the provider supports pins and names were looked up as written: `pin` has never recorded this workspace, an entry was saved after `pin` ran, or `--include` was given. Only an entry the provider reads as a plain channel name counts; IDs, sets, and patterns, included or excluded, never do. The table counts them as `by name`; JSON does not |
| `channels`                                             | The channels the run covers after exclusions, by `id`, with the `count` of qualifying items and, when known, `kind` (`public`, `private`, `direct`, `group_direct`) |
| `start`, `end`                                         | The UTC date limits, each only when set: items from `start` up to `end`, excluded. `--after` a date starts at the next midnight, and `--after` a time or `--newer-than` one microsecond after the time or cutoff, which `start` shows; `--before` or `--older-than` sets `end`, the exact instant the run used |
| `newer_than`, `older_than`                             | The duration as typed, when `--newer-than` set `start` or `--older-than` set `end`                                                                              |
| `eligible`                                             | How many items qualify                                                                                                                                          |
| `oldest`, `newest`                                     | When anything qualifies: the UTC time of the oldest and newest item; for reactions, of the messages reacted to                                                  |
| `ineligible`                                           | When nonzero: your items in scope that do not qualify                                                                                                           |
| `ineligible_reasons`                                   | When the provider said why: each `reason` (its `code` and `message`) with the `count` of ineligible items it explains; the rest it did not explain |
| `not_editable`                                         | `redact` plans, when nonzero: your messages left out because the service refuses to edit them where they are (Slack: archived channels); the table notes it, with `--delete-on-failure` as the way to delete them instead |
| `stale_candidates`                                     | Messages only, when nonzero: search hits that the channel history showed were gone or not yours                                                                    |
| `history_limited`                                      | `true` when the service hid older history (Slack: a free workspace)                                                                                             |
| `shared_elsewhere`, `files_scope`                      | Files only: how many files were skipped for being shared outside the channels, by a service that cannot take a file out of one conversation, and which files the run covers: `channels`, `orphaned` (`--orphaned only`), or `channels_and_orphaned` (`--orphaned also`)     |
| `file_reach`                                           | Files only, except `--orphaned only`: `selected`, or `everywhere` with `--whole-files` |
| `shares_to_remove`, `shared_beyond`, `kept_in_channels`  | Files only, each when nonzero: of the eligible items, the shares only taken out of a chosen channel; the files to delete that are also shared beyond the chosen channels (`--whole-files`); and the files that stay in a chosen channel because a message there that holds them is someone else's, or one Scorch cannot edit, for a reason the provider gives |
| `hidden_shares`                                        | Files only, when nonzero: how many eligible files the service says are also shared where you cannot see; deleting them removes them there too |
| `unsent_shares`                                        | Files only, when nonzero: how many eligible files are also linked from messages of yours not sent yet, such as scheduled messages, which Scorch cannot take a file out of; deleting them breaks those links |
| `limitations`                                          | What a plan cannot do or check, as `{code, message}` objects: each limitation the provider declares for the subject that applies to the plan, on a plan with something to change (Slack: `unreported_private_shares` on file plans, shares in private conversations you are not a member of; `scan_reaches_threads_in_window` on reaction plans made by a scan) |
| `scanned`                                              | Reactions only: `true` when channel history was scanned instead of using the reaction index                                                                     |
| `action`                                               | Messages only: `delete`, `redact`, `delete_or_redact`, or `redact_or_delete`, as chosen by the subcommand and its fallback flag ([redaction](#redaction)) |
| `messages_scope`, `scheduled`                          | Messages only: which messages the run covers, `sent`, `scheduled` (`--scheduled only`), or `sent_and_scheduled` (`--scheduled also`); and, when nonzero, how many of the eligible messages are scheduled ones ([scheduled messages](#scheduled-messages)) |
| `cap`                                                  | The `--max-messages`, `--max-files`, or `--max-reactions` value, when one was given                                                                             |
| `messages`                                             | With `--verbose` only: `channel_id`, `message_id`, and `created_at` of each message, its send time for a scheduled one, which is marked `scheduled: true`; never its text |
| `files`                                                | With `--verbose` only: each file's `id`, `created_at`, `file_type` and `size` (each left out when unknown), `channel_ids`, `remove_from` for a file only taken out of the chosen channels it lists, and `hidden_shares` and `unsent_shares` when it has any; never the file name                                       |
| `reactions`                                            | With `--verbose` only: each reaction's `channel_id`, `message_id`, and `message_created_at`, the time of the reacted message; never the emoji or the message's text                      |
| `result`                                               | After a change: the outcomes, see below                                                                                                                         |
| `stopped`, `interrupted`                               | `stopped` is `true` when the run left items unattempted, and only then; `interrupted` is `true` when you interrupted the run, even on its last item, by Ctrl-C, SIGTERM, or SIGHUP              |
| `error`                                                | Next to a `result`, only when something failed after the outcomes were recorded: closing the connection (`connection_close_failed`), or else the progress display (`output_failed`); the outcomes stay as recorded |
| `duration_seconds`                                     | The time the command took, including sign-in and waiting for your confirmation                                                                                  |

IDs are opaque strings: a message ID is not necessarily a timestamp. `created_at`, `message_created_at`, `start`, `end`, `oldest`, and `newest` are UTC times in ISO format, exactly as Scorch compares them: with microseconds when the time has any. The authoritative scope is `channels`; the table counts the lists by kind and names the inclusion that selected each channel.

### Results

```json
{
  "eligible": 3,
  "deleted": 1,
  "redacted": 0,
  "already_gone": 1,
  "failed": 1,
  "unattempted": 0,
  "failures": [
    {
      "kind": "message",
      "code": "cant_delete_message",
      "channel_id": "C0123456789",
      "message_id": "1735689600.000001"
    }
  ]
}
```

- `deleted` counts deleted messages and files, and removed reactions; edits count under `redacted`. A refused deletion followed by a successful redaction counts once, under `redacted`.
- `removed`, in a `files` result only when nonzero, counts shares of files taken out of a chosen channel; those files stay wherever else they are shared.
- `already_gone` counts items the service reported as missing.
- `failed` counts recorded failures. Each entry in `failures` has a `kind` first, then a `code`, a `reason` in the provider's words when it gave any, and the identifiers of that kind of item, never the item's content. `uncertain: true` is added when the request was sent but never confirmed or refused (for example `interrupted` or `request_failed`): the item may already have changed, so preview again before retrying.

  | `kind`     | Identifiers                                                         |
  | ---------- | ------------------------------------------------------------------- |
  | `message`  | `channel_id`, `message_id`, and `scheduled: true` for a scheduled message, whose ID the service keeps apart from sent messages' |
  | `file`     | `file_id` (a file belongs to no single channel)                     |
  | `file_share` | `file_id`, and the `channel_id` and `message_id` of the message that shares it there |
  | `reaction` | `channel_id`, `message_id` of the reacted message; never the emoji  |

- `unattempted` counts the items never attempted because the run stopped first: `eligible` minus `deleted + redacted + removed + already_gone + failed`. They are not failures. A report whose `unattempted` disagrees with the other counts is not one Scorch wrote.

### Errors and exit codes

A failure before the first change prints only an error object:

```json
{
  "version": 1,
  "error": {
    "code": "confirmation_required",
    "message": "Message cleanup cannot ask you to type DELETE in JSON mode or without a terminal; review a preview, then add --no-confirm. No changes were made."
  }
}
```

An error that refuses a channel reference the provider cannot read, such as an unknown set, repeats the reference in the table so you can find it, and leaves it out of the JSON `message`, which names the problem alone.

Every code means one thing, decided by what failed and not by the command it failed in: the same failure has the same code and exit status in `messages`, `files`, `reactions`, `pin`, `auth`, and `config`. When the provider reported a more specific code, from the service or of its own, the error object also carries it as `provider_code`, for example `"provider_code": "channel_not_found"`; the [troubleshooting guide](troubleshooting.md) explains the common ones. Where Scorch knows what fixes a provider's code, the message ends with it, such as `Run 'scorch auth login' to sign in again.` for a revoked or rejected sign-in. Error messages never contain credentials, response bodies, or tracebacks; an unexpected failure names only the type of the error.

| Code                                          | Meaning                                                                                                           | Exit |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- | :--: |
| `usage_error`                                 | An unknown option or a malformed value                                                                            |  2   |
| `invalid_options`                             | Options that cannot be combined, a blank channel reference given to `--include`, `--exclude`, or `config add`, `remove`, or `set`, `--debug` without `--debug-file` in JSON mode, or a `--debug-file` that cannot be opened |  2   |
| `invalid_dates`                               | No dates chosen, or date limits that cannot work together                                                         |  2   |
| `confirmation_required`                       | A change in JSON mode or without a terminal, or `pin` without a terminal, without `--no-confirm`                  |  2   |
| `input_required`                              | A value, choice, or approval only a person at a terminal could give, in JSON mode or without a terminal: `auth login` or `auth reset` needs to ask for something, or a bare `config` runs in JSON mode or without a terminal |  2   |
| `invalid_configuration`                       | A missing or invalid configuration, an unknown provider, provider settings or channel references the provider refuses (Slack: an unknown set, a pattern with uppercase letters), or a channel selection left empty by its exclusions. Also a provider failure that asks for a change of setup: an app set up wrongly or without a permission it needs, a busy local address for the browser sign-in to return to, a request that needs date limits (such as a reaction scan), or a request that needs credentials from another of the provider's sign-in methods; `provider_code` names the provider's code |  2   |
| `identity_mismatch`                           | The credentials sign in as a different account than `auth` recorded, than the plan was made for, or than the one that resolved the channels (provider code `channel_identity_mismatch`); an item another user owns (provider code `item_owner_mismatch`); a sign-in or renewal that returned another account (Slack: provider code `oauth_identity_mismatch`) |  2   |
| `stale_pins`                                  | `pins.yaml` pins an entry no longer saved, or was written for another workspace; run `pin`                        |  2   |
| `refused_before_change`                       | Scorch refused before any change: the provider cannot do what was asked, it returned no channels, or the plan failed its checks before the first change |  2   |
| `authentication_failed`                       | Signing in failed, or the service rejected the credentials as invalid, expired, or revoked; `provider_code` has the provider's code |  1   |
| `plan_too_large`                              | More items qualified than the cap; nothing was changed                                                            |  1   |
| `service_failed`                              | The service refused or failed a request before any change, or a set or pattern matched nothing (`selector_no_matches`); `provider_code` has the provider's code |  1   |
| `invalid_provider_data`                       | The provider answered with something Scorch could not use: a pin resolution that does not fit the request or names another channel than the saved pin, or a sign-in or renewal that returned no credentials or invalid ones |  1   |
| `unexpected_error`                            | Anything else, including a Scorch bug; the message names only the type of the error                               |  1   |
| `cancelled`                                   | You cancelled before anything changed, or while the report of recorded outcomes printed; then one line on standard error gives the outcomes, exact as recorded |  1   |
| `apply_incomplete`                            | Something failed after the run began changing things, before its outcomes could be recorded: some may have changed |  1   |
| `connection_close_failed`                     | Closing the connection failed or was interrupted after the run's outcomes were recorded; the report keeps them, as its `error` next to the `result` |  1   |
| `output_failed`                               | The report could not be printed, such as on a full disk, a closed pipe, or a Scorch bug; one line on standard error gives the outcomes, exact as recorded, and how many failed requests have an unknown outcome. Next to a `result`, the progress display failed as it closed, after the outcomes were recorded |  1   |

A run that stops after it began changing things prints the regular plan report instead, with the partial `result`, `"stopped": true` when items were left unattempted, and `"interrupted": true` if you interrupted it (also by a second Ctrl-C). If closing the connection fails afterwards, the report also carries `error` with the code `connection_close_failed`, and if only the progress display fails as it closes, `output_failed`; the counts in `result` remain correct, and a run that reached every item is not marked `stopped`. The exit status is `1` in each of these cases. Only when the outcomes could not be recorded at all does the run end with the error code `apply_incomplete` instead; check the service before running again. The [troubleshooting guide](troubleshooting.md#after-a-stopped-run) explains what to do next.

| Exit status | Meaning                                                                                                    |
| :---------: | ---------------------------------------------------------------------------------------------------------- |
|     `0`     | The preview or run completed; items that were already gone count as success                                |
|     `1`     | Something failed or stopped: a service error, a recorded failure, a stop, an interruption, or a cancellation |
|     `2`     | The command, its options, or the configuration is wrong, the account changed, or the pins are stale        |

Check both the exit status and the report. A forced kill, a broken output pipe, or a second interrupt can cut the report short.

## Scheduled runs

The [systemd guide](systemd.md) sets up a user timer. Start with a preview-only service, read a few of its reports, and only then replace `--preview` with `--no-confirm`. Keep `--verbose` out of services: in table output it writes message text into the journal. The JSON a service prints without a terminal never contains it. A scheduled run that renews a token, such as a Slack app's, needs write access to the configuration directory, and two runs sharing one token should not overlap.

## Limits

- Sets and patterns cover the conversations your credential can see, including archived channels and ones you have not joined. That is not a guarantee that it can see every channel in the workspace.
- When the service rate-limits a request, Scorch waits as told, within bounds the provider sets (every built-in provider's: up to three times per request, at most 60 seconds each), without counting the wait as progress. A further limit, or a wait that is longer, missing, or unreadable, stops the run with `ratelimited`; running again later is safe.

Each provider's cleanup guide, listed under [providers](providers/README.md), adds its own limits.
