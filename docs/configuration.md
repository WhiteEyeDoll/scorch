# Configuration

[README](../README.md) · [Providers](providers/README.md) · [CLI reference](cli.md) · [Troubleshooting](troubleshooting.md)

Scorch keeps one set of settings per workspace, the channels to clean and the channels to protect, and one request timeout that every workspace shares. `scorch auth login` signs in and adds a new workspace, `scorch config` chooses its channels, and `scorch pin` records which channel each saved name means. None of them deletes anything.

## The configuration directory

Scorch keeps three files in one directory: `$XDG_CONFIG_HOME/scorch/` when that variable holds an absolute path, otherwise `~/.config/scorch/`. Pass `--config-dir DIR` before the command, or set `SCORCH_CONFIG_DIR`, to use another directory; a relative path counts from the current directory. An account without a home directory, as in some containers, has no default: Scorch refuses with `invalid_configuration` until you give one. `--help` never reads it.

| File               | Written by                                      | Holds                                                                  | Share it?                       |
| ------------------ | ----------------------------------------------- | ---------------------------------------------------------------------- | ------------------------------- |
| `config.yaml`      | `config`; `auth` adds a new workspace        | Workspaces, their channels and exclusions, and the request timeout. No credentials. | Yes, for example in dotfiles    |
| `credentials.yaml` | `auth`, automatic renewal, `config set credential-store` | One sign-in record per workspace: the credentials themselves, or the name of their keychain entry and the account it is for | No |
| `pins.yaml`        | `pin`; `config` drops pins it unsaves        | Which channel ID each saved name or ID was verified as, per workspace  | No; it is specific to your account |

All three are written atomically and readable only by you (`0600`), and every change to any of them holds the lock file `.lock` in the directory, so concurrent commands take turns and none writes back a file another changed meanwhile. Missing `credentials.yaml` or `pins.yaml` files are fine: a workspace without a record is simply not signed in, and a channel without a pin is looked up by name. A directory, `config.yaml`, or `pins.yaml` that other users can change, or that another user owns, is refused; see [protecting the files](#protecting-the-files).

A `config.yaml` with two workspaces:

```yaml
version: 1
default: work
timeout: 60
providers:
  slack:
    workspaces:
      work:
        include:
          - general
          - C0123456789
          - project-*
        exclude:
          - protected
          - set:archived
      personal:
        include:
          - private-room
```

| Field              | Where             | Default | Meaning                                                                       |
| ------------------ | ----------------- | ------- | ----------------------------------------------------------------------------- |
| `default`          | Top level         | None    | The workspace a command uses when `--workspace` names none, by its alias. Written by `config set default`; a default no longer saved is refused, never replaced by another workspace. |
| `timeout`          | Top level         | `30`    | Seconds to wait for one request to the service, for every provider and workspace. Written only when you set it with `config set timeout`; a root `--timeout` overrides it for one run. |
| `theme`            | Top level         | `auto`  | The colours of table output: `auto`, `dark`, or `light`, as for [`--theme`](cli.md#colours), which overrides it, as `SCORCH_THEME` does. Written by hand; Scorch keeps it when it saves the file. |
| `include`          | Each workspace    | Empty   | What to clean, as channel references: for Slack, names, IDs, sets, and patterns. |
| `exclude`          | Each workspace    | Empty   | The channels to protect, in the same forms. They win over everything else.    |

Rules for editing `config.yaml` by hand:

- Write each list one entry per line, as `- entry` under its key; leave out a list that is empty.
- Quote entries that start with `#` or `*`, or contain ` #`, as in `- "#general"` and `- "*event*"`. In YAML an unquoted `#` starts a comment, and a leading `*` marks a YAML alias. Quoting any other entry is harmless; `config` quotes where needed.
- Every entry is a string. Surrounding spaces are removed; numbers, booleans, and empty or blank entries are rejected, and duplicates are dropped.
- Scorch rewrites the file whenever it saves a change, so comments do not survive one; a `config` that changes nothing leaves the file as it is.
- Unknown keys, duplicate keys, and a `version` other than `1` are rejected with an error that never echoes the file's contents. A missing `version` means `1`.
- After editing a list that `pin` has pinned by hand, run `pin` again; see [pinned channels](#pinned-channels). `config` keeps the pins in step by itself when it removes entries.

Leave `credentials.yaml` and `pins.yaml` to Scorch. Each provider's sign-in guide, listed under [providers](providers/README.md), explains how to enter credentials.

### Sharing and copying the directory

`config.yaml` holds no credentials and no account or workspace IDs (channel IDs only where you typed them), so it can live in a dotfiles repository or be copied between machines; its channel names and aliases may still be private to you. If `config.yaml` is a symbolic link, `config` writes through it and keeps the link. When Scorch saves `credentials.yaml` or `pins.yaml`, it replaces a symbolic link with a local file, so a save never lands in a linked directory. Reading follows the link, so a linked file keeps working until the next save replaces it. On a new machine, run `scorch --workspace ALIAS auth login` for each workspace you use there; `pin` again if you use pins.

Copying the whole directory also copies `credentials.yaml`, so the copy signs in as the original does; treat it like the original. With the keychain store, both name the same keychain entry. When either one signs in again, or renews a token, such as a Slack app's, it replaces that entry, and the other then stops with `No credentials for this workspace in the OS keychain` until you run `auth login` in it.

## Several workspaces

Each alias under a provider is a separate workspace with its own channels, exclusions, and credentials; nothing is shared between them. Select one with `--workspace ALIAS`, or `-w ALIAS`, before the command, such as `--workspace work`; an alias is saved under one provider only, so it alone names the workspace. Without the option, a command uses the default workspace, which `scorch config set default work` saves and `config unset default` removes, or else the only workspace saved; a default whose workspace is no longer saved is refused, never replaced by another. The plan and the confirmation prompt of a change name the workspace, as `slack/work`. `scorch config list` lists the saved workspaces, marks the default, and says whether each is signed in. There is no "all workspaces" mode.

## Choosing channels

The saved `include` list is what the `messages`, `files`, and `reactions` commands clean by default. `config` changes both saved lists the same way, each named by its key: `add` adds entries, `remove` removes entries exactly as saved, `set` replaces the list, and `clear` empties it. Removing an entry that is not saved fails and writes nothing. Add two channels to `include`:

```sh
scorch --workspace work config add include general random
```

Remove one of them again:

```sh
scorch --workspace work config remove include random
```

Print what `include` holds now:

```sh
scorch --workspace work config get include
```

Interactively, a bare `config` shows each saved list and asks for entries to add, one reference per answer, until an empty answer; Enter alone adds none. `config show` prints the saved settings without asking or changing anything.

For one run, `--include` on a cleanup command replaces the saved list without changing it:

```sh
scorch --workspace work messages delete --include general --older-than 30d --preview
```

Repeat `--include` for several channels. Nothing splits on commas, flags and the `config` prompt alike, because a reference may hold one: `--include 'general,random'` is one name, not two channels.

A run must name at least one channel, and at least one channel must remain after exclusions are applied. Scorch never falls back to "all channels".

## Protecting channels

`exclude` lists channels Scorch must never touch. A protected channel stays out even when a cleanup command names it with `--include`, and even when a set or pattern would include it. Exclusions are subtracted by channel ID. An exclusion saved as an ID, or a name you have [pinned](#pinned-channels), therefore stays on its channel after a rename. A saved name without a pin is looked up again on every run: after a rename it protects whichever channel has that name then, and if no channel has it, the run stops with `channel_not_found`. Run `pin` after saving exclusions by name.

| Command                            | Effect on exclusions                                                                                        |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| `config` (prompt)               | Shows the saved list; typed entries are added, Enter adds none                                              |
| `config add exclude REFERENCE...`  | Adds to the saved list                                                                                       |
| `config remove exclude REFERENCE...` | Removes entries exactly as saved; one that is not saved fails and writes nothing                            |
| `config set exclude REFERENCE...`  | Replaces the saved list                                                                                      |
| `config clear exclude`             | Removes every saved exclusion                                                                                |
| `messages delete --exclude REFERENCE` | Protects more channels for this run only; the saved list still applies. Every cleanup subcommand takes it  |

A `REFERENCE` is a channel reference, as in `include`: for Slack, a name, an ID, `set:NAME`, or a pattern.

Only `config remove exclude`, `config set exclude`, and `config clear exclude` remove a saved exclusion, and each names the exclusions it removed, in the table and in JSON. A cleanup command cannot, and an empty answer at the prompt does not clear the list. Run a preview after changing exclusions.

## Pinned channels

Scorch looks up saved channel names on every run, so a channel renamed to a saved name would join the next run, and a renamed protected channel would lose its exclusion (or stop the run, if no channel has the saved name any more). Pins prevent both. The `pin` command looks up every saved name and ID once and records the channel it found in `pins.yaml`:

```sh
scorch --workspace work pin
```

It shows the proposed pins and writes them after you confirm. Without a terminal, or in JSON mode, it writes only with `--no-confirm`. Sets and patterns stay dynamic: they are never pinned, and a run expands them each time. A saved name that matches no channel, or more than one, stops `pin` without writing. From then on, a run sends each pinned entry as its channel ID, so renames do not change what it touches, and Scorch need not list the workspace's channels to find it. `pins.yaml` maps each saved entry, exactly as written in `config.yaml`, to its channel ID:

```yaml
version: 1
workspaces:
  slack:
    work:
      workspace_id: T0123456789
      include:
        general: C0123456789
      exclude:
        protected: C0987654321
```

A `dynamic` section, which `pin` wrote before v0.2.0 to list the sets and patterns, is still read but ignored, and the next write of `pins.yaml` leaves it out.

When `config` removes entries, it removes their pins too and says how many in its summary; that needs no sign-in, because it can only unpin. An entry saved after `pin` ran has no pin, and a run looks it up by name; the plan counts it as `by name`, and counts every `--include` entry, which is never pinned, under its kind ([preview and confirmation](cli.md#preview-and-confirmation)). Run `pin` again after adding entries: it verifies existing pins by ID, pins new entries, and drops pins for entries removed by hand. If a pinned ID now points at a different channel, it stops without writing.

### When a pinned channel is renamed

A saved name should be the channel's current name; a saved ID never needs changing. When someone renames a pinned channel, nothing changes about what Scorch touches, because the pin holds the ID. The saved name is now out of date, though, so Scorch calls for a correction:

- A run keeps going and adds a note, such as `Pinned channel old-name is now named new-name`, and the JSON report lists the channel under `renamed`. The channel table shows it as `new-name (pinned as old-name)`.
- `pin` keeps the pin and prints the same request.

To correct it, replace the old name with `config add include new-name` and `config remove include old-name` (or `exclude`), then run `pin`. `config` removes the old name's pin, and until you run `pin`, the new name is looked up as written. `pin` then pins the new name to the same ID. The same applies to a name written with a prefix, such as `#general`: save it as `general`.

Runs check renamed inclusions only, because the provider reports the current names of the channels in scope. `pin` checks both lists.

Pins are refused, and every cleanup command stops with `stale_pins`, when:

- `pins.yaml` pins an entry that is no longer in its saved list, for example after editing `config.yaml` by hand, or
- the pins were recorded in a different workspace than the one the credentials sign in to.

Running `pin` repairs both. A `--include` given for one run is sent as typed, without pins; saved exclusions stay pinned.

Without any pins for the workspace, for example on a new machine, runs still work and look names up as written: the plan counts those entries as `by name` and says that `pin` keeps them, and the JSON report sets `unpinned`. Run `pin` there before relying on renamed channels staying in or out of scope.

## Channel syntax

What a channel reference means is up to the provider: each has its own forms for names, IDs, and, where it offers them, sets and patterns. The same forms work in `include`, `exclude`, `--include`, and `--exclude`, and `scorch providers NAME` prints them offline. Each provider's channel guide, listed under [providers](providers/README.md), describes them in full.

How selections are resolved, for every provider:

- Scorch takes everything the `include` entries match, removes everything the `exclude` entries match, and works on the rest. Exclusions win regardless of order or spelling.
- A set or pattern in `include` must match at least one channel; in `exclude` it may match nothing.
- A name that does not exist, or that two channels share, stops the run. Use the ID instead.
- Sets and patterns are expanded again on every run, so a newly created channel joins the next run's scope. The channels shown before you confirm are the ones the run will change; the scope is not widened afterwards.
- A set or pattern can cover hundreds of channels, so a run takes longer than for a few named channels; the provider's guide says how much and what helps.

## Configuring without prompts

Each `config` subcommand changes one setting and asks nothing; only a bare `config` prompts, and not in JSON output mode. A workspace's own settings name it; `auth login` adds a workspace without inclusions, and a cleanup needs at least one. Include a set and a pattern:

```sh
scorch --workspace work config add include set:public_channels 'project-*'
```

Protect a channel and a pattern:

```sh
scorch --workspace work config add exclude protected 'archive-*'
```

Each change keeps every setting it does not name. To replace a list, `config set include general` replaces the inclusions in one step; a change that would leave a workspace that has inclusions without any, such as `config clear include`, is refused. `config get` prints one setting for a script to read, such as `config get exclude`, one entry per line.

The request timeout is shared by every workspace, so it takes no workspace, and `--workspace` with it is refused. Set it to 45 seconds:

```sh
scorch config set timeout 45
```

Print it:

```sh
scorch config get timeout
```

Go back to the default:

```sh
scorch config unset timeout
```

## Credential storage

`auth` saves the sign-in as one record in `credentials.yaml`: how you signed in, the user and workspace IDs it belongs to, when its token expires, and the credentials themselves (for Slack, tokens and cookies, plus the Slack app's client ID and redirect URL). The record's `store` says where the values themselves are:

| `store`          | Where the credentials are                                                                                                                         |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `auto` (default) | Nowhere yet. The first save of credentials picks the keychain when one is available and the file otherwise, and records that choice; a record stays `auto` only while it holds no credentials |
| `keychain`       | One entry in your OS keychain (the macOS Keychain, or on Linux a Secret Service such as GNOME Keyring (directly or through libsecret), or KWallet) under service `scorch` and a random name the record holds as its `locator`. The record also keeps the user and workspace IDs, so `auth` can refuse a switch to another account even when the entry cannot be read |
| `file`           | In the record itself, in `credentials.yaml`                                                                                                       |

Keychain backends that store credentials in plain files, such as `keyrings.alt`, do not count as a keychain.

To move credentials between the stores, name the store. For a workspace saved without credentials, such as one in a `config.yaml` copied from another machine, this decides the store its first sign-in uses. `auto` moves saved credentials to the store it picks on this machine, the keychain when one is available, and saves that store; it stays `auto` only while nothing is saved. `config` adds no workspace: the workspace must be saved already, as `auth login` saves it, but it needs no inclusions for this. Move a workspace's credentials into `credentials.yaml`:

```sh
scorch --workspace work config set credential-store file
```

Or into the keychain:

```sh
scorch --workspace work config set credential-store keychain
```

This moves the saved credentials locally without contacting the service. Asking for `keychain` on a machine without one fails and changes nothing. A new keychain entry is written before `credentials.yaml` points to it, and the old entry is removed only afterwards, so an interrupted save leaves a record that still works. If the old credentials cannot be read (no keychain on this machine, or an entry that is gone), the store changes anyway and a warning asks you to run `auth login`. A locked keychain, or one that fails to answer, stops the command and changes nothing. Concurrent commands take turns writing `credentials.yaml`, using the directory's lock file `.lock`.

When the record says `keychain` but no keychain is available, for example over SSH, commands stop with an error instead of falling back to the file. Switch to `file` with the command above and sign in again, or run Scorch where the keychain is.

`auth` records which user and workspace the credential belongs to. If the credential later signs in as someone else, every command stops with `identity_mismatch`. Sign in to the recorded account with `auth login`, or run `auth reset` if the workspace alias should switch to the new account.

To remove a workspace's sign-in, delete its record from `credentials.yaml` and, for the keychain, the `scorch` entry the record names. If `config set credential-store` could not reach the keychain to delete the old entry, the record no longer names it, but the `credentials_unavailable` warning did: delete the entry with that account name, under the service `scorch`, on the machine where that keychain is. Remove the workspace from `config.yaml` too if you no longer use it.

## Protecting the files

What Scorch deletes follows from these files, so it refuses a configuration directory, `config.yaml`, or `pins.yaml` that other users can change, or that another user owns; others may read them. Scorch creates the directory and the files privately itself; a directory you made, or a file you edited or copied, may not be. Remove the write permission it names, for example:

```sh
chmod go-w ~/.config/scorch ~/.config/scorch/config.yaml
```

A `config.yaml` linked into a dotfiles repository is checked where the link points.

### Protecting the credentials

Credentials, such as tokens and cookies, are passwords in all but name. Scorch writes `credentials.yaml` readable only by you (`0600`) and replaces it atomically. Like `ssh` with a private key, it refuses to use a `credentials.yaml` that other users can read or change, or that another user owns. If you copy it, restore those permissions:

```sh
chmod 600 ~/.config/scorch/credentials.yaml
```

Keep `credentials.yaml` out of version control, backups you do not trust, and cloud-synced folders. Do not paste its contents into issues, chats, or screenshots. If a credential may have leaked, revoke it with the service; deleting Scorch's copy does not invalidate it. Verbose table output contains message text and deserves the same care.
