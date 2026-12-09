# Troubleshooting Zulip

[Zulip](README.md) · [Signing in](sign-in.md) · [Channel syntax](channels.md) · [Troubleshooting](../../troubleshooting.md)

What Zulip's codes and messages mean, and what to do. The codes every provider shares, and Scorch's own, are in the [general troubleshooting guide](../../troubleshooting.md); this page adds what is particular to Zulip. A Zulip code appears in an error's JSON `provider_code`, and as the `code` of a failed item in the JSON result.

## Setup and sign-in

| Code | What to do |
| --- | --- |
| `unauthorized`, `invalid_api_key` | The server refused the email or the API key. Check both, or generate a new key in Zulip and run `auth login` again |
| `user_deactivated`, `realm_deactivated` | The account or the organisation is deactivated. An administrator can reactivate it |
| `bot_unsupported` | The key is a bot's. Use your own account's API key |
| `server_too_old` | The server runs a release before Zulip Server 13.0, the oldest Scorch was tested with. Ask its administrator to upgrade |
| `redirect_rejected` | The address answered with a redirect. Enter the address Zulip itself shows, with `https://` and nothing after the host |
| `request_failed` | The server could not be reached, or its certificate could not be verified. For a self-hosted server with its own certificate, give the certificate file at sign-in |

## Choosing channels

| Code | What to do |
| --- | --- |
| `channel_not_found` | No channel, or no user of a direct message, matches. Private channels you are not in are not listed; check the name, or use `id:` and the channel's ID |
| `ambiguous_channel` | Several channels match one name. Use `id:` and the channel's ID |
| `selector_no_matches` | A set or pattern matched no conversation |
| `repeated_channel` | The server's channel list named one channel twice, so Scorch cannot tell which is meant. Run again; if it persists, report the code |

## Failures during a change

- **The run continues** after a definitive refusal that left the item unchanged: `change_refused` (the server refused, for example a message past your organisation's time limit, or in a channel archived since the preview), `message_changed` (the message was edited since the preview, so it was not redacted), `message_moved` (the message was moved to another channel since the preview, so neither it nor your reaction on it was changed there), `file_changed` (the upload was linked somewhere new since the preview, or, when Scorch would delete your message that holds nothing but its link, no other message links it any more, so deleting the message would delete the upload), `share_not_removable` (the upload's address is in your message in a form Scorch does not edit out, such as without its `https://`), and `item_unverifiable` (Zulip no longer shows you the message, which may be gone or hidden from you, such as in a private channel you left, so Scorch cannot tell which).
- **Already gone:** an upload removed since the preview, a reaction Zulip says is gone, and a share whose link is gone. A message deleted since the preview cannot be told from one hidden from you, so changing it, or removing a reaction from it, fails as `item_unverifiable`.
- **The run stops** when the credentials are refused, and when an answer does not say what happened, which may follow a change the server made. Preview again before retrying.
- **Refused before any request:** an item no listing of Zulip's could have given, which only a library caller can hand a change: the shared `invalid_channel_id`, `invalid_message_id`, `invalid_file_id`, and `invalid_emoji_id` (a reaction's emoji ID is not a reaction type and an emoji code).
