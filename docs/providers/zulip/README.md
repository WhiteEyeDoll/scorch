# Zulip

[Providers](../README.md) · [Documentation index](../../README.md) · [README](../../../README.md)

Zulip ships with Scorch as the provider `zulip`, for Zulip Server 13.0 and later, on Zulip Cloud or a server of your own. These documents cover what is particular to it; the [CLI reference](../../cli.md), the [configuration guide](../../configuration.md), and the [troubleshooting guide](../../troubleshooting.md) cover what every provider shares.

For people using Scorch with Zulip:

| Document                                  | Read it when                                                       |
| ----------------------------------------- | ------------------------------------------------------------------ |
| [Signing in](sign-in.md)                  | You are signing in with your API key                               |
| [Your first cleanup](first-cleanup.md)    | You want to try Scorch end to end on two test messages             |
| [Channel syntax](channels.md)             | You are choosing channels: names, IDs, direct messages, sets, and patterns |
| [Cleaning up in Zulip](cleanup.md)        | You want to know what Zulip adds to the commands, and its limits   |
| [Troubleshooting](troubleshooting.md)     | A run stopped with one of Zulip's codes or messages                |

For people changing Scorch's Zulip provider:

| Document                              | Covers                                                                              |
| ------------------------------------- | ----------------------------------------------------------------------------------- |
| [Using the provider from Python](library.md) | The credentials the registry takes, `ZulipProvider` around Scorch's client, `ZulipClient`, and what that client does |
| [Provider design](design.md)          | Its modules, identity, settings, discovery, changes, uploads, and reactions         |
| [SDK integration](sdk-integration.md) | How it uses the `zulip` package, and why                                            |
| [Observed behaviour](behaviour.md)    | Which Zulip behaviours the classification relies on, and the basis for each         |
| [Local server](local-server.md)       | A Zulip server in podman for development, what the live tests cover and running them against it, and test data |
