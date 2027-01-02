"""Plain ``pytest`` must collect without the development instance's ``splk``.

The README tells developers to run ``pytest``, with no ``--ignore``. ``tests/live``
and ``tests/ui`` import ``splk``, which lives in the development instance and not
in this repository, so their conftests have to keep those directories out of
collection unless ``SPLK_LIVE=1`` or ``SPLK_UI=1`` is set. The CI and release
workflows also leave both directories out by name, with ``--ignore``.
"""

import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _collect(tmp_path, extra_env=None, args=(), collect_only=True):
    """Run ``pytest`` (``--collect-only`` by default) in a subprocess where importing ``splk`` raises.

    A blocker package, rather than only an empty PYTHONPATH, keeps the test
    meaningful on a host where splk is importable (the verify unit stage puts
    the instance's tools/ on the path).
    """
    blocker = tmp_path / "blocker" / "splk"
    blocker.mkdir(parents=True)
    (blocker / "__init__.py").write_text(
        'raise ImportError("splk must not be imported by plain pytest")\n', encoding="utf-8")
    env = dict(os.environ)
    for name in ("SPLK_LIVE", "SPLK_UI", "SPLK_UI_HEADED", "PYTHONPATH", "PYTEST_ADDOPTS"):
        env.pop(name, None)
    env["PYTHONPATH"] = str(tmp_path / "blocker")
    env.update(extra_env or {})
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider"]
        + (["--collect-only"] if collect_only else []) + list(args),
        cwd=REPO_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=300)


def test_plain_pytest_collects_without_splk(tmp_path):
    result = _collect(tmp_path)
    out = result.stdout + result.stderr
    tail = "\n".join(out.splitlines()[-20:])
    assert result.returncode == 0, "plain pytest failed to collect:\n" + tail
    lines = result.stdout.splitlines()
    assert any(line.startswith("tests/test_") for line in lines), tail
    assert not [line for line in lines if line.startswith(("tests/live/", "tests/ui/"))]


def test_live_switch_without_splk_fails_loudly(tmp_path):
    """SPLK_LIVE=1 with no splk is a misconfiguration: it must not be hidden."""
    result = _collect(tmp_path, {"SPLK_LIVE": "1"}, args=("tests/live",))
    assert result.returncode != 0
    assert "splk" in result.stdout + result.stderr


def test_named_live_and_ui_files_are_skipped_without_switch(tmp_path):
    """A live or UI file named on the command line is skipped, never imported.

    pytest collects a file argument despite ``collect_ignore_glob``; importing one
    fails on ``splk`` or on a conftest fixture, with no hint of the switch.
    """
    named = sorted(
        os.path.relpath(os.path.join(root, name), REPO_ROOT).replace(os.sep, "/")
        for sub in ("live", "ui")
        for root, _dirs, files in os.walk(os.path.join(REPO_ROOT, "tests", sub))
        for name in files if name.startswith("test_") and name.endswith(".py"))
    assert any(p.startswith("tests/live/") for p in named), named
    assert any(p.startswith("tests/ui/") for p in named), named
    result = _collect(tmp_path, args=named, collect_only=False)
    out = result.stdout + result.stderr
    tail = "\n".join(out.splitlines()[-20:])
    # 5 is pytest's "no tests collected": every file was skipped whole. An
    # import or fixture error would exit 1 or 2.
    assert result.returncode == 5, "a named live or UI file did not skip cleanly:\n" + tail
    assert "error" not in out.lower(), tail
    assert "%d skipped" % len(named) in out, tail
    for path in named:
        switch = "SPLK_LIVE=1" if path.startswith("tests/live/") else "SPLK_UI=1"
        assert "%s: " % path in out and switch in out, path


# A stand-in for the run's browser in a pytest of its own: the fixture under test is the real one, from
# tests/ui/conftest.py, and only ``web`` is faked. ``contexts`` answers a copy, as Playwright's does.
_FAKE_BROWSER_CONFTEST = """
import runpy

import pytest

_close_other_users = runpy.run_path(%r)["_close_other_users"]
STARTED = []


class Context:
    def __init__(self, browser):
        self.browser = browser

    def close(self):
        self.browser.open.remove(self)


class Browser:
    def __init__(self):
        self.open = []

    @property
    def contexts(self):
        return list(self.open)


class Web:
    def __init__(self):
        self.browser = Browser()
        self.context = self.new_context()

    def new_context(self):
        context = Context(self.browser)
        self.browser.open.append(context)
        return context


@pytest.fixture(scope="session")
def web():
    STARTED.append(Web())
    return STARTED[0]


@pytest.fixture
def started():
    return STARTED
"""

# The tabs are looked at by a test that does not use ``web``: closed only when the next user of the
# browser started, they would still be open there.
_FAKE_BROWSER_TESTS = """
def test_1_without_a_browser(started):
    assert not started, "a browser was started for a test that does not use one"


def test_2_opens_tabs_as_other_users(web):
    web.new_context()
    web.new_context()
    assert len(web.browser.contexts) == 3


def test_3_finds_only_the_owners(started):
    assert started[0].browser.contexts == [started[0].context]


def test_4_fails_with_a_tab_open(web):
    web.new_context()
    raise AssertionError("fails on purpose")


def test_5_finds_only_the_owners(started):
    assert started[0].browser.contexts == [started[0].context]
"""


def test_ui_tabs_opened_as_other_users_are_closed_when_their_test_ends(tmp_path):
    """A UI test's tabs for other users are closed after it, passed or failed, and the owner's is kept.

    The browser lasts for the whole run, so without this each such tab held its memory until the end.
    """
    shared = os.path.join(REPO_ROOT, "tests", "ui", "conftest.py")
    (tmp_path / "conftest.py").write_text(_FAKE_BROWSER_CONFTEST % shared, encoding="utf-8")
    (tmp_path / "test_tabs.py").write_text(_FAKE_BROWSER_TESTS, encoding="utf-8")
    env = dict(os.environ)
    for name in ("SPLK_LIVE", "SPLK_UI", "SPLK_UI_HEADED", "PYTHONPATH", "PYTEST_ADDOPTS"):
        env.pop(name, None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path)],
        cwd=str(tmp_path), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, timeout=300)
    out = result.stdout + result.stderr
    assert "1 failed, 4 passed" in out, out
    assert "fails on purpose" in out, out
