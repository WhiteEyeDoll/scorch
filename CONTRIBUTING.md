# Contributing

Scorch deletes people's chat history, so a change is judged first on whether it keeps Scorch's safety contracts, and only then on anything else. Small, focused changes with tests are the easiest to review.

## Set up

You need Python 3.14 or newer and [uv](https://docs.astral.sh/uv/). From the repository root, install the locked environment:

```sh
uv sync --locked
```

Then run the test suite:

```sh
uv run pytest
```

The [development container](.devcontainer/devcontainer.json) runs the same `uv sync --locked` when it is created. The test suite never contacts a chat service and needs no credentials. The [development guide](docs/development.md) covers the rest of the workflow: the checks, test data, the live suite, and releases.

## Before you write code

- Read the [coding conventions](docs/conventions.md). They are rules, not suggestions, and they override what nearby code does.
- Read the [design overview](docs/design/README.md) and the design document for the area you are changing.
- Read the [test-suite guide](docs/testing.md). Every behaviour change needs a regression test, at the lowest level that shows it.
- Use synthetic data everywhere: tests, issues, examples, and commit messages. Never include real credentials, workspace or user IDs, or message text.

## Check your change

Run the affected tests while you work, then the full check before you open a pull request:

```sh
uv run --locked --group release python scripts/check_release.py
```

It runs the linters, the type checker, the test suite with coverage, the package builds, and the dependency audit; [release check](docs/development.md#release-check) describes each stage. Do not lower the coverage threshold, add exclusions, or turn off a check to make it pass. For a documentation change, check that links and examples match the current code.

Tests against a real workspace, such as Slack's live suite, are separate. Run them only in a disposable workspace, as the [integration tests](docs/development.md#integration-tests) section describes.

## Pull requests and review

Describe what changed and why, what you ran to check it, and anything users will see differently. When output snapshots change, say what users now see. When a provider protocol's methods or parameters change, add a changelog entry for provider authors: a provider written against the old signature is refused when it opens.

**Tools, including language models.** You may use any tool to write a change, including a language model, but you are its author: you must understand every line, be able to explain why it is right, and have run the checks yourself. "The tool wrote it" is never a reason a change is the way it is. Coding agents work under [AGENTS.md](AGENTS.md).

Reviewers look for concrete defects, not style preferences:

- unintended changes to messages, files, or reactions; a wrong identity, scope, or date limit; a change sent twice after an unknown outcome; private data in output or errors;
- the [architecture boundaries](docs/design/architecture.md) and who owns which resource: each component keeps to its [responsibilities](docs/conventions.md#component-responsibilities), and a rule has one owner;
- [provider neutrality](docs/conventions.md#provider-neutrality): shared code and general documents work for every provider, and only a provider's own code and documents are specific to it;
- tests that exercise failure, cancellation, and teardown, not only the happy path;
- callers, tests, and documents updated together with a changed contract.

Keep behaviour-preserving cleanup apart from intentional contract changes. Every change is reviewed by a person before it is merged; a change to authorization, scope or identity checks, changes and retries, sign-in, credential storage, dependencies, CI, or the release workflow needs that reviewer's particular attention, and the [security policy](SECURITY.md#areas-that-need-human-review) lists those areas.

## Reporting problems

Report security problems privately, as the [security policy](SECURITY.md) describes, never in a public issue. Coding agents follow [AGENTS.md](AGENTS.md) as well as this guide.
