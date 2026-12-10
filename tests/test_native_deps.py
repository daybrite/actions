#!/usr/bin/env python3
# Copyright © The Daybrite Project
# SPDX-License-Identifier: MPL-2.0
"""Native dependency checks: discovery, version choice, grouping, rewriting and PR decisions.

The fixtures are untracked files in disposable Git repositories; nothing is committed and the
registries answer from fixed tables, so the tests make no network requests."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import tomllib
import unittest

HERE = Path(__file__).resolve().parents[1] / ".github/actions/native-deps"
spec = importlib.util.spec_from_file_location("native_deps", HERE / "native_deps.py")
deps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deps)

GOOGLE, CENTRAL = deps.DEFAULT_MAVEN_REPOSITORIES

LOTTIE = """\
[package]
name = "day-piece-lottie"
version = "0.1.0"

# --- Android backend contribution ---
[package.metadata.day.android]
java = ["src/DayLottie.java"]
# Airbnb's Lottie for Android: "com.airbnb.android:lottie:6.6.0" in a comment stays as it is.
gradle-dependencies = ["com.airbnb.android:lottie:6.6.0"]

[package.metadata.day.ios]
swift = ["platform/ios/swift"]
swift-packages = [
    { url = "https://github.com/airbnb/lottie-ios", from = "4.5.0", products = ["Lottie"] },
]

[package.metadata.day.macos]
swift-packages = [{ url = "https://github.com/airbnb/lottie-ios", from = "4.5.0" }]
"""

CAMERA = """\
[package]
name = "day-piece-camera"

[package.metadata.day.android]
gradle-dependencies = [
    "androidx.camera:camera-core:1.5.1",
    "androidx.camera:camera-camera2:1.5.1",
    "androidx.camera:camera-view:1.5.1",
    "androidx.core:core:1.5.1",
    'com.google.guava:guava:33.0.0-android',
    { name = "org.rustls:rustls-platform-verifier:0.2.0", feature = "servo", updates = false },
    { name = "com.example:engine:2.0.0", feature = "servo" },
    "com.example:dynamic:2.+",
]
gradle-repositories = [{ name = "https://maven.example.com/releases", feature = "servo" }]

[package.metadata.day.ios]
swift-packages = [
    { url = "https://github.com/example/pinned.git", exact = "1.2.0" },
    { url = "https://github.com/example/tracking", branch = "main", from = "1.0.0" },
    { path = "swiftui" },
    { url = "https://github.com/example/frozen", exact = "1.0.0", updates = false },
]
"""

DAY_TOML = """\
[app]
name = "demo"
targets = ["ios-uikit", "macos-appkit"]

[[extensions]]
name = "Share"
swift-packages = [{ url = "https://github.com/example/kit", from = "1.0.0", products = ["Kit"] }]
"""

TAGS = {
    "https://github.com/airbnb/lottie-ios": ["4.4.0", "4.5.0", "4.6.1", "5.0.0-beta.1"],
    "https://github.com/example/pinned.git": ["v1.2.0", "v1.3.0", "v2.0.0-rc.1"],
    "https://github.com/example/kit": ["1.0.0", "1.9.0", "v2.1", "2.0.0"],
}
MAVEN = {
    ("com.airbnb.android", "lottie"): {"6.6.0": CENTRAL, "6.7.1": CENTRAL},
    ("androidx.camera", "camera-core"): {"1.5.1": GOOGLE, "1.7.0-rc02": GOOGLE, "1.7.0": GOOGLE},
    ("androidx.camera", "camera-camera2"): {"1.5.1": GOOGLE, "1.7.0": GOOGLE},
    ("androidx.camera", "camera-view"): {"1.5.1": GOOGLE, "1.7.0": GOOGLE,
                                          "1.8.0-alpha01": GOOGLE},
    ("androidx.core", "core"): {"1.5.1": GOOGLE, "1.17.0": GOOGLE},
    ("com.google.guava", "guava"): {"33.0.0-android": CENTRAL, "33.5.0-jre": CENTRAL,
                                    "33.4.0-android": CENTRAL},
    ("com.example", "engine"): {"2.0.0": "https://maven.example.com/releases",
                                "2.1.0": "https://maven.example.com/releases"},
}


class FixedRegistry(deps.Registry):
    def __init__(self):
        super().__init__()
        self.maven_queries = {}

    def swift_tags(self, url):
        return TAGS.get(url, [])

    def maven_versions(self, group, artifact, repositories):
        self.maven_queries[f"{group}:{artifact}"] = repositories
        return MAVEN.get((group, artifact), {})


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="day-native-deps-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def plan(self, ecosystems=deps.ECOSYSTEMS):
        self.registry = FixedRegistry()
        return deps.plan(self.root, ecosystems, self.registry)


class VersionTests(unittest.TestCase):
    def test_maven_prereleases_sort_below_their_release(self):
        order = ["1.7.0-alpha01", "1.7.0-alpha02", "1.7.0-beta01", "1.7.0-rc01", "1.7.0-rc02",
                 "1.7.0", "1.7.1", "1.10.0"]
        keys = [deps.parse_maven(text).key() for text in order]
        self.assertEqual(keys, sorted(keys))

    def test_a_release_moves_only_to_releases_of_its_variant(self):
        current = deps.parse_maven("33.0.0-android")
        newest = deps.newest_maven(current, ["33.5.0-jre", "33.4.0-android", "34.0.0-rc1"])
        self.assertEqual(newest.text, "33.4.0-android")

    def test_a_prerelease_may_move_to_a_newer_prerelease(self):
        current = deps.parse_maven("1.7.0-alpha01")
        self.assertEqual(deps.newest_maven(current, ["1.7.0-beta01"]).text, "1.7.0-beta01")

    def test_dynamic_versions_are_not_versions(self):
        for text in ("2.+", "[1.0,2.0)", "${lottie}", "latest.release"):
            self.assertIsNone(deps.parse_maven(text), text)

    def test_semver_tags(self):
        self.assertEqual(deps.parse_semver("v2.1"), (2, 1, 0))
        self.assertIsNone(deps.parse_semver("5.0.0-beta.1"))


class DiscoveryTests(Fixture):
    def test_finds_every_checked_declaration_and_skips_the_rest(self):
        self.write("Cargo.toml", CAMERA)
        self.write("demo/Day.toml", DAY_TOML)
        occurrences, targets = deps.discover(self.root)
        found = {(o.ecosystem, o.package, o.version) for o in occurrences}
        self.assertIn(("maven", "com.example:engine", "2.0.0"), found)
        self.assertIn(("swiftpm", "https://github.com/example/pinned.git", "1.2.0"), found)
        self.assertIn(("swiftpm", "https://github.com/example/kit", "1.0.0"), found)
        packages = {o.package for o in occurrences}
        self.assertNotIn("org.rustls:rustls-platform-verifier", packages)  # updates = false
        self.assertNotIn("https://github.com/example/frozen", packages)  # updates = false
        self.assertNotIn("https://github.com/example/tracking", packages)  # a branch wins
        self.assertEqual(targets, {"ios-uikit", "macos-appkit"})
        engine = next(o for o in occurrences if o.package == "com.example:engine")
        self.assertEqual(engine.repositories, ("https://maven.example.com/releases",))
        self.assertEqual(engine.declaration,
                         "package.metadata.day.android.gradle-dependencies[6].name")

    def test_ignored_files_are_not_read(self):
        self.write(".gitignore", "target/\n")
        self.write("target/package/Cargo.toml", LOTTIE)
        self.assertEqual(deps.discover(self.root)[0], [])


class PlanTests(Fixture):
    def test_from_moves_only_when_a_release_leaves_its_range(self):
        self.write("Cargo.toml", LOTTIE)
        updates = self.plan(("swiftpm",))
        self.assertEqual(updates, [])  # 4.6.1 is inside from: 4.5.0, and 5.0.0-beta.1 is a beta

    def test_from_moves_to_the_new_major(self):
        self.write("demo/Day.toml", DAY_TOML)
        [update] = self.plan(("swiftpm",))
        self.assertEqual(update.title, "Bump kit from 1.0.0 to 2.1.0")
        self.assertEqual(update.branch, "day-deps/swiftpm/kit")

    def test_exact_moves_to_every_release(self):
        self.write("Cargo.toml", CAMERA)
        [update] = self.plan(("swiftpm",))
        self.assertEqual(update.title, "Bump pinned from 1.2.0 to 1.3.0")
        self.assertEqual(update.links["https://github.com/example/pinned.git"],
                         "https://github.com/example/pinned/releases/tag/v1.3.0")
        self.assertEqual(update.uncovered, ["ios-uikit"])

    def test_one_swiftpm_pull_request_covers_every_table_that_names_the_package(self):
        self.write("Cargo.toml", LOTTIE.replace('from = "4.5.0"', 'exact = "4.5.0"'))
        [update] = self.plan(("swiftpm",))
        self.assertEqual(len(update.bumps), 2)
        self.assertEqual({b.occurrence.platforms for b in update.bumps}, {("ios",), ("macos",)})

    def test_maven_families_share_a_group_and_a_version(self):
        self.write("Cargo.toml", CAMERA)
        updates = {update.branch: update for update in self.plan(("maven",))}
        self.assertEqual(sorted(updates), [
            "day-deps/maven/androidx.camera",
            "day-deps/maven/androidx.core-core",
            "day-deps/maven/com.example-engine",
            "day-deps/maven/com.google.guava-guava",
        ])
        camera = updates["day-deps/maven/androidx.camera"]
        self.assertEqual(camera.title, "Bump androidx.camera from 1.5.1 to 1.7.0")
        self.assertEqual(len(camera.bumps), 3)
        guava = updates["day-deps/maven/com.google.guava-guava"]
        self.assertEqual(guava.bumps[0].new_value, "com.google.guava:guava:33.4.0-android")
        self.assertEqual(self.registry.maven_queries["com.example:engine"],
                         (GOOGLE, CENTRAL, "https://maven.example.com/releases"))
        self.assertEqual(camera.uncovered, ["android-material"])

    def test_ci_targets_replace_the_day_toml_targets(self):
        self.write("Cargo.toml", CAMERA)
        updates = deps.plan(self.root, ("maven",), FixedRegistry(), ci_targets=["android-material"])
        self.assertEqual({tuple(u.uncovered) for u in updates}, {()})

    def test_ecosystems_never_share_a_pull_request(self):
        self.write("Cargo.toml", LOTTIE.replace('from = "4.5.0"', 'exact = "4.5.0"'))
        updates = self.plan()
        self.assertEqual([u.ecosystem for u in updates], ["swiftpm", "maven"])
        self.assertEqual(updates[1].title, "Bump com.airbnb.android:lottie from 6.6.0 to 6.7.1")


class RewriteTests(Fixture):
    def test_only_the_declared_strings_change(self):
        self.write("Cargo.toml", LOTTIE.replace('from = "4.5.0"', 'exact = "4.5.0"'))
        updates = self.plan()
        swift = deps.rewritten_files(self.root, updates[0])["Cargo.toml"]
        self.assertEqual(swift, LOTTIE.replace('from = "4.5.0"', 'exact = "4.6.1"'))
        maven = deps.rewritten_files(self.root, updates[1])["Cargo.toml"]
        self.assertIn('# Airbnb\'s Lottie for Android: "com.airbnb.android:lottie:6.6.0"', maven)
        self.assertIn('gradle-dependencies = ["com.airbnb.android:lottie:6.7.1"]', maven)

    def test_one_of_two_equal_strings_changes(self):
        text = LOTTIE.replace('from = "4.5.0"', 'exact = "4.5.0"')
        path = ("package", "metadata", "day", "macos", "swift-packages", 0, "exact")
        out = deps.rewrite(text, [(path, "4.5.0", "5.0.0")])
        document = tomllib.loads(out)
        self.assertEqual(document["package"]["metadata"]["day"]["ios"]["swift-packages"][0]
                         ["exact"], "4.5.0")
        self.assertEqual(document["package"]["metadata"]["day"]["macos"]["swift-packages"][0]
                         ["exact"], "5.0.0")

    def test_table_entries_and_single_quotes(self):
        self.write("Cargo.toml", CAMERA)
        updates = {u.slug: u for u in self.plan(("maven",))}
        out = deps.rewritten_files(self.root, updates["com.example-engine"])["Cargo.toml"]
        self.assertIn('{ name = "com.example:engine:2.1.0", feature = "servo" }', out)
        out = deps.rewritten_files(self.root, updates["com.google.guava-guava"])["Cargo.toml"]
        self.assertIn("'com.google.guava:guava:33.4.0-android'", out)

    def test_unsafe_values_are_refused(self):
        with self.assertRaises(deps.RewriteError):
            deps.rewrite('a = "1"\n', [(("a",), "1", '2"\nb = "3')])


class FakeGitHub:
    def __init__(self, pulls, foreign=False):
        self.pulls, self.foreign = pulls, foreign
        self.pushed, self.opened, self.edited = [], [], []

    def pull_requests(self, branch):
        return self.pulls

    def foreign_commits(self, number):
        return self.foreign

    def commit(self, files, message):
        self.files = files
        return "c0ffee"

    def push(self, commit, branch):
        self.pushed.append(branch)

    def open(self, update, body):
        self.opened.append((update.title, body))
        return "https://github.com/example/repo/pull/9"

    def edit(self, number, update, body):
        self.edited.append(number)


class SubmitTests(Fixture):
    def setUp(self):
        super().setUp()
        self.write("Cargo.toml", LOTTIE)
        [self.update] = self.plan(("maven",))
        self.title = self.update.title

    def test_opens_a_pull_request(self):
        github = FakeGitHub([])
        self.assertTrue(deps.submit(self.root, self.update, github).startswith("opened"))
        self.assertEqual(github.pushed, ["day-deps/maven/com.airbnb.android-lottie"])
        title, body = github.opened[0]
        self.assertIn("https://central.sonatype.com/artifact/com.airbnb.android/lottie/6.7.1",
                      body)
        self.assertIn("No Day.toml in this repository targets android-material", body)

    def test_an_open_pull_request_for_the_same_version_is_left_alone(self):
        github = FakeGitHub([{"number": 3, "state": "OPEN", "title": self.title}])
        self.assertEqual(deps.submit(self.root, self.update, github), "already open")
        self.assertEqual(github.pushed, [])

    def test_a_closed_pull_request_skips_its_version(self):
        github = FakeGitHub([{"number": 3, "state": "CLOSED", "title": self.title}])
        self.assertIn("closed", deps.submit(self.root, self.update, github))
        self.assertEqual(github.pushed, [])

    def test_a_newer_version_replaces_an_older_pull_request(self):
        github = FakeGitHub([{"number": 3, "state": "OPEN", "title": "Bump x from 6.6.0 to 6.7.0"}])
        self.assertEqual(deps.submit(self.root, self.update, github), "replaced #3")
        self.assertEqual(github.edited, [3])

    def test_a_branch_someone_else_committed_to_is_not_replaced(self):
        github = FakeGitHub([{"number": 3, "state": "OPEN", "title": "Bump x"}], foreign=True)
        self.assertIn("someone else", deps.submit(self.root, self.update, github))
        self.assertEqual(github.pushed, [])


if __name__ == "__main__":
    unittest.main()
