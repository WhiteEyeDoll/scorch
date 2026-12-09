# Zulip channel syntax

[Zulip](README.md) · [Signing in](sign-in.md) · [Configuration](../../configuration.md) · [Troubleshooting](troubleshooting.md)

These forms work in `include`, `exclude`, `--include`, and `--exclude`. `scorch providers zulip` prints this list offline. How inclusions and exclusions combine is the same for every provider; see [channel syntax](../../configuration.md#channel-syntax).

| Form | Selects |
| --- | --- |
| `general`, `#general` | One channel by its name, in any case. The leading `#` is optional |
| `id:42` | One channel by its ID, which the channel's settings show. Plans and JSON reports name channels this way |
| `dm:10`, `dm:10,12` | Your direct messages with the person whose user ID is 10, or with 10 and 12 together. A user ID is on each person's profile. Zulip's own bots, such as Notification Bot, are not in its list of users, so a conversation with one is found only in your direct message history |
| `project-*` | Channels whose whole name matches, in any case; `*` stands for any characters, and every other character, `?` and brackets included, for itself. Patterns never match IDs or direct messages |
| `set:public_channels` | Every public channel you can see, including archived ones and ones you have not joined |
| `set:private_channels` | Every private channel you are in |
| `set:direct_messages` | Your direct messages with one other person, or with yourself |
| `set:group_direct_messages` | Your direct messages with two or more other people |
| `set:all` | All four sets above |
| `set:archived` | Archived channels. Zulip refuses to delete or edit messages there, or remove reactions, so those are counted as not eligible; uploads linked there can still be deleted ([Cleaning up in Zulip](cleanup.md)) |

Resolving channels in Zulip:

- Channel names are unique regardless of case, so `General` and `general` are one channel.
- Zulip has no list of direct messages: the direct message sets, and a `dm:` entry naming one of Zulip's own bots, read your direct message history, which takes longer than naming a channel.
- Zulip shows other people's real emails only to administrators by default, so direct messages are named by user ID, and the plan shows the other people's names.
- A private channel you have left is not listed, and your messages there cannot be found.
- [Pins](../../configuration.md#pinned-channels) remember a channel's ID, so a renamed channel stays in or out of what Scorch touches.
