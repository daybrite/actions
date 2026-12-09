#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check or refresh an app's crates.io lock using the staged manifests."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import tomllib

import release


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], text=True, **kwargs).strip()


def has_blob(revision, path):
    return subprocess.run(["git", "cat-file", "-e", f"{revision}:{path.as_posix()}"],
                          stderr=subprocess.DEVNULL).returncode == 0


def release_version(project, revision):
    def manifest(name):
        return tomllib.loads(git("show", f"{revision}:{(project / name).as_posix()}"))

    cargo = manifest("Cargo.toml")
    version = cargo.get("package", {}).get("version", {"workspace": True})
    if version == {"workspace": True}:
        version = cargo["workspace"]["package"]["version"]
    return version, manifest("Day.toml")["app"].get("build")


@contextmanager
def snapshot(project, revision=None):
    # checkout-index sees partially staged files and omits ignored development patches.
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp, "tree").resolve()
        tree.mkdir()
        env = os.environ.copy()
        if revision is not None:
            env["GIT_INDEX_FILE"] = str(tree.parent / "index")
            subprocess.run(["git", "read-tree", revision + "^{commit}"], env=env, check=True)
        subprocess.run(["git", "checkout-index", "--all", f"--prefix={tree}/"], env=env, check=True)
        yield tree / project


def day_versions(lock):
    versions = {}
    for package in tomllib.loads(lock.read_text()).get("package", []):
        if package["name"].startswith("day-") and package.get("source") == release.CRATES_IO:
            versions.setdefault(package["name"], set()).add(package["version"])
    return versions


def day_update(tree, *, advisory=False):
    lock = tree / "Cargo.lock"
    before = day_versions(lock)
    if not before:
        raise ValueError("Cargo.lock contains no crates.io Day packages. Review its dependency sources.")
    args = ["cargo", "update"]
    for name, versions in before.items():
        for version in sorted(versions):
            args.extend(["-p", f"{name}@{version}"])
    if advisory:
        if os.environ.get("CARGO_NET_OFFLINE", "").lower() == "true":
            raise ValueError("Cargo is offline")
        # Contention for Cargo's package-cache lock also counts against this budget.
        result = subprocess.run(args, cwd=tree, capture_output=True, text=True, timeout=8,
                                env={**os.environ, "CARGO_NET_RETRY": "0"})
        if result.returncode:
            reason = next((line.removeprefix("error: ") for line in result.stderr.splitlines()
                           if line.startswith("error:")), "Cargo could not resolve the staged graph")
            raise ValueError(reason)
    else:
        subprocess.run([*args, "--config", "net.offline=false"], cwd=tree, check=True)
    after = day_versions(lock)
    changes = {}
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name, set()), after.get(name, set())
        if old != new:
            transition = f"{', '.join(sorted(old)) or '(new)'} → {', '.join(sorted(new)) or '(removed)'}"
            changes.setdefault(transition, []).append(name)
    return [textwrap.fill(f"{versions}: {', '.join(names)}", width=92, subsequent_indent="    ",
                          break_on_hyphens=False) for versions, names in changes.items()]


def advise(project):
    # Avoid copying the tree or running Cargo again on each unrelated commit.
    inputs = ["Cargo.toml", "Cargo.lock", ".cargo/config", ".cargo/config.toml",
              "rust-toolchain", "rust-toolchain.toml"]
    specs = [f":(glob)**/{name}" for name in inputs]
    staged = subprocess.check_output(["git", "ls-files", "--stage", "-z", "--", *specs])
    key = hashlib.sha256(b"day-lock-v1\0" + os.fsencode(project) + b"\0" + staged).hexdigest()
    cache = Path(git("rev-parse", "--git-path", "day-lock-advice.json"))
    try:
        saved = json.loads(cache.read_text())
        if saved["key"] == key and time.time() < saved["expires"]:
            return saved["message"]
    except (OSError, KeyError, ValueError, TypeError):
        pass

    ttl = 24 * 60 * 60
    message = ""
    try:
        with snapshot(project) as tree:
            errors = release.project_errors(tree) + release.lock_errors(tomllib.loads((tree / "Cargo.lock").read_text()))
            if errors:
                raise ValueError("\n".join(errors))
            changes = day_update(tree, advisory=True)
        if changes:
            message = ("Day dependency updates are available:\n  " + "\n  ".join(changes) +
                       "\nRun 'git day-lock refresh --day-only', review Cargo.lock, then stage it.")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        ttl = 5 * 60
        reason = "Cargo did not finish within 8 seconds" if isinstance(error, subprocess.TimeoutExpired) else str(error)
        message = f"Could not verify staged Day dependencies: {reason}. Run 'git day-lock check' to check again."

    with tempfile.NamedTemporaryFile(mode="w", dir=cache.parent, delete=False) as out:
        json.dump({"key": key, "expires": time.time() + ttl, "message": message}, out)
    Path(out.name).replace(cache)
    return message


def check_lock(project, revision=None, *, refresh=False, day_only=False):
    working = project / "Cargo.lock"
    original = working.read_bytes() if refresh and working.exists() else None
    with snapshot(project, revision) as tree:
        lock = tree / "Cargo.lock"
        if (not refresh or day_only) and not lock.is_file():
            sys.exit("The release snapshot is missing Cargo.lock. Run 'git day-lock refresh' and stage the lock.")
        errors = release.project_errors(tree)
        if errors:
            raise ValueError("\n".join(errors))

        print("Checking crates.io for compatible dependency updates…", file=sys.stderr, flush=True)
        if day_only:
            day_update(tree)
        else:
            update = ["cargo", "update", "--config", "net.offline=false"]
            if not refresh:
                update.append("--locked")
            if subprocess.run(update, cwd=tree).returncode:
                sys.exit("Cargo could not resolve the release lock. If updates are available, run "
                         "'git day-lock refresh', review and stage Cargo.lock, then retry.")
        release.validate(tree, require_tracked=False)
        if refresh:
            with tempfile.TemporaryDirectory(dir=project) as output:
                ready = Path(output, "Cargo.lock")
                shutil.copy(lock, ready)
                if (working.read_bytes() if working.exists() else None) != original:
                    raise ValueError("The working Cargo.lock changed during refresh. Review it and retry.")
                ready.replace(working)
            print("Updated the working Cargo.lock using the staged manifests. Review and stage it.")


def install(project, root):
    script = Path(__file__).resolve()
    command = "python3 " + shlex.quote(script.as_posix())
    hooks = script.parent / "hooks"
    git("config", "--local", "alias.day-lock", "!" + command)
    git("config", "--local", "daylock.project", project.as_posix())
    lock = project / "Cargo.lock"
    sample = (not (project / "Day-appfair.toml").is_file() and not has_blob("", lock)
              and not has_blob("HEAD", lock) and subprocess.run(
                  ["git", "check-ignore", "--quiet", "--no-index", str(lock)]).returncode == 0)
    git("config", "--local", "daylock.trackedOnly", str(sample).lower())
    active = Path(git("rev-parse", "--path-format=absolute", "--git-path", "hooks")).resolve()
    configured = subprocess.run(["git", "config", "--get", "core.hooksPath"], stdout=subprocess.DEVNULL)
    custom = configured.returncode == 0 or (active.is_dir() and any(
        p.is_file() and os.access(p, os.X_OK) and not p.name.endswith(".sample") for p in active.iterdir()))
    if active != hooks and custom:
        # Configured hooks run alongside filesystem hooks, including their stdin on pre-push.
        # Older Git cannot chain them without the maintainer editing their hook scripts.
        if "hook.<friendly-name>.event" not in git("help", "--config").splitlines():
            sys.exit("Installed the git day-lock alias. This Git cannot register alongside your existing hooks. "
                     "Call 'git day-lock pre-commit' and 'git day-lock pre-push' from the respective hooks, "
                     "forwarding the ref list on stdin to pre-push.")
        for event in ("pre-commit", "pre-push"):
            git("config", "--local", "--replace-all", f"hook.day-lock-{event}.command",
                shlex.quote((hooks / event).as_posix()))
            git("config", "--local", "--replace-all", f"hook.day-lock-{event}.event", event)
    else:
        git("config", "--local", "core.hooksPath", str(hooks))
    print(f"Enabled shared Day lock hooks for {root / project}.")


def install_apps(directory):
    # Each top-level app is a standalone clone. Resolve symlinks such as Fleet-Reader
    # and recognize Day forks whose app lives inside a larger upstream workspace.
    for entry in sorted(directory.resolve().iterdir()):
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        root = entry.resolve()
        if (root / "Day.toml").is_file():
            project = Path(".")
        elif entry.name.startswith("Day-") and (root / ".git").exists():
            manifests = git("ls-files", "*/Day.toml", cwd=root).splitlines()
            if len(manifests) != 1:
                continue
            project = Path(manifests[0]).parent
        else:
            continue
        if not (root / ".git").exists():
            print(f"Skipped {entry}: no Git repository.")
            continue
        os.chdir(root)
        install(project, root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "check", "refresh", "pre-commit", "pre-push"))
    parser.add_argument("--day-only", action="store_true", help="refresh only locked crates.io Day dependencies")
    parser.add_argument("--apps-in", type=Path, help="install in the app clones in this directory")
    args = parser.parse_args()
    if args.day_only and args.action != "refresh":
        parser.error("--day-only applies to refresh")
    if args.apps_in is not None:
        if args.action != "install":
            parser.error("--apps-in applies to install")
        install_apps(args.apps_in)
        return
    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    if args.action == "install":
        project = Path.cwd().relative_to(root)
        os.chdir(root)
        install(project, root)
        return
    os.chdir(root)
    setting = subprocess.run(["git", "config", "--get", "daylock.project"], capture_output=True, text=True)
    project = Path(setting.stdout.strip() or ".")
    if project.is_absolute() or ".." in project.parts:
        raise ValueError("daylock.project must be inside the repository")
    lock = project / "Cargo.lock"
    optional = subprocess.run(["git", "config", "--bool", "--get", "daylock.trackedOnly"],
                              capture_output=True, text=True).stdout.strip() == "true"
    if args.action == "pre-push":
        for line in sys.stdin:
            _, local_oid, remote_ref, remote_oid = line.split()
            if re.fullmatch(r"refs/tags/v[0-9]+\.[0-9]+\.[0-9]+.*", remote_ref) and set(remote_oid) == {"0"}:
                if (not optional or has_blob(local_oid, lock) or has_blob(local_oid + "^", lock)
                        or has_blob(local_oid, project / "Day-appfair.toml")):
                    check_lock(project, revision=local_oid)
        return
    if args.action == "pre-commit":
        staged_lock = has_blob("", lock)
        if (optional and not staged_lock and not has_blob("HEAD", lock)
                and not has_blob("", project / "Day-appfair.toml")):
            return
        changed = git("diff", "--cached", "--name-only", "--", str(project / "Cargo.toml"), str(project / "Day.toml"))
        if changed and has_blob("", project / "Cargo.toml") and has_blob("", project / "Day.toml"):
            if not has_blob("HEAD", project / "Day.toml") or release_version(project, "") != release_version(project, "HEAD"):
                check_lock(project)
                return
        if not staged_lock:
            print("warning: The staged app is missing Cargo.lock. Stage the app manifests, run "
                  "'git day-lock refresh', review the lock and stage it.", file=sys.stderr)
            return
        try:
            message = advise(project)
            if message:
                print("warning:", message, file=sys.stderr)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"warning: Day lock advisory unavailable: {error}", file=sys.stderr)
        return
    check_lock(project, refresh=args.action == "refresh", day_only=args.day_only)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f"Release lock check failed: {error}")
