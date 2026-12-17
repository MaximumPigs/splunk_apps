"""Plain ``pytest`` must collect without the development instance's ``splk``.

The release workflow runs ``pytest -q`` with no ``--ignore``, and the README tells
developers to run ``pytest``. ``tests/live`` and ``tests/ui`` import ``splk``, which
lives in the development instance and not in this repository, so their conftests
have to keep those directories out of collection unless ``SPLK_LIVE`` or
``SPLK_UI`` is set.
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
