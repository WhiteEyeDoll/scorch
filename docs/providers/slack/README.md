# Slack

[Providers](../README.md) · [Documentation index](../../README.md) · [README](../../../README.md)

Slack ships with Scorch as the provider `slack`. These documents cover what is particular to it; the [CLI reference](../../cli.md), the [configuration guide](../../configuration.md), and the [troubleshooting guide](../../troubleshooting.md) cover what every provider shares.

For people using Scorch with Slack:

| Document                                  | Read it when                                                                  |
| ----------------------------------------- | ----------------------------------------------------------------------------- |
| [Signing in](sign-in.md)                  | You are choosing between a Slack app and a browser session, or signing in     |
| [Your first cleanup](first-cleanup.md)    | You want to try Scorch end to end on two test messages                        |
| [Channel syntax](channels.md)             | You are choosing channels: names, IDs, sets, and patterns                     |
| [Cleaning up in Slack](cleanup.md)        | You want to know what Slack adds to the commands, and its limits              |
| [Troubleshooting](troubleshooting.md)     | A run stopped with one of Slack's codes or messages                           |

For people changing Scorch's Slack provider:

| Document                                     | Covers                                                                                   |
| -------------------------------------------- | ---------------------------------------------------------------------------------------- |
| [Using the provider from Python](library.md) | `SlackProvider` around your own SDK client, and what Scorch's client does                |
| [Provider design](design.md)                 | Its modules, channel resolution, search verification, refusal codes, files, and reactions |
| [SDK integration](sdk-integration.md)        | How it uses `slack-sdk`, and why                                                          |
| [Observed behaviour](behaviour.md)           | Which Slack behaviours the classification relies on, and the basis for each              |
| [Live tests](live-tests.md)                  | What the live tests cover, the test-data command, and a Slack-app alias for the suite    |
