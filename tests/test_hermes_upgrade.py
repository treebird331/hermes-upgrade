#!/usr/bin/env python3
"""hermes-upgrade tests. No network, no real systemctl/hermes, no ~/.hermes: everything runs in
temporary directories and temporary git repos."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import re
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "hermes-upgrade"


def load():
    loader = importlib.machinery.SourceFileLoader("hermes_upgrade", str(SCRIPT))
    spec = importlib.util.spec_from_loader("hermes_upgrade", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hermes_upgrade"] = mod  # dataclasses looks the module up by name
    loader.exec_module(mod)
    return mod


hu = load()

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
}


def sh(cwd, *cmd):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert p.returncode == 0, f"{cmd}: {p.stderr}"
    return p.stdout


BASE = "".join(f"line {i}\n" for i in range(1, 41))


def make_upstream(root: Path, conflict: bool) -> Path:
    """Upstream repo: v0.1.0, v0.2.0 and a date tag v2026.1.1 (must never be chosen)."""
    up = root / "upstream"
    up.mkdir()
    sh(up, "git", "init", "-q", "-b", "main")
    (up / "app.py").write_text(BASE)
    (up / "README.md").write_text("readme\n")
    sh(up, "git", "add", "-A")
    sh(up, "git", "commit", "-q", "-m", "one")
    sh(up, "git", "tag", "v0.1.0")
    lines = BASE.splitlines(keepends=True)
    if conflict:
        lines[4] = "line 5 changed upstream\n"   # same line the local patch edits
    else:
        lines[35] = "line 36 changed upstream\n"  # far away: 3-way merges cleanly
    (up / "app.py").write_text("".join(lines))
    sh(up, "git", "commit", "-q", "-am", "two")
    sh(up, "git", "tag", "v0.2.0")
    sh(up, "git", "tag", "v2026.1.1")
    return up


def make_checkout(root: Path, up: Path) -> Path:
    co = root / "home" / "hermes-agent"
    co.parent.mkdir(parents=True)
    sh(root, "git", "clone", "-q", str(up), str(co))
    sh(co, "git", "checkout", "-q", "--detach", "v0.1.0")
    return co


def make_patch(co: Path, patches: Path) -> None:
    """Local patch: edits line 5 and adds a header line near the top of app.py."""
    text = (co / "app.py").read_text().replace("line 5\n", "line 5 LOCAL\n")
    (co / "app.py").write_text(text)
    patches.mkdir(parents=True)
    (patches / "local.patch").write_text(sh(co, "git", "diff", "HEAD"))
    sh(co, "git", "checkout", "HEAD", "--", "app.py")


class Env(unittest.TestCase):
    """Temp HERMES_HOME + git repos; GIT_* identity; systemctl never reached."""

    conflict = False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.up = make_upstream(self.root, self.conflict)
        self.co = make_checkout(self.root, self.up)
        self.hh = self.root / "home"
        make_patch(self.co, self.hh / "local-patches")
        self.cfg = hu.load_config(
            env={"HERMES_HOME": str(self.hh), "HERMES_AGENT_ROOT": str(self.co)}, home=self.root)
        p = mock.patch.dict(os.environ, GIT_ENV)
        p.start()
        self.addCleanup(p.stop)
        hu.init_logging(self.root / "test.log")
        self.addCleanup(hu.init_logging, None)
        s = mock.patch.object(hu, "sysctl", side_effect=AssertionError("systemctl must not run"))
        s.start()
        self.addCleanup(s.stop)
        q = mock.patch("builtins.print")
        q.start()
        self.addCleanup(q.stop)


# ------------------------------------------------------------------ pure helpers

class TagSelection(unittest.TestCase):
    def test_max_semver_not_listing_order(self):
        out = "v0.23.1\nv0.23.6\nv0.9.12\nv0.23.6-rc.1\nv2026.9.24\n"
        self.assertEqual(hu.newest_stable_tag(out), "v0.23.6")

    def test_semver_not_lexical(self):
        self.assertEqual(hu.newest_stable_tag("v0.9.0\nv0.10.0\nv0.2.30\n"), "v0.10.0")

    def test_date_tags_excluded(self):
        self.assertEqual(hu.newest_stable_tag("v2026.9.24\nv2026.10.1\nv0.23.1\n"), "v0.23.1")

    def test_major_999_is_still_a_release(self):
        self.assertEqual(hu.newest_stable_tag("v999.0.0\nv1000.0.0\n"), "v999.0.0")

    def test_skips_rc_canary_and_nonmatching(self):
        out = "v0.24.0-rc.2\ncanary.20261201\nv0.24.0-canary.1\nnightly\nv0.23.6\n"
        self.assertEqual(hu.newest_stable_tag(out), "v0.23.6")

    def test_whitespace_and_blank_lines(self):
        self.assertEqual(hu.newest_stable_tag("\n  v0.1.0  \n\nv0.1.1\n"), "v0.1.1")

    def test_none(self):
        self.assertIsNone(hu.newest_stable_tag("rc.1\ncanary.2\nv2026.9.24\n"))
        self.assertIsNone(hu.newest_stable_tag(""))


class PatchParsing(unittest.TestCase):
    def test_file_list_from_diff_headers(self):
        patch = ("diff --git a/gateway/run.py b/gateway/run.py\nindex 1..2 100644\n--- a/x\n"
                 "diff --git a/locales/en.yaml b/locales/en.yaml\n+++ b/x\n"
                 "diff --git a/gateway/run.py b/gateway/run.py\n")
        self.assertEqual(hu.patch_files(patch), ["gateway/run.py", "locales/en.yaml"])

    def test_no_headers(self):
        self.assertEqual(hu.patch_files("just text\n"), [])
        self.assertEqual(hu.patch_files(""), [])

    def test_header_must_start_the_line(self):
        self.assertEqual(hu.patch_files("+ diff --git a/x b/x\n"), [])


class ExitCodes(unittest.TestCase):
    def test_mapping(self):
        want = {"ok": 0, "uptodate": 0, "rolled_back": 1, "degraded": 2, "refused": 3,
                "available": 10, "conflict": 11}
        for k, v in want.items():
            self.assertEqual(hu.exit_code_for(k), v)
        self.assertEqual(hu.EXIT, want)

    def test_unknown_result_raises(self):
        with self.assertRaises(KeyError):
            hu.exit_code_for("bogus")


class Preflight(unittest.TestCase):
    PATCH = {"gateway/run.py", "locales/en.yaml"}

    def test_subset_ok(self):
        self.assertEqual(hu.tracked_changes_ok(["gateway/run.py"], self.PATCH), [])
        self.assertEqual(hu.tracked_changes_ok([], self.PATCH), [])

    def test_extra_change_is_reported(self):
        self.assertEqual(hu.tracked_changes_ok(["gateway/run.py", "cli.py"], self.PATCH), ["cli.py"])

    def test_porcelain_paths(self):
        por = "M  gateway/run.py\n M locales/en.yaml\nR  a.py -> b.py\n"
        self.assertEqual(hu.porcelain_paths(por), ["gateway/run.py", "locales/en.yaml", "b.py"])

    def test_porcelain_quoted_and_short_lines(self):
        self.assertEqual(hu.porcelain_paths(' M "a b.py"\n\nM\n'), ["a b.py"])


class SkillsRestore(unittest.TestCase):
    def test_bundled_deletions_kept_user_deletions_restored(self):
        manifest = {"obsidian", "arxiv"}
        deleted = ["note-taking/obsidian/SKILL.md", "research/arxiv/x.md",
                   "devops/my-skill/SKILL.md", "top-level.md"]
        self.assertEqual(hu.deleted_user_skill_paths(deleted, manifest),
                         ["devops/my-skill/SKILL.md", "top-level.md"])


class SmokeVerdict(unittest.TestCase):
    def test_third_party_module_is_inconclusive(self):
        with tempfile.TemporaryDirectory() as d:
            err = "ModuleNotFoundError: No module named 'newdep.sub'"
            self.assertEqual(hu.smoke_verdict(1, err, Path(d)), "inconclusive")

    def test_first_party_module_is_failure(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "gateway").mkdir()
            err = "ModuleNotFoundError: No module named 'gateway.extra'"
            self.assertEqual(hu.smoke_verdict(1, err, Path(d)), "fail")

    def test_ok_and_other_errors(self):
        self.assertEqual(hu.smoke_verdict(0, "", Path(".")), "ok")
        self.assertEqual(hu.smoke_verdict(1, "AssertionError", Path(".")), "fail")


class StateRoundTrip(unittest.TestCase):
    def test_merge_and_read(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "upgrade-state.json"
            self.assertEqual(hu.read_state(p), {})
            hu.write_state({"old_sha": "abc", "phase": "snapshot"}, p)
            st = hu.write_state({"phase": "done", "exit_code": 0}, p)
            self.assertEqual(st, {"old_sha": "abc", "phase": "done", "exit_code": 0})
            self.assertEqual(hu.read_state(p), st)

    def test_corrupt_state_reads_empty(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text("{not json")
            self.assertEqual(hu.read_state(p), {})


# ------------------------------------------------------------------------ config

class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)

    def write(self, text: str) -> Path:
        p = self.home / "c.toml"
        p.write_text(text)
        return p

    def test_defaults(self):
        c = hu.load_config(env={}, home=self.home)
        self.assertEqual(c.hermes_home, self.home / ".hermes")
        self.assertEqual(c.checkout, self.home / ".hermes" / "hermes-agent")
        self.assertEqual(c.log, self.home / ".hermes" / "logs" / "hermes-upgrade.log")
        self.assertEqual(c.patches_dir, self.home / ".hermes" / "local-patches")
        self.assertEqual(c.patches_files, self.home / ".hermes" / "local-patches" / "files")
        self.assertEqual(c.patches_live, "local.patch")
        self.assertEqual(c.gateway_unit, "hermes-gateway.service")
        self.assertEqual((c.start_timeout, c.health_timeout, c.min_free_gib), (240, 180, 5))
        self.assertEqual(c.smoke_imports, ["gateway.run", "hermes_cli.main"])
        self.assertEqual((c.hook_notify, c.hook_post_update, c.hook_post_success), ("", "", ""))
        self.assertIsNone(c.maintenance_flag)
        self.assertFalse(c.patches_enabled)
        self.assertEqual(c.alert_file, self.home / ".local/state/hermes-upgrade/last-alert")

    def test_env_overrides_paths(self):
        p = self.write('[paths]\nhermes_home = "/cfg/home"\ncheckout = "/cfg/co"\n')
        c = hu.load_config(env={"HERMES_HOME": "/env/home", "HERMES_AGENT_ROOT": "/env/co"},
                           home=self.home, path=p)
        self.assertEqual(c.hermes_home, Path("/env/home"))
        self.assertEqual(c.checkout, Path("/env/co"))
        self.assertEqual(c.log, Path("/env/home/logs/hermes-upgrade.log"))

    def test_tilde_expansion(self):
        p = self.write('[paths]\nhermes_home = "~/h"\nlog = "~/x.log"\n'
                       '[hooks]\nmaintenance_flag = "~/flag"\n')
        c = hu.load_config(env={}, home=self.home, path=p)
        self.assertEqual(c.hermes_home, self.home / "h")
        self.assertEqual(c.log, self.home / "x.log")
        self.assertEqual(c.maintenance_flag, self.home / "flag")
        self.assertEqual(c.checkout, self.home / "h" / "hermes-agent")

    def test_dependent_defaults_follow_set_values(self):
        p = self.write('[patches]\ndir = "~/pp"\n')
        c = hu.load_config(env={}, home=self.home, path=p)
        self.assertEqual(c.patches_files, self.home / "pp" / "files")

    def test_unknown_key_names_the_key(self):
        p = self.write('[gateway]\nunitt = "x"\n')
        with self.assertRaises(hu.ConfigError) as cm:
            hu.load_config(env={}, home=self.home, path=p)
        self.assertIn("gateway.unitt", str(cm.exception))

    def test_unknown_section(self):
        with self.assertRaises(hu.ConfigError) as cm:
            hu.load_config(env={}, home=self.home, path=self.write("[nope]\na = 1\n"))
        self.assertIn("nope", str(cm.exception))

    def test_wrong_type(self):
        with self.assertRaises(hu.ConfigError) as cm:
            hu.load_config(env={}, home=self.home, path=self.write('[gateway]\nstart_timeout = "x"\n'))
        self.assertIn("gateway.start_timeout", str(cm.exception))

    def test_bad_toml_and_missing_explicit_file(self):
        with self.assertRaises(hu.ConfigError):
            hu.load_config(env={}, home=self.home, path=self.write("[[["))
        with self.assertRaises(hu.ConfigError):
            hu.load_config(env={"HERMES_UPGRADE_CONFIG": str(self.home / "absent.toml")}, home=self.home)

    def test_config_path_from_env_and_default(self):
        self.write('[gateway]\nunit = "hermes-gateway-work.service"\n')
        c = hu.load_config(env={"HERMES_UPGRADE_CONFIG": str(self.home / "c.toml")}, home=self.home)
        self.assertEqual(c.gateway_unit, "hermes-gateway-work.service")
        d = self.home / ".config" / "hermes-upgrade"
        d.mkdir(parents=True)
        (d / "config.toml").write_text('[checks]\nmin_free_gib = 1.5\n')
        self.assertEqual(hu.load_config(env={}, home=self.home).min_free_gib, 1.5)

    def test_invalid_smoke_import_and_live_name(self):
        with self.assertRaises(hu.ConfigError):
            hu.load_config(env={}, home=self.home,
                           path=self.write('[checks]\nsmoke_imports = ["os; rm -rf /"]\n'))
        with self.assertRaises(hu.ConfigError):
            hu.load_config(env={}, home=self.home, path=self.write('[patches]\nlive = "a/b.patch"\n'))

    def test_example_config_loads_and_matches_defaults(self):
        example = hu.load_config(env={}, home=self.home, path=ROOT / "config.example.toml")
        default = hu.load_config(env={}, home=self.home)
        self.assertEqual(dataclasses.replace(example, config_path=None), default)


# ------------------------------------------------------------------------ health

class Health(unittest.TestCase):
    def gs(self, **kw):
        base = {"gateway_state": "running", "code_sha": "abc1234",
                "platforms": {"telegram": {"state": "connected"}, "discord": {"state": "connected"}}}
        base.update(kw)
        return base

    def test_healthy(self):
        self.assertEqual(hu.evaluate_health(self.gs(), "abc1234def", {"telegram", "discord"}), [])

    def test_stopped(self):
        out = hu.evaluate_health(self.gs(gateway_state="stopped"), "abc1234", set())
        self.assertEqual(len(out), 1)
        self.assertIn("stopped", out[0])

    def test_platform_dropped(self):
        gs = self.gs(platforms={"telegram": {"state": "connected"}, "discord": {"state": "retrying"}})
        out = hu.evaluate_health(gs, "abc1234", {"telegram", "discord"})
        self.assertEqual(len(out), 1)
        self.assertIn("discord", out[0])

    def test_platform_missing_entirely(self):
        out = hu.evaluate_health({"gateway_state": "running"}, None, {"telegram"})
        self.assertIn("telegram", out[0])

    def test_platform_not_connected_before_is_not_required(self):
        gs = self.gs(platforms={"telegram": {"state": "connected"}, "discord": {"state": "retrying"}})
        self.assertEqual(hu.evaluate_health(gs, None, {"telegram"}), [])

    def test_old_code_sha(self):
        out = hu.evaluate_health(self.gs(code_sha="0000000"), "abc1234def", set())
        self.assertEqual(len(out), 1)
        self.assertIn("expected", out[0])

    def test_missing_code_sha_is_not_a_failure(self):
        gs = self.gs()
        del gs["code_sha"]
        self.assertEqual(hu.evaluate_health(gs, "abc1234def", set()), [])

    def test_missing_fields_and_file(self):
        self.assertTrue(hu.evaluate_health({}, None, set()))
        self.assertTrue(hu.evaluate_health(None, None, set()))
        self.assertTrue(hu.evaluate_health({"platforms": {}}, None, set()))

    def test_string_platform_states(self):
        self.assertEqual(hu.connected_platforms({"platforms": {"a": "connected", "b": "down"}}), {"a"})


class WaitHealth(Env):
    def write_gs(self, doc):
        (self.hh / "gateway_state.json").write_text(json.dumps(doc))

    def active(self, value="active"):
        return mock.patch.object(hu, "sysctl", return_value=mock.Mock(stdout=value + "\n", returncode=0))

    def test_healthy(self):
        self.write_gs({"gateway_state": "running", "platforms": {"t": {"state": "connected"}}})
        with self.active():
            ok, problems = hu.wait_health(self.cfg, None, {"t"}, timeout=0)
        self.assertTrue(ok, problems)

    def test_unit_inactive(self):
        self.write_gs({"gateway_state": "running"})
        with self.active("inactive"):
            ok, problems = hu.wait_health(self.cfg, None, set(), timeout=0)
        self.assertFalse(ok)
        self.assertIn("not active", problems[0])

    def test_stale_file_rejected_by_since(self):
        self.write_gs({"gateway_state": "running"})
        with self.active():
            ok, problems = hu.wait_health(self.cfg, None, set(), timeout=0, since=time.time() + 100)
        self.assertFalse(ok)
        self.assertIn("predates", problems[-1])

    def test_polls_until_healthy(self):
        self.write_gs({"gateway_state": "starting"})
        calls = []

        def fake_sleep(_):
            calls.append(1)
            self.write_gs({"gateway_state": "running"})
        with self.active(), mock.patch.object(hu.time, "sleep", fake_sleep):
            ok, _ = hu.wait_health(self.cfg, None, set(), timeout=30, interval=0)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 1)


# ------------------------------------------------------------------ local patches

class PatchRoundTrip(Env):
    def add_files(self):
        f = self.hh / "local-patches" / "files" / "extra" / "mod.py"
        f.parent.mkdir(parents=True)
        f.write_text("print('carry')\n")

    def porcelain(self):
        return sh(self.co, "git", "status", "--porcelain")

    def test_apply_revert_roundtrip_with_files(self):
        self.add_files()
        sh(self.co, "git", "checkout", "-q", "--detach", "v0.2.0")
        ok, unmerged, _ = hu.apply_patch(self.cfg, self.cfg.live_patch)
        self.assertTrue(ok, unmerged)
        self.assertIn("line 5 LOCAL", (self.co / "app.py").read_text())
        self.assertTrue((self.co / "extra" / "mod.py").exists())
        self.assertNotEqual(self.porcelain(), "")
        self.assertTrue(hu.revert_patches(self.cfg))
        self.assertEqual(self.porcelain(), "")
        self.assertFalse((self.co / "extra").exists())

    def test_revert_never_deletes_a_tracked_file(self):
        """patches.files colliding with a tracked path must restore it, not remove it."""
        f = self.hh / "local-patches" / "files" / "README.md"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("replaced\n")
        hu.copy_files(self.cfg, self.co)
        self.assertEqual((self.co / "README.md").read_text(), "replaced\n")
        self.assertTrue(hu.revert_patches(self.cfg))
        self.assertEqual((self.co / "README.md").read_text(), "readme\n")
        self.assertEqual(self.porcelain(), "")

    def test_conflict_apply_then_revert_is_clean(self):
        sh(self.co, "git", "checkout", "-q", "--detach", "v0.2.0")
        # make the conflict real on this repo too
        (self.co / "app.py").write_text(BASE)
        sh(self.co, "git", "checkout", "HEAD", "--", "app.py")
        lines = (self.co / "app.py").read_text().splitlines(keepends=True)
        lines[4] = "line 5 changed elsewhere\n"
        (self.co / "app.py").write_text("".join(lines))
        sh(self.co, "git", "commit", "-q", "-am", "diverge")
        ok, unmerged, _ = hu.apply_patch(self.cfg, self.cfg.live_patch)
        self.assertFalse(ok)
        self.assertEqual(unmerged, ["app.py"])
        self.assertTrue(hu.revert_patches(self.cfg))
        self.assertEqual(self.porcelain(), "")

    def test_files_listing(self):
        self.assertEqual(hu.patch_files_rel(self.cfg), [])
        self.add_files()
        self.assertEqual(hu.patch_files_rel(self.cfg), ["extra/mod.py"])

    def test_feature_off_without_live_patch(self):
        self.assertTrue(self.cfg.patches_enabled)
        self.cfg.live_patch.unlink()
        self.assertFalse(self.cfg.patches_enabled)


class CheckClean(Env):
    def test_update_available_and_ported_patch_written(self):
        r = hu.check(self.cfg, None)
        self.assertEqual((r["status"], r["current"], r["target"]), ("available", "v0.1.0", "v0.2.0"))
        ported = self.hh / "local-patches" / "local.patch.v0.2.0"
        self.assertTrue(ported.exists())
        self.assertIn("line 5 LOCAL", ported.read_text())
        self.assertEqual(hu.report_check(self.cfg, r), 10)

    def test_check_leaves_checkout_and_worktrees_clean(self):
        hu.check(self.cfg, None)
        self.assertEqual(sh(self.co, "git", "status", "--porcelain"), "")
        self.assertEqual(sh(self.co, "git", "worktree", "list").strip().count("\n"), 0)
        self.assertEqual(sh(self.co, "git", "rev-parse", "HEAD").strip(),
                         sh(self.co, "git", "rev-parse", "v0.1.0^{commit}").strip())

    def test_ported_patch_is_reused_not_rewritten(self):
        hu.check(self.cfg, None)
        ported = self.hh / "local-patches" / "local.patch.v0.2.0"
        ported.write_text(ported.read_text())
        before = ported.stat().st_mtime_ns
        r = hu.check(self.cfg, None)
        self.assertEqual(r["patch"], str(ported))
        self.assertEqual(ported.stat().st_mtime_ns, before)

    def test_up_to_date(self):
        sh(self.co, "git", "checkout", "-q", "--detach", "v0.2.0")
        r = hu.check(self.cfg, None)
        self.assertEqual(r["status"], "uptodate")
        self.assertEqual(hu.report_check(self.cfg, r), 0)

    def test_to_unknown_tag_is_refused(self):
        with self.assertRaises(hu.Refuse):
            hu.check(self.cfg, "v9.9.9")

    def test_to_specific_older_target(self):
        sh(self.co, "git", "checkout", "-q", "--detach", "v0.2.0")
        self.assertEqual(hu.check(self.cfg, "v0.1.0")["status"], "uptodate")  # already past it

    def test_no_patches_configured(self):
        self.cfg.live_patch.unlink()
        r = hu.check(self.cfg, None)
        self.assertEqual(r["status"], "available")
        self.assertIsNone(r["patch"])
        self.assertEqual(hu.report_check(self.cfg, r), 10)

    def test_not_a_checkout(self):
        cfg = hu.load_config(env={"HERMES_HOME": str(self.hh), "HERMES_AGENT_ROOT": str(self.root / "no")},
                             home=self.root)
        with self.assertRaises(hu.Refuse):
            hu.check(cfg, None)

    def test_smoke_failure_marks_conflict(self):
        with mock.patch.object(hu, "run_smoke", return_value=("fail", "boom")):
            r = hu.check(self.cfg, None)
        self.assertEqual(r["status"], "conflict")
        self.assertFalse((self.hh / "local-patches" / "local.patch.v0.2.0").exists())


class CheckConflict(Env):
    conflict = True

    def test_conflict_lists_files_and_exits_11(self):
        r = hu.check(self.cfg, None)
        self.assertEqual(r["status"], "conflict")
        self.assertEqual(r["conflicts"], ["app.py"])
        self.assertEqual(hu.report_check(self.cfg, r), 11)
        self.assertFalse((self.hh / "local-patches" / "local.patch.v0.2.0").exists())
        self.assertEqual(sh(self.co, "git", "status", "--porcelain"), "")
        self.assertEqual(sh(self.co, "git", "worktree", "list").strip().count("\n"), 0)


class NotifyNew(Env):
    def test_alerts_once_per_pair(self):
        sent = []
        self.cfg.hook_notify = "true"
        with mock.patch.object(hu, "hook", side_effect=lambda *a, **k: sent.append(k.get("input")) or 0):
            r = {"target": "v0.2.0", "current": "v0.1.0", "conflicts": []}
            hu.notify_new(self.cfg, r, 10)
            hu.notify_new(self.cfg, r, 10)
            self.assertEqual(len(sent), 1)
            hu.notify_new(self.cfg, dict(r, conflicts=["app.py"]), 11)  # same tag, new result
            self.assertEqual(len(sent), 2)
            hu.notify_new(self.cfg, r, 0)  # nothing to say
            self.assertEqual(len(sent), 2)
        self.assertEqual(self.cfg.alert_file.read_text().strip(), "v0.2.0 11")


# ---------------------------------------------------------------- hooks, cleanup

class Hooks(Env):
    def test_notify_gets_stdin_and_env_and_failure_is_not_fatal(self):
        out = self.root / "out.txt"
        self.cfg.hook_notify = f'cat > {out}; echo "$HERMES_UPGRADE_MESSAGE" >> {out}; exit 7'
        hu.notify(self.cfg, "hello")  # must not raise
        self.assertEqual(out.read_text(), "hellohello\n")

    def test_hook_returns_exit_code(self):
        self.assertEqual(hu.hook(self.cfg, "x", "exit 3"), 3)
        self.assertEqual(hu.hook(self.cfg, "x", "true"), 0)


class Cleanup(Env):
    def setUp(self):
        super().setUp()
        self.cfg.maintenance_flag = self.hh / "maint.flag"

    def test_flag_removed_only_if_ours(self):
        self.cfg.maintenance_flag.touch()  # someone else's flag
        self.assertFalse(hu.maintenance_on(self.cfg))
        hu.maintenance_off(self.cfg, False)
        self.assertTrue(self.cfg.maintenance_flag.exists())
        self.cfg.maintenance_flag.unlink()
        self.assertTrue(hu.maintenance_on(self.cfg))
        self.assertTrue(self.cfg.maintenance_flag.exists())
        with mock.patch.object(hu, "notify"):
            hu.cleanup_after_unit(self.cfg, "L1")
        self.assertFalse(self.cfg.maintenance_flag.exists())
        self.assertFalse(self.cfg.maint_ours.exists())

    def test_foreign_flag_survives_cleanup(self):
        self.cfg.maintenance_flag.touch()
        with mock.patch.object(hu, "notify"):
            hu.cleanup_after_unit(self.cfg, "L1")
        self.assertTrue(self.cfg.maintenance_flag.exists())

    def test_in_progress_removed_and_alert_when_no_result(self):
        self.cfg.in_progress.touch()
        with mock.patch.object(hu, "notify") as n:
            hu.cleanup_after_unit(self.cfg, "L1")
        self.assertFalse(self.cfg.in_progress.exists())
        n.assert_called_once()

    def test_no_alert_when_result_matches_launch(self):
        self.cfg.result_file.write_text(json.dumps({"launch": "L1", "exit_code": 0}))
        with mock.patch.object(hu, "notify") as n:
            hu.cleanup_after_unit(self.cfg, "L1")
        n.assert_not_called()

    def test_disabled_flag_is_a_noop(self):
        self.cfg.maintenance_flag = None
        self.assertFalse(hu.maintenance_on(self.cfg))


class LockTests(Env):
    def test_second_lock_is_refused(self):
        first = hu.acquire_lock(self.cfg)
        with self.assertRaises(hu.Refuse):
            hu.acquire_lock(self.cfg)
        first.close()
        hu.acquire_lock(self.cfg).close()


# -------------------------------------------------------------------- skills

class SkillsReport(Env):
    def setUp(self):
        super().setUp()
        sk = self.cfg.skills
        (sk / "mine" / "own").mkdir(parents=True)
        (sk / "bundled" / "b1").mkdir(parents=True)
        (sk / "mine" / "own" / "SKILL.md").write_text("mine\n")
        (sk / "bundled" / "b1" / "SKILL.md").write_text("bundled\n")
        (sk / ".bundled_manifest").write_text("b1:abc\n")
        sh(sk, "git", "init", "-q", "-b", "main")
        sh(sk, "git", "add", "-A")
        sh(sk, "git", "commit", "-q", "-m", "s")

    def test_restores_user_skill_not_bundled(self):
        sk = self.cfg.skills
        (sk / "mine" / "own" / "SKILL.md").unlink()
        (sk / "bundled" / "b1" / "SKILL.md").unlink()
        (sk / "bundled" / "new.md").write_text("n\n")
        updated, new = hu.skills_report(self.cfg, [])
        self.assertTrue((sk / "mine" / "own" / "SKILL.md").exists())
        self.assertFalse((sk / "bundled" / "b1" / "SKILL.md").exists())
        self.assertEqual((updated, new), (0, 1))

    def test_pre_existing_dirt_is_ignored(self):
        sk = self.cfg.skills
        (sk / "mine" / "own" / "SKILL.md").write_text("edited before\n")
        before = sh(sk, "git", "status", "--porcelain").splitlines()
        self.assertEqual(hu.skills_report(self.cfg, before), (0, 0))

    def test_not_a_repo_is_skipped(self):
        import shutil
        shutil.rmtree(self.cfg.skills / ".git")
        self.assertEqual(hu.skills_report(self.cfg, []), (0, 0))


# ------------------------------------------------------------- full flow (mocked)

class FakeSystemd:
    """Stands in for `systemctl --user`: tracks one unit and writes gateway_state.json on start."""

    def __init__(self, cfg, co, platforms=("telegram",), fail_start=False):
        self.cfg, self.co, self.platforms, self.fail_start = cfg, co, platforms, fail_start
        self.active = True
        self.calls = []
        self.enter_ts = int(time.time()) - 100
        self.write_state(sha=None)

    def write_state(self, sha):
        doc = {"gateway_state": "running" if self.active else "stopped",
               "updated_at": datetime.now(timezone.utc).isoformat(),
               "platforms": {p: {"state": "connected"} for p in self.platforms}}
        if sha:
            doc["code_sha"] = sha
        self.cfg.gateway_state.write_text(json.dumps(doc))

    def __call__(self, *args, timeout=60):
        self.calls.append(args)
        out = ""
        if args[0] == "stop":
            self.active = False
        elif args[0] == "start":
            if self.fail_start:
                return subprocess.CompletedProcess(args, 1, "", "no")
            self.active = True
            self.write_state(sha=sh(self.co, "git", "rev-parse", "HEAD").strip())
        elif args[0] == "show":
            out = f"@{self.enter_ts}\n"
        elif args[0] == "is-active":
            out = "active\n" if self.active else "inactive\n"
        return subprocess.CompletedProcess(args, 0, out, "")


class FlowBase(Env):
    """Fixtures for upgrade() end to end: fake launcher, fake systemd, real git."""

    def setUp(self):
        super().setUp()
        for name in ("install_signal_handlers", "ignore_signals"):
            m = mock.patch.object(hu, name)
            m.start()
            self.addCleanup(m.stop)
        self.cfg.maintenance_flag = self.hh / "maint.flag"
        self.cfg.hook_notify = f'cat >> {self.root}/notes.txt'
        (self.hh / "config.yaml").write_text("model: a\n")
        self.bin = self.co / ".hermes" / "bin"
        self.bin.mkdir(parents=True)
        self.args = type("A", (), {"to": None, "force": False})()
        self.launcher("exit 0\n")

    def launcher(self, body):
        (self.bin / "hermes").write_text("#!/bin/sh\n" + body)
        (self.bin / "hermes").chmod(0o755)

    def systemd(self, **kw):
        fake = FakeSystemd(self.cfg, self.co, **kw)
        p = mock.patch.object(hu, "sysctl", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake

    def head_tag(self):
        return hu.describe(self.cfg)


class FullFlow(FlowBase):
    def test_success(self):
        fake = self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.cfg.hook_post_update = "test -n \"$HERMES_UPGRADE_TO\""
        self.cfg.hook_post_success = f"touch {self.root}/success"
        self.assertEqual(hu.upgrade(self.cfg, self.args), 0)
        self.assertEqual(self.head_tag(), "v0.2.0")
        self.assertIn("line 5 LOCAL", (self.co / "app.py").read_text())
        self.assertIn("line 36 changed upstream", (self.co / "app.py").read_text())
        self.assertTrue(fake.active)
        self.assertTrue((self.root / "success").exists())
        self.assertFalse(self.cfg.in_progress.exists())
        self.assertFalse(self.cfg.maintenance_flag.exists())
        st = hu.read_state(self.cfg.state_file)
        self.assertEqual((st["result"], st["old_version"]), ("ok", "v0.1.0"))
        self.assertTrue((self.hh / "local-patches" / "local.patch.v0.1.0").exists())
        self.assertIn("done", (self.root / "notes.txt").read_text())

    def test_launcher_failure_rolls_back(self):
        fake = self.systemd()
        self.launcher("exit 1\n")
        self.assertEqual(hu.upgrade(self.cfg, self.args), 1)
        self.assertEqual(self.head_tag(), "v0.1.0")
        self.assertIn("line 5 LOCAL", (self.co / "app.py").read_text())
        self.assertTrue(fake.active)
        self.assertEqual(hu.read_state(self.cfg.state_file)["result"], "rolled_back")
        self.assertFalse(self.cfg.maintenance_flag.exists())

    def test_post_update_hook_failure_rolls_back_after_update(self):
        self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.cfg.hook_post_update = "exit 4"
        self.assertEqual(hu.upgrade(self.cfg, self.args), 1)
        self.assertEqual(self.head_tag(), "v0.1.0")
        self.assertIn("line 5 LOCAL", (self.co / "app.py").read_text())
        self.assertEqual(sh(self.co, "git", "status", "--porcelain", "--untracked-files=no").strip(),
                         "M app.py")

    def test_dropped_platform_rolls_back(self):
        """After the update the gateway comes back without discord: that is a failed upgrade."""
        fake = self.systemd(platforms=("telegram", "discord"))
        real_write = fake.write_state

        def write(sha):
            real_write(sha)
            if sha and sh(self.co, "git", "describe", "--tags").strip().startswith("v0.2.0"):
                doc = json.loads(self.cfg.gateway_state.read_text())
                doc["platforms"].pop("discord")
                self.cfg.gateway_state.write_text(json.dumps(doc))
        fake.write_state = write
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.cfg.health_timeout = 0
        self.assertEqual(hu.upgrade(self.cfg, self.args), 1)
        self.assertEqual(self.head_tag(), "v0.1.0")

    def test_preflight_refuses_foreign_tracked_change(self):
        self.systemd()
        (self.co / "README.md").write_text("dirty\n")
        with self.assertRaises(hu.Refuse) as cm:
            hu.upgrade(self.cfg, self.args)
        self.assertIn("README.md", str(cm.exception))

    def edit_checkout(self):
        (self.co / "app.py").write_text((self.co / "app.py").read_text().replace("line 7\n", "line 7 MINE\n"))

    def test_unrecorded_edit_is_refused_even_with_force(self):
        self.systemd()
        self.edit_checkout()
        for force in (False, True):
            self.args.force = force
            with self.assertRaises(hu.Refuse) as cm:
                hu.upgrade(self.cfg, self.args)
            self.assertIn("diff HEAD >", str(cm.exception))
        self.assertIn("MINE", (self.co / "app.py").read_text())  # untouched
        self.assertFalse(self.cfg.backups.exists())

    def test_applied_live_patch_is_accepted_and_evidence_saved(self):
        self.systemd()
        f = self.hh / "local-patches" / "files" / "extra" / "mod.py"
        f.parent.mkdir(parents=True)
        f.write_text("x = 1\n")
        ok, _, _ = hu.apply_patch(self.cfg, self.cfg.live_patch)
        self.assertTrue(ok)
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.assertEqual(hu.upgrade(self.cfg, self.args), 0)
        snap = Path(hu.read_state(self.cfg.state_file)["snapshot_dir"])
        self.assertIn("line 5 LOCAL", (snap / "local-edits.diff").read_text())
        self.assertEqual((snap / "local-files" / "extra" / "mod.py").read_text(), "x = 1\n")

    def test_signals_ignored_after_the_try_block(self):
        self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        order = []
        hu.ignore_signals.side_effect = lambda: order.append("ignore")
        self.cfg.hook_post_success = "true"
        with mock.patch.object(hu, "hook", side_effect=lambda *a, **k: order.append("hook") or 0):
            self.assertEqual(hu.upgrade(self.cfg, self.args), 0)
        self.assertEqual(order[0], "ignore")
        self.assertIn("hook", order)

    def test_actual_head_differs_from_target_uses_actual_version(self):
        self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.1.0 && git checkout -q --detach HEAD\n")
        # launcher leaves HEAD on v0.1.0 (not the v0.2.0 target)
        self.assertEqual(hu.upgrade(self.cfg, self.args), 0)
        st = hu.read_state(self.cfg.state_file)
        self.assertEqual(st["new_version"], "v0.1.0")
        self.assertEqual(st["target"], "v0.2.0")

    def test_unsafe_patch_is_refused_in_check_and_upgrade(self):
        self.systemd()
        self.cfg.live_patch.write_text("diff --git a/../evil b/../evil\n")
        with self.assertRaises(hu.Refuse):
            hu.check(self.cfg, None)
        with self.assertRaises(hu.Refuse):
            hu.upgrade(self.cfg, self.args)

    def test_preflight_refuses_while_hermes_update_runs(self):
        self.systemd()
        self.cfg.update_in_progress.touch()
        with self.assertRaises(hu.Refuse):
            hu.upgrade(self.cfg, self.args)

    def test_preflight_refuses_low_disk(self):
        self.systemd()
        self.cfg.min_free_gib = 10**9
        with self.assertRaises(hu.Refuse):
            hu.upgrade(self.cfg, self.args)

    def test_manual_rollback(self):
        self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.assertEqual(hu.upgrade(self.cfg, self.args), 0)
        self.assertEqual(hu.manual_rollback(self.cfg), 0)
        self.assertEqual(self.head_tag(), "v0.1.0")
        self.assertIn("line 5 LOCAL", (self.co / "app.py").read_text())
        self.assertEqual(hu.read_state(self.cfg.state_file)["result"], "rolled_back")

    def test_nothing_recorded_to_roll_back(self):
        self.systemd()
        with self.assertRaises(hu.Refuse):
            hu.manual_rollback(self.cfg)


class ConflictFlow(FlowBase):
    conflict = True

    def test_conflict_refuses_without_changing_anything(self):
        self.systemd()
        self.launcher("echo must-not-run >&2; exit 9\n")
        with self.assertRaises(hu.Refuse):
            hu.upgrade(self.cfg, self.args)
        self.assertEqual(self.head_tag(), "v0.1.0")

    def test_force_gives_degraded_pure_upstream(self):
        self.systemd()
        self.launcher(f"cd {self.co} && git checkout -q --detach v0.2.0\n")
        self.args.force = True
        self.assertEqual(hu.upgrade(self.cfg, self.args), 2)
        self.assertEqual(self.head_tag(), "v0.2.0")
        self.assertEqual(sh(self.co, "git", "status", "--porcelain", "--untracked-files=no").strip(), "")
        self.assertNotIn("LOCAL", (self.co / "app.py").read_text())


# ------------------------------------------------------------------------ misc

class MainParsing(unittest.TestCase):
    def test_rollback_stands_alone(self):
        with self.assertRaises(SystemExit):
            hu.main(["--rollback", "--check"])

    def test_notify_needs_check(self):
        with self.assertRaises(SystemExit):
            hu.main(["--notify"])

    def test_unknown_config_key_exits_3(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text("[gateway]\nbogus = 1\n")
            with mock.patch("sys.stderr"):
                self.assertEqual(hu.main(["--check", "--config", str(p)]), 3)

    def test_version_flag(self):
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stdout"):
            hu.main(["--version"])
        self.assertEqual(cm.exception.code, 0)


class StatusAndFinish(Env):
    def test_finish_keeps_state_for_uptodate(self):
        hu.write_state({"old_sha": "x", "result": "ok"}, self.cfg.state_file)
        self.assertEqual(hu.finish(self.cfg, "uptodate", "up to date"), 0)
        self.assertEqual(hu.read_state(self.cfg.state_file)["result"], "ok")
        self.assertEqual(hu.finish(self.cfg, "rolled_back", "boom"), 1)
        self.assertEqual(hu.read_state(self.cfg.state_file)["result"], "rolled_back")

    def test_status_prints(self):
        self.assertEqual(hu.print_status(self.cfg), 0)
        hu.finish(self.cfg, "ok", "a -> b")
        self.assertEqual(hu.print_status(self.cfg), 0)


class RepoHygiene(unittest.TestCase):
    def test_no_absolute_home_paths_or_stray_ips(self):
        home_path = re.compile(r"/(?:home|Users)/(?!you/|<)[A-Za-z0-9._-]+/")
        ipv4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
        for p in ROOT.rglob("*"):
            if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts \
                    or p.name == "test_hermes_upgrade.py":
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(home_path.search(text), f"absolute home path in {p}")
            for ip in ipv4.findall(text):
                self.assertIn(ip, ("127.0.0.1", "0.0.0.0"), f"IPv4 address {ip} in {p}")


class SafetyHelpers(unittest.TestCase):
    PATCH = "diff --git a/{} b/{}\n"

    def test_unsafe_patch_paths_are_refused(self):
        for bad in ("../x.py", "a/../../x.py", "/etc/passwd"):
            with self.assertRaises(hu.Refuse, msg=bad):
                hu.patch_files(self.PATCH.format(bad, bad))

    def test_inside_rejects_escapes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "co"
            root.mkdir()
            (Path(d) / "outside").mkdir()
            (root / "link").symlink_to(Path(d) / "outside")
            self.assertTrue(hu.inside(root, "a/b.py"))
            self.assertFalse(hu.inside(root, "../x"))
            self.assertFalse(hu.inside(root, "/etc/x"))
            self.assertFalse(hu.inside(root, "link/x.py"))

    def test_normalized_patch_ignores_index_lines(self):
        a = "diff --git a/x b/x\nindex 111..222 100644\n+x\n"
        b = "diff --git a/x b/x\nindex aaa..bbb 100644\n+x\n"
        self.assertEqual(hu.normalized_patch(a), hu.normalized_patch(b))

    def test_systemd_escape_and_config_stripping(self):
        self.assertEqual(hu.systemd_escape("a%b$c"), "a%%b$$c")
        self.assertEqual(hu.strip_config_args(["--check", "--config", "rel.toml", "--force"]),
                         ["--check", "--force"])
        self.assertEqual(hu.strip_config_args(["--config=rel.toml", "--rollback"]), ["--rollback"])


class Baseline(unittest.TestCase):
    NOW = 1_800_000_000.0

    def gs(self, **kw):
        d = {"gateway_state": "running", "platforms": {"t": {"state": "connected"}},
             "updated_at": datetime.fromtimestamp(self.NOW, timezone.utc).isoformat()}
        d.update(kw)
        return d

    def test_counts_when_fresh_running_and_active(self):
        self.assertEqual(hu.baseline_connected(self.gs(), True, self.NOW - 5), {"t"})

    def test_empty_when_inactive_stopped_stale_or_unknown(self):
        self.assertEqual(hu.baseline_connected(self.gs(), False, self.NOW - 5), set())
        self.assertEqual(hu.baseline_connected(self.gs(gateway_state="stopped"), True, self.NOW - 5), set())
        self.assertEqual(hu.baseline_connected(self.gs(), True, self.NOW + 5), set())  # older than the unit
        self.assertEqual(hu.baseline_connected(self.gs(), True, None), set())
        self.assertEqual(hu.baseline_connected(self.gs(updated_at="garbage"), True, 0), set())
        self.assertEqual(hu.baseline_connected(None, True, 0), set())


class DetachCommand(Env):
    """detach() builds the systemd-run line; systemctl and systemd-run are faked."""

    def run_detach(self, genv_home=None, with_config=True):
        calls = []
        if with_config:
            self.cfg.config_path = self.root / "profile.toml"

        def fake_run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        env_line = "Environment=PATH=/usr/bin" + (f" HERMES_HOME={genv_home}" if genv_home else "")
        fake_sysctl = mock.Mock(side_effect=lambda *a, **k: subprocess.CompletedProcess(
            a, 0, env_line + "\n" if a[0] == "show" else "inactive\n", ""))
        self.cfg.result_file.write_text(json.dumps({"launch": "x", "exit_code": 0}))
        with mock.patch.object(hu, "sysctl", fake_sysctl), mock.patch.object(hu, "run", fake_run), \
                mock.patch.object(hu.time, "sleep"), mock.patch.object(hu, "_tail", lambda p, pos: pos):
            rc = hu.detach(self.cfg, ["--config", "rel.toml", "--force"])
        return rc, calls

    def test_command_line(self):
        rc, calls = self.run_detach()
        cmd = calls[0]
        self.assertEqual(rc, 1)  # no result with this run id: honest failure, stale result ignored
        self.assertTrue(self.cfg.result_file.exists())  # not deleted by detach
        self.assertIn(f"--setenv=HERMES_HOME={self.cfg.hermes_home}", cmd)
        self.assertIn(f"--setenv=HERMES_AGENT_ROOT={self.cfg.checkout}", cmd)
        self.assertIn(f"--setenv=HERMES_UPGRADE_CONFIG={self.root / 'profile.toml'}", cmd)
        stop = next(c for c in cmd if c.startswith("--property=ExecStopPost="))
        self.assertIn(f"--config {self.root / 'profile.toml'}", stop)
        self.assertNotIn("rel.toml", " ".join(cmd))
        self.assertEqual(cmd[-1], "--force")

    def test_gateway_home_mismatch_is_refused(self):
        with self.assertRaises(hu.Refuse) as cm:
            self.run_detach(genv_home="/somewhere/else")
        self.assertIn("wrong profile", str(cm.exception))

    def test_matching_gateway_home_passes(self):
        rc, calls = self.run_detach(genv_home=str(self.hh))
        self.assertTrue(calls)


if __name__ == "__main__":
    unittest.main(verbosity=2)
