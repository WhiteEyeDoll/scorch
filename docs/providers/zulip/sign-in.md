# Signing in to Zulip

[Zulip](README.md) · [Your first cleanup](first-cleanup.md) · [Troubleshooting](troubleshooting.md) · [Configuration](../../configuration.md)

Scorch signs in to Zulip with your own account's API key, the same key Zulip's own tools use. There is no browser sign-in and nothing to install in the organisation.

## Supported sign-in methods

Zulip's sign-in method, as `scorch providers zulip` lists it:

| Method | Command | What Scorch can do | How long it lasts |
| --- | --- | --- | --- |
| `api-key`: your account's API key | `auth login` | Everything: messages, uploads, and reactions | Until you generate a new key; it needs no renewal |

A bot's API key is refused (`bot_unsupported`): a bot can neither find nor change your messages. Zulip Server 13.0 or later is required (`server_too_old` otherwise); Zulip Cloud is always recent.

## Sign in

Sign in to a new workspace, `work`, with your API key:

```sh
scorch --workspace work auth login --provider zulip
```

Zulip's one sign-in method, `api-key`, signs in with your account's API key. Scorch asks for:

| Prompt | What to enter |
| --- | --- |
| Zulip organization address | The address you open Zulip at, such as `https://chat.example.com`: `https://`, the host, and nothing after it |
| Your Zulip login email | The email you sign in to Zulip with |
| Your Zulip API key | In Zulip, open **Personal settings**, then **Account & privacy**, and choose **Manage your API key**. Zulip asks for your password before it shows the key |
| CA certificate file | Only for a self-hosted server whose certificate your system does not trust, such as one with a self-signed certificate: the full path of the certificate that signed it, which Scorch then trusts for the server instead of your system's certificates. Press Enter otherwise |

Scorch asks the server who the key belongs to, shows the account and organisation, and saves the credentials in your operating system's keychain when one is available, otherwise in `~/.config/scorch/credentials.yaml`, privately. The certificate path is not a secret and is stored with them. `work` is a name you choose; [configuration](../../configuration.md#the-configuration-directory) describes the files.

To skip the prompts, give the values as options, `--site`, `--email`, and for a self-hosted server `--ca-file`, and the API key on standard input with `--secrets-stdin`; `scorch auth login --provider zulip --help` lists the options. With standard input redirected, Scorch asks for nothing, so this works without a terminal and in JSON output mode too: only the certificate file may then be left out, and a missing address, email, or key is refused with `input_required` ([signing in without a terminal](../../cli.md#auth)). Here the key comes from a file only you can read:

```sh
scorch --workspace work auth login --provider zulip --site https://chat.example.com --email me@example.com --secrets-stdin < api-key.txt
```

`scorch --workspace work auth check` verifies the saved key without changing anything.

## Keeping the key safe

The API key acts as you: anyone who has it can read and change everything you can. Scorch never prints it, never puts it in logs or reports, and never reads it from the environment. To revoke it, generate a new key in the same Zulip settings; the old one stops working at once, and `scorch auth login` asks for the new one.
