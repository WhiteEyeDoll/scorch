# Security policy

Scorch deletes messages permanently and stores credentials on your machine. It is early software, written by a person using large language models as a directed tool, and it has **not been independently audited**. Passing tests and code review do not make it safe for conversations that matter.

## Supported versions

Security fixes go into the latest code only. There is no long-term support branch, no backporting, and no promised response time.

## Reporting a vulnerability

**Do not report vulnerabilities, exploit details, credentials, or private conversations in public issues or pull requests.**

Report privately through [GitHub's vulnerability reporting form](https://github.com/WhiteEyeDoll/scorch/security/advisories/new) (**Security → Report a vulnerability**). If that form is not available, open an issue that only asks the maintainer for a private channel, without technical details or attachments. The project has no security email address.

Please include, with synthetic or redacted data:

- the commit or version, your operating system, Python version, and how you installed Scorch;
- the command or API involved and what access it needs;
- what you expected, what happened, the likely impact, and a minimal reproduction;
- sanitized output or a proposed fix, if you have one.

Never send tokens, cookies, authorization codes, client secrets, credential files, or real messages. Table output names accounts and channels; JSON reports identify accounts and channels by ID and never hold a name the service gave, and only `config show`, `config list`, and `config get` repeat the channel references you saved, besides a `config` change naming the exclusions it removed. Verbose table output contains message text, which JSON reports never do. Check every attachment before sending it, even privately.

Reproduce with fake providers or disposable files where you can. Do not test against accounts, workspaces, or data you are not authorized to use; a report is not permission for destructive testing.

If a credential has leaked, revoke it now: deleting the public copy does not invalidate it. If a run may have changed something it should not have, stop further runs and inspect the report and the workspace before trying again, because an interrupted request may already have succeeded.

## Areas that need human review

Every change is reviewed by a person before it is merged. A change in any of these areas needs that reviewer's particular attention. Generated code gets the same scrutiny as handwritten code, and an agent reviewing its own change, or a generated summary, is not an independent review.

- Authorization and confirmation: [preview and confirmation](docs/cli.md#preview-and-confirmation), [authorization](docs/design/cleanup-execution.md#authorization).
- Scope, identity, and the checks before the first change: [discovery](docs/design/cleanup-execution.md#discovery), [revalidation](docs/design/cleanup-execution.md#revalidation-before-the-first-change), [account binding](docs/design/cleanup-execution.md#credentials-and-concurrent-runs), and a provider's own checks, such as Slack's [identity binding](docs/providers/slack/sdk-integration.md#identity-binding).
- Changes, retries, fallbacks, and cancellation: [outcomes and fallbacks](docs/design/cleanup-execution.md#outcomes-and-fallbacks), [cancellation](docs/design/cleanup-execution.md#cancellation-and-teardown), [retries and waits](docs/design/cleanup-execution.md#retries-and-waits) and a provider's own, such as Slack's [bounded retries](docs/providers/slack/sdk-integration.md#bounded-retries-only).
- Sign-in and token renewal: each provider's, such as Slack's [public-client PKCE](docs/providers/slack/sdk-integration.md#public-client-pkce-instead-of-the-sdks-oauth-helpers).
- Credential storage and file writes: [credentials](docs/design/cleanup-execution.md#credentials-and-concurrent-runs), [credential storage](docs/configuration.md#credential-storage).
- Transport safeguards and SDK upgrades: each provider's, such as Slack's [session ownership](docs/providers/slack/sdk-integration.md#session-ownership-and-public-hooks) and [version-sensitive assumptions](docs/providers/slack/sdk-integration.md#version-sensitive-assumptions).
- What errors, logs, and reports may contain: [presentation and privacy](docs/design/cleanup-execution.md#presentation-and-privacy).
- Dependencies, the lockfile, CI permissions, the release workflow, and package contents: [release check](docs/development.md#release-check), [dependency versions](docs/development.md#dependency-versions).

## Disclosure

Coordinate public disclosure with the maintainer so a fix and guidance can be ready; agree on timing case by case. An advisory states the affected versions, the impact, the mitigations, and what is still unknown, without credentials or private data.

For everyday precautions, read [what to keep in mind](README.md#what-to-keep-in-mind) and [protecting the credentials](docs/configuration.md#protecting-the-credentials).
