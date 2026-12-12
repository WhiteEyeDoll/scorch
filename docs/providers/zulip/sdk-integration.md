# SDK integration decisions

[Zulip](README.md) · [Design](design.md) · [Observed behaviour](behaviour.md) · [Slack's SDK decisions](../slack/sdk-integration.md) · [Execution safety](../../design/cleanup-execution.md)

How Zulip's provider uses the official [`zulip`](https://pypi.org/project/zulip/) Python SDK, where Scorch adds its own safeguards, and why. The session and the request boundary are `providers/zulip/session.py` and `boundary.py`; the [design](design.md) covers the rest. These decisions were made against `zulip` 0.9.1, the only release checked, which `pyproject.toml` allows by keeping `zulip` below 0.10, and `requests` 2.34; the tests in `tests/providers/zulip/` check them with the real SDK against a local server. Each section states a decision, then the reason.

## Use the official SDK, in threads

The provider uses `zulip.Client` and sends every request through its public `call_endpoint`, with the path and parameters the SDK's named method for the endpoint, such as `get_messages`, `delete_message`, or `register`, would send, because the named methods take no timeout ([session ownership](#session-ownership)). An endpoint the SDK names no method for, such as `DELETE /attachments/{id}`, goes the same way.

The SDK is synchronous: each request blocks on `requests`. The provider runs each one in a worker thread (`asyncio.to_thread`), one at a time, so the event loop keeps serving cancellation and progress. A request in a thread cannot be interrupted: after a cancellation, such as Ctrl-C or a service manager's stop, the engine records the item in flight as `interrupted` at once, an uncertain outcome that is never sent again ([cancellation](../../design/cleanup-execution.md#cancellation-and-teardown)), but the request goes on, and the command prints its report only when that request ends: up to the request timeout, counted separately for connecting and for each read. A second Ctrl-C, or a second stop, prints the report at once; the process still ends only when the request does.

The SDK answers with dictionaries, not exceptions, and never exposes the HTTP status of a JSON answer; an answer that is not JSON it replaces with a dictionary of its own whose `result` is `http-error`. The boundary accepts only an object whose `result` is `success` or `error`, and counts anything else as `invalid_response`, uncertain on a change. Every answer is parsed where it is received into small payload models that declare only the fields the provider reads, as Slack's are. A `result` other than `success` is classified by its `code` and the operation; on a change, any answer the classification does not name is uncertain.

This adds `zulip` and what it requires: `requests` (with `urllib3`, `idna`, `charset-normalizer`, and `certifi`), `distro`, `click`, and `typing-extensions`. `requests` is also a direct dependency, because the session uses its hooks and error types.

## Configuration comes only from Scorch

`zulip.Client` fills any argument it is not given from the environment and from `~/.zuliprc`, including whether to verify the server's certificate (`ZULIP_ALLOW_INSECURE`, `insecure`), which certificates to trust (`ZULIP_CERT_BUNDLE`, `cert_bundle`), and a client certificate (`ZULIP_CERT`, `ZULIP_CERT_KEY`). A developer's or another tool's settings would then steer Scorch's requests. Its constructor also builds a `requests` session and reads the server's settings, a request sent before any setting could be changed afterwards.

`ZulipClient` therefore overrides the SDK's public `ensure_session`, which the constructor calls for its first request, to build Scorch's own session, and `get_server_settings`, to pass Scorch's timeout. It is built in a worker thread when the factory's context opens, never in the factory itself.

| Concern | Choice | Reason |
| --- | --- | --- |
| Configuration file | `config_file` names a path that cannot exist | `~/.zuliprc` and `ZULIP_CONFIG` are never read |
| Server, email, API key | Always passed | The environment's `ZULIP_SITE`, `ZULIP_EMAIL`, and `ZULIP_API_KEY` are never read |
| Certificate verification | `insecure=False`; the session verifies HTTPS through an adapter whose SSL context is Python's default, the system's trusted certificates as Slack's session uses them, or one that trusts only the credentials' CA file; `cert_bundle` is always passed, the CA file or `requests`' own bundle, which nothing then reads | Verification can never be turned off; `requests` would otherwise trust `certifi`'s bundle instead of the system's, so a certificate a machine trusts would work for one provider and not the other; an unset `cert_bundle` would read `ZULIP_CERT_BUNDLE` |
| System trust | With no CA file, OpenSSL's `SSL_CERT_FILE` and `SSL_CERT_DIR` choose the system's trusted certificates, as they do for Slack's session | They are how a machine's administrator points Python at its trust store; the CA file, when given, is the only trust and ignores them |
| Client certificates | None on the session | An unset `client_cert` reads `ZULIP_CERT` and `ZULIP_CERT_KEY`, and no value means none: a `ZULIP_CERT` naming a missing file stops the constructor before any request, reported as `request_failed` |
| Environment credentials | `trust_env=False` on the session | `requests` would otherwise use `.netrc`, `REQUESTS_CA_BUNDLE`, and the proxy variables on its own |
| Proxy routing | The scheme's environment proxy for the server's address, unless `NO_PROXY` exempts it, set once on the session | Keeps proxy support without `trust_env`, as Slack's provider does |
| User-Agent | `Scorch`, set on the session | The SDK's adds the operating system's distribution and version |
| Logging and output | `verbose=False`; the `zulip` logger disabled and kept from propagating, for the whole process, as the SDK's logger is module-level and no client takes one of its own | The SDK prints retry progress when verbose and warns through its logger |

A test builds a client with every such variable and a `~/.zuliprc` present, and checks that none reaches a request.

## Session ownership

The factory's context creates the client and its `requests` session, and closes the session on exit, as it does when the constructor's own request fails; the SDK never closes it. A failure while opening, which can carry the address and the configuration, becomes a sanitized `request_failed`, or `redirect_rejected` for a redirect, and so does a failure while closing, as for every provider.

| Concern | Choice | Reason |
| --- | --- | --- |
| Timeouts | Every request passes Scorch's timeout through `call_endpoint(timeout=...)`; `open_client` checks the timeout again before building anything | The named methods always wait 15 seconds; library callers open the client without the registry, which checks it first |
| Redirects | Refused by a response hook, which closes the response, before any follow-up request | `requests` follows redirects for every method; credentials and changes must never go to another address, and a redirect answering a change leaves it uncertain |
| Request trace | The response hook records the status and `Retry-After` of the request in flight; the boundary sends the trace from the event loop once the thread returns, named by the endpoint's parts but its IDs and the method, such as `messages.delete` for a message's deletion and `messages.reactions.delete` for a reaction's removal | The SDK returns neither, and observers run on the event loop. The constructor's request is the one not traced |
| Cookies | None stored or sent: the session's cookie policy allows no domain | The API authenticates every request with the API key, and a cookie a proxy in front of the server set would otherwise be sent back |

The named methods do not take a timeout, so the provider calls each endpoint through `call_endpoint` with the same path and parameters the named method would send. The SDK's request loop, authentication, and encoding stay the SDK's.

## Bounded retries only

The SDK retries a 5xx answer, a timeout, and a connection error up to ten times, sleeping a second between, unless `retry_on_errors=False`. The provider passes `False`: a change whose answer was lost must never be sent again.

The SDK does not wait out a rate limit. The provider retries an answer with code `RATE_LIMIT_HIT` at most three times, each after the `retry-after` its body states when that is a number from 0 to 60 seconds; anything else stops the run as `ratelimited`. Zulip refuses a rate-limited request before acting on it ([observed](behaviour.md#rate-limits)), so this holds for changes too; the item may change during the wait, so a change makes the reads it began with again, and may be refused by them, before it is sent again. Each wait is reported through the provider-neutral observer, its end even when the wait is cancelled or fails (`wait_out`), and never counts as progress.

## Error codes and messages

- SDK exceptions can contain the server's address and the request. Every failure becomes a sanitized `ProviderError`, and code that uses the raw client must not print SDK exceptions or answers.
- A Zulip `code` is kept when it is a plain identifier (`safe_code`), lowercased; anything else becomes `unknown_error`. Keeping a code does not make a refusal safe: only the provider's classification does.
- Zulip answers most refusals with `BAD_REQUEST` and tells them apart only in its translated `msg`, which the provider never reads. Where an answer could mean already gone or refused, the provider reads the item back ([observed](behaviour.md#changes)).
- An answer that is not JSON, or no answer, on a change is uncertain and stops the run.

## Open questions

- **Sign-in.** Zulip has no third-party OAuth. Its desktop app's sign-in returns an API key after a browser login, through a one-time key the app supplies. Whether Scorch can use it for a browser sign-in is open.
