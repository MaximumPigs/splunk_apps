"""AppFolderReader: reads one app's folder for the export, read-only and confined to it.

New code, so before it existed these tests failed with an AttributeError.
"""

import base64
import importlib
import io
import json
import os
import sys
import types

import pytest

import easyadmin_core as core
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
    for folder in ("local", "metadata", "lookups", "appserver/static"):
        (app / folder).mkdir(parents=True)
    (app / "local" / "app.conf").write_bytes(b"[ui]\nlabel = x\n")
    (app / "metadata" / "default.meta").write_bytes(b"[]\n")
    (app / "lookups" / "x.csv").write_bytes(b"a\n")
    (app / "appserver" / "static" / "a.js").write_bytes(b"x")
    (app / "README.md").write_bytes(b"r")
    (tmp_path / "etc" / "apps" / "other").mkdir()
    (tmp_path / "outside.txt").write_bytes(b"secret")
    return tmp_path


def read(apps_rest, home, app="demo", **kwargs):
    return {path: (data, mode) for path, data, mode in apps_rest.AppFolderReader(str(home)).read(app, **kwargs)}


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


# ------------------------------------------------ folders= (item 148)
# New argument: before the change these failed with a TypeError.

def test_folders_prunes_everything_else_at_the_top_level(apps_rest, home):
    files = read(apps_rest, home, folders=export.CONFIG_FOLDERS)
    assert set(files) == {"default/app.conf", "local/app.conf", "metadata/default.meta", "lookups/x.csv"}


def test_folders_does_not_read_pruned_files(apps_rest, home, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 100)
    (home / "etc" / "apps" / "demo" / "bin" / "big.bin").write_bytes(b"x" * 500)
    with pytest.raises(EasyAdminError) as caught:
        read(apps_rest, home)
    assert caught.value.status == 413
    assert "default/app.conf" in read(apps_rest, home, folders=export.CONFIG_FOLDERS)


def test_a_symlinked_config_folder_is_still_not_followed(apps_rest, home):
    outside = home / "elsewhere"
    outside.mkdir()
    (outside / "x.txt").write_bytes(b"x")
    app = home / "etc" / "apps" / "demo"
    (app / "lookups" / "x.csv").unlink()
    (app / "lookups").rmdir()
    try:
        os.symlink(str(outside), str(app / "lookups"))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert not [p for p in read(apps_rest, home, folders=export.CONFIG_FOLDERS) if p.startswith("lookups")]


def test_the_gateway_passes_folders_on(apps_rest, home, monkeypatch):
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    gateway = apps_rest.AppsGateway("token")
    names = {p for p, _d, _m in gateway.read_app_files("demo", folders=("metadata",))}
    assert names == {"metadata/default.meta"}


def test_the_gateway_says_when_the_file_it_must_read_cannot_be_read(apps_rest, home, monkeypatch):
    # Item 364: the check after a settings edit must not take an unreadable file for one without the setting.
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    monkeypatch.setattr(apps_rest.conf_rest.conf_core, "MAX_FILE_CHARS", 0)
    gateway = apps_rest.AppsGateway("token")
    assert gateway.read_own_conf("app", "demo", None) == {}
    with pytest.raises(apps_rest.core.GatewayError) as caught:
        gateway.read_own_conf("app", "demo", None, must_read="local")
    assert str(caught.value) == "it is longer than 0 characters"


# ------------------------------------------------ AppsGateway.copy_lookup_file (item 147)
# New code: before it existed these tests failed with an AttributeError.

def _lookup_gateway(apps_rest, monkeypatch, home):
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    gateway = apps_rest.AppsGateway.__new__(apps_rest.AppsGateway)
    posted = []

    def request(path, method="GET", postargs=None, **kwargs):
        # What splunkd would do: the staged file must exist while it is posted.
        posted.append((path, method, dict(postargs), os.path.isfile(postargs["eai:data"])))

    gateway._request = request
    return gateway, posted


@pytest.fixture
def lookup_home(tmp_path):
    lookups = tmp_path / "etc" / "apps" / "a" / "lookups"
    lookups.mkdir(parents=True)
    (lookups / "x.csv").write_bytes(b"n\n1\n")
    (tmp_path / "etc" / "system" / "local").mkdir(parents=True)
    (tmp_path / "etc" / "system" / "local" / "server.conf").write_bytes(b"[general]\n")
    return tmp_path


def test_a_lookup_file_is_staged_posted_and_the_staged_file_removed(apps_rest, monkeypatch, lookup_home):
    gateway, posted = _lookup_gateway(apps_rest, monkeypatch, lookup_home)
    gateway.copy_lookup_file(str(lookup_home / "etc/apps/a/lookups/x.csv"), "nobody", "b", "y.csv")
    path, method, args, existed = posted[0]
    assert (path, method) == ("/servicesNS/nobody/b/data/lookup-table-files", "POST")
    assert args["name"] == "y.csv" and existed
    assert args["eai:data"].startswith(str(lookup_home / "var/run/splunk/lookup_tmp"))
    assert args["eai:data"].endswith("_x.csv")
    assert os.listdir(str(lookup_home / "var/run/splunk/lookup_tmp")) == []


def test_the_staged_file_is_removed_when_splunkd_refuses_it(apps_rest, monkeypatch, lookup_home):
    gateway, posted = _lookup_gateway(apps_rest, monkeypatch, lookup_home)

    def refuse(path, method="GET", postargs=None, **kwargs):
        raise GatewayError("refused", status=400)
    gateway._request = refuse
    with pytest.raises(GatewayError):
        gateway.copy_lookup_file(str(lookup_home / "etc/apps/a/lookups/x.csv"), "nobody", "b", "y.csv")
    assert os.listdir(str(lookup_home / "var/run/splunk/lookup_tmp")) == []


def test_a_link_or_a_path_outside_the_lookups_folders_is_refused(apps_rest, monkeypatch, lookup_home):
    gateway, posted = _lookup_gateway(apps_rest, monkeypatch, lookup_home)
    link = lookup_home / "etc" / "apps" / "a" / "lookups" / "link.csv"
    link.symlink_to(lookup_home / "etc" / "system" / "local" / "server.conf")
    for path in (str(link), str(lookup_home / "etc/system/local/server.conf"), "/etc/passwd", "",
                 str(lookup_home / "etc/apps/a/lookups/missing.csv")):
        with pytest.raises(GatewayError) as caught:
            gateway.copy_lookup_file(path, "nobody", "b", "y.csv")
        assert caught.value.status == 400
    assert posted == []


# ------------------------------------------------- knowledge object exports

@pytest.fixture
def etc(home):
    """``home`` with views, a model, lookups, metadata and a private folder."""
    app = home / "etc" / "apps" / "demo"
    for folder in ("default/data/ui/views", "local/data/ui/views", "local/data/models", "metadata"):
        (app / folder).mkdir(parents=True, exist_ok=True)
    (app / "default/data/ui/views/v.xml").write_bytes(b"<d/>")
    (app / "local/data/ui/views/v.xml").write_bytes(b"<l/>")
    (app / "local/data/models/m.json").write_bytes(b"{}")
    (app / "metadata/local.meta").write_text(u"[views/v]\nowner = admin\n")
    user = home / "etc" / "users" / "alice" / "demo"
    for folder in ("local/data/ui/views", "lookups", "metadata"):
        (user / folder).mkdir(parents=True)
    (user / "local/data/ui/views/pv.xml").write_bytes(b"<u/>")
    (user / "lookups/t.csv").write_bytes(b"a\n")
    (user / "metadata/local.meta").write_text(u"[views/pv]\nowner = alice\n")
    return home


@pytest.fixture
def conf_reader(apps_rest, etc):
    import easyadmin_conf_rest as conf_rest
    return conf_rest.ConfFileReader(str(etc))


def test_read_object_file_returns_each_layer(conf_reader):
    assert conf_reader.read_object_file("demo", None, "views", "v.xml") == {"default": b"<d/>", "local": b"<l/>"}
    assert conf_reader.read_object_file("demo", "alice", "views", "pv.xml") == {"user": b"<u/>"}
    assert conf_reader.read_object_file("demo", None, "models", "m.json") == {"local": b"{}"}


@pytest.mark.parametrize("name", ["../v.xml", "a/b.xml", "nope.xml", "", "v.xml\x00", "..", ".",
                                  "../views/v.xml", "./v.xml"])
def test_a_file_name_that_is_not_in_the_folder_listing_gives_nothing(conf_reader, name):
    assert conf_reader.read_object_file("demo", None, "views", name) == {}


def test_an_unknown_app_user_or_kind_gives_nothing(conf_reader):
    assert conf_reader.read_object_file("other", None, "views", "v.xml") == {}
    assert conf_reader.read_object_file("../apps/demo", None, "views", "v.xml") == {}
    assert conf_reader.read_object_file("demo", "mallory", "views", "pv.xml") == {}
    assert conf_reader.read_object_file("demo", None, "../../bin", "run.sh") == {}
    assert conf_reader.read_lookup_file("demo", "mallory", "t.csv") is None
    assert conf_reader.read_lookup_file("demo", "alice", "../lookups/t.csv") is None


def test_a_symlinked_object_file_is_skipped(conf_reader, etc):
    link = etc / "etc" / "apps" / "demo" / "local" / "data" / "ui" / "views" / "leak.xml"
    try:
        os.symlink(str(etc / "outside.txt"), str(link))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    assert conf_reader.read_object_file("demo", None, "views", "leak.xml") == {}


def test_an_object_file_over_the_cap_is_a_413_not_a_missing_file(conf_reader, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 3)
    with pytest.raises(GatewayError) as caught:
        conf_reader.read_object_file("demo", None, "views", "v.xml")
    assert caught.value.status == 413


def test_the_readers_413_wording_is_the_shared_megabytes(conf_reader, monkeypatch):
    """The conf reader's 413 names the cap through easyadmin_core.megabytes, not a copy of it."""
    import easyadmin_core as core
    monkeypatch.setattr(core, "megabytes", lambda count: "<%d bytes>" % count)
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 3)
    with pytest.raises(GatewayError) as caught:
        conf_reader.read_object_file("demo", None, "views", "v.xml")
    assert str(caught.value) == "The selected files are over the <3 bytes> an export may hold."


def test_the_reader_keeps_one_budget_across_files(conf_reader, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 8)
    conf_reader.read_object_file("demo", None, "views", "v.xml")
    with pytest.raises(GatewayError):
        conf_reader.read_object_file("demo", None, "views", "v.xml")


# _read_listed guards (item 151): existing code, so each test is shown failing
# against a mutation of the guard instead of before a change.

def _symlink(target, link):
    try:
        os.symlink(target, str(link))
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")


def test_a_link_to_a_file_in_the_same_folder_is_skipped(conf_reader, etc):
    views = etc / "etc" / "apps" / "demo" / "local" / "data" / "ui" / "views"
    _symlink("v.xml", views / "alias.xml")
    assert os.path.islink(str(views / "alias.xml"))
    assert conf_reader.read_object_file("demo", None, "views", "alias.xml") == {}


def test_a_folder_that_is_a_link_out_of_etc_is_not_read(conf_reader, etc):
    elsewhere = etc / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "o.xml").write_bytes(b"<o/>")
    views = etc / "etc" / "apps" / "demo" / "local" / "data" / "ui" / "views"
    (views / "v.xml").unlink()
    views.rmdir()
    _symlink(str(elsewhere), views)
    assert os.path.islink(str(views)) and (views / "o.xml").is_file()
    assert conf_reader.read_object_file("demo", None, "views", "o.xml") == {}


def test_a_file_that_exactly_fills_the_budget_is_returned(conf_reader, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 2)
    assert conf_reader.read_lookup_file("demo", None, "x.csv") == b"a\n"


def test_one_byte_over_the_budget_is_a_413_on_the_lookup_path_too(conf_reader, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 1)
    with pytest.raises(GatewayError) as caught:
        conf_reader.read_lookup_file("demo", None, "x.csv")
    assert caught.value.status == 413


def test_each_read_is_bounded_by_what_is_left_of_the_budget(conf_reader, etc, monkeypatch):
    conf_rest = sys.modules["easyadmin_conf_rest"]
    sizes = []
    real_open = io.open

    class Spy(object):
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()

        def read(self, size=-1):
            sizes.append(size)
            return self._handle.read(size)

    # Only the module's own name is replaced, so pytest's file handling is untouched.
    monkeypatch.setattr(conf_rest, "io", types.SimpleNamespace(open=lambda *a, **k: Spy(real_open(*a, **k))))
    (etc / "etc" / "apps" / "demo" / "lookups" / "big.csv").write_bytes(b"z" * 500)
    monkeypatch.setattr(export, "MAX_EXPORT_BYTES", 30)
    assert conf_reader.read_lookup_file("demo", None, "x.csv") == b"a\n"
    with pytest.raises(GatewayError) as caught:
        conf_reader.read_lookup_file("demo", None, "big.csv")
    assert caught.value.status == 413
    assert sizes == [31, 29]


def test_read_lookup_file(conf_reader, etc):
    assert conf_reader.read_lookup_file("demo", None, "x.csv") == b"a\n"
    assert conf_reader.read_lookup_file("demo", "alice", "t.csv") == b"a\n"
    assert conf_reader.read_lookup_file("demo", None, "../default/app.conf") is None
    assert conf_reader.read_lookup_file("demo", None, "t.csv") is None


def test_read_own_meta(conf_reader):
    meta = conf_reader.read_own_meta("demo", None)
    assert set(meta) == {"default", "local"} and "views/v" in meta["local"]
    assert "views/pv" in conf_reader.read_own_meta("demo", "alice")["user"]
    assert conf_reader.read_own_meta("nope", None) == {}


def test_the_gateway_has_the_new_readers(apps_rest, etc, monkeypatch):
    monkeypatch.setenv("SPLUNK_HOME", str(etc))
    gateway = apps_rest.AppsGateway.__new__(apps_rest.AppsGateway)
    assert gateway.read_object_file("demo", None, "views", "v.xml")["local"] == b"<l/>"
    assert gateway.read_lookup_file("demo", None, "x.csv") == b"a\n"
    assert "local" in gateway.read_own_meta("demo", None)


def _answer(apps_rest, monkeypatch, result):
    """AppsHandler.handle's answer when the core returns ``result`` as ``(status, payload)``."""
    monkeypatch.setattr(apps_rest.apps_core, "handle_request", lambda *args, **kwargs: result)
    request = {"method": "GET", "query": [["export", "demo"]], "session": {"user": "admin", "authtoken": "t"}}
    return apps_rest.AppsHandler("", "").handle(json.dumps(request))


def test_a_refused_export_is_json_with_no_download_headers(apps_rest, monkeypatch):
    # The live test checks the same through splunkd; this pins the handler's own answer.
    answer = _answer(apps_rest, monkeypatch, (404, core.error_payload("No app named x.")))
    assert answer["status"] == 404
    assert answer["headers"] == {"Content-Type": "application/json"}
    assert "payload_base64" not in answer
    assert json.loads(answer["payload"])["messages"][0]["text"] == "No app named x."


def test_an_export_is_the_file_itself_with_download_headers(apps_rest, monkeypatch):
    summary = {"filename": "demo-1.0.spl", "bytes": 4, "excluded": []}
    result = core.FileResult("demo-1.0.spl", b"\x1f\x8b\x00\xff", "application/gzip", summary)
    answer = _answer(apps_rest, monkeypatch, (200, result))
    assert answer["status"] == 200 and "payload" not in answer
    assert base64.b64decode(answer["payload_base64"]) == b"\x1f\x8b\x00\xff"
    assert answer["headers"]["Content-Disposition"] == 'attachment; filename="demo-1.0.spl"'
    assert json.loads(answer["headers"]["X-EasyAdmin-Export"])["filename"] == "demo-1.0.spl"


def test_an_export_that_cannot_be_named_is_a_json_refusal(apps_rest, monkeypatch):
    result = core.FileResult("../evil", b"x", "application/gzip", {"bytes": 1})
    answer = _answer(apps_rest, monkeypatch, (200, result))
    assert answer["status"] == 500 and answer["headers"] == {"Content-Type": "application/json"}
    assert "payload_base64" not in answer
    assert json.loads(answer["payload"])["messages"][0]["text"] == "Easy Admin could not name the download."


def test_an_unexpected_error_is_a_json_500_that_tells_nothing_about_the_cause(apps_rest, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("token=secret-value in /opt/splunk/etc/apps")

    monkeypatch.setattr(apps_rest.apps_core, "handle_request", boom)
    request = {"method": "GET", "query": [["export", "demo"]], "session": {"user": "admin", "authtoken": "t"}}
    answer = apps_rest.AppsHandler("", "").handle(json.dumps(request))
    assert answer["status"] == 500 and answer["headers"] == {"Content-Type": "application/json"}
    assert "secret-value" not in answer["payload"] and "/opt/splunk" not in answer["payload"]
    assert json.loads(answer["payload"])["messages"][0]["text"].startswith("Easy Admin hit an unexpected error.")
