"""Tests for CI's changed-app selection.

The failure that matters is a false "nothing changed": AppInspect would be
skipped for an app that needed it. So every uncertain case must select all.
"""

import functools
import json
import os
import subprocess

import pytest

import changed_apps

APPS = ["alpha", "beta", "gamma"]


@pytest.mark.parametrize(
    "paths, expected",
    [
        # One app's file selects only that app.
        (["apps/alpha/default/app.conf"], ["alpha"]),
        # Several apps, deduplicated and sorted.
        (["apps/gamma/bin/x.py", "apps/alpha/README.md", "apps/gamma/default/a.conf"], ["alpha", "gamma"]),
        # Changes outside apps/ that do not affect packaging select nothing.
        (["README.md", "tools/splk/cli.py", "tests/test_x.py", "scripts/vendor_splunklib.py"], []),
        # A deleted app, or a folder that is not an app, is dropped.
        (["apps/removed/default/app.conf", "apps/README.md"], []),
        # Nothing changed at all.
        ([], []),
    ],
)
def test_select_apps_maps_paths_to_apps(paths, expected):
    assert changed_apps.select_apps(paths, APPS) == expected


@pytest.mark.parametrize("shared", sorted(changed_apps.SHARED_PATHS))
def test_shared_file_selects_every_app(shared):
    assert changed_apps.select_apps(["apps/alpha/x", shared], APPS) == APPS


@pytest.mark.parametrize("path", [".gitattributes", "apps/.gitattributes"])
def test_gitattributes_change_selects_every_app(path):
    # .gitattributes decides the line endings of every file git checks out, and
    # the packager tars those bytes, so it changes every package. One directly
    # in apps/ applies to every app, though as a path it belongs to none.
    assert changed_apps.select_apps([path], APPS) == APPS


@pytest.mark.parametrize("path", [".gitignore", "docs/.gitattributes"])
def test_lookalike_paths_are_not_shared(path):
    # .gitignore decides nothing about tracked bytes, and the match is on the
    # exact repo-root path, not on a basename.
    assert changed_apps.select_apps([path], APPS) == []


def test_release_workflow_is_not_shared():
    # release.yml does not run on PRs, so editing it must not vet every app.
    assert changed_apps.select_apps([".github/workflows/release.yml"], APPS) == []


def test_resolve_all_flag_ignores_diff():
    def boom(base, head):
        raise AssertionError("diff must not run with --all")

    assert changed_apps.resolve("abc", "def", True, APPS, diff=boom) == APPS


@pytest.mark.parametrize("base", ["", changed_apps.NULL_SHA])
def test_resolve_without_base_selects_every_app(base):
    assert changed_apps.resolve(base, "HEAD", False, APPS, diff=None) == APPS


def test_resolve_falls_back_to_all_when_git_fails():
    def fail(base, head):
        raise subprocess.CalledProcessError(128, ["git"], stderr="fatal: bad object")

    assert changed_apps.resolve("abc", "def", False, APPS, diff=fail) == APPS


def test_resolve_uses_diff():
    assert changed_apps.resolve(
        "abc", "def", False, APPS, diff=lambda b, h: ["apps/beta/default/app.conf"]
    ) == ["beta"]


@pytest.fixture(autouse=True)
def _no_inherited_git_config(monkeypatch):
    # Config passed down by a caller's environment would steer the scratch
    # repositories below, and half a set of it makes git exit 128.
    for name in list(os.environ):
        if name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")) or name == "GIT_CONFIG_COUNT":
            monkeypatch.delenv(name)


def _git(repo, *args, **kwargs):
    return subprocess.run(
        ["git", "-C", str(repo)] + list(args), check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs
    ).stdout


def test_git_changed_paths_uses_merge_base(tmp_path):
    """A PR must not inherit changes that landed on main after it branched."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "base.txt").write_text("x", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "base")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "feature.txt").write_text("x", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "feature")
    _git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "main_only.txt").write_text("x", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "main moves on")

    assert changed_apps.git_changed_paths("main", "feature", cwd=str(tmp_path)) == ["apps/feature.txt"]


def _repo_with_a_file_in_alpha(repo):
    """A repository whose feature branch starts from one file in apps/alpha."""
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "apps" / "alpha" / "bin").mkdir(parents=True)
    # Long enough, and unchanged by the move, that git pairs it up as a rename.
    (repo / "apps" / "alpha" / "bin" / "helper.py").write_text("x = 1\n" * 20, encoding="utf-8")
    (repo / ".appinspect.expect.yaml").write_text("# waivers\n" * 20, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")


def _commit(repo):
    _git(repo, "commit", "-q", "-m", "feature")


def _selected(repo):
    diff = functools.partial(changed_apps.git_changed_paths, cwd=str(repo))
    return changed_apps.resolve("main", "feature", False, APPS, diff=diff)


@pytest.mark.parametrize(
    "source, target, expected",
    [
        # The app the file left changed just as much as the one it joined.
        ("apps/alpha/bin/helper.py", "apps/beta/bin/helper.py", ["alpha", "beta"]),
        ("apps/alpha/bin/helper.py", "tests/helper.py", ["alpha"]),
        ("apps/alpha/bin/helper.py", "apps/alpha/bin/renamed.py", ["alpha"]),
        # A shared file moved away no longer does its job for any app.
        (".appinspect.expect.yaml", "docs/waivers.yaml", APPS),
    ],
)
def test_a_moved_file_counts_where_it_left_and_where_it_went(tmp_path, source, target, expected):
    _repo_with_a_file_in_alpha(tmp_path)
    (tmp_path / target).parent.mkdir(parents=True, exist_ok=True)
    _git(tmp_path, "mv", source, target)
    _commit(tmp_path)

    assert _selected(tmp_path) == expected


def test_a_non_ascii_file_name_selects_its_app(tmp_path):
    # Unless asked for NUL separators git quotes such a name, and '"apps/...'
    # belongs to no app.
    _repo_with_a_file_in_alpha(tmp_path)
    (tmp_path / "apps" / "beta" / "bin").mkdir(parents=True)
    (tmp_path / "apps" / "beta" / "bin" / "caf\u00e9 \u65e5\u672c.py").write_text("x", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _commit(tmp_path)

    assert _selected(tmp_path) == ["beta"]


@pytest.mark.skipif(os.name == "nt", reason="file names and arguments are not raw bytes on Windows")
def test_a_file_name_that_is_not_utf8_selects_its_app(tmp_path):
    # Added through the index, so the filesystem never has to accept the name.
    _repo_with_a_file_in_alpha(tmp_path)
    blob = _git(tmp_path, "hash-object", "-w", "--stdin", input=b"x\n").strip()
    _git(tmp_path, "update-index", "-z", "--index-info",
         input=b"100644 " + blob + b"\tapps/beta/bin/caf\xe9.py\0")
    _commit(tmp_path)

    assert _selected(tmp_path) == ["beta"]


@pytest.mark.parametrize(
    "base",
    [
        "no-such-commit",
        # git echoes the argument back, so its message is not UTF-8 either.
        pytest.param("no-such-\udce9", marks=pytest.mark.skipif(os.name == "nt", reason="bytes argument")),
    ],
)
def test_a_range_git_cannot_diff_selects_every_app_and_shows_why(tmp_path, caplog, base):
    _repo_with_a_file_in_alpha(tmp_path)
    diff = functools.partial(changed_apps.git_changed_paths, cwd=str(tmp_path))

    with caplog.at_level("WARNING", logger="changed_apps"):
        assert changed_apps.resolve(base, "feature", False, APPS, diff=diff) == APPS

    warning = caplog.records[-1].getMessage()
    # git's own words as text, not the repr of the bytes it wrote.
    assert "fatal:" in warning
    assert "b'" not in warning and 'b"' not in warning


def test_main_prints_json(monkeypatch, capsys, tmp_path):
    for name in ("one", "two"):
        (tmp_path / name / "default").mkdir(parents=True)
        (tmp_path / name / "default" / "app.conf").write_text("", encoding="utf-8")
    monkeypatch.setattr(changed_apps, "APPS_DIR", str(tmp_path))
    assert changed_apps.main(["--all"]) == 0
    assert json.loads(capsys.readouterr().out) == ["one", "two"]
