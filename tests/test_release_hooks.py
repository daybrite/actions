"""Exercise the shared Day hooks against a real Git index and an offline Cargo fixture."""
import contextlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HELPER = Path(__file__).resolve().parents[1] / '.github/actions/day-deps'
sys.path.insert(0, str(HELPER))
import release_lock as hooks

MANIFEST = '[package]\nname = "fixture"\nversion = "1.0.0"\n'
LOCK = f'''version = 4
[[package]]
name = "fixture"
version = "1.0.0"
[[package]]
name = "day-core"
version = "0.7.12"
source = "{hooks.release.CRATES_IO}"
checksum = "{'a' * 64}"
[[package]]
name = "other"
version = "1.2.3"
source = "{hooks.release.CRATES_IO}"
checksum = "{'b' * 64}"
'''
CARGO = '''#!/usr/bin/env python3
from pathlib import Path
import json, os, sys, tomllib
args = sys.argv[1:]
with open(os.environ["CARGO_CALLS"], "a") as log:
    print(" ".join(args), file=log)
assert not Path(".cargo/config.toml").exists()
manifest = tomllib.loads(Path("Cargo.toml").read_text())
assert manifest["package"]["version"] == "1.0.0"
lock = Path("Cargo.lock")
if args[0] == "update":
    if os.environ.get("FIXTURE_FAIL"):
        sys.exit("error: registry unavailable")
    if "--locked" in args and "0.7.12" in lock.read_text():
        sys.exit(101)
    lock.write_text(lock.read_text().replace("0.7.12", "0.7.13"))
elif args[0] == "metadata":
    packages = tomllib.loads(lock.read_text())["package"]
    for p in packages:
        p["id"] = p["name"]
        p["manifest_path"] = str(Path("Cargo.toml").resolve())
    print(json.dumps({"packages": packages, "workspace_members": ["fixture"]}))
else:
    sys.exit(2)
'''


class ReleaseHookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(contextlib.chdir(self.root))
        self.git('init', '--quiet')
        self.git('config', 'core.hooksPath', str(HELPER / 'hooks'))
        self.calls = self.root / 'calls'
        cargo = self.root / 'cargo'
        cargo.write_text(CARGO)
        cargo.chmod(0o755)
        self.enterContext(patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ['PATH'],
                                     CARGO_CALLS=str(self.calls), CARGO_NET_OFFLINE='false'))
        Path('Cargo.toml').write_text(MANIFEST)
        Path('Day.toml').write_text('[app]\nbuild=1\n')
        Path('Cargo.lock').write_text(LOCK)
        self.git('add', 'Cargo.lock', 'Cargo.toml', 'Day.toml')
        # Neither a machine-local override nor an unstaged manifest edit may enter the check.
        Path('.cargo').mkdir()
        Path('.cargo/config.toml').write_text('[patch.crates-io]\nday-core={path="elsewhere"}')
        Path('Cargo.toml').write_text(MANIFEST.replace('1.0.0', '9.9.9'))

    def git(self, *args):
        return subprocess.check_output(['git', *args], text=True).strip()

    def helper(self, *args, check=True):
        return subprocess.run([sys.executable, HELPER / 'release_lock.py', *args], capture_output=True,
                              text=True, check=check)

    def test_advice_uses_the_index_and_caches_only_matching_inputs(self):
        original = self.git('ls-files', '--stage')
        info = hooks.advise(Path('.'))
        self.assertIn('0.7.12 → 0.7.13: day-core', info)
        self.assertIn('git day-lock refresh --day-only', info)
        self.assertEqual(Path('Cargo.lock').read_text(), LOCK)
        self.assertEqual(self.git('ls-files', '--stage'), original)
        Path('source.rs').touch()
        self.git('add', 'source.rs')
        self.assertEqual(hooks.advise(Path('.')), info)
        self.assertEqual(self.calls.read_text().splitlines(), ['update -p day-core@0.7.12'])
        Path('member').mkdir()
        Path('member/Cargo.toml').write_text(MANIFEST)
        self.git('add', 'member/Cargo.toml')
        self.assertEqual(hooks.advise(Path('.')), info)
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)
        # A cached ordinary check cannot satisfy the strict version-bump gate.
        strict = self.helper('pre-commit', check=False)
        self.assertNotEqual(strict.returncode, 0)
        self.assertIn('--locked', self.calls.read_text().splitlines()[-1])

    def test_day_only_refresh_updates_working_lock_without_staging(self):
        result = self.helper('refresh', '--day-only')
        self.assertIn('Review and stage', result.stdout)
        self.assertEqual(Path('Cargo.lock').read_text(), LOCK.replace('0.7.12', '0.7.13'))
        self.assertEqual(self.git('show', ':Cargo.lock'), LOCK.strip())
        self.assertEqual(self.calls.read_text().splitlines(), [
            'update -p day-core@0.7.12 --config net.offline=false', 'metadata --locked --format-version 1'])
        self.git('add', 'Cargo.lock')
        self.assertEqual(hooks.advise(Path('.')), '')

    def test_failed_resolution_is_advisory_and_cached_briefly(self):
        with patch.dict(os.environ, FIXTURE_FAIL='yes'):
            info = hooks.advise(Path('.'))
            self.assertIn('registry unavailable', info)
            self.assertEqual(hooks.advise(Path('.')), info)
            self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        self.assertEqual(Path('Cargo.lock').read_text(), LOCK)

    def test_nested_sample_preserves_existing_hook_and_ignores_the_unrelated_root_lock(self):
        if 'hook.<friendly-name>.event' not in self.git('help', '--config').splitlines():
            self.skipTest('Git lacks configurable hooks')
        custom = self.root / 'custom-hooks'
        custom.mkdir()
        hook = custom / 'pre-push'
        hook.write_text('#!/bin/sh\ncat > received-refs\nprintf "%s" "$1" > received-remote\n')
        hook.chmod(0o755)
        self.git('config', 'core.hooksPath', str(custom))
        nested = Path('apps/demo')
        nested.mkdir(parents=True)
        (nested / '.gitignore').write_text('/Cargo.lock\n')
        (nested / 'Day.toml').write_text('[app]\nbuild=2\n')
        self.git('add', 'apps')
        with contextlib.chdir(nested):
            self.helper('install')
            self.helper('install')
        self.assertEqual(self.git('config', 'core.hooksPath'), str(custom))
        self.assertEqual(self.git('config', 'daylock.project'), 'apps/demo')
        self.assertEqual(self.git('config', '--get-all', 'hook.day-lock-pre-push.event'), 'pre-push')
        self.git('hook', 'run', 'pre-commit')
        refs = f"refs/heads/main {'1' * 40} refs/heads/main {'2' * 40}\n"
        Path('test-refs').write_text(refs)
        self.git('hook', 'run', '--to-stdin=test-refs', 'pre-push', '--', 'origin', 'example.test')
        self.assertEqual(Path('received-refs').read_text(), refs)
        self.assertEqual(Path('received-remote').read_text(), 'origin')
        self.assertFalse(self.calls.exists())


if __name__ == '__main__':
    unittest.main()
