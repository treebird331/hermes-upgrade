# Configuration

The config file is optional. Every key has a default, so `hermes-upgrade` works with no file.

## Where it is read

| Order | Source |
|---|---|
| 1 | `--config FILE` |
| 2 | `$HERMES_UPGRADE_CONFIG` (error exit 3 if the file does not exist) |
| 3 | `~/.config/hermes-upgrade/config.toml` (silently skipped if missing) |

Format is TOML. `~` at the start of a path expands to your home directory. An unknown section, an unknown
key or a value of the wrong type stops the tool with exit 3 and names the key, for example
`unknown config key 'gateway.unitt'`.

`install.sh` copies [config.example.toml](../config.example.toml) to the default location with every key
commented out.

## Environment

| Variable | Effect |
|---|---|
| `HERMES_HOME` | overrides `paths.hermes_home` (Hermes itself honors it) |
| `HERMES_AGENT_ROOT` | overrides `paths.checkout` |
| `HERMES_UPGRADE_CONFIG` | config file path |
| `XDG_STATE_HOME` | location of the `last-alert` file (default `~/.local/state`) |

## Keys

### `[paths]`

| Key | Default | Meaning | Example |
|---|---|---|---|
| `hermes_home` | `~/.hermes` | Hermes home. State, lock, snapshots, skills and `gateway_state.json` live here. | `"~/.hermes-work"` |
| `checkout` | `<hermes_home>/hermes-agent` | the Hermes git checkout | `"~/src/hermes-agent"` |
| `log` | `<hermes_home>/logs/hermes-upgrade.log` | log file, appended | `"~/logs/hermes-upgrade.log"` |

### `[patches]`

| Key | Default | Meaning | Example |
|---|---|---|---|
| `dir` | `<hermes_home>/local-patches` | directory of local patches. The feature is off if the directory or the live patch is absent. | `"~/hermes-patches"` |
| `live` | `local.patch` | file name of the patch for the installed version; ports are `<live>.<tag>`. Plain name, no `/`. | `"mine.patch"` |
| `files` | `<patches.dir>/files` | untracked files copied into the checkout at the same relative paths (optional) | `"~/hermes-patches/extra"` |

### `[gateway]`

| Key | Default | Meaning | Example |
|---|---|---|---|
| `unit` | `hermes-gateway.service` | systemd `--user` unit that runs the gateway. Profiles use `hermes-gateway-<profile>.service`. | `"hermes-gateway-work.service"` |
| `health_url` | `""` (off) | extra HTTP URL that must return 200 for the gateway to count as healthy | `"http://127.0.0.1:8642/health"` |
| `start_timeout` | `240` | seconds allowed for `systemctl --user start` | `300` |
| `health_timeout` | `180` | seconds to wait for a healthy gateway after the start | `300` |

### `[checks]`

| Key | Default | Meaning | Example |
|---|---|---|---|
| `min_free_gib` | `5` | free space required under `hermes_home` before an upgrade | `10` |
| `smoke_imports` | `["gateway.run", "hermes_cli.main"]` | modules imported by the install's Python after the patch applies (and in the check worktree). `[]` turns the import smoke off. | `["gateway.run", "my_ext"]` |
| `smoke_command` | `""` (off) | shell command run in the checkout after the gateway is healthy (sees `HERMES_HOME`, `HERMES_AGENT_ROOT`); non-zero = failure | `"$HERMES_AGENT_ROOT/.hermes/bin/hermes --version"` |

### `[hooks]`

All hooks run with `sh -c` and see `HERMES_HOME` and `HERMES_AGENT_ROOT`. Output goes to the log.

| Key | Default | When | Failure | Extra environment |
|---|---|---|---|---|
| `notify` | `""` | upgrade finished, rolled back or degraded; `--check --notify` found news; the unit died without a result | logged, never fatal | `HERMES_UPGRADE_MESSAGE` (also on stdin) |
| `post_update` | `""` | after patches and the skills check, before the gateway starts | rollback | `HERMES_UPGRADE_FROM`, `HERMES_UPGRADE_TO` |
| `post_success` | `""` | after a fully successful upgrade (not after degraded) | logged, not fatal | `HERMES_UPGRADE_FROM`, `HERMES_UPGRADE_TO` |
| `maintenance_flag` | `""` | a file path; created for the duration of the run so an external watchdog stands down, removed at the end only if the tool created it | n/a | n/a |

Examples:

```toml
[hooks]
# send the message to a Telegram chat (see README for the env file)
notify = '. "$HOME/.config/hermes-upgrade/telegram.env" && curl -fsS -m 20 "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=${HERMES_UPGRADE_MESSAGE}" >/dev/null'
# re-apply your own config tooling before the gateway starts
post_update = "my-config-tool apply"
# commit the patch directory after a good upgrade
post_success = 'git -C "$HOME/.hermes/local-patches" add -A && git -C "$HOME/.hermes/local-patches" commit -qm "patches for $HERMES_UPGRADE_TO"'
maintenance_flag = "~/.hermes/.gateway-maintenance"
```

Use TOML single-quoted (literal) strings for commands with quotes or backslashes.

## Derived paths

Not configurable; all inside `hermes_home` so one `HERMES_HOME` is one isolated install:

| Path | Purpose |
|---|---|
| `upgrade-state.json`, `upgrade-result.json` | state and per-run result |
| `.hermes-upgrade.lock` | `flock` target |
| `.upgrade-in-progress` | run marker |
| `.hermes-update-in-progress` | written by Hermes during `hermes update`; the tool refuses to start while it exists |
| `.hermes-upgrade.maintenance-ours` | marks a maintenance flag the tool created |
| `backups/upgrade-<UTC>/` | snapshots |
| `installs/*/facts.json` | environment selection |
| `skills/`, `skills/.bundled_manifest` | skill survival check |
| `gateway_state.json` | health |
