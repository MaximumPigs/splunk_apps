# splunk_apps

A monorepo of Splunk apps, each independently validated, packaged and released.

Every app targets **Splunk Cloud Platform** and is built to pass **AppInspect**
Cloud vetting.

## Apps

| App ID | Splunkbase name | What it does |
| --- | --- | --- |
| [`fillcontinuous`](apps/fillcontinuous/) | MaximumPigs fillcontinuous Add-on | Fills the missing time buckets that `timechart` and `makecontinuous` cannot, across any number of group-by fields. Registers `fillcontinuous` and the alias `fillgaps`. |
| [`easyadmin`](apps/easyadmin/) | MaximumPigs Easy Admin App | Admin pages for bulk-editing settings with the logged-in user's own permissions. Role management: every role's indexes, capabilities, inheritance and other settings in tabbed grids, saved in one submit. User management: every user against every role, with their other settings in a table, saved in one submit. Index management: every index with its type, app, size, event count and event times; six of its settings (retention, total, home and cold size limits, bucket size, hot buckets) changed in bulk, and new indexes created or cloned. App management: every app's knowledge objects in boxes, moved by drag and drop, re-permissioned or deleted in bulk, applied at once; and a btool-style view of which app's setting wins. Recent changes: what was changed through the other pages, newest first: who made each change, on which page, what it was and whether Splunk applied it. |
| [`restcollector`](apps/restcollector/) | MaximumPigs REST API Collector Add-on | A modular input that calls an HTTPS API on a schedule and indexes one event per record, set up on its own pages (Inputs for the collectors, Configuration for accounts and the log level). Accounts for basic, API token, sign-in, OAuth, Google service account and HMAC authentication; pagination, discovery of items to collect, retries, saved state between runs and a test run that indexes nothing. HTTPS only, certificates always verified. |

Splunkbase requires the display name to follow
`(Company | Brand | Author) [solution] (App | Add-on | Connector)`, and to match
`[ui] label` in `app.conf` exactly — so the two columns above differ on purpose.
The app **ID** is unconstrained by that and stays short and lowercase. Change
one of `app.conf` label, `app.manifest` title, or the listing, and change all
three.

## Layout

```
apps/<app>/            one directory per app, named for its app id
  bin/                 command scripts; <app>_core.py holds testable logic
  default/             app.conf and the app's other .conf files; its pages' views
  lib/                 vendored Python dependencies (splunklib)
  metadata/            default.meta
  appserver/           page scripts and styles, in apps with pages
  README/              .conf.spec files, in apps with settings of their own
  static/              app icons
  app.manifest
  README.md
  LICENSE
scripts/               packaging and dependency vendoring
splunkbase/<app>/      listing copy for the app's Splunkbase page
docs/                  longer guides, in no app's package
tests/                 pytest suite covering every app's core logic
tests/live/<app>/      live tests, run against a Splunk target by the development loop
tests/ui/<app>/        browser tests of the apps' pages, run the same way
packages/              the latest .spl of each app, for a manual install
.github/workflows/     CI and release automation
```

[`splunkbase/`](splunkbase/) sits outside `apps/` on purpose: the packager walks
`apps/<app>/` and nothing else, so listing copy cannot end up inside a `.spl`.

[`docs/restcollector-mock-api-walkthrough.md`](docs/restcollector-mock-api-walkthrough.md)
walks through restcollector against the mock API its live tests use: create the accounts,
then one collector per feature. You need the mock's address and credentials, which
are not in this repository.

`apps/<app>/default/app.conf` is what marks a directory as an app: CI discovers
apps by looking for it, so a new app is picked up with no workflow changes.

## Developing

Requires Python 3.9 or later.

```bash
pip install -r requirements-dev.txt
pytest
```

Tests import each app's `bin/` directory directly, the same way Splunk makes a
command's own directory importable. Keep the pure logic in a module with no
`splunklib` import so it stays testable without a Splunk install — see
[`fillcontinuous_core.py`](apps/fillcontinuous/bin/fillcontinuous_core.py) — and
keep the `splunklib` wrapper thin.

Because module names share one namespace across apps, prefix helper modules with
the app name.

### Page-script tests

These load an app's page scripts in a JavaScript engine, against a small stand-in for the
browser, jQuery, RequireJS and Splunk Web, so a slip shows up without a Splunk instance. They
do not judge how a page looks, or how it behaves in a real browser against Splunk: the UI tests
do that.

- **Easy Admin:**
  [`tests/test_easyadmin_page_scripts.py`](tests/test_easyadmin_page_scripts.py) syntax-checks
  every page script, loads the Role, User, Index and App management pages and drives what a
  person does on them
  ([`tests/js/easyadmin_page_harness.js`](tests/js/easyadmin_page_harness.js)). It fails when a
  page throws while loading or is still on "Loading..." (the #155 slip, a call missing its
  argument). The data comes from the real Python cores.
  [`tests/test_easyadmin_common_helpers.py`](tests/test_easyadmin_common_helpers.py) runs the
  helpers the pages share. Recent changes is a Splunk dashboard and is not loaded there:
  [`tests/test_easyadmin_recent_changes.py`](tests/test_easyadmin_recent_changes.py) checks its
  view and script as text.
- **restcollector:**
  [`tests/test_restcollector_page_scripts.py`](tests/test_restcollector_page_scripts.py)
  syntax-checks every page script, loads the Inputs and Configuration pages and drives what a
  person does on them
  ([`tests/js/restcollector_page_harness.js`](tests/js/restcollector_page_harness.js)). The
  collector form, JSON view, saved state panel and test run section of the Inputs page have
  their own `tests/test_restcollector_*_scripts.py` files;
  `tests/test_restcollector_schema.py` and `tests/test_restcollector_test_panel_functions.py`
  run single functions of those scripts.

To run them you need Node.js 18 or later on `PATH`, or the `playwright` Python package, whose
bundled Node is used when there is none. Without either, the tests that need it skip locally
with a message saying so, and fail when `CI` is set. If a page starts using a jQuery method,
selector or DOM method a stand-in lacks, the test fails naming it; add it to that app's
harness. A DOM property it lacks reads as `undefined` instead, with no error of its own.

### Python version policy

Apps must run on **both** Python 3.9 and 3.13, and CI tests both:

- **3.9** is Splunk's LTS runtime, the default, and the fallback on 10.2+.
- **3.13** is the opt-in runtime introduced in Splunk 10.2.

So `commands.conf` declares both settings:

```ini
python.version = python3        # read by Splunk 10.0 and 10.1
python.required = 3.9, 3.13     # read by Splunk 10.2+, picks the highest available
```

Practically, that rules out 3.10+ syntax: no `match` statements, no `X | Y`
annotations. CI byte-compiles every script under 3.9 to catch these before they
reach a search head.

### Vendoring dependencies

Splunk does not provide `splunklib` to apps, so each app bundles its own copy in
`lib/`. The vendored code is committed, so CI and packaging need no network.

```bash
python scripts/vendor_splunklib.py <app>
```

The script also writes `lib/splunk_sdk-<version>.dist-info/` (`METADATA` and
`licenses/LICENSE`, taken from the sdist whose SHA-256 it has verified). The SDK
needs it to make any request: its request function asks `importlib.metadata` for the
`splunk-sdk` version, and without it every call raises `PackageNotFoundError`
inside splunkd. AppInspect reads the SDK's version from it too.

**The `ai/` subpackage is excluded deliberately.** splunk-sdk 3.0.0 declares
`requires_python >= 3.13`, which would break the moment Splunk falls back to its
3.9 LTS runtime. But the only 3.13-only syntax in the SDK — `match` statements —
is confined to `splunklib/ai/`, the LLM integration. Nothing outside it imports
it, and everything else parses cleanly on 3.9. Omitting it keeps the 3.9
runtime; AppInspect's `check_python_sdk_version`, which wants 3.0.0 or later, reads
the version from the dist-info above.

> `lib/` is deliberately **not** in `.gitignore`. The stock GitHub Python
> template ignores it, which would silently ship apps that cannot import
> `splunklib`. If you regenerate `.gitignore`, remove that line again.

## Development loop

Building, vetting, deploying and testing the apps against a live Splunk instance, and the
unattended coding loop that works this repository's issues into pull requests, live outside
this repository, in an instance of
[agentic_development_loop](https://github.com/MaximumPigs/agentic_development_loop)
(branch `instance/splunk_app_dev`). That instance holds the `splk` tool, the coding-agent
rules, the lessons learned and the owner's conventions, so this repository holds only the
apps, their tests, packaging and CI.

The live tests (`tests/live/<app>/`) and browser tests (`tests/ui/<app>/`) belong here but
need that tool and a Splunk instance: they never run in plain `pytest` or CI. Work is
requested by opening an issue on this repository.

## Packaging

```bash
python scripts/package_app.py fillcontinuous          # -> dist/fillcontinuous-1.0.0.spl
python scripts/package_app.py --all --outdir dist
```

The packager excludes `local/`, `local.meta`, caches and editor droppings, and
normalises file modes to `0644`/`0755`. That last part matters on Windows, which
has no Unix permission bits — an archive built there would otherwise carry
whatever mode the filesystem invented, and AppInspect rejects files that are
world-writable or needlessly executable.

It also refuses to build when `[launcher] version` and `[id] version` in
`app.conf` disagree, which AppInspect treats as a failure.

Pass `--source-date-epoch <seconds>` and two builds of the same sources are
byte-identical (`cmp` reports nothing): the tar members and the gzip header carry
that one time, and the header holds no file name. The header can only hold
`0` to `4294967295`, so a value outside that range is refused before anything
is written.

The archive is written as `<name>.spl.partial` and renamed when complete, so a
build that fails or is interrupted leaves no truncated `.spl` behind, and an
earlier build of the same version stays as it was.

## CI

[`ci.yml`](.github/workflows/ci.yml) runs on every pull request and push to
`main`:

1. **discover** — picks the apps this PR or push changed, using
   [`scripts/changed_apps.py`](scripts/changed_apps.py)
2. **test** — pytest on Python 3.9 and 3.13, plus a 3.9 byte-compile of all scripts
   (this includes the Easy Admin and restcollector page-script tests, which use the Node.js
   that the `ubuntu-24.04` runner image ships; there is no `setup-node` step yet, and the tests
   fail rather than skip under CI if Node is ever missing. Pinning one by SHA is a workflow
   change the owner makes, because the loop's push token cannot push workflow files)
3. **package** — builds each selected `.spl`
4. **appinspect** — runs the AppInspect CLI against the built package, with **no
   tag filter**, so every check runs
5. **appinspect-api** — submits the package to Splunk's hosted AppInspect API,
   the authoritative service behind Cloud vetting. Skips with a notice when the
   credentials are absent, so forks and outside contributors are unaffected.

A new push to a pull request cancels that pull request's unfinished run. Each
push to `main` has a concurrency group of its own, so merges made close together
do not cancel each other's runs: a run for `main` compares only its own push, so
the next one would not pick up what a cancelled one had selected.

### Which apps get vetted

Steps 3 to 5 run only for apps with a changed file under `apps/<app>/`, so one
app's PR does not resubmit every other app to AppInspect. A moved or renamed
file counts at both its old and its new path, so the app it left is vetted too,
as long as that app still exists. Every app is vetted instead when:

- the run was started by hand (**Run workflow**, `workflow_dispatch`);
- a shared file changed: `scripts/package_app.py`, `scripts/changed_apps.py`,
  `.github/workflows/ci.yml`, `.gitattributes` or `apps/.gitattributes` (they
  set the line endings of every packaged file) or any `.appinspect*.yaml`
  waiver file;
- there is no usable commit to compare against, such as the first push of a new
  branch or a force push that orphaned the old tip.

When nothing under `apps/` changed (a docs or tooling PR), those steps are
skipped and only the tests run.

### The two AppInspect actions take `app_path` differently

This is worth knowing before you touch either workflow, because both fail
quietly rather than loudly:

| Action | `app_path` must be | Why |
| --- | --- | --- |
| `appinspect-cli-action` | the package **file** | Given a directory it globs and scans only the first entry — pointed at an app source folder it would inspect `README.md` and report a clean pass. |
| `appinspect-api-action` | a **directory** holding exactly one package | Its entrypoint runs `ls $app_path` and appends the result, so a file path resolves to `<file>/<file>` and the upload fails. |

The API action also reads its own expect file,
[`.appinspect_api.expect.yaml`](.appinspect_api.expect.yaml) — a *different*
filename from the CLI action's `.appinspect.expect.yaml`. It is consulted only
when the API reports failures, and at that point the file must exist or the job
fails on the missing file rather than on the actual problem.

### Current status

`easyadmin`, `fillcontinuous` and `restcollector` each pass the full check set
with **0 failures and 0 errors**, and AppInspect returns no manual checks for
any of them. What remains is the warnings below, as AppInspect 4.4.1 gave them,
each expected for the reason beside it. A warning that is not in the table, or
for an app its row does not name, is new: read it before releasing.

| Check | Apps | Why it is expected |
| --- | --- | --- |
| `check_for_python_script_existence` | `easyadmin`, `fillcontinuous`, `restcollector` | A Splunk 8.0 notice about moving from Python 2 to 3, given to any app with Python files. CI tests the apps on Python 3.9 and 3.13. |
| `check_for_updates_disabled` | `easyadmin`, `fillcontinuous`, `restcollector` | `check_for_updates` is left out on purpose, because the apps are for Splunkbase: see [below](#check_for_updates-depends-on-how-the-app-is-distributed). |
| `check_python_sdk_version` | `fillcontinuous`, `restcollector` | Reports the version of the bundled Splunk SDK for Python. Expected while it says "No action required at this time": an outdated SDK is reported under the same name and does need an upgrade. |
| `check_for_splunk_js` | `easyadmin`, `restcollector` | The page scripts use SplunkJS. The message says Splunk is gathering telemetry on apps submitted to AppInspect that use it, and to ignore the warning. That telemetry is about submissions to AppInspect; the apps themselves have none. |
| `check_hostnames_and_ips` | `easyadmin` | Takes the Splunk version `10.6.1.1` in the app's README for a private IP address. Any other address it reports has to be looked at. |
| `check_for_modular_inputs` | `restcollector` | Reports that the app has a modular input, and asks for no action. |
| `check_collections_conf` | `restcollector` | Reports that the app has a KV store collection (`collections.conf`), and asks for no action. |
| `check_for_indexer_synced_configs` | `restcollector` | Splunk Cloud's Victoria does not sync `inputs.conf` to indexers. The input runs on a search head or a heavy forwarder (see [Deployment](apps/restcollector/README.md#deployment)), so indexers do not need the file. |
| `check_custom_conf_replication` | `restcollector` | The app has a conf file of its own (`restcollector_settings.conf`) and no `[shclustering]` stanza in `server.conf` to have a search head cluster replicate it. Left out because the app is not supported in a search head cluster: every member would run the input and index each record once per member (see [Deployment](apps/restcollector/README.md#deployment)). Supporting clusters would mean dealing with this warning. |

Re-check them with the commands below when an app changes. No app version is
given here, as it would go stale with the next release.

### Manual checks and waivers

If a future app does produce checks a human must decide, the CI action fails
unless each is recorded in [`.appinspect.manualcheck.yaml`](.appinspect.manualcheck.yaml)
with a comment. It prints the exact YAML to paste in, under `You can initialize
it with below yaml content`. Copy it in, say what you actually verified, and the
job goes green — nothing gets waived by accident.

[`.appinspect.expect.yaml`](.appinspect.expect.yaml) does the same for accepted
failures, and should stay empty — a Cloud submission must have none. Waivers
there require a comment carrying an `ADDON-<n>` or `APPCERT-<n>` ticket id.

### `check_for_updates` depends on how the app is distributed

The two destinations want opposite settings, and only one of them is checked by
the `cloud` tag:

| Destination | `[package] check_for_updates` |
| --- | --- |
| **Splunkbase** | must **not** be `false`. Leave it absent, which defaults to enabled — Splunkbase serves the update notifications itself, and its uploader rejects the package outright with *"must not be disabled"*. |
| Private app, not on Splunkbase | should be `false`. AppInspect's `check_for_updates_disabled` warns when it is missing. |

Apps here target Splunkbase, so the setting is deliberately absent and the
resulting warning is expected. Do not "fix" that warning by setting it to
`false`; that trades a warning for a rejected upload.

`check_for_updates_disabled` is tagged `private_app`, not `cloud`, so a run
filtered to `cloud` never reports it. CI runs every check, so it shows the
warning, but a warning never fails the job; only Splunkbase's uploader refuses
`false`.

### Running AppInspect locally

```bash
pip install splunk-appinspect
python scripts/package_app.py <app> --outdir dist
splunk-appinspect inspect dist/<app>-<version>.spl --mode test
```

Or the development loop's `inspect` stage, which does both steps and also fails on any
manual check not recorded in `.appinspect.manualcheck.yaml`, as CI does.

Note the absence of `--included-tags`. CI runs the complete set for the same
reason: filtering to `cloud` leaves out six checks (AppInspect 4.4.1 tags 248
of its 254 `cloud`), and one of the six is what let a Splunkbase-rejecting
package through. Splunkbase's own
uploader is stricter still in places, so even a clean full run is necessary
rather than sufficient.

## Releasing

Tags name the app they belong to, so apps version independently:

```bash
git tag fillcontinuous-v1.0.0
git push origin fillcontinuous-v1.0.0
```

[`release.yml`](.github/workflows/release.yml) then runs the same byte-compile and
unit tests as CI (on Python 3.13 only; CI has already run both versions on the
tagged commit), builds the package, runs the AppInspect CLI, and publishes a GitHub release with the
`.spl` attached.

A run started by hand (**Run workflow**, `workflow_dispatch`) is a dry run: it
tests, builds and vets the app you type in, but writes no release notes and
publishes nothing, whether you start it on a branch or a tag. It does not
compare the app's version with a tag. **One exception:** GitHub runs the copy of
`release.yml` held by the branch or tag you choose, and a tag on a commit from
before this rule holds an older copy that does publish. The tags
`fillcontinuous-v1.0.0`, `fillcontinuous-v1.1.0` and `fillcontinuous-v1.1.1` are
such tags: do not start a run by hand on one of them.

Two details exist because a monorepo breaks the usual assumptions:

- **The tag version must match `app.conf`.** The workflow passes the version
  from the tag to the packager as `--expect-version`, which refuses to build on
  a mismatch. Otherwise tagging `v1.0.1` while `app.conf` still said `1.0.0`
  would publish a `1.0.0` package under a `1.0.1` release, with nothing to
  flag it.
- **Release notes are scoped to the app.** GitHub's `generate_release_notes`
  diffs against the previous release of *any* app, so releasing app B after app
  A would list app A's commits. The workflow instead resolves the previous
  `<app>-v*` tag and logs only commits touching `apps/<app>/`. A batch is
  squash-merged under a title too short for its items, so a commit titled
  `N items: ...` or `<app>: N items: ...` is listed item by item from the `* `
  lines of its message: only those that start with this app's id, or the title
  when none does.

It also runs the **AppInspect API** vetting, using the repository secrets
`SPLUNK_COM_USERNAME` and `SPLUNK_COM_PASSWORD`. Without them the step is
skipped with a warning rather than failing the release. The release notes end
with what actually ran: the complete local AppInspect check set, and either the
API vetting or a line saying it was skipped for want of credentials. The run's
`<app>-appinspect-reports` artifact is set up to hold the CLI's JSON report and,
when the API step ran, its `AppInspect_response.html`, even if a vetting failed.

Since the API vetting also runs on every pull request, a release should hold no
surprises. If the API's rate limits or runtime become a nuisance as the repo
grows, drop the `appinspect-api` job from `ci.yml` and rely on the release
workflow alone.

## Adding an app

1. Create `apps/<name>/` with `default/app.conf` (`[id] name` must equal the
   directory name, and `[launcher] version` must match `[id] version`).
2. Add `default/commands.conf` (or inputs, etc.) with both Python settings.
3. Add `metadata/default.meta`, `app.manifest`, `README.md` and `LICENSE`.
4. Put testable logic in `bin/<name>_core.py` and add tests under `tests/`.
5. Vendor dependencies: `python scripts/vendor_splunklib.py <name>`.

CI picks it up automatically.

## Supply chain

**Actions are pinned to commit SHAs**, with the version in a trailing comment.
Tags are mutable, and `release.yml` runs with `contents: write` and the
Splunk.com credentials, so a moved tag would be a direct path to both. To bump
one, resolve the new SHA rather than editing the tag:

```bash
gh api repos/actions/checkout/commits/v7 --jq .sha
```

Two honest limits on how far that protects us:

- **The Splunk AppInspect actions are Docker actions.** Pinning the action ref
  fixes `action.yml`, but that file refers to its image by tag
  (`ghcr.io/splunk/appinspect-cli-action/appinspect-cli-action:v2.15.0`), and an
  image tag is mutable too. Pinning the ref is still worth doing; it just does
  not pin the container.
  Because those containers get the workspace mounted, `release.yml` checks out
  with `persist-credentials: false`: its `contents: write` token is never
  written to `.git/config` where an image could read it.
- **The AppInspect API action handles the credential loosely.** Its entrypoint
  echoes it and passes it in `argv` to `python3 /main.py <user> <pass> …`.
  GitHub masks registered secrets in logs and the runner is ephemeral, so
  exposure is limited — but prefer a Splunk.com account used only for app
  vetting, rather than one with wider access.

**The vendored SDK is verified.** `vendor_splunklib.py` checks the SHA-256 that
PyPI publishes alongside the download, because that code is committed and then
ships inside every app. The development loop's `splk` tool does the same
for axe-core, which its accessibility audit injects into pages, with the npm
registry's SHA-512; that code lives in the loop's repository, not here, and
nothing from axe-core ships in an app.

## AI assistance

Content in this repository — app code, tests, packaging scripts, CI workflows
and documentation — was produced with the help of an AI coding assistant, then
reviewed, tested and published by the author.

Everything here has been exercised rather than taken on trust: the test suite
runs on both supported Python versions, packages are validated against Splunk's
AppInspect API, and the search commands have been run against a live Splunk
instance. Treat it as you would any third-party code — read it before you run it
on anything that matters.

## Author

[MaximumPigs](https://github.com/maximumpigs)

## Licence

Apache 2.0. See [LICENSE](LICENSE).
