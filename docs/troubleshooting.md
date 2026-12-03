# Troubleshooting

Start with the log and the last state:

```sh
hermes-upgrade --status
tail -n 60 ~/.hermes/logs/hermes-upgrade.log
```

Paths assume the defaults; see [configuration.md](configuration.md).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done, or already up to date |
| 1 | failed and rolled back (or the manual rollback failed) |
| 2 | updated but degraded (`--force` only) |
| 3 | refused: preflight failed, bad config, or another run holds the lock; nothing was changed |
| 10 | `--check`: update available, local patches apply (or none configured) |
| 11 | `--check`: local patches conflict |

## Refusals (exit 3)

| Message | Cause | Fix |
|---|---|---|
| `config error: unknown config key 'x.y'` | typo or key from another version | fix or remove the key; see [configuration.md](configuration.md) |
| `config file not found` | `HERMES_UPGRADE_CONFIG` or `--config` points at a missing file | fix the path |
| `... is not a git checkout` | `paths.checkout` / `HERMES_AGENT_ROOT` wrong, or Hermes was not installed from git | point it at the directory that contains `.git` |
| `git fetch failed` | no network, or the checkout has no `origin` remote | `git -C <checkout> remote -v`; fix connectivity |
| `no stable release tag found` | the checkout has no `vX.Y.Z` tags | `git -C <checkout> fetch --tags origin` |
| `unknown release tag vX` | `--to` names a tag that does not exist | `git -C <checkout> tag -l 'v*'` |
| `launcher not found` | `<checkout>/.hermes/bin/hermes` is missing | run Hermes' own install/setup once so the launcher exists |
| `checkout has tracked modifications outside the local patches: [...]` | you edited files that are not in the live patch | commit them elsewhere, add them to the patch ([local-patches.md](local-patches.md)), or `git -C <checkout> checkout -- <file>` |
| `less than N GiB free` | disk under `hermes_home` is low | free space or lower `checks.min_free_gib` |
| `another upgrade is running` | the lock is held | see "Stuck lock" |
| `.hermes-update-in-progress exists: a hermes update is running` | a `hermes update` is running, or died and left its marker | wait; if no `hermes update` process exists, see "Stuck markers" |
| `--to X: a real upgrade always goes to the newest stable` | `--to` with a real upgrade | use `--to` only with `--check`/`--dry-run` |
| `local patches conflict in ...` | the patch does not apply on the new release | port it ([local-patches.md](local-patches.md)); or `--force` to run pure upstream |
| `edits to patched files that are not in ...` | the checkout holds local changes the revert would destroy; `--force` does not override | `git -C <checkout> diff HEAD > <live patch>` to keep them, or `git -C <checkout> checkout HEAD -- <files>` to drop them. Earlier copies are in `backups/upgrade-*/local-edits.diff` |
| `patch names an unsafe path` / `would escape the checkout` | a patch header or `files/` entry is absolute, has `..`, or a symlink leaves the checkout | fix the patch or the file layout |
| `runs with HERMES_HOME=... but this config uses ...` | the gateway unit belongs to another profile than the config in use | select the right config with `HERMES_UPGRADE_CONFIG` / `--config` |
| `systemd-run failed` | no systemd user session, or `systemd-run` missing | see "Detach failures" |

## Patch conflicts (exit 11)

| Symptom | Cause | Fix |
|---|---|---|
| `patches CONFLICT in: path` | upstream changed the lines your patch edits | port the patch step by step: [local-patches.md](local-patches.md) |
| `patches CONFLICT in: (import smoke failed)` | the patch applies but the code no longer imports, usually because a neighbouring file changed | run the import by hand in a scratch worktree (see below), fix the patch |
| conflict only because of a third-party module | a missing third-party module counts as "inconclusive", not a conflict; if you still see a conflict the failing module is first-party | check the `detail:` line in the log |

Reproduce the smoke by hand:

```sh
git -C ~/.hermes/hermes-agent worktree add --detach /tmp/hermes-port v0.24.0
cd /tmp/hermes-port && git apply --3way ~/.hermes/local-patches/local.patch
~/.hermes/hermes-agent/venv/bin/python -c 'import gateway.run, hermes_cli.main'
git -C ~/.hermes/hermes-agent worktree remove --force /tmp/hermes-port
```

Use the Python your install actually runs; `hermes-upgrade` takes it from `installs/*/facts.json`.

## Rollbacks (exit 1)

| Log line | Meaning | Next step |
|---|---|---|
| `ROLLBACK: hermes update exited N` | the upstream updater failed; its output is in the log just above | fix that cause, run again |
| `ROLLBACK: patch did not apply: ...` / `import smoke failed with the patch applied` | the port is wrong | fix the patch, `--check`, upgrade again |
| `ROLLBACK: hooks.post_update failed` | your hook exited non-zero; its output is in the log | fix the hook |
| `ROLLBACK: gateway unhealthy: <problems>` | see "Unhealthy gateway" | |
| `rollback step failed: <name>` | a step of the rollback itself failed | the notification says "incomplete"; do the step by hand (below) |
| `LOUD: gateway still active after two stops` | the unit did not stop | `systemctl --user stop <unit>`; check what keeps it alive |

Finish an incomplete rollback by hand:

```sh
systemctl --user stop hermes-gateway.service
git -C ~/.hermes/hermes-agent checkout -f --detach "$(python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.hermes/upgrade-state.json")))["old_sha"])')"
cp ~/.hermes/backups/upgrade-*/config.yaml ~/.hermes/config.yaml   # pick the right snapshot directory
systemctl --user start hermes-gateway.service
```

Skills are not rolled back. `skills_head` in the state file is the commit to return to if a skill was damaged.

## Unhealthy gateway

The rollback reason lists what failed:

| Problem text | Cause | Fix |
|---|---|---|
| `unit ... is not active` | the gateway crashed on start | `journalctl --user -u hermes-gateway.service -n 100` |
| `gateway_state is 'starting'`, not `'running'` | slow start | raise `gateway.health_timeout` |
| `gateway_state.json missing or unreadable` | Hermes version without that file, or `HERMES_HOME` differs between the tool and the gateway | check `ls $HERMES_HOME/gateway_state.json`; make sure the gateway unit and the tool use the same home |
| `gateway runs code X, expected Y` | the gateway started from an old checkout | check the unit's `WorkingDirectory`/`ExecStart` against `paths.checkout` |
| `platform 'telegram' was connected before the upgrade and is not now` | token or network problem after the update | check the platform credentials and the gateway log; if the platform is intentionally gone, `--force` |
| `gateway_state.json predates the restart` | the file was not rewritten | the gateway did not start, or runs under a different home |
| `health_url unreachable` | wrong URL or the API server is disabled | fix `gateway.health_url` or clear it |

## Stuck lock

`flock` locks vanish when the process ends, so a stuck lock means a run is still alive.

```sh
systemctl --user list-units 'hermes-upgrade-*'
journalctl --user -u 'hermes-upgrade-*' -n 50
```

If a unit is running, wait for it, or `systemctl --user stop hermes-upgrade-<id>` (the signal triggers a
rollback). If nothing runs and the lock file still blocks you, something else (an editor, a shell) has it
open: `fuser ~/.hermes/.hermes-upgrade.lock`.

## Stuck markers

| Marker | Written by | Safe to delete when |
|---|---|---|
| `~/.hermes/.upgrade-in-progress` | this tool | no `hermes-upgrade-*` unit is running (the unit normally removes it, even after `SIGKILL`) |
| `~/.hermes/.hermes-update-in-progress` | Hermes' own updater | no `hermes update` process exists |
| `hooks.maintenance_flag` file | this tool, if `~/.hermes/.hermes-upgrade.maintenance-ours` exists | no upgrade is running; delete both files. A stale flag silences any watchdog that honors it. |

```sh
pgrep -af 'hermes update|hermes-upgrade'      # empty means nothing is running
```

## Detach failures

| Symptom | Cause | Fix |
|---|---|---|
| `systemd-run failed: Failed to connect to bus` | no systemd user session (SSH without lingering, container) | `loginctl enable-linger $USER`, log in again; or run in the foreground with `--no-detach` from a terminal that is not inside the gateway |
| `systemd-run failed: ... not found` | not a systemd system | use `--no-detach` |
| `no result recorded for this run; see the log` | the unit ended without writing a result (killed, crashed) | read the log; `ExecStopPost` already removed the markers and sent a notification |
| the command prints `hermes-upgrade running as hermes-upgrade-<id>` and then nothing | normal while `hermes update` runs; output appears when a phase logs | `journalctl --user -u hermes-upgrade-<id> -f` |
| `hermes-upgrade` cannot find `hermes-upgrade` | `~/.local/bin` is not on `PATH` | add it, or use the full path |

## Notifications

| Symptom | Cause | Fix |
|---|---|---|
| nothing arrives | `hooks.notify` empty, or the command fails | the log shows `hook notify exited N`; run the command by hand with `HERMES_UPGRADE_MESSAGE=test` |
| the weekly check alerts every week | `last-alert` is not writable | check `~/.local/state/hermes-upgrade/last-alert` |
| no alert although a release is out | the same (release, result) was already alerted | delete `last-alert` to alert again |

## Timer

```sh
systemctl --user list-timers hermes-upgrade-check.timer
journalctl --user -u hermes-upgrade-check.service -n 20
```

Exit 10 and 11 count as success for the unit (`SuccessExitStatus=0 10 11`).
