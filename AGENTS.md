# Agent guidance

Instructions for coding agents working in this repository.

Scorch is a tool that deletes people's personal chat history.

Everything in [CONTRIBUTING.md](CONTRIBUTING.md) applies to you too. This file adds what an agent must do differently: what to read, what never to run, when to stop and ask, and how to report.

## Read first

Read this file and every document below in full before you start, not only the parts that seem to match the task: a rule you skipped still applies. The same holds for the user's instructions and any plan you are given.

- [Coding conventions](docs/conventions.md), before writing any code. They override local precedent: code that breaks them is refactor debt, not an example.
- [Design overview](docs/design/README.md) and the design document for the area you change. Read [cleanup execution](docs/design/cleanup-execution.md) before changing authorization, discovery, retries, fallbacks, or cancellation.
- [Test suite](docs/testing.md), before writing tests.

The code is the current behaviour and the design documents are the current design. When they disagree, report the discrepancy instead of silently choosing one.

## Safety contracts

These hold for every change. Weakening one is a contract change that needs the user's decision, never a simplification or a way to make a test pass.

1. A preview changes nothing. A change needs a change subcommand, `messages delete`, `messages redact`, `files delete`, or `reactions remove`, without `--preview`, then its name typed in capitals, such as `DELETE`, or `--no-confirm`, which `--preview` refuses; no other option, and no environment variable, starts one. [CLI: preview and confirmation](docs/cli.md#preview-and-confirmation)
2. A run covers one workspace and explicit channel references. Sets and patterns are expanded and exclusions subtracted by channel ID before discovery; an empty scope never means all channels. [Architecture: channel selection](docs/design/architecture.md#channel-selection-belongs-to-the-provider)
3. Saved exclusions survive `--include`, and per-run exclusions only add to them; only `config remove exclude`, `config clear exclude`, or `config set exclude` removes one, and each names the exclusions it removed. [Configuration: protecting channels](docs/configuration.md#protecting-channels)
4. The confirmed plan is frozen, and before the first change `apply()` checks it again in full. [Revalidation](docs/design/cleanup-execution.md#revalidation-before-the-first-change)
5. Search only proposes candidates. Authoritative reads confirm each one, and a truncated read or an unverifiable candidate stops discovery. [Discovery](docs/design/cleanup-execution.md#discovery)
6. A change whose outcome is unknown, and a single-use OAuth exchange, are never sent again. Only a definitive refusal permits the fallback the user selected. [Outcomes and fallbacks](docs/design/cleanup-execution.md#outcomes-and-fallbacks)
7. Deleted, redacted, taken out, already gone, failed, and unattempted stay separate; a rate-limit wait is not progress; cancellation keeps the known outcomes and implies no rollback. [Cancellation](docs/design/cleanup-execution.md#cancellation-and-teardown)
8. A file is deleted whole only when every share the service places is in scope, or, when the user asks to reach everywhere, when no excluded channel holds it or is where a message of the user's not sent yet that links it is to be sent, as far as the provider can tell; otherwise only the user's own shares in the selected channels are taken out, and the file stays wherever else it is shared. Shares the service counts without placing, and shares beyond the selected channels that a deletion reaches, are counted in the plan and warned about at confirmation; the unreported-share limitation stays stated and warned about. [Files](docs/design/cleanup-execution.md#files)
9. Credentials, raw SDK exceptions and responses, and message text never reach errors or logs; verbose output is opt-in. [Presentation and privacy](docs/design/cleanup-execution.md#presentation-and-privacy)
10. Configuration, credential, and pin files are written privately and atomically, serialized against concurrent writers, and refused when anyone else can change them. [Credentials](docs/design/cleanup-execution.md#credentials-and-concurrent-runs)
11. The cleanup engine imports no application, CLI, Rich, Typer, or provider code (such as Slack's or `slack_sdk`). The application layer imports no front end, Typer, Click, or Rich. A front end, such as the CLI, opens no provider and runs no engine cleanup but through the application layer, and reaches providers only through shared interfaces. Only a provider's own package and the registry import provider code. [Architecture](docs/design/architecture.md#dependency-direction)

## Never, unless the user asks for it explicitly

- Run anything that contacts a chat service with real credentials: the live suite (`python -m scripts.integration_tests`), `python -m integration.create_test_data`, or a cleanup command against a real workspace. When the user authorizes one, keep to the scope they named. The one exception is the disposable [local Zulip server](docs/providers/zulip/local-server.md) on this machine, which `integration/zulip/server.py` starts and removes.
- Commit, push, create branches, tag, or publish.
- Lower the coverage threshold, add coverage exclusions, or turn off the socket guard or warnings-as-errors.
- Put real credentials, workspace or user IDs, message text, or machine-specific paths into source, tests, documents, or examples.

## Stop and ask

- Before changing a safety contract above, or anything in authorization, scope or identity checks, changes and retries, OAuth, credential storage, dependencies, CI, or the release workflow, or anything users or scripts depend on: output formats, codes and exit statuses, file formats, options, environment variables, and the library API. Name the area, so the human review that every change gets before merging covers it.
- When a rule in the conventions does not fit the right fix. Propose changing the rule, in the same change, with the reason.
- When code and documentation disagree and the intended behaviour is unclear.

A review-only request does not authorize edits. Keep the user's uncommitted changes.

## How to work

- Read the code you change or judge in full: whole functions, their callers, their tests, and the design document that covers them. A keyword search only finds where something is named; the context that decides how it behaves is around it. Never conclude that something is missing, unused, or safe from search results alone.
- Keep behaviour-preserving cleanup apart from intentional contract changes, and call the latter out.
- Keep each component to its [responsibilities](docs/conventions.md#component-responsibilities): put a rule in the component that owns it, and extend that owner's interface instead of copying its knowledge elsewhere. When a fix seems to need a rule in a second place, say which component owns it.
- Keep shared code and general documents provider-neutral ([provider neutrality](docs/conventions.md#provider-neutrality)). Put what holds for one provider only in its package and under `docs/providers/<name>/`, and treat any other mention as an example to label or a defect to move.
- Refactor instead of bloating. When a change does not fit the code as it is, reshape the code it touches until it does, rather than adding special cases, flags, wrappers, or a parallel path beside it. Judge a change by the code it leaves behind, not by the size of its diff: prefer the smaller, simpler result, and remove whatever the change makes unnecessary.
- Remove replaced code, and update its callers, tests, and documents in the same change. Add no compatibility aliases or shims without an explicit requirement.
- Scorch is below v1.0.0, so no release promises backward compatibility. When an option, output or file format, code, or library interface is wrong, correct it rather than preserve it, and do not narrow the fix to fit the old shape. Such a change still needs the user's decision (see Stop and ask), and a change to anything a released version had goes in the changelog. Being below v1.0.0 never relaxes a safety contract.
- Commits, pull requests, and anything else you publish carry no AI attribution or tool advertising.
- Use the official SDK's named public methods; read the locked version and its documentation before deciding a feature is missing. Do not add a dependency or a second transport to avoid understanding the SDK.
- Run the affected tests first, then the full check: `uv run --locked --group release python scripts/check_release.py`. Stage new files first, because checks may build from tracked files only, and judge a check by its own exit status, never by filtered output. For a documentation-only change, check links and examples against the code and say why the runtime tests were not rerun.

## How to report

After a change, report what changed, what you ran and its result, what failed or could not be checked, and every user-visible contract change. Never claim a check passed without running it.

For a review, list actionable findings first, by severity. Give each a file and line, the scenario that triggers it, its impact, and the evidence. Keep confirmed defects apart from hypotheses, questions, and optional improvements, and say what you did not check. If you find nothing, say so without calling the code safe. Reviewing your own change is not an independent audit. Keep exploit details out of public comments; follow the [security policy](SECURITY.md#reporting-a-vulnerability).
