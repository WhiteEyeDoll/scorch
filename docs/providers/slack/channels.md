# Slack channel syntax

[Slack](README.md) · [Signing in](sign-in.md) · [Configuration](../../configuration.md) · [Troubleshooting](troubleshooting.md)

These forms work in `include`, `exclude`, `--include`, and `--exclude`. `scorch --provider slack messages delete --help` prints this list offline. How inclusions and exclusions combine is the same for every provider; see [channel syntax](../../configuration.md#channel-syntax).

| Form                                 | Selects                                                                                                                                                                                                        |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `general`, `#general`, `C0123456789` | One channel by its current name or by ID. The leading `#` is optional. IDs start with `C`, `G`, or `D`.                                                                                                        |
| `project-*`, `*event*`, `*`          | Public and private channels whose whole name matches; `*` stands for any characters. Slack names are lowercase, so a pattern with an uppercase letter is refused. Patterns never match IDs or direct messages. |
| `set:public_channels`                | Every public channel your credential can see, including archived ones and ones you have not joined                                                                                                             |
| `set:private_channels`               | Every private channel your credential can see                                                                                                                                                                  |
| `set:direct_messages`                | Your one-to-one direct messages                                                                                                                                                                                |
| `set:group_direct_messages`          | The group direct messages you are in                                                                                                                                                                           |
| `set:all`                            | All four sets above                                                                                                                                                                                            |
| `set:archived`                       | Archived public and private channels. Slack lets you delete your messages in archived channels but refuses edits there, so plain `messages redact` plans leave them out whichever entry selected them; add `--delete-on-failure` to delete them instead |

Resolving names and sets in Slack:

- Names are matched against Slack's current list of public and private channels, which Scorch reads page by page until every name is found. A name far down a large workspace's list, or one that does not exist, costs most or all of the list; IDs and [pins](../../configuration.md#pinned-channels) need no list at all.
- `set:archived` stops the run with `archived_state_unknown` if Slack lists a channel without saying whether it is archived.

## Sets and patterns take longer

A set or pattern can cover hundreds of channels, including archived ones and ones you never joined, so finding what qualifies takes longer than for a few named channels:

- Slack allows only a few searches a minute. For several channels, Scorch searches all of them at once when that takes fewer requests, and otherwise searches each channel; every channel with your messages in it is then read to confirm them. File listing works the same way.
- A reaction scan, used with a browser session or `--scan`, reads the history of every selected channel, so it grows with the number of channels and the length of the date range.
- Every run first lists the workspace's channels to expand the set or pattern; names and IDs on their own need far less.

While it works, a progress line counts the pages, channels, or messages done and shows Slack's rate-limit waits. To keep runs short, name the channels you mean, use a shorter date range, or exclude what you do not need, such as `set:archived`.

## Sets and patterns need confirmed permissions

Expanding a set such as `set:public_channels`, or a pattern, requires Slack to confirm on every page of its channel list that the credential may list those channels. A Slack app does this with its `channels:read`, `groups:read`, `im:read`, and `mpim:read` permissions. A browser session holds Slack's older, broad `read` permission instead; Scorch accepts it when Slack's answer also lists `read` as accepted for the channel list. This applies to exclusions too: a set or pattern in `exclude`, `set:archived` included, needs the permission even when `--include` names a single channel.

Slack does not document that the `read` permission lists every kind of conversation. A comparison in a test workspace found exactly the same channels as the app's permissions, and the [live suite](live-tests.md) checks that the private channel it creates is listed. If Slack ever left channels out, a run would cover fewer channels, which the preview shows; it could not touch an excluded channel, because exclusions are matched against every channel the run can select, including channels named by ID.

| Selection                                       | Permissions Slack must confirm                                               |
| ----------------------------------------------- | ---------------------------------------------------------------------------- |
| A pattern                                       | `channels:read` and `groups:read`                                            |
| `set:public_channels`                           | `channels:read`                                                              |
| `set:private_channels`                          | `groups:read`                                                                |
| `set:direct_messages`                           | `im:read`                                                                    |
| `set:group_direct_messages`                     | `mpim:read`                                                                  |
| `set:all`                                       | All four, even with one kind of conversation excluded                        |
| `set:archived`                                  | `channels:read` and `groups:read`                                            |
| A name in either list, next to a set or pattern | `channels:read` and `groups:read`, because names are looked up in both lists |

When a permission is missing, the run stops with `missing_scope` naming it; when Slack's answer does not let Scorch confirm the permission at all, it stops with `channel_scopes_unverified`. See the [sign-in guide](sign-in.md#create-the-app-once) for adding permissions.
