"""Unit tests for easyadmin_objects_export_core: exporting selected knowledge objects as .conf files.

splunkd and the file reader are replaced by FakeGateway, which lists the
objects it is given and returns the file layers set per (conf, app, user).
"""

import io
import json
import re
import zipfile

import pytest

import easyadmin_apps_core as apps
import easyadmin_conf_core as conf_core
import easyadmin_core as core
import easyadmin_export_core as export_core
import easyadmin_objects_export_core as oexp
from easyadmin_core import EasyAdminError, GatewayError

from test_easyadmin_apps_core import entry

PROPS_ENTRY = {"stanza": "mysource", "attribute": "EXTRACT-a", "value": "(?<a>x)"}


class FakeGateway(object):
    def __init__(self, objects=(), confs=None, files=None, lookups=None, metas=None,
                 capabilities=("admin_all_objects",)):
        self.capabilities = list(capabilities)
        self.objects = list(objects)          # (type_id, entry)
        self.confs = confs or {}              # (conf, app, user) -> {layer: text}
        self.files = files or {}              # (app, user, kind, filename) -> {layer: bytes}
        self.lookups = lookups or {}          # (app, user, name) -> bytes
        self.metas = metas or {}              # (app, user) -> {layer: text}
        self.calls = []

    def caller_capabilities(self):
        self.calls.append(("caps",))
        return list(self.capabilities)

    def _list(self, endpoint):
        self.calls.append(("list", endpoint))
        return [item for type_id, item in self.objects if apps.TYPES[type_id]["endpoint"] == endpoint]

    def list_objects(self, endpoint):
        return self._list(endpoint)

    def list_objects_full(self, endpoint):
        return self._list(endpoint)

    def read_own_conf(self, conf, app, user):
        self.calls.append(("conf", conf, app, user))
        return dict(self.confs.get((conf, app, user), {}))

    def read_object_file(self, app, user, kind, filename):
        self.calls.append(("file", app, user, kind, filename))
        return dict(self.files.get((app, user, kind, filename), {}))

    def read_lookup_file(self, app, user, name):
        self.calls.append(("lookup", app, user, name))
        return self.lookups.get((app, user, name))

    def read_own_meta(self, app, user):
        self.calls.append(("meta", app, user))
        return dict(self.metas.get((app, user), {}))


def macro(name, app="search", **kw):
    return ("macro", entry("macro", name, app, content={"definition": "x"}, **kw))


def refs(*objects):
    return [{"type": t, "ns": apps.namespace_of(e["id"])[0], "app": apps.namespace_of(e["id"])[1],
             "name": e["name"]} for t, e in objects]


def run(gateway, objects, mode="local", files="bundle", permissions=False, user="admin"):
    document = {"export_objects": refs(*objects), "mode": mode, "files": files, "permissions": permissions}
    result = oexp.export_objects(gateway, document, user)
    assert isinstance(result, core.FileResult) and result.content_type == "application/zip"
    assert "data" not in result.summary and result.filename == result.summary["filename"]
    archive = zipfile.ZipFile(io.BytesIO(result.data))
    return result.summary, {name: archive.read(name) for name in archive.namelist()}


def conf_of(files, path):
    return dict(conf_core.parse_conf(files[path].decode("utf-8")))


# ------------------------------------------------------------------ routing

def test_post_with_export_objects_returns_a_zip_not_an_apply():
    objects = [macro("m1")]
    gateway = FakeGateway(objects, confs={("macros", "search", None): {"local": "[m1]\ndefinition = x\n"}})
    body = json.dumps({"export_objects": refs(*objects), "mode": "local", "files": "bundle", "permissions": False})
    status, payload = apps.handle_request("POST", body, {}, gateway, "admin")
    assert status == 200 and payload.filename == "search-knowledge-objects.zip"
    names = zipfile.ZipFile(io.BytesIO(payload.data)).namelist()
    assert names == ["search/local/macros.conf"]


# --------------------------------------------------------------------- gate

def test_refused_without_admin_all_objects_and_nothing_is_read():
    gateway = FakeGateway([macro("m1")], capabilities=("edit_local_apps",))
    with pytest.raises(EasyAdminError) as caught:
        run(gateway, [macro("m1")])
    assert caught.value.status == 403
    assert [c[0] for c in gateway.calls] == ["caps"]


# ----------------------------------------------------------------- request

@pytest.mark.parametrize("document", [
    {"export_objects": "x"},
    {"export_objects": []},
    {"export_objects": [{"type": "nope", "ns": "nobody", "app": "a", "name": "n"}]},
    {"export_objects": [{"type": "macro", "ns": "nobody", "app": "a", "name": "n"}], "mode": "all"},
    {"export_objects": [{"type": "macro", "ns": "nobody", "app": "a", "name": "n"}], "files": "many"},
    {"export_objects": [{"type": "macro", "ns": "nobody", "app": "a", "name": "n"}], "permissions": "yes"},
])
def test_bad_requests_are_400(document):
    with pytest.raises(EasyAdminError) as caught:
        oexp.parse_export_request(document)
    assert caught.value.status == 400


def test_more_than_the_cap_is_400():
    one = {"type": "macro", "ns": "nobody", "app": "a", "name": "n%d"}
    items = [dict(one, name="n%d" % i) for i in range(oexp.MAX_EXPORT_OBJECTS + 1)]
    with pytest.raises(EasyAdminError) as caught:
        oexp.parse_export_request({"export_objects": items})
    assert caught.value.status == 400


def test_defaults_and_duplicates():
    one = {"type": "macro", "ns": "nobody", "app": "a", "name": "n"}
    objects, mode, files, permissions = oexp.parse_export_request({"export_objects": [one, dict(one)]})
    assert len(objects) == 1 and (mode, files, permissions) == ("local", "bundle", False)


def test_every_object_type_has_an_export_rule():
    assert set(oexp.RULES) == set(apps.TYPES)


# -------------------------------------------------------------- stanza types

def test_local_only_writes_the_local_keys_of_the_objects_stanza_only():
    gateway = FakeGateway([macro("m1"), macro("m2")], confs={("macros", "search", None): {
        "default": "[default]\niseval = 0\n[m1]\ndefinition = shipped\nargs = a\n[m2]\ndefinition = d\n",
        "local": "[m1]\ndefinition = mine\n[other]\ndefinition = z\n"}})
    result, files = run(gateway, [macro("m1")])
    assert list(files) == ["search/local/macros.conf"]
    assert conf_of(files, "search/local/macros.conf") == {"m1": {"definition": "mine"}}
    assert result["from_default"] == [] and result["not_exported"] == []


def test_local_only_with_nothing_local_exports_default_and_says_so():
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {"default": "[m1]\ndefinition = shipped\n"}})
    result, files = run(gateway, [macro("m1")])
    assert conf_of(files, "search/default/macros.conf") == {"m1": {"definition": "shipped"}}
    assert result["from_default"] == [{"type": "macro", "name": "m1", "app": "search"}]


def test_merged_overlays_local_on_default_in_the_default_folder_without_inherited_defaults():
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {
        "default": "[default]\niseval = 0\n[m1]\ndefinition = shipped\nargs = a\n",
        "local": "[m1]\ndefinition = mine\n"}})
    result, files = run(gateway, [macro("m1")], mode="merged")
    assert list(files) == ["search/default/macros.conf"]
    assert conf_of(files, "search/default/macros.conf") == {"m1": {"definition": "mine", "args": "a"}}
    assert result["from_default"] == []


def test_a_private_object_goes_under_users_and_user_wins_when_merged():
    obj = macro("mine", owner="alice", sharing="user")
    gateway = FakeGateway([obj], confs={("macros", "search", "alice"): {
        "default": "[mine]\nargs = a\n", "local": "[mine]\ndefinition = app\n", "user": "[mine]\ndefinition = user\n"}})
    _result, files = run(gateway, [obj], mode="merged")
    assert conf_of(files, "users/alice/search/local/macros.conf") == {"mine": {"args": "a", "definition": "user"}}
    _result, files = run(gateway, [obj], mode="local")
    assert conf_of(files, "users/alice/search/local/macros.conf") == {"mine": {"definition": "user"}}


def test_a_system_object_goes_under_system():
    obj = macro("m1", app="system")
    gateway = FakeGateway([obj], confs={("macros", "system", None): {"local": "[m1]\ndefinition = x\n"}})
    _result, files = run(gateway, [obj])
    assert list(files) == ["system/local/macros.conf"]


def test_bundle_puts_objects_of_one_file_together_and_each_splits_them():
    gateway = FakeGateway([macro("a"), macro("b")], confs={("macros", "search", None): {
        "local": "[a]\ndefinition = 1\n[b]\ndefinition = 2\n"}})
    _result, files = run(gateway, [macro("b"), macro("a")])
    assert list(files) == ["search/local/macros.conf"]
    assert [name for name, _ in conf_core.parse_conf(files["search/local/macros.conf"].decode())] == ["a", "b"]
    _result, files = run(gateway, [macro("a"), macro("b")], files="each")
    assert sorted(files) == ["search/local/macros_a.conf", "search/local/macros_b.conf"]
    assert conf_of(files, "search/local/macros_a.conf") == {"a": {"definition": "1"}}


def test_one_file_per_object_names_never_clash():
    names = ["a b", "a_b", "A", "a"]
    gateway = FakeGateway([macro(n) for n in names], confs={("macros", "search", None): {
        "local": "".join("[%s]\ndefinition = 1\n" % n for n in names)}})
    _result, files = run(gateway, [macro(n) for n in names], files="each")
    assert len(files) == 4 and len({n.lower() for n in files}) == 4
    assert all(n.startswith("search/local/macros_") and n.endswith(".conf") for n in files)


@pytest.mark.parametrize("app,expected", [
    ("search", "search-knowledge-objects.zip"),
    ("my app", "knowledge-objects.zip"),
    ("-x", "knowledge-objects.zip"),
    ("a" * 200, "knowledge-objects.zip"),
])
def test_the_download_name_is_always_one_the_file_response_accepts(app, expected):
    # Review of item 174: the app name comes from splunkd's listing, not from a check of ours, so a name
    # the Content-Disposition check would refuse falls back to the plain name instead of failing the export.
    name = oexp._filename([("macro", "nobody", app, "m")])
    assert name == expected
    core.file_response(core.FileResult(name, b"PK", "application/zip", {"filename": name}))


def test_a_long_or_odd_name_is_made_safe_in_the_file_name():
    name = "../" + "x" * 300
    gateway = FakeGateway([macro(name)], confs={("macros", "search", None): {"local": "[%s]\ndefinition = 1\n" % name}})
    _result, files = run(gateway, [macro(name)], files="each")
    (path,) = files
    assert ".." not in path.split("/") and len(path.split("/")[-1]) <= len("macros_") + 100 + len(".conf")


def test_a_stanza_selected_twice_is_written_once():
    t = ("transform", entry("transform", "x", "search", content={}))
    d = ("lookupdef", entry("lookupdef", "x", "search", content={}))
    gateway = FakeGateway([t, d], confs={("transforms", "search", None): {"local": "[x]\nfilename = f.csv\n"}})
    _result, files = run(gateway, [t, d], files="each")
    assert list(files) == ["search/local/transforms_x.conf"]


def test_a_multi_line_search_survives_the_round_trip():
    search = "index=a\n| stats count \\\n by x"
    obj = ("savedsearch", entry("savedsearch", "r", "search", content={"search": "x"}))
    gateway = FakeGateway([obj], confs={("savedsearches", "search", None): {
        "local": "[r]\nsearch = index=a\\\n| stats count \\\\\\\n by x\n"}})
    _result, files = run(gateway, [obj])
    again = conf_of(files, "search/local/savedsearches.conf")
    original = dict(conf_core.parse_conf(gateway.confs[("savedsearches", "search", None)]["local"]))
    assert again == original


# --------------------------------------------------------------------- props

def props(attribute, stanza="mysource", type_id="extraction", extra=None):
    content = {"stanza": stanza, "attribute": attribute}
    content.update(extra or {})
    return (type_id, entry(type_id, "%s : %s" % (stanza, attribute), "search", content=content))


PROPS_LOCAL = ("[mysource]\nEXTRACT-a = (?<a>x)\nEXTRACT-b = (?<b>y)\nEXTRACT-c = (?<c>z)\nTRANSFORMS = t\n")


def test_props_objects_of_one_stanza_bundle_into_one_stanza_with_only_their_lines():
    a, b = props("EXTRACT-a"), props("EXTRACT-b")
    gateway = FakeGateway([a, b], confs={("props", "search", None): {"local": PROPS_LOCAL}})
    _result, files = run(gateway, [a, b])
    assert conf_of(files, "search/local/props.conf") == {"mysource": {"EXTRACT-a": "(?<a>x)", "EXTRACT-b": "(?<b>y)"}}
    _result, files = run(gateway, [a, b], files="each")
    assert len(files) == 2
    assert all(len(conf_of(files, path)["mysource"]) == 1 for path in files)


def test_props_local_fallback_is_per_line():
    a = props("EXTRACT-a")
    gateway = FakeGateway([a], confs={("props", "search", None): {
        "default": "[mysource]\nEXTRACT-a = (?<a>x)\nEXTRACT-b = q\n", "local": "[mysource]\nEXTRACT-b = mine\n"}})
    result, files = run(gateway, [a])
    assert conf_of(files, "search/default/props.conf") == {"mysource": {"EXTRACT-a": "(?<a>x)"}}
    assert len(result["from_default"]) == 1


def test_a_source_type_rename_without_an_attribute_exports_the_rename_line():
    obj = ("sourcetyperename", entry("sourcetyperename", "old", "search", content={"stanza": "old", "value": "new"}))
    gateway = FakeGateway([obj], confs={("props", "search", None): {"local": "[old]\nrename = new\nTRUNCATE = 1\n"}})
    _result, files = run(gateway, [obj])
    assert conf_of(files, "search/local/props.conf") == {"old": {"rename": "new"}}


# --------------------------------------------------------------------- files

def view(name="v", **kw):
    return ("view", entry("view", name, "search", content={"eai:data": "<view/>"}, **kw))


def test_a_view_is_its_local_xml_or_the_default_xml_with_a_warning():
    key = ("search", None, "views", "v.xml")
    gateway = FakeGateway([view()], files={key: {"default": b"<d/>", "local": b"<l/>"}})
    result, files = run(gateway, [view()])
    assert files == {"search/local/data/ui/views/v.xml": b"<l/>"} and result["from_default"] == []
    gateway = FakeGateway([view()], files={key: {"default": b"<d/>"}})
    result, files = run(gateway, [view()])
    assert files == {"search/default/data/ui/views/v.xml": b"<d/>"} and len(result["from_default"]) == 1


def test_a_merged_view_takes_the_highest_layer_into_default():
    key = ("search", None, "views", "v.xml")
    gateway = FakeGateway([view()], files={key: {"default": b"<d/>", "local": b"<l/>"}})
    _result, files = run(gateway, [view()], mode="merged")
    assert files == {"search/default/data/ui/views/v.xml": b"<l/>"}


def test_nav_and_panel_files_use_their_own_folders():
    nav = ("nav", entry("nav", "default", "search", content={}))
    panel = ("panel", entry("panel", "p", "search", content={}))
    gateway = FakeGateway([nav, panel], files={("search", None, "nav", "default.xml"): {"local": b"<nav/>"},
                                               ("search", None, "panels", "p.xml"): {"local": b"<panel/>"}})
    _result, files = run(gateway, [nav, panel])
    assert sorted(files) == ["search/local/data/ui/nav/default.xml", "search/local/data/ui/panels/p.xml"]


def test_a_data_model_is_its_stanza_and_its_json():
    obj = ("datamodel", entry("datamodel", "dm", "search", content={}))
    gateway = FakeGateway([obj], confs={("datamodels", "search", None): {"local": "[dm]\nacceleration = 0\n"}},
                          files={("search", None, "models", "dm.json"): {"local": b"{}"}})
    _result, files = run(gateway, [obj])
    assert sorted(files) == ["search/local/data/models/dm.json", "search/local/datamodels.conf"]


def test_a_lookup_file_goes_to_lookups():
    obj = ("lookupfile", entry("lookupfile", "t.csv", "search", content={}))
    gateway = FakeGateway([obj], lookups={("search", None, "t.csv"): b"a,b\n1,2\n"})
    _result, files = run(gateway, [obj])
    assert files == {"search/lookups/t.csv": b"a,b\n1,2\n"}


def test_a_private_view_and_lookup_go_under_users():
    pv = ("view", entry("view", "pv", "search", owner="alice", sharing="user", content={}))
    gateway = FakeGateway([pv], files={("search", "alice", "views", "pv.xml"): {"user": b"<u/>"}})
    _result, files = run(gateway, [pv])
    assert files == {"users/alice/search/local/data/ui/views/pv.xml": b"<u/>"}


# --------------------------------------------------------------- permissions

META_LOCAL = "[macros/a%20b]\naccess = read : [ * ]\nowner = admin\n[macros/other]\nowner = x\n[]\naccess = read : [ * ]\n"


def test_permissions_off_adds_no_metadata():
    obj = macro("a b")
    gateway = FakeGateway([obj], confs={("macros", "search", None): {"local": "[a b]\ndefinition = 1\n"}},
                          metas={("search", None): {"local": META_LOCAL}})
    _result, files = run(gateway, [obj])
    assert list(files) == ["search/local/macros.conf"]
    assert ("meta", "search", None) not in gateway.calls


def test_permissions_on_adds_only_the_objects_entry_as_written_in_the_file():
    obj = macro("a b")
    gateway = FakeGateway([obj], confs={("macros", "search", None): {"local": "[a b]\ndefinition = 1\n"}},
                          metas={("search", None): {"local": META_LOCAL, "default": "[]\naccess = read : [ * ]\n"}})
    _result, files = run(gateway, [obj], permissions=True)
    assert conf_of(files, "search/metadata/local.meta") == {"macros/a%20b": {"access": "read : [ * ]", "owner": "admin"}}


def test_merged_permissions_overlay_local_on_default_into_default_meta():
    obj = macro("a")
    gateway = FakeGateway([obj], confs={("macros", "search", None): {"local": "[a]\ndefinition = 1\n"}},
                          metas={("search", None): {"default": "[macros/a]\nowner = nobody\nexport = system\n",
                                                    "local": "[macros/a]\nowner = admin\n"}})
    _result, files = run(gateway, [obj], mode="merged", permissions=True)
    assert conf_of(files, "search/metadata/default.meta") == {"macros/a": {"owner": "admin", "export": "system"}}


def test_local_permissions_fall_back_to_default_meta_and_props_use_three_segments():
    a = props("EXTRACT-a")
    gateway = FakeGateway([a], confs={("props", "search", None): {"local": PROPS_LOCAL}},
                          metas={("search", None): {"default": "[props/mysource/EXTRACT-a]\nowner = admin\n"}})
    _result, files = run(gateway, [a], permissions=True)
    assert conf_of(files, "search/metadata/default.meta") == {"props/mysource/EXTRACT-a": {"owner": "admin"}}


def test_an_object_with_no_meta_entry_adds_nothing():
    obj = macro("a")
    gateway = FakeGateway([obj], confs={("macros", "search", None): {"local": "[a]\ndefinition = 1\n"}},
                          metas={("search", None): {"local": "[]\naccess = read : [ * ]\n"}})
    _result, files = run(gateway, [obj], permissions=True)
    assert list(files) == ["search/local/macros.conf"]


# ------------------------------------------------------------------ failures

def test_an_object_splunkd_does_not_list_is_reported_not_dropped_silently():
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {"local": "[m1]\ndefinition = 1\n"}})
    result, files = run(gateway, [macro("m1"), macro("ghost")])
    assert list(files) == ["search/local/macros.conf"]
    assert [(n["name"], n["type"]) for n in result["not_exported"]] == [("ghost", "macro")]
    assert "did not list" in result["not_exported"][0]["reason"]


def test_an_object_in_no_file_is_reported():
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {"local": "[other]\nx = 1\n"}})
    with pytest.raises(EasyAdminError) as caught:
        run(gateway, [macro("m1")])
    assert caught.value.status == 400 and "m1" in str(caught.value)


def test_a_type_splunkd_refuses_to_list_is_reported():
    class Refusing(FakeGateway):
        def list_objects(self, endpoint):
            raise GatewayError("You do not have permission.", status=403)
    with pytest.raises(EasyAdminError):
        run(Refusing([macro("m1")]), [macro("m1")])


def test_over_the_byte_cap_is_413(monkeypatch):
    monkeypatch.setattr(export_core, "MAX_EXPORT_BYTES", 100)
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {"local": "[m1]\ndefinition = %s\n" % ("x" * 500)}})
    with pytest.raises(EasyAdminError) as caught:
        run(gateway, [macro("m1")])
    assert caught.value.status == 413


def test_the_413_wording_is_the_shared_megabytes(monkeypatch):
    monkeypatch.setattr(core, "megabytes", lambda count: "<%d bytes>" % count)
    monkeypatch.setattr(export_core, "MAX_EXPORT_BYTES", 100)
    gateway = FakeGateway([macro("m1")], confs={("macros", "search", None): {"local": "[m1]\ndefinition = %s\n" % ("x" * 500)}})
    with pytest.raises(EasyAdminError) as caught:
        run(gateway, [macro("m1")])
    assert re.match(r"The selection is <\d{3,} bytes>, over the <100 bytes> an export may hold\.$", str(caught.value))


# ----------------------------------------------------------------------- zip

def test_the_zip_is_repeatable_sorted_and_named_by_app():
    objs = [macro("a"), macro("b", app="other")]
    gateway = FakeGateway(objs, confs={("macros", "search", None): {"local": "[a]\ndefinition = 1\n"},
                                       ("macros", "other", None): {"local": "[b]\ndefinition = 2\n"}})
    first, files = run(gateway, objs)
    second, second_files = run(gateway, list(reversed(objs)))
    assert files == second_files and first["filename"] == "knowledge-objects.zip"
    assert list(files) == sorted(files) and all(".." not in n.split("/") and not n.startswith("/") for n in files)
    assert first["files"] == 2 and first["objects"] == 2 and first["mode"] == "local"


def test_zip_paths_that_could_escape_are_refused():
    with pytest.raises(EasyAdminError):
        oexp.build_zip({"../x": b"1"})
    with pytest.raises(EasyAdminError):
        oexp.build_zip({"/x": b"1"})


# ---------------------------------------------------------------------- tags

def test_a_tag_is_found_under_the_percent_encoded_stanza_splunk_stores_and_written_as_stored():
    # Observed on 10.6.1: REST names the tag eventtype=cim:audit_account, tags.conf has eventtype=cim%3Aaudit_account.
    obj = ("tag", entry("tag", "eventtype=cim:audit_account", "search", content={}))
    gateway = FakeGateway([obj], confs={("tags", "search", None): {
        "default": "[eventtype=cim%3Aaudit_account]\naccount = enabled\n[other]\nx = y\n"}})
    result, files = run(gateway, [obj])
    assert conf_of(files, "search/default/tags.conf") == {"eventtype=cim%3Aaudit_account": {"account": "enabled"}}
    assert len(result["from_default"]) == 1
