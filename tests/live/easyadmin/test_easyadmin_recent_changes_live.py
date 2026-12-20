"""Live tests for the Recent changes page: what Splunk makes of easyadmin.log.

Nothing here seeds data: each test makes a real change through the app's own
endpoints (on throwaway roles, users and macros from ``sandbox``), waits for its
line to reach _internal and reads it back through the fields props.conf gives the
log and through the view's own search. The ``splk_test`` index is not used: the
log is the data under test.

The searches run through the default search namespace, not the app's, so a field
that shows here proves the ``[props]`` export reaches other apps.
"""

import json
import random
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from splk.rest import SplunkError
from splk.sandbox import new_name

import easyadmin_live_support as ea

VIEW = Path(__file__).resolve().parents[3] / "apps" / "easyadmin" / "default" / "data" / "ui" / "views" / "recent_changes.xml"
APPS_ENDPOINT = "/services/easyadmin/apps"
USERS_ENDPOINT = "/services/easyadmin/users"
CONF_ENDPOINT = "/services/easyadmin/conf"


def q(name):
    return urllib.parse.quote(name, safe="")


def app_oneshot(client, user, spl, earliest="-15m", latest="now"):
    """Run ``spl`` in the easyadmin app's namespace as ``user``, where its macros are visible.

    The macros are private to the app (they are not exported), so the default search
    namespace cannot expand them; the page runs in the app's context, and so does this.
    """
    query = spl.strip()
    if not (query.startswith("|") or query.startswith("search ")):
        query = "search " + query
    data = client.request("POST", "/servicesNS/%s/easyadmin/search/jobs" % q(user),
                          {"search": query, "exec_mode": "oneshot", "count": 0,
                           "earliest_time": earliest, "latest_time": latest})
    return data.get("results", [])


def wait_for_rows(search, spl, timeout=90, earliest="-15m"):
    """Poll until ``spl`` returns a row (indexing the log takes a few seconds)."""
    deadline = time.time() + timeout
    while True:
        rows = search(spl, earliest, "now")
        if rows or time.time() >= deadline:
            return rows
        time.sleep(3)


def change(search, **where):
    """The one audit row for an object, as props.conf reads it."""
    clause = " ".join('%s="%s"' % (k, v) for k, v in where.items())
    rows = wait_for_rows(search, "`easyadmin_audit` | search %s | table _time user action object result" % clause)
    assert rows, "no easyadmin.log line for %s within 90s" % clause
    return rows


def view_search(user="*", action="*"):
    """The page's own table search, with its two filter tokens filled in as the page does."""
    query = ET.parse(str(VIEW)).getroot().find(".//table/search/query").text
    return query.replace("$ea_user|s$", json.dumps(user)).replace("$ea_action|s$", json.dumps(action))


@pytest.fixture
def me(splunk):
    """The name the token signs in as: what ``user`` must say for a change made with it."""
    context = splunk.request("GET", "/services/authentication/current-context")
    return context["entry"][0]["content"]["username"]


@pytest.fixture
def search(splunk, me):
    """The conftest's ``search``, but inside the easyadmin app so its macros expand."""
    def run(spl, earliest="-15m", latest="now"):
        return app_oneshot(splunk, me, spl, earliest, latest)
    return run


@pytest.fixture
def role(sandbox):
    return sandbox.create_role(label="easyadmin_rc", srchIndexesAllowed="main")


@pytest.fixture
def macros(splunk):
    made = []

    def make(app="search"):
        name = "easyadmin_live_rc_%d_%d" % (int(time.time() * 1000), len(made))
        splunk.request("POST", "/servicesNS/nobody/%s/admin/macros" % app, {"name": name, "definition": "index=_internal"})
        made.append(name)
        return name

    yield make
    for name in made:
        for app in ("search", "launcher"):
            try:
                splunk.request("DELETE", "/servicesNS/nobody/%s/admin/macros/%s" % (app, q(name)))
            except SplunkError:
                pass


# ------------------------------------------------------------ props.conf

def test_a_role_edit_reads_as_who_did_what_even_when_the_written_value_says_otherwise(splunk, search, role, me):
    """The role's search filter holds `user=splkevil action=delete`: automatic extraction would read action=delete."""
    previous = ea.loaded_value(ea.model(splunk), role, "srchFilter")
    summary = ea.submit(splunk, [ea.setting(role, "srchFilter", "user=splkevil action=delete", previous)])
    assert summary["results"][0]["status"] == "updated", summary
    rows = change(search, object=role)
    assert len(rows) == 1
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "edit_role", "Applied")


def test_a_refused_role_edit_is_not_applied(splunk, search, role, me):
    summary = ea.submit(splunk, [ea.grant(role, "easyadmin_no_such_capability", field="capabilities")])
    assert summary["failed"] == 1
    rows = change(search, object=role)
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "edit_role", "Not applied")


def test_a_created_role_is_listed_as_created(splunk, search, sandbox, me):
    name = new_name("easyadmin_rcnew")
    sandbox.track("role", name)
    assert ea.submit_json(splunk, {"new_roles": [{"name": name, "clone_of": None}]})["created"] == 1
    rows = change(search, object=name)
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "create_role", "Applied")


@pytest.mark.parametrize("zone", ["Australia/Sydney", "America/Los_Angeles"])
def test_a_change_by_a_user_in_another_time_zone_is_logged_at_the_time_it_was_made(splunk, search, sandbox, zone):
    """splunkd runs a request in its user's zone; the log's clock must not follow it.

    The owner's admin moved to Australia/Sydney and every line it caused was indexed 11 hours
    ahead, so no search up to now found it (23 live tests red on 2026-12-19).
    """
    target = sandbox.create_role(label="easyadmin_rctz", srchIndexesAllowed="main")
    editor = sandbox.create_role(label="easyadmin_rctzed", imported_roles="user", capabilities="edit_roles")
    name, password = sandbox.create_user(roles=[editor], label="easyadmin_rctzu", tz=zone)
    client = splunk.as_user(name, password)
    assert ea.submit(client, [ea.grant(target, "_audit")])["updated"] == 1
    rows = wait_for_rows(search, '`easyadmin_audit` | search object="%s" | eval ago=now()-_time | table _time ago user action' % target)
    assert rows, "no easyadmin.log line for %s up to now: a line dated ahead of now reads as missing" % target
    assert (rows[0]["user"], rows[0]["action"]) == (name, "edit_role")
    assert -30 <= float(rows[0]["ago"]) <= 300, rows[0]


def test_a_deleted_role_is_listed_as_deleted(splunk, search, sandbox, me):
    name = sandbox.create_role(label="easyadmin_rcdel")
    assert ea.submit_json(splunk, {"delete_roles": [name]})["deleted"] == 1
    rows = change(search, object=name)
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "delete_role", "Applied")
    page = wait_for_rows(search, view_search(action="delete_role") + ' | where Changed="%s"' % name)
    assert [(r["Action"], r["Page"], r["Result"]) for r in page] == [
        ("Delete role", "Role management", "Applied")]


def test_a_refused_role_delete_is_not_applied(splunk, search, sandbox, me):
    name = sandbox.create_role(label="easyadmin_rcdelno")
    user, _password = sandbox.create_user(roles=[name], label="easyadmin_rcdelu")
    assert ea.submit_json(splunk, {"delete_roles": [name]})["failed"] == 1
    rows = change(search, object=name)
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "delete_role", "Not applied")


def test_a_user_edit_names_the_user_changed(splunk, search, sandbox, role, me):
    user, _password = sandbox.create_user(roles=["user"], label="easyadmin_rcu")
    summary = splunk.request("POST", USERS_ENDPOINT, {"changes": json.dumps(
        [{"user": user, "field": "roles", "item": role, "grant": True}])})
    assert summary["updated"] == 1, summary
    rows = change(search, object=user)
    assert (rows[0]["user"], rows[0]["action"], rows[0]["result"]) == (me, "edit_user", "Applied")


def test_a_move_and_a_delete_name_the_object(splunk, search, macros, me):
    name = macros()
    obj = next(o for o in splunk.request("GET", APPS_ENDPOINT)["objects"] if o["type"] == "macro" and o["name"] == name)
    ref = {"type": obj["type"], "ns": obj["ns"], "app": obj["app"], "name": obj["name"]}
    assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, move_to="launcher")]})["applied"] == 1
    moved = change(search, object=name, action="move")
    assert (moved[0]["user"], moved[0]["result"]) == (me, "Applied")

    ref["app"] = "launcher"
    assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, delete=True)]})["applied"] == 1
    deleted = change(search, object=name, action="delete")
    assert (deleted[0]["user"], deleted[0]["result"]) == (me, "Applied")


def test_a_disable_and_an_enable_are_logged_with_their_own_actions(splunk, search, macros, me):
    name = macros()
    obj = next(o for o in splunk.request("GET", APPS_ENDPOINT)["objects"] if o["type"] == "macro" and o["name"] == name)
    ref = {"type": obj["type"], "ns": obj["ns"], "app": obj["app"], "name": obj["name"]}
    assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, disabled=True)]})["applied"] == 1
    disabled = change(search, object=name, action="disable")
    assert (disabled[0]["user"], disabled[0]["result"]) == (me, "Applied")
    assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, disabled=False)]})["applied"] == 1
    enabled = change(search, object=name, action="enable")
    assert (enabled[0]["user"], enabled[0]["result"]) == (me, "Applied")


def test_an_app_export_is_read_with_the_exporting_user(splunk, search, me):
    """`User X exported app A` has no user= field: the user and the app come from the line's own words."""
    ea.export_file(splunk, "GET", APPS_ENDPOINT, {"export": "launcher", "merge": "1"})
    rows = wait_for_rows(search, '`easyadmin_audit` | search action=export_app object=launcher user="%s" '
                                 '| table _time user action object result' % me)
    assert rows, "no export_app line for launcher within 90s"
    assert rows[0]["result"] == "Applied"


PROPS = VIEW.parents[3] / "props.conf"


def test_splunk_reads_a_refused_clone_as_a_clone_and_a_refused_copy_as_a_copy(splunk):
    """props.conf's own EVAL-action, run by Splunk on the two lines a copy or a clone logs when its
    permissions are refused. They cannot be produced on demand (splunkd must refuse the ACL), so
    the lines are made here; the expression is the one the app ships, not a copy of it."""
    action = re.search(r"^EVAL-action = (.*)$", PROPS.read_text(encoding="utf-8"), re.M).group(1)
    expected = [
        ('WARNING user=admin clone of "m" as "m_clone1" in search: permissions refused: x', "clone"),
        ('WARNING user=admin clone of "m" as "m_clone1" in search left behind: x', "clone"),
        ('WARNING user=admin copy of "m" as "m" in launcher: permissions refused: x', "copy"),
        ('WARNING user=admin copy of "m" as "m" in launcher left behind: x', "copy"),
    ]
    spl = '| makeresults | eval line=split("%s", "|") | mvexpand line | eval _raw="2026-12-13 10:00:00,000 ".line ' \
          '| eval action=%s | table line action' % ("|".join(line.replace('"', '\\"') for line, _ in expected), action)
    rows = splunk.oneshot(spl, earliest="-1m", latest="now")
    assert [(r["line"], r["action"]) for r in rows] == expected


def test_a_copy_and_a_clone_that_were_made_are_each_one_applied_row(splunk, search, macros, me):
    """The line is written once the permissions are set, so a made copy reads as one Applied row.

    A refused copy (splunkd refusing the permissions) cannot be produced on demand; the unit tests
    prove it logs no line. This pins the other half: what is made still logs, once, Applied."""
    name = macros()
    clone = name + "_clone1"
    obj = next(o for o in splunk.request("GET", APPS_ENDPOINT)["objects"] if o["type"] == "macro" and o["name"] == name)
    ref = {"type": obj["type"], "ns": obj["ns"], "app": obj["app"], "name": obj["name"]}
    try:
        assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, copy_to="launcher")]})["applied"] == 1
        assert splunk.request("POST", APPS_ENDPOINT, json_body={"changes": [dict(ref, clone_as=clone)]})["applied"] == 1
        copied = change(search, object=name, action="copy")
        cloned = change(search, object=name, action="clone")
    finally:
        for app in ("search", "launcher"):
            try:
                splunk.request("DELETE", "/servicesNS/nobody/%s/admin/macros/%s" % (app, q(clone)))
            except SplunkError:
                pass
    assert [(r["user"], r["result"]) for r in copied] == [(me, "Applied")]
    assert [(r["user"], r["result"]) for r in cloned] == [(me, "Applied")]


# ------------------------------------------------------------ the page's search

def test_the_pages_search_gives_the_columns_and_leaves_out_precedence_reads(splunk, search, role, me):
    previous = ea.loaded_value(ea.model(splunk), role, "srchFilter")
    ea.submit(splunk, [ea.setting(role, "srchFilter", "index=main", previous)])
    splunk.request("GET", CONF_ENDPOINT, {"conf": "macros"})  # logs action=conf_precedence
    spl = view_search(user=me, action="edit_role") + ' | where Changed="%s"' % role
    rows = wait_for_rows(search, spl)
    assert rows, "the page's search returned nothing for %s" % role
    row = rows[0]
    assert (row["User"], row["Page"], row["Action"], row["Changed"], row["Result"]) == (
        me, "Role management", "Edit role", role, "Applied")
    assert row["Details"].startswith("updated ") and "srchFilter" in row["Details"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", row["Time"])
    assert [f for f in row if not f.startswith("_")] == ["Time", "User", "Page", "Action", "Changed", "Result", "Details"]
    # Everything the page lists is a change: a precedence read changes nothing.
    everything = search(view_search() + " | stats count by Action")
    assert not [r for r in everything if "recedence" in r["Action"] or r["Action"] == "conf_precedence"]


def test_the_pages_filters_narrow_the_table(splunk, search, role):
    previous = ea.loaded_value(ea.model(splunk), role, "srchFilter")
    ea.submit(splunk, [ea.setting(role, "srchFilter", "index=main", previous)])
    assert wait_for_rows(search, view_search(action="edit_role") + ' | where Changed="%s"' % role)
    assert not search(view_search(action="edit_user") + ' | where Changed="%s"' % role)
    assert not search(view_search(user="splktest_nobody_made_this") + ' | where Changed="%s"' % role)


def test_a_filter_value_cannot_change_the_search(splunk, search):
    """A value that is a piece of SPL stays one string: it matches nothing and runs nothing."""
    rows = search(view_search(user='" OR 1=1 | delete | search "', action='x" | delete "'))
    assert rows == []


def test_a_long_search_filter_is_cut_in_the_details(splunk, search, role):
    long_filter = "index=main " + " OR ".join("sourcetype=splktest%d" % n for n in range(60))
    assert len(long_filter) > 600
    previous = ea.loaded_value(ea.model(splunk), role, "srchFilter")
    ea.submit(splunk, [ea.setting(role, "srchFilter", long_filter, previous)])
    rows = wait_for_rows(search, view_search(action="edit_role") + ' | where Changed="%s"' % role)
    assert rows
    assert len(rows[0]["Details"]) == 303 and rows[0]["Details"].endswith("...")


# ------------------------------------------------------------ the access check and the macros

ACCESS_CHECK = re.compile(r"^\| eventcount summarize=false `easyadmin_audit_index`$")


def test_the_access_check_sees_the_index_for_admin_and_not_for_a_user_who_cannot_search_it(splunk, sandbox, me):
    check = ET.parse(str(VIEW)).getroot().find(".//search[@id='ea_access_check']/query").text.strip()
    assert ACCESS_CHECK.match(check)
    assert app_oneshot(splunk, me, check), "the check found no _internal for the admin"

    narrow = sandbox.create_role(label="easyadmin_rcnarrow", imported_roles="user", srchIndexesAllowed="main")
    # The app is for administrators; read access is what lets this user open the page at all.
    sandbox.set_app_permissions("easyadmin", read=["admin", "sc_admin", narrow])
    name, password = sandbox.create_user(roles=[narrow], label="easyadmin_rcnarrow")
    client = splunk.as_user(name, password)
    assert app_oneshot(client, name, check) == []
    # The same user's table search finds nothing either: the page's explanation is the only thing worth showing.
    assert app_oneshot(client, name, view_search()) == []


def test_the_macros_expand_to_the_log(splunk, search, role):
    ea.submit(splunk, [ea.setting(role, "srchFilter", "index=main", ea.loaded_value(ea.model(splunk), role, "srchFilter"))])
    indexes = search("`easyadmin_audit_index` | head 1 | stats values(index) as index")
    assert indexes and indexes[0]["index"] == "_internal"
    rows = wait_for_rows(search, "`easyadmin_audit` | head 20 | stats values(source) as source")
    assert rows and all(s.endswith("easyadmin.log") for s in (rows[0]["source"] if isinstance(rows[0]["source"], list) else [rows[0]["source"]]))


def test_the_table_is_newest_first(splunk, search, role, me):
    """A search job (what the page runs) does not return events in time order unless told to:
    the page's first rows were once 50 minutes old while newer changes sat further down."""
    previous = ea.loaded_value(ea.model(splunk), role, "srchFilter")
    ea.submit(splunk, [ea.setting(role, "srchFilter", "index=main", previous)])
    assert wait_for_rows(search, view_search() + ' | where Changed="%s"' % role)
    data = splunk.request("POST", "/servicesNS/%s/easyadmin/search/jobs" % q(me),
                          {"search": "search " + view_search(), "earliest_time": "-24h", "latest_time": "now"})
    sid = data["sid"]
    deadline = time.time() + 120
    while not splunk.request("GET", "/services/search/jobs/%s" % sid)["entry"][0]["content"]["isDone"]:
        assert time.time() < deadline, "the page's search did not finish"
        time.sleep(1)
    rows = splunk.request("GET", "/services/search/jobs/%s/results" % sid, {"count": 200})["results"]
    times = [r["Time"] for r in rows]
    assert len(times) > 20
    assert times == sorted(times, reverse=True)
    # The role edited above is among the newest rows: nothing from long before it comes first.
    mine = [r["Time"] for r in rows if r["Changed"] == role]
    assert mine and rows[0]["Time"] >= mine[0]


# ------------------------------------------------------------ which page a refused save came from (item 197)

OVER_THE_CAP = 16 * 1024 * 1024 + 1024


def refusal_rows(search, action, size):
    """The page's own rows for the refusal of a request of exactly ``size`` bytes.

    Each request below is padded to a length no other test sends, so its row is found by
    its size alone: counting all refusals in a sliding window instead would go wrong when
    another test's refusal is indexed late or ages out of the window mid-poll.
    """
    return wait_for_rows(search, view_search(action=action)
                         + ' | where Details="refused: request is %d bytes, over the %d byte limit"'
                         % (size, 16 * 1024 * 1024) + " | table Page Action Changed Result")


@pytest.mark.parametrize("endpoint, action, page", [
    (ea.ENDPOINT, "save", "Role management"),
    (USERS_ENDPOINT, "save", "User management"),
    (APPS_ENDPOINT, "apply", "App management"),
])
def test_a_refused_save_is_listed_under_the_page_it_came_from(splunk, search, endpoint, action, page):
    body = {"changes": [], "pad": "x" * (OVER_THE_CAP + random.randrange(1, 1000000))}
    # What the client sends (json.dumps with its default separators), so the logged size.
    size = len(json.dumps(body).encode("utf-8"))
    with pytest.raises(SplunkError) as caught:
        splunk.request("POST", endpoint, json_body=body)
    assert caught.value.status == 413
    # What the person reads is unchanged: no page word in the sentence.
    assert ("This %s is" % ("Apply" if action == "apply" else "save")) in str(caught.value)
    rows = refusal_rows(search, action, size)
    # One row, under the page that refused it: not "Role or User management", the name both
    # pages shared before the log said which one it was.
    assert [r["Page"] for r in rows] == [page], rows
    assert rows[0]["Changed"] == "The whole request" and rows[0]["Result"] == "Not applied", rows
