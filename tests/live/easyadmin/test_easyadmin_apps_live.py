"""Live tests for the App management endpoint (/services/easyadmin/apps).

Each test creates its own macros and dashboards in local/ and deletes them
afterwards, wherever the test left them. Objects are moved between ``search``
and ``launcher``, two apps every Splunk instance has, so no throwaway app is
needed (deleting an app makes splunkd ask for a restart).
"""

import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/easyadmin/apps"
APPS = ("search", "launcher")


def q(name):
    return urllib.parse.quote(name, safe="")


def model(client):
    return client.request("GET", ENDPOINT)


def apply(client, changes):
    return client.request("POST", ENDPOINT, json_body={"changes": changes})


def find(document, type_id, name):
    found = [o for o in document["objects"] if o["type"] == type_id and o["name"] == name]
    return found[0] if found else None


def ref(obj, **edits):
    out = {"type": obj["type"], "ns": obj["ns"], "app": obj["app"], "name": obj["name"]}
    out.update(edits)
    return out


def acl_of(splunk, ns, app, endpoint, name):
    return splunk.request("GET", "/servicesNS/%s/%s/%s/%s" % (q(ns), q(app), endpoint, q(name)))["entry"][0]["acl"]


@pytest.fixture
def objects(splunk):
    """Create local macros and views; delete them afterwards from every app and namespace."""
    made = []

    def macro(owner="nobody", app="search", args=None, suffix=""):
        # ``suffix`` is a macro's "(N)": the stamp stays before it.
        name = "easyadmin_live_%d_%d%s" % (int(time.time() * 1000), len(made), suffix)
        form = {"name": name, "definition": "index=_internal"}
        if args:
            form["args"] = args
        splunk.request("POST", "/servicesNS/%s/%s/admin/macros" % (q(owner), app), form)
        made.append(("admin/macros", name, owner))
        return name

    def track(endpoint, name, owner="nobody"):
        """Delete this object at the end too: a clone's name is new, so the test registers it."""
        made.append((endpoint, name, owner))

    def datamodel():
        name = "easyadmin_live_dm_%d" % int(time.time() * 1000)
        body = {"modelName": name, "displayName": "Easyadmin live probe", "description": "",
                "objectSummary": {"Event-Based": 1, "Transaction-Based": 0, "Search-Based": 0},
                "objects": [{"objectName": "root", "displayName": "Root", "parentName": "BaseEvent",
                             "comment": "", "fields": [], "calculations": [], "lineage": "root",
                             "constraints": [{"search": "index=_internal", "owner": "root"}]}],
                "objectNameList": ["root"]}
        splunk.request("POST", "/servicesNS/nobody/search/datamodel/model",
                       {"name": name, "description": json.dumps(body)})
        made.append(("datamodel/model", name, "nobody"))
        return name

    def view(app="search"):
        name = "easyadmin_live_view_%d" % int(time.time() * 1000)
        splunk.request("POST", "/servicesNS/nobody/%s/data/ui/views" % app,
                       {"name": name, "eai:data": '<dashboard version="1.1"><label>Live</label></dashboard>'})
        made.append(("data/ui/views", name, "nobody"))
        return name

    yield type("Objects", (), {"macro": staticmethod(macro), "view": staticmethod(view),
                               "track": staticmethod(track), "datamodel": staticmethod(datamodel)})

    for endpoint, name, owner in made:
        for ns in {owner, "nobody", "admin"}:
            for app in APPS:
                try:
                    splunk.request("DELETE", "/servicesNS/%s/%s/%s/%s" % (q(ns), app, endpoint, q(name)))
                except SplunkError:
                    pass


def test_model_lists_apps_and_objects_with_what_splunkd_allows(splunk, objects):
    name = objects.macro()
    document = model(splunk)
    names = [a["name"] for a in document["apps"]]
    labels = [a["label"].lower() for a in document["apps"]]
    assert labels == sorted(labels)
    assert {"search", "launcher", "easyadmin"} <= set(names)
    search = next(a for a in document["apps"] if a["name"] == "search")
    # Splunk marks search as core (core=1); the page still shows it with the
    # installed apps, and launcher behind "Show Splunk's built-in apps".
    assert search["builtin"] is False and search["target"] is True
    assert next(a for a in document["apps"] if a["name"] == "launcher")["builtin"] is True
    assert next(a for a in document["apps"] if a["name"] == "easyadmin")["builtin"] is False

    mine = find(document, "macro", name)
    assert mine["app"] == "search" and mine["ns"] == "nobody"
    assert mine["movable"] is True and mine["removable"] is True

    # The app's own navigation ships in default/: locked.
    nav = [o for o in document["objects"] if o["type"] == "nav" and o["app"] == "easyadmin"][0]
    assert nav["movable"] is False and nav["removable"] is False
    assert document["warnings"] == []
    assert "admin" in document["roles"]


def test_model_includes_lookup_files_and_calculated_fields(splunk):
    # The reason the endpoint lists each type itself rather than admin/directory.
    types = {o["type"] for o in model(splunk)["objects"]}
    assert {"lookupfile", "calcfield", "savedsearch", "view", "macro"} <= types


def test_details_return_every_setting(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    details = splunk.request("GET", ENDPOINT, {k: obj[k] for k in ("type", "ns", "app", "name")})
    settings = {s["name"]: s["value"] for s in details["settings"]}
    assert settings["definition"] == "index=_internal"


def test_move_puts_the_object_in_the_other_app(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, move_to="launcher")])
    assert result["applied"] == 1, result
    assert acl_of(splunk, "nobody", "launcher", "admin/macros", name)["app"] == "launcher"
    assert find(model(splunk), "macro", name)["app"] == "launcher"


def test_move_and_permissions_in_one_change(splunk, objects):
    name = objects.view()
    obj = find(model(splunk), "view", name)
    result = apply(splunk, [ref(obj, move_to="launcher", acl={
        "sharing": "global", "owner": "nobody", "read": ["*"], "write": ["admin", "sc_admin"]})])
    assert result["applied"] == 1, result
    acl = acl_of(splunk, "nobody", "launcher", "data/ui/views", name)
    assert acl["app"] == "launcher" and acl["sharing"] == "global"
    assert set(acl["perms"]["write"]) == {"admin", "sc_admin"}


def test_empty_write_list_clears_write_roles(splunk, objects):
    # An empty perms.write leaves no write roles. splunkd stores it as one
    # empty entry (observed on 10.6.1: write == ['']), which grants nothing;
    # the model drops empty names, so the page shows no write roles.
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, acl={"sharing": "app", "owner": "nobody", "read": ["*"], "write": []})])
    assert result["applied"] == 1, result
    perms = acl_of(splunk, "nobody", "search", "admin/macros", name)["perms"]
    assert [role for role in perms.get("write") or [] if role] == []
    assert find(model(splunk), "macro", name)["write"] == []


def test_private_object_is_listed_moved_and_shared(splunk, objects):
    name = objects.macro(owner="admin")
    obj = find(model(splunk), "macro", name)
    assert obj["sharing"] == "user" and obj["ns"] == "admin"
    result = apply(splunk, [ref(obj, move_to="launcher")])
    assert result["applied"] == 1, result
    moved = find(model(splunk), "macro", name)
    assert (moved["app"], moved["sharing"], moved["ns"]) == ("launcher", "user", "admin")
    result = apply(splunk, [ref(moved, acl={"sharing": "app", "owner": "admin", "read": ["*"], "write": ["admin"]})])
    assert result["applied"] == 1, result
    shared = find(model(splunk), "macro", name)
    assert (shared["sharing"], shared["ns"]) == ("app", "nobody")


def test_delete_removes_the_object(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    assert apply(splunk, [ref(obj, delete=True)])["applied"] == 1
    assert find(model(splunk), "macro", name) is None


def test_object_in_default_is_refused_and_left_alone(splunk):
    nav = [o for o in model(splunk)["objects"] if o["type"] == "nav" and o["app"] == "easyadmin"][0]
    result = apply(splunk, [ref(nav, move_to="search")])
    assert result["failed"] == 1
    assert "default folder" in result["results"][0]["message"]
    assert acl_of(splunk, nav["ns"], "easyadmin", "data/ui/nav", nav["name"])["app"] == "easyadmin"


def test_stale_location_is_reported(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    splunk.request("POST", "/servicesNS/nobody/search/admin/macros/%s/move" % q(name),
                   {"app": "launcher", "user": "nobody"})
    result = apply(splunk, [ref(obj, delete=True)])
    assert result["failed"] == 1
    assert 'no longer in "search"' in result["results"][0]["message"]


def test_user_without_rights_cannot_change_others_objects(splunk, sandbox, objects):
    # The endpoint acts with the caller's own session: a plain user cannot
    # delete or move an admin's shared object through it.
    name = objects.macro()
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_apps_ro")
    client = splunk.as_user(user, password)
    obj = find(model(client), "macro", name)
    assert obj is not None
    result = apply(client, [ref(obj, delete=True)])
    assert result["failed"] == 1
    assert find(model(splunk), "macro", name) is not None


def test_invalid_requests_are_rejected_before_splunkd(splunk):
    with pytest.raises(SplunkError) as caught:
        apply(splunk, [{"type": "macro", "ns": "nobody", "app": "search", "name": "x", "move_to": "system"}])
    assert caught.value.status == 400
    with pytest.raises(SplunkError) as caught:
        splunk.request("GET", ENDPOINT, {"type": "../../authorization/roles", "ns": "nobody",
                                         "app": "search", "name": "admin"})
    assert caught.value.status == 400
    # A bare ".." survives URL quoting, so it is refused by name.
    with pytest.raises(SplunkError) as caught:
        apply(splunk, [{"type": "macro", "ns": "nobody", "app": "search", "name": "..", "delete": True}])
    assert caught.value.status == 400 and "not a valid name" in str(caught.value)


def test_form_encoded_changes_are_accepted(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    result = splunk.request("POST", ENDPOINT, {"changes": json.dumps([ref(obj, delete=True)])})
    assert result["applied"] == 1


# ------------------------------------------------------- request size cap
#
# Splunk Web passed 64 MB bodies to this handler and splunkd allows 2 GB, so
# the handler caps one request itself: 16 MB of body, refused before the
# change list is read. Nothing is written, so no objects are needed.

MAX_REQUEST_BYTES = 16 * 1024 * 1024


def _padded(total):
    head, tail = '{"changes": [], "pad": "', '"}'
    return head + "x" * (total - len(head) - len(tail)) + tail


def _post_raw(splunk, body):
    """POST ``body`` as it is, through the same client path as every other call."""
    return splunk.request("POST", ENDPOINT, json_body=json.loads(body))


def test_a_request_over_16_mb_is_refused_with_413(splunk):
    with pytest.raises(SplunkError) as caught:
        _post_raw(splunk, _padded(MAX_REQUEST_BYTES + 1024))
    assert caught.value.status == 413
    assert "one Apply can send at most 16 MB" in str(caught.value)
    assert "smaller batches" in str(caught.value)


def test_a_request_just_under_the_cap_reaches_the_change_checks(splunk):
    with pytest.raises(SplunkError) as caught:
        _post_raw(splunk, _padded(MAX_REQUEST_BYTES - 1024))
    assert caught.value.status == 400
    assert "no changes to apply" in str(caught.value).lower()


def test_a_real_change_in_an_over_cap_request_is_not_applied(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    body = {"changes": [ref(obj, delete=True)], "pad": "x" * (MAX_REQUEST_BYTES + 1024)}
    with pytest.raises(SplunkError) as caught:
        splunk.request("POST", ENDPOINT, json_body=body)
    assert caught.value.status == 413
    assert find(model(splunk), "macro", name) is not None


# ------------------------------------------------------------------- copying

def _delete_quietly(splunk, path):
    try:
        splunk.request("DELETE", path)
    except SplunkError:
        pass


def test_copy_creates_a_second_object_and_keeps_the_original(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    try:
        result = apply(splunk, [ref(obj, copy_to="launcher")])
        assert result["applied"] == 1, result
        copied = splunk.request("GET", "/servicesNS/nobody/launcher/admin/macros/%s" % q(name))["entry"][0]
        assert copied["content"]["definition"] == "index=_internal"
        assert copied["acl"]["app"] == "launcher"
        assert acl_of(splunk, "nobody", "search", "admin/macros", name)["app"] == "search"
        # A second copy is refused rather than overwriting the first.
        again = apply(splunk, [ref(obj, copy_to="launcher")])
        assert again["failed"] == 1 and 'already exists in "launcher"' in again["results"][0]["message"]
    finally:
        _delete_quietly(splunk, "/servicesNS/nobody/launcher/admin/macros/%s" % q(name))


def test_copy_keeps_sharing_and_a_dashboards_source(splunk, objects):
    name = objects.view()
    splunk.request("POST", "/servicesNS/nobody/search/data/ui/views/%s/acl" % q(name),
                   {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    obj = find(model(splunk), "view", name)
    try:
        assert apply(splunk, [ref(obj, copy_to="launcher")])["applied"] == 1
        copied = splunk.request("GET", "/servicesNS/nobody/launcher/data/ui/views/%s" % q(name))["entry"][0]
        assert "<label>Live</label>" in copied["content"]["eai:data"]
        assert copied["acl"]["sharing"] == "global"
    finally:
        _delete_quietly(splunk, "/servicesNS/nobody/launcher/data/ui/views/%s" % q(name))


def test_an_object_shipped_in_default_can_be_copied(splunk):
    document = model(splunk)
    shipped = next(o for o in document["objects"]
                   if o["type"] == "macro" and o["app"] == "search" and not o["movable"] and o["copyable"])
    path = "/servicesNS/nobody/launcher/admin/macros/%s" % q(shipped["name"])
    try:
        result = apply(splunk, [ref(shipped, copy_to="launcher")])
        assert result["applied"] == 1, result
        original = splunk.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(shipped["name"]))
        copied = splunk.request("GET", path)["entry"][0]
        assert copied["content"]["definition"] == original["entry"][0]["content"]["definition"]
        assert copied["acl"]["app"] == "launcher"
    finally:
        _delete_quietly(splunk, path)


def _exact(splunk, app, endpoint, name):
    """The object called ``name`` that lives in ``app`` itself, or None.

    A GET under an app also answers for objects shared from another app, and a
    DELETE through that path removes the other app's object (observed on
    10.6.1), so only an answer whose acl.app is ``app`` counts.
    """
    try:
        found = splunk.request("GET", "/servicesNS/nobody/%s/%s/%s" % (app, endpoint, q(name)))["entry"][0]
    except SplunkError:
        return None
    return found if found["acl"]["app"] == app else None


def _conf_values(splunk, conf, stanza, attr):
    """[(app, layer, value)] of one setting, read from the files (not from a REST GET)."""
    body = splunk.request("GET", "/services/easyadmin/conf", {"conf": conf, "all": "1"})
    for found in body["stanzas"]:
        if found["name"] == stanza:
            for setting in found["settings"]:
                if setting["name"] == attr:
                    return [(src["app"], src["layer"], src["value"]) for src in setting["sources"]]
    return []


@pytest.fixture
def made(splunk):
    """Objects a test creates, as (app, endpoint, exact name); deleted only from the app they were made in."""
    items = []
    yield items
    for app, endpoint, name in reversed(items):
        found = _exact(splunk, app, endpoint, name)
        if found is not None:
            _delete_quietly(splunk, "/servicesNS/nobody/%s/%s/%s" % (app, endpoint, q(name)))


def _make(splunk, made, app, endpoint, args, name):
    splunk.request("POST", "/servicesNS/nobody/%s/%s" % (app, endpoint), args)
    made.append((app, endpoint, name))


def test_props_objects_are_copied_into_the_targets_own_props_conf(splunk, made):
    stamp = int(time.time() * 1000)
    stanza = "easyadmin_live_st_%d" % stamp
    cls = "easyadmin_live_%d" % stamp
    lookup = "easyadmin_live_lk_%d" % stamp
    _make(splunk, made, "search", "data/transforms/lookups",
          {"name": lookup, "filename": "easyadmin_live_missing.csv"}, lookup)
    cases = [
        ("extraction", "data/props/extractions", "%s : EXTRACT-%s" % (stanza, cls), "EXTRACT-" + cls,
         {"name": cls, "stanza": stanza, "type": "EXTRACT", "value": r"pq=(?<pq>\d+)"}, r"pq=(?<pq>\d+)"),
        ("fieldalias", "data/props/fieldaliases", "%s : FIELDALIAS-%s" % (stanza, cls), "FIELDALIAS-" + cls,
         {"name": cls, "stanza": stanza, "alias.pa": "pb", "alias.pc": "pd"}, "pa AS pb pc AS pd"),
        ("calcfield", "data/props/calcfields", "%s : EVAL-%s" % (stanza, cls), "EVAL-" + cls,
         {"name": cls, "stanza": stanza, "value": "1+1"}, "1+1"),
        ("autolookup", "data/props/lookups", "%s : LOOKUP-%s" % (stanza, cls), "LOOKUP-" + cls,
         {"name": cls, "stanza": stanza, "transform": lookup, "overwrite": "0",
          "lookup.field.input.pin": "pin2", "lookup.field.output.pout": "pout2"}, None),
    ]
    for type_id, endpoint, entry_name, attr, args, _ in cases:
        _make(splunk, made, "search", endpoint, args, entry_name)
    for type_id, endpoint, entry_name, attr, args, _ in cases:
        source = find(model(splunk), type_id, entry_name)
        assert source["copyable"] is True and source["cloneable"] is False, type_id
        result = apply(splunk, [ref(source, copy_to="launcher")])
        made.append(("launcher", endpoint, entry_name))
        assert result["applied"] == 1, (type_id, result)
        landed = _conf_values(splunk, "props", stanza, attr)
        values = {app: value for app, layer, value in landed}
        assert set(values) == {"search", "launcher"}, (type_id, landed)
        assert values["launcher"] == values["search"], (type_id, landed)
        assert {layer for app, layer, value in landed} == {"local"}
        # The original is where it was.
        assert _exact(splunk, "search", endpoint, entry_name) is not None
        # A second copy is refused rather than written over the first.
        again = apply(splunk, [ref(source, copy_to="launcher")])
        assert again["failed"] == 1 and "already exists" in again["results"][0]["message"], type_id


def test_a_field_extraction_on_a_shipped_source_type_is_copied(splunk, made):
    cls = "easyadmin_live_%d" % int(time.time() * 1000)
    name = "access_combined : EXTRACT-" + cls
    _make(splunk, made, "search", "data/props/extractions",
          {"name": cls, "stanza": "access_combined", "type": "EXTRACT", "value": r"zq=(?<zq>\d+)"}, name)
    source = find(model(splunk), "extraction", name)
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "data/props/extractions", name))
    assert result["applied"] == 1, result
    landed = _conf_values(splunk, "props", "access_combined", "EXTRACT-" + cls)
    assert {(app, layer) for app, layer, value in landed} == {("search", "local"), ("launcher", "local")}, landed


def test_a_report_extraction_is_copied_as_a_report(splunk, made):
    stamp = int(time.time() * 1000)
    stanza = "easyadmin_live_st_%d" % stamp
    cls = "easyadmin_live_%d" % stamp
    transform = "easyadmin_live_tr_%d" % stamp
    _make(splunk, made, "search", "data/transforms/extractions",
          {"name": transform, "REGEX": r"zq=(\d+)", "FORMAT": "zq::$1"}, transform)
    name = "%s : REPORT-%s" % (stanza, cls)
    _make(splunk, made, "search", "data/props/extractions",
          {"name": cls, "stanza": stanza, "type": "REPORT", "value": transform}, name)
    source = find(model(splunk), "extraction", name)
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "data/props/extractions", name))
    assert result["applied"] == 1, result
    landed = dict((app, value) for app, layer, value in _conf_values(splunk, "props", stanza, "REPORT-" + cls))
    assert landed == {"search": transform, "launcher": transform}


def test_a_source_type_rename_is_copied(splunk, made):
    stanza = "easyadmin_live_st_%d" % int(time.time() * 1000)
    _make(splunk, made, "search", "data/props/sourcetype-rename", {"name": stanza, "value": stanza + "_new"}, stanza)
    source = find(model(splunk), "sourcetyperename", stanza)
    assert source["copyable"] is True
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "data/props/sourcetype-rename", stanza))
    assert result["applied"] == 1, result
    landed = dict((app, value) for app, layer, value in _conf_values(splunk, "props", stanza, "rename"))
    assert landed.get("launcher") == stanza + "_new", landed


def _tag(splunk, made, sharing):
    field = "easyadmin_live_f%d" % int(time.time() * 1000)
    name = field + "=v"
    _make(splunk, made, "search", "saved/fvtags", {"name": name, "tag.0": "easyadmin_live_a", "tag.1": "easyadmin_live_b"}, name)
    splunk.request("POST", "/servicesNS/nobody/search/saved/fvtags/%s/acl" % q(name),
                   {"sharing": sharing, "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    return name


def test_tag_shared_with_its_app_is_copied(splunk, made):
    name = _tag(splunk, made, "app")
    # The premise: nothing for this field=value is visible from launcher yet.
    assert _exact(splunk, "launcher", "saved/fvtags", name) is None
    try:
        splunk.request("GET", "/servicesNS/nobody/launcher/saved/fvtags/%s" % q(name))
        raise AssertionError("the tag is visible from launcher, so this test proves nothing")
    except SplunkError as error:
        assert error.status == 404
    source = find(model(splunk), "tag", name)
    assert source["copyable"] is True and source["copy_reason"] is None
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "saved/fvtags", name))
    assert result["applied"] == 1, result
    for tag in ("easyadmin_live_a", "easyadmin_live_b"):
        landed = _conf_values(splunk, "tags", name, tag)
        assert {app for app, layer, value in landed} == {"search", "launcher"}, (tag, landed)


def test_tag_shared_with_all_apps_is_not_offered_and_is_refused(splunk, made):
    name = _tag(splunk, made, "global")
    # The premise: this tag is visible from launcher, which is why splunkd would not write a copy.
    seen = splunk.request("GET", "/servicesNS/nobody/launcher/saved/fvtags/%s" % q(name))["entry"][0]
    assert seen["acl"]["app"] == "search"
    source = find(model(splunk), "tag", name)
    assert source["copyable"] is False and source["copy_reason"] == "global_tag"
    before = _conf_values(splunk, "tags", name, "easyadmin_live_a")
    result = apply(splunk, [ref(source, copy_to="launcher")])
    assert result["failed"] == 1 and "shared with all apps" in result["results"][0]["message"], result
    assert _conf_values(splunk, "tags", name, "easyadmin_live_a") == before
    assert {app for app, layer, value in before} == {"search"}


def test_navigation_menu_is_copied_and_a_default_menu_is_refused(splunk, made):
    name = "easyadmin_live_nav_%d" % int(time.time() * 1000)
    data = '<nav><view name="search"/></nav>'
    _make(splunk, made, "search", "data/ui/nav", {"name": name, "eai:data": data}, name)
    source = find(model(splunk), "nav", name)
    assert source["copyable"] is True and source["cloneable"] is False
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "data/ui/nav", name))
    assert result["applied"] == 1, result
    copied = _exact(splunk, "launcher", "data/ui/nav", name)
    assert copied["content"]["eai:data"] == data
    # search's own default menu cannot go into launcher, which has one: nothing is overwritten.
    before = _exact(splunk, "launcher", "data/ui/nav", "default")["content"]["eai:data"]
    clash = apply(splunk, [ref(next(o for o in model(splunk)["objects"] if o["type"] == "nav"
                                    and o["name"] == "default" and o["app"] == "search"), copy_to="launcher")])
    assert clash["failed"] == 1 and 'already exists in "launcher"' in clash["results"][0]["message"], clash
    assert _exact(splunk, "launcher", "data/ui/nav", "default")["content"]["eai:data"] == before


def test_lookup_file_is_copied_with_its_contents(splunk, made):
    name = "easyadmin_live_%d.csv" % int(time.time() * 1000)
    made.append(("search", "data/lookup-table-files", name))
    splunk.request("POST", "/servicesNS/nobody/search/search/jobs", {
        "search": '| makeresults count=3 | streamstats count as n | eval word="w".n | fields n, word '
                  '| outputlookup %s' % name, "exec_mode": "oneshot", "count": 0})
    # Shared with its app only: otherwise launcher sees it and the read-back below proves nothing.
    splunk.request("POST", "/servicesNS/nobody/search/data/lookup-table-files/%s/acl" % q(name),
                   {"sharing": "app", "owner": "nobody", "perms.read": "*", "perms.write": "admin"})
    assert _exact(splunk, "launcher", "data/lookup-table-files", name) is None
    source = find(model(splunk), "lookupfile", name)
    assert source["copyable"] is True and source["cloneable"] is False
    result = apply(splunk, [ref(source, copy_to="launcher")])
    made.append(("launcher", "data/lookup-table-files", name))
    assert result["applied"] == 1, result
    copied = _exact(splunk, "launcher", "data/lookup-table-files", name)
    assert copied is not None and "/apps/launcher/lookups/" in copied["content"]["eai:data"]
    # Read in launcher's own namespace, where only the copy is visible.
    rows = splunk.request("POST", "/servicesNS/nobody/launcher/search/jobs", {
        "search": "| inputlookup %s | sort n | table n word" % name, "exec_mode": "oneshot", "count": 0}
    )["results"]
    assert [(r["n"], r["word"]) for r in rows] == [("1", "w1"), ("2", "w2"), ("3", "w3")]
    # A second copy is refused as a clash (the staging cleanup is covered by the unit tests).
    again = apply(splunk, [ref(source, copy_to="launcher")])
    assert again["failed"] == 1 and "already exists" in again["results"][0]["message"]


def test_alert_action_is_still_not_copyable(splunk):
    # Unchanged behaviour (the owner's decision on #147), so this cannot fail first.
    actions = [o for o in model(splunk)["objects"] if o["type"] == "alertaction"]
    if not actions:
        pytest.skip("this target lists no alert action")
    source = actions[0]
    assert source["copyable"] is False and source["copy_reason"] == "alertaction" and source["cloneable"] is False
    with pytest.raises(SplunkError) as caught:
        apply(splunk, [ref(source, copy_to="launcher")])
    assert caught.value.status == 400 and "cannot be copied" in str(caught.value)


# ------------------------------------------------------------------ cloning

def _entry(splunk, ns, app, endpoint, name):
    return splunk.request("GET", "/servicesNS/%s/%s/%s/%s" % (q(ns), q(app), endpoint, q(name)))["entry"][0]


def test_clone_creates_a_copy_in_the_same_app_and_keeps_the_original(splunk, objects):
    name = objects.macro()
    clone = name + "_clone1"
    objects.track("admin/macros", clone)
    splunk.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(name),
                   {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin,power"})
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, clone_as=clone)])
    assert result["applied"] == 1, result
    outcome = result["results"][0]
    assert outcome["message"] == 'Cloned search macro "%s" as "%s" in "search".' % (name, clone)
    assert outcome["key"] == "\u0000".join(["macro", "nobody", "search", clone])
    source = _entry(splunk, "nobody", "search", "admin/macros", name)
    copy = _entry(splunk, "nobody", "search", "admin/macros", clone)
    assert copy["acl"]["app"] == "search"
    for field in ("owner", "sharing"):
        assert copy["acl"][field] == source["acl"][field]
    assert copy["acl"]["perms"] == source["acl"]["perms"] == {"read": ["*"], "write": ["admin", "power"]}
    assert copy["content"]["definition"] == source["content"]["definition"] == "index=_internal"
    # Naming the clone a second time is refused, not overwritten.
    again = apply(splunk, [ref(obj, clone_as=clone)])
    assert again["failed"] == 1 and 'already exists in "search"' in again["results"][0]["message"]
    # The page lists both.
    listed = model(splunk)
    assert find(listed, "macro", name) and find(listed, "macro", clone)


def test_clone_of_a_macro_with_arguments_keeps_the_count_at_the_end(splunk, objects):
    name = objects.macro(args="x", suffix="(1)")
    base = name[:-len("(1)")]
    clone = base + "_clone1(1)"
    objects.track("admin/macros", clone)
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, clone_as=clone)])
    assert result["applied"] == 1, result
    assert _entry(splunk, "nobody", "search", "admin/macros", clone)["content"]["args"] == "x"
    # The page's other choice, the suffix after the count, is what splunkd refuses.
    wrong = apply(splunk, [ref(obj, clone_as=name + "_clone2")])
    assert wrong["failed"] == 1, wrong
    assert find(model(splunk), "macro", name + "_clone2") is None


def test_private_clone_stays_private_to_its_owner(splunk, objects):
    name = objects.macro(owner="admin")
    clone = name + "_clone1"
    objects.track("admin/macros", clone, "admin")
    obj = find(model(splunk), "macro", name)
    assert obj["sharing"] == "user" and obj["ns"] == "admin"
    result = apply(splunk, [ref(obj, clone_as=clone)])
    assert result["applied"] == 1, result
    copied = find(model(splunk), "macro", clone)
    assert (copied["app"], copied["sharing"], copied["ns"], copied["owner"]) == ("search", "user", "admin", "admin")


def test_clone_of_a_dashboard_and_a_data_model_keeps_their_source(splunk, objects):
    view = objects.view()
    view_clone = view + "_clone1"
    objects.track("data/ui/views", view_clone)
    model_name = objects.datamodel()
    model_clone = model_name + "_clone1"
    objects.track("datamodel/model", model_clone)
    document = model(splunk)
    result = apply(splunk, [ref(find(document, "view", view), clone_as=view_clone),
                            ref(find(document, "datamodel", model_name), clone_as=model_clone)])
    assert result["applied"] == 2, result
    source = _entry(splunk, "nobody", "search", "data/ui/views", view)["content"]["eai:data"]
    assert _entry(splunk, "nobody", "search", "data/ui/views", view_clone)["content"]["eai:data"] == source
    copied = json.loads(_entry(splunk, "nobody", "search", "datamodel/model", model_clone)["content"]["description"])
    original = json.loads(_entry(splunk, "nobody", "search", "datamodel/model", model_name)["content"]["description"])
    assert copied["modelName"] == model_clone
    # Observed on 10.6.1: the display name is the source's.
    assert copied["displayName"] == original["displayName"] == "Easyadmin live probe"


def test_clone_is_made_before_the_source_is_deleted_in_the_same_apply(splunk, objects):
    name = objects.macro()
    clone = name + "_clone1"
    objects.track("admin/macros", clone)
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, delete=True), ref(obj, clone_as=clone)])
    assert result["applied"] == 2, result
    assert find(model(splunk), "macro", name) is None
    assert find(model(splunk), "macro", clone) is not None


def test_clone_requests_for_other_edits_or_types_are_refused(splunk, objects):
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    with pytest.raises(SplunkError) as caught:
        apply(splunk, [ref(obj, clone_as=name + "_clone1", move_to="launcher")])
    assert caught.value.status == 400 and "staged on its own" in str(caught.value)
    source = next(o for o in model(splunk)["objects"] if o["type"] == "extraction")
    assert source["cloneable"] is False
    with pytest.raises(SplunkError) as caught:
        apply(splunk, [ref(source, clone_as="x_clone1")])
    assert caught.value.status == 400 and "cannot be cloned" in str(caught.value)


# -------------------------------------------------------- explicit settings

def _details(client, obj):
    return client.request("GET", ENDPOINT, {k: obj[k] for k in ("type", "ns", "app", "name")})


def test_details_list_only_the_settings_set_in_the_object(splunk, objects):
    name = objects.macro()
    details = _details(splunk, find(model(splunk), "macro", name))
    # Created with only a definition: that is all its own stanza holds,
    # however many settings splunkd reports for it.
    assert details["explicit_conf"] == "macros"
    assert [(s["name"], s["value"], s["layer"]) for s in details["explicit"]] == [
        ("definition", "index=_internal", "local")]
    assert len(details["settings"]) > len(details["explicit"])


def test_a_shipped_objects_own_settings_come_from_default(splunk):
    shipped = next(o for o in model(splunk)["objects"]
                   if o["type"] == "macro" and o["app"] == "search" and not o["movable"])
    details = _details(splunk, shipped)
    assert details["explicit"], "a shipped macro sets at least its definition"
    assert {s["layer"] for s in details["explicit"]} <= {"default", "local"}
    assert "definition" in [s["name"] for s in details["explicit"]]


def test_a_private_objects_own_settings_come_from_the_owners_folder(splunk, objects):
    name = objects.macro(owner="admin")
    details = _details(splunk, find(model(splunk), "macro", name))
    assert [(s["name"], s["layer"]) for s in details["explicit"]] == [("definition", "user")]


def test_without_admin_all_objects_the_full_list_is_returned(splunk, sandbox, objects):
    name = objects.macro()
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_explicit_ro")
    client = splunk.as_user(user, password)
    details = _details(client, find(model(client), "macro", name))
    assert details["explicit"] is None and details["explicit_note"] == "capability"
    assert details["settings"]


def test_shipped_reports_are_not_offered_as_movable(splunk):
    # A saved search in a default folder still lists move and remove links,
    # but splunkd refuses the move ("cannot be deleted and thus it cannot be
    # moved"); the model must not offer it. Seen with the search app's
    # "Bucket Merge Retrieve Conf Settings".
    shipped = [o for o in model(splunk)["objects"] if o["type"] == "savedsearch" and o["app"] == "search"]
    assert shipped, "the search app ships saved searches"
    entry = splunk.request("GET", "/servicesNS/nobody/search/saved/searches/%s" % q(shipped[0]["name"]))["entry"][0]
    if not entry["acl"].get("removable"):
        assert "move" in entry["links"]   # the misleading link is still there
        assert shipped[0]["movable"] is False and shipped[0]["removable"] is False
        assert shipped[0]["copyable"] is True


def test_no_easyadmin_endpoint_reads_the_theme_preference(splunk, sandbox, objects, search):
    # The models, the details panel and the precedence view need
    # current-context only. Reading the theme (user-prefs) as well cost a
    # second splunkd request per call, so splunkd's own access log must show
    # current-context for this user and never user-prefs. The object is found
    # with the admin client; the sandbox user then calls the details, conf and
    # all three model endpoints.
    #
    # An absent line proves nothing while the log is still being indexed (it
    # lags the request by seconds), so the absence is only checked after a
    # marker request made afterwards is searchable. splunkd writes an access
    # line when a request finishes, so any user-prefs call the handler made
    # finished, and was logged, before the marker was sent; splunkd_access.log
    # is indexed in file order, so once the marker is searchable an earlier
    # user-prefs line would be too. (That ordering is observed, and checked
    # below by test_access_log_becomes_searchable_in_request_order.)
    import easyadmin_live_support as ea
    name = objects.macro()
    obj = find(model(splunk), "macro", name)
    user, password = sandbox.create_user(roles=["admin"], label="easyadmin_details_calls")
    client = splunk.as_user(user, password)
    details = _details(client, obj)
    assert details["explicit"] is not None   # the capability check still sees admin_all_objects
    assert client.request("GET", "/services/easyadmin/conf")["confs"]
    for path in ("roles", "users", "apps"):
        client.request("GET", "/services/easyadmin/" + path)
    context = ea.wait_for_access_rows(search, user, "/services/authentication/current-context*")
    assert context, "no current-context request by %s in splunkd_access within 90s" % user
    marker_rows = ea.wait_for_marker(client, search, user)
    assert marker_rows, "the marker request never reached splunkd_access in 90s"
    # Role management's own listing of the role_* stanzas (where a role's default app is kept, item 228)
    # is a read of user-prefs too, but of those objects, not of the user's theme: it is left out.
    prefs = search('search index=_internal sourcetype=splunkd_access user="%s" uri="/servicesNS/*/user-prefs/*"'
                   ' NOT uri="*search=name%%3Drole_%%2A*" | table _time uri' % user,
                   earliest="-15m", latest="now")
    assert prefs == [], "the theme preference was read: %s" % prefs


def _order_violations(snapshots):
    """Snapshots where the searchable markers are not 1..seen (a later one before an earlier one)."""
    return [s for s in snapshots if s[1] > 0 and not (s[2] == 1 and s[3] == s[1])]


def test_access_log_becomes_searchable_in_request_order(splunk):
    # wait_for_marker relies on splunkd_access lines becoming searchable in the
    # order they were written. Send numbered requests one after another and,
    # after each, list which are searchable: the set must always be 1..k. A
    # gap (a later marker searchable while an earlier one is not) would let the
    # absence check above pass falsely. Observed on 10.6.1, one ingestion pipeline.
    # When indexing lags the whole probe the test skips (ordering not observed)
    # rather than passing on a weaker check.
    import easyadmin_live_support as ea
    count = 40
    prefix, snapshots = ea.access_log_order_snapshots(splunk, count=count)
    assert snapshots, "the probe returned no snapshots; cannot check the ordering"
    if not any(s[1] > 0 for s in snapshots):
        # Indexing lagged the whole probe: no snapshot saw a marker, so the
        # per-request ordering was not observed this run. Skip visibly rather
        # than fall back to a weaker final-set check that cannot see a gap.
        pytest.skip("indexing lagged the whole %d-request probe (%s): no marker was searchable,"
                    " so the access-log ordering was not observed" % (count, prefix))
    assert _order_violations(snapshots) == [], \
        "markers became searchable out of order (sent, seen, low, top): %s" % _order_violations(snapshots)


def test_order_check_flags_a_gap():
    # Shows the ordering check can fail: markers 2..3 searchable without 1.
    assert _order_violations([(5, 2, 2, 3)]) == [(5, 2, 2, 3)]
    assert _order_violations([(5, 3, 1, 3), (6, 0, 0, 0)]) == []


def test_order_probe_skips_when_no_marker_was_searchable(monkeypatch):
    # Offline: no snapshot saw a marker (indexing lagged the whole probe), which
    # has never happened on a real run. The order test must then skip, visibly,
    # and must not fall back to searching again. It is called directly because
    # that is the only way to drive the skip path without a lagging indexer.
    import easyadmin_live_support as ea

    class NoSearchClient:
        def oneshot(self, *args, **kwargs):
            raise AssertionError("the fallback ran")

    monkeypatch.setattr(ea, "access_log_order_snapshots",
                        lambda client, count=40: ("splktest_order_x", [(1, 0, 0, 0), (2, 0, 0, 0)]))
    with pytest.raises(pytest.skip.Exception):
        test_access_log_becomes_searchable_in_request_order(NoSearchClient())


def test_model_holds_exactly_what_each_type_lists(splunk):
    # The model is built from the per-type lists, read in parallel threads. This
    # is the check that simpleRequest is safe there: a list that lost or mixed up
    # entries under threads would differ from the same list read on its own.
    import easyadmin_apps_core as core

    document = model(splunk)
    in_model = {}
    for obj in document["objects"]:
        in_model.setdefault(obj["type"], set()).add(obj["key"])
    listed_types = 0
    for type_id, spec in core.TYPES.items():
        try:
            entries = splunk.request("GET", "/servicesNS/-/-/%s" % spec["endpoint"],
                                     {"count": 0, "f": "disabled"})["entry"]
        except SplunkError:
            continue  # a type the admin may not list: the model warns about it instead
        listed_types += 1
        direct = set()
        for entry in entries:
            built = core.build_object(type_id, {"name": entry.get("name"), "id": entry.get("id"),
                                                "acl": entry.get("acl") or {}, "links": entry.get("links") or {},
                                                "fields": entry.get("fields") or {},
                                                "content": entry.get("content") or {}})
            if built["name"] and built["app"]:
                direct.add(built["key"])
        assert in_model.get(type_id, set()) == direct, type_id
    assert listed_types >= 10


def test_model_reports_how_long_the_server_took(splunk):
    # Proves the handler that answered is the one that lists in parallel (a
    # persistent handler can keep serving old code after a deploy).
    document = model(splunk)
    assert isinstance(document["server_ms"], int) and document["server_ms"] >= 0


def _share_with_app_as(splunk, name, owner):
    splunk.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(name),
                   {"sharing": "app", "owner": owner, "perms.read": "*", "perms.write": "admin"})


def test_a_shared_object_keeps_a_deleted_owner_and_the_model_says_who_exists(splunk, sandbox, objects):
    """Observed on 10.x: an object shared with its app keeps its owner after that user is deleted, and the
    model's users list no longer has the name. That is what the page's "Owner no longer exists" finds.

    Never make a PRIVATE object for a user this test deletes: splunkd stops listing it, and it cannot be deleted
    through REST while the user is gone, so it would stay on the dev box."""
    user, _password = sandbox.create_user(roles=["user"], label="easyadmin_orphan")
    name = objects.macro()
    _share_with_app_as(splunk, name, user)
    before = model(splunk)
    assert find(before, "macro", name)["owner"] == user
    assert user in before["users"]
    splunk.request("DELETE", "/services/authentication/users/%s" % q(user))
    # Already deleted: splunkd answers 400 (not 404) for a second delete, so the sandbox must not repeat it.
    sandbox.created.remove(("user", user))
    after = model(splunk)
    assert find(after, "macro", name)["owner"] == user
    assert user not in after["users"]
    assert after["users_complete"] is True


def test_the_users_list_is_complete_only_for_a_full_administrator(splunk, sandbox):
    """Observed: without edit_user splunkd lists only the caller, and with edit_user alone only the users the
    caller may grant, so the page may call an owner gone only when users_complete is true."""
    assert model(splunk)["users_complete"] is True
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_uc")
    plain = model(splunk.as_user(user, password))
    assert plain["users_complete"] is False and plain["users"] == [user]
    editor_role = sandbox.create_role(label="easyadmin_uc_e", imported_roles="user", capabilities="edit_user")
    editor, editor_password = sandbox.create_user(roles=[editor_role], label="easyadmin_uc_e")
    assert model(splunk.as_user(editor, editor_password))["users_complete"] is False
