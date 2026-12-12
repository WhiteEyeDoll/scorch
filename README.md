<p align="center">
  <img src="assets/scorch.svg" alt="Scorch logo" width="280" height="280">
</p>

# Scorch

[![CI](https://img.shields.io/github/actions/workflow/status/WhiteEyeDoll/scorch/ci.yml?style=for-the-badge&label=CI&labelColor=29373d)](https://github.com/WhiteEyeDoll/scorch/actions/workflows/ci.yml)
[![Python 3.14+](https://img.shields.io/badge/Python-3.14%2B-ed822e?style=for-the-badge&logo=python&logoColor=939fa1&labelColor=29373d)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-bea04b?style=for-the-badge&labelColor=29373d)](LICENSE)
[![Status: early development](https://img.shields.io/badge/Status-early%20development-66767c?style=for-the-badge&labelColor=29373d)](SECURITY.md)

Scorch deletes your own old chat messages, in the channels you choose, after showing you exactly what it found.

It works on **your messages only**, in **one workspace at a time**, and it changes nothing until you have seen the plan and confirmed it. Besides messages it can delete the files you have uploaded and remove the emoji reactions you have added.

Scorch only automates what the chat service already lets you do by hand. It has no special powers: workspace rules, retention settings, and exports still apply, and deletion cannot be undone.

> **Early development.** Scorch is written with large language models as a tool, directed and reviewed by a person who decides the design and is responsible for every change.
> It has not been independently audited. Test it in a workspace you do not care about before trusting it with anything important. See the [security policy](SECURITY.md).

## Supported services

| Service | Delete messages | Redact messages | Delete your files | Remove your reactions |
| ------- | :-------------: | :-------------: | :---------------: | :-------------------: |
| [Slack](docs/providers/slack/README.md) |       ✅        |       ✅        |        ✅         |          ✅           |
| [Zulip](docs/providers/zulip/README.md) |       ✅        |       ✅        |        ✅         |          ✅           |

## OS support

| Platform | Status                                                                                                              |
| -------- | ------------------------------------------------------------------------------------------------------------------- |
| Linux    | Supported. Scorch is developed and tested on Linux, also in a [container](docs/packaging.md#container)              |
| macOS    | Untested; might work                                                                                                |
| FreeBSD  | Untested; might work                                                                                                |
| Windows  | Unsupported. Use [WSL](https://learn.microsoft.com/windows/wsl/install) and follow the Linux instructions inside it |

## Before you start

Scorch is a command-line tool for people comfortable in a terminal. Setting it up takes three things:

- **Python 3.14.** The install below fetches it for you.
- **A way to sign in to your chat service.** Each [supported service](#supported-services) has its own, and its sign-in guide, listed under [providers](docs/providers/README.md), helps you choose.
- **A workspace that lets you delete.** Scorch can delete only what the service lets you delete by hand. Workspace settings can stop members from deleting their messages, and retention policies and exports keep copies regardless.

## Install

Scorch needs Python 3.14 or newer. The recommended install uses [uv](https://docs.astral.sh/uv/), which fetches a suitable Python if you do not have one. Install one of these.

The latest commit:

```sh
uv tool install --python 3.14 git+https://github.com/WhiteEyeDoll/scorch.git
```

A tagged version:

```sh
uv tool install --python 3.14 git+https://github.com/WhiteEyeDoll/scorch.git@v0.1.3
```

A prebuilt wheel from a GitHub release, without Git:

```sh
uv tool install --python 3.14 https://github.com/WhiteEyeDoll/scorch/releases/download/v0.1.3/scorch-0.1.3-py3-none-any.whl
```

Then check that it runs:

```sh
scorch --version
```

Each [release](https://github.com/WhiteEyeDoll/scorch/releases) lists its wheel, which you can [verify](docs/packaging.md#verify-a-release) before installing it. If the shell cannot find `scorch`, run `uv tool update-shell` and open a new terminal. For tab completion, run `scorch --install-completion` once ([shell completion](docs/packaging.md#shell-completion)). This is the primary way to install Scorch. The [installation guide](docs/packaging.md) has others: pipx, a virtual environment, a source checkout, and a container.

### Update

Installed from the latest commit, fetch the newest one:

```sh
uv tool upgrade scorch
```

Installed from a tag, install the new tag over it, replacing `vX.Y.Z`:

```sh
uv tool install --python 3.14 git+https://github.com/WhiteEyeDoll/scorch.git@vX.Y.Z
```

Installed from a release wheel, install the new release's wheel over it, replacing `X.Y.Z`:

```sh
uv tool install --python 3.14 https://github.com/WhiteEyeDoll/scorch/releases/download/vX.Y.Z/scorch-X.Y.Z-py3-none-any.whl
```

Then check the version with `scorch --version`.

A tagged or wheel install stays on its version: `uv tool upgrade` reports nothing to upgrade. Your settings and sign-ins are kept. Read the [changelog](CHANGELOG.md) before updating; it lists what changed. `uv tool uninstall scorch` removes the command but leaves your settings and sign-ins; the [installation guide](docs/packaging.md#update-or-remove) says how to remove those too.

## Your first cleanup

Each provider's guide, listed under [providers](docs/providers/README.md), walks through a first cleanup that ends with deleting two test messages in a channel made for it. The steps are the same for every provider; `work` is a name you choose for the workspace.

1. **Sign in,** naming the provider of the service, such as `slack` or `zulip`; later commands need only the workspace's name. Scorch verifies the credentials, shows the account and workspace they belong to, saves them in your operating system's keychain when one is available, otherwise in `credentials.yaml`, and adds `work` to `config.yaml` with no channels chosen yet.

   ```sh
   scorch --workspace work auth login --provider slack
   ```

2. **Choose the channels** to clean and the ones that must never be touched. Nothing is sent to the service.

   ```sh
   scorch --workspace work config
   ```

3. **Pin the channels,** so Scorch remembers their IDs and a renamed channel stays in, or out, of what Scorch touches.

   ```sh
   scorch --workspace work pin
   ```

4. **Preview** the account, the channels, and every message that qualifies, with its text. With `--preview`, **it deletes nothing.** Every run names its dates: `--all-dates` here, because the test channel is new; with real channels a limit such as `--older-than 30d`.

   ```sh
   scorch --workspace work messages delete --all-dates --verbose --preview
   ```

5. **Delete:** the same command without `--preview`. Scorch searches again, shows the same summary, and asks you to type `DELETE`; anything else cancels. Every run searches afresh: a preview is a look, not a reservation.

   ```sh
   scorch --workspace work messages delete --all-dates
   ```

6. **Try the rest:** `files delete` does the same for your uploads, and `reactions remove` for your emoji reactions; with `--preview` each only shows its plan, and without it asks you to type its name, `DELETE` or `REMOVE`.

[Configuration](docs/configuration.md#the-configuration-directory) describes the files Scorch uses.

## Everyday commands

Options for Scorch itself, such as `--workspace`, go before the command. Options for the command go after its subcommand, such as `delete`. The cleanup examples end in `--preview`, so they change nothing; without it, each asks you to type its subcommand's name, such as `DELETE`, before making its change. `auth check` and `providers` change nothing either.

One channel instead of the configured list; saved exclusions still apply:

```sh
scorch --workspace work messages delete --include general --older-than 4w --preview
```

Messages before a date (UTC); the named day is excluded:

```sh
scorch --workspace work messages delete --before 2025-01-01 --verbose --preview
```

Messages strictly between two dates; both named days are excluded:

```sh
scorch --workspace work messages delete --after 2024-01-01 --before 2025-01-01 --preview
```

Messages from one afternoon, in UTC+2:

```sh
scorch --workspace work messages delete --after 2025-03-14T13:00+02:00 --before 2025-03-14T17:00+02:00 --preview
```

Replace message text with a marker instead of deleting:

```sh
scorch --workspace work messages redact --older-than 30d --preview
```

Check that the saved sign-in still works:

```sh
scorch --workspace work auth check
```

Slack's sign-in methods, channel syntax, limits, and examples:

```sh
scorch providers slack
```

Durations are hours, days, weeks, months, or years: `24h`, `30d`, `4w`, `6m`, `1y`. Dates are `YYYY-MM-DD` UTC days, and the day you name is never included. A time, `YYYY-MM-DDTHH:MM` with optional `:SS`, is UTC, as with a trailing `Z`, unless it ends in an offset such as `+02:00`, and excludes only that instant. Repeat `--include` for several channels.

Providers can offer sets of channels and patterns too. With Slack, for example, every public channel except the project archives:

```sh
scorch --workspace work messages delete --include set:public_channels --exclude 'archive-*' --older-than 52w --preview
```

A set or pattern can cover hundreds of channels, which makes a run slower than one that names a few channels. The [configuration guide](docs/configuration.md) explains exclusions and saved settings, and each provider's channel guide, listed under [providers](docs/providers/README.md), its syntax and what makes sets and patterns slow.

## Scheduled runs

When Scorch runs without a terminal, for example from a timer, it prints one JSON report and asks no questions. A preview, as JSON:

```sh
scorch --workspace work --output-format json messages delete --older-than 30d --preview
```

Deleting then needs `--no-confirm` instead of `--preview`, on the command line:

```sh
scorch --workspace work messages delete --older-than 30d --no-confirm </dev/null
```

Set up a preview-only timer first and read its reports before replacing `--preview` with `--no-confirm`. The [systemd guide](docs/systemd.md) has complete unit files; the [CLI reference](docs/cli.md) lists the report fields and exit codes.

## What to keep in mind

- **Only your messages, only where you pointed it.** Scorch resolves the channel list before searching and shows it before asking you to confirm. Excluded channels win over everything else.
- **Search is not the whole truth.** A service's search can lag or miss messages, as Slack's does, so a clean preview does not prove nothing is left. Scorch double-checks every hit against the channel history and stops rather than guess when the service returns incomplete data.
- **A stopped run may have changed things.** If a run is interrupted, the report says what is known. Scorch never retries a request whose outcome it did not see; run a fresh preview and decide yourself. There is no undo.
- **Shares the service does not report.** A service may hide some of a file's shares, as Slack hides those in private conversations you are not a member of, so such a file can look unshared or shared only in your channels, and deleting it removes it from those conversations too. File plans and the `DELETE` prompt remind you.
- **Verbose output contains message text.** Treat `--verbose` table output as carefully as the credentials. JSON reports never contain message text or file names, but they do identify accounts and channels by ID, and a `config` change names the exclusions it removed.
- **Redaction is an edit.** The marker replaces the text, but edit history, exports, and other people's copies are out of Scorch's reach.

The [troubleshooting guide](docs/troubleshooting.md) covers error messages and what to do after a stopped run.

## Documentation

For people using Scorch:

| Guide                                          | Read it when                                                                   |
| ---------------------------------------------- | ------------------------------------------------------------------------------ |
| [Providers](docs/providers/README.md)          | You are signing in, or need your service's channel syntax, limits, or error codes |
| [Configuration](docs/configuration.md)         | You want to change channels, exclusions, pins, or where credentials are stored |
| [CLI reference](docs/cli.md)                   | You need every option, the JSON report format, or the exit codes               |
| [Troubleshooting](docs/troubleshooting.md)     | Something failed, or a run stopped halfway                                     |
| [Scheduled runs with systemd](docs/systemd.md) | You want Scorch to run on a timer                                              |
| [Installation](docs/packaging.md)              | You want another install method, the library, or the container                 |

For people changing Scorch: [CONTRIBUTING.md](CONTRIBUTING.md) explains how to start, and the [documentation index](docs/README.md) lists the library reference, the design documents, and the development and test guides. The [security policy](SECURITY.md) explains how to report a problem privately, and the [changelog](CHANGELOG.md) what each release changed.

## Name and logo

The name refers to the scorched-earth policy. The logo's armour panels and yellow accent nod to Scorch of Delta Squad from _Star Wars: Republic Commando_.

## License

Scorch is open source under the [MIT License](LICENSE).
