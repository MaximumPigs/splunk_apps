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



def _run_notes_step(tmp_path, monkeypatch, api_vetted, previous_release=True):
    """Run the notes step's own script in a scratch repo and return the notes.

    Only the footer's wording is under test, but it is driven by shell, so the
    script itself runs: a check of the text alone would pass with the branches
    swapped.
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
    git("tag", "demo-v1.0.1")

    script = textwrap.dedent(_step("Build release notes").split("run: |\n", 1)[1])
    env.update(APP="demo", API_VETTED=api_vetted, GITHUB_REF_NAME="demo-v1.0.1",
               GITHUB_SERVER_URL="https://github.com", GITHUB_REPOSITORY="owner/repo")
    r = subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return (tmp_path / "release_notes.md").read_text(encoding="utf-8")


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


@pytest.mark.parametrize("name", ["release.yml", "ci.yml"])
def test_actions_stay_pinned_to_commit_shas(name):
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    for ref in re.findall(r"(?m)^\s*-?\s*uses:\s*(\S+)", text):
        assert re.search(r"@[0-9a-f]{40}$", ref), ref
