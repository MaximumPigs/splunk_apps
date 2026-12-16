"""Live tests for exporting selected knowledge objects (POST /services/easyadmin/apps, ``export_objects``).

What is in the zip is checked against what splunkd wrote to the app's own
files. Throwaway ``easyadmin_live_*`` objects are created in ``launcher`` (they
land in launcher/local) and deleted in ``finally``; no app is created or
deleted. The shipped view ``easyadmin:app_management`` (default folder only,
nothing local) stands in for "an object with no local settings".
"""

import io
import time
import urllib.parse
import zipfile

import pytest

import easyadmin_conf_core as conf_core
import easyadmin_live_support as support
from splk.rest import SplunkError

ENDPOINT = "/services/easyadmin/apps"
APP = "launcher"


def q(name):
    return urllib.parse.quote(name, safe="")


def ref(client, type_id, name, app=APP):
    objects = client.request("GET", ENDPOINT)["objects"]
    found = [o for o in objects if o["type"] == type_id and o["name"] == name and o["app"] == app]
    assert len(found) == 1, (type_id, name, [o["key"] for o in found])
    return {"type": type_id, "ns": found[0]["ns"], "app": app, "name": name}


def export(client, refs, mode="local", files="bundle", permissions=False):
    # The zip is the response itself (item 174): support checks its download headers.
    body = support.export_file(client, "POST", ENDPOINT, json_body={
        "export_objects": refs, "mode": mode, "files": files, "permissions": permissions})
    archive = zipfile.ZipFile(io.BytesIO(body.data))
    assert archive.testzip() is None
    return body, {name: archive.read(name) for name in archive.namelist()}


def stanzas(files, path):
    return dict(conf_core.parse_conf(files[path].decode("utf-8")))


def create(splunk, made, path, params, delete_path):
    splunk.request("POST", path, params)
    made.append(delete_path)


@pytest.fixture
def made(splunk):
    paths = []
    yield paths
    for path in reversed(paths):
        try:
            splunk.request("DELETE", path)
        except SplunkError:
            pass


def macro(splunk, made, suffix=""):
    name = "easyadmin_live_oexp_%d%s" % (int(time.time() * 1000), suffix)
    create(splunk, made, "/servicesNS/nobody/%s/admin/macros" % APP,
           {"name": name, "definition": "index=easyadmin_live_oexp"},
           "/servicesNS/nobody/%s/admin/macros/%s" % (APP, q(name)))
    return name


def test_local_only_and_merged_put_a_local_macro_in_the_right_folders(splunk, made):
    name = macro(splunk, made)
    body, files = export(splunk, [ref(splunk, "macro", name)])
    assert body["filename"] == "launcher-knowledge-objects.zip" and body["from_default"] == []
    assert list(files) == ["launcher/local/macros.conf"]
    assert stanzas(files, "launcher/local/macros.conf") == {name: {"definition": "index=easyadmin_live_oexp"}}
    body, files = export(splunk, [ref(splunk, "macro", name)], mode="merged")
    assert list(files) == ["launcher/default/macros.conf"]
    assert stanzas(files, "launcher/default/macros.conf")[name]["definition"] == "index=easyadmin_live_oexp"


def test_one_file_per_object_splits_the_bundle(splunk, made):
    first, second = macro(splunk, made, "_a"), macro(splunk, made, "_b")
    refs = [ref(splunk, "macro", first), ref(splunk, "macro", second)]
    _body, files = export(splunk, refs)
    assert sorted(stanzas(files, "launcher/local/macros.conf")) == sorted([first, second])
    _body, files = export(splunk, refs, files="each")
    assert sorted(files) == ["launcher/local/macros_%s.conf" % n for n in sorted([first, second])]


def test_an_object_with_nothing_local_exports_its_default_and_is_reported(splunk):
    target = {"type": "view", "ns": "nobody", "app": "easyadmin", "name": "app_management"}
    body, files = export(splunk, [target])
    assert list(files) == ["easyadmin/default/data/ui/views/app_management.xml"]
    assert body["from_default"] == [{"type": "view", "name": "app_management", "app": "easyadmin"}]
    assert files["easyadmin/default/data/ui/views/app_management.xml"].lstrip().startswith(b"<")


def test_two_extractions_of_one_stanza_bundle_into_one_stanza_with_only_their_lines(splunk, made):
    stanza = "easyadmin_live_oexp_st_%d" % int(time.time() * 1000)
    names = []
    for letter in ("a", "b", "c"):
        create(splunk, made, "/servicesNS/nobody/%s/data/props/extractions" % APP,
               {"name": "easyadmin_live_oexp_%s" % letter, "stanza": stanza, "type": "EXTRACT",
                "value": "(?<easyadmin_live_%s>x)" % letter},
               "/servicesNS/nobody/%s/data/props/extractions/%s" % (APP, q("%s : EXTRACT-easyadmin_live_oexp_%s" % (stanza, letter))))
        names.append("%s : EXTRACT-easyadmin_live_oexp_%s" % (stanza, letter))
    refs = [ref(splunk, "extraction", names[0]), ref(splunk, "extraction", names[1])]
    _body, files = export(splunk, refs)
    assert list(files) == ["launcher/local/props.conf"]
    exported = stanzas(files, "launcher/local/props.conf")
    assert list(exported) == [stanza]
    assert sorted(exported[stanza]) == ["EXTRACT-easyadmin_live_oexp_a", "EXTRACT-easyadmin_live_oexp_b"]
    _body, files = export(splunk, refs, files="each")
    assert len(files) == 2 and all(len(stanzas(files, path)[stanza]) == 1 for path in files)


def test_a_dashboard_is_its_local_xml_as_splunkd_reports_it(splunk, made):
    name = "easyadmin_live_oexp_view_%d" % int(time.time() * 1000)
    xml = "<dashboard><label>easyadmin live export</label></dashboard>"
    create(splunk, made, "/servicesNS/nobody/%s/data/ui/views" % APP, {"name": name, "eai:data": xml},
           "/servicesNS/nobody/%s/data/ui/views/%s" % (APP, q(name)))
    reported = splunk.request("GET", "/servicesNS/nobody/%s/data/ui/views/%s" % (APP, q(name)))["entry"][0]["content"]["eai:data"]
    _body, files = export(splunk, [ref(splunk, "view", name)])
    assert list(files) == ["launcher/local/data/ui/views/%s.xml" % name]
    assert files["launcher/local/data/ui/views/%s.xml" % name].decode("utf-8") == reported


def test_a_private_macro_goes_under_users(splunk, sandbox, made):
    user, _password = sandbox.create_user(roles=["user"], label="easyadmin_oexp_owner")
    name = "easyadmin_live_oexp_private_%d" % int(time.time() * 1000)
    create(splunk, made, "/servicesNS/%s/%s/admin/macros" % (q(user), APP),
           {"name": name, "definition": "index=easyadmin_live_oexp_private"},
           "/servicesNS/%s/%s/admin/macros/%s" % (q(user), APP, q(name)))
    target = {"type": "macro", "ns": user, "app": APP, "name": name}
    _body, files = export(splunk, [target])
    path = "users/%s/%s/local/macros.conf" % (user, APP)
    assert list(files) == [path] and stanzas(files, path)[name]["definition"] == "index=easyadmin_live_oexp_private"


def test_permissions_are_only_added_when_asked_and_a_spaced_name_matches(splunk, made):
    name = "easyadmin live oexp %d" % int(time.time() * 1000)
    create(splunk, made, "/servicesNS/nobody/%s/saved/searches" % APP,
           {"name": name, "search": "index=_internal | head 1"},
           "/servicesNS/nobody/%s/saved/searches/%s" % (APP, q(name)))
    splunk.request("POST", "/servicesNS/nobody/%s/saved/searches/%s/acl" % (APP, q(name)),
                   {"sharing": "app", "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    target = ref(splunk, "savedsearch", name)
    _body, files = export(splunk, [target])
    assert list(files) == ["launcher/local/savedsearches.conf"]
    _body, files = export(splunk, [target], permissions=True)
    meta = stanzas(files, "launcher/metadata/local.meta")
    (stanza,) = [s for s in meta if urllib.parse.unquote(s) == "savedsearches/" + name]
    print("meta stanza as Splunk wrote it: %r" % stanza)
    assert "access" in meta[stanza] and "[]" not in files["launcher/metadata/local.meta"].decode("utf-8")
    _body, files = export(splunk, [target], mode="merged", permissions=True)
    assert "launcher/metadata/default.meta" in files and "launcher/metadata/local.meta" not in files


def test_a_user_without_admin_all_objects_is_refused(splunk, sandbox):
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_oexp_ro")
    client = splunk.as_user(user, password)
    with pytest.raises(SplunkError) as caught:
        client.request("POST", ENDPOINT, json_body={"export_objects": [
            {"type": "view", "ns": "nobody", "app": "easyadmin", "name": "app_management"}]})
    assert caught.value.status == 403


def test_an_unknown_object_is_reported_and_a_bad_request_refused(splunk, made):
    name = macro(splunk, made)
    ghost = {"type": "macro", "ns": "nobody", "app": APP, "name": "easyadmin_live_oexp_ghost"}
    body, _files = export(splunk, [ref(splunk, "macro", name), ghost])
    assert [n["name"] for n in body["not_exported"]] == [ghost["name"]]
    with pytest.raises(SplunkError) as caught:
        export(splunk, [ghost])
    assert caught.value.status == 400
    with pytest.raises(SplunkError) as caught:
        export(splunk, [ghost], mode="everything")
    assert caught.value.status == 400


def test_a_shipped_tag_is_found_under_the_stanza_name_splunk_stores(splunk):
    """tags.conf stores ``eventtype=cim%3Aaudit_account`` for the tag REST names ``eventtype=cim:audit_account``."""
    tags = [o for o in splunk.request("GET", ENDPOINT)["objects"] if o["type"] == "tag" and not o["movable"]]
    if not tags:
        pytest.skip("no shipped tag on this target")
    tag = tags[0]
    body, files = export(splunk, [{"type": "tag", "ns": tag["ns"], "app": tag["app"], "name": tag["name"]}])
    assert body["not_exported"] == []
    (path,) = [p for p in files if p.endswith("tags.conf")]
    assert [urllib.parse.unquote(s) for s in stanzas(files, path)] == [tag["name"]]


def test_an_export_request_over_16_mb_is_refused_with_the_export_wording(splunk):
    # The size check runs before anything is read, so a literal ref is enough. The page refuses
    # first; this is the server's backstop for a client that skips the page.
    body = {"export_objects": [{"type": "macro", "ns": "nobody", "app": APP, "name": "none"}],
            "pad": "x" * (16 * 1024 * 1024 + 1024)}
    with pytest.raises(SplunkError) as caught:
        splunk.request("POST", ENDPOINT, json_body=body)
    assert caught.value.status == 413
    text = str(caught.value)
    assert "Nothing was exported." in text
    assert "one export can send at most 16 MB" in text
    assert "Export fewer objects at a time." in text
    assert "Apply" not in text
