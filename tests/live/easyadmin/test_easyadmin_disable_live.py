"""Live tests for Disable and Enable on App management (/services/easyadmin/apps, ``disabled``).

What the plan step observed on 10.6.1, pinned here:
- ``<object>/disable`` and ``/enable`` flip ``content.disabled`` and keep the owner, sharing and
  roles; repeating one answers 200 and changes nothing, so "already disabled" is told by reading;
- data models list a ``disable`` action and answer both calls with HTTP 400;
- posting ``disabled=`` to a lookup definition answers 404 and wipes its keys, so the endpoint only
  ever calls the two actions;
- after a private object is shared it lives under ``nobody``: an action sent to the old namespace
  answered 200 and made a second, private, disabled copy.

Every test makes its own ``easyadmin_live_*`` objects in ``search`` and deletes them wherever they
end up.
"""

import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/easyadmin/apps"
SHIPPED_REPORT = "instrumentation.anonymized.eventsByTime"


def q(name):
    return urllib.parse.quote(name, safe="")


def model(client):
    return client.request("GET", ENDPOINT)


def apply(client, changes):
    return client.request("POST", ENDPOINT, json_body={"changes": changes})


def find(document, type_id, name, app="search"):
    found = [o for o in document["objects"] if o["type"] == type_id and o["name"] == name and o["app"] == app]
    return found[0] if found else None


def ref(obj, **edits):
    out = {"type": obj["type"], "ns": obj["ns"], "app": obj["app"], "name": obj["name"]}
    out.update(edits)
    return out


def entry_of(splunk, endpoint, name, ns="nobody", app="search"):
    return splunk.request("GET", "/servicesNS/%s/%s/%s/%s" % (q(ns), q(app), endpoint, q(name)))["entry"][0]


def is_disabled(entry):
    return str(entry["content"].get("disabled")).lower() in ("1", "true")


def who_can(entry):
    """What an enable or disable must not change: the object's owner, sharing, app and roles."""
    acl = entry["acl"]
    return {"owner": acl["owner"], "sharing": acl["sharing"], "app": acl["app"], "perms": acl.get("perms")}


# type id -> (endpoint, the form that creates one, how the name is made)
def _forms(name):
    return {
        "macro": ("admin/macros", {"name": name, "definition": "index=_internal"}),
        "eventtype": ("saved/eventtypes", {"name": name, "search": "index=_internal"}),
        "savedsearch": ("saved/searches", {"name": name, "search": "index=_internal | head 1"}),
        "transform": ("data/transforms/extractions", {"name": name, "REGEX": "(\\d+)", "FORMAT": "num::$1"}),
        "lookupdef": ("data/transforms/lookups", {"name": name, "filename": "easyadmin_live_missing.csv"}),
        "timerange": ("data/ui/times", {"name": name, "label": "Easyadmin live", "earliest_time": "-1d",
                                        "latest_time": "now"}),
        "workflow": ("data/ui/workflow-actions", {"name": name, "type": "link", "label": "Easyadmin live",
                                                  "link.uri": "https://example.invalid/$@field$",
                                                  "link.target": "blank", "fields": "easyadmin_live_f"}),
        "collection": ("storage/collections/config", {"name": name}),
        "view": ("data/ui/views", {"name": name, "eai:data": '<dashboard version="1.1"><label>Live</label></dashboard>'}),
        "tag": ("saved/fvtags", {"name": name + "=v", "tag.0": "easyadmin_live_a"}),
    }


TYPES = ["macro", "eventtype", "savedsearch", "transform", "lookupdef", "timerange", "workflow", "collection",
         "view", "tag"]


@pytest.fixture
def make(splunk):
    """Create an object of a type in ``search``; delete it from every namespace afterwards."""
    made = []

    def create(type_id, owner="nobody", suffix=""):
        name = "easyadmin_live_dis_%d_%d%s" % (int(time.time() * 1000), len(made), suffix)
        endpoint, form = _forms(name)[type_id]
        splunk.request("POST", "/servicesNS/%s/search/%s" % (q(owner), endpoint), form)
        stored = form["name"]
        made.append((endpoint, stored, owner))
        return stored

    def track(endpoint, name, owner="nobody"):
        made.append((endpoint, name, owner))

    create.track = track
    yield create
    for endpoint, name, owner in reversed(made):
        for ns in {owner, "nobody", "admin"}:
            try:
                splunk.request("DELETE", "/servicesNS/%s/search/%s/%s" % (q(ns), endpoint, q(name)))
            except SplunkError:
                pass


@pytest.mark.parametrize("type_id", TYPES)
def test_disable_and_enable_flip_the_state_and_keep_owner_sharing_and_roles(splunk, make, type_id):
    name = make(type_id)
    endpoint = _forms(name)[type_id][0]
    obj = find(model(splunk), type_id, name)
    assert obj is not None and obj["toggleable"] is True and obj["toggle_reason"] is None and obj["disabled"] is False
    before = who_can(entry_of(splunk, endpoint, name))
    assert not is_disabled(entry_of(splunk, endpoint, name)), "the premise: it starts enabled"

    result = apply(splunk, [ref(obj, disabled=True)])
    assert (result["applied"], result["failed"]) == (1, 0), result
    assert result["results"][0]["message"].startswith("Disabled ")
    # Read back and checked, so the page draws it as a plain success.
    assert result["results"][0]["unchecked"] is False
    assert is_disabled(entry_of(splunk, endpoint, name))
    assert who_can(entry_of(splunk, endpoint, name)) == before
    assert find(model(splunk), type_id, name)["disabled"] is True

    result = apply(splunk, [ref(find(model(splunk), type_id, name), disabled=False)])
    assert (result["applied"], result["failed"]) == (1, 0), result
    assert result["results"][0]["message"].startswith("Enabled ")
    assert not is_disabled(entry_of(splunk, endpoint, name))
    assert who_can(entry_of(splunk, endpoint, name)) == before


def test_a_lookup_definition_keeps_every_key_through_disable_and_enable(splunk, make):
    # Posting disabled= to the definition answered 404 and left only "disabled = 1": the endpoint
    # must keep to the two actions.
    collection = make("collection")
    name = "easyadmin_live_dis_lk_%d" % int(time.time() * 1000)
    splunk.request("POST", "/servicesNS/nobody/search/data/transforms/lookups",
                   {"name": name, "external_type": "kvstore", "collection": collection, "fields_list": "_key, a"})
    make.track("data/transforms/lookups", name)

    def keys():
        content = entry_of(splunk, "data/transforms/lookups", name)["content"]
        return {k: content.get(k) for k in ("external_type", "collection", "fields_list")}
    before = keys()
    assert before["external_type"] == "kvstore" and before["collection"] == collection, before
    obj = find(model(splunk), "lookupdef", name)
    assert apply(splunk, [ref(obj, disabled=True)])["applied"] == 1
    assert keys() == before
    assert apply(splunk, [ref(find(model(splunk), "lookupdef", name), disabled=False)])["applied"] == 1
    assert keys() == before


def test_a_private_object_stays_private_when_disabled(splunk, make):
    name = make("macro", owner="admin")
    obj = find(model(splunk), "macro", name)
    assert obj["sharing"] == "user" and obj["ns"] == "admin"
    assert apply(splunk, [ref(obj, disabled=True)])["applied"] == 1
    entry = entry_of(splunk, "admin/macros", name, ns="admin")
    assert is_disabled(entry) and entry["acl"]["sharing"] == "user" and entry["acl"]["owner"] == "admin"


def test_sharing_and_disabling_in_one_apply_leaves_one_disabled_shared_object(splunk, make):
    # Sent to the old admin namespace, the disable made a second, private, disabled macro and left
    # the shared one enabled.
    name = make("macro", owner="admin")
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, disabled=True, acl={"sharing": "app", "owner": "nobody",
                                                         "read": ["*"], "write": ["admin"]})])
    assert (result["applied"], result["failed"]) == (1, 0), result
    assert result["results"][0]["message"] == 'Changed the permissions of search macro "%s" and disabled it.' % name
    found = splunk.request("GET", "/servicesNS/-/search/admin/macros", {"count": 0, "search": "name=" + name})["entry"]
    mine = [e for e in found if e["name"] == name]
    assert len(mine) == 1, [(e["acl"]["owner"], e["acl"]["sharing"]) for e in mine]
    assert mine[0]["acl"]["sharing"] == "app" and is_disabled(mine[0])


def test_a_move_and_a_disable_in_one_apply_disable_it_in_the_new_app(splunk, make):
    name = make("macro")
    obj = find(model(splunk), "macro", name)
    result = apply(splunk, [ref(obj, move_to="launcher", disabled=True)])
    assert (result["applied"], result["failed"]) == (1, 0), result
    assert result["results"][0]["message"] == 'Moved search macro "%s" to "launcher" and disabled it.' % name
    moved = entry_of(splunk, "admin/macros", name, app="launcher")
    assert moved["acl"]["app"] == "launcher" and is_disabled(moved)


def test_an_object_already_in_the_state_is_skipped(splunk, make):
    name = make("macro")
    obj = find(model(splunk), "macro", name)
    assert apply(splunk, [ref(obj, disabled=True)])["applied"] == 1
    result = apply(splunk, [ref(obj, disabled=True)])
    assert (result["applied"], result["failed"]) == (0, 0), result
    assert result["results"][0]["status"] == "skipped"
    assert result["results"][0]["message"] == 'Search macro "%s" was already disabled; nothing was changed.' % name
    assert is_disabled(entry_of(splunk, "admin/macros", name))


def test_a_data_model_is_not_offered_and_a_forged_request_writes_nothing(splunk):
    # splunkd lists "disable" for a data model and answers 400 to it.
    name = "easyadmin_live_dis_dm_%d" % int(time.time() * 1000)
    body = {"modelName": name, "displayName": "Easyadmin live probe", "description": "",
            "objectSummary": {"Event-Based": 1, "Transaction-Based": 0, "Search-Based": 0},
            "objects": [{"objectName": "root", "displayName": "Root", "parentName": "BaseEvent",
                         "comment": "", "fields": [], "calculations": [], "lineage": "root",
                         "constraints": [{"search": "index=_internal", "owner": "root"}]}],
            "objectNameList": ["root"]}
    splunk.request("POST", "/servicesNS/nobody/search/datamodel/model", {"name": name, "description": json.dumps(body)})
    try:
        entry = entry_of(splunk, "datamodel/model", name)
        assert "disable" in entry["links"], "the premise: splunkd lists the action"
        obj = find(model(splunk), "datamodel", name)
        assert obj["toggleable"] is False and obj["toggle_reason"] == "type"
        with pytest.raises(SplunkError) as caught:
            apply(splunk, [ref(obj, disabled=True)])
        assert caught.value.status == 400
        assert "cannot be disabled or enabled" in str(caught.value)
        assert not is_disabled(entry_of(splunk, "datamodel/model", name))
    finally:
        try:
            splunk.request("DELETE", "/servicesNS/nobody/search/datamodel/model/%s" % q(name))
        except SplunkError:
            pass


def test_types_without_the_action_are_not_offered(splunk):
    document = model(splunk)
    kinds = {}
    for obj in document["objects"]:
        kinds.setdefault(obj["type"], []).append(obj)
    for type_id in ("extraction", "fieldalias", "calcfield", "autolookup", "lookupfile", "alertaction", "datamodel"):
        for obj in kinds.get(type_id, []):
            assert obj["toggleable"] is False and obj["toggle_reason"] == "type", (type_id, obj["name"])


def _a_shipped_disabled_report(splunk):
    """A report that ships in a default folder, disabled and unscheduled, or None.

    Not ``instrumentation.anonymized.eventsByTime``: test_easyadmin_local_changes_live pins that
    report's local layer, and no REST call removes a key again, so a toggle here would leave a
    ``disabled`` key in its local file for good and turn that test red.
    """
    candidates = [o for o in model(splunk)["objects"]
                  if o["type"] == "savedsearch" and o["removable"] is False and o["disabled"] is True
                  and o["toggleable"] is True and o["name"] != SHIPPED_REPORT]
    for obj in candidates[:25]:
        entry = entry_of(splunk, "saved/searches", obj["name"], ns=obj["ns"], app=obj["app"])
        if is_disabled(entry) and str(entry["content"].get("is_scheduled")) in ("0", "false", "False"):
            return obj
    return None


def test_a_shipped_default_report_can_be_enabled_and_disabled_and_keeps_its_lock(splunk):
    obj = _a_shipped_disabled_report(splunk)
    if obj is None:
        pytest.skip("no shipped report here is disabled, unscheduled and toggleable")
    endpoint, name, app = "saved/searches", obj["name"], obj["app"]
    before = who_can(entry_of(splunk, endpoint, name, ns=obj["ns"], app=app))
    assert obj["movable"] is False and obj["removable"] is False
    try:
        result = apply(splunk, [ref(obj, disabled=False)])
        assert (result["applied"], result["failed"]) == (1, 0), result
        entry = entry_of(splunk, endpoint, name, ns=obj["ns"], app=app)
        assert not is_disabled(entry)
        assert who_can(entry) == before
        after = find(model(splunk), "savedsearch", name, app=app)
        assert after["movable"] is False and after["removable"] is False
        # Delete stays refused.
        assert apply(splunk, [ref(after, delete=True)])["failed"] == 1
    finally:
        current = find(model(splunk), "savedsearch", name, app=app)
        if current and not current["disabled"]:
            apply(splunk, [ref(current, disabled=True)])
    assert is_disabled(entry_of(splunk, endpoint, name, ns=obj["ns"], app=app))


def test_an_account_that_cannot_write_the_object_is_not_offered_it_and_a_forged_request_changes_nothing(
        splunk, sandbox, make):
    name = make("macro")
    user, password = sandbox.create_user(roles=["user"], label="easyadmin_dis_ro")
    client = splunk.as_user(user, password)
    obj = find(model(client), "macro", name)
    assert obj is not None
    assert obj["toggleable"] is False and obj["toggle_reason"] == "no_write", obj
    result = apply(client, [ref(obj, disabled=True)])
    assert (result["applied"], result["failed"]) == (0, 1), result
    assert result["results"][0]["message"]
    assert not is_disabled(entry_of(splunk, "admin/macros", name))
