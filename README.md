# daybrite/actions

Build, test, package, and publish [Day](https://daybrite.dev) apps with GitHub Actions.
The `dayapp` workflow runs your app across platforms, captures screenshots, and can publish
GitHub releases, upload to app stores, and deploy a project website. The `daylib` workflow does
the same for a piece or part, and also tests and publishes its crates.

| I want to… | Start here |
|---|---|
| Build an app in CI | [Quick start](#quick-start) |
| Run tests and capture the UI | [Tests and screenshots](#tests-and-screenshots) |
| Distribute a version | [GitHub releases](#github-releases) |
| Upload or submit to a store | [Store uploads](#store-uploads) |
| Host a web app and download page | [Project website](#project-website) |
| Test and publish a piece or part | [Pieces and parts](#pieces-and-parts) |
| Get pull requests for newer Swift packages and Maven artifacts | [Native dependency updates](#native-dependency-updates) |
| Build a flavor or a self-updating app | [Flavors and library releases](#flavors-and-library-releases) |
| Add Day steps to an existing workflow | [Individual actions](#individual-actions) |

## Quick start

Add this to your app repository as `.github/workflows/ci.yml`:

```yaml
name: ci
on:
  push:
    branches: ["**"]
    tags: ["v[0-9]+.[0-9]+.[0-9]+*"]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  app:
    uses: daybrite/actions/.github/workflows/dayapp.yml@v1
    permissions:
      contents: write # Attach packages to GitHub releases on version tags.
    secrets: inherit
    with:
      targets: all
```

`targets: all` reads `[app] targets` from `Day.toml`. You can name a subset instead:
`targets: macos-appkit, linux-gtk, android-material, web-dom`.

By default, the workflow checks formatting, runs `day lint`, builds each target, runs scripts
from `dayscript/*.yaml` (or `scripts/*.yaml`), and packages the app. Each mobile target gets a
phone job and a tablet job. A version tag such as `v1.2.3` also publishes a GitHub release.

The project must build from a fresh checkout. Use registry or Git dependencies for Day;
local paths outside the repository won't exist on the runner. For an app in a subdirectory,
set `project-path: demo`.

The examples below change the calling job's `with:` block unless they show a complete job.
See [dayapp.yml](.github/workflows/dayapp.yml) for every input, default, and signing secret.

### Project names

Before installing toolchains, `dayapp` and `daylib` check repository names, Cargo package
definitions (including nested workspaces), and app names and titles in `Day.toml` and flavor
manifests. The `day-` and `Day-` prefixes are reserved for repositories under `daybrite` and
GitHub forks of those repositories. The `Day-Plan/Day-Plan` repository has an exception for
the exact name `Day-Plan`, including its lowercase Cargo spelling `day-plan`. The
`appfair/day-piece-appfair` repository has one for `day-piece-appfair` and for its demo app's
package, `day-piece-appfair-demo`.
Independent packages and crates should use `dayext-`.
See the [contribution guide](https://daybrite.dev/contributing/) for the naming policy.

The check uses GitHub's fork ancestry, including forks of forks. A `repository` URL in
`Cargo.toml` does not establish an exemption. Dependency declarations and `Cargo.lock` may
refer to Day crates. Files ignored by Git are excluded; projects created by `setup-command`
are checked again immediately after generation, including ignored project sources.
If reserved names are present and GitHub ancestry cannot be verified, the check fails with
instructions to retry. It uses the workflow token's repository metadata access.

## Tests and screenshots

Use Rust tests for application logic and DayScript for interactions with the running app.
Preflight checks run once on Ubuntu before the platform jobs start. Each platform job then
builds the app and runs its scripts on a desktop, simulator, emulator, or browser.

```mermaid
flowchart TD
    checks["Preflight checks"] --> desktop["Desktop jobs"]
    checks --> phone["Phone jobs"]
    checks --> tablet["Tablet jobs"]
    checks --> web["Browser job"]
    desktop & phone & tablet & web --> scripts["DayScript runs in each job"]
    scripts --> reports["DayScript reports"]
    scripts --> shots["Screenshot artifacts"]
```

For example, run Rust tests before checking the UI in light and dark themes, in English and
French:

```yaml
with:
  targets: macos-appkit, ios-uikit, android-material, web-dom
  preflight-checks: fmt clippy test
  scripts: dayscript/walkthrough.yaml
  themes: light dark
  locales: en fr
```

The walkthrough runs four times per device: once for each theme and locale pair. Its
`screenshot:` steps capture the UI. Use `locales: all` to cover every locale the app ships.

Native scripts each launch the app separately. The first scripted launch builds it; later
launches reuse that binary with `--skip-build`, including `scripts-once` runs. This preserves
cold-start checks without repeating Cargo and Xcode builds. Older CLIs without that flag keep
the previous build-per-launch behavior.

| Input | Use it to… |
|---|---|
| `scripts: none` | Build and package without running DayScript. |
| `target-scripts` | Choose scripts per target, such as `web-dom: dayscript/browser.yaml`. |
| `scripts-once` | Run selected scripts once, after the theme/locale runs, in the order listed. Useful for tests that consume saved state. |
| `fast-scripts: false` | Keep decorative animation timing for animation tests. |
| `capture-size: 2880x1800@2` | Set desktop and browser screenshot dimensions. |
| `launch-env: DEMO_DATA=1` | Pass environment variables to each scripted launch. Values cannot contain spaces. |
| `script-setup` | Start a local test service or configure emulator ports before scripts run. |
| `grant-permissions` | Grant device permissions before launch, such as `android-material: camera microphone`. |

### Android Maps key

Apps using Google Maps on Android can pass the optional `DAY_GOOGLE_MAPS_API_KEY` secret
to `dayapp`. It is exposed only to the Android `target-setup` command, where the app can
write an ignored Android resource without printing the value. It is not a signing key;
the build jobs still receive no signing material. The secret is unavailable on fork pull
requests, so apps must explicitly handle that case or require it for map captures.

```yaml
secrets:
  DAY_GOOGLE_MAPS_API_KEY: ${{ secrets.DAY_GOOGLE_MAPS_API_KEY }}
with:
  target-setup: |
    android-material: python3 scripts/configure_google_maps.py
```

### Device profiles

Mobile targets use a portrait phone and a landscape tablet by default. Set `ios-devices`,
`android-devices`, or `harmony-devices` to replace that target's device list:

```yaml
with:
  targets: ios-uikit, android-material
  ios-devices: |
    device=iPhone * Pro Max, orientation=portrait, slug=iphone
    device=iPad Pro 13-inch, orientation=landscape, slug=ipad
  android-devices: |
    device=medium_phone, os=36, orientation=portrait, slug=phone
    device=medium_tablet, os=36, orientation=landscape, slug=tablet
```

On Xcode 27, `ios-xctest-capture: ipad` shares a full-display XCTest capture session across
the scripts in the iPad job. Use `all` to select every iOS device, including a single-device
configuration. The default and older CLIs use simctl.

Each line creates a parallel job. The first device also produces the target's packages;
additional devices produce screenshots and reports. A single line runs just one device.

iOS device names match prefixes and `*` wildcards; omit `os` to use the installed runtime.
Android names must exist in the runner's `avdmanager list device` catalog. HarmonyOS accepts
`phone`, `tablet`, or a pixel size such as `1280x800`; its tablet profile tests a wide layout
while the emulator still identifies as a phone.

### Qt style on Linux

`linux-qt` scripts run in Breeze, the widget style of KDE Plasma, so screenshots show the app
as a KDE user sees it. A runner has no desktop session, and without one Qt draws its fallback
style, Fusion. To run in another style, export `QT_STYLE_OVERRIDE` in that target's setup:

```yaml
with:
  target-setup: |
    linux-qt: echo "QT_STYLE_OVERRIDE=fusion" >> "$GITHUB_ENV"
```

### Results and failures

The run's **Artifacts** include `dist-<target>` packages and `screenshots-<target>` captures.
Additional devices add their slug to the screenshot artifact name. The DayScript summary
shows step outcomes, duration, and sampled memory. Available reports upload even when a job
fails; older Day versions without report support are listed as unavailable.

A failed required build or walkthrough blocks releases, signing, store uploads, and website
deployment. Use **Re-run failed jobs** after addressing the failure. After upgrading the
workflow reference, start a new run or use **Re-run all jobs** to pick up the new workflow.

For exploratory coverage, `optional=true` lets an additional device fail without failing the
run. `tolerate-failures: true` also permits failures in designated coverage work, including
macOS GTK/Qt scripts and HarmonyOS emulator runs. It does not ignore every test failure.

### Which Day version is tested?

#### Distributed apps and samples

An app that ships to users, through the App Fair or an app store, commits `Cargo.lock`. It
follows the release convention in the next section, so each release can be rebuilt from the
same crates.

A sample ignores its lock. Add `/Cargo.lock` to its `.gitignore` and set `day-deps` to
`published`, `main`, or `auto`. Each run then resolves the newest compatible version of every
crate, as a new project's first build does. The `release` and `app` selections require a
committed lock.

A run that resolves its dependencies keeps the lock it built with as the `day-lock` artifact
for 30 days. When a sample's nightly run starts failing, compare that lock with the one from
the last passing run to find the crate that moved.

#### App release dependencies

The app workflow detects the App Fair flavor manifest, `Day-appfair.toml`, in the selected
`project-path`. Other Day apps can opt in with `day-deps: app`. The app's workflow only needs
to declare the events it wants, and can override the standard `fmt test` preflight checks.

| Caller event | Dependencies and CLI |
|---|---|
| Push, pull request or ordinary manual run | Checked-in crates.io lock and matching released Day CLI |
| Schedule | Newest compatible published Day crates and matching released CLI |
| Manual branch run with the caller's boolean `day-main` selected | Day main |
| Tag or release event, including a manual run on a tag | Checked-in crates.io lock and matching released Day CLI |

Tag builds and App Fair submission rebuilds verify the committed graph with
`cargo metadata --locked`. Missing or inconsistent locks, external Git/path crates and source
overrides fail validation. The release validator rejects `resolver.lockfile-path` in Cargo
configuration and `CARGO_RESOLVER_LOCKFILE_PATH` in the environment so the file checked
by Cargo is the one tracked in Git. Keep pre-1.0 Day requirements at `"0.*"` and use paths for first-party
workspace crates. Refresh the lock and test before preparing the release tag.

**Weekly Cargo updates.** New GitHub-enabled Day apps include
`.github/dependabot.yml`. For an existing app, copy the
[Cargo configuration](.github/actions/day-deps/dependabot.yml) to its default branch.
If the repository already has a Cargo entry for the app’s workspace, update its schedule and
groups in place. For a nested workspace, set `directory` to the directory containing its lockfile.
For a sample that ignores `Cargo.lock`, set `versioning-strategy: increase-if-necessary`.
A clean sample build resolves compatible releases automatically. Dependabot proposes manifest
changes when a newer release falls outside the declared range.

For a distributed app, Dependabot checks the committed `Cargo.lock` once a week. It runs on
Monday unless the schedule sets a `day`. With several apps, give each a different day to
spread the pull requests across the week.
Compatible direct and transitive updates go into two lockfile-only PR groups,
`day-crates` for `day-*` crates and `dependencies` for the rest.
[GitHub’s Dependabot configuration guide](https://docs.github.com/en/code-security/concepts/supply-chain-security/about-the-dependabot-yml-file)

**Local Day dependency hooks.** Use Git, Cargo, Python 3.11 or newer and a persistent
checkout of `daybrite/actions`. From the directory containing the app's `Day.toml`,
install the shared hooks once per clone. For a directory of app clones, including
symlinked App Fair apps, use the second command instead.

```sh
python3 /path/to/actions/.github/actions/day-deps/release_lock.py install
python3 /path/to/actions/.github/actions/day-deps/release_lock.py install --apps-in /path/to/daybrite
```

The installer registers `git day-lock` and remembers the app directory. Clones share
the same implementation. Where hooks already exist, Git's configurable hooks run the
Day checks alongside them. Git versions without configurable hooks require chaining
the shared pre-commit and pre-push scripts in the existing hooks directory.

Ordinary commits report the compatible crates.io Day updates Cargo resolved, grouped by
old and new version. The hook checks a temporary copy of the Git index, including
partially staged manifests. Ignored development patches stay out. Each worktree caches
the result for 24 hours, keyed by its staged lock, Cargo manifests and toolchain inputs.
A registry failure or an eight-second Cargo timeout gives an advisory for five minutes.
Samples that intentionally ignore their app lock skip the hook until a lock is staged.

To apply a warning, stage any manifest edits that should take part in resolution, then run
`git day-lock refresh --day-only`. Cargo updates registry `day-*` packages together and
moves other packages only as needed to resolve them. Review and stage the working
`Cargo.lock` yourself. The hook never edits it or stages files.

A staged app version or build-number bump and a new version tag require a fresh check
of the full release graph. Pre-push checks the tagged commit. To refresh all compatible
dependencies before a release, use:

```sh
git day-lock refresh
git diff -- Cargo.lock
git add Cargo.lock
git day-lock check
```

Release and submission CI build with the committed dependency set. An app that also tests
framework main can separately run the `day-deps` action in `release` mode followed by
`cargo check --workspace --locked` on the clean checkout to catch uses of unpublished APIs.

#### Other dependency modes

For callers without the App Fair manifest or an explicit `app` selection, `auto` retains the
development convention. Branch pushes and pull requests test Day main. Schedules, version-tag
pushes and manual runs test published Day crates. The standalone dependency action and library
workflow retain their own defaults. Explicit `published`, `main`, `release`, `locked` and full
Day commit selections are available for development. App release tags always use the strict
release policy when the app convention applies.

To check compatibility with published Day releases nightly, add a schedule under `on:`.
Use `America/New_York` so it stays at the same Eastern time through daylight-saving changes:

```yaml
schedule:
  - cron: "30 1 * * *"
    timezone: America/New_York
```

### Native dependency updates

Dependabot does not see the Swift packages and Maven artifacts a Day crate declares in
`swift-packages` and `gradle-dependencies`. Day generates the `Package.swift` and
`build.gradle` that would name them, and never commits them. The `daydeps` workflow checks
those declarations every night and opens a pull request for each newer release, so CI tests it.
Add it to any app, piece or part that declares them, as `.github/workflows/native-deps.yml`:

```yaml
name: native-deps
on:
  schedule:
    - cron: "15 5 * * *"
      timezone: America/New_York
  workflow_dispatch:

permissions:
  contents: read

jobs:
  native-deps:
    uses: daybrite/actions/.github/workflows/daydeps.yml@v1
    secrets: inherit
```

It reads every `Cargo.toml` under `[package.metadata.day]` and every `Day.toml` (app
extensions) that Git tracks:

| Declaration | Compared with | Changed when |
|---|---|---|
| `swift-packages` entry with `url` and `exact` | The package's Git tags | A newer stable release exists. |
| `swift-packages` entry with `url` and `from` | The package's Git tags | A release has a higher major version. `from` already admits every release before the next major, and CI builds against the newest of them. |
| `gradle-dependencies` coordinate | `maven-metadata.xml` on Google Maven, Maven Central and the table's `gradle-repositories` | A newer stable release exists. A pre-release version also moves to newer pre-releases. |

Local `path` packages, `branch` and `revision` requirements, and dynamic Maven versions such as
`2.+` are not checked. Neither is an entry written as a table with `updates = false`, such as an
artifact whose version must match a Rust crate:

```toml
gradle-dependencies = [{ name = "org.rustls:rustls-platform-verifier:0.2.0", updates = false }]
```

Each Swift package gets one pull request, which changes every table that names it. Maven
artifacts that share a groupId and a current version, such as CameraX's `camera-core` and
`camera-view`, move together in one pull request; every other artifact gets its own. Swift
packages and Maven artifacts never share a pull request. Each runs in its own job, so a
registry outage stops only one of them.

Each pull request has its own branch, `day-deps/swiftpm/<package>` or
`day-deps/maven/<group>[-<artifact>]`. When a newer release comes out while it is open, the
workflow replaces the branch and retitles the pull request. It leaves a branch alone after
someone else commits to it. Close a pull request without merging to skip that version. When no
`Day.toml` in the repository targets `android-material`, `ios-uikit` or `macos-appkit` as
needed, the pull request says CI may not build the change. A repository whose CI builds apps
from elsewhere names the targets it builds with `ci-targets: android-material ios-uikit`.

When the repository's `ci.yml` runs on `push` to every branch, each bump starts both a push
run and a pull request run. Add `"!day-deps/**"` after `"**"` under `push: branches:` so only the
pull request run tests it.

Pull requests opened with the workflow's `GITHUB_TOKEN` start no workflows, so the workflow
pushes and opens them as a GitHub App. It reads the App's Client ID and private key from the
`DAYBRITE_BOT_CLIENT_ID` and `DAYBRITE_BOT_PRIVATE_KEY` secrets. The App needs read and write
access to contents and pull requests. To see what a run would open without the App, run the
workflow with `dry-run: true` in its `with:` block, or run the script from a checkout:

```sh
python3 /path/to/actions/.github/actions/native-deps/native_deps.py --dry-run
```

### Overnight CI scheduling

Daybrite's daily CI starts between 22:00 and 06:00 Eastern to leave the limited macOS runner
pool available for daytime development. Repositories starting with lowercase `day` start on
the hour; `Day` apps start on the half-hour. Other apps use half-hour slots too. Each workflow
runs once per night.
Push, pull-request, and manual triggers are unchanged.

Stagger larger macOS workloads based on recent job durations. Each repository's workflow
defines its schedule.

Scheduled times are requested start times, not reservations. GitHub can delay runs, and long
jobs can overlap later slots. During the spring daylight-saving transition, GitHub advances
schedules in the skipped hour to the next valid time. See GitHub's
[schedule documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).

## GitHub releases

A `vX.Y.Z` tag builds the app and attaches its packages to a GitHub release after all required
builds and walkthroughs pass. Configured signing runs before the packages are published.

```mermaid
flowchart TD
    tag["Version tag"] --> ci["Build, test, and package"]
    ci --> sign["Sign packages when configured"]
    sign --> assets["Collect release assets"]
    assets --> mode{"release-mode"}
    mode -->|publish| latest["Latest release"]
    mode -->|pre-release| preview["Public preview"]
    mode -->|draft| draft["Draft for review"]
```

| `release-mode` | Result |
|---|---|
| `publish` (default) | Publish the release and make it latest. |
| `pre-release` | Publish a preview while latest download URLs keep pointing to the previous release. |
| `draft` | Assemble a draft for someone with repository write access to review and publish. |

For a preview release, add `release-mode: pre-release`. To rebuild the project website when
you later promote it to a release, also add this trigger under `on:`:

```yaml
release:
  types: [released]
```

That promotion run rebuilds and deploys the website; it doesn't upload to stores or assemble
another release. The `github-pages` environment must allow deployments from the tag.

**Release mode only controls the GitHub release.** Configured store uploads still run on the
tag, including for drafts and pre-releases. Set `upload-ios: "false"`, `upload-macos: "false"`,
and `upload-play: "false"` when you want to hold those uploads.

### Release downloads

Package filenames include the target and omit the version, so a latest-download link stays
stable, for example:
`https://github.com/<owner>/<repo>/releases/latest/download/my-app-android-material.aab`.

| Release asset | Contents |
|---|---|
| Platform packages | Installers and archives listed in [Targets](#targets). |
| `screenshots.tar.xz` | All captured screenshots, with a merged index. |
| `screenshots-<target>[-<device>].tar.xz` | Screenshots from one target/device job. |
| `gallery.json`, `storefront.json` | Screenshot index and exported store listing data. |
| `SHA256SUMS` | Checksums for release assets. |
| Package sidecars | Build provenance and software bills of materials for `day rebuild`. |
| `launch.sh`, `launch.ps1` | Launchers for the desktop packages the release includes. |

Extract and verify a screenshot bundle with:

```sh
day screenshot unpack screenshots.tar.xz --out screenshots
```

Desktop launchers let someone try a release without installing a toolchain. They ask before
downloading and running the app:

```sh
curl -fsSL https://github.com/<owner>/<repo>/releases/latest/download/launch.sh | bash
```

On Windows, use:

```powershell
irm https://github.com/<owner>/<repo>/releases/latest/download/launch.ps1 | iex
```

### Signing

Branch and pull request builds use development signing where available; device IPAs are
unsigned. On version tags, supplied certificates and keys enable release signing. A signer
with incomplete credentials fails the release. Build and test jobs do not receive signing keys.

For signed and notarized macOS downloads, set `signing-environment: release-signing` and put the
macOS signing secrets in that GitHub environment. Pass repository signing secrets by name
when calling across organizations. Within one organization or enterprise you can also
use `secrets: inherit`.

To require Android release signing, set `android-certificate-sha256` to the 64 hexadecimal
digits of the publisher certificate's SHA-256 fingerprint. On version tags, preflight
requires an Android signing row. The signer verifies the APK and AAB against that
certificate before uploading either package. Missing packages and invalid signatures
block publication. Leaving the input empty preserves optional signing.

<details>
<summary>Signing and upload secrets</summary>

| Destination | Secrets |
|---|---|
| macOS downloads | `DAY_MACOS_CERT_P12`, `DAY_MACOS_CERT_PASSWORD`, `DAY_SIGN_MACOS_IDENTITY`, `DAY_NOTARY_KEY_ID`, `DAY_NOTARY_ISSUER`, `DAY_NOTARY_KEY_B64` |
| iOS signing | `DAY_APPLE_CERT_P12`, `DAY_APPLE_CERT_PASSWORD`, `DAY_IOS_PROFILE_B64` |
| Mac App Store signing | `DAY_MAS_CERT_P12`, `DAY_MAS_CERT_PASSWORD`, `DAY_MAS_PROFILE_B64` |
| Apple uploads | `DAY_APPLE_TEAM`, `DAY_ASC_KEY_ID`, `DAY_ASC_ISSUER`, `DAY_ASC_KEY_B64` |
| Android signing | `DAY_ANDROID_KEYSTORE_B64`, `DAY_ANDROID_KEY_ALIAS`, `DAY_KS_PASS`, `DAY_KEY_PASS` |
| Google Play uploads | `DAY_PLAY_JSON_KEY` (JSON contents) |
| HarmonyOS signing | `DAY_OHOS_KEYSTORE_B64`, `DAY_OHOS_CERT_B64`, `DAY_OHOS_PROFILE_B64`, `DAY_OHOS_KEY_ALIAS`, `DAY_OHOS_KS_PASS`, `DAY_OHOS_KEY_PASS` |

Apple provisioning profiles can also be issued using the App Store Connect key and team.
The signing action first reuses an active, unexpired App Store profile for the exact bundle
ID, platform, and imported distribution certificate. It verifies the downloaded profile's
team, app identifier, expiration, distribution type, and certificate before signing. If no
matching profile exists, it removes only expired profiles for that bundle and platform named
`<bundle-id> AppStore` (the legacy default) or prefixed with `Day <bundle-id> <profile-type> `.
Valid duplicates, profiles with unknown expiry, and other names are preserved. A replacement
gets a unique name; a bounded conflict retry refreshes the profile list so a concurrent job's
valid replacement can be reused. Certificates are never revoked by this process. A supplied
`apple-profile-b64` continues to take precedence over automatic profile management.
The Mac App Store `.p12` must contain both Apple Distribution and Mac Installer Distribution
identities. When signing an IPA outside its project, pass the absolute path to the app's
entitlements plist as `ios-entitlements` to the [sign-package action](.github/actions/sign-package/action.yml).
An empty plist dictionary requests only Day's signing defaults. Omitting this input lets Day
use the provisioning profile's full set of capabilities when there is no project.

</details>

## Store uploads

On version tags, the workflow can upload iOS, macOS, and Android packages to their stores.
It uses `store/storefront.toml` to generate fastlane lanes, or runs your existing Fastfile.
Uploads auto-enable when the listing or lane and the required upload credentials are present.
The Mac App Store listing must explicitly name `mac-app-store`.

```mermaid
flowchart TD
    passed["Required builds and tests pass"] --> signed["Sign the store package"]
    listing["Store listing and selected screenshots"] --> staged["Validate and stage listing"]
    signed & staged --> lane{"Selected fastlane lane"}
    lane -->|upload| upload["Upload for preparation or testing"]
    lane -->|release| submit["Submit to review or production"]
```

For an app with store listings and signing/upload secrets configured:

```yaml
with:
  targets: ios-uikit, macos-appkit, android-material
  upload-ios: "true"
  upload-macos: "true"
  upload-play: "true"
  ios-upload-lane: ios upload
  macos-upload-lane: mac upload
  play-upload-lane: android upload
```

The `upload-*` inputs are strings: use quoted `"true"` or `"false"`. Enabling an upload without
its signing credentials fails the run.

The generated lanes distinguish uploading a build from submitting it:

| Store | Default lane | To submit |
|---|---|---|
| iOS App Store | `ios upload`: upload without review submission | `ios release`: upload and submit for review |
| Mac App Store | `mac upload`: upload without review submission | `mac release`: upload and submit for review |
| Google Play | `android upload`: draft on the internal track | `android release`: completed release on the production track |

For example, change `ios-upload-lane` to `ios release` when the tag should also submit the app
for review. A custom Fastfile controls its own behavior; it receives the package as `DAY_IPA`,
`DAY_PKG`, or `DAY_AAB`.

### Store screenshots

Uploads leave existing store screenshots alone by default. To replace them with this run's
captures, set `store-screenshots: true` and select screenshot step names in
`store/storefront.toml`:

```toml
[storefront.ios-uikit.apple-app-store.screenshots]
iphone = ["home", { name = "editor", theme = "dark" }]
ipad = ["home", "editor"]

[storefront.android-material.google-play-store.screenshots]
default = ["home", "editor"]
```

Run the scripts in the selected themes and locales. The workflow checks the captures against
[store rules](.github/actions/store-rules/store-rules.toml) before upload. The default mobile
profiles support this flow; Android tablet captures are scaled during staging to meet the store
size requirement. Missing captures or invalid sets fail the upload with a reason.

Automatic screenshot placement requires the generated lanes. If you supply a Fastfile, it must
handle screenshot placement. See the [store listing guide](https://daybrite.dev/docs/store#screenshots)
for listing configuration.

## Project website

Set `deploy-web: true` with `web-dom` in `targets` to host the web app on GitHub Pages.
Add `website/site.toml` to publish a [daysite](https://github.com/daybrite/daysite) project site
with downloads, a screenshot gallery, and the web app:

```toml
# website/site.toml
host = "https://<owner>.github.io/<repo>"
```

Give the calling job Pages permissions:

```yaml
jobs:
  app:
    uses: daybrite/actions/.github/workflows/dayapp.yml@v1
    permissions:
      contents: write
      pages: write
      id-token: write
    secrets: inherit
    with:
      targets: all # Include web-dom in Day.toml.
      deploy-web: true
```

In repository settings, set **Pages → Source → GitHub Actions**. For tag deployments, also
allow your version tags in **Environments → github-pages → Deployment branches and tags**.

```mermaid
flowchart LR
    release["Latest release assets"] --> stable["Release pages"]
    preview["Pending pre-release assets"] --> candidate["Preview pages"]
    build["This run's packages and screenshots"] --> dev["Development pages"]
    stable & candidate & dev --> site["Project site with version picker"]
    site --> pages["GitHub Pages"]
```

Each release page uses that release's packages and screenshots. Development pages use the
current run's artifacts and carry a development notice. A pending pre-release gets a separate
tab. Use `tab-release`, `tab-pre-release`, and `tab-main` to choose which tabs appear.

A site with `development-downloads = "github-actions"` in `website/site.toml` links to the
run’s per-platform ZIPs. Give the calling job `actions: read` to list those artifacts.
Visitors need a GitHub account to download them before expiry.

The project site deploys on default-branch pushes and version tags after the required builds
pass. Without `website/site.toml`, `deploy-web` publishes the bare web app on default-branch
pushes. Set `web-deploy-tag-pattern` to restrict automatic deployment to matching tags.

Use `daysite-version` to pin the template. Themes and other site settings belong in
`website/site.toml`; see the [app website guide](https://daybrite.dev/docs/websites) and
[daysite customization guide](https://github.com/daybrite/daysite/blob/main/docs/customization.md).

If you call `dayapp` twice in one run, set `deploy-website: "false"` on the second call and
let one call own release publication with `release-assets: false` on the other.

## Pieces and parts

Add this to a piece's or part's repository as `.github/workflows/ci.yml`:

```yaml
name: ci
on:
  push:
    branches: ["**"]
    tags: ["v[0-9]+.[0-9]+.[0-9]+*"]
  pull_request:
  workflow_dispatch:
    inputs:
      day-main:
        description: Build against day's main branch instead of the newest release
        type: boolean
        default: false
  schedule:
    - cron: "0 6 * * *"
      timezone: America/New_York

permissions:
  contents: read

jobs:
  ci:
    uses: daybrite/actions/.github/workflows/daylib.yml@v1
    permissions:
      contents: write
      pages: write
      id-token: write
    secrets: inherit
    with:
      day-main: ${{ inputs.day-main || false }}
```

daylib reads what to check from the repository's manifests:

| Job | What it runs |
|---|---|
| `host` | `cargo clippy` and `cargo test` on Linux, macOS, and Windows, plus `cargo clippy --features <toolkit>` on the OS each toolkit feature draws on (`gtk` and `qt` on Linux, `appkit` on macOS, `winui` on Windows), with that toolkit's libraries installed. `cargo fmt --check` runs once. |
| `cross-check` | `cargo clippy --target <triple>` for each of iOS, Android, HarmonyOS, and the web that the demo's `Day.toml` declares, with the matching toolkit feature (`uikit`, `material`, `arkui`, `dom`) when a crate has one. |
| `demo` | The app in `demo/` through dayapp: built, packaged, and run through its dayscripts on every target in its `Day.toml`, released on a version tag. |
| `publish` | On a version tag, the crates to crates.io once `host` and `cross-check` pass. It does not wait for the demo. |

A library without a `demo/Day.toml` skips the demo, and its toolkit features name the targets to
cross-check; with neither, it is checked for every mobile and web target.

Which Day each run builds against depends on the event. A push or pull request builds against the
head of day's `main` and of every other Day repository's default branch. A scheduled run, a
manual run, and a version tag build against the newest releases on crates.io. Run the workflow
by hand with `day-main` checked to build against `main` instead. One run resolves Day once, so
every job builds against the same commit or release.

The other inputs cover what a manifest doesn't say:

| Input | Use |
|---|---|
| `feature-sets` | Extra cargo arguments to lint and test with, one set per line (`--features demo-provider`, `--no-default-features`). |
| `target-packages` | System packages per target (`linux-gtk, linux-qt: gstreamer1.0-libav`), installed for the host, cross-check, and demo jobs of those targets. |
| `targets` | The targets to build and cross-check, instead of all of the demo's. |
| `extra-targets` | Also build and walk through the demo's `macos-gtk` and `macos-qt` targets, which `targets: all` leaves out. |
| `publish`, `publish-paths` | Turn publishing off, or name the workspaces to publish. By default these are `.`, then any directory beside it whose package depends on it by path, such as `gallery`. |
| `scripts`, `target-scripts`, `target-setup`, `script-setup`, `launch-env`, `grant-permissions`, `themes`, `ios-devices`, `android-devices`, `deploy-web`, `preflight-checks` | Passed to dayapp for the demo. The device defaults are one iPhone and one Android phone. |

A repository with checks of its own adds jobs beside `ci`. When those jobs must also gate the
release, set `publish: false` and add a publish job with the longer `needs:`. See
[publish-crates](.github/actions/publish-crates/action.yml) for the steps.

Before the first release, configure each crate's Trusted Publisher on crates.io with this
repository, the workflow file `ci.yml`, and the environment `release`. A crate name crates.io has
never seen needs one release by hand first. Versions come from the manifests; a version already
on crates.io is skipped, so a re-run finishes an interrupted release.

## Flavors and library releases

Build a free, paid, or customer-specific version by adding a `Day-<name>.toml` beside `Day.toml`:

```yaml
with:
  targets: all
  flavors: paid
  release-flavor: paid
  store-flavor: paid
```

`flavors` adds builds alongside the base app. `release-flavor` attaches that flavor's packages
to the GitHub release; `store-flavor` selects its packages and listing for store uploads.
Omit those two inputs to keep the extra builds as CI artifacts. See
[build flavors](https://daybrite.dev/docs/flavors) for the app configuration.

A piece or part publishes its crates through [daylib](#pieces-and-parts). dayapp's
`publish-crates: true` (with `publish-crates-paths`) publishes from inside the app workflow
instead, after every build leg has passed.

For desktop self-updates, `post-pack-command` can stage helper files and update metadata.
`update-signing: true` signs that metadata after platform signing; `macos-update-zip` adds a
signed update archive. Configure `update-public-key`, `update-application-id`, and
`DAY_UPDATE_PRIVATE_KEY` in the signing environment. See the
[workflow inputs](.github/workflows/dayapp.yml) and
[sign-updates action](.github/actions/sign-updates/action.yml) for the metadata requirements.

## Individual actions

Use these actions as steps when you already have a workflow. Each link lists its inputs and
outputs.

| Action | Purpose |
|---|---|
| [check-crate-names](.github/actions/check-crate-names/action.yml) | Enforce reserved project names and reject retired Day crate names and imports. |
| [setup-day-deps](.github/actions/setup-day-deps/action.yml) | Install a target's libraries, SDKs, and optional packaging tools. |
| [setup-day-cli](.github/actions/setup-day-cli/action.yml) | Install a released CLI, build one from Git, or download a run artifact; export `DAY_BIN`. |
| [day-deps](.github/actions/day-deps/action.yml) | Select release, published, main, or locked Day dependencies before Cargo commands. |
| [native-deps](.github/actions/native-deps/action.yml) | Open pull requests for newer Swift packages and Maven artifacts that Day manifests declare. |
| [sign-package](.github/actions/sign-package/action.yml) | Sign an existing iOS, Android, HarmonyOS, or Mac App Store package. |
| [store-upload](.github/actions/store-upload/action.yml) | Stage a listing and run a fastlane lane with a signed package. |
| [publish-crates](.github/actions/publish-crates/action.yml) | Publish workspace crates through Trusted Publishing. |
| [plan-lib](.github/actions/plan-lib/action.yml) | Read a piece's or part's manifests into daylib's host, cross-target, and publish plans. |
| [sign-updates](.github/actions/sign-updates/action.yml) | Sign desktop update metadata. |
| [dayscript-report-summary](.github/actions/dayscript-report-summary/action.yml) | Summarize DayScript reports in the GitHub run. |

For example, run a library's host tests against published Day dependencies:

```yaml
jobs:
  test:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v7
      - uses: dtolnay/rust-toolchain@stable
      - uses: daybrite/actions/.github/actions/day-deps@v1
        with:
          day-deps: published
      - run: cargo test
```

## Targets

| Target | Runner | Packages / test environment |
|---|---|---|
| `macos-appkit` | `xcode-27` | `.dmg`; native desktop |
| `ios-uikit` | `xcode-27` | `.ipa`; iOS Simulator |
| `linux-gtk`, `linux-qt` | `ubuntu-latest` | `.flatpak` and `.appimage`; virtual display |
| `windows-winui` | `windows-latest` | `.msix` and NSIS installer; native desktop |
| `android-material` | `ubuntu-latest` | `.apk` and `.aab`; Android emulator |
| `harmony-arkui` | `ubuntu-latest` | `.hap`; Oniro emulator |
| `web-dom` | `ubuntu-latest` | Web distribution ZIP; headless Chromium |
| `macos-gtk`, `macos-qt` | `xcode-27` | Build and script coverage; packaging unavailable |

Use `target-packages` for extra system dependencies and `target-setup` for commands before a
target builds. `setup-command` is for generating a project during the run; it skips preflight,
dependency resolution, and the clean-checkout check.

Windows runners have no audio endpoint, so scripts that require audio-only playback need a
platform skip. HarmonyOS WebView support and emulator limitations are described in
[setup-harmony-webview](.github/actions/setup-harmony-webview/README.md).

This repository's [validation workflow](.github/workflows/validate.yml) scaffolds a fresh app
and checks the reusable build/package workflow on the primary targets.
