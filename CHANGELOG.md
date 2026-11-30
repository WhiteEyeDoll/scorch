# Changelog

## v0.1.1 (Surtsey), unreleased

Fixes for large and long-lived workspaces ([#4](https://github.com/WhiteEyeDoll/scorch/issues/4)).

- Slack: finding your messages no longer fails with `pagination_limit` after a long wait when one busy channel holds more than a thousand of them.
- Slack: confirming the messages a search found takes about half the requests in a busy channel, because a read across all of them is given up as soon as it will not pay off.
- Slack: looking up channel names stops once every name is found, instead of always reading the workspace's whole channel list. A second channel with the same name further down the list is no longer noticed; sets and patterns still read the whole list.
- `pin` looks up both lists in one pass, and shows a progress line with rate-limit waits while it does.
- The progress line now counts the pages of the channel list and the messages confirmed, so a long discovery no longer shows only rate-limit waits.
- Library: `DiscoveryProgress` has a new step, `channels`, and a new unit, `candidates`, and its `total` is `None` when the service does not say how many there are.

## v0.1.0 (Surtsey), 2026-11-30

The first release.

Scorch is a command-line tool for deleting your own chat history: the messages you wrote, the files you uploaded, and the emoji reactions you added. It works on one workspace at a time, only in the channels you choose, and only on what is yours. It can do nothing you could not do by hand; it saves you doing it one item at a time.
