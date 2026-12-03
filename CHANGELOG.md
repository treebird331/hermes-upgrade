# Changelog

## 0.9.0 - 2026-12-03

First public release, generalized from a private tool that ran Hermes Agent upgrades in production
(v0.23.1 to v0.23.6, rollback in 21 s, re-upgrade).

- Config file (`config.toml`) with a default for every key; unknown keys exit 3.
- Local patches handled inside the tool: revert, `git apply --3way`, per-release ports, untracked `files/`.
- Gateway health read from `gateway_state.json` (state, `code_sha`, platforms that were connected).
- Hooks: `notify`, `post_update`, `post_success`, `maintenance_flag`.
- New flags: `--status`, `--version`, `--notify`, `--no-detach`, `--config`.
- Weekly check timer and `install.sh`.
- Test suite (unittest, temp git repos, mocked systemd and `hermes`).
