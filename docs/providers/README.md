# Providers

[Documentation index](../README.md) · [README](../../README.md) · [Coding conventions](../conventions.md#provider-neutrality)

Scorch reaches each chat service through a provider. What holds for one service only, such as how to sign in, its channel syntax, its limits, its error codes, and how its provider is built, is documented here, one directory per provider. The rest of the documentation holds for every provider ([provider neutrality](../conventions.md#provider-neutrality)).

| Provider | Name                 | Documents         |
| -------- | -------------------- | ----------------- |
| Slack    | `slack`              | [Slack](slack/README.md) |
| Zulip    | `zulip`              | [Zulip](zulip/README.md) |

## What each provider documents

| Page                 | Covers                                                                                        |
| -------------------- | --------------------------------------------------------------------------------------------- |
| `README.md`          | The provider's documents, for people using it and for people changing it                     |
| `sign-in.md`         | The sign-in methods, what each can do, and keeping the credentials safe                       |
| `first-cleanup.md`   | A walk-through from signing in to deleting two test messages                                  |
| `channels.md`        | The channel syntax: names, IDs, sets, and patterns, and the permissions they need             |
| `cleanup.md`         | What the service adds to the cleanup commands, and its limits                                 |
| `troubleshooting.md` | The service's own codes and messages, and what to do                                          |
| `library.md`         | Using the provider from Python beyond the registry, when it offers more                       |
| `design.md`          | How the provider implements the shared contracts, and its own test suites                     |

A provider adds pages of its own where it needs them, such as Slack's SDK notes and observed behaviour. [Adding a provider](../design/adding-a-provider.md) lists what a provider must satisfy.
