#!/usr/bin/env python3
"""Review of host-run files: what a run changed that will execute on the host later.

A writable workspace is a way out of the container that needs no exploit: the agent edits
a file the operator later runs on the host (a Makefile target, a package.json script, a CI
workflow, an editor task, a git hook manager's script, any executable). agentdev snapshots
those files in every writable mount before the container starts and, after it exits,
prints what was added, removed, modified, or newly made executable, so the operator reviews
them before running make, npm, git or direnv on the host.

Git's own hooks and config are not reviewed here: lib/mounts.sh binds them read-only, so
the run cannot change them. Everything under a .git directory is skipped.

Usage:
  hostrun.py snapshot <state.json> <root>...   record the watched files under each root
  hostrun.py report   <state.json>             re-scan the same roots, print the changes

Exit codes: 0 ok; 2 a root is not an existing directory; 3 usage error.
"""
import fnmatch
import hashlib
import json
import os
import stat
import sys

# Files that build, task, CI, editor and environment tools run or load on the host.
WATCHED_NAMES = {
    "Makefile", "makefile", "GNUmakefile",
    "Justfile", "justfile", ".justfile",
    "Taskfile.yml", "Taskfile.yaml",
    "Rakefile", "build.rs", "setup.py", "CMakeLists.txt", "meson.build",
    "package.json", ".npmrc", ".yarnrc", ".yarnrc.yml",
    ".envrc", ".env",
    ".gitmodules", ".gitattributes",
    ".pre-commit-config.yaml", ".gitlab-ci.yml",
}
WATCHED_PATTERNS = ("*.mk",)
# Directories whose every file is loaded or run by a host tool.
WATCHED_DIRS = (
    (".github", "workflows"),
    (".vscode",),
    (".devcontainer",),
    (".husky",),
    (".githooks",),
)
SKIPPED_DIR = ".git"
HASH_CHUNK_BYTES = 1 << 20
REPORT_LINE_LIMIT = 200


def _watched(rel_parts):
    name = rel_parts[-1]
    if name in WATCHED_NAMES or any(fnmatch.fnmatch(name, pat) for pat in WATCHED_PATTERNS):
        return True
    dirs = rel_parts[:-1]
    for prefix in WATCHED_DIRS:
        for start in range(len(dirs) - len(prefix) + 1):
            if tuple(dirs[start:start + len(prefix)]) == prefix:
                return True
    return False


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _scan(root):
    entries = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != SKIPPED_DIR]
        for name in filenames:
            path = os.path.join(dirpath, name)
            rel_parts = tuple(os.path.relpath(path, root).split(os.sep))
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                if _watched(rel_parts):
                    entries[path] = {"link": os.readlink(path), "exec": False}
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            executable = bool(info.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
            # Every regular file is recorded with its exec bit, so a plain file that becomes
            # executable is told apart from a new one; only the files that matter are hashed.
            entry = {"exec": executable}
            if executable or _watched(rel_parts):
                entry["sha256"] = _sha256(path)
            entries[path] = entry
    return entries


def _reviewed(entry):
    return entry["exec"] or "sha256" in entry or "link" in entry


def snapshot(roots):
    """Map each root to {absolute path: entry}: every regular file's exec bit, a hash of
    the watched and executable ones, and the target of watched symlinks."""
    result = {}
    for root in roots:
        if not os.path.isdir(root):
            raise NotADirectoryError(root)
        result[root] = _scan(root)
    return result


def diff(before, after):
    """List (kind, path) for each change, kind one of added, removed, modified, now executable."""
    changes = []
    for root in before:
        old, new = before[root], after.get(root, {})
        for path in sorted(set(old) | set(new)):
            was, now = old.get(path), new.get(path)
            if was is None:
                if _reviewed(now):
                    changes.append(("added", path))
            elif now is None:
                if _reviewed(was):
                    changes.append(("removed", path))
            elif now["exec"] and not was["exec"]:
                changes.append(("now executable", path))
            elif _reviewed(now) and (was.get("sha256"), was.get("link")) != (now.get("sha256"), now.get("link")):
                changes.append(("modified", path))
    return changes


def format_report(changes):
    if not changes:
        return "agentdev host-run review: no build, hook, CI, editor or executable files changed.\n"
    lines = [
        "agentdev host-run review: these files run on the host when you build, commit or open",
        "the folder, and this run changed them. Review them before running make, npm, git or",
        "direnv on the host:",
    ]
    for kind, path in changes[:REPORT_LINE_LIMIT]:
        lines.append(f"  {kind:<15} {path}")
    if len(changes) > REPORT_LINE_LIMIT:
        lines.append(f"  ... and {len(changes) - REPORT_LINE_LIMIT} more")
    return "\n".join(lines) + "\n"


def main(argv):
    if len(argv) < 2 or argv[0] not in ("snapshot", "report"):
        sys.stderr.write(__doc__)
        return 3
    mode, state = argv[0], argv[1]
    if mode == "snapshot":
        if len(argv) < 3:
            sys.stderr.write("error: snapshot needs at least one root\n")
            return 3
        try:
            data = snapshot(argv[2:])
        except NotADirectoryError as exc:
            sys.stderr.write(f"error: hostrun: not an existing directory: {exc}\n")
            return 2
        with open(state, "w") as fh:
            json.dump(data, fh)
        return 0
    with open(state) as fh:
        before = json.load(fh)
    sys.stdout.write(format_report(diff(before, snapshot(list(before)))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
