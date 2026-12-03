"""AppFolderReader: reads one app's folder for the export, read-only and confined to it.

New code, so before it existed these tests failed with an AttributeError.
"""

import importlib
import os
import sys
import types

import pytest

import easyadmin_export_core as export
from easyadmin_core import EasyAdminError, GatewayError


@pytest.fixture
def apps_rest(monkeypatch):
    """easyadmin_apps_rest with stand-ins for the splunk modules it imports at the top."""
    names = ("easyadmin_apps_rest", "easyadmin_conf_rest", "easyadmin_rest")
    for name in names:
        monkeypatch.delitem(sys.modules, name, raising=False)
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application", "splunk.rest"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["splunk"].__path__ = []
    sys.modules["splunk.persistconn"].__path__ = []
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    module = importlib.import_module("easyadmin_apps_rest")
    yield module
    for name in names:
        sys.modules.pop(name, None)


@pytest.fixture
def home(tmp_path):
    app = tmp_path / "etc" / "apps" / "demo"
    (app / "default").mkdir(parents=True)
    (app / "bin").mkdir()
    (app / "default" / "app.conf").write_bytes(b"[launcher]\nversion = 1\n")
    (app / "bin" / "run.sh").write_bytes(b"#!/bin/sh\n")
    os.chmod(str(app / "bin" / "run.sh"), 0o755)
    (tmp_path / "etc" / "apps" / "other").mkdir()
    (tmp_path / "outside.txt").write_bytes(b"secret")
    return tmp_path


def read(apps_rest, home, app="demo"):
    return {path: (data, mode) for path, data, mode in apps_rest.AppFolderReader(str(home)).read(app)}


def test_reads_every_file_with_a_relative_path_and_its_mode(apps_rest, home):
    files = read(apps_rest, home)
    assert files["default/app.conf"][0] == b"[launcher]\nversion = 1\n"
    assert files["bin/run.sh"][1] & 0o111


def test_a_name_that_is_not_in_the_listing_is_a_404(apps_rest, home):
    for name in ("nope", "..", "../apps/demo", "demo/default", ""):
        with pytest.raises(GatewayError) as caught:
            read(apps_rest, home, name)
        assert caught.value.status == 404


def test_a_symlink_to_a_file_outside_the_app_is_skipped(apps_rest, home):
    link = home / "etc" / "apps" / "demo" / "default" / "leak.txt"
    try:
        os.symlink(str(home / "outside.txt"), str(link))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert "default/leak.txt" not in read(apps_rest, home)


def test_a_symlinked_folder_is_not_followed(apps_rest, home):
    outside = home / "elsewhere"
    outside.mkdir()
    (outside / "x.txt").write_bytes(b"x")
    try:
        os.symlink(str(outside), str(home / "etc" / "apps" / "demo" / "linked"))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert not [p for p in read(apps_rest, home) if p.startswith("linked")]


def test_a_symlink_inside_the_app_is_skipped_too(apps_rest, home):
    try:
        os.symlink("app.conf", str(home / "etc" / "apps" / "demo" / "default" / "alias.conf"))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert "default/alias.conf" not in read(apps_rest, home)


def test_the_byte_cap_stops_the_read(apps_rest, home, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 30)
    (home / "etc" / "apps" / "demo" / "default" / "big.bin").write_bytes(b"x" * 500)
    with pytest.raises(EasyAdminError) as caught:
        read(apps_rest, home)
    assert caught.value.status == 413


def test_the_file_cap_stops_the_read(apps_rest, home, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_FILES", 1)
    with pytest.raises(EasyAdminError) as caught:
        read(apps_rest, home)
    assert caught.value.status == 413


def test_the_gateway_reads_through_the_reader(apps_rest, home, monkeypatch):
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    gateway = apps_rest.AppsGateway("token")
    assert "default/app.conf" in {p for p, _d, _m in gateway.read_app_files("demo")}
