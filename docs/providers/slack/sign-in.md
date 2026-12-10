# Signing in to Slack

[Slack](README.md) · [Configuration](../../configuration.md) · [CLI reference](../../cli.md) · [Troubleshooting](troubleshooting.md)

Scorch acts as you, so it needs a credential that identifies you to Slack. There are two kinds: a **Slack app** that you approve in your browser, and the **browser session** that your web browser holds while you are signed in to Slack. Either way, `scorch auth login` verifies the credential, records which account and workspace it belongs to, stores it, and never prints it.

## Supported sign-in methods

Slack's sign-in methods, as `scorch providers slack` lists them:

| Method | Command | Works on | How long it lasts |
| --- | --- | --- | --- |
| `app`: Slack app, approved in this machine's browser | `auth login` | A desktop with a browser | Renews itself before each run; approve again after 30 days |
| `app`, approved on another device | `auth login --no-browser` | Servers, containers, SSH sessions, WSL | The same |
| `browser-session`: a browser session's token (`xoxc-`) and `d` cookie | `auth login --method browser-session` | Anywhere | Until you sign out in that browser or Slack ends the session |

Every method is checked with `auth check`, which renews nothing and writes nothing. Not supported: bot tokens (they act as the bot, not as you, and are refused), Slack Enterprise Grid organizations and organization-wide installs (Scorch refuses them with either method, because one configuration binds one workspace), sign-in with a client secret (Scorch is a public client and never holds one), and device-code sign-in (Slack does not offer it).

## Which sign-in should I use?

|                                                                   | Slack app                                                               | Browser session                                                               |
| ----------------------------------------------------------------- | ----------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Setup                                                             | Create an app once from a pasted manifest, then approve it in the browser | Paste two values from your own signed-in browser                              |
| Supported by Slack                                                | Yes                                                                     | No. Slack does not document or support third-party use of browser sessions    |
| How long it lasts                                                 | Renews itself for 30 days, then you approve it again                    | Until you sign out of Slack in that browser or Slack ends the session         |
| Channel sets and patterns (`set:public_channels`, `project-*`)     | Yes                                                                     | Yes, through a permission Slack does not document for this use                |
| Reaction cleanup                                                  | Uses Slack's reaction index                                             | Scans channel history, which needs a date limit                               |
| Needs a workspace administrator                                   | Possibly, if your workspace restricts app installs                      | No                                                                            |

Use the Slack app sign-in when you can, because Slack supports it. The browser session is the alternative: it needs no app, so it also works when your workspace does not let you create one.

## Slack app sign-in

Scorch uses Slack's sign-in flow for desktop applications ([PKCE](https://docs.slack.dev/authentication/using-pkce/)). You create a small app in your workspace once, from a manifest you paste in. Scorch never holds a client secret; it keeps only the user token Slack issues after you approve the app.

### Create the app once

1. Open [Slack's app management page](https://api.slack.com/apps), choose **Create New App**, then **From a manifest**, and pick your workspace.
2. Replace the example manifest with this one (JSON tab) and create the app:

   ```json
   {
       "display_information": {
           "name": "scorch"
       },
       "oauth_config": {
           "pkce_enabled": true,
           "redirect_urls": [
               "http://localhost:8765/oauth/callback"
           ],
           "scopes": {
               "user": [
                   "search:read",
                   "chat:write",
                   "users:read",
                   "users:read.email",
                   "files:read",
                   "files:write",
                   "reactions:read",
                   "reactions:write",
                   "channels:read",
                   "groups:read",
                   "im:read",
                   "mpim:read",
                   "channels:history",
                   "groups:history",
                   "im:history",
                   "mpim:history"
               ]
           }
       },
       "settings": {
           "token_rotation_enabled": true
       }
   }
   ```

   Slack's default manifest adds a bot user, an app home, interactivity, and Socket Mode; Scorch uses none of them, so leave them out.

3. Note the app's **Client ID** from **Basic Information**.

The manifest turns on **PKCE**, so Slack treats the app as a public client with no secret, and token rotation, so tokens renew as described below. Neither can be turned off again without Slack support, which does not matter for an app used only with Scorch. It registers the redirect URL Scorch listens on and asks only for user token scopes, never bot scopes. Change `name` if you like; keep `token_rotation_enabled`, because Scorch is built around short-lived tokens that renew themselves.

What the scopes do: `search:read` and the four `*:history` scopes let Scorch find your messages and double-check each one; `chat:write` deletes and redacts them; the `files:*` and `reactions:*` scopes are used only by the `files` and `reactions` commands; the four `*:read` scopes let Scorch expand channel sets and patterns; `users:read` checks your account and names the other member of a direct message in the plan's table, and `users:read.email` only lets the summary show your email address instead of your user ID. Keep every scope line, even for commands you will not use: Scorch asks for all of them when you sign in, and stops with `oauth_missing_scopes` if Slack grants fewer than `search:read`, `chat:write`, `users:read`, and the four `*:read` and four `*:history` scopes.

One app can serve everyone in the workspace: other members sign in with the same Client ID and each gets their own token. Slack's request limits apply per app and workspace, so people running large cleanups at the same time through one app share them; Scorch waits when Slack asks it to.

### Sign in

Sign in to a new workspace, `work`, with the app:

```sh
scorch --workspace work auth login --provider slack
```

Enter the Client ID when asked and press Enter at the redirect prompt to accept the default URL. Your browser opens Slack's approval page. Approve, and Scorch finishes on its own. Port 8765 on your machine must be free during this step. A different port works if you register the same URL in the app and enter it at the redirect prompt; it must be an `http://localhost` address with a port from 1024 to 65535. Scorch waits three minutes for the approval.

The values can be given as options instead: `--client-id`, and `--redirect-uri` for a URL other than the default. Scorch then asks only for what you leave out, such as the redirect URL, and the approval still needs a terminal. Replace `CLIENT_ID` with the app's Client ID:

```sh
scorch --workspace work auth login --provider slack --client-id CLIENT_ID
```

Scorch checks which account and workspace the new token belongs to, shows both, and saves the token. Tokens renew themselves before a run when ten minutes or less remain, for 30 days; after that, run `auth login` again. Nothing renews during a run, so a run that outlasts its token stops with `token_expired`; run it again. `auth check` only verifies the saved token and never renews or changes anything.

If your workspace requires administrator approval for apps, Slack says so on the approval page. Using the same app with a second workspace may require enabling distribution in the app's settings.

### Headless machines

On a server without a browser, add `--no-browser` to the `app` method:

```sh
scorch --workspace work auth login --provider slack --no-browser
```

1. Scorch asks for the Client ID as usual, then prints the approval link.
2. Open the link in a browser on any device, your laptop or phone, and approve the app.
3. The browser then tries to open `http://localhost:8765/oauth/callback?…` and says it cannot connect. That is expected: nothing listens there. Copy the whole address from the address bar.
4. Paste it at Scorch's prompt. Scorch checks that it is the redirect for this attempt, then finishes the sign-in as usual.

The link and the address work for 10 minutes. An address that is not the redirect, or is cut off, is explained and asked for again; one from another sign-in attempt, or a declined approval, ends the attempt without contacting Slack. Ctrl-C at the prompt cancels. The code in the address is useless without a secret that only this run of Scorch holds, and it works once.

Plain `auth login` does not print the link; if it cannot open a browser it stops and suggests `auth login --no-browser`. You can also sign in on a machine with a browser and copy the configuration directory over with the credentials in the file store, or use the browser-session sign-in below. Scheduled runs that renew tokens need write access to the configuration directory; see the [systemd guide](../../systemd.md).

## Browser-session sign-in

While you are signed in to Slack in a web browser, the browser holds a session token (it starts with `xoxc-`) and a cookie named `d` (its value starts with `xoxd-`). Scorch can use that pair from your own browser. Both values are available to you through your browser's developer tools while `https://app.slack.com` is open; the exact panels depend on the browser, so consult its documentation.

Keep these points in mind before you use them:

- Slack does not support this. It can stop working whenever Slack changes something, and the session ends when you sign out in that browser. During long cleanups Slack has also ended sessions on its own; sign in again if a run stops with `invalid_auth`.
- The pair is as powerful as your password. Never paste it into issues, chat, or scripts.
- Sets such as `set:public_channels` and patterns such as `project-*` work through the session's broad legacy `read` permission, which Slack lists as accepted for its channel list but does not document for this use. If Slack stops listing it, sets and patterns stop with `missing_scope`; names and IDs keep working. See [how Scorch checks the permissions](channels.md#sets-and-patterns-need-confirmed-permissions).
- Reaction cleanup scans channel history and therefore needs a [date limit](../../cli.md#dates). Scanning a wide set such as `set:public_channels` reads every channel in it and can take a long time; prefer a narrow set or pattern and a short date range.

### Sign in

Sign in to a new workspace, `work`, with the browser session:

```sh
scorch --workspace work auth login --provider slack --method browser-session
```

Scorch asks for the token first, then for the cookie. Enter only the cookie's value, the part after `d=`: not the name, not a whole `Cookie:` header, and not several cookies at once. Both prompts hide what you type.

To skip the prompts, `--secrets-stdin` reads the token and then the cookie from standard input, one per line. Nothing else is asked, so this works without a terminal and in JSON output mode too. Here they come from a file only you can read, which you delete afterwards:

```sh
scorch --workspace work auth login --provider slack --method browser-session --secrets-stdin < slack-session.txt
```

To replace the saved values later, run the same command; press Enter at a prompt to keep the saved value, or run `auth reset --method browser-session` to start from nothing.

## What each token can do

| Feature                                        | Slack app token | Browser session |
| ---------------------------------------------- | :-------------: | :-------------: |
| Channels by name or ID                         |       ✅        |       ✅        |
| Channel sets and `*` patterns                |       ✅        |       ✅        |
| Delete and redact messages                     |       ✅        |       ✅        |
| Delete your files, find orphaned uploads       |       ✅        |       ✅        |
| Remove your reactions through Slack's index    |       ✅        |       ❌        |
| Remove your reactions by scanning history      |       ✅        |       ✅        |
| Renews itself                                  |       ✅        |       ❌        |

A bot token is not an option: it represents the bot, not you, and cannot find or delete your messages. Scorch refuses one with `bot_token_unsupported`, by its `xoxb-` prefix before any request, or when `auth.test` answers for a bot.

## After signing in

Scorch stores the credential in your operating system's keychain when one is available (the macOS Keychain, or on Linux a Secret Service such as GNOME Keyring, or KWallet), otherwise in `credentials.yaml` in the configuration directory, readable only by you. It also records the account and workspace the credential belonged to. If the credential later signs in as someone else, every command stops with `identity_mismatch`; sign in to the recorded account again, or run `auth reset` to switch the alias to the new account. See [credential storage](../../configuration.md#credential-storage) for the details and for moving credentials between the keychain and the file.

To check a saved credential without changing anything:

```sh
scorch --workspace work auth check
```

If a credential may have leaked, sign out of Slack in the browser or revoke the app token from Slack's app management page, then run `auth login` again. Deleting the copy Scorch stored does not invalidate the credential itself.
