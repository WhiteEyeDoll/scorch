# A local Zulip server for tests

[Development guide](../../development.md#integration-tests) · [Test suite](../../testing.md)

Zulip's live tests run against a Zulip server on your own machine instead of a hosted organisation, so they need no account, no network beyond the image downloads, and leave nothing behind. `integration/zulip/server.py` starts that server, seeds it, and removes it.

## Requirements

- Rootless [podman](https://podman.io/). The command runs Zulip's [official images](https://github.com/zulip/docker-zulip) as one pod; it needs no compose tool.
- About 4 GB of free disk for the images, most of it Zulip's own, and 2 GB of memory while it runs.
- `zulip.localhost` resolving to your machine. systemd-resolved, as on Fedora and Ubuntu, resolves every `*.localhost` name; elsewhere, add it to `/etc/hosts`.

## Usage

Run it from the repository root. Start and seed it; a first start takes a few minutes:

```sh
uv run python -m integration.zulip.server up
```

See whether it is stopped, or where it answers:

```sh
uv run python -m integration.zulip.server status
```

Remove the pod, its secrets, and the state:

```sh
uv run python -m integration.zulip.server down
```

To run the live suite against it, set up the suite's own configuration directory once, if it is not set up yet:

```sh
uv run python -m scripts.integration_tests --init
```

Then sign `me` in under an alias in that directory, and run the suite with that alias; the Slack tests skip:

```sh
uv run python -m integration.zulip.server sign-in --workspace zulip-local
uv run python -m scripts.integration_tests --workspace zulip-local --acknowledge-disposable
```

`sign-in` saves `me`'s API key and the server's certificate path in the suite directory's credentials file, once the server confirms the account, and adds the alias to its `config.yaml`; `--config-dir DIR` names another suite directory. Run it again after each `up`, which creates new keys. The live tests act as `me` and `other`, work in channels they create under the run's tag, and the owner archives those channels at the end.

The suite also runs against another organisation, such as a disposable one on Zulip Cloud, with one member's account signed in under an alias of the suite's directory. Without the local server's members, the tests that need a second member skip, the others check only the member's own items, and the member archives the run's channels where the organisation lets it. Name the provider when the alias is also another provider's:

```sh
uv run python -m scripts.integration_tests --workspace sandbox --provider zulip --acknowledge-disposable
```

`up --port PORT` serves on another port than 8443, and `--state-dir DIR` keeps the state elsewhere than `scorch-zulip-server` in the XDG state directory (`~/.local/state` by default). `up` refuses to start while the pod exists; run `down` first. Nothing persists between runs: `down` deletes the server's data with its containers, and every `up` starts empty.

## What `up` sets up

- The server at `https://zulip.localhost:8443`, with a self-signed certificate. Clients verify it with the certificate `up` copies to the state directory as `ca.crt`, never by turning verification off.
- One organisation, Scorch Test, with three users: its owner, `me`, whose history a cleanup removes, and `other`, who shares files, replies, and reacts where `me` cannot see.
- `server.yaml` in the state directory: the server's address, the certificate's path, and each user's email, password, and API key. Both files are private (`0600`, in a `0700` directory).

The services' own passwords are new for every `up` and held only as podman secrets. Every password goes to podman on standard input, never on a command line, where other users of the machine could read it.

## The organisation's settings

The organisation keeps Zulip's defaults, so members may delete and edit their own messages only within 10 minutes of sending them. That is what a cleanup meets on most organisations. The owner can lift both limits through the API, as a test of older messages needs:

```sh
curl --cacert ca.crt -u OWNER_EMAIL:OWNER_API_KEY -X PATCH https://zulip.localhost:8443/api/v1/realm \
  --data-urlencode 'message_content_delete_limit_seconds="unlimited"' \
  --data-urlencode 'message_content_edit_limit_seconds="unlimited"'
```

The values are JSON strings, quotes included.

## How it differs from docker-zulip's compose file

The command starts the same services with the same settings as docker-zulip's `compose.yaml`, with what a rootless pod needs instead:

- The services share the pod's network, so they reach each other on `127.0.0.1` rather than by service name.
- The server allows the host's open-files limit instead of the million it asks for, which a rootless container cannot raise past the host's.
- The server's host name has a domain part, because Zulip refuses one without, such as `localhost`.
- The images are pinned by digest, so every run tests the same server.
