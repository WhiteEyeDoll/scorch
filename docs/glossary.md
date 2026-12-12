# Glossary

[Documentation index](README.md) · [Design overview](design/README.md) · [Coding conventions](conventions.md)

Code, CLI output, and documents use these terms with these meanings.

**Scope**

| Term                 | Meaning                                                                                                                                   |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Workspace alias      | The local name (`--workspace work`) for one signed-in workspace; it selects settings and credentials, never a remote identity. An alias is saved under one provider only. |
| Default workspace    | The workspace alias a command uses when `--workspace` names none (`config set default`).                                                  |
| Channel reference    | One string naming channels, in `include`, `exclude`, `--include`, or `--exclude`, in the provider's syntax (`ChannelReference`). Shared code never interprets it. |
| Entry                | A channel reference in one of a workspace's lists: saved in `config.yaml`, where `config` adds and removes entries and `pin` pins them exactly as written, or given for one run with `--include` or `--exclude`, which the plan table counts among the entries too. |
| Selector             | A channel reference as the provider parsed it: a literal (a name or an ID), a set, or a pattern.                                        |
| Set                  | A provider-defined selector, such as Slack's `set:public_channels` or `set:archived`, expanded afresh on every run. Never "group".      |
| Pattern              | A selector with `*` that matches whole channel names, never IDs.                                                                         |
| Saved exclusions     | `exclude`, the only place exclusions are saved; applied by channel ID, kept when `--include` overrides the channels, cleared only explicitly. |
| Pin                  | A `pins.yaml` record binding an entry to the channel ID it was verified as, in one workspace.                                            |
| Concrete scope       | The channel IDs left after expansion and exclusion, the final channels a provider's resolution returns; shown before authorization and frozen in the plan. |
| Date limits          | `--before`, `--after`, `--older-than`, and `--newer-than`, held as one `TimeBounds` of UTC instants, `start` included and `end` excluded. Providers' listings receive the same record. A CLI run needs at least one, or `--all-dates` for none. |

**Discovery and plans**

| Term                 | Meaning                                                                                                                                   |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Subject              | What a command cleans: messages, files, or reactions. Each is described once per layer: its rules in the engine (`SubjectRules`), its engine calls in the application layer (`SubjectRun`), and its words and report fields in the CLI (`Subject`). |
| Candidate            | A search hit not yet confirmed by an authoritative read.                                                                                  |
| Authoritative read   | A provider's read of the conversation itself confirming a candidate's author, kind, and time (Slack: `conversations.history` or `conversations.replies`). |
| Stale candidate      | A search hit that authoritative reads show is gone, or not written by the user; dropped and counted, never attempted.                   |
| Known truncation     | A sign that a read or listing is incomplete, such as a capped search, a limited channel list, or malformed pagination; discovery fails.  |
| Plan                 | The frozen discovery snapshot (`MessagePlan`, `FilePlan`, or `ReactionPlan`, sharing the base `Plan`), checked again in full before the first change. |
| Eligible             | An item the plan may change: the user's own, in scope, inside the date limits, and changeable. Own items in scope that do not qualify are counted as `ineligible`. |
| Preview              | A run of a change subcommand with `--preview`, and the plan it shows: it changes nothing.                                                 |
| Change subcommand    | The subcommand that changes what a plan holds after confirmation: `messages delete`, `messages redact`, `files delete`, or `reactions remove`. |
| Message action       | What `messages` does to each message (`MessageAction`): `delete`, `redact`, `delete_or_redact`, or `redact_or_delete`; chosen by the change subcommand and its fallback flag. |
| Scheduled message    | A message the user scheduled to be sent later and has not sent yet (`Message.scheduled`), selected by the conversation it is to be sent to and limited by its send time. `messages delete --scheduled` covers them (`MessageScope`); one is only ever deleted, without a fallback. A draft is not one, and is never changed. |
| Taken out            | What happens to a file also shared beyond the selected channels: each of the user's messages that shares it in a selected channel loses it (`FileShare`, outcome `removed`), and the file stays everywhere else. `--whole-files` deletes such a file whole instead, unless an excluded channel holds it, or a message of the user's not sent yet is to be sent there with it. |
| Hidden share         | A share of a file that the service counts but does not place (`File.hidden_shares`), such as Zulip's link from a message the user cannot see. It does not keep a file out of a plan; each file in the plan holds its count, and the CLI's report counts such files and warns at confirmation. |
| Unsent share         | A link to a file from a message of the user's not sent yet that the provider reads, such as a scheduled message or a draft the service keeps (`File.unsent_shares`). Scorch cannot take a file out of one, so it counts as a share beyond the selected channels: such a file is never orphaned, is only taken out of the selected channels, and is deleted whole only with `--whole-files`, counted and warned about at confirmation, and not even then when the message is to be sent to an excluded channel (`File.unsent_channel_ids`), where the provider knows that. |
| Limitation           | Something a provider declares it cannot check or do (`Limitation`), such as Slack's unreported file shares; every plan of its subjects that meets its `condition` (always; only a scanned reaction plan; only a file plan that takes files out of channels; only a file plan that covers orphaned files; only a message plan that may delete a message, or redact one; or only a message plan that may delete a message the provider marked with the limitation's code) states it, an empty plan included, and `apply()` refuses a plan that does not state the current declaration. The CLI shows a plan's limitations where it has something to change. |
| Capability           | A `ProviderCapability`, the name of a change and of the operation protocol that makes it; a provider that implements the protocol supports it, checked before any change. |

**Changes and outcomes**

| Term                 | Meaning                                                                                                                                   |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Deleted              | A confirmed deletion; for reactions, a confirmed removal.                                                                                |
| Redacted             | An edit the provider confirmed replaced the planned content of that exact message with the marker.                                                                                  |
| Marker               | The fixed text redaction writes over a message (`REDACTION_TEXT`); redaction is an edit, not erasure.                                   |
| Already gone         | An item the service reports missing when it is changed (Slack: `message_not_found`, `file_not_found`, `no_reaction`, and similar); counted apart from deleted and failed. |
| Failed               | A recorded failure with a sanitized code; `uncertain` when the change's outcome is unknown. |
| Unattempted          | An item never tried because the run stopped first; not a failure.                                                                         |
| Definitive refusal   | A refusal whose code the provider knows to mean "nothing changed" (`ProviderError` with `outcome="refused"`); the only failure that lets a run continue. |
| Fallback             | The second change a message action allows, for a message the service lets the user both delete and edit, after a definitive refusal that the provider marks with `ProviderError.fallback`: redact after a refused deletion, or delete after a refused edit. |
| Uncertain            | A failure whose change was sent but neither confirmed nor refused, so it may have happened: a timeout, a lost connection, an answer the provider cannot classify or that does not confirm the target, or a cancellation in flight (`interrupted`). Recorded with `uncertain: true`, it stops the run, and the change is never sent again. |

**Sign-in and errors**

| Term                 | Meaning                                                                                                                                   |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Credentials          | What a provider needs to act as the user, such as Slack's tokens, cookie, and app settings. User-facing text says "credentials" for them; a "secret" is one credential value that is never echoed or given as an option, such as an API key, which `--secrets-stdin` reads. |
| Sign-in              | The saved record in `credentials.yaml` (`SignIn`): the sign-in method that made it, the recorded account, the expiry, and the credentials or their keychain entry. |
| Sign-in method       | One way to sign in to a provider (`SignInMethod`), such as Slack's `app` or Zulip's `api-key`: a name, a summary, and a flow of a kind the CLI runs, typed values (`EnteredValues`) or an approval in the browser (`BrowserApproval`), which renews. `auth login --method METHOD` uses one, and `auth login` the provider's first. |
| Grant                | What a provider's approval in the browser, or its renewal, returns (`Grant`): its credentials, the token's expiry, and the account the service named. |
| Recorded account     | The user and workspace IDs `auth` verified; every command compares the live account with it (`identity_mismatch`).                       |
| Error code           | The short `snake_case` code a failure reports; the CLI's codes and their exit statuses are in `cli/codes.py`, the provider's own in `provider_code`. Codes that mean the same for every provider are `CommonCode` in `errors.py`, and what those that ask something of the user mean is `COMMON_MEANINGS` beside them. |
