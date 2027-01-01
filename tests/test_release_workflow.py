"""Guards on .github/workflows/release.yml.

The workflow cannot run offline, so these read its text. PyYAML is not a dev
dependency (and CI installs only requirements-dev.txt), so steps are split on
their leading "- " at the steps' indent instead of being parsed.
"""
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"

# git subcommands that need credentials against the remote.
_REMOTE_GIT = (
    "pu" + "sh", "fe" + "tch", "pu" + "ll", "cl" + "one", "re" + "mote",
    "ls-" + "remote", "sub" + "module",
)


def _steps(text):
    """The job's steps, each as its own block of text."""
    body = text.split("\n    steps:\n", 1)[1]
    return re.split(r"(?m)^      - (?=\S)", body)[1:]


def _step(name_fragment):
    found = [s for s in _steps(RELEASE.read_text(encoding="utf-8")) if name_fragment in s]
    assert len(found) == 1, (name_fragment, len(found))
    return found[0]


def test_checkout_does_not_persist_the_write_token():
    # The AppInspect Docker actions mount the workspace; a persisted token
    # would sit in .git/config where their (mutable-tag) image can read it.
    step = _step("actions/checkout@")
    assert re.search(r"(?m)^\s+persist-credentials:\s*false\s*$", step), step


def test_no_step_authenticates_through_git():
    # persist-credentials: false is only safe while nothing needs git auth.
    text = RELEASE.read_text(encoding="utf-8")
    pattern = r"\bgit\s+(" + "|".join(_REMOTE_GIT) + r")\b"
    assert not re.search(pattern, text)


def test_test_step_matches_ci():
    step = _step("Run unit tests")
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    pytest_cmd = "pytest -q --ignore=tests/live --ignore=tests/ui"
    compile_cmd = "python -m compileall -q apps/*/bin scripts"
    assert pytest_cmd in ci and compile_cmd in ci  # the reference still says so
    assert pytest_cmd in step
    assert compile_cmd in step
    assert step.index(compile_cmd) < step.index(pytest_cmd)


def test_notes_footer_does_not_claim_vetting_that_may_have_been_skipped():
    step = _step("Build release notes")
    assert "Validated against Splunk AppInspect cloud checks before publishing" not in step
    # The footer is driven by whether the credentials step enabled the API.
    assert "API_VETTED" in step
    assert "steps.creds.outputs.available" in step
    assert "skipped" in step



def _run_notes_script(tmp_path, monkeypatch, api_vetted="true", previous_release=True,
                      commits=(), failing_git=None):
    """Run the notes step's own script in a scratch repo and return the result.

    It is shell, so the script itself runs: a check of the text alone would
    pass with the branches swapped. ``commits`` are (subject, body) pairs, each
    touching the app, made between the two releases. ``failing_git`` is a git
    subcommand that exits 128 while the script runs.
    """
    # The loop's session exports GIT_CONFIG_COUNT with blank keys, which makes
    # git exit 128 (lesson tests-git-subprocess-inherits-git-config-env).
    for name in list(os.environ):
        if name == "GIT_CONFIG_COUNT" or name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            monkeypatch.delenv(name)
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def git(*args):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert r.returncode == 0, (args, r.stderr)

    app_dir = tmp_path / "apps" / "demo"
    app_dir.mkdir(parents=True)
    (app_dir / "app.conf").write_text("1\n", encoding="utf-8")
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "First version")
    if previous_release:
        git("tag", "demo-v1.0.0")
    (app_dir / "app.conf").write_text("2\n", encoding="utf-8")
    git("commit", "-qam", "Second version")
    for number, (subject, body) in enumerate(commits):
        (app_dir / f"change{number}").write_text("x\n", encoding="utf-8")
        git("add", ".")
        # Verbatim, so a CRLF body reaches the script as it was written.
        git("commit", "-q", "--cleanup=verbatim", "-m", subject, "-m", body)
    git("tag", "demo-v1.0.1")

    script = textwrap.dedent(_step("Build release notes").split("run: |\n", 1)[1])
    env.update(APP="demo", API_VETTED=api_vetted, GITHUB_REF_NAME="demo-v1.0.1",
               GITHUB_SERVER_URL="https://github.com", GITHUB_REPOSITORY="owner/repo")
    if failing_git:
        wrapper = tmp_path / "bin" / "git"
        wrapper.parent.mkdir()
        wrapper.write_text(
            f'#!/bin/sh\n[ "$1" = {failing_git} ] && exit 128\n'
            f'exec "{shutil.which("git")}" "$@"\n',
            encoding="utf-8")
        wrapper.chmod(0o755)
        env["PATH"] = f"{wrapper.parent}{os.pathsep}{env['PATH']}"
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)


def _run_notes_step(tmp_path, monkeypatch, api_vetted="true", **kwargs):
    """The notes the step writes, when it succeeds."""
    r = _run_notes_script(tmp_path, monkeypatch, api_vetted, **kwargs)
    assert r.returncode == 0, r.stderr
    return (tmp_path / "release_notes.md").read_text(encoding="utf-8")


def _changes(notes):
    """The listed changes, without the version bump every scratch repo has."""
    listed = notes.split(":\n\n", 1)[1].split("\n\n[Full diff]", 1)[0].split("\n")
    assert listed[-1] == "- Second version", listed
    return listed[:-1]


_needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("git"),
    reason="runs the workflow's bash step, as the ubuntu runner does",
)


@_needs_shell
def test_notes_say_the_api_vetting_passed_only_when_it_ran(tmp_path, monkeypatch):
    notes = _run_notes_step(tmp_path, monkeypatch, "true")
    assert "- Second version" in notes
    lines = notes.rstrip("\n").splitlines()
    assert lines[-2:] == [
        "Passed the complete Splunk AppInspect check set (local CLI) before publishing.",
        "Passed the AppInspect API (Splunk Cloud) vetting.",
    ]
    assert "skipped" not in notes


@_needs_shell
@pytest.mark.parametrize("available", ["false", ""])
def test_notes_say_the_api_vetting_was_skipped_without_credentials(tmp_path, monkeypatch, available):
    # "" too: anything but the creds step's 'true' must not claim the API ran.
    notes = _run_notes_step(tmp_path, monkeypatch, available, previous_release=False)
    assert notes.startswith("First release of `demo`.")
    assert notes.rstrip("\n").splitlines()[-1] == (
        "AppInspect API (Splunk Cloud) vetting was skipped: no Splunk.com credentials were available."
    )
    assert "Passed the AppInspect API" not in notes


# A batch is squash-merged: a subject cut to fit a title, each item in full in
# the body.
_BATCH_SUBJECT = "demo: 2 items: demo: warn when the rows are off the grid instead of silently fil (#31)"


@_needs_shell
def test_notes_list_every_item_of_a_batch_in_full(tmp_path, monkeypatch):
    body = "\r\n".join([
        "* demo: warn when the rows are off the grid instead of silently filling them (#29)",
        "",
        "* demo: the second item, which the cut subject never names (#30)",
        "",
        "* Address ci on batch 3",
        "",
        "---------",
        "",
        "Co-authored-by: someone <someone@example.invalid>",
    ])
    notes = _run_notes_step(tmp_path, monkeypatch, commits=[(_BATCH_SUBJECT, body)])
    assert _changes(notes) == [
        "- demo: warn when the rows are off the grid instead of silently filling them (#29)",
        "- demo: the second item, which the cut subject never names (#30)",
    ]
    assert b"\r" not in (tmp_path / "release_notes.md").read_bytes()


@_needs_shell
def test_notes_leave_out_other_apps_items_of_a_mixed_batch(tmp_path, monkeypatch):
    body = "\n\n".join([
        "* demo: kept (#1)",
        "* other: another app's (#2)",
        "* demo role page: kept, the id followed by a space (#3)",
        "* demo2: an app whose id this one begins (#4)",
        "* demo-tools: another such id (#5)",
    ])
    notes = _run_notes_step(tmp_path, monkeypatch,
                            commits=[("5 items: demo: kept (#1); other: another app's (#2) (#6)", body)])
    assert _changes(notes) == [
        "- demo: kept (#1)",
        "- demo role page: kept, the id followed by a space (#3)",
    ]


@_needs_shell
def test_notes_keep_the_title_of_a_batch_with_no_line_for_the_app(tmp_path, monkeypatch):
    subject = "3 items: Plain pytest fails to collect (#265)"
    notes = _run_notes_step(tmp_path, monkeypatch, commits=[(subject, "* other: x\n\n* Plain y")])
    assert _changes(notes) == [f"- {subject}"]


@_needs_shell
def test_notes_take_no_lines_from_an_ordinary_commits_body(tmp_path, monkeypatch):
    notes = _run_notes_step(tmp_path, monkeypatch,
                            commits=[("demo: one change (#7)", "* demo: wip\n\n* demo: fix the fix")])
    assert _changes(notes) == ["- demo: one change (#7)"]


@_needs_shell
def test_notes_print_commit_text_as_data(tmp_path, monkeypatch):
    # Titles are outside text in a job that may write to the repository.
    item = r"demo: $(touch pwned) `touch pwned` ${APP} %s %n * \n \c ']; system(\"x\") (#8)"
    notes = _run_notes_step(tmp_path, monkeypatch, commits=[("1 items: cut", f"* {item}")])
    assert _changes(notes) == [f"- {item}"]
    assert not (tmp_path / "pwned").exists()


@_needs_shell
@pytest.mark.parametrize("subcommand", ["tag", "describe", "log", "show"])
def test_notes_step_fails_when_git_cannot_list_the_changes(tmp_path, monkeypatch, subcommand):
    # Carrying on would publish notes saying nothing had changed, or that this
    # is the first release.
    r = _run_notes_script(tmp_path, monkeypatch, failing_git=subcommand)
    assert r.returncode != 0, (tmp_path / "release_notes.md").read_text(encoding="utf-8")


def test_the_release_run_keeps_the_api_vetting_report():
    # The API action saves only this HTML file, and ci.yml keeps it by name.
    name = "AppInspect_response.html"
    assert f"path: {name}\n" in (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    step = _step("actions/upload-artifact@")
    paths = step.split("path: |\n", 1)[1].split("if-no-files-found", 1)[0]
    assert name in [line.strip() for line in paths.split("\n")]
    # A failed vetting is when the report is wanted.
    assert re.search(r"(?m)^\s+if: always\(\)\s*$", step), step


@pytest.mark.parametrize("name", ["release.yml", "ci.yml"])
def test_actions_stay_pinned_to_commit_shas(name):
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    for ref in re.findall(r"(?m)^\s*-?\s*uses:\s*(\S+)", text):
        assert re.search(r"@[0-9a-f]{40}$", ref), ref


def _runs_on(step, event, ref):
    """Whether the step's `if:` holds for a run of this event on this ref.

    Reads only the terms it knows, joined by &&. Anything else fails the test
    rather than being guessed at.
    """
    conditions = re.findall(r"(?m)^        if: (.+)$", step)
    assert len(conditions) == 1, step
    known = {
        "github.event_name == 'push'": event == "push",
        "startsWith(github.ref, 'refs/tags/')": ref.startswith("refs/tags/"),
    }
    terms = [term.strip() for term in conditions[0].split("&&")]
    unknown = [term for term in terms if term not in known]
    assert not unknown, f"teach this test to read {unknown}"
    return all(known[term] for term in terms)


@pytest.mark.parametrize("step_name", ["Build release notes", "Publish GitHub release"])
@pytest.mark.parametrize("event, ref, runs", [
    ("push", "refs/tags/demo-v1.0.1", True),
    # "Use workflow from" offers tags. Such a run packages the app typed in,
    # which need not be the tag's, so it must not reach that tag's release.
    ("workflow_dispatch", "refs/tags/demo-v1.0.1", False),
    ("workflow_dispatch", "refs/heads/main", False),
])
def test_only_a_pushed_tag_publishes(step_name, event, ref, runs):
    assert _runs_on(_step(step_name), event, ref) is runs


def _run_resolve_step(tmp_path, event, ref_name, typed):
    """Run the resolve step's own script where the only app is `demo`."""
    default = tmp_path / "apps" / "demo" / "default"
    default.mkdir(parents=True)
    (default / "app.conf").write_text("", encoding="utf-8")
    script = textwrap.dedent(_step("Resolve app name and version").split("run: |\n", 1)[1])
    output = tmp_path / "github_output"
    env = dict(os.environ, GITHUB_EVENT_NAME=event, GITHUB_REF_NAME=ref_name,
               MANUAL_APP=typed, GITHUB_OUTPUT=str(output))
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    written = output.read_text(encoding="utf-8").splitlines() if output.exists() else []
    return r, written


@_needs_shell
def test_a_pushed_tag_releases_the_tags_app_and_version(tmp_path):
    r, written = _run_resolve_step(tmp_path, "push", "demo-v1.0.1", typed="")
    assert r.returncode == 0, r.stdout + r.stderr
    assert written == ["name=demo", "tag_version=1.0.1"]
    assert r.stdout == "Releasing demo (tag version: 1.0.1)\n"


@_needs_shell
@pytest.mark.parametrize("ref_name, typed, tag_version", [
    ("main", "demo", ""),
    ("other-v1.1.1", "demo", ""),
    # Should the box ever arrive empty, the script takes the app from the tag.
    # Such a run still publishes nothing, so it must not say it does.
    ("demo-v1.0.1", "", "1.0.1"),
])
def test_a_run_by_hand_says_it_is_a_dry_run(tmp_path, ref_name, typed, tag_version):
    r, written = _run_resolve_step(tmp_path, "workflow_dispatch", ref_name, typed)
    assert r.returncode == 0, r.stdout + r.stderr
    assert written == ["name=demo", f"tag_version={tag_version}"]
    assert r.stdout == "Dry run of demo: nothing will be published\n"


@_needs_shell
@pytest.mark.parametrize("event, ref_name, typed, asked_for", [
    ("workflow_dispatch", "main", "nope", "nope"),
    ("workflow_dispatch", "demo-v1.0.1", "nope", "nope"),
    ("push", "nope-v1.0.0", "", "nope-v1.0.0"),
])
def test_an_unknown_app_is_reported_as_it_was_asked_for(tmp_path, event, ref_name, typed, asked_for):
    r, written = _run_resolve_step(tmp_path, event, ref_name, typed)
    assert r.returncode == 1, r.stdout + r.stderr
    assert written == []
    assert r.stdout == f"::error::No app at apps/nope (resolved from '{asked_for}')\n"
