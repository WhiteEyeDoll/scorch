# Installing and packaging

[README](../README.md) · [Development](development.md) · [CLI reference](cli.md)

Each [GitHub release](https://github.com/WhiteEyeDoll/scorch/releases) comes with a wheel and a source archive that you can [verify](#verify-a-release) before installing; you can also install from Git or from archives you build yourself. Scorch needs Python 3.14 or newer. The commands use Linux paths; on Windows, run them inside WSL. See [OS support](../README.md#os-support).

| You want                                 | Use                                                            |
| ---------------------------------------- | -------------------------------------------------------------- |
| The `scorch` command                     | [uv tool install](#install-the-command-with-uv) (recommended) or [pipx](#install-the-command-with-pipx) |
| Tab completion for the command           | [`--install-completion`](#shell-completion)                    |
| The Python library in your own project   | [pip or uv in a virtual environment](#install-the-library-in-a-virtual-environment) |
| A container built from this checkout     | [`Containerfile`](#container)                                  |

Every Python install resolves dependencies from the ranges in `pyproject.toml`, not from `uv.lock`, and may download them from PyPI. There are no native distribution packages.

In the commands below, `VERSION` stands for the version in `pyproject.toml`, which `uv version --short` prints.

## Install the command with uv

With [uv](https://docs.astral.sh/uv/) and Git installed, install the command from the repository:

```sh
uv tool install --python 3.14 git+https://github.com/WhiteEyeDoll/scorch.git
```

Check that it runs:

```sh
scorch --help
```

From a checkout, run `uv tool install --python 3.14 .` instead; from a downloaded or [built](#build-the-archives) wheel, `uv tool install --python 3.14 ./dist/scorch-VERSION-py3-none-any.whl`. Add `--force` to replace an existing installation with a rebuilt wheel.

uv installs Python 3.14 when needed and keeps Scorch in its own environment. If `scorch` is not found afterwards, run `uv tool update-shell` and open a new shell. The tool environment provides the command only; to import the library, install it into your project's environment instead.

To install a tagged version, add `@TAG` to the address, such as `git+https://github.com/WhiteEyeDoll/scorch.git@v0.1.3`. To install a release's prebuilt wheel, which needs no Git, give its address instead, such as `https://github.com/WhiteEyeDoll/scorch/releases/download/v0.1.3/scorch-0.1.3-py3-none-any.whl`, or [verify](#verify-a-release) the downloaded wheel and install the file. [Update or remove](#update-or-remove) explains how each kind of install is updated.

## Install the command with pipx

With pipx installed and its application directory on `PATH`, install the wheel:

```sh
pipx install --python python3.14 ./dist/scorch-VERSION-py3-none-any.whl
```

Check that it runs:

```sh
scorch --help
```

## Install the library in a virtual environment

With pip, never into the system Python. Create the environment:

```sh
python3.14 -m venv .venv-scorch
```

Install the wheel into it:

```sh
.venv-scorch/bin/python -m pip install ./dist/scorch-VERSION-py3-none-any.whl
```

Check that its dependencies agree:

```sh
.venv-scorch/bin/python -m pip check
```

Check that the command runs:

```sh
.venv-scorch/bin/scorch --help
```

With uv, create the environment:

```sh
uv venv --python 3.14 .venv-scorch
```

Install the wheel into it:

```sh
uv pip install --python .venv-scorch/bin/python ./dist/scorch-VERSION-py3-none-any.whl
```

Check that its dependencies agree:

```sh
uv pip check --python .venv-scorch/bin/python
```

Check that the command runs:

```sh
.venv-scorch/bin/scorch --help
```

In an environment that is already active, `python -m pip install` with the wheel's path is enough. The `.tar.gz` archive or a checkout (`python -m pip install .`) work too, but also download the build dependencies.

## Shell completion

Tab completion completes Scorch's commands and options, such as `scorch con` to `config`, and `config`'s keys, such as `config set cr` to `config set credential-store`. For `config remove include` and `config remove exclude` it offers the entries saved in `config.yaml` for the selected workspace, read from the file alone. It does not complete workspace names or the service's channels. To set it up, run this once in the shell you want it for:

```sh
scorch --install-completion
```

It detects the shell it runs in and ignores a shell named after it. The new completion applies in terminals opened afterwards. As Typer 0.29.2, which provides it, writes them:

| Shell      | Completion script                         | Loaded by                                                     |
| ---------- | ----------------------------------------- | ------------------------------------------------------------- |
| bash       | `~/.bash_completions/scorch.sh`           | A `source` line added to `~/.bashrc`                          |
| zsh        | `~/.zfunc/_scorch`                        | `fpath+=~/.zfunc; autoload -Uz compinit; compinit` in `~/.zshrc` |
| fish       | `~/.config/fish/completions/scorch.fish`  | fish itself                                                   |
| PowerShell | The PowerShell profile                    | PowerShell itself                                             |

To set it up yourself instead, such as in a dotfiles repository, `scorch --show-completion` prints the script for the current shell without writing anything. The script asks `scorch` for the completions on each Tab, so an update needs nothing redone. Both options are left out of `--help`.

To remove completion, delete the script and the line that loads it.

## Update or remove

Updating replaces the command and the library only. The [configuration directory](configuration.md#the-configuration-directory) and keychain entries are kept, so settings, pins, and sign-ins carry over. The [changelog](../CHANGELOG.md) lists what changed in each release.

| Installed with                                   | Update                                                                                                   |
| ------------------------------------------------ | -------------------------------------------------------------------------------------------------------- |
| `uv tool install` from the latest commit         | `uv tool upgrade scorch` fetches the newest commit                                                       |
| `uv tool install` from a tag (`@v0.1.3`)         | Run `uv tool install` again with the new tag; `uv tool upgrade` keeps the installed tag                  |
| `uv tool install` from a release wheel's address | Run `uv tool install` again with the new release's wheel; `uv tool upgrade` keeps the installed version  |
| `uv tool install` from a checkout or a wheel     | Update the checkout or build the new wheel, then run the same `uv tool install` with `--force`           |
| pipx                                             | `pipx install --force` with the new wheel                                                                |
| A virtual environment made with uv               | `uv pip install --reinstall --python .venv-scorch/bin/python` with the new wheel, then `uv pip check --python .venv-scorch/bin/python` |
| A virtual environment made with pip              | `python -m pip install --force-reinstall` with the new wheel, then `python -m pip check`; `--upgrade` keeps a rebuilt wheel of the same version |
| The container                                    | Update the checkout and build the image again                                                            |

To remove the command, run `uv tool uninstall scorch` or `pipx uninstall scorch`, or delete the virtual environment. To remove the container image, run `podman rmi scorch` (or `docker rmi scorch`); it holds no settings or credentials, because those stay in the directory mounted from the host. Removing the command leaves its [shell completion](#shell-completion) script, if you set one up, and the [configuration directory](configuration.md#the-configuration-directory) and keychain entries in place. To remove them as well, first remove each workspace's keychain entry as [credential storage](configuration.md#credential-storage) describes, then delete the configuration directory.

## Build the archives

From the repository root:

```sh
uv build --no-sources
```

This writes `dist/scorch-VERSION-py3-none-any.whl` and `dist/scorch-VERSION.tar.gz`. The wheel holds only the `scorch` package. The source archive is for building and testing Scorch, not a copy of the repository: it holds the package, its tests, the scripts, integration modules, and documents those tests use, `uv.lock`, the README and the logo it shows, the licence, and the security policy. To check both in fresh environments outside the checkout:

```sh
uv run python scripts/check_install.py dist/*.whl dist/*.tar.gz
```

The check installs each archive with pip, checks dependency health, runs the command's help, and produces a local JSON error report. Installing may download dependencies; the checks never contact a chat service. CI's `build` job uploads the archives as the `python-distributions` artifact, and its `python-packages` job runs these checks on them.

## Verify a release

A GitHub release's wheel and source archive come with a `SHA256SUMS` file and a signed build-provenance attestation, which records that a run of this repository's release workflow on the tagged commit produced them. With the [GitHub CLI](https://cli.github.com/) and the downloaded files in the current directory, check the files against `SHA256SUMS`:

```sh
sha256sum --check SHA256SUMS
```

Verify the wheel's attestation:

```sh
gh attestation verify scorch-VERSION-py3-none-any.whl \
  --repo WhiteEyeDoll/scorch \
  --signer-workflow WhiteEyeDoll/scorch/.github/workflows/release.yml \
  --source-ref refs/tags/vVERSION
```

Verify the source archive's:

```sh
gh attestation verify scorch-VERSION.tar.gz \
  --repo WhiteEyeDoll/scorch \
  --signer-workflow WhiteEyeDoll/scorch/.github/workflows/release.yml \
  --source-ref refs/tags/vVERSION
```

Each `gh attestation verify` must report a verified attestation; install nothing that fails either check.

## Container

The [`Containerfile`](../Containerfile) at the repository root builds an image from your checkout with the locked runtime dependencies only. No image is published: you build it by hand. CI builds one only to check that it still builds and that `scorch --version` runs in it without a network. With Podman, build the image:

```sh
podman build -t scorch .
```

Run it with your configuration directory, here to preview a cleanup:

```sh
podman run --rm -it --userns=keep-id:uid=1000,gid=1000 \
  -v ~/.config/scorch:/home/scorch/.config/scorch:Z \
  scorch --workspace work messages delete --older-than 30d --preview
```

- With Docker, build with `docker build -f Containerfile -t scorch .`. Podman reads [`.containerignore`](../.containerignore), which lets only the package sources, `pyproject.toml`, `uv.lock`, the README, and the licence into the build context. Docker does not read that file; the image still holds only what the `Containerfile` copies.
- The base image is Fedora 45 by tag, not by digest, so a rebuild picks up Fedora's security updates.
- The image runs Fedora's Python 3.14, not its default 3.15: every locked dependency has a 3.14 wheel, while PyYAML has none for 3.15 yet. Dependencies are installed from wheels only, so the build fails rather than compile one, and needs no compiler.
- Arguments after the image name go to `scorch`; without any, it prints the help.
- The configuration directory must exist on the host before the first run: Podman refuses to mount a missing one (`statfs … no such file or directory`). Create it with `mkdir -p -m 700 ~/.config/scorch`.
- The image runs as a user with the fixed UID 1000. Rootless Podman maps that to a different host user unless you pass `--userns=keep-id:uid=1000,gid=1000`. Without it, the private configuration files cannot be read through the mount, and Scorch says `--config-dir must be a directory you can read`. With Docker, run as your own user instead: `--user "$(id -u):$(id -g)"`.
- A container has no OS keychain, so the workspace's credentials must be in the file store. A sign-in inside the container saves there on its own; for a workspace signed in on the host with the keychain, run `scorch --workspace work config set credential-store file` on the host first.
- Use `-it` for anything that prompts: `auth login` and `auth reset`, unless they are given every value and the method needs no approval in the browser, `config` without options, and runs you confirm by typing `DELETE` or another subcommand's name. Unattended runs, such as from a timer, leave out `-it`, need `--no-confirm`, and print JSON without a terminal, exactly as on the host.

### Signing in and setting up in the container

You can do everything in the container, without installing Scorch on the host. A shell function keeps the commands as short as on the host; the example signs in to Slack:

Create the configuration directory:

```sh
mkdir -p -m 700 ~/.config/scorch
```

Define a shell function that runs the container with it:

```sh
scorch-container() {
  podman run --rm -it --userns=keep-id:uid=1000,gid=1000 \
    -v ~/.config/scorch:/home/scorch/.config/scorch:Z \
    scorch "$@"
}
```

Sign in: approve the Slack app on any device, then paste back the address.

```sh
scorch-container --workspace work auth login --provider slack --no-browser
```

Choose the channels and exclusions, answering the prompts.

```sh
scorch-container --workspace work config
```

Check the sign-in:

```sh
scorch-container --workspace work auth check
```

Then preview:

```sh
scorch-container --workspace work messages delete --older-than 30d --preview
```

- Plain `auth login` cannot open a browser from the container and stops, suggesting the method's `--no-browser` when the provider can approve on another device, and its other sign-in methods. For Slack, [headless machines](providers/slack/sign-in.md#headless-machines) walks through the approval and the address to paste back.
- To paste credentials instead, such as a Slack [browser session](providers/slack/sign-in.md#browser-session-sign-in)'s token and cookie, use `auth login --method browser-session`. Each provider's [sign-in guide](providers/README.md) says which methods it offers.
- Everything is saved in the mounted directory on the host, so the next container run, or Scorch installed on the host, uses the same sign-in and settings.
- Add the function to your shell's startup file to keep it. For Docker, change `podman` to `docker` and the `--userns` option to `--user "$(id -u):$(id -g)"`.
