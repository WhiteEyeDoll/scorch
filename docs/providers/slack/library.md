# Using the Slack provider from Python

[Slack](README.md) · [Python library](../../library.md) · [Slack provider design](design.md)

The [library reference](../../library.md) covers the engine and the registry for every provider. This page adds what is particular to Slack: the credentials the registry takes, opening `SlackProvider` around your own SDK client, and what that client does.

## Registry credentials

`create_provider("slack", credentials)` reads two keys of the credentials mapping:

| Key | Holds |
| --- | --- |
| `token` | A user token: a Slack app's, or a browser session's (`xoxc-`). A bot token (`xoxb-`) is refused with a `RefusedInputError` whose `provider_code` is `bot_token_unsupported` and `meaning` `setup_required`, as `auth.test`'s `ProviderError` for a bot is |
| `cookie` | The browser session's raw `d` cookie; required with an `xoxc-` token, and nothing else |

A Slack-app sign-in saves more keys beside the token, such as `client_id` and `refresh_token`, which its renewal reads; the factory ignores them.

## Quick start

`SlackProvider` wraps the official SDK's `AsyncWebClient`. `open_client` creates that client with Scorch's transport safeguards from a `SlackCredentials` record, the token and, for a browser session, its `d` cookie, and closes it on exit; keep every provider call inside its context. A failure to open or close the client's session is a `ProviderError` with the code `request_failed`, which never repeats what the failure said; an exception your code raises inside the context passes through unchanged.

```python
import asyncio
from datetime import UTC, datetime

from scorch.cleanup import (
    CleanupCancelledError,
    CleanupStoppedError,
    MessageCleanup,
    TimeBounds,
)
from scorch.errors import ChatError
from scorch.providers.slack import SlackProvider
from scorch.providers.slack.session import SlackCredentials, open_client


async def main(credentials: SlackCredentials, *, apply: bool = False) -> None:
    try:
        async with open_client(credentials, timeout=30) as client:
            cleanup = MessageCleanup(SlackProvider(client))
            plan = await cleanup.discover(
                include=["set:public_channels"],
                bounds=TimeBounds(end=datetime(2025, 1, 1, tzinfo=UTC)),
                exclude=["archive-*"],
            )
            print(
                plan.provider,
                plan.identity.user_id,
                plan.identity.workspace_id,
                len(plan.messages),
            )
            if apply:  # Obtain explicit authorization in your application first.
                result = await cleanup.apply(plan)
                print(result.deleted, result.redacted)
                print(result.already_gone, result.failed)
    except CleanupCancelledError as error:
        print("Cancelled; known partial results:", error.result)
        raise  # Preserve task cancellation after recording the partial result.
    except CleanupStoppedError as error:
        print("Stopped; known partial results:", error.result)
    except ChatError as error:
        print(f"Chat cleanup failed: {error}")


# Obtain credentials securely; never hardcode real ones.
# Browser-session tokens require their matching raw d cookie.
# asyncio.run(main(SlackCredentials(token=token, cookie=cookie)))  # Preview only.
```

`SlackProvider` is not a context manager and never closes the client it was given. If you pass in an `AsyncWebClient` you created yourself, its transport settings and lifetime are yours, and the `open_client` safeguards described under [the SDK client](#the-sdk-client) do not apply.

## The SDK client

The adapter calls named `slack-sdk` methods (`auth_test`, `users_info`, `conversations_list`, `conversations_info`, `conversations_members`, `search_messages`, `conversations_history`, `conversations_replies`, `chat_delete`, `chat_update`, `files_list`, `files_info`, `files_delete`, `reactions_list`, `reactions_get`, `reactions_remove`) over the SDK's aiohttp transport. Slack Bolt is not needed.

A client from `open_client` behaves as follows:

- It retries only definitive HTTP 429 responses, at most three times, and only when `Retry-After` is a single valid value of at most 60 seconds. It never retries timeouts, server errors, or connection failures, so a change is never sent twice. `retries=False` disables even the 429 handling.
- The timeout applies to each HTTP attempt; rate-limit waits add to the total.
- It refuses redirects, keeps no cookies from responses, and sends only the configured `d` cookie.
- The SDK's own logging is silenced, so tokens and message text never reach your debug logs.
- It honours scheme-specific proxy variables and `NO_PROXY` but never reads `.netrc`; proxy credentials must be in the proxy URL.

The identity comes from `auth_test` (user and workspace IDs, workspace name) and `users_info` (the email in `Identity.user`, `None` without the email scope or an email, and whether the account is an administrator or owner, in `Identity.may_delete_others`, `None` when Slack does not say). Every `get_identity()` call verifies the account with `auth_test` again, but reads each account's email and role only once per provider, because they label the account and warn, and authorize nothing. Every channel resolution verifies the account with `auth_test` and binds the provider to it; `list_messages`, `list_files`, and `list_reactions` refuse another identity, or a channel this provider did not resolve, before reading anything. Search targets are channel IDs, never names. After deletions, Slack's search index lags for about half a minute ([observed](behaviour.md)); discovery restarts an inconsistent search from the first page up to three times (after 10, 10, and 20 seconds) and reports each restart as a `search_retry` note. For several channels, discovery searches every conversation once and keeps the hits by channel ID, and lists the user's files once. It searches each channel instead when the first page shows more pages than there are channels, or more results than search returns, and lists each channel's files instead when the one listing's pages and the share re-reads its files need would take more requests than there are channels.

The desktop sign-in (`scorch.providers.slack.oauth`) uses the SDK's authorization URL generator, adds the PKCE parameters itself, and runs a local callback server. The SDK's token-exchange helpers require a client secret, so the exchange is a single `api_call("oauth.v2.access", ...)` without one and without retries. The [SDK integration notes](sdk-integration.md) give the reasons for each of these choices.
