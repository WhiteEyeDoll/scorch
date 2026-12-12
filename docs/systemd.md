# Scheduled runs with systemd

[README](../README.md) · [CLI reference](cli.md) · [Configuration](configuration.md)

This guide runs Scorch on a schedule with a systemd **user** timer on Linux. It runs as your own account; no root or system service is involved. Run every `systemctl --user` command below as the account that configured Scorch, never through `sudo`.

You first set up a timer that only previews, check what it would do, and only then let it make changes. Once it may make changes, nobody reviews the plan before each run.

## 1. Check the setup in a terminal

Install Scorch ([installation guide](packaging.md)) and find the executable:

```sh
command -v scorch
```

The units below assume `~/.local/bin/scorch`, where uv and pipx install it. Use the path `command -v` printed instead. For a source checkout, use the absolute path of its `.venv/bin/python` followed by `-m scorch`; never run `uv run` from a timer.

The examples use Slack's provider (`slack`), workspace `work`, and the default configuration directory. Sign in:

```sh
scorch --config-dir ~/.config/scorch --workspace work auth login --provider slack
```

Choose the channels and exclusions:

```sh
scorch --config-dir ~/.config/scorch --workspace work config
```

Preview, as the timer will:

```sh
scorch --config-dir ~/.config/scorch --workspace work --output-format json messages delete --older-than 30d --preview
```

Check the account, workspace, channel IDs, dates, and counts. Keep lasting exclusions in the saved `exclude`. Sets and patterns are expanded again on every run, so they can pick up new channels; see [choosing channels](configuration.md#choosing-channels).

Two things matter for unattended runs:

- **Credentials.** Scorch reads them from its own store, never from the unit file, arguments, or `Environment=`. A timer without a desktop session cannot unlock the OS keychain, so for such a workspace run `scorch --workspace work config set credential-store file`, and `auth login` if it warns that no saved credentials could be read. Otherwise the run fails with an error.
- **Renewal.** Even a preview may renew credentials, such as a Slack app's, and save them. It never changes messages.

## 2. Create the units

Create the directory for your own units:

```sh
mkdir -p ~/.config/systemd/user
```

Save this as `~/.config/systemd/user/scorch-work.service`:

```ini
[Unit]
Description=Scorch messages for work

[Service]
Type=oneshot
ExecStart=%h/.local/bin/scorch --config-dir %h/.config/scorch --workspace work --output-format json messages delete --older-than 30d --preview
StandardInput=null
StandardOutput=journal
StandardError=journal
UMask=0077
Restart=no
```

- Keep the date limit in `ExecStart`, where it stays with the command. The directory, the workspace, and the output format can come from `Environment=` lines instead, which keeps `ExecStart` short; the subcommand and its flags must stay in `ExecStart` (see [environment variables](cli.md#environment-variables)):

  ```ini
  Environment=SCORCH_CONFIG_DIR=%h/.config/scorch SCORCH_WORKSPACE=work
  Environment=SCORCH_OUTPUT_FORMAT=json
  ExecStart=%h/.local/bin/scorch messages delete --older-than 30d --preview
  ```

- Every run must name its dates, so if a limit you keep in `SCORCH_OLDER_THAN` goes missing, the run stops with `invalid_dates` instead of covering every date. `--all-dates` has no variable: a unit that really means every date says so in `ExecStart`.

- `%h` is your home directory. `ExecStart` is not run by a shell: `~`, shell scripts, and command substitution do not work, and your shell's startup files are not read. Quote any argument with spaces using systemd's quoting rules.
- `--output-format json` is what a run without a terminal picks anyway; writing it out makes the report format explicit.
- `Restart=no` keeps a failed run from restarting at once. The next timer activation still starts a fresh run.

Optional hardening, if your systemd supports it (check with `systemd-analyze --user security scorch-work.service`):

```ini
[Service]
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=%h/.config/scorch
```

`ReadWritePaths` must include the configuration directory: renewing credentials replaces `credentials.yaml` by writing a new file beside it.

Save this as `~/.config/systemd/user/scorch-work.timer`:

```ini
[Unit]
Description=Run Scorch daily for work

[Timer]
OnCalendar=*-*-* 03:00:00
RandomizedDelaySec=15m
Persistent=false
Unit=scorch-work.service

[Install]
WantedBy=timers.target
```

This runs once a day after 03:00 **local time**, up to 15 minutes later at random. Scorch's own date limits stay in UTC. To see when the expression fires, without activating anything:

```sh
systemd-analyze calendar '*-*-* 03:00:00'
```

`Persistent=false` skips runs missed while the machine was off. With `Persistent=true`, a missed run happens soon after the timer is active again. With either setting, an active timer may fire right after the machine wakes from sleep. The timer never wakes a sleeping machine.

## 3. Run the preview once

Check the units:

```sh
systemd-analyze --user verify ~/.config/systemd/user/scorch-work.service ~/.config/systemd/user/scorch-work.timer
```

Load them:

```sh
systemctl --user daemon-reload
```

Run the service once:

```sh
systemctl --user start scorch-work.service
```

Read what it printed:

```sh
journalctl --user-unit=scorch-work.service --since today --no-pager --output=cat
```

Read the JSON preview, or the error report. The journal also contains systemd's own messages, so its whole output is not one JSON document.

A oneshot service is `inactive` after it finishes; that is normal. Its result and exit status show whether it succeeded:

```sh
systemctl --user show scorch-work.service --property=Result --property=ExecMainStatus
```

## 4. Turn on the timer

Start the timer, and start it again at every login:

```sh
systemctl --user enable --now scorch-work.timer
```

Show its next run:

```sh
systemctl --user list-timers --all scorch-work.timer
```

Show the timer's and the service's state:

```sh
systemctl --user status --no-pager scorch-work.timer scorch-work.service
```

The timer now starts the service on schedule, and does so again after every login or reboot. **The scheduled runs are still previews.** `list-timers` shows the next run, including the random delay.

systemd does not start the service while it is still running, but nothing stops a manual Scorch run, or another service, at the same time. Avoid overlapping runs that share renewable credentials.

## 5. Let it make changes

Do this only after checking the preview. First stop the timer:

```sh
systemctl --user disable --now scorch-work.timer
```

In the `ExecStart` line in `scorch-work.service`, replace `--preview` with `--no-confirm`. That deletes the messages. To do something else instead, also change `delete`:

| You want                                                      | Change `delete --older-than 30d --preview` to          |
| ------------------------------------------------------------- | ------------------------------------------------------ |
| Delete                                                        | `delete --older-than 30d --no-confirm`                 |
| Edit messages to the marker, never delete                     | `redact --older-than 30d --no-confirm`                 |
| Delete, and edit only messages the service refuses to delete  | `delete --redact-on-failure --older-than 30d --no-confirm` |
| Edit, and delete only messages the service refuses to edit    | `redact --delete-on-failure --older-than 30d --no-confirm` |

A preview of a fallback shows exactly what the change will do: preview `redact --delete-on-failure --older-than 30d --preview` before turning it on. `--preview` and `--no-confirm` together are refused, so a unit that adds one without removing the other fails without changing anything. Add `--max-messages COUNT` to stop with `plan_too_large`, without changes, if a run finds more than `COUNT` messages. A unit for `files delete` or `reactions remove` works the same way, with `--max-files` or `--max-reactions`. Read about [what redaction leaves behind](cli.md#redaction) before choosing it.

Check the unit:

```sh
systemd-analyze --user verify ~/.config/systemd/user/scorch-work.service ~/.config/systemd/user/scorch-work.timer
```

Reload it:

```sh
systemctl --user daemon-reload
```

Turn the timer back on:

```sh
systemctl --user enable --now scorch-work.timer
```

Show its next run:

```sh
systemctl --user list-timers --all scorch-work.timer
```

**From now on every run makes changes without asking.** Each run builds a new plan; the preview you read is not saved or reused. Changing the saved channels, exclusions, credentials, or the dates in the unit changes what later runs do.

## Watching, pausing, and failures

Check the status and journal regularly. Read both the exit status and the report's `error`, `stopped`, and outcome fields; see [errors and exit codes](cli.md#errors-and-exit-codes).

- **A failed run does not stop the timer.** Disable the timer while you investigate, so the next run does not act as an unattended retry.
- **No sign-in from a service.** Expired or revoked credentials, a missing network, or permissions the service cannot confirm make a run fail. Sign in again in a terminal. A run that starts before the network is up fails too; the next activation tries again.
- **Keep the directory writable.** Renewing credentials needs write access to `credentials.yaml` and to the configuration directory.
- **Avoid `--verbose`.** In table output it writes message text into the journal; the JSON reports a service prints never contain it. Even those identify the account and channels by ID, and a `config` change names the exclusions it removed, so protect the journal and any saved reports. A JSON error never repeats a channel reference from your configuration, as a table error may ([JSON report contract](cli.md#json-report-contract)).
- **Stopping the timer does not stop a running service.** `systemctl --user stop scorch-work.service` sends SIGTERM, which Scorch handles like Ctrl-C at any point. Before anything changes, such as while it signs in, renews its sign-in, or waits for another Scorch command to finish with the configuration directory or for the OS keychain to answer, the run ends with `cancelled` at once, except that the save of a renewed sign-in is let finish, so it is kept; once it is changing things, the run stops, the report with the known outcomes still goes to the journal with `"interrupted": true`, and the exit status is `1`. A change in flight may have happened and is reported as uncertain. Nothing is rolled back; see [after a stopped run](troubleshooting.md#after-a-stopped-run) before running again. If the stop takes longer than the unit's `TimeoutStopSec=` (90 seconds by default), systemd kills the run and no report is printed.

To pause, run `systemctl --user disable --now scorch-work.timer`. After editing a unit, run `systemctl --user daemon-reload`; after changing the schedule, also `systemctl --user restart scorch-work.timer` and check `list-timers`. A restarted timer may catch up or fire on wake as described above, so think about that before restarting one that makes changes.

## Optional: run while logged out

The user manager normally runs only while you are logged in. To keep it running after logout and start it at boot:

```sh
loginctl enable-linger
```

Some systems require an administrator for this. Lingering applies to **all** your user services, not only Scorch. It does not provide a network, unlock an encrypted home directory, or wake a sleeping machine. Undo it with `loginctl disable-linger`, after checking that no other service relies on it.

For the details of scheduling and sessions, see [systemd.timer](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html) and [loginctl](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html).
