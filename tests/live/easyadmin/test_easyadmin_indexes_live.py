"""Live tests for easyadmin's index management endpoint on a real Splunk instance.

The unit suite proves the model and the write rules against a fake gateway; these prove the
handler's real calls to splunkd read and write an index, and pin what the design rests on
(observed on 10.6.1, item 199): all six settings apply without a restart, and a write must go to
the app that defines the index.

The environment guard and ``sandbox`` do not snapshot indexes, so the one index these tests
change, ``splk_test``, is put back by the fixture below and read back to prove it. They only ever
RAISE its limits (a larger retention, a larger total size, a home and a cold limit far above its
size), so no test data can be frozen by a test, even if the restore were interrupted.
"""

import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError
from splk.sandbox import is_sandbox_name, new_name

from test_easyadmin_recent_changes_live import app_oneshot, view_search

ENDPOINT = "/services/easyadmin/indexes"
INDEX = "splk_test"
FIELDS = ("frozenTimePeriodInSecs", "maxTotalDataSizeMB", "homePath.maxDataSizeMB",
          "coldPath.maxDataSizeMB", "maxDataSize", "maxHotBuckets")
VIEW_ROW_TIMEOUT = 90


def _quote(name):
    return urllib.parse.quote(name, safe="")


def _entry(client, name=INDEX):
    return client.request("GET", "/services/data/indexes/%s" % _quote(name))["entry"][0]


def _values(client):
    content = _entry(client)["content"]
    return {field: str(content[field]) for field in FIELDS}


def _change(field, value, previous, index=INDEX):
    return {"index": index, "field": field, "value": value, "previous": previous}


def _submit(client, changes):
    # Form-encoded with the list as JSON in one field: one of the two body shapes the endpoint
    # accepts (the page sends JSON).
    return client.request("POST", ENDPOINT, {"changes": json.dumps(changes)})


def _model(client):
    return client.request("GET", ENDPOINT)


def _row(document, name=INDEX):
    return next(i for i in document["indexes"] if i["name"] == name)


def _raised(values):
    """Values that only loosen a limit, each different from the current one."""
    hot = "7" if values["maxHotBuckets"] != "7" else "8"
    return {
        "frozenTimePeriodInSecs": str(int(values["frozenTimePeriodInSecs"]) + 1000),
        "maxTotalDataSizeMB": str(int(values["maxTotalDataSizeMB"]) + 1000),
        # 0 means no limit, so a limit is a tightening in principle; 5,000,000 MB is far above the
        # size of splk_test (a few MB), so nothing can be frozen by it.
        "homePath.maxDataSizeMB": "5000000" if values["homePath.maxDataSizeMB"] != "5000000" else "5000001",
        "coldPath.maxDataSizeMB": "5000000" if values["coldPath.maxDataSizeMB"] != "5000000" else "5000001",
        "maxDataSize": "auto_high_volume" if values["maxDataSize"] != "auto_high_volume" else "auto",
        "maxHotBuckets": hot,
    }


@pytest.fixture
def index(splunk):
    """splk_test, put back (and checked) after the test."""
    try:
        entry = _entry(splunk)
    except SplunkError as error:
        pytest.fail("The splk_test index is needed by the live tests and could not be read: %s" % error)
    app = entry["acl"]["app"]
    original = _values(splunk)
    yield {"app": app, "original": original}
    splunk.request("POST", "/servicesNS/nobody/%s/data/indexes/%s" % (_quote(app), INDEX), original)
    assert _values(splunk) == original, "splk_test was not put back"


def test_the_model_lists_the_index_with_what_splunkd_reports(splunk, index):
    document = _model(splunk)
    row = _row(document)
    assert row["app"] == index["app"]
    assert row["values"] == index["original"]
    assert row["editable"] is True and row["reason"] is None
    assert row["datatype"] == "event" and row["disabled"] is False
    assert row["internal"] is False
    assert document["can_edit"] is True
    assert [f["name"] for f in document["fields"]] == list(FIELDS)
    assert document["user_name"] == splunk.request(
        "GET", "/services/authentication/current-context")["entry"][0]["content"]["username"]


def test_a_metrics_index_is_listed_as_metrics_and_an_internal_one_as_internal(splunk):
    rows = {r["name"]: r for r in _model(splunk)["indexes"]}
    assert rows["_metrics"]["datatype"] == "metric"
    assert rows["_internal"]["internal"] is True
    assert rows["_internal"]["app"] == "system"
    # An index with events says when they start and end, in epoch seconds.
    assert rows["_internal"]["earliest"] and rows["_internal"]["latest"] >= rows["_internal"]["earliest"]


def test_all_six_settings_are_saved_read_back_and_need_no_restart(splunk, index):
    wanted = _raised(index["original"])
    restart_before = splunk.restart_required()
    summary = _submit(splunk, [_change(field, wanted[field], index["original"][field]) for field in FIELDS])
    assert summary["updated"] == 1 and summary["failed"] == 0, summary
    assert _values(splunk) == wanted
    assert _row(_model(splunk))["values"] == wanted
    assert splunk.restart_required() == restart_before


def test_a_value_changed_elsewhere_since_the_page_loaded_is_refused_and_nothing_is_written(splunk, index):
    wanted = _raised(index["original"])
    summary = _submit(splunk, [_change("maxHotBuckets", wanted["maxHotBuckets"], "not-what-it-was")])
    assert summary["failed"] == 1 and summary["updated"] == 0
    assert summary["results"][0]["message"].startswith("Changed elsewhere since the page loaded: maxHotBuckets.")
    assert _values(splunk) == index["original"]


def test_a_value_splunkd_refuses_never_reaches_it_and_the_whole_request_is_refused(splunk, index):
    wanted = _raised(index["original"])
    with pytest.raises(SplunkError) as error:
        _submit(splunk, [_change("maxTotalDataSizeMB", wanted["maxTotalDataSizeMB"], index["original"]["maxTotalDataSizeMB"]),
                         _change("maxDataSize", "1048577", index["original"]["maxDataSize"])])
    assert error.value.status == 400
    assert "max bucket size for index %s is too large" % INDEX in str(error.value)
    assert _values(splunk) == index["original"]


def test_an_index_the_caller_cannot_see_is_refused_and_nothing_is_written(splunk, index):
    with pytest.raises(SplunkError) as error:
        _submit(splunk, [_change("maxHotBuckets", "7", "3", index="splktest_no_such_index")])
    assert error.value.status == 400
    assert "no index called" in str(error.value)
    assert _values(splunk) == index["original"]


def test_a_user_without_indexes_edit_sees_the_list_read_only_and_cannot_write(splunk, sandbox, index):
    """The endpoint adds no privilege: splunkd (and the page's own re-read of can_write) refuse the write."""
    plain, password = sandbox.create_user(roles=["user"], label="easyadmin_ix")
    client = splunk.as_user(plain, password)
    document = _model(client)
    assert document["can_edit"] is False
    row = _row(document)
    assert row["editable"] is False and "indexes_edit" in row["reason"]
    wanted = _raised(index["original"])
    try:
        summary = _submit(client, [_change("maxHotBuckets", wanted["maxHotBuckets"], index["original"]["maxHotBuckets"])])
    except SplunkError as error:
        assert error.status in (400, 403), error
    else:
        assert summary["updated"] == 0 and summary["failed"] == 1, summary
        assert summary["results"][0]["status"] == "error"
    assert _values(splunk) == index["original"]


def test_an_oversized_save_is_refused_before_anything_is_read(splunk, index):
    cap = 16 * 1024 * 1024
    body = {"changes": [_change("maxHotBuckets", "7", index["original"]["maxHotBuckets"])], "pad": "x" * (cap + 1024)}
    with pytest.raises(SplunkError) as error:
        splunk.request("POST", ENDPOINT, json_body=body)
    assert error.value.status == 413
    assert "one save can send at most 16 MB" in str(error.value)
    assert _values(splunk) == index["original"]


# ---------------------------------------------------------------- Recent changes

def _view_rows(splunk, me, action, where):
    """The Recent changes table's own search, run in the app's namespace as ``me``."""
    spl = view_search(action=action) + " | where " + where
    deadline = time.time() + VIEW_ROW_TIMEOUT
    while True:
        rows = app_oneshot(splunk, me, spl)
        if rows or time.time() >= deadline:
            return rows
        time.sleep(3)


@pytest.fixture
def me(splunk):
    context = splunk.request("GET", "/services/authentication/current-context")
    return context["entry"][0]["content"]["username"]


def test_a_save_reaches_recent_changes_as_an_index_edit_by_the_caller(splunk, index, me):
    wanted = _raised(index["original"])
    old = index["original"]["maxHotBuckets"]
    summary = _submit(splunk, [_change("maxHotBuckets", wanted["maxHotBuckets"], old)])
    assert summary["updated"] == 1, summary
    rows = _view_rows(splunk, me, "edit_index", 'Changed="%s" AND Details LIKE "%%maxHotBuckets%%%s%%"' % (INDEX, wanted["maxHotBuckets"]))
    assert rows, "no Recent changes row for the edit within %ds" % VIEW_ROW_TIMEOUT
    row = rows[0]
    assert (row["User"], row["Page"], row["Action"], row["Result"]) == (me, "Index management", "Edit index", "Applied")
    assert '"maxHotBuckets": ["%s", "%s"]' % (old, wanted["maxHotBuckets"]) in row["Details"]


def test_a_refused_edit_reads_as_not_applied_and_an_oversized_save_names_the_page(splunk, index, me):
    summary = _submit(splunk, [_change("maxHotBuckets", "7", "stale")])
    assert summary["failed"] == 1
    rows = _view_rows(splunk, me, "edit_index", 'Changed="%s" AND Result="Not applied"' % INDEX)
    assert rows and rows[0]["Page"] == "Index management"
    cap = 16 * 1024 * 1024
    with pytest.raises(SplunkError):
        splunk.request("POST", ENDPOINT, json_body={"changes": [], "pad": "x" * (cap + 1024)})
    big = _view_rows(splunk, me, "save", 'Page="Index management"')
    assert big and big[0]["Action"] == "Save (too large)"


# ================================================================ create and clone (item 200)
#
# Every index here is a throwaway ``splktest_`` index. The ``index_sandbox`` fixture
# (tests/easyadmin_index_sandbox.py) records each name before the create is sent, deletes what a
# test made in the app that defines it, pass or fail, and fails the test if splunkd still lists
# one; a session sweep removes any a killed run left. No test creates an index called ``default``
# (observed to rewrite the defaults of every index in its app).

def _names(client):
    return {e["name"] for e in client.request("GET", "/services/data/indexes", {"count": 0, "datatype": "all"})["entry"]}


def _create(client, index_sandbox, new_indexes, changes=()):
    for item in new_indexes:
        if is_sandbox_name(item["name"]):   # an existing index (splk_test) is never ours to delete
            index_sandbox.track(item["name"])
    return client.request("POST", ENDPOINT, {"new_indexes": json.dumps(list(new_indexes)),
                                              "changes": json.dumps(list(changes))})


def _spec(name, datatype="event", app="search", clone_of=None, values=None):
    return {"name": name, "datatype": datatype, "app": app, "clone_of": clone_of, "values": values or {}}


def test_the_endpoint_serves_the_new_code(splunk):
    """The persist handler can answer from old code after a deploy: prove which code runs first."""
    document = _model(splunk)
    assert "search" in [a["name"] for a in document["apps"]], document.get("apps")
    assert document["default_app"] == "search" and document["max_new"] == 100 and document["name_max"] == 100


def test_the_model_offers_enabled_writable_apps_and_not_a_disabled_one(splunk):
    document = _model(splunk)
    offered = {a["name"] for a in document["apps"]}
    listed = {e["name"]: e for e in splunk.request("GET", "/services/apps/local", {"count": 0})["entry"]}
    for name in offered:
        assert listed[name]["content"]["disabled"] is False
        assert listed[name]["acl"]["can_write"] is True
    disabled = [n for n, e in listed.items() if e["content"]["disabled"]]
    assert not offered & set(disabled), "a disabled app is offered"


def test_a_new_event_index_is_created_in_the_chosen_app_with_its_settings_and_needs_no_restart(splunk, index_sandbox):
    name = new_name("eaix")
    restart_before = splunk.restart_required()
    summary = _create(splunk, index_sandbox, [_spec(name, values={
        "frozenTimePeriodInSecs": "86400", "maxHotBuckets": "5", "maxTotalDataSizeMB": "1000"})])
    assert summary["results"] == [{"index": name, "status": "created", "created": True, "message": ""}]
    assert summary["created"] == 1 and summary["failed"] == 0
    entry = _entry(splunk, name)
    assert entry["acl"]["app"] == "search"
    content = entry["content"]
    assert content["datatype"] == "event"
    assert str(content["frozenTimePeriodInSecs"]) == "86400" and str(content["maxHotBuckets"]) == "5"
    assert str(content["maxTotalDataSizeMB"]) == "1000"
    # A path is Splunk's own: the index's data folder is under its name (the literal text differs
    # between installs, so only what the path expands to is asserted).
    assert content["homePath_expanded"].endswith("/%s/db" % name), content["homePath_expanded"]
    assert splunk.restart_required() == restart_before
    assert name in [r["name"] for r in _model(splunk)["indexes"]]


def test_a_new_metrics_index_in_another_app_is_a_metrics_index_there(splunk, index_sandbox):
    name = new_name("eaixm")
    apps = [a["name"] for a in _model(splunk)["apps"]]
    assert "easyadmin" in apps, "premise: the app under test is writable by the live admin"
    summary = _create(splunk, index_sandbox, [_spec(name, datatype="metric", app="easyadmin")])
    assert summary["created"] == 1, summary
    entry = _entry(splunk, name)
    assert entry["content"]["datatype"] == "metric" and entry["acl"]["app"] == "easyadmin"
    row = _row(_model(splunk), name)
    assert row["datatype"] == "metric" and row["app"] == "easyadmin"


def test_a_clone_has_its_sources_datatype_and_settings_and_default_paths(splunk, index_sandbox, index):
    name = new_name("eaixc")
    source = _row(_model(splunk))
    summary = _create(splunk, index_sandbox, [_spec(name, datatype=None, app="easyadmin", clone_of=INDEX,
                                           values=dict(source["values"]))])
    assert summary["created"] == 1 and summary["failed"] == 0, summary
    entry = _entry(splunk, name)
    assert entry["content"]["datatype"] == "event"
    assert _row(_model(splunk), name)["values"] == source["values"]
    assert entry["content"]["homePath_expanded"].endswith("/%s/db" % name), entry["content"]["homePath_expanded"]
    # Nothing was copied from the source but settings: no events, and the source is as it was.
    assert _values(splunk) == index["original"]


@pytest.mark.parametrize("make_bad", [
    lambda: "default",
    lambda: "kvstore",
    lambda: "Main",
    lambda: "x.y",
    lambda: "_x",
    lambda: "a" * 101,
])
def test_a_name_that_is_refused_creates_nothing(splunk, index_sandbox, make_bad):
    before = _names(splunk)
    with pytest.raises(SplunkError) as error:
        splunk.request("POST", ENDPOINT, {"new_indexes": json.dumps([_spec(make_bad())])})
    assert error.value.status == 400 and "New index 1:" in str(error.value)
    assert _names(splunk) == before


def test_an_unknown_or_unwritable_app_and_a_bad_datatype_or_value_create_nothing(splunk, index_sandbox):
    before = _names(splunk)
    name = new_name("eaixbad")
    disabled = [e["name"] for e in splunk.request("GET", "/services/apps/local", {"count": 0})["entry"]
                if e["content"]["disabled"]]
    cases = [_spec(name, app="splktest_no_such_app"), _spec(name, datatype="nonsense"),
             _spec(name, values={"maxHotBuckets": "0"}), _spec(name, values={"homePath": "/tmp/x"}),
             _spec(name, datatype=None, clone_of="splktest_no_such_index")]
    if disabled:
        cases.append(_spec(name, app=disabled[0]))
    for case in cases:
        index_sandbox.track(name)
        with pytest.raises(SplunkError) as error:
            splunk.request("POST", ENDPOINT, {"new_indexes": json.dumps([case])})
        assert error.value.status == 400, (case, str(error.value))
    assert _names(splunk) == before


def test_a_name_in_use_fails_that_index_only_and_the_others_in_the_request_are_created(splunk, index_sandbox):
    good = new_name("eaixok")
    summary = _create(splunk, index_sandbox, [_spec(INDEX), _spec(good)])
    assert [r["status"] for r in summary["results"]] == ["error", "created"], summary
    assert summary["results"][0]["created"] is False
    assert summary["results"][0]["message"] == 'Not created: An index named "%s" already exists.' % INDEX
    assert summary["created"] == 1 and summary["failed"] == 1
    assert good in _names(splunk)
    # Case does not make a name new: splunkd compares them case-insensitively, and so does the page.
    with pytest.raises(SplunkError) as error:
        splunk.request("POST", ENDPOINT, {"new_indexes": json.dumps([_spec(INDEX.upper())])})
    assert error.value.status == 400 and "lower case" in str(error.value)


def test_an_edit_and_a_create_in_one_save_both_land(splunk, index_sandbox, index):
    name = new_name("eaixboth")
    wanted = _raised(index["original"])
    summary = _create(splunk, index_sandbox, [_spec(name)],
                      changes=[_change("maxHotBuckets", wanted["maxHotBuckets"], index["original"]["maxHotBuckets"])])
    assert summary["created"] == 1 and summary["updated"] == 1 and summary["failed"] == 0, summary
    assert _values(splunk)["maxHotBuckets"] == wanted["maxHotBuckets"]


def test_a_user_with_indexes_edit_is_offered_only_apps_it_can_write_and_cannot_create_in_others(splunk, sandbox, index_sandbox):
    role = sandbox.create_role(label="easyadmin_ixe", imported_roles="user")
    splunk.request("POST", "/services/authorization/roles/%s" % role, {"capabilities": "indexes_edit"})
    user, password = sandbox.create_user(roles=[role], label="easyadmin_ixe")
    client = splunk.as_user(user, password)
    document = _model(client)
    assert document["can_edit"] is True
    # What this account may write is Splunk's own answer (acl.can_write as this user): the offer
    # is exactly that, and never search, which splunkd itself would have let this role create in.
    writable = {e["name"] for e in client.request("GET", "/services/apps/local", {"count": 0})["entry"]
                if e["acl"].get("can_write") and not e["content"]["disabled"]}
    assert {a["name"] for a in document["apps"]} == writable
    assert "search" not in writable and "search" not in {a["name"] for a in document["apps"]}
    name = new_name("eaixnoapp")
    index_sandbox.track(name)
    before = _names(splunk)
    with pytest.raises(SplunkError) as error:
        client.request("POST", ENDPOINT, {"new_indexes": json.dumps([_spec(name, app="search")])})
    assert error.value.status == 400 and "app must be an enabled app you can write to" in str(error.value)
    assert _names(splunk) == before


def test_a_plain_user_cannot_create_an_index(splunk, sandbox, index_sandbox):
    plain, password = sandbox.create_user(roles=["user"], label="easyadmin_ixp")
    client = splunk.as_user(plain, password)
    assert _model(client)["apps"] == []
    name = new_name("eaixplain")
    index_sandbox.track(name)
    before = _names(splunk)
    with pytest.raises(SplunkError) as error:
        client.request("POST", ENDPOINT, {"new_indexes": json.dumps([_spec(name)])})
    assert error.value.status in (400, 403), str(error.value)
    assert _names(splunk) == before


def test_a_created_index_reaches_recent_changes_as_create_index_applied(splunk, index_sandbox, me):
    name = new_name("eaixrc")
    summary = _create(splunk, index_sandbox, [_spec(name, values={"maxHotBuckets": "4"})])
    assert summary["created"] == 1
    rows = _view_rows(splunk, me, "create_index", 'Changed="%s"' % name)
    assert rows, "no Recent changes row for the create within %ds" % VIEW_ROW_TIMEOUT
    row = rows[0]
    assert (row["User"], row["Page"], row["Action"], row["Result"]) == (me, "Index management", "Create index", "Applied")
    assert '"maxHotBuckets": "4"' in row["Details"]
