#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the staged release lock, or refresh it using the staged manifests."""

import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib

import release


def release_version(revision):
    def manifest(name):
        blob = subprocess.check_output(["git", "show", f"{revision}:{name}"])
        return tomllib.loads(blob.decode())

    cargo = manifest("Cargo.toml")
    version = cargo.get("package", {}).get("version", {"workspace": True})
    if version == {"workspace": True}:
        version = cargo["workspace"]["package"]["version"]
    return version, manifest("Day.toml")["app"].get("build")


def check_lock(revision=None, refresh=False):
    # Git's index includes partially staged files. A separate tree also excludes
    # ignored .cargo/config.toml patches used for local framework development.
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp, "tree").resolve()
        tree.mkdir()
        env = os.environ.copy()
        if revision is not None:
            env["GIT_INDEX_FILE"] = str(tree.parent / "index")
            subprocess.run(["git", "read-tree", revision + "^{commit}"], env=env, check=True)
        subprocess.run(["git", "checkout-index", "--all", f"--prefix={tree}/"], env=env, check=True)

        lock = tree / "Cargo.lock"
        if not refresh and not lock.is_file():
            sys.exit("The release snapshot is missing Cargo.lock.")
        errors = release.project_errors(tree)
        if errors:
            raise ValueError("\n".join(errors))

        print("Checking crates.io for compatible dependency updates…", file=sys.stderr, flush=True)
        update = ["cargo", "update", "--config", "net.offline=false"]
        if not refresh:
            update.append("--locked")
        if subprocess.run(update, cwd=tree).returncode:
            sys.exit("Cargo could not resolve the release lock. If updates are available, run "
                     "'git day-lock refresh', review and stage Cargo.lock, then retry.")
        release.validate(tree, require_tracked=False)
        if refresh:
            with tempfile.TemporaryDirectory(dir=".") as output:
                ready = Path(output, "Cargo.lock")
                shutil.copy(lock, ready)
                ready.replace("Cargo.lock")
            print("Updated the working Cargo.lock using the staged manifests. Review and stage it.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "check", "refresh", "pre-commit", "pre-push"))
    action = parser.parse_args().action
    os.chdir(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
    if action == "install":
        script = Path(__file__).resolve()
        subprocess.run(["git", "config", "--local", "core.hooksPath", str(script.parent / "hooks")], check=True)
        subprocess.run(["git", "config", "--local", "alias.day-lock", "!python3 " + shlex.quote(str(script))], check=True)
        print(f"Enabled release hooks from {script.parent}. Run 'git day-lock check' to check the staged lock.")
        return
    if action == "pre-commit":
        diff = subprocess.run(["git", "diff", "--cached", "--quiet", "--", "Cargo.toml", "Day.toml"])
        if diff.returncode == 0:
            return
        if diff.returncode != 1:
            diff.check_returncode()
        if subprocess.run(["git", "rev-parse", "--quiet", "--verify", "HEAD"],
                          stdout=subprocess.DEVNULL).returncode == 0:
            if release_version("") == release_version("HEAD"):
                return
    if action == "pre-push":
        for line in sys.stdin:
            _, local_oid, remote_ref, remote_oid = line.split()
            if re.fullmatch(r"refs/tags/v[0-9]+\.[0-9]+\.[0-9]+.*", remote_ref) and set(remote_oid) == {"0"}:
                check_lock(revision=local_oid)
    else:
        check_lock(refresh=action == "refresh")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"Release lock check failed: {error}")
