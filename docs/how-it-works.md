# How it works

This page describes every phase of `hermes-upgrade`, the files it reads and writes, what a snapshot
contains, and what a rollback does and does not restore. All paths assume the defaults; see
[configuration.md](configuration.md) to change them. `<home>` means `paths.hermes_home` (default `~/.hermes`).

## Modes

| Command | What it does | Changes live files? |
|---|---|---|
| `hermes-upgrade --check` | fetch tags, compare, test local patches on the newest tag in a scratch worktree | no (may write a ported patch file) |
| `hermes-upgrade --dry-run` | `--check` plus a printout of the steps an upgrade would take | no (same) |
| `hermes-upgrade` | full upgrade, detached into its own systemd unit | yes |
| `hermes-upgrade --force` | full upgrade; local-patch and health failures end as "degraded" instead of a rollback | yes |
| `hermes-upgrade --rollback` | restore the snapshot of the last upgrade | yes |
| `hermes-upgrade --status` | print the last state and result | no |
| `hermes-upgrade --check --notify` | `--check`, and run `hooks.notify` once per new (release, result) | no |

`--to TAG` selects the target for `--check` and `--dry-run` only. `hermes update` cannot be told which
release to install, so a real upgrade always takes the newest stable tag.

## Choosing the target

Stable releases are tags that match `vMAJOR.MINOR.PATCH` with `MAJOR` below 1000. Date-style tags such as
`v2026.9.24`, release candidates (`v0.24.0-rc.1`) and canaries are ignored. The newest is the highest
semantic version, not the most recently created tag, so a re-tagged old release cannot win.

"Up to date" means the target commit equals `HEAD` or is an ancestor of `HEAD`.

If `hermes update` leaves `HEAD` somewhere other than the planned target, the tool logs a warning and
continues with the actual `HEAD`: port selection (`<live>.<actual version>`), the health `code_sha`
comparison, the notification, the result message and `new_version`/`new_sha` in the state file all use it.
`target` in the state file stays the planned tag.

## Flow

```
                          hermes-upgrade
                                |
              detach into transient systemd --user unit
              (caller only tails the log; --no-detach skips this)
                                |
        +-----------------------v------------------------+
        | PREFLIGHT  (nothing changed; failure = exit 3) |
        |  lock free?  no .hermes-update-in-progress?    |
        |  fetch tags, find newest stable tag            |
        |  local patch applies on that tag? (scratch     |
        |    worktree; writes <live>.<tag> if it does)   |
        |  tracked changes only inside the patch set?    |
        |  enough free disk?                             |
        +-----------------------+------------------------+
                                | up to date -> exit 0
                                v
        +------------------------------------------------+
        | SNAPSHOT  config.yaml, facts.json, launchers,  |
        |  live patch, old sha; markers + maintenance    |
        |  flag set                                      |
        +-----------------------+------------------------+
                                v
   stop gateway -> revert patches -> `hermes update --yes --no-gateway-restart`
        -> apply patch (+ copy files/) + import smoke -> skills check
        -> hooks.post_update -> start gateway -> wait for healthy
        -> post-checks (launcher, checks.smoke_command)
                                |
                 any failure after "stop gateway"
                       |                    |
                  no --force            --force
                       |                    |
                       v                    v
                  ROLLBACK             exit 2 (degraded)
                  exit 1                    |
                                            v
                              success: hooks.post_success,
                              hooks.notify, exit 0
```

## Phases

Each phase name is written to `<home>/upgrade-state.json` as `phase`, so `--status` shows where a run stopped.

| # | Phase (`phase`) | What happens | On failure |
|---|---|---|---|
| 1 | lock | `flock` on `<home>/.hermes-upgrade.lock`; refuses if another run holds it | exit 3 |
| 2 | preflight | refuses if the working diff of the patched files is not empty and differs from the live patch (`index` lines ignored; `--force` does not override), if a patch or `files/` path is absolute, contains `..` or resolves outside the checkout, if `<home>/.hermes-update-in-progress` exists (a `hermes update` is running), if the launcher `<checkout>/.hermes/bin/hermes` is missing, if tracked files outside the patch set are modified, or if free space under `<home>` is below `checks.min_free_gib` | exit 3, nothing changed |
| 3 | check | `git fetch --tags origin`, pick the target, test the patch in a scratch worktree (see below) | conflict without `--force`: exit 3, nothing changed |
| 4 | `snapshot` | copy the files listed under "Snapshot", record old sha, old version, connected platforms, skills commit; touch `<home>/.upgrade-in-progress`; create `hooks.maintenance_flag` if set and absent | exit 1 if the copy fails |
| 5 | `stop-gateway` | `systemctl --user stop <gateway.unit>`; the unit must then be inactive | rollback |
| 6 | `revert-patches` | back to pure upstream: see "Local patches" | rollback |
| 7 | `hermes-update` | run `<checkout>/.hermes/bin/hermes update --yes --no-gateway-restart`, output to the log, 30 min limit | rollback |
| 8 | `reapply-patches` | if `<live>.<new-version>` exists, it becomes the live patch (the old live patch is kept as `<live>.<old-version>`); `git apply --3way`; copy `files/`; import smoke | rollback, or degraded with `--force` (patches reverted, gateway runs pure upstream) |
| 9 | `skills` | see "Skills" | log only |
| 10 | `post-update-hook` | run `hooks.post_update` if set | rollback |
| 11 | `start-gateway` | start the unit if it is not active, then wait up to `gateway.health_timeout` for a healthy gateway (see "Health") | rollback, or degraded with `--force` |
| 12 | `post-checks` | launcher `exec` line must not point into `/tmp`; `checks.smoke_command` must exit 0 | rollback, or degraded with `--force` |
| 13 | `done` | remove markers and the maintenance flag; run `hooks.post_success`; run `hooks.notify`; write the result | n/a |

## Local patches

Full guide: [local-patches.md](local-patches.md). The tool does three things with them.

| Operation | Implementation |
|---|---|
| check | `git worktree add --detach <tmp> <tag>`; `git apply --3way <patch>`; copy `files/`; import smoke; on success write `<live>.<tag>` from `git diff HEAD` of the worktree if it does not exist; always `git worktree remove --force` and `git worktree prune`. Conflict lists the unmerged files and exits 11. |
| revert | for every path in the live patch's `diff --git` headers and every path under `patches.files`: `git checkout HEAD -- <path>` if the path exists in `HEAD`, delete it if not. `HEAD`, not the index, because `--3way` stages its result. |
| apply | `git apply --3way <live>`, copy `files/` into the checkout, then `git reset -q` so `git status` shows plain modifications |

If `patches.dir` or the live patch does not exist, all of this is skipped and the tool is a safe wrapper
around `hermes update`.

The tool never runs `git stash` in the checkout: stash refs are shared with worktrees.

## Import smoke

After the patch is applied (and in the scratch worktree during `--check`), the install's Python imports
every module in `checks.smoke_imports` with the checkout as the working directory.

| Result | Meaning | Effect |
|---|---|---|
| ok | imports worked | continue |
| inconclusive | a third-party module is missing (old environment, new dependencies) | logged, continue |
| fail | any other error, including a missing first-party module | patch counts as conflicting |
| skipped | no environment Python found, or `smoke_imports` is empty | continue |

The Python is taken from `<home>/installs/*/facts.json` (`packages.venv.environment`); with several installs
the one whose `inputs/.project-root` names the checkout wins. Fallback: `<checkout>/venv/bin/python`.

## Skills

If `<home>/skills` is a git repository, the tool records its `HEAD` and the lines of `git status --porcelain`
before the upgrade. After the update it counts changed and new skill files that were not already dirty. A
deleted file counts as a lost user skill unless one of its directories is named in
`skills/.bundled_manifest` (lines of `name:hash`); lost user skills are restored with `git checkout --`.
If `skills` is not a git repository the check is skipped and logged.

## Health

The gateway is healthy when all of these hold, polled every 3 s until `gateway.health_timeout`:

| Condition | Source |
|---|---|
| the systemd unit is active | `systemctl --user is-active <gateway.unit>` |
| `gateway_state == "running"` | `<home>/gateway_state.json` |
| `code_sha` matches the new `HEAD` (prefix match) | same file; skipped if the field is absent |
| every platform that was `connected` before the upgrade is `connected` again | `platforms.<name>.state` in the same file |
| the file is newer than the restart | file mtime |
| `gateway.health_url` returns 200 | only if set |

A platform that was not connected before the upgrade is not required afterwards. The "before" list counts
only if the unit was active, `gateway_state` was `running` and `updated_at` was not older than the unit's
`ActiveEnterTimestamp`; otherwise it is empty (logged), so a stale file cannot demand platforms.
A missing `gateway_state.json` is always a health failure; `gateway.health_url` only adds a condition.

## State and result files

| File | Written | Content |
|---|---|---|
| `<home>/upgrade-state.json` | every phase | `started`, `old_sha`, `old_version`, `target`, `snapshot_dir`, `install_key`, `skills_head`, `skills_dirty_before`, `connected_platforms`, `new_version`, `new_sha` (the actual HEAD after the update), `phase`, `result`, `exit_code`, `log`. Keeps the last real upgrade (an "up to date" run does not overwrite it) because `--rollback` reads it. |
| `<home>/upgrade-result.json` | once per run, including refusals | `launch` (unique run id passed to the unit), `exit_code`, `result`, `message`. The foreground process waits for a result carrying its own run id, so a stale or concurrent result is never mistaken for its own. |
| `<home>/logs/hermes-upgrade.log` | continuously | timestamped log plus the output of `hermes update` and hooks |
| `<home>/.hermes-upgrade.lock` | during a run | `flock` target |
| `<home>/.upgrade-in-progress` | during a run | marker for other tooling; removed at the end and by the unit's cleanup |
| `<home>/.hermes-upgrade.maintenance-ours` | only if we created `hooks.maintenance_flag` | the flag is removed only when this file exists |
| `~/.local/state/hermes-upgrade/last-alert` | `--check --notify` | `<tag> <exit code>` of the last alert |

## Snapshot

Directory `<home>/backups/upgrade-<UTC timestamp>/`, mode 0700:

| Item | Source |
|---|---|
| `config.yaml` | `<home>/config.yaml` (if present) |
| `facts.json` | `<home>/installs/<key>/facts.json` (if present); selects the Python environment |
| `bin/*` | every file in `<checkout>/.hermes/bin/` (the launchers) |
| `local.patch` | the live patch (if patches are enabled) |
| `local-edits.diff` | `git diff --binary HEAD` of the patched files before the revert (if non-empty) |
| `local-files/<path>` | copies of the `patches.files` paths as they were in the checkout |

The old commit is stored in the state file, not the snapshot directory. Snapshots are never deleted by the tool.

## Rollback

Triggered by a failure after the gateway stopped, by `SIGTERM`/`SIGINT` during a run, or by
`hermes-upgrade --rollback`. Steps, each tried even if the previous one failed:

1. stop the gateway (twice if needed)
2. revert local patches (files named by the live patch and by the snapshot's patch)
3. `git checkout -f --detach <old sha>` (Hermes checkouts sit on a detached release tag, so no branch is restored)
4. restore `facts.json`, the launchers, `config.yaml` and the live patch from the snapshot
5. re-apply the patch (reverted again if it does not apply)
6. start the gateway and wait for health against the old commit
7. run `hooks.notify`

Rules:

| Rule | Detail |
|---|---|
| `config.yaml` is restored from the snapshot | edits made during the upgrade window are lost |
| skills are not rolled back | they are your files; `skills_head` in the state file is the commit to return to by hand |
| a second signal during a rollback is ignored | a rollback must finish |
| `--rollback` returns 0 if the whole rollback worked | exit 1 if any step failed |
| `--rollback` uses the last recorded upgrade | running it twice restores the same snapshot twice |

## Detaching

Hermes can run shell commands from inside the gateway's cgroup. An upgrade stops the gateway, which would
kill the upgrade. So the real run is started with `systemd-run --user` as a transient unit
(`hermes-upgrade-<launch id>`), and the command you typed only tails the log until the unit ends. Unit
properties:

| Property | Why |
|---|---|
| `TimeoutStartSec=infinity` | an upgrade can take a long time |
| `TimeoutStopSec=900` | a rollback triggered by `SIGTERM` needs time to finish |
| `ExecStopPost=<tool> --cleanup` | runs even after `SIGKILL`: removes the in-progress marker, removes the maintenance flag if we created it, and sends a notification if the unit ended without a result |
| `--setenv=PATH` | copied from the gateway unit, because Node builds inside `hermes update` need the same `PATH` |
| `--setenv=HERMES_HOME`, `HERMES_AGENT_ROOT` | always from the resolved config, never from the gateway unit |
| `--setenv=HERMES_UPGRADE_CONFIG`, and `--config <path>` in `ExecStopPost` | the absolute path of the config in use, so the unit and its cleanup read the same file |

If the gateway unit's `Environment=` sets a different `HERMES_HOME` than the config, the tool refuses
(exit 3): that is the config of another profile. `%` and `$` in the `ExecStopPost` line are escaped for
systemd. The foreground keeps tailing while the unit is `activating`, `active`, `deactivating` or `reloading`. `--no-detach` runs everything in the foreground; do not use it from inside the gateway's own
session.
