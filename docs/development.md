# Development guide

[Documentation index](README.md) · [Test suite](testing.md) · [Design overview](design/README.md) · [Library](library.md)

How to set up a checkout, run the checks, and test against a real workspace without risking real data. Run every command from the repository root.

Read [CONTRIBUTING.md](../CONTRIBUTING.md) first: it covers what to read before writing code, the check to run, and what review looks for.

## Set up and run the tests

Scorch needs Python 3.14 or newer and [uv](https://docs.astral.sh/uv/). Install the locked environment:

```sh
uv sync --locked
```

Then run the test suite:

```sh
uv run pytest
```

The suite never talks to a chat service. `pytest-socket` allows connections only to `127.0.0.1` and `::1`, even for a single test, and the SDK tests use local HTTP servers. The guard does not cover child processes, so subprocess tests must stay local and read-only. Autouse fixtures replace the OS keychain with an in-memory fake, point `HOME` and `XDG_CONFIG_HOME` at a temporary directory, and clear Scorch's environment variables, so no test touches your real keychain or configuration. The [test-suite guide](testing.md) explains the layout, fakes, and isolation rules.

## Checks

Each tool is a locked development dependency. The [release check](#release-check) runs the equivalent of each command below, building into `dist/release-check/`.

Lint every Python file:

```sh
uv run ruff check
```

Check the formatting:

```sh
uv run ruff format --check
```

Check the types:

```sh
uv run ty check
```

Look for duplicated code:

```sh
uv run pylint $(git ls-files --cached --others --exclude-standard '*.py')
```

Check the spelling:

```sh
git ls-files -z --cached --others --exclude-standard | xargs -0 uv run codespell
```

Run the test suite with coverage:

```sh
uv run pytest --cov --cov-report=term-missing --cov-report=xml
```

Build the wheel and the source archive:

```sh
uv build --no-sources
```

Install each of them in a fresh environment and run the installed CLI:

```sh
uv run python scripts/check_install.py dist/*.whl dist/*.tar.gz
```

Ruff and ty take no directories: they check every Python file Git does not ignore, and `ruff format` also formats the Python examples in Markdown documents. pylint finds no files itself, so it is handed the same ones; it runs only its `duplicate-code` check, because ruff has none, and the [coding conventions](conventions.md#enforcement) say what it compares. codespell is handed every file Git does not ignore, documents, SVG images, and dotfiles such as `.gitignore` included, and skips only the generated lockfile `[tool.codespell]` lists; the helper refuses to run pylint or codespell with an empty file list, which would let them pass without checking anything; a deliberate misspelling in a test, such as a field name that must be refused, carries an inline `codespell:ignore WORD`. `pyproject.toml` selects whole rule families rather than ruff's default set or rules picked one by one, so rules a ruff upgrade adds to a family apply too and are dealt with when they report something. Each rule it leaves out is in its `ignore` list with the reason, or, when only tests, the live suite, or the scripts need it left out, in a per-file exemption for that code; `src` has none. Each family and rule carries a short description. Beyond PEP 8 (pycodestyle and pep8-naming) and import order at 88 columns, the families cover bug patterns, blind `except`, naive datetimes, commented-out code, simplifications, performance, async code, exceptions, pytest usage, security, and typing imports, plus the banned types and the complexity and argument limits of the [coding conventions](conventions.md#enforcement). Coverage counts statements and branches in `src/scorch`, `scripts`, and the live suite's library modules and commands (`integration/directory.py`, `cli.py`, `target.py`, `seeding.py`, and `create_test_data.py`, and each provider's live target, seeding, and tools, such as Slack's `integration/slack/target.py` and `seeding.py`, as `[tool.coverage.run]` in `pyproject.toml` lists them), including Python subprocesses, and must stay at or above **95%**. Plain `uv run pytest` skips coverage and is faster.

## Release check

Run every automated release check from the checkout:

```sh
uv run --locked --group release python scripts/check_release.py
```

The default stage, `all`, runs every check below in order and stops at the first failure. It never publishes anything and never uses chat credentials. Installing dependencies and querying the vulnerability database need network access unless cached.

| Stage      | Checks                                                                                                                                                      |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `quality`  | No whitespace errors in any tracked or new file, committed or not; relative links in tracked Markdown documents reach tracked files or directories, and their anchors reach a heading; lint, formatting, types, duplicated code, and spelling |
| `tests`    | The test suite with coverage                                                                                                                                |
| `build`    | Builds the wheel and source archive into `dist/release-check/`, replacing what was there                                                                    |
| `packages` | Checks the archives already in `dist/release-check/` without building them: their contents (the source archive may hold only files Git tracks, so stage or remove anything new first), an install of each in a fresh pip environment, and the test suite run from the unpacked source archive in its own locked environment |
| `audit`    | Audits the locked runtime dependencies with the `pip-audit` locked in the `release` group; the report goes to `.cache/release-check/dependency-audit.json` |

Run one stage with `--stage NAME`; only `all` and `audit` need `--group release`. `packages` on its own checks the archives an earlier `build` left, as CI does with the archives its build job made; `all` builds them first. The helper uses uv's own cache; only the audit keeps its cache and report under `.cache/release-check/`. Documents may link to repository files the source archive does not ship, because links are checked on the checkout. The helper needs POSIX process groups: every command has a 10-minute limit, and on a timeout, an interruption, or a failure the helper kills the command's whole process group before exiting.

[CI](../.github/workflows/ci.yml) runs on pull requests and on pushes to the default branch; a newer push to the same pull request or branch cancels the older run. It runs `quality`, `audit`, and `actions-lock` first. When `quality` passes, `tests` (on Python 3.14 and 3.15), the [minimum-version tests](#dependency-versions), a build of the [container image](packaging.md#container) that then runs `scorch --version` without a network, and the `build` job run in parallel. The `build` job runs `build`'s command and nothing of the project's: no environment sync and no tests. It uploads the archives as `python-distributions` and records their SHA-256 digests as a job output. The `python-packages` job then runs `packages` on those archives without building them again. Every job has read-only repository permissions and checks out without keeping Git credentials, every job that runs uv installs the version the workflow pins, and none publishes. The release workflow reuses these jobs. The jobs upload `coverage.xml` for each Python version, the audit report, and the archives. Once a week a scheduled run repeats the two audits alone, since a new advisory can affect an unchanged lock file and a tag can move upstream. The workflows name each action by its exact version tag, and [`actions.lock`](../.github/workflows/actions.lock), written by the [`gh actions-lock`](https://github.com/github/gh-actions-lock) extension, locks every action they use, transitive ones included, to a commit; the `actions-lock` job checks that each one has an entry and that its tag still names the locked commit. After adding an action or changing a `uses:` line by hand, run `gh actions-lock` and commit the lockfile with the change. A separate [CodeQL workflow](../.github/workflows/codeql.yml) analyses the Python code and the workflows themselves for security problems, with CodeQL's `security-extended` queries, on the same events and weekly; it alone may write security findings. Code quality is left to the `quality` job.

### Dependency versions

`uv.lock` pins every version the checks use. The ranges in `pyproject.toml` are what installs from the archives resolve against, so they must be honest:

- Each runtime and test-tool minimum is the lowest version the test suite passes with. The CI job `lowest-dependencies` resolves every direct dependency to its minimum and runs the suite; when it fails, raise the minimum that broke it. Ruff, ty, pylint, codespell, and pip-audit run only at their locked versions, and their findings change between releases, so their minimums are those versions: a lock update that moves one, such as Dependabot's, is followed by raising its minimum by hand.
- Upper caps are kept only where Scorch depends on behaviour a release may change, each with its reason beside it: Typer below the next unchecked minor version (the [private Click import](#typers-bundled-click)), pydantic below 3, because the payload models use `pydantic.MISSING`, which pydantic marks as experimental, and each provider's SDK and the libraries its session relies on, such as Slack's `slack-sdk`, `aiohttp`, and `yarl` below their next major version, which the transport tests check; a provider's SDK integration notes, under [providers](providers/README.md), give the reasons for its own.
- Dependabot updates `uv.lock` only, weekly and grouped, and never raises a minimum or a cap; changing one is a deliberate edit. It also groups the workflow's action updates and regenerates their `actions.lock` entries in the same pull request. Both wait a week after a release before proposing it. The uv version in the workflows is raised by hand.

Run the minimum-version tests locally in their own environment. They rewrite the lock file, so commit any change of your own to it first:

```sh
UV_PROJECT_ENVIRONMENT=.cache/lowest-direct uv run --resolution lowest-direct --upgrade pytest
```

Then restore the lock file:

```sh
git restore uv.lock
```

### Typer's bundled Click

The CLI has one escape hatch. Typer vendors Click as the private `typer._click` since 0.26, yet the CLI needs Click names Typer does not re-export, such as `Context` and `UsageError`. `scorch.cli._click` is the only module that imports them or reaches them by attribute, and lists them in its `__all__`; `pyproject.toml` caps Typer below 0.30, the first release not checked for them, so a release that moves them cannot break an install. Raise the cap only after checking every name in `scorch.cli._click.__all__` in the new release and running the test suite on it; 0.28 and 0.29 were checked that way. One provider's SDK installs the public `click` package too, but its classes are not Typer's, so catching or subclassing them would miss Typer's own: no Scorch module imports it, and `tests/cli/test_click_imports.py` fails if one does.

### Versions, release names, and tags

The version lives only in `pyproject.toml` (`uv version --bump minor` changes it). Each minor release also has a volcano name in [`src/scorch/cli/release.py`](../src/scorch/cli/release.py), shown by `scorch --version` (`scorch v0.1.3 (Surtsey)`). Patch releases keep their minor release's name. A version without a name fails the test suite, so bumping the minor version means adding the next volcano in the same change.

Pushing a tag `vVERSION` runs the [release workflow](../.github/workflows/release.yml). A read-only job first refuses a tag that is not on the default branch, differs from the project version, names a version without a release name, or names one whose [changelog](../CHANGELOG.md) entry is missing or still says "unreleased". The workflow then reruns every CI job on the tagged commit, without restoring a cache. Its last job downloads the archives, refuses any file that does not match the digests the `build` job recorded, since the jobs that checked the archives ran project code, and attests their build provenance. It then creates a **draft** GitHub release titled `Scorch vVERSION (Name)` with the wheel, the source archive, a `SHA256SUMS` file of those digests, and generated notes. Only that last job may write to the repository or sign an attestation, and it checks out nothing and runs no project code. Nothing is published: a maintainer reviews the draft and publishes it after the signoff below. [Verify a release](packaging.md#verify-a-release) shows how a user checks the attestation.

A passing release check is **not** approval to publish. Before a release:

- Replace "unreleased" in the version's changelog heading, such as `## v0.1.3 (Surtsey), unreleased`, with the release date; the release workflow refuses the tag until then.
- Commit the release and rerun the check from a clean checkout.
- Review the tracked files and the reachable Git history for credentials and personal or machine-specific data.
- Verify the release URLs and the installation instructions.
- Review dependency licences and redistribution obligations.
- Confirm the private vulnerability-reporting channel, and that every change in the release was reviewed by a person as the [security policy](../SECURITY.md#areas-that-need-human-review) requires.

## Testing against a real workspace

Use a disposable workspace, or at least a disposable channel, and preview every plan before applying it. Sets, such as Slack's `set:public_channels`, can include archived channels and channels you never joined, so check the channel IDs in the plan, not just the reference you typed. A provider's page of observed behaviour, under [providers](providers/README.md), records what Scorch relies on and which live test checks it.

### Disposable test data

`integration/create_test_data.py` creates messages, replies, uploads, and reactions to clean up, in a workspace of the [integration tests'](#integration-tests) configuration directory, set up with `python -m scripts.integration_tests --init`. It refuses your real configuration directory and any directory not set up that way, so test data goes only to the disposable workspaces signed in there, and reads credentials through the same stores as the CLI, including token renewal. The alias's provider decides how each item is made: its live suite's `seeding.py`, such as Slack's `integration/slack/seeding.py`, sends the requests, and the shared `integration/seeding.py` keeps the manifest and the order of the items. What each provider's items look like is in its documents, under [providers](providers/README.md).

Run it as a module from the repository root. Name each channel with a message count from 1 to 999999, by its name or ID as the provider's channel syntax writes them; sets and patterns are refused. Show the account, the resolved channels, and the plan, creating nothing:

```sh
uv run python -m integration.create_test_data --workspace sandbox testing:100 testing-private:25
```

Create ten numbered messages, one message of every shape, two replies, three uploads, and two reactions on every numbered message:

```sh
uv run python -m integration.create_test_data --workspace sandbox testing:10 --shapes --threads 2 --files 3 --reactions fire,tada --apply
```

Create without asking, in another directory set up for the integration tests:

```sh
uv run python -m integration.create_test_data --config-dir ./sandbox-config --workspace sandbox testing:100 --apply --no-confirm
```

| Option              | Creates in each channel                                                                 |
| ------------------- | --------------------------------------------------------------------------------------- |
| `CHANNEL:COUNT`     | `COUNT` numbered plain messages                                                         |
| `--shapes`          | One message of each of the provider's shapes, such as formatted, long, or edited text   |
| `--threads N`       | `N` replies to the first numbered message, where the provider places a reply            |
| `--files N`         | `N` small text uploads, each shared with a message                                      |
| `--reactions NAMES` | Each comma-separated emoji, by the provider's name for it, on every numbered message    |

Safeguards:

- It previews by default. Nothing is created without `--apply`, and without a terminal only with `--apply --no-confirm`; `--no-confirm` alone does nothing.
- Channel references and emoji names the provider does not take are refused before any request. Every channel is resolved and checked before the first request, and the credentials must still sign in as the account recorded when the alias signed in. The same channel named twice, once by name and once by ID, is refused.
- The channels you name are where data goes, even if they are outside your cleanup channels or protected; cleanup exclusions do not apply to creating test data.
- It never edits or deletes existing data. A shape that is edited, or otherwise changed after it is posted, changes only the message it just posted.
- Each run writes a private manifest that records every request before it is sent and what it created once the service answers, never credentials. If a run fails or is interrupted, **the request in flight may already have succeeded**: check the workspace and the manifest before running again. The command never resumes or retries on its own.

The manifest goes under `.cache/test-data/`, readable only by you, or to the new file `--manifest` names; an existing file or link there is never replaced. It records the batch, the provider and alias, the account, the channels, the plan, every confirmed item with its message ID or upload ID, and the request in flight. Before each request the command saves the manifest by the same private atomic write as `config.yaml`; if a save fails, it stops. A shape that needs a second request is confirmed first and its follow-up recorded separately, with the message's ID. An answer counts as confirmed only once its save succeeded, so a pending record may describe a request that was never sent or one that succeeded: the manifest is for inspection, not a queue to replay.

## Integration tests

`integration/` runs the real `scorch` CLI against a disposable workspace. What every provider shares is here: the runner, `scripts/integration_tests.py`, the suite's configuration directory (`integration/directory.py`), the options and the `live_run`, `live`, and `channel` fixtures in `integration/conftest.py`, what every provider's live target does to start and end a run (`integration/target.py`), the helpers in `integration/support.py`, and the live tests every provider runs alike, such as moving credentials between stores. Each provider's own live tests live in its package beside its target, which `live` opens for an alias of that provider as `TARGET` in its `target.py`, and its documents say what they cover, such as [Slack's live tests](providers/slack/live-tests.md) in `integration/slack/`.

These tests are not part of `uv run pytest`. The runner lifts the socket guard, requires an explicit acknowledgement, and clears Scorch's own `SCORCH_*` variables from the suite's environment, so your settings never steer the commands it runs.

The suite runs against its own configuration directory, never yours: by default `scorch-integration` beside your real one (`~/.config/scorch-integration`), or the directory `--config-dir` names. Set it up once:

```sh
uv run python -m scripts.integration_tests --init
```

Then sign in its aliases there as usual. The tests choose their own channels, so the aliases need none configured. Sign in a Slack alias, for example:

```sh
scorch --config-dir ~/.config/scorch-integration --workspace sandbox auth login --provider slack --method browser-session
```

Then run the suite:

```sh
uv run python -m scripts.integration_tests --workspace sandbox --acknowledge-disposable
```

Run only some of its tests, here those about reactions, stopping at the first failure:

```sh
uv run python -m scripts.integration_tests --workspace sandbox --acknowledge-disposable -k reactions -x
```

Here `sandbox` is the alias of a workspace whose contents you are willing to lose. The suite runs the tests of the alias's provider. `--setup-workspace` names a second alias of the same person for the suite's own setup and seeding, when the tested sign-in lacks the permissions those need; a provider's live-test document says when it does.

How a run works:

- Each test works in channels it creates under the run's tag: `--tag`, 1–20 lowercase letters, digits, or `-`, starting with a letter or digit, or a random one without it. Use each tag once: a finished run's channels keep their names, so a second run with the same tag can collide with them when it creates its own. `--keep` leaves what the run created in place for inspection.
- Tokens renew in place, as for any command, so nothing is copied or written back.

The suite edits its directory's settings and pins freely, so it guards that directory:

- It always refuses your real configuration directory, whether it is the default one or the one `SCORCH_CONFIG_DIR` names, a directory `--init` has not marked, and one whose `config.yaml`, `credentials.yaml`, or `pins.yaml` is a link (saving `config.yaml` follows links, so a linked file would let the suite edit the settings it points to).
- One run uses the directory at a time: the marker is locked for the run, and the lock goes with a killed run.
- A run starts by clearing what a killed run may have left: the tested alias's saved exclusions and the directory's pins.

## Packages

[Installation](packaging.md) covers the wheel, the source archive, and the container. Building needs no credentials and never contacts a chat service, but downloads dependencies and build tools. The clean-install checker is [`scripts/check_install.py`](../scripts/check_install.py); its tests are in `tests/scripts/`.
