# hermes-upgrade

[![tests](https://github.com/treebird331/hermes-upgrade/actions/workflows/test.yml/badge.svg)](https://github.com/treebird331/hermes-upgrade/actions/workflows/test.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A single-file tool that upgrades a [Hermes Agent](https://github.com/NousResearch/hermes-agent) git install
safely: it tests your local source patches on the new release first, snapshots what an upgrade can break,
and rolls back automatically if the gateway does not come back healthy.

Python 3.11+, standard library only. MIT licensed. Not affiliated with Nous Research.

**Status: 0.9.0.** The private original of this tool has done real upgrades on my own server (v0.23.1 to
v0.23.6, a rollback in 21 seconds, and a re-upgrade). This generalized version passes its full test suite,
and its `--check` and `--dry-run` ran against a live v0.23.6 install without changing its version,
configuration or state files. It has not run a real upgrade yet.
Version 1.0.0 follows its first real one.

## What it is and why

I wrote the first version after a plain `hermes update` on my server hit a conflict with my local source
patches. The update itself finished, but my custom chat commands were dead until I re-applied the patches by
hand, and nothing had checked my skills or offered a way back.

`hermes update` pulls the newest release and restarts. That is fine for a stock install. It goes wrong when
you have changed things around it:

| Situation | What a bare `hermes update` does |
|---|---|
| You patched Hermes' source (new command, provider fix) | the patch conflicts or is dropped; you find out after the gateway restarts, or never |
| A new release changes the Python dependencies or entry points | the gateway fails to start and there is no way back except by hand |
| The gateway starts but a chat platform never reconnects | the update "succeeded" |
| You keep your own skills next to the bundled ones | a skill sync can delete one |
| The update runs inside the gateway's own session | stopping the gateway kills the update half way |

`hermes-upgrade` wraps the update in a checked procedure: dry-run the patch on the new tag, snapshot,
stop, update, re-apply, verify, and undo everything on failure.

## Features

- **Check first.** `--check` fetches tags and applies your local patch to the newest release in a throwaway
  `git worktree`. Nothing live changes, except that it may write the ported patch `<live>.<tag>` into
  `patches.dir` when the old patch applies. `--dry-run` behaves the same.
- **Local patches built in.** Revert before the update, `git apply --3way` after, copy untracked files,
  import smoke test. Optional: no patches, no feature.
- **Snapshot and rollback.** Old commit, `config.yaml`, environment selection (`facts.json`), launchers and
  your patch are saved. Failure, `SIGTERM`/`SIGINT` or `--rollback` restores them.
- **Real health check.** The gateway counts as healthy only if its unit is active, `gateway_state.json`
  says `running`, `code_sha` matches the new commit, and every chat platform that was connected before is
  connected again.
- **Detached.** The work runs in its own transient `systemd --user` unit, so stopping the gateway cannot
  kill it. The command you type tails the log and returns the real exit code.
- **Preflight refusals.** Another run holding the lock, a running `hermes update`, tracked edits outside
  the patch set, low disk. All refuse before anything changes.
- **Skill safety.** Deleted user skills are restored; bundled ones are left alone (needs `skills/` in git).
- **Hooks.** `notify`, `post_update`, `post_success`, and a maintenance-flag file for external watchdogs.
- **Weekly check timer** that alerts once per new release.
- **Tested.** Unit tests plus integration tests on temporary git repos with mocked systemd and `hermes`.

## Requirements

- Linux with a systemd user session (`systemctl --user`, `systemd-run --user`)
- `git`
- Python 3.11 or newer
- A Hermes Agent install from git (default `~/.hermes/hermes-agent`), with its launcher at
  `<checkout>/.hermes/bin/hermes`. Developed and tested against Hermes v0.23.x.

## Install

```sh
git clone https://github.com/treebird331/hermes-upgrade.git
cd hermes-upgrade
./install.sh                 # tool -> ~/.local/bin, default config -> ~/.config/hermes-upgrade/config.toml
./install.sh --with-timer    # same, plus the weekly check timer
./install.sh --uninstall     # remove the tool and timer units (config is kept)
```

`install.sh` never overwrites an existing config. Make sure `~/.local/bin` is on your `PATH`.

## Quick start

```sh
hermes-upgrade --check       # current vs newest stable tag; do local patches apply?
hermes-upgrade --dry-run     # same, plus the steps an upgrade would take
hermes-upgrade               # upgrade (detaches into its own systemd unit and follows the log)
hermes-upgrade --status      # last state and result
hermes-upgrade --rollback    # return to the version before the last upgrade
```

Typical `--check` output (timestamps omitted):

```
current=v0.23.1 target=v0.23.6 status=available
patch=/home/you/.hermes/local-patches/local.patch (2 files)
patch applies cleanly; import smoke: ok
```

If the check finds your patch applies, run `hermes-upgrade`. If it reports a conflict, see
[docs/local-patches.md](docs/local-patches.md).

## What happens during an upgrade

1. Lock, then preflight (no `hermes update` running, tracked files only inside the patch set, enough disk).
2. Fetch tags; pick the newest `vX.Y.Z` tag; test the patch on it in a scratch worktree.
3. Snapshot `config.yaml`, `facts.json`, launchers and the live patch; record the old commit and which chat
   platforms are connected.
4. Stop the gateway (and raise `hooks.maintenance_flag`, if set).
5. Revert local patches to pure upstream.
6. Run `hermes update --yes --no-gateway-restart` through the checkout's launcher.
7. Re-apply the patch (using the ported `<live>.<tag>` file if one exists), copy `files/`, run the import smoke.
8. Check skills; run `hooks.post_update`.
9. Start the gateway and wait for it to be healthy.
10. Post-checks, then `hooks.post_success` and `hooks.notify`.

Any failure from step 4 on rolls back to the snapshot (`--force` ends in "degraded" instead). Every phase,
file and rollback rule is in [docs/how-it-works.md](docs/how-it-works.md).

## Exit codes

| Code | Meaning |
|---|---|
| 0 | done, or already up to date |
| 1 | failed and rolled back |
| 2 | updated but degraded (`--force` only) |
| 3 | refused (preflight or config error); nothing changed |
| 10 | `--check`: update available and local patches apply (or none configured) |
| 11 | `--check`: local patches conflict |

## Configuration

Optional. Every key has a default; the file lives at `~/.config/hermes-upgrade/config.toml` (or
`$HERMES_UPGRADE_CONFIG`, or `--config FILE`). Unknown keys exit 3. Sections: `paths`, `patches`,
`gateway`, `checks`, `hooks`. `HERMES_HOME` and `HERMES_AGENT_ROOT` override the two main paths.

Full table of keys, defaults and examples: [docs/configuration.md](docs/configuration.md). Commented
template: [config.example.toml](config.example.toml).

Multiple profiles: one config file per profile, with `gateway.unit = "hermes-gateway-<profile>.service"`
and `paths.hermes_home` set, selected through `HERMES_UPGRADE_CONFIG`.

## Local patches

If you change Hermes' own source, keep the change as `~/.hermes/local-patches/local.patch` (a plain
`git diff --binary HEAD`). The tool then reverts it before each update, re-applies it afterwards and tells you in
advance when a new release breaks it.

```sh
cd ~/.hermes/hermes-agent && git diff --binary HEAD > ~/.hermes/local-patches/local.patch
```

Layout, per-release ports and a step-by-step conflict port: [docs/local-patches.md](docs/local-patches.md).

## Scheduled checks

```sh
./install.sh --with-timer
systemctl --user list-timers hermes-upgrade-check.timer
```

The timer runs `hermes-upgrade --check --notify` weekly. `--notify` calls `hooks.notify` once per new
(release, result) pair, so you hear about a new release or a patch conflict once, not every week. Exit 10
and 11 count as success for the unit. Without `hooks.notify` the result is only in the log.

## Notification examples

`hooks.notify` receives the message on stdin and in `$HERMES_UPGRADE_MESSAGE`. A failing hook is logged and
never stops an upgrade.

**Telegram bot with curl.** Keep the token in a file only you can read:

```sh
install -m 600 /dev/null ~/.config/hermes-upgrade/telegram.env
cat >> ~/.config/hermes-upgrade/telegram.env <<'EOF'
TELEGRAM_BOT_TOKEN=123456:your-token
TELEGRAM_CHAT_ID=your-chat-id
EOF
```

```toml
[hooks]
notify = '. "$HOME/.config/hermes-upgrade/telegram.env" && curl -fsS -m 20 "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=${HERMES_UPGRADE_MESSAGE}" >/dev/null'
```

The token appears in the process list for the duration of the `curl` call; on a shared machine use
`curl --config` with a file instead.

**ntfy:**

```toml
[hooks]
notify = 'curl -fsS -m 20 -H "Title: hermes-upgrade" -d "$HERMES_UPGRADE_MESSAGE" https://ntfy.sh/your-private-topic'
```

## Troubleshooting

Refusals, patch conflicts, rollbacks, stuck lock or markers, detach failures:
[docs/troubleshooting.md](docs/troubleshooting.md). First look: `hermes-upgrade --status` and
`~/.hermes/logs/hermes-upgrade.log`.

## Limitations

- Detaching needs systemd (`systemd-run --user`). Without it use `--no-detach` from a terminal that is not
  inside the gateway's own session.
- Stable tags only: `vX.Y.Z` with major below 1000. Date tags, release candidates and canaries are ignored.
- `--to TAG` works with `--check` and `--dry-run` only. `hermes update` cannot target a tag, so a real
  upgrade always takes the newest stable release.
- Rollback restores `config.yaml` from the snapshot: edits made during the upgrade window are lost.
- Skills are not rolled back. Their git commit before the upgrade is recorded as `skills_head` in
  `upgrade-state.json`.
- The user-skill survival check needs `~/.hermes/skills` to be a git repository.
- Patch file names containing spaces are not supported.
- A patch may not touch a tracked symlink that points outside the checkout; such paths are refused.
- Health checks rely on the `gateway_state.json` format of Hermes v0.23.x. A missing `code_sha` field is
  tolerated. A missing `gateway_state.json` always fails the health check, and `gateway.health_url` does not
  replace it; only `--force` gets past it (the upgrade then ends "degraded").
- The pre-upgrade list of connected platforms is only used if the gateway was running and its state file was
  written since the unit started; otherwise no platform is required afterwards.
- Edits to patched files that are not in the live patch stop the upgrade (exit 3, `--force` does not
  override it), because the revert would destroy them. Regenerate the patch first.
- One gateway unit per run. Run it once per profile.

## Development

```sh
python3 -m py_compile hermes-upgrade
python3 -m unittest discover -s tests -v
shellcheck install.sh        # if installed; CI runs it
```

The tests never call real `systemctl` or `hermes` and never touch `~/.hermes`: they build temporary git
repositories (tags `v0.1.0`, `v0.2.0` and a date tag) and replace the systemd and launcher calls with fakes.
The tool is one file on purpose; sections are marked with one-line header comments.

## How this was built

I designed this tool and run it in production on my own server. The code was written with AI coding agents
(Claude Code) working from my specifications, then reviewed, including an independent code review, and
tested. This public version generalizes that private tool: everything specific to my server became
configuration or a hook.

Made by [treebird331](https://github.com/treebird331). To cite it, use GitHub's **Cite this repository** button ([CITATION.cff](CITATION.cff)).

## License

[MIT](LICENSE). Not affiliated with Nous Research; Hermes Agent is their project.
