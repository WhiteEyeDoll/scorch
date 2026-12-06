# To do

Planned for a future release. Nothing here is implemented yet.

## Reading saved reports: `scorch report FILE`

JSON cleanup reports hold only IDs, times, counts, and codes: no message text, file names, emoji, channel or workspace names, email, local alias, or selectors as typed. That keeps a saved or shared report free of what people wrote and what anything is called. A `report` command would read such reports back. Like the other commands it is a single noun, and its variations are flags.

`report` never changes anything. Every mode only reads the file and, where it says so, the workspace.

### First version

**`scorch --workspace work report FILE`**: show the report with names.

1. Read the file as a cleanup report, with the same strict model scripts and the live suite use, and refuse anything else.
2. Require the credentials to sign in to the report's `workspace_id` as its `user_id`, and refuse otherwise: other credentials cannot vouch for the IDs.
3. Look the names up again, read only: channel names, the labels of direct and group direct messages, and the account's and workspace's names. One lookup per channel ID, tolerant of each failing; a channel that no longer exists shows its ID and says so.
4. Show the plan or result table as the original run did, with Dates, Scope, Action, and the failure breakdown. Message text and emoji stay unrecoverable by design.

**`--offline`**: the same table from the file alone, with IDs where names would be. It signs in to nothing, so it works without credentials, on another machine, or for a workspace that is no longer reachable.

**`--check`**: compare the report with the workspace now. For each item the run planned or recorded as failed, read whether it still exists, and say so: for example, 117 of 120 deleted messages are gone and 3 still exist, and both failed messages are still there. It audits a past run, which matters after scheduled runs, after a service's search lag (Slack's, for one), and after an outcome the report records as unknown. Like `auth --check`, it verifies without changing anything.

### Later

**Several files**: `scorch report runs/*.json` adds up what was deleted, redacted, already gone, and failed across many runs, such as a timer's, with the failures grouped by reason. It needs no credentials: the reports hold every count.

**`--check --verbose`**: also show the text of failed messages that still exist, read live and shown in the table only. It is the only way to see content again, and it needs the credentials, so saved reports still never hold any.

### Not in `report`

Retrying a report's failures is a change, and every change goes through a cleanup command's preview, confirmation, and fresh discovery. It belongs there, for example as `messages --from-report FILE --delete`, which would plan only the report's failed items and confirm them as usual ([applying a saved preview](#applying-a-saved-preview---from-report-file)). `report` stays read-only.

Comparing two reports channel by channel is left out: a diff of IDs is rarely what someone needs, and totals across files cover most of it.

### Open question

How much of the original run's context, such as the selectors as typed, is worth reconstructing from the current configuration, which may have changed since the run.

## Applying a saved preview: `--from-report FILE`

A large discovery is slow: wide selections, history scans, and a service's search lag and retries (Slack's, for one) can take many minutes, and today a change repeats all of it, because `--delete` discovers afresh. A preview could save its plan as JSON instead, such as `scorch --output-format json messages --older-than 1y --verbose > plan.json`, and a later run would change those items, such as `messages --from-report plan.json --delete`, without searching again. One option would serve both this and retrying a result report's failed items.

What a saved plan holds already. A `--verbose` JSON preview lists every planned item by ID, with its channel ID and time, and holds no text, names, or emoji. Two things are missing:

- Reactions: an entry leaves out the emoji's name, which is content, so it cannot say which reaction to remove. Either the run removes every one of the user's reactions on the listed message that is still in scope, or the name is kept in JSON for saved plans only, which the privacy rule for reports would have to allow.
- Lean previews list no items, only counts. Saving a plan needs `--verbose` or an option of its own, such as `--save-plan FILE`, which also keeps the plan out of standard output.

What the run must still do, because a file is not a plan the engine can trust:

- Read every item again with an authoritative read before planning it (contract 5): it may be gone, edited, or shared somewhere new, and the file may have been edited. A saved plan replaces the search, not the confirmation. The run then previews, confirms with `DELETE`, and revalidates as now; nothing is changed from the file directly.
- Check the file against the run: its strict, versioned model, the same `workspace_id` and `user_id` as the signed-in account, and the subject and action.
- Apply today's scope to it (contracts 2 and 3): drop items in channels that are now excluded, or no longer resolved by the selection, and say how many.
- Decide what the date limits mean. The file's limits were computed when it was saved: `--older-than 1y` then is not `--older-than 1y` now. Either the file's limits stand, as a narrowing only, or the run's own limits must be given and the stricter of the two wins.
- Keep the three subjects alike: files already re-read each file before deleting it, and messages and reactions would need the same per-item reads.

Open questions:

- Cost. Re-reading items one by one is not free: for a large plan, the platform's rate limits on per-item reads may make it slower than one search. Batching by channel and time range, as discovery does, may be needed, and the gain has to be measured live before this is worth building.
- Age. Whether a file older than some limit should be refused, or only warned about, since everything in it is re-read anyway.
- Design. The [architecture](docs/design/architecture.md#goals-and-non-goals) says plans are never saved as authorizations or resumed later. This stays true only if the file is treated as a list of candidates, never as a confirmed plan, and the design documents must say so.

## Debug trace: what Scorch decided

`--debug` traces each request and where an unexpected error happened. The trace could also say why a run takes the path it does, so a slow or surprising run explains itself without reading the code:

- The provider's own error code beside a request that the service refused with HTTP 200, such as Slack's `missing_scope` or `not_in_channel` in an `"ok": false` answer. A provider's adapter reads that code where it turns the answer into an error (Slack's in `providers/slack/boundary.py`), so it would come from there, not from the HTTP layer, which never reads a body.
- Discovery decisions: one search across every selected channel or one per channel, and why (for example "3 pages for 2 channels"); candidates found and confirmed per step, as counts; a fallback from the reaction index to a history scan; the permission evidence a channel listing carried for sets and patterns.
- How each refused change was classified: a definitive refusal that continues, a stop, a refusal that permits the fallback, or an outcome that is unknown, by code and never by item.
- Phase timings: sign-in, channel resolution, each discovery step, confirmation wait, and the changes.

Each would be a new provider-neutral event in `providers/events.py`, carrying counts, codes, and kinds only, never IDs, names, or content, with the same privacy tests as the request trace. Like the request trace, an event a provider sends after a change was sent must drop its observer's failure.

## External provider plugins

The built-in providers are listed in `_BUILTINS` in `providers/registry.py`; any other provider has to be registered by an embedding script, which then runs the CLI itself. Installed plugins would let the `scorch` executable find providers that ship separately, through a `scorch.providers` entry-point group whose entries name a `Registration`.

Open questions:

- Trust. A plugin runs with the user's credentials and can delete their history, so loading one may need an explicit opt-in per plugin, such as a configured allow-list, rather than following whatever is installed.
- Name collisions. A plugin must not replace a built-in or another plugin; the registry already refuses a second registration under one name, but the CLI must say which plugin failed to load.
- Compatibility. A plugin written against another version of the protocols is refused by `conforms()` when it opens; the protocols may need a version the plugin declares, and protocol changes then need a note in the changelog for provider authors.
- Failure isolation. A plugin that fails to import, for example because its SDK is missing, should leave the other providers usable and be reported, unlike a broken built-in, which fails loudly.
- Optional built-ins. The same question arises if a built-in moves to an optional dependency group (`scorch[name]`).

## Configuration by key: `config KEY VALUE`

`config` has a pair or a trio of options for every setting (`--include`, `--remove-include`, `--clear-include`, and the same for exclusions), and each new setting adds more. Instead, a setting would be named by a dotted key that follows `config.yaml`, such as `providers.slack.workspaces.work.include`, with shell tab completion for the keys and for the saved entries. One code path would read, check, and write every key, and a new setting would need no new option.

What it has to keep:

- **Saved exclusions are never dropped by accident** (safety contract 3). Setting a whole list, as `config ...exclude "[a, b]"` would, silently removes every exclusion it leaves out. Lists therefore need verbs that say what happens: add, remove, and an explicit clear or replace, as `git config --add` and `--unset` do, with replacing an exclusion list stated as removing what it drops.
- **Keys with side effects.** Changing the credential store moves credentials, and removing an inclusion or exclusion drops its pins. These stay the command's work, not a plain write of a value.
- **Validation at the edge.** A value is parsed once into the same models `config.yaml` is read with, and the whole file is checked before anything is written. A value such as `"[test-1, test-2]"` needs one documented syntax that survives shell quoting.
- **The file layout becomes an interface.** Keys mirror `config.yaml`, so renaming a field there renames a key that scripts use.

Open questions:

- Full paths, or keys relative to the selected workspace (`scorch --workspace work config add exclude test-1`), which are shorter and keep `--provider` and `--workspace` as the one way to choose a workspace.
- Whether `--show` and `--list` become `config get KEY` and `config list`.
- How completion is installed (Click's shell completion, enabled per shell), and whether completing saved entries may read `config.yaml` on every key press.

## Pruning the test suite

The suite has about twice as many lines as the code it tests. Much of it was added one fix at a time, so one behaviour is often checked in several places and at several layers, and the suite costs more to run, read, and change than the protection it gives. Prune it without losing what it guards:

- Keep each rule's test with the component that owns it ([component responsibilities](docs/conventions.md#component-responsibilities)), and drop the copies that check the same rule again through another layer, such as a provider's rule repeated through the CLI.
- Merge near-identical tests into parametrized ones, and run behaviour the three subjects share as one test parametrized across messages, files, and reactions.
- Drop tests that assert private attributes, internal call order, or long prose, which the [conventions](docs/conventions.md#tests) already rule out.
- Keep one snapshot per distinct layout rather than one per variant of it.
- Remove a test only when breaking the code it guards still fails another test, and say which. Safety-contract tests, such as the privacy canaries, revalidation, and outcome accounting, stay unless an equivalent one remains. The coverage threshold is never lowered to make a removal pass.

## Simplifying the code

Parts of the code are more complicated than the behaviour needs: features and fixes were added faster than the code around them was reshaped. Simplify it without changing what it does:

- Start with the largest modules and the functions closest to the size limits, and reshape them along their [responsibilities](docs/conventions.md#component-responsibilities) until the special cases, flags, and parallel paths are gone.
- Keep each simplification a behaviour-preserving change of its own, apart from any contract change, with every safety contract and its tests left in place.
- Do it alongside [pruning the test suite](#pruning-the-test-suite): tests bound to internals make a refactor look riskier than it is.

## Checking what Slack's provider assumes

Slack's provider relies on five behaviours that no live test confirms. Each should end as a row in [Slack's observed behaviour](docs/providers/slack/behaviour.md) that names its basis:

- **Hidden history on a free plan.** [Verifying search hits](docs/providers/slack/design.md#verifying-search-hits) assumes Slack marks even an exact single-timestamp read of hidden history with `is_limited`. The test workspace is on a paid plan, so this was never observed. If Slack does not mark it, a hidden message is reported as gone from search instead of stopping the run.
- **One search for several channels.** Discovery across several channels uses one search without `in:`. That it finds what the per-channel searches would was observed for two channels, and the code says it is not verified live. Add a live test, then make the code and the document agree.
- **One channel per name.** A lookup of names alone stops at the page that finds them, which rests on Slack refusing a name another channel has (`name_taken`). Slack was observed to refuse the name of a public, a private, and an archived channel alike, but channels shared from another workspace were not tried, and no live test repeats the observation.
- **How long an app sign-in lasts.** The 30 days come from Slack's documentation. The live suite renews a token but cannot wait a month, so record what a sign-in older than that does.
- **Search counts that never settle.** Right after deletions, Slack's search counts hits it does not return for about half a minute, and Scorch retries, then stops ([observed behaviour](docs/providers/slack/behaviour.md)). Whether such a mismatch can last, for example for messages in channels the person has left or in hidden history, was never observed. If it can, discovery in that workspace never completes, and the search needs another way to settle.

## Slack failures that certainly changed nothing

Slack's provider judges a change uncertain unless Slack's answer proves it was refused, so the run stops with the item counted as possibly changed ([outcomes and fallbacks](docs/design/cleanup-execution.md#outcomes-and-fallbacks)). Two kinds of failure could be told apart without weakening that rule:

- A connection that fails while it is being set up (a DNS failure, a refused connection, a TLS error) has sent nothing. aiohttp raises `ClientConnectorError` only then, so such a failure could stop the run as unattempted rather than uncertain. A timeout or a dropped pooled connection must stay uncertain.
- `channel_not_found` and `access_denied` on a change are in none of the provider's tables, so they read as uncertain too. Check Slack's documentation of each change method, and list those it documents as refusals.

Either changes how outcomes are classified, so each needs the maintainer's decision first.

## Warning when the account can delete other people's messages

A service may let an administrator's credentials delete what other people wrote, as Slack does for a workspace's admins and owners. For an ordinary member the service refuses such a change itself; for an administrator, confirming every candidate as the person's own is the only thing between a wrong search hit and someone else's message. Scorch should say so before it changes anything:

- A provider reports the fact with the identity it verifies, such as Slack's `is_admin` and `is_owner` from `users.info`; it stays unknown where the service does not say, and the engine and the CLI never ask a service themselves.
- The plan and the `DELETE` prompt then carry a warning, and the JSON report a field, in the way a provider's limitations are stated today. A run without a terminal is not stopped by it.
- Open questions: whether a browser session and a Slack app report the role alike; whether workspace settings that let members delete others' messages exist and can be read; and whether an administrator should confirm once more or only be warned.
- Any later choice to skip confirming candidates for ordinary members depends on this fact, and must never apply to an account that has, or may have, these rights.

## Slack app tokens Scorch refuses or outlives

- **Revoking a token Scorch refuses.** A Slack app sign-in or renewal can end with a token Slack issued but Scorch refuses: an Enterprise Grid token, missing scopes, an invalid rotation, another account than the recorded one, or a save that fails. Scorch drops it, but it stays valid at Slack, up to 12 hours for an access token and 30 days for a refresh token, and after a refused renewal the old refresh token is already spent. Revoke such a token with `auth.revoke`, once, never retried, with its errors sanitized. First check live whether Slack hands the same token to an account that approves again, since revoking it would then end the saved sign-in as well, and whether revoking a rotating access token also ends its refresh token.
- **Renewing during a run.** Nothing renews a token during a run, so a run that outlasts a rotating token stops with `token_expired` ([sign-in](docs/providers/slack/sign-in.md)). The provider could renew when Slack answers `token_expired`, which refuses a change before making it, and the CLI save the renewed sign-in before the run goes on. A renewal must never resend a change whose outcome is unknown, and it changes OAuth and retries, so it needs the maintainer's decision first.

## Larger pages for Slack's channel list

Slack's channel list is read 200 channels at a time, as Slack recommends, and Slack accepts up to just under 1000. In the disposable workspace one request for 1000 returned all 720 channels where four pages of 200 were needed, the first of them short ([observed behaviour](docs/providers/slack/behaviour.md#messages-and-channels)). Larger pages would cut the requests of a set, a pattern, or a name far down the list to about a fifth. Before changing the size, test it:

- In a workspace with several thousand channels: that larger pages return the same channels, stay full, and are not answered more slowly, with a timeout, or with more rate-limit waits than the smaller ones; and with a browser session as well as a Slack app.
- That every page still carries the permission evidence a broad listing requires.
- Then give the channel list a page size of its own, apart from the member, history, and reaction listings that share the present one, with the bound on rows per page that goes with it, and record the result in the behaviour table.

## The second interrupt's known gaps

[Cancellation and teardown](docs/design/cleanup-execution.md#cancellation-and-teardown) lists two narrow gaps. A second Ctrl-C that lands between a provider call returning and its outcome being counted reports that item as unattempted rather than unknown, and such an interrupt never adds `connection_close_failed` to the report. Close both, or show why they cannot be closed and say so in the troubleshooting guide.

## An interrupt during a rate-limit wait

A Ctrl-C while a provider waits out a rate limit inside a change, or while it re-reads an item just before changing it, is recorded as a change whose outcome is unknown, although nothing was sent. The run still stops safely, but the report counts an item as possibly changed that was never touched. The provider could tell the engine that nothing of the change has been sent yet, for example through the rate-limit events it already reports, so the engine records such an interrupt as unattempted. It changes how outcomes are kept (safety contract 7), so it needs the maintainer's decision first.

## Keychain entries left behind

`config --credential-store` on a machine where the keychain is out of reach, such as over SSH without D-Bus, cannot delete the old entry, and the record it rewrites no longer names it; the warning names it instead, for deleting by hand. Keep such locators in `credentials.yaml` and delete them the next time a keychain is usable, which needs a field in the credentials file format and care that a locator still in use by another record is never deleted.

## Slack canvases and lists

Slack's file listing returns the user's canvases (mode `quip`) and lists (`list`) beside their uploads, and Scorch counts them as not deletable: only `hosted` and `snippet` files, whose shares were verified, are deleted ([observed](docs/providers/slack/behaviour.md)).

- **A live test.** Neither live sign-in can create them: a browser session gets `not_allowed_token_type` from `canvases.create` and `slackLists.create`, and Scorch's app has no canvas or list scope. Add a setup account to the live suite, such as a separate Slack app with `canvases:write` and `lists:write` used only through `--setup-workspace`, so the tested alias keeps exactly the documented scopes. Then test that a canvas and a list, unshared and shared into a channel, are listed and never planned for deletion, and record how their shares read in `files.list` and `files.info`.
- **Deleting them.** Canvases and lists are documents other people may edit, and their shares read differently from an upload's: the listing names the owner's own direct message, `files.info` does not, and a new channel share showed up only minutes later. Before deleting either, settle what the scope rule means for them (whose edits go with the document, and whether a share or an editor outside the scope protects it), verify their shares live, and decide whether they belong under `files` or a subject of their own. The same holds for any other kind of file skipped now.

## macOS and FreeBSD

The README lists both as [untested](README.md#os-support). Run the test suite and a first cleanup on each, fix what differs, and then either call the platform supported or say what does not work. The keychain, private file writes and locks, and terminal handling are where platforms differ most. A macOS job in CI keeps it working afterwards; FreeBSD needs a virtual machine or runs by hand.

## More providers

Shared code is written for any chat service, but only one provider proves it. A second one shows where the boundary leaks: by the [conventions' test](docs/conventions.md#provider-neutrality), adding it must need no change to a general document or shared module beyond the places providers are listed. Candidates:

- **Zulip, Mattermost, and Rocket.Chat.** Each can run in a container, so its live suite gets a disposable server instead of a hosted workspace.
- **Discord.** Its official API acts as a bot rather than as a person, so the design note must first answer whether it lets someone delete their own history with credentials it supports for that.

Each starts with the design note [adding a provider](docs/design/adding-a-provider.md#how-one-is-added) asks for, and nothing of it ships before it is complete.

## The provider contract before a second provider

Some rules of the provider contract hold for Slack's provider but are not shaped or checked for others yet. Settle them before a second provider is added:

- **`list_messages` is required of every provider.** `ChatProvider` includes it, and file and reaction discovery check for it too, so a service with only files or reactions would have to implement a method it cannot serve. Move it into a read protocol of its own, as files and reactions have.
- **Cancellation inside a task group.** `CleanupCancelledError` subclasses `asyncio.CancelledError` and is raised for a Ctrl-C as well, so a library caller that runs `apply()` in a `TaskGroup` sees the group end without an error, and finds the partial result only through the task's own `result()`. Decide whether that is right and document it.
- **Rules kept by convention.** A provider must never notify an observer after a request that may have changed something, must make each change in a single write, and must never return an empty share list when it could not read the shares. Shared tests that every provider runs, beside the conformance checks `conforms()` makes, would check them.

## Scopes larger than a search returns

A service's search can cap its results, as Slack's does at about 10,000, and Scorch stops rather than work from a cut-off list, leaving the person to narrow the channels or the dates by hand. A provider could split the date range itself, into windows that each stay under the cap, with every hit still confirmed and the whole still one frozen plan. A window that cannot be split further must still stop the run, and the plan should say that the search was split.

## Raising the uv version automatically

The uv version every CI job installs is written in `ci.yml` and again in `release.yml`, and is raised by hand because Dependabot does not update it. Keep it in one place both workflows read, and have an automated pull request propose each new version, after the same waiting period as the other dependencies.

## The unattempted count in report files

Reading a report accepts a result without its `unattempted` count, while the [CLI reference](docs/cli.md#results) describes the count as always present. Decide which is right: require it, and remove the tolerance and the test for it, or document it as optional. No released version wrote a report without it, and `scorch report FILE` would read reports with the same model.

## Repository housekeeping

- Issue templates that ask for what the [security policy](SECURITY.md#reporting-a-vulnerability) asks for, and repeat that tokens, credential files, and real messages never go into an issue.
- A pull-request template that points to the [areas that need human review](SECURITY.md#areas-that-need-human-review).
- A `CODEOWNERS` file covering the workflows and `actions.lock`, so a change to them needs the owner's approval, and the "Require lockfile" Actions policy once the lockfile has proved itself.
