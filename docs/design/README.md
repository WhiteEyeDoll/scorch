# Design overview

[Documentation index](../README.md) · [Contributing](../../CONTRIBUTING.md) · [Development](../development.md) · [Glossary](../glossary.md)

These documents describe how Scorch is built today and why. Scorch is a chat-cleanup tool with a CLI and a Python API, for any chat service a provider supports. Its central rule is conservative execution: an uncertain discovery or an uncertain change is never reported as a success or as complete erasure.

## Read by concern

| Document                                             | Answers                                                                                                                         |
| ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| [Architecture](architecture.md)                      | Which module owns channel syntax, exclusions, identity binding, configuration files, provider composition, and network resources? |
| [Cleanup execution and safety](cleanup-execution.md) | How is the scope frozen before authorization, how are plans checked, and what happens on refusal, ambiguity, or cancellation?  |
| [Providers](../providers/README.md)                  | How each provider implements the shared contracts, which SDK it uses and why, and the platform behaviour it relies on         |
| [Adding a provider](adding-a-provider.md)            | What any provider must satisfy, and the steps to add one                                                                        |

## Core decisions

1. **Policy is separate from platform mechanics.** The cleanup engine works on shared operations and models; providers own validation, discovery, and error classification for their platform.
2. **Operations are separate from resource lifetime.** `ChatProvider` has no context-manager methods. Factories return async contexts that open and close the resources.
3. **Upstream SDKs, not a client framework.** Providers call named SDK methods and use the SDK's public hooks. Scorch adds domain rules, and only the transport safeguards a destructive tool needs.
4. **Preview before authorization.** Discovery changes nothing. The CLI requires an explicit change subcommand and confirmation; library callers decide their own authorization.
5. **Report what is known.** A plan is a snapshot that may be incomplete. A failure or interruption does not prove a request had no effect, and items never attempted are not failures.
6. **Presentation stays at the edge.** The library never prompts or prints; interactive output and JSON reports belong to the CLI.
