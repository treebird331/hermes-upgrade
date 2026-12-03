# Local patches

Use this if you change Hermes Agent's own source code in the git checkout (not `config.yaml`, not your
skills). A plain `hermes update` resets or conflicts with such changes. `hermes-upgrade` keeps them as a
patch file, tests the patch on the new release before touching anything, and re-applies it afterwards.

If you do not change Hermes' source, skip this page: the feature stays off and nothing needs configuring.

## Layout

Default location is `<hermes_home>/local-patches/` (`patches.dir`).

```
local-patches/
  local.patch              the live patch: matches the version the checkout runs now
  local.patch.v0.24.0      the same changes ported to release v0.24.0 (written by --check)
  local.patch.v0.23.6      the previous live patch, kept when an upgrade swaps in a port
  files/                   optional: new files that are not in the patch
    gateway/my_extension.py
```

| Path | Role |
|---|---|
| `patches.live` (`local.patch`) | `git diff` of your changes to tracked files. The feature is off if this file or `patches.dir` is missing. |
| `<live>.<tag>` | Port for release `<tag>`. Used instead of the live patch when checking or upgrading to `<tag>`. After a successful upgrade it replaces the live patch. |
| `patches.files` (`<dir>/files`) | Files copied into the checkout at the same relative path after the patch applies, and deleted again on revert. Use it for new files; a patch can carry them too, but a plain file is easier to edit. |

The tool lists the files your patch touches from its `diff --git a/<path> b/<path>` headers. File names with
spaces are not supported.

## Create the first patch

Start from a checkout that runs a clean release.

```sh
cd ~/.hermes/hermes-agent
git status --porcelain            # must be empty before you start
# ... edit the files you want to change ...
mkdir -p ~/.hermes/local-patches
git diff --binary HEAD > ~/.hermes/local-patches/local.patch
```

New files: put them under `~/.hermes/local-patches/files/` at the path they should have in the checkout
(for example `files/gateway/my_extension.py` for `gateway/my_extension.py`). Do not also leave them in the
checkout as untracked files you rely on; the tool deletes copied files on revert and copies them again.

Verify the round trip on the current version:

```sh
cd ~/.hermes/hermes-agent
git checkout HEAD -- $(git diff --name-only HEAD)       # back to upstream
git apply --3way ~/.hermes/local-patches/local.patch && git reset -q   # patch applies
git diff --stat
```

Then keep the patch directory in git or backed up; the tool only reads it.

## What `--check` does with it

`hermes-upgrade --check` makes a throwaway worktree of the newest release, applies the live patch with
`git apply --3way`, copies `files/`, runs the import smoke, and:

| Outcome | Output | Exit |
|---|---|---|
| applies | writes `local.patch.<tag>` from the worktree diff (if it does not exist) | 10 |
| conflicts | lists the unmerged files | 11 |
| applies but imports fail | reported as a conflict, `(import smoke failed)` | 11 |

The worktree is always removed. Your live checkout is untouched.

## Porting a conflict, step by step

Example: the patch conflicts on release `v0.24.0` in `gateway/run.py`.

1. See what is wrong.

   ```sh
   hermes-upgrade --check
   ```

   The log names the conflicting files and ends with exit 11.

2. Make a scratch worktree of the new release. Use a worktree; never `git stash` in the checkout.

   ```sh
   git -C ~/.hermes/hermes-agent worktree add --detach /tmp/hermes-port v0.24.0
   ```

3. Apply the old patch with a three-way merge. Expect conflict markers.

   ```sh
   cd /tmp/hermes-port
   git apply --3way ~/.hermes/local-patches/local.patch
   git diff --name-only --diff-filter=U        # the files to fix
   ```

4. Edit each listed file, resolve the `<<<<<<<` markers, keep the intent of your change in the new code.

5. Copy your untracked files in and run whatever tests you have.

   ```sh
   cp -r ~/.hermes/local-patches/files/. /tmp/hermes-port/
   ```

6. Write the port. List only the files from the patch's `diff --git` headers.

   ```sh
   FILES=$(grep '^diff --git' ~/.hermes/local-patches/local.patch | sed 's|^diff --git a/\([^ ]*\) .*|\1|')
   git add -A -- $FILES
   git diff --binary --cached HEAD -- $FILES > ~/.hermes/local-patches/local.patch.v0.24.0
   ```

7. Remove the worktree and confirm.

   ```sh
   git -C ~/.hermes/hermes-agent worktree remove --force /tmp/hermes-port
   git -C ~/.hermes/hermes-agent worktree prune
   hermes-upgrade --check        # expect exit 10 and "patch applies cleanly"
   ```

8. Upgrade as usual: `hermes-upgrade`. The port becomes the live patch; the old live patch is saved as
   `local.patch.<old version>`.

If a new file you need is not in the patch, add it under `files/`.

## What the upgrade does with it

| Moment | Action |
|---|---|
| before `hermes update` | revert: `git checkout HEAD -- <patched files>`, delete copied files and files the patch added |
| after `hermes update` | swap in `<live>.<new version>` if present, `git apply --3way`, copy `files/`, import smoke |
| apply or smoke fails | patches are reverted; without `--force` the upgrade rolls back, with `--force` it finishes "degraded" on pure upstream |
| rollback | revert, checkout the old commit, restore the snapshot's live patch, apply it again |

## Rules that avoid trouble

| Rule | Why |
|---|---|
| Keep the checkout otherwise clean | preflight refuses tracked modifications outside the patch set (exit 3) |
| After hand-editing a patched file in the checkout, regenerate `local.patch` (`git diff --binary HEAD -- <files> > local.patch`) | the preflight compares the checkout with the patch and refuses (exit 3) when they differ, so an unrecorded edit is never thrown away |
| Generate patches with plain `git diff --binary HEAD` (default context, no extra options) | the preflight compares your patch with `git diff --binary HEAD` of the same files, ignoring `index` lines. A patch made with other context or diff settings, or with CRLF changes, can be refused even on a clean tree; regenerating it clears the refusal |
| A port that touches a new file needs no extra list | the revert list comes from the patch headers |
| Do not name a `files/` path that exists upstream unless you mean to replace it | revert restores tracked paths with `git checkout HEAD --`, so it is safe, but the replacement disappears on revert and returns on apply |
