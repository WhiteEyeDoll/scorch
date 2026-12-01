# Changelog

## v0.1.2 (Surtsey), unreleased

- Reactions: the progress line counts the pages of your reaction list while Scorch reads it, and the messages a scan of channel history has read, so a long reaction discovery no longer shows only rate-limit waits. A scan no longer counts channels.
- Library: `DiscoveryProgress` has a new unit, `messages`, which a scan of channel history counts, with no `total`.

## v0.1.1 (Surtsey), 2026-12-01

Fixes for large and long-lived workspaces ([#4](https://github.com/WhiteEyeDoll/scorch/issues/4)).

- Slack: finding your messages no longer fails with `pagination_limit` after a long wait when one busy channel holds more than a thousand of them.
- Slack: confirming the messages a search found takes about half the requests in a busy channel, because a read across all of them is given up as soon as it will not pay off.
- Slack: looking up channel names stops once every name is found, instead of always reading the workspace's whole channel list. A second channel with the same name further down the list is no longer noticed; sets and patterns still read the whole list.
- `pin` looks up both lists in one pass, and shows a progress line with rate-limit waits while it does.
- The progress line now counts the pages of the channel list and the messages confirmed, so a long discovery no longer shows only rate-limit waits.
- Library: `DiscoveryProgress` has a new step, `channels`, and a new unit, `candidates`, and its `total` is `None` when the service does not say how many there are.
- Versions are written with a leading `v`: `scorch --version` prints `scorch v0.1.1 (Surtsey)`, and this changelog's headings and the release titles read the same way.

## v0.1.0 (Surtsey), 2026-11-30

Years of chat history pile up: messages you would phrase differently today, files you shared once and forgot, reactions nobody remembers. Most chat services let you delete these only one at a time. Scorch does it in bulk. It covers your own messages, files, and reactions, in the channels you choose, and it shows you exactly what it found before it touches anything.

This first release supports Slack.

### Ugly, but it works

This is an early release, and it looks like one.

It does what it promises. It has been tested at length, including against a real, disposable Slack workspace, and the safety rules are built in rather than bolted on. Nothing changes until you have seen the plan and typed `DELETE`. Channels you protect stay protected, and Scorch stops rather than guesses when the service gives it incomplete answers.

It is not pretty. Parts of the code are more complicated than they need to be, the test suite is bloated, and a lot will be reshuffled before v1.0.0. Scorch was written with large language models as a tool, under one person's direction and review, and nobody has audited it independently yet. Deletion cannot be undone, so try it on a channel you do not care about first.

### Get started

The [README](README.md) has the install command and walks you through a first cleanup. The archives attached to the [release](https://github.com/WhiteEyeDoll/scorch/releases/tag/v0.1.0) can be [verified](docs/packaging.md#verify-a-release).

### Tell me how it went

Bug reports and rough edges are welcome as [issues](https://github.com/WhiteEyeDoll/scorch/issues). Report anything security-related privately, as the [security policy](SECURITY.md) explains, and never include tokens or real messages.
