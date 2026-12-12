# Using the Zulip provider from Python

[Zulip](README.md) · [Python library](../../library.md) · [Zulip provider design](design.md)

The [library reference](../../library.md) covers the engine and the registry for every provider. This page adds what is particular to Zulip: the credentials the registry takes, opening `ZulipProvider` around Scorch's client, `ZulipClient`, and what that client does.

## Registry credentials

`create_provider("zulip", credentials)` reads these keys of the credentials mapping, and checks them before any request or file read; it refuses any it cannot use with `RefusedInputError`:

| Key | Holds |
| --- | --- |
| `site` | The organisation's `https://` address, such as `https://chat.example.com`, with no path beyond it |
| `email` | The account's login email |
| `api_key` | The account's API key, from Zulip's *Personal settings › Account & privacy* |
| `ca_file` | Optional: the full path of a CA certificate file, the only one trusted for the server instead of the system's trusted certificates |

## Quick start

`ZulipProvider` wraps the official SDK's `zulip.Client`. `open_client` creates Scorch's client, a `ZulipClient`, with Scorch's safeguards from a `ZulipCredentials` record, and closes its session on exit; keep every provider call inside its context. A failure to open or close the client's session is a `ProviderError` with the code `request_failed`, or `redirect_rejected` for a redirect, which never repeats what the failure said; an exception your code raises inside the context passes through unchanged.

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
from scorch.providers.zulip import ZulipProvider
from scorch.providers.zulip.session import ZulipCredentials, open_client


async def preview_zulip(credentials: ZulipCredentials, *, apply: bool = False) -> None:
    try:
        async with open_client(credentials, timeout=30) as client:
            cleanup = MessageCleanup(ZulipProvider(client))
            plan = await cleanup.discover(
                include=["set:public_channels"],
                bounds=TimeBounds(end=datetime(2025, 1, 1, tzinfo=UTC)),
                exclude=["archive-*"],
            )
            print(plan.provider, plan.identity.workspace_id, len(plan.messages))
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
# asyncio.run(preview_zulip(ZulipCredentials(site=site, email=email, api_key=key)))
```

`ZulipCredentials` takes the values the registry's keys hold, `ca_file` as a `Path`, unchecked: the registry is what checks them. `ZulipProvider` is not a context manager and never closes the client it was given. A client you build yourself, such as a plain `zulip.Client`, cannot be given to it: the provider needs `ZulipClient`'s timeout and response hook, and without `open_client` none of the safeguards below apply.

## The SDK client

The provider sends every request through the SDK's `call_endpoint`, in a worker thread, with the path and parameters the SDK's named method for the endpoint would send. The [SDK integration notes](sdk-integration.md) give the reasons for each choice. A client from `open_client` behaves as follows:

- It reads nothing from the `ZULIP_*` variables, `~/.zuliprc`, `.netrc`, or `REQUESTS_CA_BUNDLE`, and never sends a client certificate.
- It verifies the server against the system's trusted certificates, as Slack's provider does, or against the CA file alone when one is given; verification cannot be turned off.
- It waits out a rate limit at most three times, each of at most 60 seconds, and never retries a timeout, a server error, or a lost connection, so a change is never sent twice. The timeout applies to each request; rate-limit waits add to the total.
- It refuses redirects and keeps no cookies.
- It disables the SDK's `zulip` logger for the whole process, so nothing the SDK logs reaches your logging configuration. `urllib3`, beneath it, still logs each request's method, path, and query at `DEBUG` when your application turns that level on: IDs and the narrow it reads, never the API key, which travels in a header, nor message text, which travels in request bodies.
- It honours the scheme's proxy variable and `NO_PROXY`; proxy credentials must be in the proxy URL.

The identity comes from `GET /users/me` and `POST /register`: the user ID, the organisation's `realm_uuid` as the workspace ID, and the account's email and the organisation's name as labels. A server older than Zulip Server 13.0 is refused at that first account check. Every channel resolution and listing checks the account again and binds the provider to it, as the [design](design.md#identity) describes.
