# Troubleshooting Slack

[Slack](README.md) · [Signing in](sign-in.md) · [Channel syntax](channels.md) · [Troubleshooting](../../troubleshooting.md)

What Slack's codes and messages mean, and what to do. The codes every provider shares, and Scorch's own, are in the [general troubleshooting guide](../../troubleshooting.md); this page adds what is particular to Slack. A Slack code appears in an error's JSON `provider_code`, and as the `code` of a failed item in the JSON result.

## Setup and sign-in

| What you see | What to do |
| --- | --- |
| `Could not connect to Slack`, `connection to Slack was lost`, `did not answer` | A network problem, not a credential one. Check the connection or a proxy setting, and raise `--timeout` for a slow link. If it happened while changing items, preview again before retrying: a lost answer can follow a change Slack already made. |
| `Could not verify Slack's TLS certificate`                                 | Your Python installation does not trust the certificate Slack presented. Install your system's CA certificates for that Python, or, behind an HTTPS-inspecting proxy, add the proxy's certificate to the trusted ones. Signing in again does not help. |
| Sign-in or renewal stops with `invalid_client_id`, `bad_client_secret`, `bad_redirect_uri`, `oauth_authorization_url_mismatch`, `invalid_code`, `invalid_grant_type`, or `invalid_refresh_token` | Slack refused it, and the message names the fix: copy the Client ID again, create the app from the [documented manifest](sign-in.md#create-the-app-once) (it turns on PKCE), register the redirect URL, or run `scorch --workspace ALIAS auth login` again. A renewal token works once. Any other refusal is reported as `oauth_request_failed`; a network failure during the exchange is `request_failed`, described like the connection problems above. |
| `oauth_callback_timeout`                                                  | Slack's redirect did not reach Scorch within three minutes: the approval took longer, or the browser could not open the local address. Run `auth login` again. If the browser showed an error after you approved, run `auth login --no-browser` and paste the address instead. |
| `oauth_authorization_denied`, `oauth_authorization_timeout`, `oauth_state_mismatch` | The approval was declined, the address was pasted more than ten minutes after `auth login --no-browser` started, or the pasted address came from another sign-in attempt. Run `auth login` again. |
| `oauth_callback_unavailable` (an `invalid_configuration` error)          | Port 8765 is busy. Free it, or register another localhost URL in the app and enter it at the redirect prompt.                                                                                                              |
| `invalid_auth`, `not_authed`, `token_revoked`, `account_inactive`         | Slack no longer accepts the credentials. Sign in again with `auth login`. Browser sessions end when you sign out of Slack or when Slack ends them.                                                                               |
| `token_expired`                                                           | A Slack-app token expired during the run. Run the command again, which renews the token first; sign in again only if that fails. With `auth check`, which renews nothing, an expired token is expected.                |
| `missing_scope` or `oauth_missing_scopes`                                 | Your Slack app lacks a permission the command needs; the message names it. Add the scopes listed in the [sign-in guide](sign-in.md#create-the-app-once), then run `auth login` again. With a browser session it means Slack no longer confirms the permission sets and patterns need; use channel names and IDs. |
| `bot_token_unsupported`                                                   | The token is a Slack bot token (`xoxb-`, or one Slack says belongs to a bot), which acts as the app, not as you. Sign in with the Slack app or a browser session, as the [sign-in guide](sign-in.md) describes. |
| `channel_scopes_unverified`                                               | Scorch could not confirm the permissions needed for channel sets or patterns. Use channel names or IDs, or sign in with a Slack app.                                                                                     |

## Choosing channels

| What you see | What to do |
| --- | --- |
| A pattern with an uppercase letter, or an unknown `set:` name, is refused | Slack channel names are lowercase, and the sets are those listed in [Slack channel syntax](channels.md).                         |
| `archived_state_unknown`                                        | Slack listed a channel without saying whether it is archived, so `set:archived` cannot be applied. Run again later, or name the channels instead.                |

## Stops before any change

Nothing was changed when one of these stops a run.

| Code | Meaning | What to do |
| --- | --- | --- |
| `incomplete_listing`, `invalid_pagination`, `listing_changed` | The message says which listing. For Slack's search this is normal for about half a minute after deletions, and Scorch already restarted the search three times; its message names that lag. Slack's other listings are not retried, and their message says the listing changed or was malformed. | After a search, wait a minute and run again, or narrow the channels or dates. After another listing, run again; if it persists, report the code. |
| `search_result_limit`                                       | Slack search returns at most about 10,000 results, and Scorch refuses to work from a cut-off list.                                                           | Narrow the dates with `--after` and `--before`, or the channels.                                                |
| `message_metadata_unverified`                               | A search hit could not be confirmed because the workspace hides older history.                                                                               | Exclude the older dates with `--after`.                                                                          |
| `reaction_scan_needs_dates` (an `invalid_configuration` error) | Scanning channel history for reactions, which happens with a browser session or `--scan`, needs a date limit.                                               | Add a [date limit](../../cli.md#dates).                                                                    |
| `invalid_channel`, `channel_metadata_changed`, `channel_workspace_mismatch`, and Slack's other codes about its answers | Slack returned data Scorch could not verify, a malformed or contradictory answer. | Run again; if it persists, report the code (never the data). |

`history_limited` in a plan: a free Slack workspace hides older history, and the plan covers only what Slack shows. A search hit that cannot be verified under that limit stops the run with `message_metadata_unverified`.

## Failures during a change

- **The run continues** after a definitive refusal that left the item unchanged: `cant_delete_message`, `compliance_exports_prevent_deletion`, `message_too_old`, and `edit_window_closed` for a deletion; `cant_update_message`, `edit_window_closed`, and `is_inactive` (an archived channel) for a redaction or for taking a file out of a conversation; `cant_delete_file`; and `share_not_removable`, Scorch's own refusal, sent nothing, of a share whose message changed since the preview so that Scorch cannot take the file out with it, such as one that now holds other files but no text; and `item_unverifiable`, also sent nothing, of a share Slack no longer lists without showing it gone: its message still holds the file, as after you leave a private channel, history Slack hides may hold it, or you can no longer read the conversation, so Scorch cannot tell whether the file is still there. A share Scorch cannot take out when it plans is never planned: the plan counts the file as kept in a chosen conversation. With `--redact-on-failure`, Scorch redacts a message after `cant_delete_message`, `compliance_exports_prevent_deletion`, or `message_too_old`; with `--delete-on-failure`, it deletes a message after an edit refusal.
- **Already gone:** `message_not_found`, `file_not_found`, `file_deleted`, `file_is_deleted`, and `no_reaction`.
- **The run stops, and nothing changed,** after a refusal Slack sends before it acts: the credentials (`invalid_auth`, `not_authed`, `token_revoked`, `token_expired`, `account_inactive`), a permission or setting (`missing_scope`, `not_allowed_token_type`, `two_factor_setup_required`, `not_in_channel`, `no_permission`, `restricted_action`, `file_deleting_disabled`, `delete_not_allowed`), or `ratelimited`.
- **Uncertain: every other answer to a change**, which stops the run and may follow a change Slack made. That is Slack's `internal_error`, `fatal_error`, `request_timeout`, and any code Scorch does not know; `http_error`, `invalid_response`, and `redirect_rejected` (Slack's answer redirected elsewhere after the request was sent); `invalid_delete_response` and `invalid_update_response`, an answer that does not show the message deleted or redacted, or that shows the file still in the message it was taken out of; and Scorch's own `interrupted`, `request_failed`, `invalid_delete_outcome`, `invalid_redaction_outcome`, and `invalid_removal_outcome`. Preview again before retrying.
