#!/usr/bin/env python3
# Copyright © The Daybrite Project
# SPDX-License-Identifier: MPL-2.0
"""Open pull requests for newer releases of the SwiftPM packages and Maven artifacts that Day
manifests declare.

Dependabot reads `Package.swift` and `build.gradle`, which a Day project generates under
`build/` and never commits. The declarations live in the manifests instead:

- `swift-packages` entries anywhere under a Cargo.toml's `[package.metadata.day]` or
  `[workspace.metadata.day]` table, or anywhere in a Day.toml (app extensions). Remote entries
  with `from` or `exact` are checked against the package's Git tags. A `from` requirement already
  admits every release up to the next major, so it is raised only when a release falls outside
  it; an `exact` pin moves to every newer release.
- `gradle-dependencies` entries in the same places, as `group:artifact:version` strings or
  `{ name = "group:artifact:version", ... }` tables. They are checked against the
  `maven-metadata.xml` of Google Maven, Maven Central and the repositories the same table lists
  in `gradle-repositories`.

An entry written as a table with `updates = false` is never checked.

Every SwiftPM package gets its own pull request. Maven artifacts that share a groupId and a
current version (CameraX's camera-core, camera-camera2, ...) move together in one; every other
artifact gets its own. The two ecosystems never share a pull request.

    native_deps.py --ecosystem swiftpm --dry-run      # print the planned updates as JSON
    native_deps.py --ecosystem maven                  # push branches and open pull requests

Opening pull requests needs `gh` with GH_TOKEN, an `origin` remote the token can push to, and
the commit identity in GIT_AUTHOR_NAME/EMAIL and GIT_COMMITTER_NAME/EMAIL.
"""
import argparse
import copy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

ECOSYSTEMS = ("swiftpm", "maven")
DEFAULT_MAVEN_REPOSITORIES = (
    "https://dl.google.com/dl/android/maven2",
    "https://repo1.maven.org/maven2",
)
BRANCH_PREFIX = "day-deps"
# The labels each pull request carries, created in the repository when missing.
LABELS = {
    "dependencies": ("0366d6", "Pull requests that update a dependency"),
    "swiftpm": ("f05138", "Pull requests that update a SwiftPM package"),
    "maven": ("c71a36", "Pull requests that update a Maven artifact"),
}
# The Day targets whose build resolves each platform table's declarations.
PLATFORM_TARGETS = {
    "android": ("android-material",),
    "ios": ("ios-uikit",),
    "macos": ("macos-appkit",),
}
# A version this script writes back into a manifest: no quotes, escapes or whitespace.
SAFE_VALUE = re.compile(r"^[A-Za-z0-9._:@+-]+$")


def notice(message):
    print(f"::notice::{message}", flush=True)


def warning(message):
    print(f"::warning::{message}", flush=True)


# --- Versions -----------------------------------------------------------------------------------

SEMVER = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?$")


def parse_semver(text):
    """A stable `X.Y[.Z]` version (Git tags may carry a leading `v`), or None."""
    match = SEMVER.match(text.strip())
    if not match:
        return None
    return tuple(int(part or 0) for part in match.groups())


def format_semver(version):
    return ".".join(str(part) for part in version)


# Maven qualifiers that mark a pre-release, ordered as Maven orders them, lowest first.
PRERELEASE_QUALIFIERS = (
    ("dev", 0), ("snapshot", 0), ("alpha", 1), ("a", 1), ("beta", 2), ("b", 2),
    ("milestone", 3), ("m", 3), ("preview", 3), ("eap", 3), ("ea", 3), ("rc", 4), ("cr", 4),
)
MAVEN_VERSION = re.compile(r"^(\d+(?:\.\d+)*)(.*)$")
MAVEN_PRERELEASE = re.compile(
    r"^[-.]?(" + "|".join(name for name, _ in PRERELEASE_QUALIFIERS) + r")[-.]?(\d*)$",
    re.IGNORECASE,
)
# The suffix of a release published in several builds, such as Guava's `-android` and `-jre`.
MAVEN_VARIANT = re.compile(r"^[-.][A-Za-z][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class MavenVersion:
    """A Maven version split into its numbers, its pre-release stage, and its variant: the
    suffix of a stable release that comes in several builds, such as Guava's `-android`."""

    text: str
    numbers: tuple
    stage: int  # the pre-release rank, or len(PRERELEASE_QUALIFIERS) for a release
    stage_number: int
    variant: str

    @property
    def prerelease(self):
        return self.stage < RELEASE_STAGE

    def key(self):
        numbers = self.numbers + (0,) * (8 - len(self.numbers))
        return (numbers, self.stage, self.stage_number)


RELEASE_STAGE = 5


def parse_maven(text):
    """A Maven version that starts with a number, or None for a range, a `+`, or a property."""
    match = MAVEN_VERSION.match(text.strip())
    if not match:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    rest = match.group(2)
    if not rest:
        return MavenVersion(text, numbers, RELEASE_STAGE, 0, "")
    pre = MAVEN_PRERELEASE.match(rest)
    if pre:
        rank = dict(PRERELEASE_QUALIFIERS)[pre.group(1).lower()]
        return MavenVersion(text, numbers, rank, int(pre.group(2) or 0), "")
    if re.search(r"(?i)snapshot", rest):
        return MavenVersion(text, numbers, 0, 0, "")
    if not MAVEN_VARIANT.match(rest):
        return None
    return MavenVersion(text, numbers, RELEASE_STAGE, 0, rest)


def newest_maven(current, available):
    """The newest version in `available` that `current` may move to, or None.

    A release moves only to releases of the same variant; a pre-release may also move to a
    newer pre-release."""
    best = None
    for text in available:
        candidate = parse_maven(text)
        if candidate is None or candidate.variant != current.variant:
            continue
        if candidate.prerelease and not current.prerelease:
            continue
        if candidate.key() <= current.key():
            continue
        if best is None or candidate.key() > best.key():
            best = candidate
    return best


# --- Discovery ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Occurrence:
    """One version-bearing string in one manifest."""

    ecosystem: str
    file: str  # repository-relative manifest path
    path: tuple  # keys and indices from the document root to the string
    package: str  # SwiftPM: the URL as written; Maven: "group:artifact"
    version: str
    requirement: str  # SwiftPM: "from" or "exact"; Maven: "pin"
    value: str  # the whole string: the version, or the Maven coordinate
    repositories: tuple = ()  # Maven: the `gradle-repositories` of the same table
    platforms: tuple = ()  # "android", "ios", "macos": the tables it sits under

    @property
    def declaration(self):
        out = ""
        for part in self.path:
            out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else part)
        return out


def tracked_manifests(root):
    """Cargo.toml and Day.toml files Git tracks, or would track, under `root`."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        check=True, capture_output=True,
    ).stdout.decode()
    names = sorted({name for name in listed.split("\0") if name})
    return [name for name in names
            if Path(name).name in ("Cargo.toml", "Day.toml") and (root / name).is_file()]


def entry_name(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict) and isinstance(entry.get("name"), str):
        return entry["name"]
    return None


def swift_requirement(entry):
    """The requirement key day build uses for this entry, when it is one this script moves.

    day build prefers `exact`, then `branch`, then `revision`, then `from`."""
    if isinstance(entry.get("exact"), str):
        return "exact"
    if "branch" in entry or "revision" in entry:
        return None
    if isinstance(entry.get("from"), str):
        return "from"
    return None


def collect(node, path, file, out):
    if isinstance(node, list):
        for index, item in enumerate(node):
            collect(item, path + (index,), file, out)
        return
    if not isinstance(node, dict):
        return
    platforms = tuple(part for part in path if part in PLATFORM_TARGETS)
    packages = node.get("swift-packages")
    if isinstance(packages, list):
        for index, entry in enumerate(packages):
            if not isinstance(entry, dict) or entry.get("updates") is False:
                continue
            url = entry.get("url")
            requirement = swift_requirement(entry)
            if not isinstance(url, str) or requirement is None:
                continue
            version = entry[requirement]
            out.append(Occurrence(
                "swiftpm", file, path + ("swift-packages", index, requirement), url, version,
                requirement, version, platforms=platforms or ("ios", "macos"),
            ))
    dependencies = node.get("gradle-dependencies")
    if isinstance(dependencies, list):
        repositories = tuple(
            name for name in map(entry_name, node.get("gradle-repositories") or []) if name
        )
        for index, entry in enumerate(dependencies):
            name = entry_name(entry)
            if name is None or (isinstance(entry, dict) and entry.get("updates") is False):
                continue
            parts = name.split(":")
            if len(parts) != 3:
                continue  # a classifier, a platform() import, or not a coordinate at all
            group, artifact, version = parts
            where = path + ("gradle-dependencies", index)
            if isinstance(entry, dict):
                where += ("name",)
            out.append(Occurrence(
                "maven", file, where, f"{group}:{artifact}", version.split("@")[0], "pin", name,
                repositories=repositories, platforms=platforms or ("android",),
            ))
    for key, value in node.items():
        if key not in ("swift-packages", "gradle-dependencies", "gradle-repositories"):
            collect(value, path + (key,), file, out)


def discover(root):
    """Every checked declaration under `root`, plus the Day targets its Day.toml files name."""
    occurrences, targets = [], set()
    for name in tracked_manifests(root):
        try:
            document = tomllib.loads((root / name).read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            notice(f"{name}: not read ({error})")
            continue
        if Path(name).name == "Day.toml":
            app = document.get("app")
            if isinstance(app, dict) and isinstance(app.get("targets"), list):
                targets.update(t for t in app["targets"] if isinstance(t, str))
            collect(document, (), name, occurrences)
            continue
        for scope in ("package", "workspace"):
            day = document.get(scope, {}).get("metadata", {}).get("day")
            if isinstance(day, dict):
                collect(day, (scope, "metadata", "day"), name, occurrences)
    return occurrences, targets


# --- Registries ---------------------------------------------------------------------------------


class Registry:
    """Looks up published versions. Tests replace it with fixed answers."""

    def __init__(self):
        self.cache = {}

    def swift_tags(self, url):
        """Tag names of the package's Git repository."""
        if url not in self.cache:
            listed = subprocess.run(
                ["git", "ls-remote", "--tags", "--refs", url],
                check=True, capture_output=True, text=True, timeout=120,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            ).stdout
            self.cache[url] = [line.split("refs/tags/", 1)[1]
                               for line in listed.splitlines() if "refs/tags/" in line]
        return self.cache[url]

    def maven_versions(self, group, artifact, repositories):
        """{version: repository} across the repositories that publish the artifact."""
        found = {}
        for repository in repositories:
            url = (f"{repository.rstrip('/')}/{group.replace('.', '/')}/{artifact}"
                   "/maven-metadata.xml")
            if url not in self.cache:
                self.cache[url] = self.fetch(url)
            for version in self.cache[url]:
                found.setdefault(version, repository)
        return found

    @staticmethod
    def fetch(url):
        request = urllib.request.Request(url, headers={"User-Agent": "daybrite-native-deps"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                root = ET.fromstring(response.read())
        except urllib.error.HTTPError as error:
            if error.code in (403, 404):
                return []
            raise
        return [node.text.strip() for node in root.iter("version") if node.text]


# --- Planning -----------------------------------------------------------------------------------


@dataclass
class Bump:
    occurrence: Occurrence
    new_version: str
    new_value: str


@dataclass
class Update:
    ecosystem: str
    slug: str  # the branch name below day-deps/<ecosystem>/
    name: str
    title: str
    bumps: list
    links: dict = field(default_factory=dict)  # {package: release-notes URL}
    uncovered: list = field(default_factory=list)  # targets no Day.toml in the repository builds

    @property
    def branch(self):
        return f"{BRANCH_PREFIX}/{self.ecosystem}/{self.slug}"

    def as_json(self):
        return {
            "ecosystem": self.ecosystem,
            "branch": self.branch,
            "title": self.title,
            "changes": [{
                "file": bump.occurrence.file,
                "declaration": bump.occurrence.declaration,
                "package": bump.occurrence.package,
                "from": bump.occurrence.version,
                "to": bump.new_version,
            } for bump in self.bumps],
        }


def slugify(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "package"


def title_for(name, bumps):
    olds = sorted({bump.occurrence.version for bump in bumps})
    news = sorted({bump.new_version for bump in bumps})
    if len(news) == 1:
        return f"Bump {name} from {' and '.join(olds)} to {news[0]}"
    return f"Bump the {name} artifacts"


def uncovered_targets(bumps, targets):
    platforms = {platform for bump in bumps for platform in bump.occurrence.platforms}
    wanted = {target for platform in platforms for target in PLATFORM_TARGETS[platform]}
    if wanted & targets:
        return []
    return sorted(wanted)


def swift_identity(url):
    return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


def normalized_url(url):
    return url.rstrip("/").removesuffix(".git").lower()


def plan_swiftpm(occurrences, registry, targets):
    by_package = {}
    for occurrence in occurrences:
        by_package.setdefault(normalized_url(occurrence.package), []).append(occurrence)
    updates, slugs = [], set()
    for _, group in sorted(by_package.items()):
        url = group[0].package
        try:
            tags = registry.swift_tags(url)
        except (subprocess.SubprocessError, OSError) as error:
            warning(f"{url}: tags not listed ({error})")
            continue
        releases = {}
        for tag in tags:
            version = parse_semver(tag)
            if version is not None:
                releases.setdefault(version, tag)
        if not releases:
            notice(f"{url}: no release tags")
            continue
        newest = max(releases)
        bumps = []
        for occurrence in group:
            current = parse_semver(occurrence.version)
            if current is None:
                warning(f"{occurrence.file}: {url} requires {occurrence.version!r}, "
                        "which is not a semantic version")
                continue
            if (occurrence.requirement == "from" and newest[0] > current[0]) or (
                    occurrence.requirement == "exact" and newest > current):
                bumps.append(Bump(occurrence, format_semver(newest), format_semver(newest)))
        if not bumps:
            continue
        name = swift_identity(url)
        slug = slugify(name)
        if slug in slugs:
            slug = slugify(normalized_url(url).split("://", 1)[-1])
        slugs.add(slug)
        links = {}
        github = re.match(r"^https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?$", url)
        if github:
            links[url] = f"https://github.com/{github.group(1)}/releases/tag/{releases[newest]}"
        updates.append(Update("swiftpm", slug, name, title_for(name, bumps), bumps, links,
                              uncovered_targets(bumps, targets)))
    return updates


def maven_link(repository, group, artifact, version):
    if repository == DEFAULT_MAVEN_REPOSITORIES[0]:
        return f"https://maven.google.com/web/index.html#{group}:{artifact}:{version}"
    if repository == DEFAULT_MAVEN_REPOSITORIES[1]:
        return f"https://central.sonatype.com/artifact/{group}/{artifact}/{version}"
    return f"{repository.rstrip('/')}/{group.replace('.', '/')}/{artifact}/{version}/"


def plan_maven(occurrences, registry, targets):
    bumps_by_artifact, links = {}, {}
    for occurrence in occurrences:
        current = parse_maven(occurrence.version)
        if current is None:
            notice(f"{occurrence.file}: {occurrence.value} has no fixed version")
            continue
        group, artifact = occurrence.package.split(":")
        repositories = tuple(dict.fromkeys(DEFAULT_MAVEN_REPOSITORIES + occurrence.repositories))
        try:
            available = registry.maven_versions(group, artifact, repositories)
        except (urllib.error.URLError, OSError, ET.ParseError) as error:
            warning(f"{occurrence.package}: versions not read ({error})")
            continue
        if not available:
            warning(f"{occurrence.package}: not found in {', '.join(repositories)}")
            continue
        newest = newest_maven(current, available)
        if newest is None:
            continue
        suffix = occurrence.value[len(f"{occurrence.package}:{occurrence.version}"):]
        bump = Bump(occurrence, newest.text, f"{occurrence.package}:{newest.text}{suffix}")
        bumps_by_artifact.setdefault(occurrence.package, []).append(bump)
        links[occurrence.package] = maven_link(available[newest.text], group, artifact,
                                               newest.text)

    # Artifacts of one groupId that share a current version are one family.
    parent = {package: package for package in bumps_by_artifact}

    def find(package):
        while parent[package] != package:
            parent[package] = parent[parent[package]]
            package = parent[package]
        return package

    seen = {}
    for package, bumps in sorted(bumps_by_artifact.items()):
        group = package.split(":")[0]
        for bump in bumps:
            other = seen.setdefault((group, bump.occurrence.version), package)
            parent[find(package)] = find(other)
    families = {}
    for package in sorted(bumps_by_artifact):
        families.setdefault(find(package), []).append(package)

    updates = []
    for packages in families.values():
        bumps = sorted((bump for package in packages for bump in bumps_by_artifact[package]),
                       key=lambda bump: (bump.occurrence.file, bump.occurrence.path))
        if len(packages) == 1:
            name = packages[0]
            slug = slugify(name.replace(":", "-"))
        else:
            name = packages[0].split(":")[0]
            slug = slugify(name)
        updates.append(Update(
            "maven", slug, name, title_for(name, bumps), bumps,
            {package: links[package] for package in packages if package in links},
            uncovered_targets(bumps, targets),
        ))
    return sorted(updates, key=lambda update: update.slug)


def plan(root, ecosystems, registry=None, ci_targets=None):
    """The updates for `root`. `ci_targets` replaces the targets its Day.toml files name, for
    a repository whose CI builds apps from elsewhere."""
    registry = registry or Registry()
    occurrences, targets = discover(root)
    if ci_targets:
        targets = set(ci_targets)
    updates = []
    if "swiftpm" in ecosystems:
        updates += plan_swiftpm([o for o in occurrences if o.ecosystem == "swiftpm"],
                                registry, targets)
    if "maven" in ecosystems:
        updates += plan_maven([o for o in occurrences if o.ecosystem == "maven"],
                              registry, targets)
    return updates


# --- Rewriting ----------------------------------------------------------------------------------


class RewriteError(Exception):
    pass


def string_spans(text):
    """(start, end) of the contents of every TOML string literal in `text`, skipping comments."""
    spans, index, length = [], 0, len(text)
    while index < length:
        char = text[index]
        if char == "#":
            newline = text.find("\n", index)
            index = length if newline < 0 else newline
            continue
        if char not in "\"'":
            index += 1
            continue
        quote = text[index:index + 3] if text[index:index + 3] in ('"""', "'''") else char
        start = index + len(quote)
        cursor = start
        while cursor < length:
            if quote[0] == '"' and text[cursor] == "\\":
                cursor += 2
                continue
            if text.startswith(quote, cursor):
                break
            cursor += 1
        spans.append((start, cursor))
        index = cursor + len(quote)
    return spans


def set_at(document, path, value):
    node = document
    for part in path[:-1]:
        node = node[part]
    node[path[-1]] = value


def rewrite(text, changes):
    """Apply (path, old, new) string replacements to TOML `text`, keeping its layout.

    Each change replaces exactly one string literal: the one whose replacement parses to the
    original document with only that value changed. Anything else raises RewriteError."""
    document = tomllib.loads(text)
    for path, old, new in changes:
        if not SAFE_VALUE.match(new):
            raise RewriteError(f"refusing to write {new!r}")
        expected = copy.deepcopy(document)
        set_at(expected, path, new)
        matches = []
        for start, end in string_spans(text):
            if text[start:end] != old:
                continue
            candidate = text[:start] + new + text[end:]
            try:
                if tomllib.loads(candidate) == expected:
                    matches.append(candidate)
            except tomllib.TOMLDecodeError:
                continue
        if len(matches) != 1:
            raise RewriteError(f"{'.'.join(map(str, path))}: {len(matches)} places to change")
        text, document = matches[0], expected
    return text


def rewritten_files(root, update):
    """{path: new text} for every manifest the update changes."""
    by_file = {}
    for bump in update.bumps:
        by_file.setdefault(bump.occurrence.file, []).append(
            (bump.occurrence.path, bump.occurrence.value, bump.new_value))
    return {
        name: rewrite((root / name).read_text(encoding="utf-8"), changes)
        for name, changes in sorted(by_file.items())
    }


# --- Pull requests ------------------------------------------------------------------------------


def body_for(update):
    label = "Release notes" if update.ecosystem == "swiftpm" else "Published version"
    lines = [f"{label} of `{package}`: {link}" for package, link in update.links.items()]
    if lines:
        lines.append("")
    lines += [
        "| Manifest | Declaration | From | To |",
        "|---|---|---|---|",
    ]
    for bump in update.bumps:
        lines.append(f"| `{bump.occurrence.file}` | `{bump.occurrence.declaration}` "
                     f"| `{bump.occurrence.version}` | `{bump.new_version}` |")
    lines.append("")
    if update.uncovered:
        lines += [
            f"No Day.toml in this repository targets {', '.join(update.uncovered)}, so CI may "
            "not build this change. Build one of those targets before merging.",
            "",
        ]
    lines += [
        "The scheduled native dependency check (`daybrite/actions` daydeps.yml) opened this pull "
        "request. A newer release replaces it on this branch. If you close it without merging, "
        "the check skips this version. To stop checking a declaration, write it as a table with "
        "`updates = false`.",
    ]
    return "\n".join(lines) + "\n"


def run(*command, cwd=None, input=None, env=None):
    return subprocess.run(command, cwd=cwd, input=input, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


class GitHub:
    """Branches and pull requests for one checkout, through git and gh."""

    def __init__(self, root):
        self.root = root
        self.base_branch = run("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=root)
        if self.base_branch == "HEAD":
            raise SystemExit("native-deps: the checkout is not on a branch")
        self.base = run("git", "rev-parse", "HEAD", cwd=root)
        self.author_email = os.environ.get("GIT_AUTHOR_EMAIL", "")
        self.labels = None

    def pull_requests(self, branch):
        listed = run("gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "100",
                     "--json", "number,state,title", cwd=self.root)
        return json.loads(listed or "[]")

    def foreign_commits(self, number):
        """Whether anyone other than this check committed to the pull request's branch."""
        listed = run("gh", "pr", "view", str(number), "--json", "commits", cwd=self.root)
        commits = json.loads(listed).get("commits", [])
        return any(author.get("email") != self.author_email
                   for commit in commits for author in commit.get("authors", []))

    def commit(self, files, message):
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
            run("git", "read-tree", self.base, cwd=self.root, env=env)
            for name, text in files.items():
                blob = run("git", "hash-object", "-w", "--stdin", cwd=self.root, input=text)
                staged = run("git", "ls-files", "-s", "--", name, cwd=self.root, env=env)
                mode = staged.split()[0] if staged else "100644"
                run("git", "update-index", "--add", "--cacheinfo", f"{mode},{blob},{name}",
                    cwd=self.root, env=env)
            tree = run("git", "write-tree", cwd=self.root, env=env)
        return run("git", "commit-tree", tree, "-p", self.base, "-m", message, cwd=self.root)

    def push(self, commit, branch):
        run("git", "push", "--force", "origin", f"{commit}:refs/heads/{branch}", cwd=self.root)

    def ensure_labels(self, names):
        """The labels among `names` the repository has, creating the missing ones it can."""
        if self.labels is None:
            listed = run("gh", "label", "list", "--limit", "500", "--json", "name", cwd=self.root)
            self.labels = {label["name"] for label in json.loads(listed or "[]")}
        for name in names:
            if name in self.labels:
                continue
            color, description = LABELS[name]
            try:
                run("gh", "label", "create", name, "--color", color, "--description",
                    description, cwd=self.root)
                self.labels.add(name)
            except subprocess.CalledProcessError as error:
                warning(f"label {name} not created: {error.stderr.strip()}")
        return [name for name in names if name in self.labels]

    def open(self, update, body):
        labels = self.ensure_labels(["dependencies", update.ecosystem])
        command = ["gh", "pr", "create", "--base", self.base_branch, "--head", update.branch,
                   "--title", update.title, "--body-file", "-"]
        for label in labels:
            command += ["--label", label]
        return run(*command, cwd=self.root, input=body)

    def edit(self, number, update, body):
        run("gh", "pr", "edit", str(number), "--title", update.title, "--body-file", "-",
            cwd=self.root, input=body)


def submit(root, update, github):
    """Push the update's branch and open or refresh its pull request. Returns what happened."""
    pulls = github.pull_requests(update.branch)
    same = [pull for pull in pulls if pull["title"] == update.title]
    if any(pull["state"] == "OPEN" for pull in same):
        return "already open"
    if same:
        return f"skipped: #{same[0]['number']} for this version was closed"
    open_pulls = [pull for pull in pulls if pull["state"] == "OPEN"]
    if open_pulls and github.foreign_commits(open_pulls[0]["number"]):
        return f"skipped: #{open_pulls[0]['number']} has commits from someone else"
    files = rewritten_files(root, update)
    body = body_for(update)
    commit = github.commit(files, update.title)
    github.push(commit, update.branch)
    if open_pulls:
        github.edit(open_pulls[0]["number"], update, body)
        return f"replaced #{open_pulls[0]['number']}"
    return f"opened {github.open(update, body)}"


def summarize(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write("\n".join(lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--ecosystem", choices=ECOSYSTEMS + ("all",), default="all")
    parser.add_argument("--targets", default="",
                        help="the Day targets the repository's CI builds, separated by spaces or "
                             "commas, instead of those its Day.toml files name")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the planned updates as JSON and change nothing")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    ecosystems = ECOSYSTEMS if args.ecosystem == "all" else (args.ecosystem,)

    updates = plan(root, ecosystems, ci_targets=args.targets.replace(",", " ").split())
    if args.dry_run:
        for update in updates:
            rewritten_files(root, update)  # the rewrite must succeed for a real run to
        print(json.dumps([update.as_json() for update in updates], indent=2))
        return 0

    github = GitHub(root)
    failed = False
    summary = [f"### Native dependency updates ({', '.join(ecosystems)})", ""]
    for update in updates:
        try:
            outcome = submit(root, update, github)
        except (RewriteError, subprocess.CalledProcessError) as error:
            detail = getattr(error, "stderr", None) or str(error)
            print(f"::error::{update.title}: {detail.strip()}", flush=True)
            outcome, failed = "failed", True
        print(f"{update.title}: {outcome}", flush=True)
        summary.append(f"- {update.title}: {outcome}")
    if not updates:
        summary.append("Every declared version is current.")
        print("native-deps: every declared version is current")
    summarize(summary)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
