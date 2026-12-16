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
