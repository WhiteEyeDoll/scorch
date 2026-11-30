# Documentation

Scorch's documentation is written for two readers. Start with the set that matches you.

## Using Scorch

Plain-language guides. They assume you know your way around a terminal and your chat service, nothing more.

| Guide                                        | Covers                                                                                   |
| -------------------------------------------- | ---------------------------------------------------------------------------------------- |
| [README](../README.md)                       | What Scorch does, installing it, and the steps of a first cleanup                        |
| [Providers](providers/README.md)             | Each chat service's sign-in, first cleanup, channel syntax, limits, and error codes      |
| [Configuration](configuration.md)            | The configuration directory, choosing and protecting channels, pins, where credentials live |
| [CLI reference](cli.md)                      | Every command and option, dates, output modes, JSON reports, exit codes                  |
| [Troubleshooting](troubleshooting.md)        | Error codes, discovery stops, and what to do after a stopped run                          |
| [Scheduled runs with systemd](systemd.md)    | Running Scorch from a user timer, preview first                                          |
| [Installation](packaging.md)                 | uv, pip, pipx, source checkouts, archives, and the container                             |
| [Security policy](../SECURITY.md)            | Reporting a vulnerability privately, and what Scorch does not promise                     |

## Changing Scorch

Technical references and design records. They use the project's own vocabulary; the [glossary](glossary.md) defines it. Start with [CONTRIBUTING.md](../CONTRIBUTING.md).

| Document                                                    | Covers                                                                                           |
| ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| [Contributing](../CONTRIBUTING.md)                          | Setting up, the check to run, and what review looks for                                          |
| [Python library](library.md)                                | Discovering and applying plans from Python, provider contracts, embedding a custom provider      |
| [Coding conventions](conventions.md)                        | Rules for types, pydantic, duplication, function shape, errors, and naming                       |
| [Development guide](development.md)                         | Checks, the release check and releases, test data, and the live integration suite                |
| [Test suite](testing.md)                                    | Suite layout, fakes, isolation, and where each safety behaviour is tested                        |
| [Glossary](glossary.md)                                     | The project's terms and what each means in code, CLI output, and documents                       |
| [Design overview](design/README.md)                         | The decisions behind the architecture and the detailed design documents                          |
| [Agent guidance](../AGENTS.md)                              | What coding agents must read, never run, ask about, and report                                   |
| [Changelog](../CHANGELOG.md)                                | What each release changed                                                                        |
| [To do](../TODO.md)                                         | Planned work that is not implemented yet                                                         |
| [Logo and colours](../assets/README.md)                     | The logo files, the palette, and the terminal styles                                            |
