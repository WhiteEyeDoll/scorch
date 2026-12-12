# Slack's live tests

[Slack](README.md) · [Development guide](../../development.md#integration-tests) · [Signing in to Slack](sign-in.md) · [Test suite](../../testing.md)

Slack's part of the [integration suite](../../development.md#integration-tests) is in `integration/slack/`: the Slack target (`target.py`), Slack's seeder (`seeding.py`), which also gives the test-data command its Slack items, and the live tests. The development guide describes the shared runner, the suite's configuration directory, and how to run it.

Use a disposable workspace. The suite creates, edits, and deletes data there.

## What the tests cover

- message shapes through preview, redaction, and deletion; archived channels; the search lag after deletions;
- file scope and orphans, across several channels and both in one run; a file shared beyond the chosen channel taken out of it with the message's text and formatting kept, deleted whole with `--whole-files` unless an excluded channel holds it, and a link preview of a file kept, not planned;
- reaction discovery and removal, through Slack's reaction index with an app token and by a history scan with a browser session;
- channel patterns and sets, including pattern exclusions and `set:archived` excluded, and checks that a private channel is listed; `set:archived` as an inclusion with a Slack-app alias only, because a browser session would scan every archived channel;
- group direct messages, when the workspace has two other people to open one with;
- pinning names to IDs, stale pins, and a channel rename (skipped when workspace policy forbids renaming);
- renewing a Slack-app sign-in in place.

The tests every provider runs alike, such as moving credentials between stores, run for a Slack alias too ([integration tests](../../development.md#integration-tests)).

[Observed Slack behaviour](behaviour.md) records what Scorch relies on and which live test checks it.

## How the Slack target works

- It creates channels named `scorch-it-<tag>-…`, seeds them through `seeding.py`, and archives them afterwards unless you pass `--keep`. Archived channels keep their names, so a second run with the same `--tag` can collide with them when it creates its channels: use each tag once, or leave `--tag` out for a random one.
- It reads history, thread replies, and uploads back through every page with the provider's own pagination checks, which stop on a repeated cursor, inconsistent paging, or a page limit rather than treating a partial read as proof that something is gone.
- Every cleanup report the CLI prints during a run is validated against its model in [`reports.py`](../../../src/scorch/cli/reports.py), so a live run checks the JSON contract too. Each CLI call runs with Scorch's own `SCORCH_*` variables cleared.
- The orphaned-file test deletes orphaned uploads only from the last day and only when they are exactly the run's own; any other orphaned upload in that window stops it, so remove leftovers first.

## Disposable test data

The [test-data command](../../development.md#disposable-test-data), `integration/create_test_data.py`, creates Slack's items for a Slack alias through `seeding.py`, which also seeds the live tests' channels. The development guide shows how to run it and lists the safeguards; this section adds Slack's details. For example, ten numbered messages, one of every shape, two thread replies, three uploads, and two reactions on every numbered message:

```sh
uv run python -m integration.create_test_data --workspace sandbox testing:10 --shapes --threads 2 --files 3 --reactions fire,tada --apply
```

- A channel is named by its name, with or without `#`, or its ID. It must exist, be unarchived, and have you as a member.
- The shapes, in the order a channel receives them, are non-Latin, mrkdwn, Block Kit, attachments, edited, pinned, `me_message`, long, emoji, mentions, and link. The `edited` and `pinned` shapes change only the message they just posted, in a follow-up recorded with the message's timestamp. The `pinned` shape needs `pins:write`, which a Slack app made for Scorch lacks: use a browser sign-in, or the [setup app](#choose-a-setup-alias).
- Replies go in the thread of the first numbered message.
- A message's ID in the manifest is its timestamp. An upload is one item, although the SDK's upload helper makes several requests for it.
- Apart from the SDK's bounded waits on HTTP 429, nothing is retried.

## A Slack-app sign-in

The suite normally runs against a workspace signed in with a browser session. The sections below set up a second alias signed in through a Slack app, so the paths only an app token reaches are tested live too: the reaction index, `set:archived` as an inclusion, and token renewal.

## Why two aliases

The suite does its own Slack work around Scorch: it creates, renames, and archives test channels, and seeds messages, files, and reactions. Creating and archiving channels needs `channels:write` and `groups:write`, and seeding a pinned message needs `pins:write`, which a Slack app made for Scorch deliberately lacks. Rather than give the test app more permissions than real users have, which would hide missing-scope bugs, the suite takes a **setup alias** for its own calls:

| Alias | Signed in with | Used for |
| --- | --- | --- |
| Tested, for example `sandbox-app` | The Slack app, created from the [documented manifest](sign-in.md#create-the-app-once), exactly as users do | Every `scorch` command the tests run |
| Setup, for example `sandbox` | Anything with write access, for the **same person** in the **same workspace**: a browser session, or the setup app below | Creating, seeding, reading back, and archiving test data |

Both aliases live in the suite's own configuration directory (see [integration tests](../../development.md#integration-tests)); the commands below use the default, `~/.config/scorch-integration`. The suite checks at start, and whenever it loads the setup alias again, that both sign in as the same person in the same workspace: the seeded messages must be the tested person's own. The setup alias must differ from the tested one, and it is not tested itself; if it is a Slack app, its token renews in place as for any command.

## Set up the tested alias

1. In the disposable workspace, create the app from the manifest in [Create the app once](sign-in.md#create-the-app-once). Keep `token_rotation_enabled`: rotation is what the renewal tests exercise.
2. If the suite's directory is new, mark it first with `uv run python -m scripts.integration_tests --init`. Then sign in a new alias; this adds it to the suite's directory, and the tests choose their own channels. On a machine without a browser, approve on another device and paste the address back ([headless machines](sign-in.md#headless-machines)):

   ```sh
   scorch --config-dir ~/.config/scorch-integration --workspace sandbox-app auth login --provider slack --no-browser
   ```

   Once it is signed in, check the account it signed in as:

   ```sh
   scorch --config-dir ~/.config/scorch-integration --workspace sandbox-app auth check
   ```

   `auth check` should show the same user and workspace IDs as the setup alias.

## Choose a setup alias

**A browser session of the same person** works without anything else to create: sign in an alias for it in the suite's directory with `auth login --method browser-session`. Slack can end a browser session at any time, and the suite then stops at start with `invalid_auth`; sign that alias in again with `auth login --method browser-session`.

**A setup app** lasts longer. Create a second app from this manifest. It has Scorch's scopes plus the three the suite needs, two to manage channels and one to pin a seeded message, and it is only for tests: never give it to users.

```json
{
    "display_information": {
        "name": "scorch-integration-setup"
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
                "mpim:history",
                "channels:write",
                "groups:write",
                "pins:write"
            ]
        }
    },
    "settings": {
        "token_rotation_enabled": true
    }
}
```

Configure and sign in an alias for it (for example `sandbox`) the same way as the tested alias.

## Run the suite

Run it with the tested alias and the setup alias:

```sh
uv run python -m scripts.integration_tests --workspace sandbox-app \
  --setup-workspace sandbox --acknowledge-disposable
```

Run a browser-session alias on its own, without `--setup-workspace`. One run uses the suite's directory at a time, and the setup alias must differ from the tested one.

## Testing renewal

A fresh sign-in has about 12 hours left, so on its own a run renews nothing. `test_an_app_token_due_for_renewal_is_renewed_in_place` therefore moves the saved expiry to one minute ahead and runs a preview: the command must renew through Slack's refresh (`oauth.v2.access`), rotate both the access and the refresh token, keep the recorded account, and leave a sign-in that `auth check` accepts without renewing again. Each run spends one refresh token; if Slack refuses the refresh, sign the alias in again. A browser-session alias skips the test, since such sessions do not renew. A Slack-app refresh token also expires after 30 days, as Slack's [PKCE documentation](https://docs.slack.dev/authentication/using-pkce/) states; after that, sign the alias in again.

## When something goes wrong

- **`missing_scope` from `conversations.create`** at the start: the run has no setup alias, or the setup alias lacks `channels:write` / `groups:write`. Pass `--setup-workspace`. A `missing_scope` from `pins.add` while seeding means the setup alias lacks `pins:write`.
- **"The setup alias must sign in as the same person"**: the two aliases belong to different people or workspaces.
- **"not set up for the live suite"**: run `uv run python -m scripts.integration_tests --init` (with the same `--config-dir`, if any) and sign the aliases in there.
- **"Another live run is using this configuration directory"**: wait for it, or use another directory with `--config-dir`.
