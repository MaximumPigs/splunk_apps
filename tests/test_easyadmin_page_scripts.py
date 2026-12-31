"""Smoke tests for the Easy Admin page scripts, run in a JavaScript engine.

None of the page JavaScript used to run outside a live Splunk. In #155 a one-argument slip in
``applyTheme`` kept both pages on "Loading..." and was found only by the UI tests, about 50
minutes into the ``live`` stage. These tests load each page's real scripts, in the order its
view lists them, into Node's ``vm`` with a stand-in for the browser, jQuery, RequireJS and
Splunk Web (``tests/js/easyadmin_page_harness.js``), and check that the page asks for its data
and draws. They take a second or two.

The data each page is given is built by the real Python cores, so it cannot drift from what the
endpoints send. This is a smoke test: how a page looks and behaves stays with the UI tests.

Node comes from PATH, or from the one bundled in the ``playwright`` package. With neither the
module skips, so a machine without Node can still run the suite; under CI (``CI`` set) it fails
instead, so the check can never silently skip there.
"""

import collections
import csv
import datetime
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import pytest

import easyadmin_apps_core as apps_core
import easyadmin_core as core
import easyadmin_indexes_core as indexes_core
import easyadmin_users_core as users_core
from easyadmin_core import GatewayError
from easyadmin_imported_cases import RULED as IMPORTED_RULED, splunkd_imported

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(REPO_ROOT, "apps", "easyadmin")
STATIC_DIR = os.path.join(APP_DIR, "appserver", "static")
VIEWS_DIR = os.path.join(APP_DIR, "default", "data", "ui", "views")
HARNESS = os.path.join(REPO_ROOT, "tests", "js", "easyadmin_page_harness.js")

NO_NODE = ("No Node.js runtime: install Node.js or the playwright package "
           "(PLAYWRIGHT_NODEJS_PATH also works)")


# ---------------------------------------------------------------- finding Node

def _bundled_node():
    """The Node binary inside the playwright package, or None. Any failure counts as none."""
    try:
        from playwright._impl._driver import compute_driver_executable
        path = compute_driver_executable()[0]
    except Exception:
        return None
    return path if path and os.path.isfile(path) else None


def node_runtime():
    return shutil.which("node") or _bundled_node()


def runtime_gate(environ=None):
    """``("path", node)``, ``("skip", reason)`` or ``("fail", reason)``.

    Without a runtime, CI fails and everything else skips (see the module docstring).
    """
    environ = os.environ if environ is None else environ
    node = node_runtime()
    if node:
        return "path", node
    return ("fail" if environ.get("CI") else "skip"), NO_NODE


@pytest.fixture(scope="module")
def node():
    kind, value = runtime_gate()
    if kind == "fail":
        pytest.fail(value, pytrace=False)
    if kind == "skip":
        pytest.skip(value)
    return value


def run_node(node, args, timeout=60):
    # A copy of the environment without the variables that make Node load other code, the same
    # lesson as git inheriting its environment (tests-git-subprocess-inherits-git-config-env).
    env = {k: v for k, v in os.environ.items() if k not in ("NODE_OPTIONS", "NODE_PATH")}
    return subprocess.run([node] + list(args), capture_output=True, text=True, env=env,
                          timeout=timeout)


# ---------------------------------------------------------------- the models

class GatewayBase(object):
    """The calls the three cores make, answered from memory."""

    def current_context(self):
        return {"username": "admin", "capabilities": ["edit_roles", "edit_user", "edit_local_apps"],
                "roles": ["admin"]}


class RolesGateway(GatewayBase):
    def list_roles(self):
        return [
            {"name": "admin", "content": {"srchIndexesAllowed": ["main", "web"], "srchIndexesDefault": ["main"],
                                          "imported_roles": ["power"], "capabilities": ["admin_all_objects"]}},
            {"name": "power", "content": {"srchIndexesAllowed": ["main"], "srchIndexesDefault": [],
                                          "imported_roles": ["user"], "capabilities": ["schedule_search"]}},
            {"name": "user", "content": {"srchIndexesAllowed": ["main"], "capabilities": ["search"]}},
        ]

    def list_indexes(self):
        return [{"name": name, "content": {"datatype": "event", "disabled": False}}
                for name in ("main", "web", "_internal")]

    def list_capabilities(self):
        return ["admin_all_objects", "schedule_search", "search"]

    def list_users(self):
        # alice holds user; bob holds power and user directly; admin is held by nobody.
        return [{"name": "alice", "content": {"roles": ["user"]}},
                {"name": "bob", "content": {"roles": ["power", "user"]}}]

    def default_role_names(self):
        # The roles a default authorize.conf defines: none of these three can be deleted here.
        return {"admin", "power", "user"}

    def list_apps(self):
        return [{"name": name, "content": {}} for name in ("search", "launcher", "Search_Helper")]

    def list_role_prefs(self):
        # Where each role's default app is kept; none here, so no default app is locked.
        return []


class UsersGateway(GatewayBase):
    def list_users(self):
        return [
            {"name": "alice", "content": {"type": "Splunk", "roles": ["user"], "realname": "Alice Example",
                                          "email": "alice@example.com", "tz": "", "defaultApp": "launcher",
                                          "defaultAppIsUserOverride": False, "defaultAppSourceRole": "system",
                                          "locked-out": False}},
            {"name": "bob", "content": {"type": "Splunk", "roles": ["power", "user"], "realname": "",
                                        "email": "", "tz": "Europe/London", "defaultApp": "search",
                                        "defaultAppIsUserOverride": True, "defaultAppSourceRole": "user",
                                        "locked-out": True}},
        ]

    def list_roles(self):
        return [{"name": name, "content": {}} for name in ("user", "power", "admin")]

    def list_apps(self):
        return [{"name": name, "content": {}} for name in ("search", "launcher")]


class IndexesGateway(GatewayBase):
    """Two indexes as splunkd reports them (types observed on 10.6.1), one of them internal."""

    def current_context(self):
        return {"username": "admin", "capabilities": ["indexes_edit"], "roles": ["admin"]}

    def list_indexes(self):
        def content(**extra):
            base = {"datatype": "event", "disabled": False, "isInternal": False, "currentDBSizeMB": "1",
                    "totalEventCount": 1200, "minTime": "2026-12-15T14:31:39+0000",
                    "maxTime": "2026-12-16T01:00:00+0000", "homePath": "$SPLUNK_DB/x/db",
                    "coldPath": "$SPLUNK_DB/x/colddb", "frozenTimePeriodInSecs": 188697600,
                    "maxTotalDataSizeMB": 500000, "homePath.maxDataSizeMB": 0, "coldPath.maxDataSizeMB": 0,
                    "maxDataSize": "auto", "maxHotBuckets": "3"}
            base.update(extra)
            return base
        return [{"name": "web", "content": content(), "acl": {"app": "search", "can_write": True}},
                {"name": "_internal", "content": content(isInternal=True),
                 "acl": {"app": "system", "can_write": True}}]

    def list_apps(self):
        # What /services/apps/local gives: one writable app, one the caller cannot write.
        return [{"name": "search", "content": {"label": "Search & Reporting", "disabled": False},
                 "acl": {"can_write": True}},
                {"name": "easyadmin", "content": {"label": "Easy Admin", "disabled": False},
                 "acl": {"can_write": True}},
                {"name": "launcher", "content": {"label": "Home", "disabled": False},
                 "acl": {"can_write": False}}]


HOST = "https://127.0.0.1:8089"


def knowledge_object(type_id, name, app):
    ns = "nobody"
    return {
        "name": name,
        "id": HOST + apps_core.object_path(type_id, ns, app, name),
        "acl": {"app": app, "owner": "nobody", "sharing": "app", "perms": {"read": ["*"], "write": ["admin"]},
                "can_change_perms": True, "can_share_app": True, "can_share_global": True,
                "removable": True, "can_write": True},
        "links": {"edit": "x", "list": "x", "move": "x", "remove": "x", "disable": "x"},
        "fields": {},
        "content": {"disabled": False},
    }


class AppsGateway(GatewayBase):
    DEFAULT_ACL = {"app": "system", "owner": "nobody", "sharing": "app",
                   "perms": {"read": "*", "write": ["admin", "power"]},
                   "can_change_perms": True, "can_share_app": True, "can_share_global": True}

    def __init__(self):
        self.objects = {
            "saved/searches": [knowledge_object("savedsearch", "Errors per hour", "search"),
                               knowledge_object("savedsearch", "Slow requests", "myapp")],
            "admin/macros": [knowledge_object("macro", "errors_only", "search")],
        }

    def current_context(self):
        # admin_all_objects is what shows the Export button on the page.
        context = super().current_context()
        return dict(context, capabilities=context["capabilities"] + ["admin_all_objects"])

    def list_apps(self):
        return [{"name": name, "acl": dict(self.DEFAULT_ACL),
                 "content": {"label": name.title(), "core": name == "launcher", "visible": True,
                             "disabled": False, "version": "1.0"}}
                for name in ("search", "myapp", "launcher")]

    def list_objects(self, endpoint):
        if endpoint == "datamodel/model":
            # The page's "could not be listed" message.
            raise GatewayError("You do not have permission.", status=403)
        return self.objects.get(endpoint, [])

    def list_role_names(self):
        return ["admin", "power", "user"]

    def list_user_names(self):
        return ["admin", "alice"]

    def caller_capabilities(self):
        return ["edit_local_apps"]

    def read_local_conf(self, conf, app):
        return None

    def restart_required(self):
        return False


def test_every_fixture_type_of_the_apps_gateway_reaches_the_model():
    # A fixture keyed by an endpoint the object lister never reads is silently dropped, and every
    # test that thinks it covers that object covers nothing (item 191: "data/macros" for "admin/macros").
    gateway = AppsGateway()
    model = _ok(apps_core.handle_request("GET", None, None, gateway))
    listed = {t["endpoint"]: t["id"] for t in apps_core.TYPES.values()}
    unknown = sorted(key for key in gateway.objects if key not in listed)
    assert not unknown, "fixture keys that are no object type's endpoint: %s" % unknown
    in_model = {o["type"] for o in model["objects"]}
    missing = sorted(key for key, objs in gateway.objects.items() if objs and listed.get(key) not in in_model)
    assert not missing, "fixture types absent from the model: %s" % missing


def _ok(result):
    # tests-setup-must-assert-its-premise: a model that is not a 200 would make every page test
    # below pass or fail for the wrong reason.
    status, payload = result
    assert status == 200, payload
    return payload


def roles_model():
    return _ok(core.handle_request("GET", None, RolesGateway()))


def users_model():
    return _ok(users_core.handle_request("GET", None, UsersGateway()))


def indexes_model():
    return _ok(indexes_core.handle_request("GET", None, IndexesGateway()))


def apps_model():
    return _ok(apps_core.handle_request("GET", None, None, AppsGateway()))


# view name -> (endpoint, the model it answers with)
PAGES = {
    "role_management": ("/en-US/splunkd/__raw/services/easyadmin/roles", roles_model),
    "user_management": ("/en-US/splunkd/__raw/services/easyadmin/users", users_model),
    "index_management": ("/en-US/splunkd/__raw/services/easyadmin/indexes", indexes_model),
    "app_management": ("/en-US/splunkd/__raw/services/easyadmin/apps", apps_model),
}
# view -> a name in its model that the page draws once the data is in (and never before).
SHOWN = {"role_management": "power", "user_management": "alice", "app_management": "Errors per hour",
         "index_management": "web"}
PREFS = "/en-US/splunkd/__raw/servicesNS/admin/user-prefs/data/user-prefs/general"
VIEWS = sorted(PAGES)
# Index management is one table, so it has no tabs for a screen reader to find.
TABBED = [v for v in VIEWS if v != "index_management"]
LIGHT = "rgb(255, 255, 255)"
DARK = "rgb(0, 0, 0)"


# ---------------------------------------------------------------- running a page

def read_view(view):
    """The scripts a view lists (in order, as paths) and the id and text of its root div."""
    tree = ET.parse(os.path.join(VIEWS_DIR, view + ".xml")).getroot()
    scripts = [os.path.join(STATIC_DIR, name.strip()) for name in tree.get("script").split(",")]
    div = tree.find(".//div[@id]")
    return scripts, div.get("id"), div.text


def run_page(node, tmp_path, view, scripts=None, timeout=60, **overrides):
    """Load a page in the harness; returns what it did. Overrides replace config entries.
    ``timeout`` is how long node may take, in seconds."""
    listed, root_id, loading = read_view(view)
    endpoint, build_model = PAGES[view]
    config = {"scripts": scripts if scripts is not None else listed, "root_id": root_id,
              "loading_text": loading, "model": build_model(), "endpoint": endpoint,
              "endpoint_status": 200, "prefs": {"theme": "default"}, "background": LIGHT}
    config.update(overrides)
    config_path = tmp_path / (view + ".config.json")
    result_path = tmp_path / (view + ".result.json")
    config_path.write_text(json.dumps(config))
    done = run_node(node, [HARNESS, str(config_path), str(result_path)], timeout=timeout)
    assert done.returncode == 0, "the harness itself failed:\n%s%s" % (done.stdout, done.stderr)
    return json.loads(result_path.read_text())


def failures(page):
    return "\n\n".join(page["errors"])


# The select-all-then-copy tests on a thousand rows: a few seconds when the table is drawn once,
# many times this when it is drawn for each row copied to. The rest is room for a busy host.
THOUSAND_ROWS_SECONDS = 180


# ---------------------------------------------------------------- tests

PAGE_SCRIPTS = sorted(glob.glob(os.path.join(STATIC_DIR, "easyadmin_*.js")))


@pytest.mark.parametrize("path", PAGE_SCRIPTS, ids=os.path.basename)
def test_page_script_parses(node, path):
    done = run_node(node, ["--check", path])
    assert done.returncode == 0, done.stderr


def test_there_are_page_scripts_to_check():
    assert len(PAGE_SCRIPTS) >= 4


@pytest.mark.parametrize("view", VIEWS)
def test_page_loads_and_draws(node, tmp_path, view):
    page = run_page(node, tmp_path, view)
    endpoint = PAGES[view][0]
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]] == [PREFS, endpoint]
    assert all(r["method"] == "GET" for r in page["requests"])
    assert "Loading" not in page["root_text"]
    assert "could not start" not in page["root_text"]
    assert (view not in TABBED) or any(r["role"] == "tablist" for r in page["roles"]), page["root_text"]
    # The data reached the page, not only its frame.
    assert SHOWN[view] in page["root_text"], page["root_text"]
    # App management keeps an empty live region with role=alert; only one with text is a message.
    assert not any(r["role"] == "alert" and r["text"] for r in page["roles"]), page["roles"]
    assert page["reloads"] == []


@pytest.mark.parametrize("view", VIEWS)
def test_page_reports_an_endpoint_it_cannot_reach(node, tmp_path, view):
    page = run_page(node, tmp_path, view, endpoint_status=404)
    assert page["errors"] == [], failures(page)
    assert "The Easy Admin endpoint was not found." in page["root_text"]
    assert "Loading" not in page["root_text"]
    # The premise of the SHOWN check in the load test: without data the name is not drawn.
    assert SHOWN[view] not in page["root_text"]


@pytest.mark.parametrize("view", VIEWS)
def test_page_loads_when_the_theme_preference_cannot_be_read(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs=None)
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]] == [PREFS, PAGES[view][0]]
    assert SHOWN[view] in page["root_text"]
    assert (view not in TABBED) or any(r["role"] == "tablist" for r in page["roles"])


@pytest.mark.parametrize("view", VIEWS)
def test_page_says_which_script_did_not_load(node, tmp_path, view):
    listed = read_view(view)[0]
    without_common = [p for p in listed if not p.endswith("easyadmin_common.js")]
    assert without_common != listed   # the premise: the view does list the shared script
    page = run_page(node, tmp_path, view, scripts=without_common)
    assert page["errors"] == [], failures(page)
    assert [r["role"] for r in page["roles"]] == ["alert"]
    assert 'could not start: the script "easyadmin_common" did not load.' in page["root_text"]
    assert "Reload the page." in page["root_text"]


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("background,dark", [(DARK, True), (LIGHT, False)], ids=["dark", "light"])
def test_could_not_start_alert_follows_the_theme(node, tmp_path, view, background, dark):
    """Item 166: the alert is drawn when the shared script is missing, so it cannot use the
    shared theme check; it carries its own. Dark under a dark page, never dark on a light one."""
    listed = read_view(view)[0]
    without_common = [p for p in listed if not p.endswith("easyadmin_common.js")]
    page = run_page(node, tmp_path, view, scripts=without_common, background=background)
    assert page["errors"] == [], failures(page)
    assert [r["role"] for r in page["roles"]] == ["alert"]
    assert ("ea-dark" in page["root_classes"]) is dark, page["root_classes"]


@pytest.mark.parametrize("view", VIEWS)
def test_page_draws_dark_on_a_dark_background(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=DARK)
    assert page["errors"] == [], failures(page)
    assert "ea-dark" in page["root_classes"]
    assert page["reloads"] == []
    assert PAGES[view][0] in [r["url"] for r in page["requests"]]


@pytest.mark.parametrize("view", VIEWS)
def test_page_draws_light_on_a_light_background(node, tmp_path, view):
    page = run_page(node, tmp_path, view, background=LIGHT)
    # A page that failed before applying a theme would have no ea-dark either.
    assert page["errors"] == [], failures(page)
    assert SHOWN[view] in page["root_text"]
    assert (view not in TABBED) or any(r["role"] == "tablist" for r in page["roles"])
    assert "ea-dark" not in page["root_classes"]


@pytest.mark.parametrize("view", VIEWS)
def test_page_reloads_once_into_the_preferred_theme(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=LIGHT)
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1
    assert "theme=dark" in page["reloads"][0]
    # The reload comes before any data is fetched, so the data is loaded once, not twice.
    assert [r["url"] for r in page["requests"]] == [PREFS]


def test_the_harness_catches_a_page_root_left_out_of_splunkIsDark(node, tmp_path):
    # The #155 slip: applyTheme called splunkIsDark without the page root.
    source = open(os.path.join(STATIC_DIR, "easyadmin_common.js"), encoding="utf-8").read()
    # The premise, so a refactor of applyTheme fails here instead of passing vacuously.
    assert "splunkIsDark($root))" in source
    broken = tmp_path / "easyadmin_common.js"
    broken.write_text(source.replace("splunkIsDark($root))", "splunkIsDark())"), encoding="utf-8")
    for view in VIEWS:
        scripts = [str(broken) if p.endswith("easyadmin_common.js") else p for p in read_view(view)[0]]
        page = run_page(node, tmp_path, view, scripts=scripts)
        assert any("splunkIsDark" in e for e in page["errors"]), "%s: %r" % (view, page["errors"])


def test_the_harness_names_a_jquery_method_it_lacks(node, tmp_path):
    # A gap in the stub must fail loudly, not let the page pass by accident.
    script = tmp_path / "uses_a_missing_method.js"
    script.write_text("require(['jquery'], function ($) { $('body').noSuchMethod(); });", encoding="utf-8")
    page = run_page(node, tmp_path, "role_management", scripts=[str(script)])
    assert any("jQuery stub has no .noSuchMethod()" in e for e in page["errors"]), page["errors"]


@pytest.mark.parametrize("selector", ['a[href*="x"]', ".ea-message > div"], ids=["attribute", "child"])
def test_the_harness_names_a_probe_selector_it_cannot_parse(node, tmp_path, selector):
    # Probes are read on beforeExit, where an exception made Node fire it again for ever, so the
    # run hung until the timeout instead of naming the gap (#341).
    with pytest.raises(AssertionError, match="stub selector engine cannot parse") as failure:
        run_page(node, tmp_path, "role_management", probe=[selector])
    assert selector in str(failure.value)


@pytest.mark.parametrize("key", ["steps", "nav_links"])
def test_the_harness_names_a_config_it_cannot_use(node, tmp_path, key):
    # It exited 0 with no result and no message, so the test failed on a missing file instead.
    with pytest.raises(AssertionError, match=r"(?s)the harness itself failed.*forEach is not a function"):
        run_page(node, tmp_path, "role_management", **{key: "not a list"})


@pytest.mark.parametrize("body", [
    "Promise.resolve().then(function () { notDefinedAnywhere(); });",
    "Promise.resolve().then(function () { setTimeout(function () { notDefinedAnywhere(); }, 10); });",
], ids=["in-a-promise-callback", "in-a-timer-a-promise-queued"])
def test_the_harness_reports_an_error_after_the_first_drain(node, tmp_path, body):
    # Promise callbacks run after the harness's synchronous run; their errors must not be lost.
    script = tmp_path / "late_error.js"
    script.write_text("require(['jquery'], function ($) { %s });" % body, encoding="utf-8")
    page = run_page(node, tmp_path, "role_management", scripts=[str(script)])
    assert any("notDefinedAnywhere is not defined" in e for e in page["errors"]), page["errors"]


def test_the_harness_stops_timers_that_never_settle(node, tmp_path):
    script = tmp_path / "endless.js"
    script.write_text("require(['jquery'], function ($) { (function again() {"
                      " Promise.resolve().then(function () { setTimeout(again, 1); }); }()); });",
                      encoding="utf-8")
    page = run_page(node, tmp_path, "role_management", scripts=[str(script)])
    assert any("timers never settled" in e for e in page["errors"]), page["errors"]


# ---------------------------------------------------------------- the object export's size check

EXPORT_STEPS = [{"check": '.ea-object .ea-select'},
                {"click": 'button[data-fid="export-selected"]'},
                {"click": 'button[data-fid="objexport-download"]'}]


def export_posts(page):
    return [r for r in page["requests"] if r["method"] == "POST"]


def export_alerts(page):
    return [r["text"] for r in page["roles"] if r["role"] == "alert" and r["text"]]


def run_export(node, tmp_path, limit):
    """Tick an object on App management, open Export and press Download under a request cap of
    ``limit`` bytes (the page's ?ea_max_request_bytes test hook, which can only lower it)."""
    return run_page(node, tmp_path, "app_management", search="?ea_max_request_bytes=%d" % limit,
                    steps=EXPORT_STEPS)


def test_the_object_export_is_sent_when_its_body_is_exactly_the_cap(node, tmp_path):
    # The premise: the body's size, read from a request the cap did not touch.
    probe = run_export(node, tmp_path, 1000000)
    assert probe["errors"] == [], failures(probe)
    assert len(export_posts(probe)) == 1, probe["requests"]
    size = len(export_posts(probe)[0]["data"].encode("utf-8"))
    assert 0 < size < 1000000

    page = run_export(node, tmp_path, size)
    assert page["errors"] == [], failures(page)
    assert len(export_posts(page)) == 1, "a body exactly at the cap is sent"
    assert not any("Nothing was exported" in text for text in export_alerts(page))


def test_the_object_export_over_the_cap_is_refused_before_it_is_sent(node, tmp_path):
    probe = run_export(node, tmp_path, 1000000)
    size = len(export_posts(probe)[0]["data"].encode("utf-8"))

    page = run_export(node, tmp_path, size - 1)
    assert page["errors"] == [], failures(page)
    assert export_posts(page) == [], "nothing is uploaded when the body is over the cap"
    assert export_alerts(page) == [
        "Nothing was exported. This export is %d bytes, and one export can send at most %d bytes. "
        "Export fewer objects at a time." % (size, size - 1)], export_alerts(page)
    # The panel stays open with the person's choices, and Download works again.
    assert "Export 1 selected object" in page["root_text"]
    assert "Preparing..." not in page["root_text"]


def test_the_object_export_refusal_goes_when_the_selection_changes(node, tmp_path):
    # The refusal states the size of the selection it measured; once the selection is cleared
    # beside the open panel, that size is wrong, so the refusal must not stay.
    steps = EXPORT_STEPS + [{"click": 'button[data-fid="clear-selection"]'}]
    page = run_page(node, tmp_path, "app_management", search="?ea_max_request_bytes=100", steps=steps)
    assert page["errors"] == [], failures(page)
    assert export_posts(page) == []
    assert "Export 0 selected objects" in page["root_text"]
    assert not any("Nothing was exported" in text for text in export_alerts(page)), export_alerts(page)
    assert "Nothing was exported" not in page["root_text"]


# Views whose script cannot run in this harness, which loads one root <div> and one model
# endpoint. recent_changes holds only Splunk's own dashboard controls; its script just hands the
# theme to common.start (checked in test_easyadmin_recent_changes.py), and the UI test
# test_the_page_follows_the_users_theme proves it in a browser.
NOT_SMOKE_TESTED = {"recent_changes"}


def test_every_view_with_a_script_is_smoke_tested():
    missing = []
    for path in sorted(glob.glob(os.path.join(VIEWS_DIR, "*.xml"))):
        view = os.path.splitext(os.path.basename(path))[0]
        if ET.parse(path).getroot().get("script") and view not in PAGES and view not in NOT_SMOKE_TESTED:
            missing.append(view)
    assert missing == [], "add these views to PAGES in tests/test_easyadmin_page_scripts.py: %s" % missing


# ---------------------------------------------------------------- the runtime gate

def _no_runtime(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(sys.modules[__name__], "_bundled_node", lambda: None)


def test_without_node_the_gate_skips_locally(monkeypatch):
    _no_runtime(monkeypatch)
    assert runtime_gate({}) == ("skip", NO_NODE)


def test_without_node_the_gate_fails_in_ci(monkeypatch):
    _no_runtime(monkeypatch)
    assert runtime_gate({"CI": "true"}) == ("fail", NO_NODE)


def test_with_node_the_gate_gives_its_path(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/node")
    assert runtime_gate({"CI": "true"}) == ("path", "/usr/bin/node")


# ---------------------------------------------------------------- the object export's count check

class BigAppsGateway(AppsGateway):
    """``search`` holds ``extra`` more macros than the base gateway, under the endpoint the
    object lister really reads (``admin/macros``, the same key the base fixture lists its macro under)."""
    extra = 2000

    def __init__(self):
        super().__init__()
        self.objects["admin/macros"] = [knowledge_object("macro", "m%04d" % i, "search")
                                        for i in range(self.extra)]


def big_model(extra):
    gateway = type("Gateway", (BigAppsGateway,), {"extra": extra})()
    return _ok(apps_core.handle_request("GET", None, None, gateway))


SELECT_SEARCH = {"check": '.ea-select-app[data-app="search"]'}
OPEN_EXPORT = {"click": 'button[data-fid="export-selected"]'}
LIMIT_TEXT = ("One export can hold at most 2000 objects: %d are selected. "
              "Export fewer objects at a time.")


def test_the_object_export_over_2000_objects_is_refused_before_it_is_sent(node, tmp_path):
    # 2000 macros and the saved search in `search`: 2001 references.
    page = run_page(node, tmp_path, "app_management", model=big_model(2000),
                    steps=[SELECT_SEARCH, OPEN_EXPORT, {"click": 'button[data-fid="objexport-download"]'}])
    assert page["errors"] == [], failures(page)
    assert "Export 2001 selected objects" in page["root_text"], page["root_text"]
    assert export_posts(page) == [], "nothing is uploaded when too many objects are selected"
    assert export_alerts(page) == [LIMIT_TEXT % 2001], export_alerts(page)
    assert "Preparing..." not in page["root_text"]


def test_the_object_export_of_exactly_2000_objects_is_sent(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=big_model(1999),
                    steps=[SELECT_SEARCH, OPEN_EXPORT, {"click": 'button[data-fid="objexport-download"]'}])
    assert page["errors"] == [], failures(page)
    posts = export_posts(page)
    assert len(posts) == 1, page["requests"]
    assert len(json.loads(posts[0]["data"])["export_objects"]) == 2000
    assert not any("One export can hold" in text for text in export_alerts(page)), export_alerts(page)


def test_the_object_export_panel_follows_the_selection(node, tmp_path):
    # One object (in myapp) is ticked and the panel opened; then the `search` app (2001 objects) is ticked beside the open panel.
    page = run_page(node, tmp_path, "app_management", model=big_model(2000),
                    steps=[{"check": '.ea-object .ea-select'}, OPEN_EXPORT, SELECT_SEARCH])
    assert page["errors"] == [], failures(page)
    assert "Export 2002 selected objects" in page["root_text"], page["root_text"]
    assert export_alerts(page) == [LIMIT_TEXT % 2002], export_alerts(page)
    assert export_posts(page) == []


# ---------------------------------------------------------------- the exports arrive as files (item 174)

APP_EXPORT_STEPS = [{"click": 'button.ea-export'}, {"click": 'button[data-fid="export-download"]'}]
OBJECT_EXPORT_SUMMARY = {"filename": "search-knowledge-objects.zip", "bytes": 2048, "files": 1, "objects": 1,
                         "from_default": [], "not_exported": []}


def export_fetch(summary, status=200, **extra):
    answer = {"status": status, "headers": {"X-EasyAdmin-Export": json.dumps(summary)}, "body": "PK\x03\x04\xff"}
    answer.update(extra)
    return answer


def test_the_app_export_is_fetched_and_saved_as_the_file_received(node, tmp_path):
    summary = {"filename": "myapp-1.0.spl", "bytes": 4096, "files": 7, "merged": True, "contents": "all",
               "format": "spl", "excluded": ["local/passwords.conf"], "excluded_compiled": 3}
    page = run_page(node, tmp_path, "app_management", steps=APP_EXPORT_STEPS, fetch=export_fetch(summary))
    assert page["errors"] == [], failures(page)
    gets = [r for r in page["requests"] if r["method"] == "GET" and "export=" in r["url"]]
    assert len(gets) == 1 and "merge=1" in gets[0]["url"] and "format=spl" in gets[0]["url"], page["requests"]
    assert [d["filename"] for d in page["downloads"]] == ["myapp-1.0.spl"]
    status = [r["text"] for r in page["roles"] if r["role"] == "status" and r["text"]]
    assert status == ["Downloaded myapp-1.0.spl (7 files, 4 KB). Left out: local/passwords.conf, "
                      "3 compiled Python files."], status


def test_a_cut_list_of_left_out_files_says_how_many_more(node, tmp_path):
    summary = {"filename": "myapp-1.0.spl", "bytes": 4096, "files": 7, "merged": True, "contents": "all",
               "format": "spl", "excluded": ["a"], "excluded_more": 120}
    page = run_page(node, tmp_path, "app_management", steps=APP_EXPORT_STEPS, fetch=export_fetch(summary))
    status = [r["text"] for r in page["roles"] if r["role"] == "status" and r["text"]]
    assert status == ["Downloaded myapp-1.0.spl (7 files, 4 KB). Left out: a, and 120 more."], status


@pytest.mark.parametrize("answer,expected", [
    ({"status": 403, "json": {"messages": [{"type": "ERROR", "text": "Exporting an app needs the admin_all_objects capability."}]}},
     "Exporting an app needs the admin_all_objects capability."),
    ({"status": 502}, "Request failed with HTTP 502. Reload to try again; if it keeps failing, see easyadmin.log on the search head."),
    ({"status": 200, "network_error": True}, "Could not reach Splunk."),
    ({"status": 200, "headers": {}, "body": "x"}, "The package arrived but the browser could not save it."),
])
def test_an_app_export_that_fails_says_why_and_saves_nothing(node, tmp_path, answer, expected):
    page = run_page(node, tmp_path, "app_management", steps=APP_EXPORT_STEPS, fetch=answer)
    assert page["errors"] == [], failures(page)
    assert page["downloads"] == []
    assert export_alerts(page) == [expected], export_alerts(page)
    assert "Preparing..." not in page["root_text"]


def test_the_object_export_is_posted_with_the_form_key_and_saved_as_received(node, tmp_path):
    summary = dict(OBJECT_EXPORT_SUMMARY, from_default=[{"type": "macro", "name": "m1", "app": "search"}],
                   from_default_more=2, not_exported=[{"type": "macro", "name": "m2", "app": "search", "reason": "Gone."}])
    page = run_page(node, tmp_path, "app_management", steps=EXPORT_STEPS, fetch=export_fetch(summary))
    assert page["errors"] == [], failures(page)
    posts = export_posts(page)
    assert len(posts) == 1 and posts[0]["headers"]["X-Splunk-Form-Key"] == "form-key"
    assert [d["filename"] for d in page["downloads"]] == ["search-knowledge-objects.zip"]
    assert "Downloaded search-knowledge-objects.zip (1 object, 1 file, 2 KB)." in page["root_text"]
    assert "No local settings were found for 3 objects" in page["root_text"] and "and 2 more" in page["root_text"]
    assert "was not exported: Gone." in page["root_text"]


def test_a_summary_cut_to_nothing_still_says_what_was_left_out(node, tmp_path):
    # Review of item 174: the server can cut a list to empty (one entry longer than the header cap); the page
    # must still warn rather than report a clean export.
    summary = dict(OBJECT_EXPORT_SUMMARY, from_default=[], from_default_more=2, not_exported=[], not_exported_more=1)
    page = run_page(node, tmp_path, "app_management", steps=EXPORT_STEPS, fetch=export_fetch(summary))
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "No local settings were found for 2 objects, so their default settings were exported." in text, text
    assert "1 object was not exported; the list is too long to show here." in text, text
    app = {"filename": "myapp-1.0.spl", "bytes": 4096, "files": 7, "merged": True, "contents": "all",
           "format": "spl", "excluded": [], "excluded_more": 3}
    page = run_page(node, tmp_path, "app_management", steps=APP_EXPORT_STEPS, fetch=export_fetch(app))
    status = [r["text"] for r in page["roles"] if r["role"] == "status" and r["text"]]
    assert status == ["Downloaded myapp-1.0.spl (7 files, 4 KB). Left out: 3 files."], status


def test_an_object_export_that_fails_says_why_and_saves_nothing(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=EXPORT_STEPS,
                    fetch={"status": 413, "json": {"messages": [{"type": "ERROR", "text": "Too much."}]}})
    assert page["errors"] == [], failures(page)
    assert page["downloads"] == [] and export_alerts(page) == ["Too much."]
    page = run_page(node, tmp_path, "app_management", steps=EXPORT_STEPS, fetch={"status": 200, "network_error": True})
    assert export_alerts(page) == ["Could not reach Splunk."]


# ---------------------------------------------------- new and cloned roles (item 181)

def posted(page):
    """The JSON bodies the page POSTed."""
    return [json.loads(r["data"]) for r in page["requests"] if r["method"] == "POST"]


NEW_ROLE_STEPS = [
    {"click": ".ea-new-role-open"},
    {"fill": ".ea-new-role-name", "value": "splktest_x"},
    {"click": ".ea-new-role-stage"},
]
SAVE = [{"click": ".ea-save"}, {"click": ".ea-review-apply"}]


def test_a_new_role_is_staged_and_saved_as_a_create(node, tmp_path):
    page = run_page(node, tmp_path, "role_management", steps=NEW_ROLE_STEPS + SAVE)
    assert page["errors"] == [], failures(page)
    bodies = posted(page)
    assert len(bodies) == 1
    assert bodies[0]["new_roles"] == [{"name": "splktest_x", "clone_of": None}]
    assert bodies[0]["changes"] == []


def test_a_new_role_row_is_drawn_marked_new_with_the_count_in_save(node, tmp_path):
    page = run_page(node, tmp_path, "role_management", steps=NEW_ROLE_STEPS)
    assert page["errors"] == [], failures(page)
    assert "splktest_x" in page["root_text"]
    assert "Staged a new role \"splktest_x\". Save to create it." in page["root_text"]
    assert "Save 1 change(s)" in page["root_text"]
    assert posted(page) == []   # staged, nothing sent


def test_a_bad_name_is_refused_as_typed_and_nothing_is_staged(node, tmp_path):
    steps = [{"click": ".ea-new-role-open"}, {"fill": ".ea-new-role-name", "value": "Power Users"},
             {"click": ".ea-new-role-stage"}]
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert page["errors"] == [], failures(page)
    assert "Use lower case: Splunk saves role names in lower case." in page["root_text"]
    assert "Staged a new role" not in page["root_text"]
    # A name that exists is refused too.
    steps[1]["value"] = "power"
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert 'A role named "power" already exists.' in page["root_text"]


def test_a_clone_stages_the_sources_own_ticks_and_every_setting(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"click": ".ea-new-role-stage"}] + SAVE
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert page["errors"] == [], failures(page)
    body = posted(page)[0]
    assert body["new_roles"] == [{"name": "power_copy", "clone_of": "power"}]
    grants = sorted((c["field"], c["item"]) for c in body["changes"] if "grant" in c)
    assert grants == [("capabilities", "schedule_search"), ("imported_roles", "user"),
                      ("srchIndexesAllowed", "main")]
    assert all(c["grant"] is True and c["role"] == "power_copy" for c in body["changes"] if "grant" in c)
    values = dict((c["field"], c["value"]) for c in body["changes"] if "value" in c)
    # An emptied list means none for a clone; nothing is sent for an empty text or number.
    assert values == {"srchFederatedProvidersAllowed": [], "srchFederatedProvidersDefault": []}


def test_the_row_cross_discards_a_staged_role(node, tmp_path):
    steps = NEW_ROLE_STEPS + [{"click": ".ea-discard-role"}]
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert page["errors"] == [], failures(page)
    assert 'Discarded the new role "splktest_x".' in page["root_text"]
    assert "Save changes" in page["root_text"]


def test_the_clone_form_says_the_sources_unsaved_changes_are_not_copied(node, tmp_path):
    clone = [{"click": '.ea-clone[data-role="power"]'}]
    page = run_page(node, tmp_path, "role_management", steps=clone)
    assert page["errors"] == [], failures(page)
    assert "unsaved change(s) to power" not in page["root_text"]
    tick = [{"check": '.ea-cell input[data-role="power"][data-item="web"]'}]
    page = run_page(node, tmp_path, "role_management", steps=tick + clone + [{"click": ".ea-new-role-stage"}] + SAVE)
    assert page["errors"] == [], failures(page)
    body = posted(page)[0]
    clone_grants = [c for c in body["changes"] if c["role"] == "power_copy" and "grant" in c]
    assert ("srchIndexesAllowed", "web") not in [(c["field"], c["item"]) for c in clone_grants]
    page = run_page(node, tmp_path, "role_management", steps=tick + clone)
    assert page["errors"] == [], failures(page)
    assert "The 1 unsaved change(s) to power are not copied: the clone starts from what is saved." \
        in page["root_text"]


# ------------------------------------------- the Default app choice (item 192)

class DefaultAppGateway(RolesGateway):
    """power has a default app that is listed, user one that is not."""

    def list_roles(self):
        roles = super(DefaultAppGateway, self).list_roles()
        roles[1]["content"]["defaultApp"] = "search"
        roles[2]["content"]["defaultApp"] = "gone_app"
        return roles


RESOURCES = {"click": ".ea-tab", "nth": 5}  # the Resources tab (asserted below)
POWER_APP = 'select.ea-setting-input[data-role="power"][data-field="defaultApp"]'
USER_APP = 'select.ea-setting-input[data-role="user"][data-field="defaultApp"]'


def default_app_page(node, tmp_path, steps=(), probe=(), **overrides):
    model = _ok(core.handle_request("GET", None, DefaultAppGateway()))
    assert tab_index(model, "resources") == RESOURCES["nth"]
    return run_page(node, tmp_path, "role_management", steps=[RESOURCES] + list(steps), model=model,
                    probe=list(probe), **overrides)


def test_the_default_app_is_a_choice_of_the_apps_the_account_can_see(node, tmp_path):
    page = default_app_page(node, tmp_path, probe=[POWER_APP, POWER_APP + " option"])
    assert page["errors"] == [], failures(page)
    select = probe(page, POWER_APP)[0]
    assert select["attrs"]["data-kind"] == "app"
    assert select["attrs"]["aria-label"] == "power / Default app"
    options = probe(page, POWER_APP + " option")
    assert [o["text"] for o in options] == ["(not set)", "launcher", "search", "Search_Helper"]
    assert [o["attrs"]["value"] for o in options] == ["", "launcher", "search", "Search_Helper"]


def test_picking_another_default_app_stages_one_change_and_picking_back_undoes_it(node, tmp_path):
    pick = {"fill": POWER_APP, "value": "launcher", "change": True}
    page = default_app_page(node, tmp_path, steps=[pick] + SAVE_ONLY, probe=[".ea-review-change"])
    assert page["errors"] == [], failures(page)
    assert "Save 1 change(s)" in page["root_text"]
    assert [c["text"] for c in probe(page, ".ea-review-change")] == ["search \u2192 launcher"]
    back = {"fill": POWER_APP, "value": "search", "change": True}
    page = default_app_page(node, tmp_path, steps=[pick, back], probe=[".ea-discard-one"])
    assert page["errors"] == [], failures(page)
    assert "Save changes" in page["root_text"] and probe(page, ".ea-discard-one") == []


def test_clearing_a_default_app_stages_an_empty_value(node, tmp_path):
    clear = {"fill": POWER_APP, "value": "", "change": True}
    page = default_app_page(node, tmp_path, steps=[clear] + SAVE)
    assert page["errors"] == [], failures(page)
    assert [c for c in posted(page)[0]["changes"]] == [
        {"role": "power", "field": "defaultApp", "value": "", "previous": "search"}]


def test_the_review_calls_a_cleared_default_app_not_set_as_the_choice_does(node, tmp_path):
    """The choice's empty option reads (not set); the review list says the same, not (empty)."""
    clear = {"fill": POWER_APP, "value": "", "change": True}
    page = default_app_page(node, tmp_path, steps=[clear] + SAVE_ONLY, probe=[".ea-review-change"])
    assert page["errors"] == [], failures(page)
    assert [c["text"] for c in probe(page, ".ea-review-change")] == ["search \u2192 (not set)"]


def test_the_cross_puts_the_saved_default_app_back(node, tmp_path):
    steps = [{"fill": POWER_APP, "value": "launcher", "change": True}, {"click": ".ea-discard-one"}]
    page = default_app_page(node, tmp_path, steps=steps, probe=[POWER_APP, ".ea-discard-one"])
    assert page["errors"] == [], failures(page)
    assert probe(page, POWER_APP)[0]["attrs"].get("data-kind") == "app"
    assert probe(page, ".ea-discard-one") == []
    assert "Save changes" in page["root_text"]


def test_a_default_app_that_is_not_listed_is_shown_as_not_found_and_left_alone(node, tmp_path):
    page = default_app_page(node, tmp_path, probe=[USER_APP + " option", ".ea-setting-note"])
    assert page["errors"] == [], failures(page)
    assert [o["text"] for o in probe(page, USER_APP + " option")][-1] == "gone_app (not found)"
    notes = probe(page, ".ea-setting-note")
    assert [n["text"] for n in notes] == [
        "Not an app your account can see: it is not installed, or its permissions hide it. "
        "Pick another to change it."]
    assert "Save changes" in page["root_text"]
    # Choosing another app changes it, and the not-found choice can be picked back.
    pick = {"fill": USER_APP, "value": "launcher", "change": True}
    back = {"fill": USER_APP, "value": "gone_app", "change": True}
    page = default_app_page(node, tmp_path, steps=[pick], probe=[".ea-review-change"])
    assert "Save 1 change(s)" in page["root_text"]
    page = default_app_page(node, tmp_path, steps=[pick, back])
    assert "Save changes" in page["root_text"]


def test_a_clone_leaves_behind_a_default_app_the_account_cannot_see(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="user"]'}, {"click": ".ea-new-role-stage"}]
    page = default_app_page(node, tmp_path, steps=steps + SAVE)
    assert page["errors"] == [], failures(page)
    assert [c for c in posted(page)[0]["changes"] if c["field"] == "defaultApp"] == []
    page = default_app_page(node, tmp_path, steps=steps)
    assert 'Its default app, "gone_app", is not an app your account can see, so it is not copied.' \
        in page["root_text"]
    # One that is listed is copied, as before.
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"click": ".ea-new-role-stage"}]
    page = default_app_page(node, tmp_path, steps=steps + SAVE)
    assert [c for c in posted(page)[0]["changes"] if c["field"] == "defaultApp"] == [
        {"role": "power_copy", "field": "defaultApp", "value": "search", "previous": ""}]
    page = default_app_page(node, tmp_path, steps=steps)
    assert "is not copied" not in page["root_text"]


def test_a_new_role_starts_with_the_default_app_not_set(node, tmp_path):
    steps = NEW_ROLE_STEPS + [{"fill": 'select.ea-setting-input[data-role="splktest_x"]'
                                       '[data-field="defaultApp"]', "value": "search", "change": True}] + SAVE
    page = default_app_page(node, tmp_path, steps=steps)
    assert page["errors"] == [], failures(page)
    assert {"role": "splktest_x", "field": "defaultApp", "value": "search", "previous": ""} \
        in posted(page)[0]["changes"]


def test_a_default_app_choice_is_disabled_without_the_right_to_edit(node, tmp_path):
    model = _ok(core.handle_request("GET", None, DefaultAppGateway()))
    model["can_edit"] = False
    page = run_page(node, tmp_path, "role_management", steps=[RESOURCES], model=model,
                    probe=[POWER_APP, ".ea-setting-note"])
    assert page["errors"] == [], failures(page)
    assert probe(page, POWER_APP)[0]["disabled"] is True
    # The choice cannot be used, so the note does not say to pick another.
    assert [n["text"] for n in probe(page, ".ea-setting-note")] == [
        "Not an app your account can see: it is not installed, or its permissions hide it."]


# ------------------------------------------- a default app the account cannot change (item 228)

LOCK_TEXT = "Only roles that can write user preferences (admin) can change a role's default app."


class LockedAppGateway(DefaultAppGateway):
    """power's default app is kept in a user-prefs object the signed-in account cannot write."""

    def list_role_prefs(self):
        acl = {"app": "user-prefs", "can_write": False, "perms": {"read": ["*"], "write": ["admin"]}}
        return [{"name": "role_power", "acl": acl}]


def locked_page(node, tmp_path, steps=(), probe=(), model=None, **overrides):
    model = model or _ok(core.handle_request("GET", None, LockedAppGateway()))
    return run_page(node, tmp_path, "role_management", steps=[RESOURCES] + list(steps), model=model,
                    probe=list(probe), **overrides)


POWER_QUOTA = 'input.ea-setting-input[data-role="power"][data-field="cumulativeSrchJobsQuota"]'


def test_a_default_app_the_account_cannot_change_is_disabled_and_says_why(node, tmp_path):
    page = locked_page(node, tmp_path, probe=[POWER_APP, USER_APP, POWER_QUOTA, ".ea-setting-note"])
    assert page["errors"] == [], failures(page)
    power = probe(page, POWER_APP)[0]
    assert power["disabled"] is True
    notes = probe(page, ".ea-setting-note")
    assert [n["text"] for n in notes].count(LOCK_TEXT) == 1
    note = [n for n in notes if n["text"] == LOCK_TEXT][0]
    assert power["attrs"]["aria-describedby"] == note["attrs"]["id"]
    # Another role's choice and the same role's other settings stay usable.
    assert probe(page, USER_APP)[0]["disabled"] is False
    assert probe(page, POWER_QUOTA)[0]["disabled"] is False


def test_a_locked_default_app_that_is_also_not_found_shows_both_notes(node, tmp_path):
    class Both(LockedAppGateway):
        def list_role_prefs(self):
            acl = {"app": "user-prefs", "can_write": False, "perms": {"write": ["admin"]}}
            return [{"name": "role_user", "acl": acl}]
    model = _ok(core.handle_request("GET", None, Both()))
    page = locked_page(node, tmp_path, model=model, probe=[USER_APP, ".ea-setting-note"])
    assert page["errors"] == [], failures(page)
    texts = [n["text"] for n in probe(page, ".ea-setting-note")]
    assert LOCK_TEXT in texts
    assert "Not an app your account can see: it is not installed, or its permissions hide it." in texts
    assert len(probe(page, USER_APP)[0]["attrs"]["aria-describedby"].split()) == 2


def test_a_page_that_cannot_edit_does_not_add_the_lock_note(node, tmp_path):
    model = _ok(core.handle_request("GET", None, LockedAppGateway()))
    model["can_edit"] = False
    page = locked_page(node, tmp_path, model=model, probe=[POWER_APP])
    assert page["errors"] == [], failures(page)
    assert LOCK_TEXT not in page["root_text"]
    assert probe(page, POWER_APP)[0]["disabled"] is True


def test_a_clone_does_not_copy_a_default_app_the_account_cannot_change(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"click": ".ea-new-role-stage"}]
    page = locked_page(node, tmp_path, steps=steps + SAVE)
    assert page["errors"] == [], failures(page)
    assert [c for c in posted(page)[0]["changes"] if c["field"] == "defaultApp"] == []
    page = locked_page(node, tmp_path, steps=steps)
    assert 'Its default app, "search", is not copied: only roles that can write user preferences (admin) ' \
        "can change a role's default app." in page["root_text"]
    # A role whose default app is free to change is copied, as before.
    steps = [{"click": '.ea-clone[data-role="user"]'}, {"click": ".ea-new-role-stage"}]
    page = locked_page(node, tmp_path, steps=steps)
    assert "only roles that can write user preferences" not in page["root_text"]


def test_a_staged_default_app_is_dropped_with_a_line_when_the_reload_finds_it_locked(node, tmp_path):
    free = _ok(core.handle_request("GET", None, DefaultAppGateway()))
    locked = _ok(core.handle_request("GET", None, LockedAppGateway()))
    answer = {"results": [{"role": "power", "status": "error", "message":
                           "Not saved: " + LOCK_TEXT[0].lower() + LOCK_TEXT[1:]}],
              "created": 0, "updated": 0, "deleted": 0, "unchanged": 0, "failed": 1}
    pick = {"fill": POWER_APP, "value": "launcher", "change": True}
    page = locked_page(node, tmp_path, model=free, steps=[pick] + SAVE, post_answer=answer,
                       later_models=[locked], probe=[POWER_APP, ".ea-discard-one"])
    assert page["errors"] == [], failures(page)
    assert 'The staged default app of "power" was dropped: only roles that can write user preferences ' \
        "(admin) can change a role's default app." in page["root_text"]
    assert probe(page, ".ea-discard-one") == []
    assert probe(page, POWER_APP)[0]["disabled"] is True
    # Nothing is left staged, so the save's first line no longer says it still shows as unsaved.
    assert "Updated 0 role(s); 1 could not be updated:" in page["root_text"]
    assert "still show as unsaved" not in page["root_text"]


def test_a_dropped_default_app_keeps_still_unsaved_while_another_failed_change_is_staged(node, tmp_path):
    free = _ok(core.handle_request("GET", None, DefaultAppGateway()))
    locked = _ok(core.handle_request("GET", None, LockedAppGateway()))
    answer = {"results": [{"role": "power", "status": "error", "message":
                           "Not saved: " + LOCK_TEXT[0].lower() + LOCK_TEXT[1:]},
                          {"role": "user", "status": "error", "message": "Not saved: splunkd is busy"}],
              "created": 0, "updated": 0, "deleted": 0, "unchanged": 0, "failed": 2}
    picks = [{"fill": POWER_APP, "value": "launcher", "change": True},
             {"fill": USER_APP, "value": "launcher", "change": True}]
    page = locked_page(node, tmp_path, model=free, steps=picks + SAVE, post_answer=answer,
                       later_models=[locked], probe=[".ea-discard-one"])
    assert page["errors"] == [], failures(page)
    assert "2 could not be updated and still show as unsaved:" in page["root_text"]
    assert 'The staged default app of "power" was dropped' in page["root_text"]
    assert len(probe(page, ".ea-discard-one")) == 1


class AppsNotListedGateway(DefaultAppGateway):
    def list_apps(self):
        raise core.GatewayError("splunkd is busy", status=503)


def test_when_the_apps_cannot_be_listed_the_page_says_so_and_calls_nothing_not_found(node, tmp_path):
    model = _ok(core.handle_request("GET", None, AppsNotListedGateway()))
    page = run_page(node, tmp_path, "role_management", steps=[RESOURCES], model=model,
                    probe=[USER_APP + " option", ".ea-setting-note"])
    assert page["errors"] == [], failures(page)
    assert "Default app offers only each role's saved value: Splunk did not list the apps " \
        "(splunkd is busy). Reload the page to choose another." in page["root_text"]
    assert [o["text"] for o in probe(page, USER_APP + " option")] == ["(not set)", "gone_app"]
    assert probe(page, ".ea-setting-note") == []
    # A clone copies the saved value: the server lists the apps again when the save is sent.
    steps = [RESOURCES, {"click": '.ea-clone[data-role="user"]'}, {"click": ".ea-new-role-stage"}] + SAVE
    page = run_page(node, tmp_path, "role_management", steps=steps, model=model)
    assert [c for c in posted(page)[0]["changes"] if c["field"] == "defaultApp"] == [
        {"role": "user_copy", "field": "defaultApp", "value": "gone_app", "previous": ""}]


def test_a_disabled_stage_button_says_why(node, tmp_path):
    """UX S5: Stage role is disabled until the name is usable, and its title says why."""
    def stage(page):
        return [b for b in page["buttons"] if b["text"] == "Stage role"]
    page = run_page(node, tmp_path, "role_management", steps=[{"click": ".ea-new-role-open"}])
    assert page["errors"] == [], failures(page)
    assert stage(page) == [{"text": "Stage role", "title": "Enter a role name first.", "disabled": True}]
    page = run_page(node, tmp_path, "role_management", steps=[
        {"click": ".ea-new-role-open"}, {"fill": ".ea-new-role-name", "value": "power"}])
    assert stage(page) == [{"text": "Stage role", "title": 'A role named "power" already exists.',
                            "disabled": True}]
    page = run_page(node, tmp_path, "role_management", steps=NEW_ROLE_STEPS[:2])
    assert stage(page) == [{"text": "Stage role", "title": "Stage the role; it is created when you save.",
                            "disabled": False}]


# ------------------------------------------------------------ deleting roles (item 189)

class DeleteGateway(RolesGateway):
    """Local roles to delete, and the users and importers that make a panel worth reading.

    analyst: held by carol (with user), imported by lead, named in a macro's permissions.
    solo: held by erin alone. mine: the caller's own. many: 25 holders and 25 importers.
    """

    def __init__(self, caps=("edit_roles", "edit_user")):
        self.caps = list(caps)

    def current_context(self):
        return {"username": "admin", "capabilities": self.caps, "roles": ["admin", "mine"]}

    def list_roles(self):
        roles = super().list_roles()
        roles.append({"name": "analyst", "content": {"capabilities": ["search"], "srchIndexesAllowed": ["main"]}})
        roles.append({"name": "lead", "content": {"imported_roles": ["analyst"]}})
        roles.append({"name": "solo", "content": {}})
        roles.append({"name": "mine", "content": {}})
        roles.append({"name": "many", "content": {}})
        for number in range(25):
            roles.append({"name": "importer%02d" % number, "content": {"imported_roles": ["many"]}})
        return roles

    def list_users(self):
        users = super().list_users()
        users.append({"name": "carol", "content": {"roles": ["analyst", "user"]}})
        users.append({"name": "erin", "content": {"roles": ["solo"]}})
        users.append({"name": "admin", "content": {"roles": ["admin", "mine"]}})
        for number in range(25):
            users.append({"name": "holder%02d" % number, "content": {"roles": ["many", "user"]}})
        return users


def delete_model(caps=("edit_roles", "edit_user")):
    return _ok(core.handle_request("GET", None, DeleteGateway(caps)))


def apps_answer():
    """App management's model, with a macro whose permissions name analyst (and one that only has *)."""
    gateway = AppsGateway()
    named = knowledge_object("macro", "analyst_only", "search")
    named["acl"]["perms"] = {"read": ["admin", "analyst"], "write": ["analyst"]}
    open_to_all = knowledge_object("macro", "for_everyone", "search")
    open_to_all["acl"]["perms"] = {"read": ["*"], "write": ["admin"]}
    gateway.objects["admin/macros"] = [named, open_to_all]
    model = _ok(apps_core.handle_request("GET", None, None, gateway))
    # An app whose read permission names analyst, so the panel's app line is drawn too.
    for app in model["apps"]:
        if app["name"] == "myapp":
            app["read"] = ["analyst"]
    return {"status": 200, "json": model}


APPS_URL = "/en-US/splunkd/__raw/services/easyadmin/apps"


def delete_page(node, tmp_path, steps=(), apps=None, **overrides):
    overrides.setdefault("model", delete_model())
    overrides.setdefault("get_answers", {APPS_URL: apps or apps_answer()})
    return run_page(node, tmp_path, "role_management", steps=list(steps), **overrides)


def delete_buttons(page):
    found = page["probes"][".ea-delete"]
    return dict((b["attrs"]["data-role"], b["attrs"].get("aria-disabled")) for b in found)


def open_delete(name):
    return {"click": '.ea-delete[data-role="%s"]' % name}


STAGE_DELETE = {"click": ".ea-delete-stage"}


def test_only_local_roles_have_a_delete_button_and_a_refused_one_is_aria_disabled(node, tmp_path):
    page = delete_page(node, tmp_path, probe=[".ea-delete"])
    assert page["errors"] == [], failures(page)
    buttons = delete_buttons(page)
    assert "admin" not in buttons and "power" not in buttons and "user" not in buttons
    assert buttons["analyst"] is None and buttons["lead"] is None and buttons["many"] is None
    assert buttons["solo"] == "true" and buttons["mine"] == "true"
    titles = dict((b["attrs"]["data-role"], b["attrs"]["title"]) for b in page["probes"][".ea-delete"])
    assert titles["solo"].startswith("1 user holds only solo (erin).")
    assert titles["mine"] == "You hold mine yourself. Deleting it could lock you out."
    # The reason is in the accessible name too, not only the hover text.
    labels = dict((b["attrs"]["data-role"], b["attrs"]["aria-label"]) for b in page["probes"][".ea-delete"])
    assert labels["mine"].endswith("You hold mine yourself. Deleting it could lock you out.")
    assert labels["analyst"] == "Delete analyst"


def test_a_read_only_page_has_no_delete_button(node, tmp_path):
    page = delete_page(node, tmp_path, model=delete_model(caps=("edit_user",)), probe=[".ea-delete"])
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-delete"] == []


def test_the_delete_panel_lists_who_holds_it_who_imports_it_and_what_names_it(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst")])
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "Delete role analyst?" in text
    assert "Users who hold it directly (1):carol" in text
    assert "They lose analyst at Save and keep their other roles." in text
    assert "Roles that import it (1):lead" in text
    assert "They stop inheriting from analyst at Save." in text
    # Object and app names quoted, as App management writes them (UX W4).
    assert 'Search macro "analyst_only" in "search" (read, write)' in text
    assert 'App "myapp" (read)' in text
    assert "for_everyone" not in text            # * is not the name
    assert "Splunk does not remove the name from their permissions" in text
    assert "Only objects your account can see are listed." in text
    assert posted(page) == []                    # opening asks Splunk for nothing but reads
    assert page["active"]["classes"] == ["ea-delete-title"]   # focus moved into the panel


def test_the_panel_says_so_when_nobody_holds_or_imports_or_names_the_role(node, tmp_path):
    empty = {"status": 200, "json": dict(apps_answer()["json"], objects=[])}
    page = delete_page(node, tmp_path, steps=[open_delete("mine" if False else "lead")], apps=empty)
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "No user holds it directly." in text and "No role imports it." in text
    assert "No object or app you can see names it in its permissions." in text


def test_the_panel_shows_a_loading_line_and_an_error_when_the_lookup_fails(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst")],
                       get_answers={APPS_URL: {"pending": True}}, probe=[".ea-delete-refs"])
    assert page["errors"] == [], failures(page)
    assert "Looking for objects whose permissions name analyst..." in page["root_text"]
    # A status region from the first paint, so the lookup's result is announced when it ends.
    assert page["probes"][".ea-delete-refs"][0]["attrs"]["role"] == "status"
    page = delete_page(node, tmp_path, steps=[open_delete("analyst")],
                       get_answers={APPS_URL: {"status": 403, "json": {"messages": [{"type": "ERROR", "text": "No way."}]}}})
    assert "Could not check the objects' permissions: No way." in page["root_text"]
    assert "Looking for" not in page["root_text"]
    # Staging is still allowed after a failed lookup.
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE],
                       get_answers={APPS_URL: {"status": 403, "json": {}}})
    assert "will be deleted" in page["root_text"]


def test_each_list_in_the_panel_is_cut_at_twenty_and_counts_the_rest(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("many")])
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "Users who hold it directly (25):" in text
    assert "holder19, and 5 more" in text and "holder20" not in text
    assert "Roles that import it (25):" in text
    assert "importer19, and 5 more" in text and "importer20," not in text


def test_a_lookup_that_ends_after_the_panel_closed_changes_nothing(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), {"click": ".ea-delete-cancel"}])
    assert page["errors"] == [], failures(page)
    assert "Delete role analyst?" not in page["root_text"] and "analyst_only" not in page["root_text"]
    assert page["active"]["attrs"].get("data-role") == "analyst"   # focus is back on its Delete
    assert "ea-delete" in page["active"]["classes"]


def test_escape_closes_the_panel_and_stages_nothing(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), {"focus": ".ea-delete-stage"},
                                              {"key": "Escape"}])
    assert page["errors"] == [], failures(page)
    assert "Delete role analyst?" not in page["root_text"] and "will be deleted" not in page["root_text"]
    assert "Save changes" in page["root_text"]


def test_staging_a_deletion_marks_the_row_counts_in_save_and_sends_it_last(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE], probe=[
        "th.ea-role-deleting .ea-role-name", ".ea-badge-delete", ".ea-discard-delete",
        '.ea-cell input[data-role="analyst"]'])
    assert page["errors"] == [], failures(page)
    assert [p["text"] for p in page["probes"]["th.ea-role-deleting .ea-role-name"]] == ["analyst"]
    assert [p["text"] for p in page["probes"][".ea-badge-delete"]] == ["will be deleted"]
    assert page["probes"][".ea-discard-delete"][0]["attrs"]["aria-label"] == "Undo the deletion of analyst"
    assert all(locked_box(p) for p in page["probes"]['.ea-cell input[data-role="analyst"]'])
    assert 'Staged the deletion of "analyst". Save to delete it.' in page["root_text"]
    assert "Save 1 change(s)" in page["root_text"]
    assert posted(page) == []
    answer = {"results": [{"role": "analyst", "status": "deleted", "message": ""}], "created": 0,
              "updated": 0, "deleted": 1, "unchanged": 0, "failed": 0}
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + SAVE,
                       post_answer=answer)
    assert page["errors"] == [], failures(page)
    assert posted(page) == [{"changes": [], "delete_roles": ["analyst"]}]
    assert "Deleted 1 role(s)." in page["root_text"]
    assert "Updated 0 role(s)" not in page["root_text"]


def test_staging_drops_the_roles_own_unsaved_changes_and_the_ticks_that_import_it(node, tmp_path):
    tabs = [t["id"] for t in delete_model()["tabs"]]
    inheritance = tabs.index("inheritance")
    steps = [{"check": '.ea-cell input[data-role="analyst"][data-item="web"]'},
             {"click": ".ea-tab", "nth": inheritance},
             {"check": '.ea-cell input[data-role="solo"][data-item="analyst"]'},
             open_delete("analyst")]
    page = delete_page(node, tmp_path, steps=steps)
    assert page["errors"] == [], failures(page)
    assert "Staging the deletion discards 1 unsaved change to analyst and 1 unsaved tick that makes " \
        "another role import it." in page["root_text"]
    page = delete_page(node, tmp_path, steps=steps + [STAGE_DELETE])
    # Its own change and the other role's tick are counted apart, not both as "its" changes.
    assert 'Staged the deletion of "analyst". Save to delete it. Discarded 1 unsaved change to it and ' \
        '1 unsaved tick that imports it.' in page["root_text"]
    assert "Save 1 change(s)" in page["root_text"]
    answer = {"results": [{"role": "analyst", "status": "deleted", "message": ""}], "created": 0,
              "updated": 0, "deleted": 1, "unchanged": 0, "failed": 0}
    page = delete_page(node, tmp_path, steps=steps + [STAGE_DELETE] + SAVE, post_answer=answer)
    assert page["errors"] == [], failures(page)
    assert posted(page) == [{"changes": [], "delete_roles": ["analyst"]}]


def test_a_staged_role_cannot_be_ticked_for_another_role_to_import(node, tmp_path):
    tabs = [t["id"] for t in delete_model()["tabs"]]
    page = delete_page(node, tmp_path, steps=[
        open_delete("analyst"), STAGE_DELETE, {"click": ".ea-tab", "nth": tabs.index("inheritance")}],
        probe=['.ea-cell input[data-role="solo"][data-item="analyst"]',
               '.ea-cell input[data-role="solo"][data-item="lead"]'])
    assert page["errors"] == [], failures(page)
    locked = page["probes"]['.ea-cell input[data-role="solo"][data-item="analyst"]'][0]
    free = page["probes"]['.ea-cell input[data-role="solo"][data-item="lead"]'][0]
    assert locked_box(locked) and not locked_box(free) and not free["disabled"]


def test_the_review_lists_the_deletion_with_its_counts_and_its_x_undoes_it(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE, {"click": ".ea-save"}])
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "Delete 1 role(s)?" in text
    assert "Delete role" in text
    assert "Held by 1 user directly; imported by 1 role; named in the permissions of 2 objects." in text
    assert "Apply 1 change(s)" in text
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE, {"click": ".ea-save"},
                                              {"click": ".ea-review-discard"}])
    assert "will be deleted" not in page["root_text"]
    assert "Nothing left to save: every change was discarded." in page["root_text"]


def test_the_review_tags_a_deletion_the_role_filter_hides(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[
        open_delete("analyst"), STAGE_DELETE, {"fill": ".ea-role-filter", "value": "lead"},
        {"click": ".ea-save"}])
    assert page["errors"] == [], failures(page)
    assert "hidden by filter" in page["root_text"]


def test_the_summary_names_creates_edits_and_deletes_together(node, tmp_path):
    steps = [{"check": '.ea-cell input[data-role="lead"][data-item="web"]'}] + NEW_ROLE_STEPS + [
        open_delete("analyst"), STAGE_DELETE, {"click": ".ea-save"}]
    page = delete_page(node, tmp_path, steps=steps)
    assert page["errors"] == [], failures(page)
    assert "Create 1 new role(s), apply 1 change(s) to 1 role(s) and delete 1 role(s)?" in page["root_text"]


def test_activating_a_refused_delete_says_why_and_stages_nothing(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("solo")])
    assert page["errors"] == [], failures(page)
    assert "1 user holds only solo (erin). Splunk deletes a user whose last role is deleted" in page["root_text"]
    assert "Delete role solo?" not in page["root_text"] and "Save changes" in page["root_text"]
    page = delete_page(node, tmp_path, steps=[open_delete("mine")])
    assert "You hold mine yourself. Deleting it could lock you out." in page["root_text"]


def test_discard_changes_and_the_row_x_undo_a_staged_deletion(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE, {"click": ".ea-discard-delete"}])
    assert page["errors"] == [], failures(page)
    assert "will be deleted" not in page["root_text"] and 'Undid the deletion of "analyst".' in page["root_text"]
    assert page["active"]["attrs"].get("data-role") == "analyst"
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE, {"click": ".ea-discard"}])
    assert "will be deleted" not in page["root_text"] and "Save changes" in page["root_text"]


def test_the_page_script_keeps_a_staged_deletion_out_of_a_csv_and_says_so(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE, {"click": ".ea-export"}])
    assert page["errors"] == [], failures(page)
    assert "1 unsaved change(s) were left out" in page["root_text"]


def test_a_refused_delete_keeps_it_staged_and_a_vanished_role_drops_it_with_a_line(node, tmp_path):
    refused = {"results": [{"role": "analyst", "status": "error",
                            "message": "Not deleted: Splunk has no role named analyst; it may have been deleted elsewhere."}],
               "created": 0, "updated": 0, "deleted": 0, "unchanged": 0, "failed": 1}
    gone = dict(delete_model())
    gone["roles"] = [r for r in gone["roles"] if r["name"] != "analyst"]
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + SAVE,
                       post_answer=refused, later_models=[gone])
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "analyst: Not deleted: Splunk has no role named analyst" in text
    assert "1 could not be saved and still show as unsaved:" in text
    assert 'The role "analyst" no longer exists, so its staged deletion was dropped.' in text
    assert "will be deleted" not in text
    # A refusal that leaves the role there keeps the deletion staged.
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + SAVE,
                       post_answer=dict(refused, results=[dict(refused["results"][0], message="Not deleted: no")]))
    assert "analyst: Not deleted: no" in page["root_text"] and "will be deleted" in page["root_text"]


def test_a_reload_drops_a_deletion_that_is_no_longer_allowed_and_says_why(node, tmp_path):
    refused = {"results": [{"role": "analyst", "status": "error", "message": "Not deleted: x"}],
               "created": 0, "updated": 0, "deleted": 0, "unchanged": 0, "failed": 1}
    later = delete_model()
    for role in later["roles"]:
        if role["name"] == "analyst":
            role["delete"] = {"allowed": False, "reason": "1 user holds only analyst (carol)."}
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + SAVE,
                       post_answer=refused, later_models=[later])
    assert 'The staged deletion of "analyst" was dropped: 1 user holds only analyst (carol).' in page["root_text"]


def test_clone_does_not_stage_an_import_of_a_role_staged_for_deletion(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[
        open_delete("analyst"), STAGE_DELETE, {"click": '.ea-clone[data-role="lead"]'},
        {"click": ".ea-new-role-stage"}] + SAVE)
    assert page["errors"] == [], failures(page)
    body = posted(page)[0]
    assert body["delete_roles"] == ["analyst"]
    assert not [c for c in body["changes"] if c.get("item") == "analyst"]


# ---------------------------------------------------- effective access panel (item 184)

class AccessGateway(UsersGateway):
    """Roles with access values, one of them a filter holding markup."""
    def list_roles(self):
        return [
            {"name": "user", "content": {"capabilities": ["search"], "srchIndexesAllowed": ["main"],
                                         "srchFilter": "<b>x</b>", "srchJobsQuota": 3}},
            {"name": "power", "content": {"capabilities": ["schedule_search"], "srchJobsQuota": 10,
                                          "imported_roles": ["user"]}},
            {"name": "admin", "content": {}},
        ]


def access_model():
    return _ok(users_core.handle_request("GET", None, AccessGateway()))


OPEN_ALICE = [{"click": '.ea-user-open[data-user="alice"]'}]


def panel_text(page):
    start = page["root_text"].find("Effective access of alice")
    assert start >= 0, page["root_text"][-500:]
    return page["root_text"][start:]


def test_a_users_name_opens_their_effective_access(node, tmp_path):
    page = run_page(node, tmp_path, "user_management", steps=OPEN_ALICE, model=access_model())
    assert page["errors"] == [], failures(page)
    text = panel_text(page)
    assert 'search from "user"' in text and 'main from "user"' in text
    assert "<b>x</b>" in text                      # the filter's markup is text (the stub parses none)
    assert '3, from "user"' in text and "Includes unsaved role changes" not in text


def test_the_unsaved_role_note_quotes_each_role_name(node, tmp_path):
    # A role named after an ordinary word ("user") must read as a name; each name has its own quotes
    # and the lists keep their commas and semicolon (item 232).
    cell = '.ea-cell input[data-user="alice"][data-item="%s"]'
    steps = OPEN_ALICE + [{"check": cell % "power"}, {"check": cell % "admin"}, {"uncheck": cell % "user"}]
    page = run_page(node, tmp_path, "user_management", steps=steps, model=access_model())
    assert page["errors"] == [], failures(page)
    assert 'Includes unsaved role changes: adds "admin", "power"; removes "user".' in panel_text(page)


def test_a_staged_tick_shows_in_the_open_panel(node, tmp_path):
    tick = [{"check": '.ea-cell input[data-user="alice"][data-item="power"]'}]
    page = run_page(node, tmp_path, "user_management", steps=OPEN_ALICE + tick, model=access_model())
    assert page["errors"] == [], failures(page)
    text = panel_text(page)
    assert 'Includes unsaved role changes: adds "power".' in text
    assert 'schedule_search from "power" (unsaved)' in text
    assert '10, from "power"(unsaved; was 3, from "user")' in text


def test_the_panel_says_so_when_the_endpoint_is_the_previous_version(node, tmp_path):
    """A persistent handler can outlive an upgrade: roles without access values must not be
    shown as a user with no capabilities."""
    model = access_model()
    del model["limits"]
    for role in model["roles"]:
        del role["access"]
    page = run_page(node, tmp_path, "user_management", steps=OPEN_ALICE, model=model)
    assert page["errors"] == [], failures(page)
    text = panel_text(page)
    assert "Splunk is still running the previous version of this app's endpoint, so alice's " \
        "effective access cannot be shown. Restart Splunk (needed once after the app is " \
        "upgraded), then click Reload." in text
    assert "No capabilities." not in text and "Searchable indexes" not in text


# ------------------------- every label that names a role as a source quotes it (item 334)

class AccessSourcesGateway(UsersGateway):
    """Two roles named after ordinary words: alice holds power, which imports user. Both disallow
    _audit; user has no job limit, a filter and a disk limit; power sets a default app."""
    def list_users(self):
        users = UsersGateway.list_users(self)
        users[0]["content"]["roles"] = ["power"]
        users[0]["content"]["defaultAppSourceRole"] = "power"
        return users

    def list_roles(self):
        return [
            {"name": "user", "content": {"capabilities": ["search"], "srchIndexesAllowed": ["main", "_audit"],
                                         "srchIndexesDisallowed": ["_audit"], "srchJobsQuota": 0,
                                         "srchFilter": "index=main", "srchDiskQuota": 100}},
            {"name": "power", "content": {"capabilities": ["search"], "srchIndexesDisallowed": ["_audit"],
                                          "imported_roles": ["user"], "defaultApp": "launcher"}},
            {"name": "admin", "content": {}},
        ]


def test_each_label_in_the_panel_quotes_the_role_it_names(node, tmp_path):
    model = _ok(users_core.handle_request("GET", None, AccessSourcesGateway()))
    page = run_page(node, tmp_path, "user_management", steps=OPEN_ALICE, model=model,
                    probe=[".ea-panel .ea-access-item", ".ea-panel .ea-access-name"])
    assert page["errors"] == [], failures(page)
    items = [p["text"] for p in page["probes"][".ea-panel .ea-access-item"]]
    # The Roles list: the listed role stays bare, the one it is reached through is quoted.
    assert "power held directly" in items and 'user through "power"' in items
    # Several roles are quoted one by one, never as one name.
    assert 'search from "power", "user" (through "power")' in items
    assert '_audit from "user" (through "power") not searchable: disallowed by "power", "user"' in items
    # The search filter and the limits listed one line per role name theirs the same way.
    assert 'index=main from "user" (through "power")' in items
    assert '100 from "user" (through "power")' in items
    text = panel_of(page, "alice")
    assert 'No limit (0 on "user")' in text
    assert 'launcher, from "power"' in text
    # The entries of the lists are not quoted.
    listed = [p["text"] for p in page["probes"][".ea-panel .ea-access-name"]]
    assert "main" in listed and "_audit" in listed and not [n for n in listed if '"' in n]


# ------------------------- the panel follows a Default app staged on the Settings tab (item 196)

class AccessAppGateway(AccessGateway):
    """AccessGateway where the power role sets a default app: alice has none of her own and
    Splunk's default applies; bob holds power and has his own, search."""
    def list_roles(self):
        roles = AccessGateway.list_roles(self)
        roles[1]["content"]["defaultApp"] = "launcher"
        return roles


def access_app_model():
    return _ok(users_core.handle_request("GET", None, AccessAppGateway()))


SETTINGS = {"click": ".ea-tab", "nth": 1}
OPEN_BOB = [{"click": '.ea-user-open[data-user="bob"]'}]


def pick_app(user, value):
    return {"fill": 'select.ea-setting-input[data-user="%s"][data-field="defaultApp"]' % user,
            "value": value, "change": True}


def panel_of(page, user):
    start = page["root_text"].find("Effective access of " + user)
    assert start >= 0, page["root_text"][-500:]
    return page["root_text"][start:]


def test_a_staged_default_app_shows_in_the_open_panel(node, tmp_path):
    page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                    steps=OPEN_ALICE + [SETTINGS, pick_app("alice", "search")])
    assert page["errors"] == [], failures(page)
    text = panel_of(page, "alice")
    assert "search, set on the user (overrides the roles) (unsaved; was Splunk's default (launcher))" in text
    assert 'Includes an unsaved default app change: sets it to "search".' in text
    # Only the Default app line moves: nothing in the role sections is marked.
    assert "Includes unsaved role changes" not in text and "(unsaved)" not in text


def test_clearing_a_users_own_default_app_shows_what_the_roles_give(node, tmp_path):
    page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                    steps=OPEN_BOB + [SETTINGS, pick_app("bob", "")])
    assert page["errors"] == [], failures(page)
    text = panel_of(page, "bob")
    assert 'launcher, from "power" (unsaved; was search, set on the user (overrides the roles))' in text
    assert "Includes an unsaved default app change: clears the user's own, so their roles decide." in text


def test_the_panel_reads_a_default_app_staged_before_it_opened(node, tmp_path):
    page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                    steps=[SETTINGS, pick_app("alice", "search")] + OPEN_ALICE)
    assert page["errors"] == [], failures(page)
    text = panel_of(page, "alice")
    assert "search, set on the user (overrides the roles) (unsaved; was Splunk's default (launcher))" in text
    assert 'Includes an unsaved default app change: sets it to "search".' in text


def test_undoing_a_staged_default_app_returns_the_panel_to_the_saved_state(node, tmp_path):
    staged = run_page(node, tmp_path, "user_management", model=access_app_model(),
                      steps=OPEN_ALICE + [SETTINGS, pick_app("alice", "search")])
    assert "(unsaved; was" in panel_of(staged, "alice"), "the premise: the change shows before it is undone"
    x = {"click": '.ea-setting-cell .ea-discard-one[data-user="alice"][data-field="defaultApp"]'}
    for undo in ([x], [pick_app("alice", "")], [{"click": ".ea-discard"}]):
        page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                        steps=OPEN_ALICE + [SETTINGS, pick_app("alice", "search")] + undo)
        assert page["errors"] == [], failures(page)
        text = panel_of(page, "alice")
        assert "Splunk's default (launcher)" in text and "(unsaved" not in text, undo
        assert "Includes an unsaved" not in text, undo


def test_a_role_tick_and_a_default_app_change_share_the_note(node, tmp_path):
    tick = {"check": '.ea-cell input[data-user="bob"][data-item="admin"]'}
    page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                    steps=OPEN_BOB + [tick, SETTINGS, pick_app("bob", "")])
    assert page["errors"] == [], failures(page)
    text = panel_of(page, "bob")
    assert 'Includes unsaved role changes: adds "admin". Includes an unsaved default app change: ' \
        "clears the user's own, so their roles decide." in text
    assert 'launcher, from "power" (unsaved; was search, set on the user (overrides the roles))' in text


def test_a_default_app_staged_for_another_user_leaves_the_open_panel_alone(node, tmp_path):
    """The panel is alice's: bob's staged app is not hers, so it neither changes her Default app
    line nor adds a note."""
    page = run_page(node, tmp_path, "user_management", model=access_app_model(),
                    steps=OPEN_ALICE + [SETTINGS, pick_app("bob", "")])
    assert page["errors"] == [], failures(page)
    text = panel_of(page, "alice")
    assert "Splunk's default (launcher)" in text and "Includes an unsaved" not in text


# ------------------------------------------- the Table view of App management (item 187)

TO_TABLE = {"click": 'button[data-fid="view:table"]'}
TABLE_ROWS = "tr.ea-row"
ROW_NAMES = "tr.ea-row .ea-object-name"


def names(page, selector=ROW_NAMES):
    return [probe["text"] for probe in page["probes"][selector]]


def attr_of(page, selector, attribute):
    return [probe["attrs"].get(attribute) for probe in page["probes"][selector]]


def test_the_harness_probe_reports_every_match_and_nothing_for_a_missing_selector(node, tmp_path):
    # Not a failing-first test: the probe did not exist before this item.
    page = run_page(node, tmp_path, "app_management", probe=[".ea-object-name", ".no-such-class"])
    assert page["errors"] == [], failures(page)
    assert page["probes"][".no-such-class"] == []
    found = page["probes"][".ea-object-name"]
    assert [p["text"] for p in found] == ["Slow requests", "Errors per hour", "errors_only"]   # Myapp's box, then Search's
    assert found[0]["attrs"]["type"] == "button" and found[0]["attrs"]["data-fid"].startswith("open:")


def test_the_page_opens_in_boxes_with_the_view_buttons(node, tmp_path):
    page = run_page(node, tmp_path, "app_management",
                    probe=['button[data-fid="view:boxes"]', 'button[data-fid="view:table"]', ".ea-grid", "table.ea-objtable"])
    assert page["errors"] == [], failures(page)
    assert attr_of(page, 'button[data-fid="view:boxes"]', "aria-pressed") == ["true"]
    assert attr_of(page, 'button[data-fid="view:table"]', "aria-pressed") == ["false"]
    assert len(page["probes"][".ea-grid"]) == 1 and page["probes"]["table.ea-objtable"] == []


def test_the_table_view_lists_each_object_with_its_columns(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE],
                    probe=['button[data-fid="view:boxes"]', 'button[data-fid="view:table"]', ".ea-grid",
                           "table.ea-objtable", TABLE_ROWS, "th[scope=\"col\"]"])
    assert page["errors"] == [], failures(page)
    probes = page["probes"]
    assert attr_of(page, 'button[data-fid="view:table"]', "aria-pressed") == ["true"]
    assert attr_of(page, 'button[data-fid="view:boxes"]', "aria-pressed") == ["false"]
    assert probes[".ea-grid"] == [] and len(probes["table.ea-objtable"]) == 1
    # The sorted column's arrow (aria-hidden) follows its name.
    assert [p["text"].rstrip("▲▼") for p in probes['th[scope="col"]']] == \
        ["", "Name", "Type", "App", "Owner", "Sharing", "State"]
    rows = [p["text"] for p in probes[TABLE_ROWS]]
    assert len(rows) == 3
    first = rows[0]
    for text in ("Errors per hour", "Report or alert", "Search", "nobody", "This app", "default"):
        assert text in first, (text, first)
    assert "errors_only" in rows[1] and "Search macro" in rows[1]
    assert "Slow requests" in rows[2] and "Myapp" in rows[2]


def test_the_table_sorts_by_name_and_reverses_on_a_second_click(node, tmp_path):
    sort_name = {"click": 'button[data-sort="name"]'}
    probe = [ROW_NAMES, "table.ea-objtable", 'th[aria-sort]']
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE], probe=probe)
    assert names(page) == ["Errors per hour", "errors_only", "Slow requests"], "Name ascending is the default"
    assert attr_of(page, "table.ea-objtable", "data-sort") == ["name:asc"]
    assert attr_of(page, "th[aria-sort]", "aria-sort") == ["ascending"]
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE, sort_name], probe=probe)
    assert page["errors"] == [], failures(page)
    assert names(page) == ["Slow requests", "errors_only", "Errors per hour"]
    assert attr_of(page, "table.ea-objtable", "data-sort") == ["name:desc"]
    assert attr_of(page, "th[aria-sort]", "aria-sort") == ["descending"]
    assert "Sorted by Name, descending." in page["root_text"]


def test_the_table_sorts_by_app_label_and_a_new_column_starts_ascending(node, tmp_path):
    # Slow requests is in "myapp" (label Myapp), Errors per hour and errors_only in "search" (label Search).
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, {"click": 'button[data-sort="app"]'}], probe=[ROW_NAMES, "th[aria-sort]"])
    assert page["errors"] == [], failures(page)
    assert names(page) == ["Slow requests", "Errors per hour", "errors_only"]
    assert attr_of(page, "th[aria-sort]", "aria-sort") == ["ascending"]
    assert "Sorted by App, ascending." in page["root_text"]
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, {"click": 'button[data-sort="app"]'}, {"click": 'button[data-sort="app"]'}],
                    probe=[ROW_NAMES])
    assert names(page) == ["Errors per hour", "errors_only", "Slow requests"]


def test_the_table_puts_staged_rows_first_when_sorted_by_state(node, tmp_path):
    # Slow requests is staged for deletion through the boxes; it sorts after Errors per hour by
    # name, so only a State sort can bring it first.
    keys = run_page(node, tmp_path, "app_management", probe=['.ea-select'])["probes"][".ea-select"]
    slow = [k["attrs"]["data-fid"] for k in keys if "Slow requests" in k["attrs"]["aria-label"]]
    assert len(slow) == 1, keys
    steps = [{"check": '.ea-select[data-fid="%s"]' % slow[0]}, {"click": 'button[data-fid="delete-selected"]'},
             TO_TABLE, {"click": 'button[data-sort="state"]'}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[ROW_NAMES, TABLE_ROWS])
    assert page["errors"] == [], failures(page)
    assert names(page) == ["Slow requests", "Errors per hour", "errors_only"]
    assert "will be deleted" in page["probes"][TABLE_ROWS][0]["text"]
    assert "default" in page["probes"][TABLE_ROWS][1]["text"]


def test_the_table_draws_at_most_1000_rows_and_says_so(node, tmp_path):
    model = big_model(1200)
    total = len([o for o in model["objects"] if o["type"] in ("macro", "savedsearch")])
    assert total == len(model["objects"]) and total > 1000, "the premise: every object is on show"
    page = run_page(node, tmp_path, "app_management", model=model, steps=[TO_TABLE], probe=[TABLE_ROWS])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][TABLE_ROWS]) == 1000
    assert "Showing the first 1000 of %d objects; narrow them with the filters." % total in page["root_text"]


def test_a_table_of_fewer_than_1000_rows_has_no_cap_message(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE], probe=[TABLE_ROWS])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][TABLE_ROWS]) == 3
    assert "Showing the first" not in page["root_text"]


def test_the_selection_hint_in_the_table_says_to_tick_rows(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE])
    assert page["errors"] == [], failures(page)
    assert "Tick objects to move, copy, re-permission, disable or delete several at once, " \
        "or click an object's name to see and change it." in page["root_text"]
    assert "drag an object" not in page["root_text"] and "switch to Boxes" not in page["root_text"]
    boxes = run_page(node, tmp_path, "app_management")
    assert "drag an object" in boxes["root_text"] and "switch to Boxes" not in boxes["root_text"]


def test_switching_back_to_boxes_restores_the_grid_and_keeps_the_sort(node, tmp_path):
    steps = [TO_TABLE, {"click": 'button[data-sort="name"]'}, {"click": 'button[data-fid="view:boxes"]'}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[".ea-grid", "table.ea-objtable"])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-grid"]) == 1 and page["probes"]["table.ea-objtable"] == []
    page = run_page(node, tmp_path, "app_management", steps=steps + [TO_TABLE],
                    probe=["table.ea-objtable"])
    assert attr_of(page, "table.ea-objtable", "data-sort") == ["name:desc"]


def test_a_table_with_no_matching_object_says_so_and_draws_no_empty_table(node, tmp_path):
    steps = [TO_TABLE, {"fill": ".ea-filter", "value": "zzz-no-such-object"}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=["table.ea-objtable"])
    assert page["errors"] == [], failures(page)
    assert page["probes"]["table.ea-objtable"] == []
    assert "zzz-no-such-object" in page["root_text"]


def test_a_name_with_markup_is_text_in_the_table(node, tmp_path):
    model = apps_model()
    model["objects"][0]["name"] = "<img src=x onerror=alert(1)>"
    page = run_page(node, tmp_path, "app_management", model=model, steps=[TO_TABLE],
                    probe=["img", "tr.ea-row .ea-object-name"])
    assert page["errors"] == [], failures(page)
    assert "<img src=x onerror=alert(1)>" in names(page)
    assert page["probes"]["img"] == []


def select_fid(node, tmp_path, name, **overrides):
    """The data-fid of the tick box of the object called ``name`` (read from the Boxes view)."""
    boxes = run_page(node, tmp_path, "app_management", probe=[".ea-select"], **overrides)["probes"][".ea-select"]
    found = [b["attrs"]["data-fid"] for b in boxes if b["attrs"]["aria-label"].endswith(" " + name)]
    assert len(found) == 1, (name, found)
    return found[0]


def test_names_sort_character_by_character_ignoring_case(node, tmp_path):
    model = apps_model()
    searches = [o for o in model["objects"] if o["type"] == "savedsearch"]
    assert len(searches) == 2, "the premise: the model's two saved searches"
    searches[0]["name"], searches[1]["name"] = "A2", "a10"
    page = run_page(node, tmp_path, "app_management", model=model, steps=[TO_TABLE], probe=[ROW_NAMES])
    assert page["errors"] == [], failures(page)
    assert names(page) == ["a10", "A2", "errors_only"]


TABLE_TICKS = "tr.ea-row .ea-select"
TABLE_TICKED = "tr.ea-row .ea-select:checked"
SHOWN_TICK = 'th[scope="col"] .ea-select-shown'
BAR_DELETE = 'button[data-fid="delete-selected"]'


def test_a_selection_carries_between_boxes_and_table_both_ways(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[{"check": ".ea-object .ea-select"}, TO_TABLE],
                    probe=[".ea-selected-mark", TABLE_TICKED, TABLE_TICKS])
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-selected-mark"] == [], "the stop-gap badge is gone"
    assert len(page["probes"][TABLE_TICKS]) == 3 and len(page["probes"][TABLE_TICKED]) == 1
    assert "1 object selected" in page["root_text"]
    back = {"click": 'button[data-fid="view:boxes"]'}
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE, {"check": TABLE_TICKS}, back],
                    probe=[".ea-object .ea-select:checked", ".ea-select-app:checked", ".ea-select-app"])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-object .ea-select:checked"]) == 1
    assert "1 object selected" in page["root_text"]
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE], probe=[TABLE_TICKED])
    assert page["probes"][TABLE_TICKED] == []


def test_each_table_row_has_a_tick_box_named_for_its_object(node, tmp_path):
    boxes = run_page(node, tmp_path, "app_management", probe=[".ea-object .ea-select"])["probes"][".ea-object .ea-select"]
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE],
                    probe=[TABLE_TICKS, SHOWN_TICK, "tr.ea-row .ea-col-tick", "tr.ea-row[draggable]"])
    assert page["errors"] == [], failures(page)
    ticks = page["probes"][TABLE_TICKS]
    assert sorted(t["attrs"]["aria-label"] for t in ticks) == sorted(b["attrs"]["aria-label"] for b in boxes)
    assert sorted(t["attrs"]["data-fid"] for t in ticks) == sorted(b["attrs"]["data-fid"] for b in boxes)
    assert all(t["attrs"]["type"] == "checkbox" for t in ticks)
    assert len(page["probes"]["tr.ea-row .ea-col-tick"]) == 3, "each row has a tick cell"
    assert page["probes"]["tr.ea-row[draggable]"] == [], "there is no drag in the table"
    shown = page["probes"][SHOWN_TICK]
    assert [s["attrs"]["aria-label"] for s in shown] == ["Select all 3 objects shown"]
    assert shown[0]["attrs"]["title"] == "Select all objects shown in the table"


def test_ticking_a_table_row_selects_it_and_the_bar_acts_from_the_table(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE, {"check": TABLE_TICKS}],
                    probe=[TABLE_TICKED, BAR_DELETE, "table.ea-objtable"])
    assert page["errors"] == [], failures(page)
    assert "1 object selected" in page["root_text"]
    assert len(page["probes"][TABLE_TICKED]) == 1 and len(page["probes"][BAR_DELETE]) == 1
    assert len(page["probes"]["table.ea-objtable"]) == 1
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, {"check": TABLE_TICKS}, {"click": BAR_DELETE}], probe=[TABLE_ROWS])
    assert "will be deleted" in page["probes"][TABLE_ROWS][0]["text"], page["probes"][TABLE_ROWS][0]["text"]
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, {"check": TABLE_TICKS}, {"uncheck": TABLE_TICKS}], probe=[TABLE_TICKED])
    assert "1 object selected" not in page["root_text"] and page["probes"][TABLE_TICKED] == []
    assert "Tick objects to move" in page["root_text"]


def test_the_table_header_tick_selects_every_row_shown_and_only_those(node, tmp_path):
    both = [TO_TABLE, {"check": SHOWN_TICK}]
    page = run_page(node, tmp_path, "app_management", steps=both, probe=[TABLE_TICKED, SHOWN_TICK + ":checked"])
    assert page["errors"] == [], failures(page)
    assert "3 objects selected" in page["root_text"]
    assert len(page["probes"][TABLE_TICKED]) == 3 and len(page["probes"][SHOWN_TICK + ":checked"]) == 1
    # A filter leaving one of the two: the header takes that one only.
    narrow = {"fill": ".ea-filter", "value": "Slow"}
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE, narrow, {"check": SHOWN_TICK}],
                    probe=[TABLE_TICKED, SHOWN_TICK])
    assert "1 object selected" in page["root_text"], page["root_text"]
    assert [s["attrs"]["aria-label"] for s in page["probes"][SHOWN_TICK]] == ["Select all 1 object shown"]
    # Widening the filter again: the other row is not ticked, and the header is not ticked.
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, narrow, {"check": SHOWN_TICK}, {"fill": ".ea-filter", "value": ""}],
                    probe=[TABLE_TICKED, SHOWN_TICK + ":checked"])
    assert len(page["probes"][TABLE_TICKED]) == 1 and page["probes"][SHOWN_TICK + ":checked"] == []
    # Unticking the header clears only what is shown.
    page = run_page(node, tmp_path, "app_management", steps=both + [{"uncheck": SHOWN_TICK}], probe=[TABLE_TICKED])
    assert page["probes"][TABLE_TICKED] == [] and "selected" not in page["root_text"].replace("Selected objects", "")


def test_a_ticked_object_a_filter_hides_stays_listed_and_selected(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, {"fill": ".ea-filter", "value": "Slow"}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[TABLE_TICKED])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][TABLE_TICKED]) == 3, "a filter must not take a ticked row off the page"
    assert "3 objects selected" in page["root_text"]
    # The header acts on every row drawn, the ticked ones the filter would hide included.
    page = run_page(node, tmp_path, "app_management", steps=steps + [{"uncheck": SHOWN_TICK}],
                    probe=[TABLE_TICKED])
    assert page["probes"][TABLE_TICKED] == [] and "Tick objects to move" in page["root_text"]


BAR = ".ea-selection"


def bar_text(page):
    bars = page["probes"][BAR]
    assert len(bars) == 1, bars
    return bars[0]["text"]


LISTED_ONLY = " objects are listed only because they are selected."


def test_the_name_filter_keeps_ticked_objects_listed_and_the_count_line_says_so(node, tmp_path):
    both = [TO_TABLE, {"check": SHOWN_TICK}]
    narrow = {"fill": ".ea-filter", "value": "Slow"}
    page = run_page(node, tmp_path, "app_management", steps=both + [narrow], probe=[BAR, ROW_NAMES, ".ea-summary"])
    assert page["errors"] == [], failures(page)
    assert sorted(names(page)) == ["Errors per hour", "Slow requests", "errors_only"], names(page)
    assert bar_text(page).startswith("3 objects selected") and "hidden" not in bar_text(page), bar_text(page)
    summary = page["probes"][".ea-summary"][0]["text"]
    assert "2" + LISTED_ONLY in summary, summary
    # One pinned row reads as one; the same in Boxes.
    one = {"fill": ".ea-filter", "value": "errors"}
    page = run_page(node, tmp_path, "app_management", steps=both + [one], probe=[BAR, ".ea-summary"])
    assert "1 object is listed only because it is selected." in page["probes"][".ea-summary"][0]["text"]
    assert "hidden" not in bar_text(page), bar_text(page)
    page = run_page(node, tmp_path, "app_management", steps=both + [narrow, {"click": 'button[data-fid="view:boxes"]'}],
                    probe=[BAR, ".ea-summary", ".ea-object-name"])
    assert len(page["probes"][".ea-object-name"]) == 3
    assert "2" + LISTED_ONLY in page["probes"][".ea-summary"][0]["text"]
    # Widened again, or never narrowed: no such sentence.
    page = run_page(node, tmp_path, "app_management", steps=both + [narrow, {"fill": ".ea-filter", "value": ""}],
                    probe=[BAR, ".ea-summary"])
    assert "listed only" not in page["probes"][".ea-summary"][0]["text"]
    page = run_page(node, tmp_path, "app_management", steps=both, probe=[BAR, ".ea-summary"])
    assert "listed only" not in page["probes"][".ea-summary"][0]["text"] and "hidden" not in bar_text(page)
    # Nothing ticked: a filter says nothing of the kind.
    page = run_page(node, tmp_path, "app_management", steps=[TO_TABLE, narrow], probe=[".ea-summary"])
    assert "listed only" not in page["probes"][".ea-summary"][0]["text"]


def test_no_objects_match_still_shows_when_only_ticked_objects_are_listed(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, {"fill": ".ea-filter", "value": "no_such_object_zz"}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[BAR, ROW_NAMES, ".ea-summary", ".ea-message"])
    assert page["errors"] == [], failures(page)
    assert len(names(page)) == 3, "every ticked row is still listed"
    assert "3" + LISTED_ONLY in page["probes"][".ea-summary"][0]["text"]
    assert any(m["text"].startswith('No objects match the filter "no_such_object_zz"')
               for m in page["probes"][".ea-message"]), page["probes"][".ea-message"]
    assert "hidden" not in bar_text(page), bar_text(page)
    # In Boxes a box that lists only ticked rows says so beside its count.
    page = run_page(node, tmp_path, "app_management",
                    steps=[TO_TABLE, {"check": SHOWN_TICK}, {"fill": ".ea-filter", "value": "no_such_object_zz"},
                           {"click": 'button[data-fid="view:boxes"]'}], probe=[".ea-app-meta"])
    metas = " | ".join(m["text"] for m in page["probes"][".ea-app-meta"])
    assert "0 matches, plus 1 selected" in metas and "0 matches, plus 2 selected" in metas, metas


def test_ticked_objects_stay_listed_when_types_is_narrowed_to_none_or_to_another_type(node, tmp_path):
    both = [TO_TABLE, {"check": SHOWN_TICK}]
    page = run_page(node, tmp_path, "app_management", steps=both + [{"click": 'button[data-fid="types-button"]'},
                                                                   {"click": 'button[data-fid="types-2"]'}],
                    probe=[ROW_NAMES, ".ea-message"])
    assert page["errors"] == [], failures(page)
    assert len(names(page)) == 3, names(page)
    assert "No object types are selected" in page["root_text"]


def test_the_app_filter_keeps_an_app_on_show_for_its_ticked_objects_and_lists_only_those(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, {"fill": ".ea-app-filter", "value": "myapp"}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[BAR, ROW_NAMES, ".ea-summary"])
    assert page["errors"] == [], failures(page)
    assert len(names(page)) == 3, names(page)
    assert "3 objects selected" in bar_text(page) and "hidden" not in bar_text(page), bar_text(page)
    assert "Showing 2 apps and 3 objects" in page["probes"][".ea-summary"][0]["text"]
    # In Boxes the app the filter would hide lists only the ticked objects, not all of its own.
    model = apps_model()
    tick_one = [{"check": '.ea-select[data-fid="%s"]' % select_fid(node, tmp_path, "errors_only", model=model)},
                {"fill": ".ea-app-filter", "value": "myapp"}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=tick_one,
                    probe=['section.ea-app[data-app="search"] .ea-object-name', ".ea-app-meta", BAR])
    assert [p["text"] for p in page["probes"]['section.ea-app[data-app="search"] .ea-object-name']] == ["errors_only"]
    assert "1 selected" in " | ".join(m["text"] for m in page["probes"][".ea-app-meta"])
    assert "1 object is listed only because it is selected." in page["root_text"]


def test_the_built_in_tick_box_keeps_an_app_on_show_for_its_ticked_objects(node, tmp_path):
    # Launcher is the fixture's built-in app: give it an object, show it, select everything, then
    # untick "Show Splunk's built-in apps". Its object is still selected, and stays listed.
    gateway = AppsGateway()
    gateway.objects["admin/macros"] = gateway.objects["admin/macros"] + [
        knowledge_object("macro", "launcher_macro", "launcher"),
        knowledge_object("macro", "launcher_other", "launcher")]
    model = _ok(apps_core.handle_request("GET", None, None, gateway))
    builtin = 'input[data-fid="builtin"]'
    steps = [{"check": builtin}, TO_TABLE, {"check": SHOWN_TICK}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BAR, ROW_NAMES])
    assert page["errors"] == [], failures(page)
    assert "5 objects selected" in bar_text(page) and "hidden" not in bar_text(page), bar_text(page)
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"uncheck": builtin}],
                    probe=[BAR, ROW_NAMES, ".ea-summary"])
    assert page["errors"] == [], failures(page)
    assert "launcher_macro" in names(page) and len(names(page)) == 5, names(page)
    assert "hidden" not in bar_text(page), bar_text(page)
    assert "built-in app is hidden" not in page["probes"][".ea-summary"][0]["text"], "it is on show, not hidden"
    # Only the ticked objects of that app: untick one, redraw with the filter, and the other is all it lists.
    one = {"uncheck": 'input[data-fid="sel:%s"]' % key_of(model, "launcher_other")}
    page = run_page(node, tmp_path, "app_management", model=model,
                    steps=steps + [{"uncheck": builtin}, one, {"fill": ".ea-filter", "value": "x"},
                                   {"fill": ".ea-filter", "value": ""}], probe=[ROW_NAMES])
    assert "launcher_other" not in names(page) and "launcher_macro" in names(page), names(page)


def test_a_selected_object_in_a_box_the_page_keeps_on_show_is_not_counted_hidden(node, tmp_path):
    # Slow requests has a staged deletion: its app stays on show whatever the app filter says, so
    # the row is drawn and the bar must not call it hidden.
    slow = select_fid(node, tmp_path, "Slow requests")
    steps = [{"check": '.ea-select[data-fid="%s"]' % slow}, {"click": BAR_DELETE},
             {"fill": ".ea-app-filter", "value": "search"}]
    page = run_page(node, tmp_path, "app_management", steps=steps, probe=[BAR, ".ea-object-name"])
    assert page["errors"] == [], failures(page)
    assert "Slow requests" in [p["text"] for p in page["probes"][".ea-object-name"]], "premise: it is drawn"
    assert "1 object selected" in bar_text(page) and "hidden" not in bar_text(page), bar_text(page)


def test_a_staged_clone_row_has_no_tick_box(node, tmp_path):
    clone = [{"click": ".ea-object-name"}, {"click": 'button[data-fid="panel-clone"]'}]
    page = run_page(node, tmp_path, "app_management", steps=clone + [TO_TABLE], details=PANEL_DETAILS,
                    probe=["tr.ea-ghost", "tr.ea-ghost .ea-select", "tr.ea-ghost .ea-col-tick", TABLE_TICKS, SHOWN_TICK])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"]["tr.ea-ghost"]) == 1, "premise: the clone has a row of its own"
    assert page["probes"]["tr.ea-ghost .ea-select"] == []
    assert [p["text"] for p in page["probes"]["tr.ea-ghost .ea-col-tick"]] == [""]
    assert len(page["probes"][TABLE_TICKS]) == 3
    assert [s["attrs"]["aria-label"] for s in page["probes"][SHOWN_TICK]] == ["Select all 3 objects shown"]


def test_the_header_tick_acts_on_the_1000_rows_drawn(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=big_model(1200),
                    steps=[TO_TABLE, {"check": SHOWN_TICK}], probe=[SHOWN_TICK])
    assert page["errors"] == [], failures(page)
    assert "1000 objects selected" in page["root_text"]
    assert [s["attrs"]["aria-label"] for s in page["probes"][SHOWN_TICK]] == ["Select all 1000 objects shown"]


def test_the_cap_message_counts_staged_rows_it_leaves_out(node, tmp_path):
    model = big_model(1200)
    slow = select_fid(node, tmp_path, "Slow requests", model=model)
    stage = [{"check": '.ea-select[data-fid="%s"]' % slow}, {"click": 'button[data-fid="delete-selected"]'}, TO_TABLE]
    page = run_page(node, tmp_path, "app_management", model=model, steps=stage, probe=[ROW_NAMES])
    assert page["errors"] == [], failures(page)
    assert "Slow requests" not in names(page), "it sorts after m1199, past the cap"
    assert "1 row with a staged change is not shown; sort by State to see it." in page["root_text"]
    last = select_fid(node, tmp_path, "m1199", model=model)
    two = [{"check": '.ea-select[data-fid="%s"]' % slow}, {"check": '.ea-select[data-fid="%s"]' % last},
           {"click": 'button[data-fid="delete-selected"]'}, TO_TABLE]
    page = run_page(node, tmp_path, "app_management", model=model, steps=two, probe=[ROW_NAMES])
    assert page["errors"] == [], failures(page)
    assert "2 rows with staged changes are not shown; sort by State to see them." in page["root_text"]
    page = run_page(node, tmp_path, "app_management", model=model,
                    steps=stage + [{"click": 'button[data-sort="state"]'}], probe=[ROW_NAMES])
    assert names(page)[0] == "Slow requests"
    assert "not shown; sort by State" not in page["root_text"]


# Sorting the other way after selecting what was drawn puts selected rows past the cap (item 288). The
# names sort "Errors per hour", m0000.., "Slow requests", and a click on the Name header reverses them.
REVERSE = {"click": 'button[data-sort="name"]'}


def cut_bar(node, tmp_path, extra, *steps):
    page = run_page(node, tmp_path, "app_management", model=big_model(extra),
                    steps=[TO_TABLE, {"check": SHOWN_TICK}] + list(steps), probe=[BAR])
    assert page["errors"] == [], failures(page)
    return bar_text(page)


def test_the_bar_says_how_many_selected_objects_are_past_the_table_cap(node, tmp_path):
    # 1202 rows: the header tick takes "Errors per hour" and m0000-m0998. Reversed, the drawn
    # thousand starts at "Slow requests" and ends at m0201, so m0000-m0200 and the first are cut.
    text = cut_bar(node, tmp_path, 1200, REVERSE)
    assert "1000 objects selected (202 not shown in the table)" in text, text
    assert "hidden by the filters" not in text, text
    # Nothing selected is cut in the first order, or once back in it.
    assert "not shown" not in cut_bar(node, tmp_path, 1200)
    assert "not shown" not in cut_bar(node, tmp_path, 1200, REVERSE, REVERSE)


def test_the_bar_counts_one_selected_object_past_the_cap_and_none_at_the_cap(node, tmp_path):
    # 1001 rows: the header tick leaves "Slow requests" out, and reversed it is "Errors per hour" that is cut.
    text = cut_bar(node, tmp_path, 999, REVERSE)
    assert "1000 objects selected (1 not shown in the table)" in text, text
    # Exactly 1000 rows: every one is drawn, whichever way they are sorted.
    text = cut_bar(node, tmp_path, 998, REVERSE)
    assert "1000 objects selected" in text and "not shown" not in text, text


def test_the_boxes_view_has_no_cap_so_the_bar_has_no_note(node, tmp_path):
    text = cut_bar(node, tmp_path, 1200, REVERSE, {"click": 'button[data-fid="view:boxes"]'})
    assert "1000 objects selected" in text and "not shown" not in text, text


def test_an_object_a_filter_would_hide_is_listed_and_counted_past_the_cap_once(node, tmp_path):
    # The filter "m" leaves the 1200 macros, and "Errors per hour" stays listed because it is ticked. Reversed,
    # the drawn thousand ends at m0200, so m0000-m0199 and "Errors per hour" (sorted last) are cut.
    narrow = {"fill": ".ea-filter", "value": "m"}
    text = cut_bar(node, tmp_path, 1200, REVERSE, narrow)
    assert "1000 objects selected (201 not shown in the table)" in text, text
    assert "hidden" not in text, text
    # The app filter would hide every one of them: they are listed, and 1000 rows fit the table.
    text = cut_bar(node, tmp_path, 1200, REVERSE, {"fill": ".ea-app-filter", "value": "no_such_app_zz"})
    assert text.startswith("1000 objects selected") and "hidden" not in text and "not shown" not in text, text
    # Narrowed to what fits the table, nothing is past the cap; widened again, the note is back.
    fits = {"fill": ".ea-filter", "value": "m00"}
    text = cut_bar(node, tmp_path, 1200, REVERSE, fits)
    assert "not shown" not in text, text
    text = cut_bar(node, tmp_path, 1200, REVERSE, fits, {"fill": ".ea-filter", "value": ""})
    assert "(202 not shown in the table)" in text, text


# The bar is not a live region, so a screen reader hears what it says about selected objects that are out
# of sight (past the table's cap) only if the announcement after a filter or a sort repeats it (item 289), and
# the count line's note of objects listed only because they are selected is part of what a filter announces
# (#358). STATUS and the menus are defined further down the file.
def announced(node, tmp_path, *steps, model=None):
    """The whole status text and the grid's count sentence after the steps."""
    given = {} if model is None else {"model": model}
    page = run_page(node, tmp_path, "app_management", steps=list(steps), probe=[STATUS, ".ea-summary"], **given)
    assert page["errors"] == [], failures(page)
    summary = page["probes"][".ea-summary"][0]["text"]
    return status_text(page), summary.split(").")[0] + ")."


PICK_THREE = [TO_TABLE, {"check": SHOWN_TICK}]
def only_selected(n):
    return " %s listed only because %s selected." % (("1 object is", "it is") if n == 1 else
                                                      ("%d objects are" % n, "they are"))


@pytest.mark.parametrize("narrow", [
    [{"fill": ".ea-filter", "value": "Slow"}],
    [{"fill": ".ea-filter", "value": "Slow"}, {"click": 'button[data-fid="view:boxes"]'},
     {"fill": ".ea-filter", "value": "Slow r"}],
    [{"fill": ".ea-app-filter", "value": "myapp"}],
], ids=["name-in-table", "name-in-boxes", "app-name"])
def test_a_filter_announces_the_selected_objects_it_lists_though_they_do_not_match(node, tmp_path, narrow):
    text, count = announced(node, tmp_path, *(PICK_THREE + narrow))
    assert text == count + only_selected(2)


@pytest.mark.parametrize("menu,value,model", [
    ("select.ea-state-filter", "disabled", lambda: toggle_model(**{"Errors per hour": {"disabled": True}})),
    ("select.ea-owner-filter", "user:alice", lambda: owned_model()),
    ("select.ea-sharing-filter", "user", lambda: owned_model()),
], ids=["state", "owner", "sharing"])
def test_a_menu_filter_announces_the_selected_objects_it_lists_though_they_do_not_match(node, tmp_path, menu, value, model):
    text, count = announced(node, tmp_path, *(PICK_THREE + [pick(menu, value)]), model=model())
    assert text == count + only_selected(2)


def test_a_filter_that_matches_nothing_announces_every_selected_object_as_listed_only_for_being_selected(node, tmp_path):
    text, count = announced(node, tmp_path, *(PICK_THREE + [{"fill": ".ea-filter", "value": "no_such_object_zz"}]))
    assert count.startswith("Showing 2 apps and 3 objects"), count
    assert text == count + only_selected(3)


def test_a_filter_announces_the_count_alone_when_nothing_selected_is_out_of_sight(node, tmp_path):
    narrow = {"fill": ".ea-filter", "value": "Slow"}
    widen = {"fill": ".ea-filter", "value": ""}
    for steps in ([TO_TABLE, narrow], PICK_THREE + [narrow, widen],
                  PICK_THREE + [{"fill": ".ea-filter", "value": "s"}, {"fill": ".ea-filter", "value": ""}]):
        text, count = announced(node, tmp_path, *steps)
        assert text == count, steps
    # Cleared after some were hidden: the note does not linger into the next filter change.
    clear = {"click": 'button[data-fid="clear-selection"]'}
    text, count = announced(node, tmp_path, *(PICK_THREE + [narrow, clear, widen]))
    assert text == count


def test_a_filter_announces_the_selected_objects_past_the_table_cap(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, REVERSE, {"fill": ".ea-filter", "value": "m"}]
    text, count = announced(node, tmp_path, *steps, model=big_model(1200))
    assert text == count + only_selected(1) + " 1000 objects selected (201 not shown in the table)."


def test_a_sort_announces_the_selected_objects_it_pushes_out_of_the_table(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, REVERSE]
    text, _ = announced(node, tmp_path, *steps, model=big_model(1200))
    assert text == "Sorted by Name, descending. 1000 objects selected (202 not shown in the table)."
    # Sorted back, nothing is out of sight: the order alone, as before.
    text, _ = announced(node, tmp_path, *(steps + [REVERSE]), model=big_model(1200))
    assert text == "Sorted by Name, ascending."


def test_a_sort_does_not_repeat_what_a_filter_lists_only_for_being_selected(node, tmp_path):
    steps = PICK_THREE + [{"fill": ".ea-filter", "value": "Slow"}, REVERSE]
    text, _ = announced(node, tmp_path, *steps)
    assert text == "Sorted by Name, descending."
    text, _ = announced(node, tmp_path, TO_TABLE, REVERSE)
    assert text == "Sorted by Name, descending."


# #359: the Types menu and the two tick boxes redraw the whole page, and used to say nothing, so the status
# region kept the last filter's count (or nothing). Each now speaks the new count as the filters do.
TYPES_OPEN = {"click": 'button[data-fid="types-button"]'}
BUILTIN_BOX = 'input[data-fid="builtin"]'
HIDE_EMPTY_BOX = 'input[data-fid="hide-empty"]'
WIDE_CONTROLS = [
    ("type-box", [TYPES_OPEN, {"uncheck": 'input[data-fid="type:macro"]'}]),
    ("common-types", [TYPES_OPEN, {"click": 'button[data-fid="types-0"]'}]),
    ("all-types", [TYPES_OPEN, {"click": 'button[data-fid="types-1"]'}]),
    ("no-types", [TYPES_OPEN, {"click": 'button[data-fid="types-2"]'}]),
    ("built-in", [{"check": BUILTIN_BOX}]),
    ("hide-empty", [{"uncheck": HIDE_EMPTY_BOX}]),
]


@pytest.mark.parametrize("steps", [c[1] for c in WIDE_CONTROLS], ids=[c[0] for c in WIDE_CONTROLS])
def test_the_types_menu_and_the_two_tick_boxes_announce_the_new_count(node, tmp_path, steps):
    text, count = announced(node, tmp_path, *steps)
    assert count.startswith("Showing "), count
    assert text == count


@pytest.mark.parametrize("steps", [c[1] for c in WIDE_CONTROLS if c[0] in ("type-box", "hide-empty")],
                         ids=["type-box", "hide-empty"])
def test_those_controls_replace_the_count_a_name_filter_left_in_the_status_region(node, tmp_path, steps):
    narrow = {"fill": ".ea-filter", "value": "Slow"}
    before, old_count = announced(node, tmp_path, narrow)
    assert before == old_count, "premise: the filter announced its count"
    text, count = announced(node, tmp_path, narrow, *steps)
    assert text == count
    assert count != old_count, "premise: the control changed the list, so the old count would be wrong"


def test_the_built_in_box_replaces_the_count_a_name_filter_left_in_the_status_region(node, tmp_path):
    gateway = AppsGateway()
    gateway.objects["admin/macros"] = gateway.objects["admin/macros"] + [
        knowledge_object("macro", "launcher_macro", "launcher")]
    model = _ok(apps_core.handle_request("GET", None, None, gateway))
    narrow = {"fill": ".ea-filter", "value": "launcher_"}
    before, old_count = announced(node, tmp_path, narrow, model=model)
    assert before == old_count, "premise: the filter announced its count"
    text, count = announced(node, tmp_path, narrow, {"check": BUILTIN_BOX}, model=model)
    assert text == count
    assert count != old_count and "1 object" in count, (count, old_count)


def test_the_hide_empty_box_announces_the_count_even_when_it_does_not_change_it(node, tmp_path):
    # Every app of the fixture lists an object once the built-in one is hidden, so unticking changes nothing.
    # A change is still announced, as the filters do: the person cannot otherwise tell the box worked.
    _, before = announced(node, tmp_path)
    text, count = announced(node, tmp_path, {"uncheck": HIDE_EMPTY_BOX})
    assert count == before, "premise: unticking changed nothing the count says"
    assert text == count


def test_those_controls_announce_the_selected_objects_a_narrower_list_keeps_on_show(node, tmp_path):
    steps = PICK_THREE + [TYPES_OPEN, {"uncheck": 'input[data-fid="type:macro"]'}]
    text, count = announced(node, tmp_path, *steps)
    assert text == count + only_selected(1)
    # Show selected only disables these controls, so there is no second path to a stale line.


def test_those_controls_announce_the_selected_objects_past_the_table_cap(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, REVERSE, {"uncheck": HIDE_EMPTY_BOX}]
    text, count = announced(node, tmp_path, *steps, model=big_model(1200))
    assert text == count + " 1000 objects selected (202 not shown in the table)."


def test_those_controls_do_not_read_an_old_page_message_again(node, tmp_path):
    # Deleting stages a change and the page says so; the control after it speaks the count alone.
    steps = PICK_THREE + [{"click": 'button[data-fid="delete-selected"]'}, {"uncheck": HIDE_EMPTY_BOX}]
    text, count = announced(node, tmp_path, *steps)
    assert text == count, text


def test_a_staged_clone_past_the_cap_does_not_break_the_page_or_the_count(node, tmp_path):
    # A clone's row has no object behind it. This one sorts just after "Slow requests", so both are past the cap.
    model = big_model(1200)
    slow = select_fid(node, tmp_path, "Slow requests", model=model)
    steps = [{"check": '.ea-select[data-fid="%s"]' % slow},
             {"click": '.ea-object-name[data-fid="%s"]' % slow.replace("sel:", "open:", 1)},
             {"click": 'button[data-fid="panel-clone"]'}, TO_TABLE]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, details=PANEL_DETAILS,
                    probe=[BAR, "tr.ea-ghost"])
    assert page["errors"] == [], failures(page)
    assert "Showing the first 1000 of 1203 objects" in page["root_text"], "premise: the clone has a row"
    assert page["probes"]["tr.ea-ghost"] == [], "premise: that row is past the cap"
    assert "1 object selected (1 not shown in the table)" in bar_text(page), bar_text(page)


def test_the_note_follows_the_ticks_made_after_the_table_is_drawn(node, tmp_path):
    # A tick redraws the bar alone. Row 0 of the reversed table is "Slow requests", not yet selected;
    # the last drawn row, m0201, is.
    text = cut_bar(node, tmp_path, 1200, REVERSE, tick_step(0))
    assert "1001 objects selected (202 not shown in the table)" in text, text
    text = cut_bar(node, tmp_path, 1200, REVERSE, tick_step(999))
    assert "999 objects selected (202 not shown in the table)" in text, text


def test_the_table_scrolls_in_its_own_box_under_the_cap_message(node, tmp_path):
    # The header row stays in view only while the rows scroll inside a box (the stylesheet makes
    # its thead sticky); the cap message stays above that box, seen without scrolling.
    page = run_page(node, tmp_path, "app_management", model=big_model(1200), steps=[TO_TABLE],
                    probe=[".ea-table-scroll table.ea-objtable", ".ea-table-wrap .ea-message", ".ea-table-scroll .ea-message"])
    assert page["errors"] == [], failures(page)
    probes = page["probes"]
    assert len(probes[".ea-table-scroll table.ea-objtable"]) == 1
    assert [p["text"][:26] for p in probes[".ea-table-wrap .ea-message"]] == ["Showing the first 1000 of "]
    assert probes[".ea-table-scroll .ea-message"] == []


# ---------------------------------------------------- review the staged changes before saving (item 175)

SAVE_ONLY = [{"click": ".ea-save"}]
TICK_POWER_WEB = {"check": '.ea-cell input[data-role="power"][data-field="srchIndexesAllowed"][data-item="web"]'}
TICK_USER_WEB = {"check": '.ea-cell input[data-role="user"][data-field="srchIndexesAllowed"][data-item="web"]'}


def probe(page, selector):
    return page["probes"][selector]


def lines(page):
    """Each review line as {attrs, text} (the where/item/change texts are read by their own probes)."""
    return probe(page, ".ea-review-line")


def test_save_opens_the_review_and_sends_nothing(node, tmp_path):
    for view, step in (("role_management", TICK_POWER_WEB),
                       ("user_management", {"check": '.ea-cell input[data-user="alice"][data-item="admin"]'})):
        page = run_page(node, tmp_path, view, steps=[step] + SAVE_ONLY, probe=[".ea-review", ".ea-review-title"])
        assert page["errors"] == [], failures(page)
        assert posted(page) == [], view
        assert len(probe(page, ".ea-review")) == 1, view
        dialog = probe(page, ".ea-review")[0]["attrs"]
        assert dialog["role"] == "dialog" and dialog["aria-modal"] == "true"
        assert page["active"]["classes"] == ["ea-review-title"], page["active"]


def test_the_review_lists_each_change_grouped_by_role_in_tab_order(node, tmp_path):
    steps = [
        {"click": ".ea-tab", "nth": 1},
        {"check": '.ea-cell input[data-role="power"][data-field="capabilities"][data-item="search"]'},
        {"click": ".ea-tab", "nth": 0},
        TICK_POWER_WEB,
        TICK_USER_WEB,
        {"click": ".ea-new-role-open"},
        {"fill": ".ea-new-role-name", "value": "alpha"},
        {"click": ".ea-new-role-stage"},
    ] + SAVE_ONLY
    page = run_page(node, tmp_path, "role_management", steps=steps,
                    probe=[".ea-review-group", ".ea-review-line", ".ea-review-where", ".ea-review-item",
                           ".ea-review-change", ".ea-review-summary", ".ea-review-apply"])
    assert page["errors"] == [], failures(page)
    assert [g["attrs"]["data-owner"] for g in probe(page, ".ea-review-group")] == ["alpha", "power", "user"]
    # power's lines follow the tab order (Indexes before Capabilities), whatever order they were staged in.
    assert [(l["attrs"]["data-owner"], l["attrs"]["data-kind"]) for l in lines(page)] == [
        ("alpha", "new"), ("power", "tick"), ("power", "tick"), ("user", "tick")]
    # The capabilities tab's attribute label equals the tab's, so it is not said twice.
    assert [w["text"] for w in probe(page, ".ea-review-where")] == [
        "Indexes / Included", "Capabilities", "Indexes / Included"]
    assert [i["text"] for i in probe(page, ".ea-review-item")] == ["web", "search", "web"]
    changes = [c["text"] for c in probe(page, ".ea-review-change")]
    assert changes[0].startswith("Create role")
    assert changes[1:] == ["unticked \u2192 ticked"] * 3
    assert probe(page, ".ea-review-summary")[0]["text"] == "Create 1 new role(s) and apply 3 change(s) to 2 role(s)?"
    assert probe(page, ".ea-review-apply")[0]["text"] == "Apply 4 change(s)"


def test_a_lines_x_discards_it_and_apply_sends_the_rest(node, tmp_path):
    steps = [TICK_POWER_WEB, TICK_USER_WEB] + SAVE_ONLY + [
        {"click": '.ea-review-line[data-owner="power"] .ea-review-discard'}]
    page = run_page(node, tmp_path, "role_management", steps=steps,
                    probe=[".ea-review-line", ".ea-review-apply", ".ea-save"])
    assert page["errors"] == [], failures(page)
    assert [l["attrs"]["data-owner"] for l in lines(page)] == ["user"]
    assert probe(page, ".ea-review-apply")[0]["text"] == "Apply 1 change(s)"
    assert probe(page, ".ea-save")[0]["text"] == "Save 1 change(s)"   # the page behind dropped at once
    assert posted(page) == []
    page = run_page(node, tmp_path, "role_management", steps=steps + [{"click": ".ea-review-apply"}])
    assert page["errors"] == [], failures(page)
    assert [(c["role"], c["item"]) for c in posted(page)[0]["changes"]] == [("user", "web")]


def test_discarding_the_last_line_closes_the_review_and_sends_nothing(node, tmp_path):
    for view, step, filt in (("role_management", TICK_POWER_WEB, "ea-role-filter"),
                             ("user_management", {"check": '.ea-cell input[data-user="alice"][data-item="admin"]'},
                              "ea-filter")):
        page = run_page(node, tmp_path, view, steps=[step] + SAVE_ONLY + [{"click": ".ea-review-discard"}],
                        probe=[".ea-review", ".ea-save"])
        assert page["errors"] == [], failures(page)
        assert probe(page, ".ea-review") == [], view
        assert posted(page) == []
        assert "Nothing left to save: every change was discarded." in page["root_text"]
        assert filt in page["active"]["classes"], page["active"]


def test_keep_editing_and_escape_keep_everything_staged(node, tmp_path):
    for close in ([{"click": ".ea-review-keep"}], [{"key": "Escape"}]):
        page = run_page(node, tmp_path, "role_management", steps=[TICK_POWER_WEB] + SAVE_ONLY + close,
                        probe=[".ea-review", ".ea-save"])
        assert page["errors"] == [], failures(page)
        assert probe(page, ".ea-review") == []
        assert probe(page, ".ea-save")[0]["text"] == "Save 1 change(s)"
        assert posted(page) == []
        assert "ea-save" in page["active"]["classes"], page["active"]


def test_a_change_hidden_by_a_filter_is_tagged(node, tmp_path):
    steps = [TICK_POWER_WEB, {"fill": ".ea-role-filter", "value": "user"}, TICK_USER_WEB] + SAVE_ONLY
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-review-line", ".ea-review-hidden"])
    assert page["errors"] == [], failures(page)
    tagged = [l["attrs"]["data-owner"] for l in lines(page) if "hidden by filter" in l["text"]]
    assert tagged == ["power"], lines(page)
    assert len(probe(page, ".ea-review-hidden")) == 1


class LongerNameGateway(RolesGateway):
    def list_roles(self):
        return RolesGateway.list_roles(self) + [
            {"name": "power_user", "content": {"srchIndexesAllowed": ["main"], "capabilities": ["search"]}}]


def roles_with_a_longer_name():
    """The roles model plus power_user, so a substring and an exact match give different answers."""
    return _ok(core.handle_request("GET", None, LongerNameGateway()))


def drawn_roles(page):
    return [p["text"] for p in page["probes"]["th.ea-role .ea-role-name"]]


@pytest.mark.parametrize("tab", [0, 3])
def test_a_quoted_role_filter_shows_only_the_role_with_that_name(node, tmp_path, tab):
    # Item 206: the text in double quotes was a substring with quotes in it, so it matched no role.
    steps = [{"click": 'button[role="tab"]', "nth": tab}, {"fill": ".ea-role-filter", "value": '"POWER"'}]
    page = run_page(node, tmp_path, "role_management", model=roles_with_a_longer_name(), steps=steps,
                    probe=["th.ea-role .ea-role-name", ".ea-empty"])
    assert page["errors"] == [], failures(page)
    assert drawn_roles(page) == ["power"], drawn_roles(page)
    assert page["probes"][".ea-empty"] == []


def test_a_quoted_role_filter_for_no_role_says_no_role_is_called_that(node, tmp_path):
    for tab in (0, 3):
        steps = [{"click": 'button[role="tab"]', "nth": tab}, {"fill": ".ea-role-filter", "value": '"nosuch"'}]
        page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-empty"])
        assert page["errors"] == [], failures(page)
        assert page["probes"][".ea-empty"][0]["text"] == 'No role is called "nosuch".'
    steps = [{"fill": ".ea-role-filter", "value": '"nosuch"'}, {"fill": ".ea-filter", "value": "zzz"}]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-empty"])
    assert page["probes"][".ea-empty"][0]["text"] == 'No role is called "nosuch" and no columns match "zzz".'


def test_an_unquoted_role_filter_is_still_a_substring(node, tmp_path):
    steps = [{"fill": ".ea-role-filter", "value": "POWER"}]
    page = run_page(node, tmp_path, "role_management", model=roles_with_a_longer_name(), steps=steps,
                    probe=["th.ea-role .ea-role-name"])
    assert drawn_roles(page) == ["power", "power_user"], drawn_roles(page)
    steps = [{"fill": ".ea-role-filter", "value": "nosuch"}]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-empty"])
    assert page["probes"][".ea-empty"][0]["text"] == 'No roles match "nosuch".'


def test_role_management_review_tags_only_the_other_roles_changes_hidden_by_a_quoted_filter(node, tmp_path):
    tick = '.ea-cell input[data-role="%s"][data-field="srchIndexesAllowed"][data-item="web"]'
    steps = [{"check": tick % "power"}, {"check": tick % "power_user"},
             {"fill": ".ea-role-filter", "value": '"power"'}] + SAVE_ONLY
    page = run_page(node, tmp_path, "role_management", model=roles_with_a_longer_name(), steps=steps,
                    probe=[".ea-review-line"])
    assert page["errors"] == [], failures(page)
    hidden = dict((l["attrs"]["data-owner"], "hidden by filter" in l["text"]) for l in lines(page))
    assert hidden == {"power": False, "power_user": True}, lines(page)


def test_the_csv_follows_a_quoted_role_filter_and_says_so(node, tmp_path):
    steps = [{"fill": ".ea-role-filter", "value": '"power"'}, {"click": "button.ea-export"}]
    page = run_page(node, tmp_path, "role_management", model=roles_with_a_longer_name(), steps=steps)
    assert page["errors"] == [], failures(page)
    assert [row[0] for row in csv_rows(page["downloads"][0])[1:]] == ["power"]
    assert 'Only the role "power" was exported.' in page["root_text"]
    steps[0]["value"] = "power"
    page = run_page(node, tmp_path, "role_management", model=roles_with_a_longer_name(), steps=steps)
    assert 'Only the roles matching "power" were exported.' in page["root_text"]


def test_a_staged_role_the_quoted_filter_hides_says_so_in_plain_words(node, tmp_path):
    # The panel stays open while the filter changes, so the filter is set between opening and staging.
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"fill": ".ea-role-filter", "value": '"power"'},
             {"click": ".ea-new-role-stage"}]
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert page["errors"] == [], failures(page)
    assert 'The role filter "power" hides it. Clear the filter to see it.' in page["root_text"]
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"fill": ".ea-role-filter", "value": "power"},
             {"click": ".ea-new-role-stage"}]
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert "hides it" not in page["root_text"]   # power_copy contains power


def test_a_staged_deletion_the_quoted_filter_hides_says_so(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[
        open_delete("analyst"), {"fill": ".ea-role-filter", "value": '"lead"'}, STAGE_DELETE])
    assert page["errors"] == [], failures(page)
    assert 'The role filter "lead" hides it. Clear the filter to see it.' in page["root_text"]


def test_a_filter_typed_just_before_save_is_applied_before_the_review_is_drawn(node, tmp_path):
    """A filter applies after a pause in typing. Save pressed inside that pause applies it first, so the
    grid behind the review and the review's "hidden by filter" tags agree (they disagreed before)."""
    for view, tick, filt, text, hidden in (
            ("role_management", TICK_POWER_WEB, ".ea-role-filter", "user", "power"),
            ("user_management", {"check": '.ea-cell input[data-user="alice"][data-item="admin"]'},
             ".ea-filter", "bob", "alice")):
        steps = [tick, {"fill": filt, "value": text, "drain": False}] + SAVE_ONLY
        page = run_page(node, tmp_path, view, steps=steps, probe=[".ea-review-line"])
        assert page["errors"] == [], failures(page)
        tagged = [l["attrs"]["data-owner"] for l in lines(page) if "hidden by filter" in l["text"]]
        assert tagged == [hidden], (view, lines(page))


def test_the_review_shows_unlock_and_settings_lines(node, tmp_path):
    steps = [{"click": ".ea-tab", "nth": 1},
             {"fill": 'input.ea-setting-input[data-user="bob"][data-field="realname"]', "value": "Bob B",
              "change": True},
             {"check": 'input.ea-action[data-user="bob"][data-action="unlock"]'},
             {"check": 'input.ea-action[data-user="alice"][data-action="force_password_change"]'}] + SAVE_ONLY
    page = run_page(node, tmp_path, "user_management", steps=steps,
                    probe=[".ea-review-line", ".ea-review-change", ".ea-review-where", ".ea-review-summary"])
    assert page["errors"] == [], failures(page)
    assert [(l["attrs"]["data-owner"], l["attrs"]["data-kind"]) for l in lines(page)] == [
        ("alice", "action"), ("bob", "setting"), ("bob", "action")]
    assert [w["text"] for w in probe(page, ".ea-review-where")] == [
        "Settings / Require a new password", "Settings / Full name", "Settings / Unlock"]
    # The two actions carry no old and new value; only the setting does (bob's full name is empty).
    assert [c["text"] for c in probe(page, ".ea-review-change")] == ["(empty) \u2192 Bob B"]
    assert probe(page, ".ea-review-summary")[0]["text"] == "Apply 3 change(s) to 2 user(s)?"


def test_an_empty_default_app_reads_as_the_role_default(node, tmp_path):
    steps = [{"click": ".ea-tab", "nth": 1},
             {"fill": 'select.ea-setting-input[data-user="bob"][data-field="defaultApp"]', "value": "",
              "change": True}] + SAVE_ONLY
    page = run_page(node, tmp_path, "user_management", steps=steps, probe=[".ea-review-change"])
    assert page["errors"] == [], failures(page)
    assert [c["text"] for c in probe(page, ".ea-review-change")] == ["search \u2192 (role default)"]


def test_a_long_value_is_cut_with_the_full_value_on_hover_and_focus(node, tmp_path):
    long_value = "x" * 4096
    steps = [{"click": ".ea-tab", "nth": 4},
             {"fill": 'input.ea-setting-input[data-role="admin"][data-field="srchFilter"]', "value": long_value,
              "change": True}] + SAVE_ONLY
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-review-value", ".ea-review-line"])
    assert page["errors"] == [], failures(page)
    values = probe(page, ".ea-review-value")
    assert len(values) == 2, values            # the old value (empty) and the new one
    new = values[1]
    assert "ea-review-cut" in new["attrs"]["class"].split()
    assert new["attrs"]["tabindex"] == "0" and new["attrs"]["title"] == long_value
    assert new["text"] == "x" * 60 + "\u2026"
    # Short values are not cut and need no stop in the tab order.
    assert "ea-review-cut" not in values[0]["attrs"]["class"].split()
    assert "tabindex" not in values[0]["attrs"]


def test_markup_in_a_name_and_a_value_is_listed_as_text(node, tmp_path):
    markup = "<b>x</b><img src=x onerror=alert(1)>"
    steps = [{"click": ".ea-tab", "nth": 4},
             {"fill": 'input.ea-setting-input[data-role="admin"][data-field="srchFilter"]', "value": markup,
              "change": True}] + SAVE_ONLY
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-review b", ".ea-review img"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".ea-review b") == [] and probe(page, ".ea-review img") == []
    assert markup in page["root_text"]


def test_a_users_last_role_cannot_be_discarded_from_the_review(node, tmp_path):
    """alice holds only user. Tick admin, untick user, Save: the x on the admin line would leave her with
    no role, which the grid never allows (its last ticked box is disabled) and splunkd refuses. So that x
    is disabled and says why, a click on it changes nothing, and the untick's own x still works."""
    swap = [{"check": '.ea-cell input[data-user="alice"][data-item="admin"]'},
            {"uncheck": '.ea-cell input[data-user="alice"][data-item="user"]'}] + SAVE_ONLY
    admin_x = '.ea-review-line[data-item="admin"] .ea-review-discard'
    page = run_page(node, tmp_path, "user_management", steps=swap + [{"click": admin_x}],
                    probe=[".ea-review-line", ".ea-review-line-note", ".ea-review-apply"])
    assert page["errors"] == [], failures(page)
    assert [l["attrs"]["data-item"] for l in lines(page)] == ["admin", "user"]   # nothing was discarded
    assert probe(page, ".ea-review-apply")[0]["text"] == "Apply 2 change(s)"
    xs = [b for b in page["buttons"] if b["text"] == "\u00d7" and b["title"] and "role" in b["title"]]
    assert xs == [{"text": "\u00d7", "title": "A user must keep at least one role.", "disabled": True}], \
        page["buttons"]
    assert [n["text"] for n in probe(page, ".ea-review-line-note")] == [
        'Kept: "alice" would have no role left. Discard the change to "user" first.']
    page = run_page(node, tmp_path, "user_management", steps=swap + [
        {"click": '.ea-review-line[data-item="user"] .ea-review-discard'}],
        probe=[".ea-review-line", ".ea-review-line-note"])
    assert page["errors"] == [], failures(page)
    assert [l["attrs"]["data-item"] for l in lines(page)] == ["admin"]
    assert probe(page, ".ea-review-line-note") == []   # alice keeps user now, so admin may go
    assert not any(b["disabled"] for b in page["buttons"] if b["text"] == "\u00d7")


def test_a_locked_x_names_every_untick_to_discard_first(node, tmp_path):
    """bob holds power and user. Tick admin and untick both: admin's x is locked and names both unticks;
    the two unticks stay discardable (either gives bob a second role back)."""
    steps = [{"check": '.ea-cell input[data-user="bob"][data-item="admin"]'},
             {"uncheck": '.ea-cell input[data-user="bob"][data-item="power"]'},
             {"uncheck": '.ea-cell input[data-user="bob"][data-item="user"]'}] + SAVE_ONLY
    page = run_page(node, tmp_path, "user_management", steps=steps, probe=[".ea-review-line-note"])
    assert page["errors"] == [], failures(page)
    assert [n["text"] for n in probe(page, ".ea-review-line-note")] == [
        'Kept: "bob" would have no role left. Discard the change to one of "power", "user" first.']
    assert [b["disabled"] for b in page["buttons"] if b["text"] == "\u00d7"] == [True, False, False]


def test_a_discard_moves_focus_past_a_locked_x(node, tmp_path):
    """A disabled x cannot take focus: after a discard, focus goes to the next x that can be used."""
    steps = [{"check": '.ea-cell input[data-user="alice"][data-item="admin"]'},
             {"check": '.ea-cell input[data-user="bob"][data-item="admin"]'},
             {"uncheck": '.ea-cell input[data-user="bob"][data-item="power"]'},
             {"uncheck": '.ea-cell input[data-user="bob"][data-item="user"]'}] + SAVE_ONLY + [
        {"click": '.ea-review-line[data-owner="alice"] .ea-review-discard'}]
    page = run_page(node, tmp_path, "user_management", steps=steps)
    assert page["errors"] == [], failures(page)
    assert page["active"]["attrs"]["aria-label"].startswith("Discard: bob: Roles, power"), page["active"]


def test_a_discard_moves_focus_to_the_next_x(node, tmp_path):
    steps = [TICK_POWER_WEB, TICK_USER_WEB] + SAVE_ONLY + [
        {"click": '.ea-review-line[data-owner="power"] .ea-review-discard'}]
    page = run_page(node, tmp_path, "role_management", steps=steps)
    assert page["errors"] == [], failures(page)
    assert "ea-review-discard" in page["active"]["classes"], page["active"]
    assert page["active"]["attrs"]["aria-label"].startswith("Discard: user: "), page["active"]


def test_tab_stays_inside_the_review(node, tmp_path):
    page = run_page(node, tmp_path, "role_management", steps=[TICK_POWER_WEB] + SAVE_ONLY + [
        {"key": "Tab", "shift": True}])
    assert page["errors"] == [], failures(page)
    assert "ea-review-apply" in page["active"]["classes"], page["active"]
    page = run_page(node, tmp_path, "role_management", steps=[TICK_POWER_WEB] + SAVE_ONLY + [
        {"key": "Tab", "shift": True}, {"key": "Tab"}])
    assert "ea-review-discard" in page["active"]["classes"], page["active"]


def test_editing_a_role_you_hold_is_warned_about_in_the_review(node, tmp_path):
    steps = [{"click": ".ea-tab", "nth": 1},
             {"check": '.ea-cell input[data-role="admin"][data-field="capabilities"][data-item="search"]'}]
    page = run_page(node, tmp_path, "role_management", steps=steps + SAVE_ONLY, probe=[".ea-review-note"])
    assert page["errors"] == [], failures(page)
    notes = probe(page, ".ea-review-note")
    # The warning comes first, as an alert; the note of who the save reaches (item 205) follows it.
    assert len(notes) == 2 and 'you hold yourself ("admin")' in notes[0]["text"], notes
    assert notes[0]["attrs"]["role"] == "alert"
    assert notes[1]["text"].startswith("Takes effect immediately") and "role" not in notes[1]["attrs"]


# ------------------------------------------- the legend: sample cells and "How this page works" (item 176)

KEY_LABELS = ".ea-legend .ea-key .ea-key-label"
KEY_SAMPLES = ".ea-legend .ea-key .ea-key-sample"
HELP = ".ea-legend details.ea-help"
HELP_SUMMARY = ".ea-legend details.ea-help summary"
LEGEND_NOTE = ".ea-legend .ea-legend-note"
LEGEND_PROBES = [KEY_LABELS, KEY_SAMPLES, HELP, HELP_SUMMARY, LEGEND_NOTE, ".ea-legend .ea-key"]

MATRIX_KEY = ["Ticked: on the role", "Shaded: inherited", "Outlined: unsaved", "Amber: added here"]


def legend_page(node, tmp_path, view, model=None, steps=(), probe=()):
    overrides = {"model": model} if model is not None else {}
    page = run_page(node, tmp_path, view, steps=list(steps), probe=LEGEND_PROBES + list(probe), **overrides)
    assert page["errors"] == [], failures(page)
    return page


def tab_index(model, tab_id):
    return [tab["id"] for tab in model["tabs"]].index(tab_id)


def test_role_matrix_key_shows_four_sample_cells_and_a_closed_help(node, tmp_path):
    page = legend_page(node, tmp_path, "role_management")
    assert names(page, KEY_LABELS) == MATRIX_KEY
    assert attr_of(page, ".ea-legend .ea-key", "aria-label") == ["Key"]
    # Every sample is decoration: hidden from screen readers, inert, and never a grid cell.
    samples = page["probes"][KEY_SAMPLES]
    assert len(samples) == 4
    for sample in samples:
        assert sample["attrs"].get("aria-hidden") == "true", sample
        assert "inert" in sample["attrs"], sample
        assert "ea-cell" not in sample["attrs"].get("class", "").split(), sample
        assert not [name for name in sample["attrs"] if name.startswith("data-")], sample
    # The samples carry the grid's own state classes, so they look like the cells.
    classes = [sample["attrs"].get("class", "") for sample in samples]
    assert "ea-effective" in classes[1] and "ea-changed" in classes[2] and "ea-added" in classes[3], classes
    assert len(page["probes"][HELP]) == 1
    assert "open" not in page["probes"][HELP][0]["attrs"]
    assert names(page, HELP_SUMMARY) == ["How this page works"]


def test_role_key_without_edit_rights_shows_only_ticked_and_shaded(node, tmp_path):
    model = roles_model()
    model["can_edit"] = False
    page = legend_page(node, tmp_path, "role_management", model=model)
    assert names(page, KEY_LABELS) == MATRIX_KEY[:2]


def test_role_settings_tab_key_and_value_note_stay_visible(node, tmp_path):
    model = roles_model()
    resources = tab_index(model, "resources")
    page = legend_page(node, tmp_path, "role_management", model=model,
                       steps=[{"click": ".ea-tab", "nth": resources}])
    assert names(page, KEY_LABELS) == ["Imported: from imported roles", "Outlined: unsaved"]
    # The tab's value note is read without opening anything: it is not inside the disclosure.
    assert names(page, LEGEND_NOTE) == ["A search job limit of 0 means no limit. A time limit of -1 is unset."]
    assert "A search job limit of 0" not in names(page, HELP)[0]


def test_the_help_stays_open_when_the_page_redraws_and_starts_closed(node, tmp_path):
    model = roles_model()
    other = tab_index(model, "capabilities")
    page = legend_page(node, tmp_path, "role_management", model=model,
                       steps=[{"toggle": HELP}, {"click": ".ea-tab", "nth": other}])
    assert "open" in page["probes"][HELP][0]["attrs"], "a redraw closed the open help"
    page = legend_page(node, tmp_path, "role_management", model=model,
                       steps=[{"toggle": HELP}, {"toggle": HELP}, {"click": ".ea-tab", "nth": other}])
    assert "open" not in page["probes"][HELP][0]["attrs"]


def test_users_roles_key_shows_read_only_only_when_a_user_is_read_only(node, tmp_path):
    page = legend_page(node, tmp_path, "user_management")
    assert names(page, KEY_LABELS) == ["Ticked: held directly", "Shaded: inherited", "Outlined: unsaved"]
    model = users_model()
    model["users"][0]["editable"] = False
    model["users"][0]["reason"] = "Signs in with SAML."
    page = legend_page(node, tmp_path, "user_management", model=model)
    assert names(page, KEY_LABELS)[-1] == "Read-only: managed elsewhere"
    assert len(names(page, KEY_LABELS)) == 4
    assert names(page, HELP_SUMMARY) == ["How this page works"]
    assert "open" not in page["probes"][HELP][0]["attrs"]


def test_users_key_has_no_unsaved_sample_when_no_listed_user_can_be_edited(node, tmp_path):
    # Edit rights, but every listed user is read-only: no change can be staged, so no sample says one can.
    model = users_model()
    assert model["can_edit"] and model["users"]
    for user in model["users"]:
        user["editable"] = False
        user["reason"] = "Signs in with SAML."
    page = legend_page(node, tmp_path, "user_management", model=model)
    assert names(page, KEY_LABELS) == ["Ticked: held directly", "Shaded: inherited", "Read-only: managed elsewhere"]
    page = legend_page(node, tmp_path, "user_management", model=model, steps=[{"click": ".ea-tab", "nth": 1}])
    assert names(page, KEY_LABELS) == ["Read-only: managed elsewhere"]


def test_users_settings_tab_key_and_help_open_state(node, tmp_path):
    model = users_model()
    page = legend_page(node, tmp_path, "user_management", model=model,
                       steps=[{"toggle": HELP}, {"click": ".ea-tab", "nth": 1}])
    assert names(page, KEY_LABELS) == ["Outlined: unsaved"]
    assert "open" in page["probes"][HELP][0]["attrs"]


def test_apps_legend_keeps_types_and_adds_lock_and_staged_samples(node, tmp_path):
    page = legend_page(node, tmp_path, "app_management", probe=[".ea-legend-types li"])
    assert len(page["probes"][".ea-legend-types li"]) == len(apps_model()["types"])
    assert names(page, KEY_LABELS) == ["Locked: ships in default", "Staged: not applied yet"]
    assert "open" not in page["probes"][HELP][0]["attrs"]
    assert names(page, HELP_SUMMARY) == ["How this page works"]
    # The old sentence started mid-thought ("[lock] ships in...") and is not drawn outside the help.
    assert "An object with the lock ships in the app's default folder" in names(page, HELP)[0]


def test_apps_help_stays_open_across_a_redraw(node, tmp_path):
    page = legend_page(node, tmp_path, "app_management",
                       steps=[{"toggle": HELP}, {"check": ".ea-object .ea-select"}])
    assert "open" in page["probes"][HELP][0]["attrs"], "ticking an object closed the open help"


FORMER_SENTENCES = {
    "role_management": ["Click an outlined cell again to undo that change.",
                        "A row marked \"new\" is a role staged with New role or Clone"],
    "user_management": ["Click a user's name to see what they can search and do",
                        "but a user always keeps at least one role."],
    "app_management": ["Local changes to such an object can be removed only by editing its app's local file.",
                       "Staged changes are outlined and labelled until you apply them."],
}


@pytest.mark.parametrize("view", sorted(FORMER_SENTENCES))
def test_help_keeps_every_former_sentence(node, tmp_path, view):
    # textContent includes a closed <details>: nothing the old paragraph said was dropped.
    page = run_page(node, tmp_path, view)
    for sentence in FORMER_SENTENCES[view]:
        assert sentence in page["root_text"], sentence


# ------------------------------- the column under the pointer or focus (item 177)

GRID_COLS = "table.ea-table colgroup col"
GRID_HEADS = "table.ea-table thead th"
GRID_CELLS = "table.ea-table tbody td"
GRID_NAMES = ".ea-table thead th .ea-column-name"
CROSSHAIR = [GRID_COLS, GRID_HEADS, GRID_CELLS]
MARK = "ea-col-hover"


def marked(page, selector):
    """Positions of the elements a selector matched that carry the highlight class."""
    return [i for i, e in enumerate(page["probes"][selector])
            if MARK in e["attrs"].get("class", "").split()]


def column_page(node, tmp_path, view, steps, model=None):
    kwargs = {"model": model} if model is not None else {}
    page = run_page(node, tmp_path, view, steps=steps, probe=CROSSHAIR + [GRID_NAMES], **kwargs)
    assert page["errors"] == [], failures(page)
    # The premise: a grid was drawn, so "nothing marked" cannot mean "no grid".
    assert page["probes"][GRID_HEADS] and page["probes"][GRID_CELLS]
    return page


def widths(page):
    """The grid's columns (not counting the row header), from the header row."""
    return len(page["probes"][GRID_HEADS]) - 1


# role_management: the first grid cell of the first row is `.ea-cell`; a row header is `.ea-role`.
GRID = {
    "role_management": {"box": ".ea-cell input[data-item]", "name": ".ea-column-name",
                        "rowhead": "th.ea-role", "filter": ".ea-role-filter"},
    "user_management": {"box": ".ea-cell input[data-item]", "name": ".ea-column-name",
                        "rowhead": "th.ea-role", "filter": None},
}
MATRIX_VIEWS = sorted(GRID)
# The index of the first settings tab among each page's tabs (the matrix tabs come first).
SETTINGS_TAB = {"role_management": 3, "user_management": 1}


def box(column):
    """Selector and index of the first row's box in a column (document order: row 0 first)."""
    return {"selector": ".ea-cell input[data-item]", "nth": column}


def hover(column):
    return {"hover": box(column)["selector"], "nth": column}


def focus(column):
    return {"focus": box(column)["selector"], "nth": column}


def test_the_harness_hover_step_reaches_a_delegated_mouseover_handler(node, tmp_path):
    script = tmp_path / "listens.js"
    script.write_text(
        "require(['jquery'], function ($) { $('body').on('mouseover', 'td', function (e) {"
        " $(this).attr('data-seen', e.type); });"
        " $('body').on('mouseout', 'td', function (e) { $(this).attr('data-left', 'yes'); }); });",
        encoding="utf-8")
    page = run_page(node, tmp_path, "role_management", scripts=[str(script), *read_view("role_management")[0]],
                    steps=[{"hover": ".ea-table td", "nth": 0}, {"hover": ".ea-table td", "nth": 1}],
                    probe=[".ea-table td[data-seen]", ".ea-table td[data-left]"])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-table td[data-seen]"]) == 2
    assert len(page["probes"][".ea-table td[data-left]"]) == 1   # moving off the first one


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_pointing_at_a_box_highlights_its_column_and_header(node, tmp_path, view):
    page = column_page(node, tmp_path, view, [hover(1)])
    n = widths(page)
    assert n >= 2
    # One col per column plus one for the row headers, so a col index is a cell index.
    assert len(page["probes"][GRID_COLS]) == n + 1
    assert marked(page, GRID_COLS) == [2]
    assert marked(page, GRID_HEADS) == [2]
    # Only state cells (shaded or amber) carry the class themselves: a plain cell shows its col.
    cells = page["probes"][GRID_CELLS]
    for i in marked(page, GRID_CELLS):
        assert i % n == 1, "a cell outside the column was marked"   # th.ea-role is not a td
        classes = cells[i]["attrs"]["class"].split()
        assert "ea-effective" in classes or "ea-added" in classes


def test_a_shaded_cell_in_the_column_is_marked_too(node, tmp_path):
    # On Inheritance, admin gets `user` through power: that cell is shaded.
    steps = [{"click": ".ea-tab", "nth": 2}, {"hover": '.ea-cell input[data-role="power"][data-item="user"]'}]
    page = column_page(node, tmp_path, "role_management", steps)
    n = widths(page)
    cells = page["probes"][GRID_CELLS]
    column = marked(page, GRID_COLS)
    assert len(column) == 1
    shaded = [i for i, c in enumerate(cells)
              if "ea-effective" in c["attrs"]["class"].split() and i % n == column[0] - 1]
    assert shaded, "premise: the column holds a shaded cell"
    assert marked(page, GRID_CELLS) == shaded


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_highlight_follows_the_pointer_and_goes_when_it_leaves(node, tmp_path, view):
    page = column_page(node, tmp_path, view, [hover(0), hover(1)])
    assert marked(page, GRID_COLS) == [2] and marked(page, GRID_HEADS) == [2]
    # A row header, the corner: no column is under the pointer.
    page = column_page(node, tmp_path, view, [hover(1), {"hover": GRID[view]["rowhead"]}])
    assert marked(page, GRID_COLS) == [] and marked(page, GRID_HEADS) == []
    page = column_page(node, tmp_path, view, [hover(1), {"hover": "th.ea-corner"}])
    assert marked(page, GRID_COLS) == []
    page = column_page(node, tmp_path, view, [hover(1), {"leave": True}])
    assert marked(page, GRID_COLS) == [] and marked(page, GRID_HEADS) == []
    assert [i for i in marked(page, GRID_CELLS)] == []
    # And it comes back on the next hover.
    page = column_page(node, tmp_path, view, [hover(1), {"leave": True}, hover(0)])
    assert marked(page, GRID_COLS) == [1]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_name_over_another_column_highlights_its_own_column(node, tmp_path, view):
    # The angled name is drawn over later columns, but belongs to (and lights) its own column.
    page = column_page(node, tmp_path, view, [{"hover": GRID_NAMES, "nth": 1}])
    assert marked(page, GRID_COLS) == [2]
    assert marked(page, GRID_HEADS) == [2]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_keyboard_focus_highlights_the_column(node, tmp_path, view):
    page = column_page(node, tmp_path, view, [focus(0)])
    assert marked(page, GRID_COLS) == [1] and marked(page, GRID_HEADS) == [1]
    page = column_page(node, tmp_path, view, [focus(0), {"blur": True}])
    assert marked(page, GRID_COLS) == [] and marked(page, GRID_HEADS) == []
    # The header's own box counts as being in its column.
    page = column_page(node, tmp_path, view, [{"focus": ".ea-select-column", "nth": 1}])
    assert marked(page, GRID_COLS) == [2]
    # Focus moving from one box to the next moves the column.
    page = column_page(node, tmp_path, view, [focus(0), focus(1)])
    assert marked(page, GRID_COLS) == [2]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_pointer_wins_over_focus_until_it_leaves(node, tmp_path, view):
    steps = [focus(0), hover(1)]
    page = column_page(node, tmp_path, view, steps)
    assert marked(page, GRID_COLS) == [2]
    page = column_page(node, tmp_path, view, steps + [{"leave": True}])
    assert marked(page, GRID_COLS) == [1]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_settings_tab_is_never_highlighted(node, tmp_path, view):
    steps = [{"click": ".ea-tab", "nth": SETTINGS_TAB[view]}]
    page = run_page(node, tmp_path, view, steps=steps + [
        {"hover": ".ea-table.ea-settings td"}, {"focus": ".ea-table.ea-settings input"}],
        probe=[".ea-table.ea-settings", ".ea-col-hover"])
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-table.ea-settings"], "premise: a settings table is drawn"
    assert page["probes"][".ea-col-hover"] == []


def test_a_redraw_leaves_no_highlight_behind(node, tmp_path):
    steps = [hover(1), {"fill": ".ea-role-filter", "value": "power"}]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[".ea-col-hover"] + CROSSHAIR)
    assert page["errors"] == [], failures(page)
    assert page["probes"][GRID_CELLS], "premise: the grid is drawn again"
    assert page["probes"][".ea-col-hover"] == []
    page = run_page(node, tmp_path, "role_management", steps=steps + [hover(0)],
                    probe=CROSSHAIR)
    assert page["errors"] == [], failures(page)
    assert marked(page, GRID_COLS) == [1]


# ------------------------------- arrow keys in the checkbox grids (item 178)

ALL_CONTROLS = ".ea-table input, .ea-table button"
BOXES = ".ea-cell input"


def key_page(node, tmp_path, view, steps, probe=(), **overrides):
    page = run_page(node, tmp_path, view, steps=steps, probe=[ALL_CONTROLS, BOXES] + list(probe), **overrides)
    assert page["errors"] == [], failures(page)
    assert page["probes"][BOXES], "premise: a grid was drawn"
    return page


def label_of(page, index):
    return page["probes"][BOXES][index]["attrs"]["aria-label"]


def active_label(page):
    return page["active"]["attrs"].get("aria-label")


def press(name, ctrl=False):
    return {"key": name, "ctrl": ctrl}


def columns_of(page):
    """How many boxes a row holds, from the first row's labels (they share the row's name)."""
    first = label_of(page, 0).split(" / ")[0] + " / "
    return len([e for e in page["probes"][BOXES] if e["attrs"]["aria-label"].startswith(first)])


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_drawn_grid_is_one_tab_stop_on_its_first_cell(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [])
    stops = [e for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]
    assert len(stops) == 1, stops
    assert stops[0]["attrs"]["aria-label"] == label_of(page, 0)
    # Every other control is out of the Tab order but still focusable by script.
    assert all(e["attrs"].get("tabindex") in ("0", "-1") for e in page["probes"][ALL_CONTROLS]), "all set"


@pytest.mark.parametrize("counted", [True, False])
def test_a_read_only_grid_draws_with_no_tab_stop_on_a_box_that_cannot_be_used(node, tmp_path, counted):
    """Without edit rights every box is disabled (a browser cannot focus one) and there is no Clone...:
    the grid draws and no box is made the tab stop. The user counts are links, so the first one is; an
    account that is not shown the counts has no control to stop on at all."""
    model = roles_model() if counted else _ok(core.handle_request("GET", None, NoListGateway()))
    model["can_edit"] = False
    links = ".ea-table a"
    page = key_page(node, tmp_path, "role_management", [], probe=[links], model=model)
    assert not [e for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]
    assert all(e["attrs"].get("tabindex") == "-1" for e in page["probes"][BOXES])
    drawn = [e["attrs"]["tabindex"] for e in page["probes"][links]]
    assert drawn == (["0"] + ["-1"] * (len(drawn) - 1) if counted else [])


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_grid_is_a_labelled_grid(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [], probe=["table.ea-table"])
    table = page["probes"]["table.ea-table"][0]["attrs"]
    assert table["role"] == "grid"
    assert table["aria-label"] == {"role_management": "Indexes for each role",
                                   "user_management": "Roles of each user"}[view]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_arrow_keys_move_between_cells_and_the_tab_stop_follows(node, tmp_path, view):
    steps = [focus(0), press("ArrowRight")]
    page = key_page(node, tmp_path, view, steps)
    assert active_label(page) == label_of(page, 1)
    stops = [e for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]
    assert [e["attrs"]["aria-label"] for e in stops] == [label_of(page, 1)]
    width = columns_of(page)
    page = key_page(node, tmp_path, view, steps + [press("ArrowDown")])
    assert active_label(page) == label_of(page, width + 1)
    page = key_page(node, tmp_path, view, steps + [press("ArrowDown"), press("ArrowLeft")])
    assert active_label(page) == label_of(page, width)
    page = key_page(node, tmp_path, view, steps + [press("ArrowDown"), press("ArrowUp"), press("ArrowLeft")])
    assert active_label(page) == label_of(page, 0)


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_left_of_the_first_cell_is_the_rows_header_controls_and_then_the_edge(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [focus(0), press("ArrowLeft")])
    assert active_label(page) is None or "Tick or untick" not in active_label(page)
    assert page["active"]["tag"] == "button", page["active"]       # Clone... / the user's name
    page = key_page(node, tmp_path, view, [focus(0), press("ArrowLeft"), press("ArrowLeft")])
    assert "ea-select-row" in page["active"]["classes"]
    again = key_page(node, tmp_path, view, [focus(0), press("ArrowLeft"), press("ArrowLeft"), press("ArrowLeft")])
    assert again["active"] == page["active"]                       # the edge: no wrap, no move


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_up_from_the_first_row_is_the_columns_tick_all_box_and_then_the_edge(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [focus(1), press("ArrowUp")])
    assert "ea-select-column" in page["active"]["classes"]
    head = page["active"]
    page = key_page(node, tmp_path, view, [focus(1), press("ArrowUp"), press("ArrowUp")])
    assert page["active"] == head


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_home_end_and_ctrl_home_end(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [focus(1), press("Home")])
    assert "ea-select-row" in page["active"]["classes"]
    width = columns_of(page)
    page = key_page(node, tmp_path, view, [focus(1), press("End")])
    # User management: alice's one role cannot be unticked, but its box still takes focus, so its
    # reason can be reached: End goes to the row's last box on both pages.
    assert active_label(page) == label_of(page, width - 1)
    page = key_page(node, tmp_path, view, [focus(1), press("End", ctrl=True)])
    assert page["active"]["tag"] == "input" and "ea-select-column" not in page["active"]["classes"]
    page = key_page(node, tmp_path, view, [focus(1), press("End", ctrl=True), press("Home", ctrl=True)])
    assert active_label(page) == label_of(page, 0)


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_key_with_alt_meta_shift_or_ctrl_is_left_to_the_browser(node, tmp_path, view):
    page = key_page(node, tmp_path, view, [focus(0), press("ArrowRight", ctrl=True)])
    assert active_label(page) == label_of(page, 0)
    page = key_page(node, tmp_path, view, [{"key": "ArrowRight", "shift": True}], probe=[])
    assert page["active"]["tag"] == "body"


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_settings_table_keeps_its_own_tab_order_and_keys(node, tmp_path, view):
    steps = [{"click": ".ea-tab", "nth": SETTINGS_TAB[view]}, {"focus": ".ea-table.ea-settings input"},
             press("ArrowRight"), press("ArrowDown")]
    page = run_page(node, tmp_path, view, steps=steps, probe=[".ea-table.ea-settings input, .ea-table.ea-settings button",
                                                               ".ea-table.ea-settings"])
    assert page["errors"] == [], failures(page)
    controls = page["probes"][".ea-table.ea-settings input, .ea-table.ea-settings button"]
    assert controls, "premise: a settings table is drawn"
    assert all("tabindex" not in e["attrs"] for e in controls)
    assert "role" not in page["probes"][".ea-table.ea-settings"][0]["attrs"]
    first = run_page(node, tmp_path, view, steps=steps[:2], probe=[])
    assert page["active"] == first["active"]


def tab_stops(page):
    return [e["attrs"]["aria-label"] for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_key_move_searches_no_whole_table(node, tmp_path, view):
    """A search of the table tests every box of the grid: on 500 roles x 200 indexes, with inherited
    (shaded) cells, that made one arrow key take twice two frames (item 466). The clock is left to
    the UI test; this counts the searches."""
    page = key_page(node, tmp_path, view,
                    [focus(0), press("ArrowRight"), press("ArrowDown"), press("ArrowLeft"), press("End"),
                     press("Home"), press("End", ctrl=True)])
    assert page["table_searches"] == 0
    # The keys did move, and left one tab stop, on the control that has focus.
    assert active_label(page) != label_of(page, 0)
    assert tab_stops(page) == [active_label(page)]


def disabling_page(node, tmp_path, view, disable, steps):
    """A grid with a script of the test's own that disables controls when a cell is clicked: no page
    disables one of a drawn grid today, and the shared script still has to cope when one does."""
    script = tmp_path / "disables.js"
    script.write_text("require(['jquery'], function ($) { $('body').on('click', 'td.ea-cell', function () {"
                      " %s.prop('disabled', true); }); });" % disable, encoding="utf-8")
    return key_page(node, tmp_path, view, steps, scripts=[str(script), *read_view(view)[0]])


# A change that no handler of the page's answers, so nothing sets a control's disabled state back.
A_CHANGE = {"check": "th.ea-corner"}


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_tab_stop_leaves_a_disabled_box_and_is_still_the_only_one(node, tmp_path, view):
    steps = [focus(0), {"click": "td.ea-cell", "nth": 0}, A_CHANGE]
    page = disabling_page(node, tmp_path, view, "$(this).find('input')", steps)
    assert tab_stops(page) == [label_of(page, 1)]
    # The new stop is the one the grid remembers: the next move takes tabindex 0 from it.
    page = disabling_page(node, tmp_path, view, "$(this).find('input')", steps + [focus(2)])
    assert tab_stops(page) == [label_of(page, 2)]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_grid_with_every_control_disabled_keeps_no_tab_stop(node, tmp_path, view):
    steps = [focus(0), {"click": "td.ea-cell", "nth": 0}, A_CHANGE]
    page = disabling_page(node, tmp_path, view, "$(this).closest('table').find('input, button, a')", steps)
    assert tab_stops(page) == []


@pytest.mark.parametrize("view, narrow, value", [("role_management", ".ea-role-filter", "power"),
                                                 ("user_management", ".ea-filter", "bob")])
def test_focus_lost_to_a_redraw_goes_back_to_the_grids_tab_stop(node, tmp_path, view, narrow, value):
    # As a browser leaves it when a redraw removes the focused box: focus on the body.
    page = key_page(node, tmp_path, view, [focus(0), press("ArrowRight"), {"blur": True},
                                           {"fill": narrow, "value": value, "change": True}])
    assert page["active"]["tag"] == "input"
    assert tab_stops(page) == [active_label(page)]


def test_a_redraw_keeps_the_place_when_the_role_is_still_shown(node, tmp_path):
    # Find a role other than the first and park the tab stop on it, then filter to it.
    page = key_page(node, tmp_path, "role_management", [])
    role = [e["attrs"]["aria-label"].split(" / ")[0] for e in page["probes"][BOXES]]
    other = sorted(set(role), key=role.index)[1]
    steps = [{"focus": ".ea-cell input", "nth": 0}, press("ArrowDown"), press("ArrowRight"),
             {"fill": ".ea-role-filter", "value": other, "change": True}]
    page = key_page(node, tmp_path, "role_management", steps)
    stops = [e["attrs"]["aria-label"] for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]
    assert stops == [other + " / " + label_of(page, 1).split(" / ")[1]], stops
    # Filtered to a role that does not hold the place: the first cell.
    steps = [{"focus": ".ea-cell input", "nth": 0}, press("ArrowDown"),
             {"fill": ".ea-role-filter", "value": role[0], "change": True}]
    page = key_page(node, tmp_path, "role_management", steps)
    stops = [e["attrs"]["aria-label"] for e in page["probes"][ALL_CONTROLS] if e["attrs"].get("tabindex") == "0"]
    assert stops == [label_of(page, 0)], stops


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_help_names_the_keys(node, tmp_path, view):
    page = run_page(node, tmp_path, view)
    for words in ("arrow keys move between boxes", "Ctrl+Home and Ctrl+End", "Tab moves on past the grid"):
        assert words in page["root_text"], words


# ------------------------------------- how many users hold each role (item 182)

ROLE_USERS = ".ea-role-users"
ROLE_NAMES = "th.ea-role .ea-role-name"


class OddNamesGateway(RolesGateway):
    """A role whose name is markup and URL syntax, held by two users, and one held by sixty."""

    def list_roles(self):
        return super(OddNamesGateway, self).list_roles() + [
            {"name": "a&b c/<i>", "content": {}}, {"name": "crowd", "content": {}}]

    def list_users(self):
        users = super(OddNamesGateway, self).list_users()
        users += [{"name": "odd%d" % n, "content": {"roles": ["a&b c/<i>"]}} for n in range(2)]
        users += [{"name": "u%02d" % n, "content": {"roles": ["crowd"]}} for n in range(60)]
        return users


class NoListGateway(RolesGateway):
    """A caller without edit_user: splunkd would list only themselves, so the page must not ask."""

    def current_context(self):
        return {"username": "carol", "capabilities": ["edit_roles"], "roles": ["admin"]}

    def list_users(self):
        raise AssertionError("the users must not be listed without edit_user")


def counts_page(node, tmp_path, gateway=None, steps=(), view="role_management", **overrides):
    model = _ok(core.handle_request("GET", None, gateway or RolesGateway()))
    page = run_page(node, tmp_path, view, model=model, steps=list(steps),
                    probe=[ROLE_USERS, ROLE_NAMES, ".ea-message"], **overrides)
    assert page["errors"] == [], failures(page)
    return page


def by_role(page):
    """role name -> the element after it (one tab is drawn, so one per role)."""
    return dict(zip([p["text"] for p in page["probes"][ROLE_NAMES]], page["probes"][ROLE_USERS]))


def test_a_count_follows_each_role_name_and_a_nonzero_one_is_a_link(node, tmp_path):
    page = counts_page(node, tmp_path)
    shown = by_role(page)
    assert shown["user"]["text"] == "2 users" and shown["power"]["text"] == "1 user"
    assert shown["admin"]["text"] == "0 users"
    link = shown["user"]["attrs"]
    assert link["href"] == "user_management?role=user"
    assert link["title"] == "Users holding user directly: alice, bob"
    assert link["aria-label"] == "2 users hold user directly. Open them in User management."
    assert link["tabindex"] == "-1"   # a grid stop: reached by the arrow keys, not Tab
    assert shown["power"]["attrs"]["aria-label"] == "1 user holds power directly. Open it in User management."
    # 0 is plain text, with its reason.
    assert "href" not in shown["admin"]["attrs"]
    assert shown["admin"]["attrs"]["title"] == "No user holds admin directly."


def test_a_role_name_with_markup_and_url_syntax_round_trips_as_text(node, tmp_path):
    page = counts_page(node, tmp_path, OddNamesGateway())
    shown = by_role(page)
    assert shown["a&b c/<i>"]["attrs"]["href"] == "user_management?role=a%26b%20c%2F%3Ci%3E"
    assert shown["a&b c/<i>"]["attrs"]["title"] == "Users holding a&b c/<i> directly: odd0, odd1"
    assert "a&b c/<i>" in page["root_text"]


def test_a_role_held_by_sixty_users_says_so_and_lists_fifty(node, tmp_path):
    shown = by_role(counts_page(node, tmp_path, OddNamesGateway()))
    assert shown["crowd"]["text"] == "60 users"
    title = shown["crowd"]["attrs"]["title"]
    assert title.endswith("u49, and 10 more") and "u50" not in title


def test_without_edit_user_the_count_is_not_shown_and_says_why(node, tmp_path):
    page = counts_page(node, tmp_path, NoListGateway())
    shown = by_role(page)
    assert set(p["text"] for p in shown.values()) == {"users not shown"}
    assert "href" not in shown["user"]["attrs"]
    assert "needs the edit_user capability" in shown["user"]["attrs"]["title"]


def test_a_failed_users_request_still_draws_the_page_with_one_info_line(node, tmp_path):
    class Refused(RolesGateway):
        def list_users(self):
            raise core.GatewayError("Client is not authorized to perform requested action", status=403)
    page = counts_page(node, tmp_path, Refused())
    shown = by_role(page)
    assert set(p["text"] for p in shown.values()) == {"users not shown"}
    assert page["root_text"].count("User counts are not shown: Splunk did not list the users") == 1
    assert "(Client is not authorized to perform requested action)" in shown["user"]["attrs"]["title"]


def test_a_staged_clone_has_no_count_until_it_is_saved(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="power"]'}, {"click": ".ea-new-role-stage"}]
    page = counts_page(node, tmp_path, steps=steps)
    names = [p["text"] for p in page["probes"][ROLE_NAMES]]
    assert "power_copy" in names
    assert len(page["probes"][ROLE_USERS]) == len(names) - 1


def test_the_arrow_keys_reach_the_count_link_and_it_is_not_a_tab_stop(node, tmp_path):
    # Rows are admin (0 users: no link), power, user. power's tick-all box, then one Arrow Right.
    steps = [{"focus": ".ea-select-row", "nth": 1}, {"key": "ArrowRight"}]
    page = counts_page(node, tmp_path, steps=steps)
    assert page["active"]["tag"] == "a" and "ea-role-users" in page["active"]["classes"]
    assert page["active"]["attrs"]["href"] == "user_management?role=power"
    # Roving tab stop: the link now holds the grid's one stop, so Tab will not visit every row's.
    stops = [p["attrs"]["href"] for p in page["probes"][ROLE_USERS] if p["attrs"].get("tabindex") == "0"]
    assert stops == ["user_management?role=power"]


def test_on_a_settings_tab_the_link_is_an_ordinary_tab_stop(node, tmp_path):
    steps = [{"click": 'button[role="tab"]', "nth": 3}]
    page = counts_page(node, tmp_path, steps=steps)
    links = [p for p in page["probes"][ROLE_USERS] if p["attrs"].get("href")]
    assert links and all("tabindex" not in p["attrs"] for p in links)


def csv_rows(download):
    """The rows of a CSV the page built (the harness keeps its text), without the byte order mark."""
    text = download["text"]
    assert text.startswith("\ufeff"), text[:20]
    return list(csv.reader(io.StringIO(text[1:], newline="")))


def test_the_csv_has_a_user_count_column_after_the_role_on_every_kind_of_tab(node, tmp_path):
    for steps in ([], [{"click": 'button[role="tab"]', "nth": 3}]):
        page = counts_page(node, tmp_path, steps=steps + [{"click": "button.ea-export"}])
        assert len(page["downloads"]) == 1, page["downloads"]
        rows = csv_rows(page["downloads"][0])
        assert rows[0][:2] == ["role", "user count"], rows[0]
        assert dict((row[0], row[1]) for row in rows[1:]) == {"admin": "0", "power": "1", "user": "2"}


def test_without_edit_user_the_csv_says_not_shown_instead_of_a_count(node, tmp_path):
    page = counts_page(node, tmp_path, NoListGateway(), steps=[{"click": "button.ea-export"}])
    rows = csv_rows(page["downloads"][0])
    assert rows[0][:2] == ["role", "user count"]
    assert set(row[1] for row in rows[1:]) == {"not shown"}, rows


# ---- User management opened from the link

def users_page(node, tmp_path, search):
    model = users_model()
    page = run_page(node, tmp_path, "user_management", model=model, search=search,
                    probe=[".ea-table th.ea-user .ea-user-name", ".ea-table thead th.ea-column",
                           ".ea-role-filter", ".ea-hide-empty-rows input", ".ea-table-wrap"])
    assert page["errors"] == [], failures(page)
    return page


def drawn_users(page):
    return [p["text"] for p in page["probes"][".ea-table th.ea-user .ea-user-name"]]


def test_user_management_opens_on_one_role_with_rows_without_it_hidden(node, tmp_path):
    page = users_page(node, tmp_path, "?role=power")
    wrap = page["probes"][".ea-table-wrap"][0]["attrs"]
    assert wrap["data-role-filter"] == '"power"'
    assert drawn_users(page) == ["bob"]
    assert "power" in page["root_text"] and "No role" not in page["root_text"]


def test_an_exact_role_filter_does_not_match_a_longer_role_name(node, tmp_path):
    # "user" is also the start of nothing here, so give the page a role that contains it.
    model = users_model()
    model["roles"].append({"name": "power_user", "imported_roles": [], "access": {}})
    page = run_page(node, tmp_path, "user_management", model=model, search="?role=power",
                    probe=[".ea-table thead th.ea-column"])
    assert page["errors"] == [], failures(page)
    heads = [p["text"] for p in page["probes"][".ea-table thead th.ea-column"]]
    assert not [h for h in heads if "power_user" in h], heads


def test_a_role_that_does_not_exist_says_so(node, tmp_path):
    page = users_page(node, tmp_path, "?role=nosuch")
    assert 'No role is called "nosuch".' in page["root_text"]


def test_a_quoted_role_filter_tags_only_the_other_roles_changes_as_hidden_in_the_review(node, tmp_path):
    # A plain "power" filter would keep power_user too, and the quoted text as a substring would
    # match no role at all: only the exact match keeps power's change in view and hides the other.
    model = users_model()
    model["roles"].append({"name": "power_user", "imported_roles": [], "access": {}})
    steps = [{"check": '.ea-cell input[data-user="alice"][data-item="power"]'},
             {"check": '.ea-cell input[data-user="alice"][data-item="power_user"]'},
             {"fill": ".ea-role-filter", "value": '"power"'}] + SAVE_ONLY
    page = run_page(node, tmp_path, "user_management", model=model, steps=steps, probe=[".ea-review-line"])
    assert page["errors"] == [], failures(page)
    hidden = dict((line["attrs"]["data-item"], "hidden by filter" in line["text"]) for line in lines(page))
    assert hidden == {"power": False, "power_user": True}, lines(page)


def test_the_user_csv_from_the_link_holds_the_one_role_and_says_so(node, tmp_path):
    model = users_model()
    model["roles"].append({"name": "power_user", "imported_roles": [], "access": {}})
    page = run_page(node, tmp_path, "user_management", model=model, search="?role=power",
                    steps=[{"click": "button.ea-export"}])
    assert page["errors"] == [], failures(page)
    rows = csv_rows(page["downloads"][0])
    assert "power" in rows[0] and not [c for c in rows[0] if c.startswith("power_user")], rows[0]
    assert [row[0] for row in rows[1:]] == ["bob"], rows
    assert 'Only the role column "power" was exported.' in page["root_text"]


@pytest.mark.parametrize("search", ["", "?role=", "?role=%20%20", "?role=%E0%A4%A", "?theme=%"])
def test_an_empty_or_malformed_role_in_the_address_is_ignored(node, tmp_path, search):
    page = users_page(node, tmp_path, search)
    assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-role-filter"] == ""
    assert sorted(drawn_users(page)) == ["alice", "bob"]


@pytest.mark.parametrize("view", ["role_management", "user_management"])
def test_a_malformed_theme_in_the_address_no_longer_stops_the_page(node, tmp_path, view):
    # The theme is read only when the preference asks for one the page is not drawn in.
    page = run_page(node, tmp_path, view, search="?theme=%E0%A4%A", prefs={"theme": "dark"})
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1, page["reloads"]   # it reloads into the preferred theme


# ------------------------------------- last sign-in and the inactivity filter (item 183)

LOGIN_NOW = 1797260000
LOGIN_DAY = 86400
ALICE_AT = LOGIN_NOW - 5 * LOGIN_DAY
BOB_AT = LOGIN_NOW - 40 * LOGIN_DAY
INACTIVE = ".ea-inactive-days"
INACTIVE_NOTE = ".ea-inactive-note"
USER_NAMES = ".ea-table th.ea-user .ea-user-name"
HIDDEN_NOTE = ".ea-hidden-note"
LOGIN_PROBES = [USER_NAMES, INACTIVE, INACTIVE_NOTE, HIDDEN_NOTE, ".ea-table-wrap", ".ea-table thead th.ea-setting",
                ".ea-last-login", ".ea-setting-cell .ea-none", ".ea-empty", ".ea-view-options", ".ea-review-line"]


def login_users(reported=True):
    """alice 5 days ago, bob 40, carol (native) never, dave (SAML) not reported."""
    def user(name, **extra):
        content = {"type": "Splunk", "roles": ["user"], "realname": "", "email": "", "tz": "",
                   "defaultApp": "launcher", "defaultAppIsUserOverride": False,
                   "defaultAppSourceRole": "system", "locked-out": False}
        content.update(extra)
        return {"name": name, "content": content}
    users = [user("alice", last_successful_login=ALICE_AT, realname="Alice Example"),
             user("bob", last_successful_login=str(BOB_AT)), user("carol"), user("dave", type="SAML")]
    if not reported:
        for entry in users:
            entry["content"].pop("last_successful_login", None)
    return users


def login_model(reported=True):
    entries = login_users(reported)
    return users_core.build_model(entries, [{"name": n, "content": {}} for n in ("user", "power", "admin")],
                                  ["search"], {"username": "admin", "capabilities": ["edit_user"],
                                               "roles": ["admin"]}, now=LOGIN_NOW)


def login_page(node, tmp_path, steps=(), reported=True, tab=None):
    steps = ([{"click": ".ea-tab", "nth": 1}] if tab != "roles" else []) + list(steps)
    page = run_page(node, tmp_path, "user_management", model=login_model(reported), steps=steps,
                    probe=LOGIN_PROBES)
    assert page["errors"] == [], failures(page)
    return page


def local_date(epoch):
    return datetime.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d")


def test_settings_draws_a_last_sign_in_column_with_a_date_never_and_not_reported(node, tmp_path):
    page = login_page(node, tmp_path)
    heads = names(page, ".ea-table thead th.ea-setting")
    # Between Default app and Locked out.
    assert heads[-4].startswith("Default app") and heads[-3].startswith("Last sign-in"), heads
    assert heads[-2] == "Locked out", heads
    assert names(page, ".ea-last-login") == [local_date(ALICE_AT), local_date(BOB_AT)]
    assert attr_of(page, ".ea-last-login", "datetime") == [
        datetime.datetime.fromtimestamp(ALICE_AT, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        datetime.datetime.fromtimestamp(BOB_AT, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")]
    title = attr_of(page, ".ea-last-login", "title")[0]
    assert title.startswith("Last signed in %s " % local_date(ALICE_AT)) and title.endswith("5 days ago"), title
    assert "never" in names(page, ".ea-setting-cell .ea-none")
    assert "not reported" in names(page, ".ea-setting-cell .ea-none")


def test_a_sign_in_under_a_day_ago_is_less_than_a_day_ago_not_today(node, tmp_path):
    # Days are whole 24-hour periods on the server's clock: 23 hours ago is 0 days, yet usually
    # another calendar date, so the hover text must not say "today" beside yesterday's date.
    entries = login_users()
    entries[0]["content"]["last_successful_login"] = LOGIN_NOW - 23 * 3600
    model = users_core.build_model(entries, [{"name": "user", "content": {}}], ["search"],
                                   {"username": "admin", "capabilities": ["edit_user"], "roles": ["admin"]},
                                   now=LOGIN_NOW)
    page = run_page(node, tmp_path, "user_management", model=model, steps=[{"click": ".ea-tab", "nth": 1}],
                    probe=LOGIN_PROBES)
    assert page["errors"] == [], failures(page)
    title = attr_of(page, ".ea-last-login", "title")[0]
    assert title.endswith(", less than a day ago"), title
    assert "today" not in title, title


def test_a_30_day_filter_keeps_the_stale_and_never_users_on_both_tabs_and_counts_the_rest(node, tmp_path):
    for tab in ("settings", "roles"):
        page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}], tab=tab)
        assert sorted(names(page, USER_NAMES)) == ["bob", "carol"], (tab, names(page, USER_NAMES))
        assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-inactive"] == "30"
        assert names(page, HIDDEN_NOTE) == ["Hidden: 1 user(s) whose last sign-in Splunk does not report."]
        assert not attr_of(page, INACTIVE, "aria-invalid")[0]


def test_the_inactivity_filter_and_filter_users_must_both_match(node, tmp_path):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "1"}, {"fill": ".ea-filter", "value": "alice"}])
    assert names(page, USER_NAMES) == ["alice"]
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}, {"fill": ".ea-filter", "value": "alice"}])
    assert page["probes"][".ea-empty"][0]["text"] == \
        'No users match "alice" and have gone 30 days or more without signing in.'
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "9000"}])
    assert names(page, USER_NAMES) == ["carol"]
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}, {"fill": ".ea-filter", "value": "dave"}])
    assert page["probes"][".ea-empty"][0]["text"] == \
        'No users match "dave" and have gone 30 days or more without signing in.'
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}, {"fill": ".ea-filter", "value": "zzz"}])
    assert page["probes"][".ea-empty"][0]["text"] == \
        'No users match "zzz" and have gone 30 days or more without signing in.'


@pytest.mark.parametrize("text", ["abc", "0", "-3", "1.5", "36501", "1e3", "1234567", " 3x"])
def test_an_invalid_number_of_days_is_not_applied_and_says_why(node, tmp_path, text):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": text}])
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol", "dave"]
    assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-inactive"] == ""
    assert attr_of(page, INACTIVE, "aria-invalid") == ["true"]
    assert names(page, INACTIVE_NOTE) == [
        "Not applied: enter a whole number of days from 1 to 36,500, such as 90."]
    assert names(page, HIDDEN_NOTE) in ([], [""])


def test_clearing_the_days_box_removes_the_filter_and_the_note(node, tmp_path):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "abc"}, {"fill": INACTIVE, "value": ""}])
    assert len(names(page, USER_NAMES)) == 4
    assert not attr_of(page, INACTIVE, "aria-invalid")[0]
    assert names(page, INACTIVE_NOTE) == [""]


def test_the_days_text_is_kept_across_tabs(node, tmp_path):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}, {"click": ".ea-tab", "nth": 0}])
    assert sorted(names(page, USER_NAMES)) == ["bob", "carol"]


def test_when_splunk_reports_no_sign_in_times_the_filter_is_off_and_every_cell_says_so(node, tmp_path):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}], reported=False)
    assert len(names(page, USER_NAMES)) == 4
    assert names(page, ".ea-setting-cell .ea-none").count("not reported") == 4
    assert "disabled" in page["probes"][INACTIVE][0]["attrs"]
    assert names(page, INACTIVE_NOTE) == ["Splunk does not report when users last signed in, so this filter is off."]


def test_the_settings_csv_has_the_sign_in_column(node, tmp_path):
    page = login_page(node, tmp_path, [{"click": "button.ea-export"}])
    rows = csv_rows(page["downloads"][0])
    head = rows[0]
    assert head.index("last_successful_login") == head.index("locked_out") - 1
    got = dict((row[0], row[head.index("last_successful_login")]) for row in rows[1:])
    utc = lambda epoch: datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert got == {"alice": utc(ALICE_AT), "bob": utc(BOB_AT), "carol": "never", "dave": "not reported"}


@pytest.mark.parametrize("tab", ["settings", "roles"])
def test_the_export_follows_the_inactivity_filter_and_says_so(node, tmp_path, tab):
    page = login_page(node, tmp_path, [{"fill": INACTIVE, "value": "30"}, {"click": "button.ea-export"}], tab=tab)
    rows = csv_rows(page["downloads"][0])
    assert sorted(row[0] for row in rows[1:]) == ["bob", "carol"]
    assert "Only users who have gone 30 days or more without signing in were exported." in page["root_text"]
    assert "1 user(s) whose last sign-in Splunk does not report were left out." in page["root_text"]


def test_a_change_the_inactivity_filter_hides_is_still_staged_and_tagged_in_the_review(node, tmp_path):
    steps = [{"check": '.ea-cell input[data-user="alice"][data-item="power"]'},
             {"fill": INACTIVE, "value": "30"}, {"click": ".ea-save"}]
    page = login_page(node, tmp_path, steps, tab="roles")
    assert [("hidden by filter" in line["text"]) for line in page["probes"][".ea-review-line"]] == [True]


def test_a_save_never_names_the_sign_in_time(node, tmp_path):
    # Characterisation: the page sends only what was edited.
    steps = [{"fill": 'input.ea-setting-input[data-user="alice"][data-field="email"]', "value": "a@example.com",
              "change": True}] + SAVE
    page = login_page(node, tmp_path, steps)
    posts = [r for r in page["requests"] if r["method"] == "POST"]
    assert len(posts) == 1 and "a@example.com" in posts[0]["data"], page["requests"]
    assert "last_successful_login" not in posts[0]["data"]


# ---------------------------------------------- owner and sharing filters on App management (item 185)

OWNER_MENU = "select.ea-owner-filter"
SHARING_MENU = "select.ea-sharing-filter"
BOX_NAMES = ".ea-objects .ea-object-name"


def owned_model(owners=("alice", "bob"), sharing=("user", "app"), users=None, complete=True):
    """The apps model with its two saved searches given owners and sharing levels; the macro is
    owned and shared like the second search, so it adds no owner or level to the menus."""
    model = apps_model()
    assert model["users_complete"] is True, "the premise: the fake caller holds edit_user and admin_all_objects"
    searches = [o for o in model["objects"] if o["type"] == "savedsearch"]
    macros = [o for o in model["objects"] if o["type"] == "macro"]
    assert len(searches) == 2 and len(macros) == 1 and len(model["objects"]) == 3, "the premise: two saved searches and a macro"
    for obj, owner, level in zip(searches + macros, owners + owners[-1:], sharing + sharing[-1:]):
        obj["owner"], obj["sharing"] = owner, level
    if users is not None:
        model["users"] = list(users)
    model["users_complete"] = complete
    return model


def pick(menu, value):
    return {"fill": menu, "value": value, "change": True}


def options(page, menu=OWNER_MENU):
    return [(o["attrs"].get("value"), o["text"]) for o in page["probes"][menu + " option"]]


def test_the_owner_menu_lists_any_then_missing_then_each_owner_ignoring_case(node, tmp_path):
    model = owned_model(owners=("Alice", "alice"), users=["admin", "alice"])
    model["objects"].append(dict(model["objects"][1], key=model["objects"][1]["key"] + "2", name="Third", owner="gone"))
    page = run_page(node, tmp_path, "app_management", model=model, probe=[OWNER_MENU + " option", OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert options(page) == [("any", "Any owner"), ("missing", "Owner no longer exists"),
                             ("user:Alice", "Alice"), ("user:gone", "gone (no longer exists)")]
    assert page["probes"][OWNER_MENU][0]["attrs"]["aria-label"] == "Filter objects by owner"
    assert "not among the users Splunk lists" in page["probes"][OWNER_MENU][0]["attrs"]["title"]


def test_nobody_is_an_owner_in_the_menu_and_never_missing(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("nobody", "alice"), users=["admin"]),
                    probe=[OWNER_MENU + " option"])
    assert ("user:nobody", "nobody") in options(page), options(page)
    assert ("user:alice", "alice (no longer exists)") in options(page), options(page)


def test_choosing_an_owner_narrows_the_boxes_and_the_table_and_says_so(node, tmp_path):
    steps = [pick(OWNER_MENU, "user:alice")]
    page = run_page(node, tmp_path, "app_management", model=owned_model(), steps=steps,
                    probe=[BOX_NAMES, ".ea-grid-wrap", ".ea-summary", ".ea-grid-wrap .ea-grid"])
    assert page["errors"] == [], failures(page)
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)   # alice owns the first, bob the second
    assert attr_of(page, ".ea-grid-wrap", "data-owner-filter") == ["user:alice"]
    summary = names(page, ".ea-summary")[0]
    assert summary.startswith("Showing 1 app and 1 object (") and summary.split(").")[0].endswith(", owner alice"), summary
    table = run_page(node, tmp_path, "app_management", model=owned_model(), steps=[TO_TABLE] + steps,
                     probe=[ROW_NAMES])
    assert names(table) == ["Slow requests"], names(table)


def test_owner_no_longer_exists_matches_an_owner_the_list_lacks_and_nothing_else(node, tmp_path):
    model = owned_model(owners=("gone", "ADMIN"), users=["admin", "alice"])
    model["objects"].append(dict(model["objects"][1], key=model["objects"][1]["key"] + "n", name="By nobody", owner="nobody"))
    model["objects"].append(dict(model["objects"][1], key=model["objects"][1]["key"] + "s", name="By system",
                                 owner="splunk-system-user"))
    page = run_page(node, tmp_path, "app_management", model=model, steps=[pick(OWNER_MENU, "missing")],
                    probe=[BOX_NAMES, ".ea-summary"])
    assert page["errors"] == [], failures(page)
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)
    assert "owner no longer exists" in names(page, ".ea-summary")[0]


@pytest.mark.parametrize("users", [["admin", "alice"], ["admin"], []])
def test_without_a_complete_users_list_there_is_no_missing_option_and_no_suffix(node, tmp_path, users):
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("gone", "bob"), users=users, complete=False),
                    probe=[OWNER_MENU + " option", OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert options(page) == [("any", "Any owner"), ("user:bob", "bob"), ("user:gone", "gone")], options(page)
    assert "edit_user and admin_all_objects" in page["probes"][OWNER_MENU][0]["attrs"]["title"]


def test_the_sharing_menu_offers_the_page_labels_and_system_only_when_listed(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(), probe=[SHARING_MENU + " option", SHARING_MENU])
    assert page["errors"] == [], failures(page)
    assert options(page, SHARING_MENU) == [("any", "Any sharing"), ("user", "Private"), ("app", "This app"),
                                           ("global", "All apps")]
    assert page["probes"][SHARING_MENU][0]["attrs"]["aria-label"] == "Filter objects by sharing"
    page = run_page(node, tmp_path, "app_management", model=owned_model(sharing=("system", "app")),
                    probe=[SHARING_MENU + " option"])
    assert options(page, SHARING_MENU)[-1] == ("system", "System")
    page = run_page(node, tmp_path, "app_management", model=owned_model(), steps=[pick(SHARING_MENU, "user")],
                    probe=[BOX_NAMES, ".ea-grid-wrap"])
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)
    assert attr_of(page, ".ea-grid-wrap", "data-sharing-filter") == ["user"]


def test_owner_sharing_and_name_combine_and_an_empty_result_names_them(node, tmp_path):
    steps = [pick(OWNER_MENU, "user:alice"), pick(SHARING_MENU, "user")]
    page = run_page(node, tmp_path, "app_management", model=owned_model(), steps=steps, probe=[BOX_NAMES])
    assert names(page, BOX_NAMES) == ["Slow requests"], "alice's private object is shown by Owner and Sharing together"
    steps.append({"fill": ".ea-filter", "value": "errors"})
    page = run_page(node, tmp_path, "app_management", model=owned_model(), steps=steps, probe=[".ea-info"])
    assert page["errors"] == [], failures(page)
    assert [i["text"] for i in page["probes"][".ea-info"] if "match" in i["text"]] == [
        'No objects match the filters: "errors", owner alice, sharing Private in the apps shown. Some types are hidden; '
        'choose "All" under "Types" to search every type.'], page["probes"][".ea-info"]
    table = run_page(node, tmp_path, "app_management", model=owned_model(), steps=[TO_TABLE] + steps,
                     probe=["table.ea-objtable", ".ea-empty"])
    assert table["probes"]["table.ea-objtable"] == []
    # A name filter alone keeps its old sentence.
    only = run_page(node, tmp_path, "app_management", model=owned_model(), steps=[{"fill": ".ea-filter", "value": "zzz"}],
                    probe=[".ea-info"])
    assert [i["text"] for i in only["probes"][".ea-info"] if "match" in i["text"]] == [
        'No objects match the filter "zzz" in the apps shown. Some types are hidden; '
        'choose "All" under "Types" to search every type.']


def test_with_both_menus_on_any_the_count_text_is_what_it_was(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(), probe=[".ea-summary"])
    assert names(page, ".ea-summary")[0].startswith("Showing 2 apps and 3 objects (")
    assert names(page, ".ea-summary")[0].split(").")[0].endswith("types") or "all types" in names(page, ".ea-summary")[0]
    assert "owner" not in names(page, ".ea-summary")[0] and "sharing" not in names(page, ".ea-summary")[0]


def test_a_staged_deletion_the_owner_filter_hides_is_counted_as_hidden(node, tmp_path):
    ticked = {"check": '.ea-select[data-fid="%s"]' % select_fid(node, tmp_path, "Slow requests", model=owned_model())}
    steps = [ticked, {"click": 'button[data-fid="delete-selected"]'}, untick(ticked), pick(OWNER_MENU, "user:bob")]
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("alice", "bob")), steps=steps,
                    probe=[BOX_NAMES, ".ea-hidden-staged-line", ".ea-hidden-staged"])
    assert page["errors"] == [], failures(page)
    assert "1 staged deletion is hidden by the filters." in page["root_text"], page["root_text"]


def test_a_staged_owner_change_does_not_hide_the_row_the_filter_is_on(node, tmp_path):
    key = select_fid(node, tmp_path, "Slow requests", model=owned_model())
    steps = [{"check": '.ea-select[data-fid="%s"]' % key}, {"click": 'button[data-fid="bulk-acl"]'},
             {"fill": 'input[data-fid="bulk-owner"]', "value": "bob"}, {"click": 'button[data-fid="bulk-stage"]'},
             pick(OWNER_MENU, "user:alice")]
    page = run_page(node, tmp_path, "app_management", model=owned_model(), steps=steps, probe=[BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)   # still alice's until Apply
    assert "permissions changed" in page["root_text"]


def test_an_owner_name_with_markup_is_text_in_the_menu(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("<img src=x onerror=alert(1)>", "bob")),
                    probe=["img", OWNER_MENU + " option"])
    assert page["errors"] == [], failures(page)
    assert page["probes"]["img"] == []
    assert "<img src=x onerror=alert(1)>" in [t for _v, t in options(page)] or \
        "<img src=x onerror=alert(1)> (no longer exists)" in [t for _v, t in options(page)]


def test_changing_an_owner_leaves_the_toolbar_alone_and_keeps_focus_on_the_menu(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(),
                    steps=[{"focus": OWNER_MENU}, pick(OWNER_MENU, "user:alice")], probe=[".ea-toolbar"])
    assert page["errors"] == [], failures(page)
    assert "ea-owner-filter" in page["active"]["classes"], page["active"]


RELOAD = {"click": 'button[data-fid="reload"]'}


def test_a_reload_keeps_an_owner_who_now_owns_nothing_and_says_nothing_matches(node, tmp_path):
    # Everything alice owned was re-owned elsewhere: the menu keeps her, so the person sees the empty result.
    page = run_page(node, tmp_path, "app_management", model=owned_model(users=["admin", "alice", "bob"]),
                    later_models=[owned_model(owners=("bob", "bob"), users=["admin", "alice", "bob"])],
                    steps=[pick(OWNER_MENU, "user:alice"), RELOAD], probe=[OWNER_MENU + " option", BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]].count(PAGES["app_management"][0]) == 2, "the premise: the page reloaded"
    assert options(page)[-1] == ("user:alice", "alice"), options(page)
    assert ("user:bob", "bob") in options(page)
    assert names(page, BOX_NAMES) == []
    assert "No app has objects matching the filters: owner alice." in page["root_text"], page["root_text"]


def test_a_reload_keeps_the_sharing_choice_and_owner_no_longer_exists(node, tmp_path):
    model = owned_model(owners=("gone", "bob"), sharing=("app", "app"), users=["admin", "bob"])
    page = run_page(node, tmp_path, "app_management", model=model, later_models=[model],
                    steps=[pick(OWNER_MENU, "missing"), pick(SHARING_MENU, "app"), RELOAD],
                    probe=[".ea-grid-wrap", BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert attr_of(page, ".ea-grid-wrap", "data-owner-filter") == ["missing"]
    assert attr_of(page, ".ea-grid-wrap", "data-sharing-filter") == ["app"]
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)


def test_owner_no_longer_exists_is_dropped_when_a_reload_brings_an_incomplete_users_list(node, tmp_path):
    # The choice cannot stay on once the option is gone: every other person's objects would read as orphaned.
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("gone", "bob"), users=["admin", "bob"]),
                    later_models=[owned_model(owners=("gone", "bob"), users=["admin"], complete=False)],
                    steps=[pick(OWNER_MENU, "missing"), RELOAD], probe=[".ea-grid-wrap", OWNER_MENU + " option", BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert attr_of(page, ".ea-grid-wrap", "data-owner-filter") == ["any"]
    assert "missing" not in [v for v, _t in options(page)]
    assert sorted(names(page, BOX_NAMES)) == ["Errors per hour", "Slow requests", "errors_only"], names(page, BOX_NAMES)


def test_the_owner_menu_names_every_account_that_is_never_counted_as_gone(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(), probe=[OWNER_MENU])
    assert "nobody or splunk-system-user are never counted" in page["probes"][OWNER_MENU][0]["attrs"]["title"]


# The menu is capped at 200px, so a long owner name is cut short: the chosen owner's full name starts the title.
MISSING_EXPLANATION = ("Owner no longer exists: owned by someone who is not among the users Splunk lists. "
                       "Objects owned by nobody or splunk-system-user are never counted.")
CAPABILITIES_EXPLANATION = "Finding objects whose owner no longer exists needs the edit_user and admin_all_objects capabilities."


def owner_title(page):
    return page["probes"][OWNER_MENU][0]["attrs"]["title"]


def test_the_owner_menu_title_starts_with_the_chosen_owners_full_name(node, tmp_path):
    long_name = "a" * 60
    model = owned_model(owners=(long_name, "bob"), users=["admin", "bob"])
    page = run_page(node, tmp_path, "app_management", model=model, steps=[pick(OWNER_MENU, "user:" + long_name)],
                    probe=[OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert owner_title(page) == "Owner: " + long_name + " (no longer exists). " + MISSING_EXPLANATION, owner_title(page)
    page = run_page(node, tmp_path, "app_management", model=owned_model(users=["admin", "alice", "bob"]),
                    steps=[pick(OWNER_MENU, "user:bob")], probe=[OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert owner_title(page) == "Owner: bob. " + MISSING_EXPLANATION, owner_title(page)


def test_the_owner_menu_title_names_the_owner_before_the_capabilities_sentence_without_a_users_list(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=owned_model(users=["admin"], complete=False),
                    steps=[pick(OWNER_MENU, "user:bob")], probe=[OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert owner_title(page) == "Owner: bob. " + CAPABILITIES_EXPLANATION, owner_title(page)


@pytest.mark.parametrize("back", ["any", "missing"])
def test_the_owner_menu_title_drops_the_name_when_any_owner_or_missing_is_chosen(node, tmp_path, back):
    # The menu is not redrawn on a change, so the change handler must set the title again.
    model = owned_model(users=["admin", "alice", "bob"])
    page = run_page(node, tmp_path, "app_management", model=model, probe=[OWNER_MENU],
                    steps=[pick(OWNER_MENU, "user:alice"), pick(OWNER_MENU, back)])
    assert page["errors"] == [], failures(page)
    assert owner_title(page) == MISSING_EXPLANATION, owner_title(page)
    page = run_page(node, tmp_path, "app_management", model=model, probe=[OWNER_MENU],
                    steps=[pick(OWNER_MENU, "user:alice"), pick(OWNER_MENU, "user:bob")])
    assert owner_title(page) == "Owner: bob. " + MISSING_EXPLANATION, owner_title(page)


def test_the_owner_menu_title_keeps_the_chosen_owner_through_a_redraw(node, tmp_path):
    # alice owns nothing after the reload: the menu keeps her from state, and her name still starts the title.
    page = run_page(node, tmp_path, "app_management", model=owned_model(users=["admin", "alice", "bob"]),
                    later_models=[owned_model(owners=("bob", "bob"), users=["admin", "alice", "bob"])],
                    steps=[pick(OWNER_MENU, "user:alice"), RELOAD], probe=[OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]].count(PAGES["app_management"][0]) == 2, "the premise: the page reloaded"
    assert owner_title(page) == "Owner: alice. " + MISSING_EXPLANATION, owner_title(page)


def test_the_owner_menu_follows_the_owners_new_spelling_after_a_reload(node, tmp_path):
    # Owners match ignoring case, so a reload that lists "Alice" only as "alice" keeps the choice: the menu
    # must still show it (not a blank menu) and its title must still name the owner.
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=("Alice", "bob"), users=["admin", "alice", "bob"]),
                    later_models=[owned_model(owners=("alice", "bob"), users=["admin", "alice", "bob"])],
                    steps=[pick(OWNER_MENU, "user:Alice"), RELOAD], probe=[OWNER_MENU + " option", OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]].count(PAGES["app_management"][0]) == 2, "the premise: the page reloaded"
    assert ("user:alice", "alice") in options(page) and ("user:Alice", "Alice") not in options(page), options(page)
    assert page["probes"][OWNER_MENU][0]["value"] == "user:alice", page["probes"][OWNER_MENU][0]
    assert owner_title(page) == "Owner: alice. " + MISSING_EXPLANATION, owner_title(page)
    assert "owner alice" in page["root_text"], page["root_text"]


def test_an_owner_name_with_markup_is_text_in_the_menu_title(node, tmp_path):
    name = "<img src=x onerror=alert(1)>"
    page = run_page(node, tmp_path, "app_management", model=owned_model(owners=(name, "bob"), users=["admin", "bob"]),
                    steps=[pick(OWNER_MENU, "user:" + name)], probe=["img", OWNER_MENU])
    assert page["errors"] == [], failures(page)
    assert page["probes"]["img"] == []
    assert owner_title(page).startswith("Owner: " + name + " (no longer exists). "), owner_title(page)


# ------------------------------------------------------ disable and enable

DISABLE = 'button[data-fid="disable-selected"]'
ENABLE = 'button[data-fid="enable-selected"]'
APPLY = 'button[data-fid="apply"]'
BADGES = ".ea-object .ea-badge-changed"


def toggle_model(**states):
    """The apps model with named objects changed: ``name=dict(disabled=..., toggleable=..., toggle_reason=...)``."""
    model = apps_model()
    found = {o["name"]: o for o in model["objects"]}
    assert set(found) == {"Errors per hour", "Slow requests", "errors_only"}, "the premise: the three objects"
    assert all(o["toggleable"] for o in found.values()), "the premise: the fake objects list a disable link"
    for name, changes in states.items():
        found[name].update(changes)
    return model


def tick(node, tmp_path, name, **overrides):
    overrides.setdefault("model", toggle_model())
    return {"check": '.ea-select[data-fid="%s"]' % select_fid(node, tmp_path, name, **overrides)}


def untick(step):
    """The step that unticks the box a ``tick()`` / ``{"check": ...}`` step ticked.

    A ticked object stays listed whatever the filters say (#358), so a test of what a filter hides, or counts as
    hidden, unticks the object it staged a change on before it filters.
    """
    return {"uncheck": step["check"]}


PANEL_DETAILS = {"settings": [], "editable": False, "edit_note": None, "explicit_note": None}


def open_panel(key):
    return {"click": 'button[data-fid="open:%s"]' % key}


def key_of(model, name):
    return [o["key"] for o in model["objects"] if o["name"] == name][0]


def test_disable_stages_the_selected_objects_and_apply_posts_disabled_true(node, tmp_path):
    model = toggle_model()
    steps = [tick(node, tmp_path, "Errors per hour"), tick(node, tmp_path, "errors_only"), {"click": DISABLE}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES, ".ea-apply"])
    assert page["errors"] == [], failures(page)
    assert names(page, BADGES).count("will be disabled\u00d7") == 2, names(page, BADGES)
    assert "Staged 2 objects to be disabled. Apply to disable them." in page["root_text"]
    assert names(page, ".ea-apply") == ["Apply changes to 2 objects"]
    answer = {"apps": [], "app_acls": [], "applied": 2, "failed": 0, "restart_required": False, "results": [
        {"key": key_of(model, n), "status": "applied", "message": 'Disabled "%s".' % n}
        for n in ("Errors per hour", "errors_only")]}
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"click": APPLY}], post_answer=answer)
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == ["Apply changes to 2 objects: disable 2 objects?"]
    posts = [r for r in page["requests"] if r["method"] == "POST"]
    assert len(posts) == 1
    changes = json.loads(posts[0]["data"])["changes"]
    assert sorted(c["name"] for c in changes) == ["Errors per hour", "errors_only"]
    assert all(c["disabled"] is True and "delete" not in c and "move_to" not in c for c in changes), changes


def test_enable_stages_disabled_objects_and_apply_posts_disabled_false(node, tmp_path):
    model = toggle_model(**{"Errors per hour": {"disabled": True}, "errors_only": {"disabled": True}})
    steps = [tick(node, tmp_path, "Errors per hour", model=model), tick(node, tmp_path, "errors_only", model=model),
             {"click": ENABLE}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"click": APPLY}],
                    probe=[BADGES], post_answer={"apps": [], "app_acls": [], "results": [], "applied": 0, "failed": 0})
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == ["Apply changes to 2 objects: enable 2 objects?"]
    changes = json.loads([r for r in page["requests"] if r["method"] == "POST"][0]["data"])["changes"]
    assert [c["disabled"] for c in changes] == [False, False]
    shown = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES])
    assert names(shown, BADGES).count("will be enabled\u00d7") == 2
    assert "Staged 2 objects to be enabled. Apply to enable them." in shown["root_text"]


def test_a_mixed_selection_stages_what_it_can_and_counts_the_rest(node, tmp_path):
    model = toggle_model(**{"Errors per hour": {"disabled": True},
                            "Slow requests": {"toggleable": False, "toggle_reason": "not_offered"}})
    steps = [tick(node, tmp_path, n, model=model) for n in ("Errors per hour", "Slow requests", "errors_only")]
    # A fourth, staged for deletion, is left alone: it was staged before.
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"click": DISABLE}], probe=[BADGES])
    assert page["errors"] == [], failures(page)
    text = page["root_text"]
    assert "Staged 1 object to be disabled. Apply to disable it." in text
    assert "1 was already disabled." in text
    # Navigation menus never reach this reason (their type is refused first), so it names dashboards only.
    assert ("1 object cannot be disabled here: Splunk does not offer to disable it (some objects that ship in "
            "an app's default folder, such as dashboards, are like this).") in text
    assert names(page, BADGES) == ["will be disabled\u00d7"]


def test_objects_that_cannot_be_toggled_say_why_for_each_reason(node, tmp_path):
    model = toggle_model(**{"Errors per hour": {"toggleable": False, "toggle_reason": "type"},
                            "Slow requests": {"toggleable": False, "toggle_reason": "no_write"}})
    steps = [tick(node, tmp_path, n, model=model) for n in ("Errors per hour", "Slow requests")]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"click": DISABLE}], probe=[BADGES])
    text = page["root_text"]
    assert ("1 object cannot be disabled here: its type cannot be disabled or enabled through Splunk's REST API "
            "(field extractions, data models and some others).") in text
    assert "1 object cannot be disabled here: your account cannot change it." in text
    assert page["probes"][BADGES] == [] and "Staged 1 object" not in text


def test_a_staged_deletion_is_left_alone_and_named_in_the_message(node, tmp_path):
    model = toggle_model()
    steps = [tick(node, tmp_path, "errors_only"), {"click": 'button[data-fid="delete-selected"]'}, {"click": DISABLE}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES])
    assert "1 object staged for deletion was left alone." in page["root_text"]
    assert names(page, BADGES) == ["will be deleted\u00d7"]



def test_staging_a_deletion_drops_a_staged_disable(node, tmp_path):
    # The README says a deletion replaces a staged disable; Apply must not send both.
    model = toggle_model()
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE},
             {"click": 'button[data-fid="delete-selected"]'}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES])
    assert page["errors"] == [], failures(page)
    assert names(page, BADGES) == ["will be deleted\u00d7"]

def test_the_badge_cross_unstages_a_disable_and_focus_returns_to_the_name(node, tmp_path):
    model = toggle_model()
    key = key_of(model, "errors_only")
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps,
                    probe=['button[data-fid="discard:toggle:%s"]' % key])
    cross = page["probes"]['button[data-fid="discard:toggle:%s"]' % key]
    assert [c["attrs"]["aria-label"] for c in cross] == ["Discard staged change: will be disabled (errors_only)"]
    page = run_page(node, tmp_path, "app_management", model=model,
                    steps=steps + [{"click": 'button[data-fid="discard:toggle:%s"]' % key}], probe=[BADGES])
    assert page["errors"] == [], failures(page)
    assert page["probes"][BADGES] == []
    assert page["active"]["attrs"]["data-fid"] == "open:" + key
    assert 'Discarded the staged change "will be disabled" for "errors_only".' in page["root_text"]


PRECEDENCE_TAB = {"click": ".ea-tab", "nth": 1}  # Configuration precedence (asserted below)
APPS_TAB = {"click": ".ea-tab", "nth": 0}
EDITABLE_DETAILS = {"settings": [{"name": "search", "value": "index=main", "layer": "local"}],
                    "explicit": [{"name": "search", "value": "index=main", "layer": "local"}], "editable": True,
                    "edit_note": None, "explicit_note": None, "addable": [], "addable_patterns": [],
                    "free_text": False}
EDIT_SETTING = [{"click": 'button[data-fid="setting-edit:search"]'},
                {"fill": "#ea-edit-value", "value": "index=_audit"}]


def test_the_precedence_tab_hides_an_open_panel(node, tmp_path):
    model = toggle_model()
    steps = [open_panel(key_of(model, "errors_only"))]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[".ea-panel", ".ea-tab"],
                    details=PANEL_DETAILS)
    assert [t["text"] for t in page["probes"][".ea-tab"]][:2] == ["Apps", "Configuration precedence"]
    assert len(page["probes"][".ea-panel"]) == 1 and "ea-panel-open" in page["root_classes"]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [PRECEDENCE_TAB],
                    probe=[".ea-panel", ".ea-tab"], details=PANEL_DETAILS)
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-tab"][1]["attrs"]["aria-selected"] == "true"
    assert page["probes"][".ea-panel"] == []
    assert "ea-panel-open" not in page["root_classes"]
    assert page["confirms"] == []


def test_the_panel_is_back_as_left_on_the_apps_tab(node, tmp_path):
    model = toggle_model()
    steps = [open_panel(key_of(model, "errors_only"))] + EDIT_SETTING
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [PRECEDENCE_TAB],
                    probe=[".ea-panel"], details=EDITABLE_DETAILS)
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-panel"] == [] and "ea-panel-open" not in page["root_classes"]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [PRECEDENCE_TAB, APPS_TAB],
                    probe=[".ea-panel", "#ea-edit-value"], details=EDITABLE_DETAILS)
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-panel"]) == 1 and "ea-panel-open" in page["root_classes"]
    assert page["probes"]["#ea-edit-value"][0]["value"] == "index=_audit"
    assert page["confirms"] == []


def test_escape_on_the_precedence_tab_leaves_the_panel(node, tmp_path):
    model = toggle_model()
    steps = [open_panel(key_of(model, "errors_only")), PRECEDENCE_TAB, {"key": "Escape"}, APPS_TAB]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[".ea-panel"],
                    details=PANEL_DETAILS)
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-panel"]) == 1


def test_the_new_app_form_is_back_as_typed_after_the_precedence_tab(node, tmp_path):
    # The README promises what was typed in any panel survives the tab switch: the New app form
    # keeps its own draft, apart from the object panel's setting edit tested above.
    model = toggle_model()
    assert model["can_create_apps"], "the premise: the account may create apps"
    steps = [{"click": 'button[data-fid="new-app"]'},
             {"fill": "#ea-newapp-name", "value": "splktest_typed"},
             {"fill": "#ea-newapp-label", "value": "Typed label"}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [PRECEDENCE_TAB],
                    probe=[".ea-panel"])
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-panel"] == [] and page["confirms"] == []
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps + [PRECEDENCE_TAB, APPS_TAB],
                    probe=["#ea-newapp-name", "#ea-newapp-label"])
    assert page["errors"] == [], failures(page)
    assert page["probes"]["#ea-newapp-name"][0]["value"] == "splktest_typed"
    assert page["probes"]["#ea-newapp-label"][0]["value"] == "Typed label"
    assert page["confirms"] == []


def test_a_late_panel_answer_does_not_draw_over_the_precedence_tab(node, tmp_path):
    model = toggle_model()
    steps = [{"click": 'button[data-fid="open:%s"]' % key_of(model, "errors_only"), "drain": False},
             PRECEDENCE_TAB]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[".ea-panel"],
                    details=PANEL_DETAILS)
    assert page["errors"] == [], failures(page)
    assert page["probes"][".ea-panel"] == [] and "ea-panel-open" not in page["root_classes"]


def test_the_panel_button_stages_and_unstages_and_the_label_follows_the_state(node, tmp_path):
    model = toggle_model(**{"Errors per hour": {"disabled": True}})
    macro, report = key_of(model, "errors_only"), key_of(model, "Errors per hour")

    def buttons(page):
        return {b["text"]: b["disabled"] for b in page["buttons"]}
    page = run_page(node, tmp_path, "app_management", model=model, steps=[open_panel(macro)], details=PANEL_DETAILS)
    assert buttons(page)["Disable object"] is False and "Enable object" not in buttons(page)
    page = run_page(node, tmp_path, "app_management", model=model, steps=[open_panel(report)], details=PANEL_DETAILS)
    assert buttons(page)["Enable object"] is False and "Disable object" not in buttons(page)
    staged = [open_panel(macro), {"click": 'button[data-fid="panel-toggle"]'}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=staged, probe=[BADGES, ".ea-panel-state"],
                    details=PANEL_DETAILS)
    assert page["errors"] == [], failures(page)
    assert "Keep enabled" in buttons(page) and "Disable object" not in buttons(page)
    assert names(page, ".ea-panel-state") == ["Staged: will be disabled. Apply to make the change."]
    page = run_page(node, tmp_path, "app_management", model=model,
                    steps=staged + [{"click": 'button[data-fid="panel-untoggle"]'}], probe=[BADGES],
                    details=PANEL_DETAILS)
    assert page["probes"][BADGES] == [] and "Disable object" in buttons(page)


@pytest.mark.parametrize("change, reason", [
    ({"toggleable": False, "toggle_reason": "type"}, "Splunk cannot disable or enable objects of this type"),
    ({"toggleable": False, "toggle_reason": "not_offered"}, "Splunk does not offer to disable or enable this object. "
     "Some objects that ship in an app's default folder, such as dashboards, are like this."),
    ({"toggleable": False, "toggle_reason": "no_write"}, "Your account cannot change this object."),
])
def test_the_panel_button_is_disabled_with_its_reason_in_view(node, tmp_path, change, reason):
    model = toggle_model(errors_only=change)
    key = key_of(model, "errors_only")
    page = run_page(node, tmp_path, "app_management", model=model,
                    steps=[open_panel(key)], probe=[".ea-toggle-reason"], details=PANEL_DETAILS)
    assert {b["text"]: b["disabled"] for b in page["buttons"]}["Disable object"] is True
    assert reason in names(page, ".ea-toggle-reason")[0]


def test_the_panel_button_waits_while_a_deletion_is_staged(node, tmp_path):
    model = toggle_model()
    key = key_of(model, "errors_only")
    steps = [open_panel(key), {"click": 'button[data-fid="panel-delete"]'}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[".ea-toggle-reason"],
                    details=PANEL_DETAILS)
    assert {b["text"]: b["disabled"] for b in page["buttons"]}["Disable object"] is True
    assert names(page, ".ea-toggle-reason") == ["This object is staged for deletion."]


def test_staging_a_copy_replaces_a_staged_disable_and_the_reverse(node, tmp_path):
    model = toggle_model()
    copy = [{"fill": "select.ea-move-target", "value": "launcher", "change": True}, {"click": 'button[data-fid="copy-selected"]'}]
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}] + copy
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES])
    assert page["errors"] == [], failures(page)
    assert "This replaced 1 staged disable or enable: a copy cannot be disabled or enabled in the same Apply." \
        in page["root_text"]
    assert not [t for t in names(page, BADGES) if "disabled" in t]
    reverse = [tick(node, tmp_path, "errors_only")] + copy + [{"click": DISABLE}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=reverse, probe=[BADGES])
    assert "This replaced 1 staged copy: a copy cannot be disabled or enabled in the same Apply." in page["root_text"]
    assert names(page, BADGES) == ["will be disabled\u00d7"]


def test_a_disable_can_be_staged_with_a_move(node, tmp_path):
    model = toggle_model()
    steps = [tick(node, tmp_path, "errors_only"), {"fill": "select.ea-move-target", "value": "myapp", "change": True},
             {"click": 'button[data-fid="move-selected"]'}, {"click": DISABLE}, {"click": APPLY}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps,
                    post_answer={"apps": [], "app_acls": [], "results": [], "applied": 0, "failed": 0})
    assert page["confirms"] == ["Apply changes to 1 object: move 1 object, disable 1 object?"]
    change = json.loads([r for r in page["requests"] if r["method"] == "POST"][0]["data"])["changes"][0]
    assert change["move_to"] == "myapp" and change["disabled"] is True


def test_a_staged_disable_the_filter_hides_is_counted_as_hidden(node, tmp_path):
    ticked = tick(node, tmp_path, "errors_only")
    steps = [ticked, {"click": DISABLE}, untick(ticked), {"fill": ".ea-filter", "value": "zzz"}]
    page = run_page(node, tmp_path, "app_management", model=toggle_model(), steps=steps)
    assert "1 staged disable or enable is hidden by the filters." in page["root_text"], page["root_text"]


def test_the_table_counts_a_hidden_staged_disable_and_a_hidden_deletion_in_the_singular(node, tmp_path):
    # The table sums the hidden counts itself: a count it did not know made the total NaN and the
    # line read "1 staged deletion are hidden".
    hide = {"fill": ".ea-filter", "value": "zzz"}
    ticked = tick(node, tmp_path, "errors_only")
    page = run_page(node, tmp_path, "app_management", model=toggle_model(),
                    steps=[ticked, {"click": DISABLE}, untick(ticked), hide, TO_TABLE])
    assert "1 staged disable or enable is hidden by the filters." in page["root_text"], page["root_text"]
    page = run_page(node, tmp_path, "app_management", model=toggle_model(),
                    steps=[ticked, {"click": 'button[data-fid="delete-selected"]'}, untick(ticked),
                           hide, TO_TABLE])
    assert "1 staged deletion is hidden by the filters." in page["root_text"], page["root_text"]


@pytest.mark.parametrize("count, listed", [
    (2, '"m1", "m2"'),
    (6, '"m1", "m2", "m3", "m4", "m5" and 1 more'),
])
def test_a_move_onto_objects_of_the_same_name_says_which_were_not_staged(node, tmp_path, count, listed):
    model = toggle_model()
    macro = [o for o in model["objects"] if o["name"] == "errors_only"][0]
    ours = ["m%d" % i for i in range(1, count + 1)]
    model["objects"] = [dict(macro, name=name, app=app,
                             key=apps_core.object_key("macro", "nobody", app, name))
                        for app in ("search", "myapp") for name in ours]
    steps = [{"check": '.ea-select[data-fid="sel:%s"]' % apps_core.object_key("macro", "nobody", "search", name)}
             for name in ours]
    steps += [{"fill": "select.ea-move-target", "value": "myapp", "change": True},
              {"click": 'button[data-fid="move-selected"]'}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES])
    assert page["errors"] == [], failures(page)
    assert '"Myapp" (myapp) already has objects of the same type and name, so they were not staged: ' \
        + listed + "." in page["root_text"], page["root_text"]
    assert page["probes"][BADGES] == []


def test_the_table_shows_the_badge_and_does_not_strike_the_row_through(node, tmp_path):
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}, TO_TABLE]
    page = run_page(node, tmp_path, "app_management", model=toggle_model(), steps=steps,
                    probe=[TABLE_ROWS, "tr.ea-deleted"])
    assert any("will be disabled" in r["text"] for r in page["probes"][TABLE_ROWS])
    assert page["probes"]["tr.ea-deleted"] == []


def test_a_skipped_result_is_told_not_counted_and_leaves_nothing_staged(node, tmp_path):
    model = toggle_model()
    key = key_of(model, "errors_only")
    answer = {"apps": [], "app_acls": [], "applied": 0, "failed": 0, "restart_required": False, "results": [
        {"key": key, "status": "skipped", "message": 'Search macro "errors_only" was already disabled; nothing was changed.'}]}
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}, {"click": APPLY}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BADGES, ".ea-apply"],
                    post_answer=answer)
    assert page["errors"] == [], failures(page)
    assert "Nothing needed to change:" in page["root_text"]
    assert 'Search macro "errors_only" was already disabled; nothing was changed.' in page["root_text"]
    assert "Applied changes to 0 objects" not in page["root_text"]
    assert page["probes"][BADGES] == []


def test_a_disable_refused_after_a_move_stays_staged_at_the_new_key_without_the_move(node, tmp_path):
    model = toggle_model()
    key = key_of(model, "errors_only")
    moved = apps_core.object_key("macro", "nobody", "myapp", "errors_only")
    after = toggle_model()
    for o in after["objects"]:
        if o["name"] == "errors_only":
            o.update(app="myapp", key=moved)
    answer = {"apps": [], "app_acls": [], "applied": 0, "failed": 1, "restart_required": False, "results": [
        {"key": key, "status": "error", "moved_to": "myapp", "now_key": moved, "acl_applied": True,
         "message": 'Moved to "myapp" and its permissions were changed, but it was not disabled: refused.'}]}
    steps = [tick(node, tmp_path, "errors_only"), {"fill": "select.ea-move-target", "value": "myapp", "change": True},
             {"click": 'button[data-fid="move-selected"]'}, {"click": DISABLE}, {"click": APPLY}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, later_models=[after],
                    probe=[BADGES], post_answer=answer)
    assert page["errors"] == [], failures(page)
    assert names(page, BADGES) == ["will be disabled\u00d7"], page["root_text"]
    assert "but it was not disabled: refused." in page["root_text"]
    again = run_page(node, tmp_path, "app_management", model=model, steps=steps + [{"click": APPLY}],
                     later_models=[after], post_answer=answer)
    posts = [json.loads(r["data"])["changes"] for r in again["requests"] if r["method"] == "POST"]
    assert len(posts) == 2
    assert posts[1] == [{"type": "macro", "ns": "nobody", "app": "myapp", "name": "errors_only", "disabled": True}]


def test_the_legend_help_explains_disable_and_enable(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", steps=[{"toggle": ".ea-legend details"}])
    assert "Disabling an object stops it (a report stops running, a macro stops expanding) without deleting it, " \
        "and can be undone with Enable." in page["root_text"]


# ---------------------------------------- a staged clone's inherited cells (item 195)

CLONE_SHADED = 'tr[data-row="admin_copy"] td.ea-effective'
SAVED_SHADED = 'tr[data-row="admin"] td.ea-effective'
INHERITANCE_TAB = {"click": ".ea-tab", "nth": 2}   # admin gets `user` through power (asserted below)


def test_a_staged_clone_row_is_shaded_like_its_sources(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="admin"]'}, {"click": ".ea-new-role-stage"}, INHERITANCE_TAB]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[CLONE_SHADED, SAVED_SHADED])
    assert page["errors"] == [], failures(page)
    saved = page["probes"][SAVED_SHADED]
    assert len(saved) == 1, "premise: admin has one inherited import (user, through power)"
    clone = page["probes"][CLONE_SHADED]
    assert [p["attrs"]["title"] for p in clone] == [p["attrs"]["title"] for p in saved]
    assert clone[0]["attrs"]["title"], "the hover reason is the source's"


def test_a_staged_clone_is_shaded_on_a_tab_other_than_inheritance(node, tmp_path):
    # The page works inheritance out from the roles' own lists (item 230), so the fixture needs no
    # imported_* lists: admin gets schedule_search through power and search through power's user.
    steps = [{"click": '.ea-clone[data-role="admin"]'}, {"click": ".ea-new-role-stage"}, {"click": ".ea-tab", "nth": 1}]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[CLONE_SHADED, SAVED_SHADED])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][SAVED_SHADED]) == 2, "premise: admin has two inherited capabilities"
    assert len(page["probes"][CLONE_SHADED]) == 2


def test_a_new_role_that_is_not_a_clone_has_no_shaded_cells(node, tmp_path):
    steps = NEW_ROLE_STEPS + [INHERITANCE_TAB]
    page = run_page(node, tmp_path, "role_management", steps=steps,
                    probe=['tr[data-row="splktest_x"] td.ea-effective', 'tr[data-row="splktest_x"]'])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"]['tr[data-row="splktest_x"]']) == 1, "premise: the new role has a row"
    assert page["probes"]['tr[data-row="splktest_x"] td.ea-effective'] == []


def test_a_staged_clone_stops_shading_what_an_import_it_no_longer_has_gave(node, tmp_path):
    # Item 230: the clone's shading follows the imports staged for it, not its source's.
    untick = {"click": '.ea-cell input[data-role="admin_copy"][data-item="power"]'}
    steps = [{"click": '.ea-clone[data-role="admin"]'}, {"click": ".ea-new-role-stage"}, INHERITANCE_TAB]
    page = run_page(node, tmp_path, "role_management", steps=steps, probe=[CLONE_SHADED, SAVED_SHADED])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][CLONE_SHADED]) == len(page["probes"][SAVED_SHADED]) == 1, "premise"
    page = run_page(node, tmp_path, "role_management", steps=steps + [{"uncheck": untick["click"]}],
                    probe=[CLONE_SHADED, SAVED_SHADED])
    assert page["errors"] == [], failures(page)
    assert page["probes"][CLONE_SHADED] == []
    assert len(page["probes"][SAVED_SHADED]) == 1, "the source keeps what it inherits"


# ---------------------------------------- shading follows what is staged (item 230)

class InheritGateway(RolesGateway):
    """Roles whose imported_* lists are what splunkd reports: the union of what the roles reached
    through imported_roles list themselves (observed on 9 roles of the dev Splunk, README). A capability
    a role also gets from an imported role is listed on the imported role only, however it was set."""

    # name -> (imports, capabilities, srchIndexesAllowed, srchIndexesDefault)
    SPEC = [
        ("admin", ["power"], ["admin_all_objects"], ["*", "main", "web"], ["main"]),
        ("power", ["user"], ["schedule_search"], ["*", "main"], []),
        ("user", [], ["search"], ["main"], ["main"]),
        ("ra", ["rb", "rc"], [], [], []),
        ("rb", ["rc"], [], [], []),
        ("rc", [], ["rc_cap"], [], []),
        ("lead", ["analyst"], [], [], []),
        ("analyst", ["user"], ["analyst_cap"], [], []),
        ("site", [], [], ["web*"], []),
        ("cyc_a", ["cyc_b", "ghost"], [], [], []),
        ("cyc_b", ["cyc_a"], [], [], []),
    ]

    def list_roles(self):
        own = dict((name, {"imported_roles": imports, "capabilities": caps,
                           "srchIndexesAllowed": allowed, "srchIndexesDefault": default})
                   for name, imports, caps, allowed, default in self.SPEC)
        roles = []
        for name, imports, _caps, _allowed, _default in self.SPEC:
            seen, stack = {name}, list(imports)
            reached = []
            while stack:
                current = stack.pop(0)
                if current in seen:
                    continue
                seen.add(current)
                reached.append(current)
                stack.extend(own.get(current, {}).get("imported_roles", []))
            content = dict((field, list(own[name][field])) for field in own[name])
            for field in ("capabilities", "srchIndexesAllowed", "srchIndexesDefault"):
                inherited = []
                for other in reached:
                    inherited.extend(i for i in own.get(other, {}).get(field, []) if i not in inherited)
                content["imported_" + field] = inherited
            content["capabilities"] = [c for c in content["capabilities"] if c not in content["imported_capabilities"]]
            roles.append({"name": name, "content": content})
        return roles

    def list_indexes(self):
        return [{"name": name, "content": {"datatype": "event", "disabled": False}}
                for name in ("main", "web", "webapp", "_internal")]

    def list_capabilities(self):
        return ["admin_all_objects", "schedule_search", "search", "rc_cap", "analyst_cap", "spare_cap"]

    def default_role_names(self):
        return {"admin", "power", "user"}


def inherit_model():
    return _ok(core.handle_request("GET", None, InheritGateway()))


GRID_INPUTS = "table.ea-table tbody td input"
SHADE_PROBES = [GRID_CELLS, GRID_INPUTS]
TAB_INDEXES, TAB_CAPS, TAB_ROLES = {"click": ".ea-tab", "nth": 0}, {"click": ".ea-tab", "nth": 1}, INHERITANCE_TAB
SHOW_DEFAULT = {"fill": ".ea-field", "value": "srchIndexesDefault", "change": True}


def cellbox(role, item):
    return '.ea-cell input[data-role="%s"][data-item="%s"]' % (role, item)


def shading(page):
    """{(role, item): hover reason} of every drawn cell that is shaded."""
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    assert len(cells) == len(boxes) > 0
    return dict(((b["attrs"]["data-role"], b["attrs"]["data-item"]), c["attrs"].get("title"))
                for c, b in zip(cells, boxes) if "ea-effective" in c["attrs"]["class"].split())


def changed(page):
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    return set((b["attrs"]["data-role"], b["attrs"]["data-item"])
               for c, b in zip(cells, boxes) if "ea-changed" in c["attrs"]["class"].split())


def inherit_page(node, tmp_path, steps=(), **overrides):
    overrides.setdefault("model", inherit_model())
    page = run_page(node, tmp_path, "role_management", steps=list(steps), probe=SHADE_PROBES, **overrides)
    assert page["errors"] == [], failures(page)
    return page


def test_the_grid_as_loaded_is_shaded_as_the_server_says_on_every_tab_and_field(node, tmp_path):
    model = inherit_model()
    for tab_index, tab in enumerate(model["tabs"]):
        if tab["type"] != "matrix":
            continue
        for field in tab["fields"]:
            steps = [{"click": ".ea-tab", "nth": tab_index}]
            if len(tab["fields"]) > 1:
                steps.append({"fill": ".ea-field", "value": field["name"], "change": True})
            page = inherit_page(node, tmp_path, steps, model=model)
            drawn = shading(page)
            expected = dict(((role, item), reason) for role, cells in tab["cells"].items()
                            for item, reason in cells[field["name"]]["effective"].items())
            shown = set(b["attrs"]["data-item"] for b in page["probes"][GRID_INPUTS])
            expected = dict((k, v) for k, v in expected.items() if k[1] in shown)
            assert drawn == expected, (tab["id"], field["name"])
            assert tab["id"] != "indexes" or expected, "premise: the fixture shades something"


# ---------------------------------------- what drawing a cell costs (item 476)

def sized_model(roles, columns, shaded):
    """The Indexes tab with this many roles and indexes. Shaded: the first role lists every index and the
    others import it, so all cells but the first row's are shaded and carry a reason. Not shaded: no role
    lists or imports anything."""
    model = inherit_model()
    tabs = {tab["id"]: tab for tab in model["tabs"]}
    names = ["sized_role_%02d" % i for i in range(roles)]
    items = ["sized_idx_%02d" % i for i in range(columns)]
    template = tabs["indexes"]["columns"][0]
    tabs["indexes"]["columns"] = [dict(template, name=item, kind="known", internal=False, disabled=False)
                                  for item in items]
    tabs["indexes"]["cells"] = {
        name: {field["name"]: {"explicit": [] if i else items, "effective": {}}
               for field in tabs["indexes"]["fields"]} for i, name in enumerate(names)}
    tabs["inheritance"]["cells"] = {
        name: {"imported_roles": {"explicit": names[:1] if i else [], "effective": {}}}
        for i, name in enumerate(names)}
    if not shaded:
        for cells in list(tabs["indexes"]["cells"].values()) + list(tabs["inheritance"]["cells"].values()):
            for cell in cells.values():
                cell["explicit"] = []
    model["roles"] = [{"name": name, "imported_roles": tabs["inheritance"]["cells"][name]["imported_roles"]["explicit"]}
                      for name in names]
    return model


@pytest.mark.parametrize("shaded", [True, False])
def test_drawing_a_role_grid_makes_no_jquery_object_for_a_cell(node, tmp_path, shaded):
    """Cells made through jQuery were the largest avoidable part of the time a grid of 500 roles x 200 indexes
    took to appear, and made each reason of a shaded cell cost more than the one before. Rows and columns may
    use it (their number is small), so what is counted is the part that grows with rows times columns."""
    made = {}
    for roles, columns in ((4, 5), (4, 15), (12, 5), (12, 15)):
        page = inherit_page(node, tmp_path, model=sized_model(roles, columns, shaded))
        assert len(page["probes"][GRID_INPUTS]) == roles * columns
        assert len(shading(page)) == ((roles - 1) * columns if shaded else 0), "premise: every row but the first, or none"
        made[roles, columns] = page["jquery_objects"]
    per_cell = made[12, 15] - made[12, 5] - made[4, 15] + made[4, 5]
    assert per_cell == 0, "%.1f jQuery objects for each cell" % (per_cell / 80.0)


def test_a_redrawn_grid_still_marks_the_unsaved_tick_and_the_added_column(node, tmp_path):
    """The classes are what draws the outline and the amber column (item 476 fills each cell in without
    jQuery), and each box shows its own tick: the saved one, or the unsaved one in its place. Another tab
    and back, so the cells are drawn anew and not only changed in place."""
    model = inherit_model()
    steps = [TAB_INDEXES, {"uncheck": cellbox("power", "main")},
             {"fill": "input.ea-add", "value": "added_idx"}, {"click": ".ea-toolbar .btn"},
             {"check": cellbox("user", "added_idx")}, TAB_ROLES, TAB_INDEXES]
    page = inherit_page(node, tmp_path, steps, model=model)
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    drawn = [(b["attrs"]["data-role"], b["attrs"]["data-item"]) for b in boxes]
    added = set(key for key, cell in zip(drawn, cells) if "ea-added" in cell["attrs"]["class"].split())
    assert added == set(key for key in drawn if key[1] == "added_idx"), "the added column, and no other"
    assert added, "premise: the column is drawn"
    assert changed(page) == {("power", "main"), ("user", "added_idx")}
    tab = [tab for tab in model["tabs"] if tab["id"] == "indexes"][0]
    saved = set((role, item) for role, fields in tab["cells"].items()
                for item in fields[tab["fields"][0]["name"]]["explicit"]) & set(drawn)
    assert ("power", "main") in saved and len(saved) > 1, "premise: saved ticks, one of them unticked here"
    ticked = set(key for key, box in zip(drawn, boxes) if box["checked"])
    assert ticked == (saved - {("power", "main")}) | {("user", "added_idx")}


# ---------------------------------------- the reason in a box's accessible description (item 311)

CELL_NOTES = "table.ea-table tbody td .ea-cell-why"
DESCRIBED_PROBES = SHADE_PROBES + [CELL_NOTES]


def described(page, owner="data-role"):
    """{(role, item): what a screen reader reads as the box's description}, having checked that it is
    the cell's hover text on every drawn cell and that no hidden reason is left without a box."""
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    assert len(cells) == len(boxes) > 0
    notes = page["probes"][CELL_NOTES]
    by_id = dict((note["attrs"]["id"], note) for note in notes)
    assert len(by_id) == len(notes), "every hidden reason has an id of its own"
    found, used = {}, []
    for cell, box in zip(cells, boxes):
        key = (box["attrs"][owner], box["attrs"]["data-item"])
        link = box["attrs"].get("aria-describedby")
        title = cell["attrs"].get("title")
        if link is None:
            assert not title, (key, title)
            continue
        note = by_id[link]
        assert note["text"] == title, (key, note["text"], title)
        assert "ea-sr-only" in note["attrs"]["class"].split(), note
        used.append(link)
        found[key] = note["text"]
    assert sorted(used) == sorted(by_id), "a hidden reason nothing points at"
    return found


def described_page(node, tmp_path, steps=(), runner=None, **overrides):
    if runner is None:
        overrides.setdefault("model", inherit_model())
        page = run_page(node, tmp_path, "role_management", steps=list(steps), probe=DESCRIBED_PROBES, **overrides)
    else:
        page = runner(node, tmp_path, steps=list(steps), probe=DESCRIBED_PROBES, **overrides)
    assert page["errors"] == [], failures(page)
    return page


def test_a_shaded_box_is_described_by_the_cells_hover_text(node, tmp_path):
    page = described_page(node, tmp_path, [TAB_INDEXES])
    said = described(page)
    assert said == shading(page)
    assert said[("power", "webapp")] == "Matched by wildcard * on this role", "premise: a wildcard reason"
    page = described_page(node, tmp_path, [TAB_ROLES])
    assert described(page)[("admin", "user")] == "Inherited from imported role power"


def test_the_description_follows_the_boxs_own_tick(node, tmp_path):
    # power lists main and also gets it through user: unticked it is shaded, ticked it is not.
    steps = [TAB_INDEXES, {"uncheck": cellbox("power", "main")}]
    page = described_page(node, tmp_path, steps)
    assert described(page)[("power", "main")] == "Inherited from imported role user"
    page = described_page(node, tmp_path, steps + [{"check": cellbox("power", "main")}])
    assert ("power", "main") not in described(page)


def test_the_description_follows_an_import_ticked_in_the_same_row(node, tmp_path):
    # No redraw: ticking power re-shades site's row, where user now comes through it.
    steps = [TAB_ROLES, {"check": cellbox("site", "power")}]
    page = described_page(node, tmp_path, steps)
    assert described(page)[("site", "user")] == "Inherited from imported role power"
    page = described_page(node, tmp_path, steps + [{"uncheck": cellbox("site", "power")}])
    assert ("site", "user") not in described(page)


def test_the_description_follows_a_row_header_box(node, tmp_path):
    steps = [TAB_CAPS, {"check": 'tr[data-row="user"] .ea-select-row'}]
    ticked = described(described_page(node, tmp_path, steps))
    assert not [key for key in ticked if key[0] == "user"]
    # admin's row is re-shaded by the change to the role it imports through power.
    assert ticked[("admin", "spare_cap")] == "Inherited from imported role user (through power)"
    page = described_page(node, tmp_path, steps + [{"uncheck": 'tr[data-row="user"] .ea-select-row'}])
    assert ("admin", "spare_cap") not in described(page)


def test_a_staged_deletion_describes_its_locked_boxes_with_the_lock_reason(node, tmp_path):
    stage = [open_delete("analyst"), STAGE_DELETE]
    before = described(described_page(node, tmp_path, [TAB_ROLES], runner=delete_page))
    locked = "analyst is staged for deletion, so no role can import it."
    row = "analyst is staged for deletion."
    page = described_page(node, tmp_path, stage + [TAB_ROLES], runner=delete_page)
    said = described(page)
    assert said[("lead", "analyst")] == locked, "a ticked box that is locked says why too"
    assert said[("analyst", "user")] == row
    # A tick elsewhere in the row re-shades it in place: the lock reason stays.
    page = described_page(node, tmp_path, stage + [TAB_ROLES, {"check": cellbox("lead", "power")}],
                          runner=delete_page)
    assert described(page)[("lead", "analyst")] == locked
    page = described_page(node, tmp_path, stage + [{"click": ".ea-discard-delete"}, TAB_ROLES],
                          runner=delete_page)
    assert described(page) == before


def test_a_shaded_box_on_user_management_is_described_by_the_cells_hover_text(node, tmp_path):
    """The same gap on the sibling grid: which roles a user has through another role."""
    entries = login_users()
    for entry in entries:
        entry["content"]["roles"] = ["power"]
    roles = [{"name": "user", "content": {}}, {"name": "power", "content": {"imported_roles": ["user"]}}]
    model = users_core.build_model(entries, roles, ["search"],
                                   {"username": "admin", "capabilities": ["edit_user"], "roles": ["admin"]},
                                   now=LOGIN_NOW)
    name = entries[0]["name"]
    box = '.ea-cell input[data-user="%s"][data-item="user"]' % name
    editable = [user["name"] for user in model["users"] if user["editable"]]
    assert name in editable and len(editable) < len(entries), "premise: a read-only user too"
    assert [role["name"] for role in model["roles"]] == ["power", "user"], "premise: the second column is user"
    # Drawn, then `user` ticked by the first user's own box, their row box and the column's box: a ticked
    # box is not shaded and gives no reason, and every other one keeps its words.
    for steps, ticked in (([], []), ([{"check": box}], [name]),
                          ([{"check": 'tr[data-row="%s"] .ea-select-row' % name}], [name]),
                          ([{"check": ".ea-select-column", "nth": 1}], editable)):
        page = run_page(node, tmp_path, "user_management", model=model, steps=steps, probe=DESCRIBED_PROBES)
        assert page["errors"] == [], failures(page)
        expected = dict(((entry["name"], "user"), "Inherited from role power")
                        for entry in entries if entry["name"] not in ticked)
        # power is the last role of each user who can be changed, until a second one is ticked.
        for who in editable:
            if who not in ticked:
                expected[(who, "power")] = LAST_ROLE
        assert described(page, "data-user") == expected, steps


def test_an_entry_a_role_lists_and_also_inherits_stays_shaded_when_unticked(node, tmp_path):
    # power lists main and imports user, which lists it too: unticking it changes nothing.
    page = inherit_page(node, tmp_path, [TAB_INDEXES, {"uncheck": cellbox("power", "main")}])
    assert shading(page)[("power", "main")] == "Inherited from imported role user"
    assert ("power", "main") in changed(page)
    page = inherit_page(node, tmp_path, [TAB_INDEXES, {"uncheck": cellbox("power", "main")},
                                         {"check": cellbox("power", "main")}])
    assert ("power", "main") not in shading(page)
    assert ("power", "main") not in changed(page)


def test_unticking_a_wildcard_the_role_also_inherits_shades_it(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_INDEXES, {"uncheck": cellbox("admin", "*")}])
    assert shading(page)[("admin", "*")] == "Inherited from imported role power"


def test_the_default_attribute_follows_unticks_too(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_INDEXES, SHOW_DEFAULT, {"uncheck": cellbox("admin", "main")}])
    assert shading(page)[("admin", "main")] == "Inherited from imported role user (through power)"


def test_an_import_a_role_also_gets_through_another_stays_shaded_when_unticked(node, tmp_path):
    # ra imports rb and rc, and rb imports rc.
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"uncheck": cellbox("ra", "rc")}])
    assert shading(page)[("ra", "rc")] == "Inherited from imported role rb"


def test_ticking_an_import_shades_what_it_gives_at_once_and_on_the_other_tabs(node, tmp_path):
    steps = [TAB_ROLES, {"check": cellbox("site", "power")}]
    page = inherit_page(node, tmp_path, steps)
    assert shading(page)[("site", "user")] == "Inherited from imported role power"
    assert ("site", "power") not in shading(page), "a ticked box is not shaded"
    page = inherit_page(node, tmp_path, steps + [TAB_CAPS])
    caps = dict((item, reason) for (role, item), reason in shading(page).items() if role == "site")
    assert caps == {"schedule_search": "Inherited from imported role power",
                    "search": "Inherited from imported role user (through power)"}
    page = inherit_page(node, tmp_path, steps + [{"uncheck": cellbox("site", "power")}])
    assert not [k for k in shading(page) if k[0] == "site"]


def test_a_staged_new_role_shades_what_its_staged_import_gives(node, tmp_path):
    steps = NEW_ROLE_STEPS + [TAB_ROLES]
    assert not [k for k in shading(inherit_page(node, tmp_path, steps)) if k[0] == "splktest_x"], "premise"
    page = inherit_page(node, tmp_path, steps + [{"check": cellbox("splktest_x", "power")}])
    assert shading(page)[("splktest_x", "user")] == "Inherited from imported role power"
    page = inherit_page(node, tmp_path, steps + [{"check": cellbox("splktest_x", "power")}, TAB_CAPS])
    assert shading(page)[("splktest_x", "search")] == "Inherited from imported role user (through power)"


def test_ticking_a_capability_on_an_imported_role_shades_it_for_the_importers(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"check": cellbox("user", "spare_cap")}])
    assert shading(page)[("power", "spare_cap")] == "Inherited from imported role user"
    assert shading(page)[("admin", "spare_cap")] == "Inherited from imported role user (through power)"
    assert ("user", "spare_cap") not in shading(page)
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"check": cellbox("user", "spare_cap")},
                                         {"uncheck": cellbox("user", "spare_cap")}])
    assert not [k for k in shading(page) if k[1] == "spare_cap"]


def test_a_wildcard_ticked_on_a_role_shades_what_it_matches_there(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_INDEXES, {"check": cellbox("user", "web*")}])
    own = "Matched by wildcard web* on this role"
    assert shading(page)[("user", "web")] == own and shading(page)[("user", "webapp")] == own
    assert ("user", "web*") not in shading(page)
    # lead imports analyst, which imports user: web comes through the imported wildcard.
    assert shading(page)[("lead", "web")] == "Matched by wildcard web* inherited from imported role user (through analyst)"


def test_a_row_box_ticking_a_whole_role_shades_the_importers_once(node, tmp_path):
    steps = [TAB_CAPS, {"check": 'tr[data-row="user"] .ea-select-row'}]
    page = inherit_page(node, tmp_path, steps)
    columns = set(b["attrs"]["data-item"] for b in page["probes"][GRID_INPUTS])
    got = dict((item, reason) for (role, item), reason in shading(page).items() if role == "power")
    assert set(got) == columns - {"schedule_search"}, got


def test_discard_changes_puts_the_loaded_shading_back(node, tmp_path):
    loaded = shading(inherit_page(node, tmp_path, [TAB_ROLES]))
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("site", "power")}, {"click": ".ea-discard"}])
    assert shading(page) == loaded


def test_a_clone_of_a_role_whose_import_is_staged_for_deletion_shades_nothing_through_it(node, tmp_path):
    # lead imports analyst, which imports user. Deleting analyst means lead gets nothing through it.
    stage = [open_delete("analyst"), STAGE_DELETE]
    answers = {"get_answers": {APPS_URL: apps_answer()}}
    page = inherit_page(node, tmp_path, [TAB_ROLES], **answers)
    assert shading(page)[("lead", "user")] == "Inherited from imported role analyst", "premise"
    page = inherit_page(node, tmp_path, stage + [TAB_ROLES, {"click": '.ea-clone[data-role="lead"]'},
                                                 {"click": ".ea-new-role-stage"}], **answers)
    assert not [k for k in shading(page) if k[0] in ("lead_copy", "lead")], shading(page)


def test_a_cycle_and_an_import_of_an_unknown_role_draw_without_errors(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"uncheck": cellbox("cyc_a", "cyc_b")}, TAB_CAPS])
    assert [k for k in shading(page) if k[0] == "cyc_a"] == [], "cyc_a imports nothing real now, and has no caps"


def test_role_and_column_names_that_are_object_keys_do_not_poison_the_shading(node, tmp_path):
    class Hostile(InheritGateway):
        SPEC = InheritGateway.SPEC + [
            ("__proto__", [], ["search"], [], []),
            ("constructor", ["__proto__"], ["hasOwnProperty"], [], []),
        ]

        def list_capabilities(self):
            return InheritGateway.list_capabilities(self) + ["__proto__", "toString"]

    model = _ok(core.handle_request("GET", None, Hostile()))
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"uncheck": cellbox("constructor", "hasOwnProperty")},
                                         {"check": cellbox("__proto__", "toString")}], model=model)
    assert shading(page)[("constructor", "toString")] == "Inherited from imported role __proto__"
    assert shading(page)[("constructor", "search")] == "Inherited from imported role __proto__"
    assert ("constructor", "hasOwnProperty") not in shading(page), "its own list never held it"
    assert ("constructor", "__proto__") not in shading(page)


def test_a_csv_says_when_the_page_shades_cells_otherwise_because_of_a_change_on_another_tab(node, tmp_path):
    # Review of item 230: an import staged on the Inheritance tab shades site's capabilities on the
    # page, but the file holds what is saved, and leftOutCount counts only the exported attribute.
    export = {"click": ".ea-export"}
    note = "2 cell(s) were shaded differently on the page because of unsaved changes elsewhere"
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("site", "power")}, TAB_CAPS, export])
    rows = dict((row[0], row) for row in csv_rows(page["downloads"][0]))
    heads = rows["role"]
    assert rows["site"][heads.index("schedule_search")] == "", "the file holds what is saved"
    assert note in page["root_text"], page["root_text"]
    assert "unsaved change(s) were left out" not in page["root_text"]
    # Nothing staged, or inheritance left out of the file: nothing to say.
    page = inherit_page(node, tmp_path, [TAB_CAPS, export])
    assert "shaded differently" not in page["root_text"]
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("site", "power")}, TAB_CAPS,
                                         {"uncheck": "#ea-export-inherit"}, export])
    assert "shaded differently" not in page["root_text"]
    # A deletion staged elsewhere: lead stops getting analyst_cap and search through analyst.
    answers = {"get_answers": {APPS_URL: apps_answer()}}
    page = inherit_page(node, tmp_path, [open_delete("analyst"), STAGE_DELETE, TAB_CAPS,
                                         {"fill": ".ea-role-filter", "value": "lead"}, export], **answers)
    assert "2 cell(s) were shaded differently" in page["root_text"], page["root_text"]


def large_gateway(side):
    """``side`` roles and ``side`` capabilities: imports chained in tens, and each role holds a quarter of
    the columns, so that a role's own and inherited lists grow with the grid as its rows and columns do."""
    def held(number):
        return ["cap%03d" % n for n in range(number % 2, side, 4)]

    class Large(RolesGateway):
        def list_roles(self):
            out = []
            for number in range(side):
                imports = ["role%03d" % (number - 1)] if number % 10 else []
                below = range(number - number % 10, number)
                out.append({"name": "role%03d" % number, "content": {
                    "imported_roles": imports, "capabilities": held(number),
                    "imported_capabilities": sorted(set(cap for other in below for cap in held(other)))}})
            return out

        def list_capabilities(self):
            return ["cap%03d" % n for n in range(side)]

        def default_role_names(self):
            return set()
    return Large()


def blocks_run(node, tmp_path, monkeypatch, side, ticks):
    """How much code ran while a ``side`` x ``side`` grid drew and was ticked: the blocks V8 counted in the
    page scripts, and in the harness, whose stand-in does the DOM's work. Each tick is one box of role000,
    whose row and nine importers are shaded again, and one column's header box, after which every row is."""
    work = tmp_path / ("%d-%d" % (side, ticks))
    work.mkdir()
    monkeypatch.setenv("NODE_V8_COVERAGE", str(work / "coverage"))
    model = _ok(core.handle_request("GET", None, large_gateway(side)))
    # No role holds these columns as loaded (cap002, cap006... and cap003, cap007...).
    steps = [TAB_CAPS]
    for n in range(ticks):
        steps += [{"check": cellbox("role000", "cap%03d" % (4 * n + 2))},
                  {"check": 'input.ea-select-column[data-col-index="%d"]' % (4 * n + 3)}]
    page = inherit_page(node, work, steps, model=model)
    # The shade shows that role000's ticks reached an importing row, the count that the header's reached all rows.
    named = "Inherited from imported role role000 (through role008)"
    assert shading(page).get(("role009", "cap002")) == (named if ticks else None)
    column = [box["checked"] for box in page["probes"][GRID_INPUTS] if box["attrs"]["data-item"] == "cap003"]
    assert column == [bool(ticks)] * side
    blocks = collections.Counter()
    for path in (work / "coverage").glob("*.json"):
        for script in json.loads(path.read_text())["result"]:
            name = script["url"].rsplit("/", 1)[-1]
            if name.startswith("easyadmin_"):
                who = "harness" if name == os.path.basename(HARNESS) else "page scripts"
                blocks[who] += sum(part["count"] for function in script["functions"] for part in function["ranges"])
    return blocks


def test_a_large_grid_with_chained_imports_does_work_in_proportion_to_its_cells(node, tmp_path, monkeypatch):
    # Counted, not timed: a time limit here went red on a busy host (#420), and the counts do not change
    # with the load. Twice the side is four times the cells: work in proportion to them grows about
    # fourfold (at most 4.4 when written), and a part that grows faster pushes that towards eight or
    # sixteen. Quadratic slowdowns put into the page script gave 5.2 to 6.7, so keep the 5 close. A loop
    # inside a built-in such as indexOf is not counted.
    small, large = [[blocks_run(node, tmp_path, monkeypatch, side, ticks) for ticks in (0, 5)]
                    for side in (40, 80)]
    for who in ("page scripts", "harness"):
        for what, before, after in (("drawing", small[0][who], large[0][who]),
                                    ("ticking", small[1][who] - small[0][who], large[1][who] - large[0][who])):
            assert before > 0, "premise: V8 counted the %s while %s" % (who, what)
            assert after < 5 * before, "%s, %s: %.1f times the work for 4 times the cells" % (
                who, what, after / before)


# ---------------------------------------- the imported role a reason names (item 426)

class NamingGateway(InheritGateway):
    """Import graphs where the order matters: several roles list an entry, one is reached two ways,
    the names are digits (which a JavaScript object's keys would put first) and the lists are not in
    name order as sent."""

    SPEC = [
        ("top", ["mid", "10"], [], [], []),
        ("mid", ["7", "zed"], [], [], []),
        ("10", ["2"], [], [], []),
        ("zed", [], ["rc_cap"], ["web*"], []),
        ("7", [], ["rc_cap", "search"], ["web*", "main"], []),
        ("2", [], ["rc_cap", "search"], ["w*"], ["main"]),
        ("extra", [], ["search", "spare_cap"], ["*"], []),
        ("lone", [], [], [], []),
        # No role imports it as loaded. Its name sorts before the others, so an import of it staged on
        # the page is not last once saved.
        ("1", ["7"], ["search"], ["main", "web*"], []),
    ]


def server_shading(model, tab_index, field, page):
    """{(role, item): reason} the server gives for the cells the page draws."""
    shown = set(box["attrs"]["data-item"] for box in page["probes"][GRID_INPUTS])
    cells = model["tabs"][tab_index]["cells"]
    return dict(((role, item), why) for role, fields in cells.items()
                for item, why in fields[field]["effective"].items() if item in shown)


def naming_model(spec=None):
    gateway = type("Naming", (NamingGateway,), {"SPEC": spec or NamingGateway.SPEC})
    return _ok(core.handle_request("GET", None, gateway()))


@pytest.mark.parametrize("tab_index,field", [(0, "srchIndexesAllowed"), (0, "srchIndexesDefault"),
                                             (1, "capabilities"), (2, "imported_roles")])
def test_the_page_names_the_role_the_server_names_when_nothing_is_staged(node, tmp_path, tab_index, field):
    model = naming_model()
    steps = [{"click": ".ea-tab", "nth": tab_index}]
    if field == "srchIndexesDefault":
        steps.append(SHOW_DEFAULT)
    page = inherit_page(node, tmp_path, steps, model=model)
    expected = server_shading(model, tab_index, field, page)
    assert expected, "premise: something is shaded"
    assert shading(page) == expected


def test_the_names_chosen_over_a_graph_with_several_routes(node, tmp_path):
    # What the parity test above compares, spelled out: direct imports first, then the walk's order
    # (last import first), whatever the role names look like.
    page = inherit_page(node, tmp_path, [TAB_CAPS], model=naming_model())
    got = shading(page)
    assert got[("top", "rc_cap")] == "Inherited from imported role zed (through mid) and 2 others"
    assert got[("top", "search")] == "Inherited from imported role 7 (through mid) and 1 other"
    assert got[("mid", "rc_cap")] == "Inherited from imported role 7 and 1 other"


def check_a_staged_import(node, tmp_path, who, added, tab_index, field):
    # Saved, splunkd holds the role's imports in name order: the added one need not be last in it.
    def stored(extra):
        return naming_model([(name, sorted(imports + extra.get(name, [])), caps, allowed, default)
                             for name, imports, caps, allowed, default in NamingGateway.SPEC])

    saved, after = stored({}), stored({who: [added]})
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox(who, added)},
                                         {"click": ".ea-tab", "nth": tab_index}], model=saved)
    expected = server_shading(after, tab_index, field, page)
    assert any(role == who for role, _item in expected), "premise: the import gives the role something"
    assert shading(page) == expected


@pytest.mark.parametrize("who,added", [("top", "extra"), ("top", "1"), ("mid", "1"), ("10", "1"),
                                       ("lone", "top")])
@pytest.mark.parametrize("tab_index,field", [(0, "srchIndexesAllowed"), (1, "capabilities")])
def test_a_staged_import_names_what_the_server_names_after_save(node, tmp_path, who, added, tab_index, field):
    check_a_staged_import(node, tmp_path, who, added, tab_index, field)


# Its own cases: mid gets nothing new on the Inheritance tab from 1, which imports only what mid does.
@pytest.mark.parametrize("who,added", [("top", "1"), ("mid", "10"), ("10", "1"), ("lone", "top")])
def test_a_staged_import_is_explained_on_the_inheritance_tab_as_after_save(node, tmp_path, who, added):
    check_a_staged_import(node, tmp_path, who, added, 2, "imported_roles")


def test_a_staged_tick_and_untick_change_the_role_and_count_named(node, tmp_path):
    model = naming_model()
    before = shading(inherit_page(node, tmp_path, [TAB_CAPS], model=model))
    assert before[("10", "search")] == "Inherited from imported role 2", "premise"
    assert before[("top", "search")] == "Inherited from imported role 7 (through mid) and 1 other", "premise"
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"uncheck": cellbox("7", "search")}], model=model)
    assert shading(page)[("top", "search")] == "Inherited from imported role 2 (through 10)"
    assert ("mid", "search") not in shading(page)
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"check": cellbox("zed", "search")}], model=model)
    assert shading(page)[("top", "search")] == "Inherited from imported role zed (through mid) and 2 others"
    assert shading(page)[("mid", "search")] == "Inherited from imported role 7 and 1 other"


@pytest.mark.parametrize("role,caps,steps", [
    ("zed", ["rc_cap", "search"], [{"check": cellbox("zed", "search")}]),
    ("7", ["rc_cap"], [{"uncheck": cellbox("7", "search")}]),
    ("7", None, [{"click": '.ea-delete[data-role="7"]'}, STAGE_DELETE]),
], ids=["tick", "untick", "deletion"])
def test_a_staged_tick_or_deletion_names_what_the_server_names_after_save(node, tmp_path, role, caps, steps):
    # Saved: the role holds `caps`, or is gone, from the roles' imports too.
    after = naming_model([(name, [other for other in imports if caps is not None or other != role],
                           caps if name == role else held, allowed, default)
                          for name, imports, held, allowed, default in NamingGateway.SPEC
                          if caps is not None or name != role])
    page = inherit_page(node, tmp_path, [TAB_CAPS] + steps + [TAB_CAPS], model=naming_model(),
                        get_answers={APPS_URL: apps_answer()})
    expected = server_shading(after, 1, "capabilities", page)
    assert expected, "premise: something is shaded"
    drawn = shading(page)
    if caps is None:
        drawn = dict((key, why) for key, why in drawn.items() if key[0] != role)  # its row is still shown
    assert drawn == expected


# low is imported by mid and by other, both imports of top.
TWO_IMPORTERS = [("top", ["mid", "other"], [], [], []), ("mid", ["low"], [], [], []),
                 ("other", ["low"], [], [], []), ("low", [], [], [], [])]


@pytest.mark.parametrize("steps,unticked,gone,named", [
    ([TAB_ROLES, {"uncheck": cellbox("mid", "low")}], ("mid", "low"), None, "other"),
    ([{"click": '.ea-delete[data-role="mid"]'}, STAGE_DELETE, TAB_ROLES], None, "mid", "other"),
    ([TAB_ROLES, {"uncheck": cellbox("mid", "low")}, {"uncheck": cellbox("other", "low")}], None, None, None),
], ids=["untick", "deletion", "no-importer-left"])
def test_a_staged_untick_or_deletion_changes_which_importer_the_inheritance_tab_names(
        node, tmp_path, steps, unticked, gone, named):
    saved = naming_model(TWO_IMPORTERS)
    loaded = shading(inherit_page(node, tmp_path, [TAB_ROLES], model=saved))
    assert loaded[("top", "low")] == "Inherited from imported role mid and 1 other", "premise"
    page = inherit_page(node, tmp_path, steps, model=saved, get_answers={APPS_URL: apps_answer()})
    drawn = shading(page)
    if named is None:
        assert ("top", "low") not in drawn, "unticked on every role the reason named: no longer shaded"
        return
    assert drawn[("top", "low")] == "Inherited from imported role " + named
    after = naming_model([(name, [other for other in imports if other != gone and (name, other) != unticked],
                           caps, allowed, default)
                          for name, imports, caps, allowed, default in TWO_IMPORTERS if name != gone])
    expected = server_shading(after, 2, "imported_roles", page)
    assert dict((key, why) for key, why in drawn.items() if key[0] != gone) == expected


def test_no_cell_of_a_role_staged_for_deletion_is_shaded_on_the_inheritance_tab(node, tmp_path):
    saved = naming_model()
    loaded = shading(inherit_page(node, tmp_path, [TAB_ROLES], model=saved))
    assert any(item == "7" for _role, item in loaded), "premise: the column is shaded as loaded"
    stage = [{"click": '.ea-delete[data-role="7"]'}, STAGE_DELETE, TAB_ROLES]
    page = inherit_page(node, tmp_path, stage, model=saved, get_answers={APPS_URL: apps_answer()})
    assert [key for key in shading(page) if key[1] == "7"] == []


# lead has analyst and side; user is imported by power (through analyst) and by other (through side).
ROUTED = [("lead", ["analyst", "side"], [], [], []), ("analyst", ["power"], [], [], []),
          ("power", ["user"], [], [], []), ("side", ["other"], [], [], []), ("other", ["user"], [], [], []),
          ("user", [], [], [], [])]
ROUTED_WHY = "Inherited from imported role power (through analyst) and 1 other"


def test_an_inheritance_tab_reason_is_the_same_on_hover_above_the_grid_and_to_a_screen_reader(node, tmp_path):
    page = run_page(node, tmp_path, "role_management", model=naming_model(ROUTED),
                    steps=[TAB_ROLES, {"focus": cellbox("lead", "user")}],
                    probe=DESCRIBED_PROBES + REASON_PROBES)
    assert page["errors"] == [], failures(page)
    assert described(page)[("lead", "user")] == ROUTED_WHY == shading(page)[("lead", "user")]
    assert reason_line(page) == ("lead / user:", ROUTED_WHY)


def test_a_user_management_reason_is_the_same_on_hover_above_the_grid_and_to_a_screen_reader(node, tmp_path):
    entries = login_users()
    for entry in entries:
        entry["content"]["roles"] = ["side", "analyst"]   # not in name order, as Splunk may send them
    listed = [{"name": name, "content": {"imported_roles": imports}}
              for name, imports, _caps, _allowed, _default in ROUTED if name != "lead"]
    model = users_core.build_model(entries, listed, ["search"],
                                   {"username": "admin", "capabilities": ["edit_user"], "roles": ["admin"]},
                                   now=LOGIN_NOW)
    name = entries[0]["name"]
    page = run_page(node, tmp_path, "user_management", model=model, steps=[{"focus": userbox(name, "user")}],
                    probe=DESCRIBED_PROBES + REASON_PROBES)
    assert page["errors"] == [], failures(page)
    # described() also checks that the description is the cell's hover text.
    assert described(page, "data-user")[(name, "user")] == ROUTED_WHY
    assert reason_line(page) == (name + " / user:", ROUTED_WHY)


def test_how_user_management_works_says_a_reason_names_the_importing_role(node, tmp_path):
    _name, model = inherited_users_model()
    page = run_page(node, tmp_path, "user_management", model=model)
    assert page["errors"] == [], failures(page)
    assert "Hover the cell for the reason, which names the role that imports it;" in page["root_text"]


@pytest.mark.parametrize("imports,held,steps,why", [
    ([], ["search"], [TAB_ROLES, {"check": cellbox("mid", "low")}], "low (through mid)"),
    (["low"], [], [{"check": cellbox("mid", "search")}], "low (through mid)"),
], ids=["import", "tick"])
def test_a_capability_the_middle_role_will_also_import_is_named_on_the_imported_role(
        node, tmp_path, imports, held, steps, why):
    # Saved, splunkd lists the capability on low alone, though mid has it set as well.
    def spec(mid_imports, mid_caps):
        return [("top", ["mid"], [], [], []), ("mid", mid_imports, mid_caps, ["main"], []),
                ("low", [], ["search"], ["main"], [])]

    after = naming_model(spec(["low"], ["search"]))
    page = inherit_page(node, tmp_path, [TAB_CAPS] + steps + [TAB_CAPS], model=naming_model(spec(imports, held)))
    assert shading(page)[("top", "search")] == "Inherited from imported role " + why
    assert after["tabs"][1]["cells"]["top"]["capabilities"]["effective"]["search"] == shading(page)[("top", "search")]


def test_with_nothing_staged_the_page_does_not_apply_the_listing_rule_to_what_the_server_sent(node, tmp_path):
    # A Splunk that listed the capability on both roles: the page says the server's words, count included.
    class Both(RolesGateway):
        def list_roles(self):
            rows = [("top", ["mid"], [], ["search"]), ("mid", ["low"], ["search"], ["search"]),
                    ("low", [], ["search"], [])]
            return [{"name": name, "content": {"imported_roles": imports, "capabilities": held,
                                               "imported_capabilities": inherited}}
                    for name, imports, held, inherited in rows]

    model = _ok(core.handle_request("GET", None, Both()))
    page = inherit_page(node, tmp_path, [TAB_CAPS], model=model)
    assert shading(page)[("top", "search")] == "Inherited from imported role mid and 1 other"
    assert shading(page) == server_shading(model, 1, "capabilities", page)


def test_an_index_the_middle_role_also_imports_is_still_counted_on_both(node, tmp_path):
    # Unlike a capability, splunkd lists an index entry on every role that has it.
    spec = [("top", ["mid"], [], [], []), ("mid", [], [], ["main"], []), ("low", [], [], ["main"], [])]
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("mid", "low")}, TAB_INDEXES],
                        model=naming_model(spec))
    assert shading(page)[("top", "main")] == "Inherited from imported role mid and 1 other"


def test_a_staged_import_cycle_does_not_unshade_what_both_roles_list(node, tmp_path):
    spec = [("top", ["mid"], [], [], []), ("mid", ["low"], ["search"], [], []), ("low", [], [], [], [])]
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("low", "mid")}, TAB_CAPS,
                                         {"check": cellbox("low", "search")}], model=naming_model(spec))
    assert shading(page)[("top", "search")] == "Inherited from imported role mid and 1 other"


def test_a_staged_import_is_placed_by_code_point_as_splunk_will_keep_it(node, tmp_path):
    # JavaScript's own order, by UTF-16 unit, would put the second name first.
    wide, beyond = "\uff41", "\U0001d41a"
    spec = [("top", [beyond], [], [], []), (wide, [], ["search"], [], []), (beyond, [], ["search"], [], [])]
    page = inherit_page(node, tmp_path, [TAB_ROLES, {"check": cellbox("top", wide)}, TAB_CAPS],
                        model=naming_model(spec))
    assert shading(page)[("top", "search")] == "Inherited from imported role %s and 1 other" % wide


def test_a_list_with_nothing_staged_keeps_the_order_the_server_sent(node, tmp_path):
    # top's imports are sent as mid, 10: a tick of one of its capabilities does not re-order them.
    model = naming_model()
    before = shading(inherit_page(node, tmp_path, [TAB_CAPS], model=model))
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"check": cellbox("top", "spare_cap")}], model=model)
    drawn = shading(page)
    assert drawn[("top", "rc_cap")] == before[("top", "rc_cap")]
    assert drawn[("top", "search")] == before[("top", "search")]


def test_how_this_page_works_says_a_reason_names_the_imported_role(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_CAPS])
    assert "Hover the cell for the reason, which names any imported role it comes from;" in page["root_text"]


def test_a_staged_new_role_names_the_role_its_import_gets_it_from(node, tmp_path):
    steps = NEW_ROLE_STEPS + [TAB_ROLES, {"check": cellbox("splktest_x", "mid")}, TAB_CAPS]
    page = inherit_page(node, tmp_path, steps, model=naming_model())
    assert shading(page)[("splktest_x", "search")] == "Inherited from imported role 7 (through mid)"


def test_a_staged_new_role_is_explained_on_the_inheritance_tab_as_after_save(node, tmp_path):
    steps = NEW_ROLE_STEPS + [TAB_ROLES, {"check": cellbox("splktest_x", "top")}]
    page = inherit_page(node, tmp_path, steps, model=naming_model())
    after = naming_model(NamingGateway.SPEC + [("splktest_x", ["top"], [], [], [])])

    def its_row(shaded):
        return dict((key, why) for key, why in shaded.items() if key[0] == "splktest_x")

    expected = its_row(server_shading(after, 2, "imported_roles", page))
    assert expected, "premise: the import gives the new role something"
    assert its_row(shading(page)) == expected


def test_a_staged_deletion_changes_the_role_and_count_named(node, tmp_path):
    stage = [{"click": '.ea-delete[data-role="7"]'}, STAGE_DELETE, TAB_CAPS]
    page = inherit_page(node, tmp_path, stage, model=naming_model(),
                        get_answers={APPS_URL: apps_answer()})
    assert shading(page)[("top", "search")] == "Inherited from imported role 2 (through 10)"
    assert shading(page)[("top", "rc_cap")] == "Inherited from imported role zed (through mid) and 1 other"


def test_a_routed_and_counted_reason_is_the_same_on_hover_above_the_grid_and_to_a_screen_reader(node, tmp_path):
    box = cellbox("top", "rc_cap")
    page = run_page(node, tmp_path, "role_management", model=naming_model(), steps=[TAB_CAPS, {"focus": box}],
                    probe=DESCRIBED_PROBES + REASON_PROBES)
    assert page["errors"] == [], failures(page)
    why = "Inherited from imported role zed (through mid) and 2 others"
    assert described(page)[("top", "rc_cap")] == why == shading(page)[("top", "rc_cap")]
    assert reason_line(page) == ("top / rc_cap:", why)


def test_the_csv_still_marks_an_inherited_cell_with_i_alone(node, tmp_path):
    page = inherit_page(node, tmp_path, [TAB_CAPS, {"click": ".ea-export"}], model=naming_model())
    rows = dict((row[0], row) for row in csv_rows(page["downloads"][0]))
    assert rows["top"][rows["role"].index("rc_cap")] == "I"


# ---------------------------------------------------- index management (item 199)

WEB_HOT = 'input.ea-setting-input[data-index="web"][data-field="maxHotBuckets"]'
WEB_KEEP = 'input.ea-setting-input[data-index="web"][data-field="frozenTimePeriodInSecs"]'


def type_value(selector, value):
    return {"fill": selector, "value": value, "change": True}


def indexes_page(node, tmp_path, steps, **extra):
    page = run_page(node, tmp_path, "index_management", steps=steps, **extra)
    assert page["errors"] == [], failures(page)
    return page


def save_label(page, probe_selector=".ea-save"):
    return [e["text"] for e in page["probes"][probe_selector]]


def test_the_index_table_hides_internal_indexes_until_the_box_is_unticked(node, tmp_path):
    page = indexes_page(node, tmp_path, [])
    assert "web" in page["root_text"] and "_internal" not in page["root_text"]
    assert "1 internal index is hidden." in page["root_text"]
    page = indexes_page(node, tmp_path, [{"uncheck": ".ea-hide-internal"}])
    assert "_internal" in page["root_text"] and "hidden." not in page["root_text"]


def test_a_typed_value_is_staged_counted_and_sent_with_the_value_it_replaces(node, tmp_path):
    steps = [type_value(WEB_HOT, "5"), {"click": ".ea-save"}, {"click": ".ea-review-apply"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-save"])
    assert posted(page) == [{"changes": [{"index": "web", "field": "maxHotBuckets", "value": "5", "previous": "3"}]}]
    staged = indexes_page(node, tmp_path, [type_value(WEB_HOT, "5")], probe=[".ea-save"])
    assert save_label(staged) == ["Save 1 change(s)"]


def test_typing_the_loaded_value_back_unstages_it(node, tmp_path):
    page = indexes_page(node, tmp_path, [type_value(WEB_HOT, "5"), type_value(WEB_HOT, "3")], probe=[".ea-save"])
    assert save_label(page) == ["Save changes"]


@pytest.mark.parametrize("value, reason", [
    ("abc", "Not a valid value."),
    ("-1", "Cannot be negative."),
    ("0", "Must be at least 1."),
    ("9007199254740992", "Too large to save."),
])
def test_a_bad_value_is_told_why_and_blocks_save(node, tmp_path, value, reason):
    page = indexes_page(node, tmp_path, [type_value(WEB_HOT, value)], probe=[".ea-save", ".ea-setting-problem"])
    problems = [e["text"] for e in page["probes"][".ea-setting-problem"]]
    assert len(problems) == 1 and problems[0].startswith(reason), problems
    assert page["probes"][".ea-save"][0]["disabled"]
    # Nothing was staged, so nothing can be sent.
    assert save_label(page) == ["Save changes"]


def test_a_value_with_a_leading_zero_is_sent_without_it(node, tmp_path):
    page = indexes_page(node, tmp_path, [type_value(WEB_HOT, "007"), {"click": ".ea-save"}, {"click": ".ea-review-apply"}])
    assert posted(page)[0]["changes"][0]["value"] == "7"


def test_the_words_splunkd_takes_are_accepted(node, tmp_path):
    steps = [type_value('input.ea-setting-input[data-index="web"][data-field="maxDataSize"]', "auto_high_volume"),
             {"click": ".ea-save"}, {"click": ".ea-review-apply"}]
    page = indexes_page(node, tmp_path, steps)
    assert posted(page)[0]["changes"] == [
        {"index": "web", "field": "maxDataSize", "value": "auto_high_volume", "previous": "auto"}]


def test_the_review_warns_when_a_change_lowers_retention_and_not_when_it_raises_it(node, tmp_path):
    lower = indexes_page(node, tmp_path, [type_value(WEB_KEEP, "100"), {"click": ".ea-save"}])
    assert "Lower than now: Splunk may freeze older data at its next check, and freezing deletes it " \
           "unless the index has a frozen archive." in lower["root_text"]
    assert posted(lower) == []   # the review is only open: nothing is sent
    higher = indexes_page(node, tmp_path, [type_value(WEB_KEEP, "999999999"), {"click": ".ea-save"}])
    assert "Lower than now" not in higher["root_text"]
    assert "188697600" in higher["root_text"] and "999999999" in higher["root_text"]


def test_a_limit_set_where_there_was_none_counts_as_lowering(node, tmp_path):
    cold = 'input.ea-setting-input[data-index="web"][data-field="coldPath.maxDataSizeMB"]'
    page = indexes_page(node, tmp_path, [type_value(cold, "100"), {"click": ".ea-save"}])
    assert "Lower than now" in page["root_text"]


def test_the_home_limit_carries_no_freeze_warning(node, tmp_path):
    # A home limit moves the oldest buckets to cold; only retention, total and cold size freeze data.
    home = 'input.ea-setting-input[data-index="web"][data-field="homePath.maxDataSizeMB"]'
    page = indexes_page(node, tmp_path, [type_value(home, "100"), {"click": ".ea-save"}])
    assert "Apply 1 change(s) to 1 index(es)?" in page["root_text"]
    assert "Lower than now" not in page["root_text"]


def test_a_failed_reload_after_a_save_still_says_the_save_happened(node, tmp_path):
    reply = {"results": [{"index": "web", "status": "updated", "message": ""}], "updated": 1, "unchanged": 0, "failed": 0}
    steps = [type_value(WEB_HOT, "5"), {"click": ".ea-save"}, {"click": ".ea-review-apply"}]
    page = indexes_page(node, tmp_path, steps, post_answer=reply, later_status=500)
    assert "Updated 1 index(es)." in page["root_text"]
    assert "could not be read again, so the table may show values from before the save" in page["root_text"]


def test_a_refused_index_stays_staged_and_the_message_says_why(node, tmp_path):
    reply = {"results": [{"index": "web", "status": "error", "message": "Changed elsewhere since the page loaded: maxHotBuckets. Reload and try again."}],
             "updated": 0, "unchanged": 0, "failed": 1}
    page = indexes_page(node, tmp_path, [type_value(WEB_HOT, "5"), {"click": ".ea-save"}, {"click": ".ea-review-apply"}],
                        post_answer=reply, probe=[".ea-save"])
    assert "web: Changed elsewhere since the page loaded: maxHotBuckets." in page["root_text"]
    assert "0 index(es); 1 could not be updated and still show as unsaved" in page["root_text"].replace("Updated ", "")


def test_a_caller_without_the_capability_sees_the_page_read_only(node, tmp_path):
    class ReadOnly(IndexesGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}
    model = _ok(indexes_core.handle_request("GET", None, ReadOnly()))
    page = indexes_page(node, tmp_path, [], model=model, probe=[WEB_HOT, ".ea-save"])
    assert "You can see indexes but not change them: your roles do not have the indexes_edit capability." in page["root_text"]
    assert page["probes"][WEB_HOT][0]["disabled"]
    assert page["probes"][".ea-save"] == []


def test_a_first_load_that_fails_says_why_and_offers_to_try_again(node, tmp_path):
    # The help test covers this for the tabbed pages; this page has no former help sentences.
    page = indexes_page(node, tmp_path, [], endpoint_status=404, probe=[".ea-retry"])
    assert "The Easy Admin endpoint was not found." in page["root_text"]
    assert "Loading" not in page["root_text"] and "web" not in page["root_text"]
    assert [e["text"] for e in page["probes"][".ea-retry"]] == ["Try again"]
    again = indexes_page(node, tmp_path, [{"click": ".ea-retry"}], endpoint_status=404)
    assert [r["url"] for r in again["requests"]].count(PAGES["index_management"][0]) == 2


def test_a_save_splunk_could_not_check_afterwards_is_reported_as_saved_with_the_note(node, tmp_path):
    note = ("Saved, but Splunk could not be asked for the new value to check it (splunkd returned HTTP 503). "
            "Reload to see what Splunk holds.")
    reply = {"results": [{"index": "web", "status": "updated", "message": note}],
             "updated": 1, "unchanged": 0, "failed": 0}
    steps = [type_value(WEB_HOT, "5"), {"click": ".ea-save"}, {"click": ".ea-review-apply"}]
    page = indexes_page(node, tmp_path, steps, post_answer=reply, probe=[".ea-message"])
    assert "Updated 1 index(es)." in page["root_text"]
    assert "web: " + note in page["root_text"]
    assert "could not be updated" not in page["root_text"]


def test_the_export_message_quotes_the_filter(node, tmp_path):
    steps = [{"fill": ".ea-filter", "value": "we"}, {"click": "button.ea-export"}]
    page = indexes_page(node, tmp_path, steps)
    assert 'Only the indexes matching "we" were exported.' in page["root_text"], page["root_text"]


def test_the_editable_settings_come_straight_after_the_index_name(node, tmp_path):
    page = indexes_page(node, tmp_path, [], probe=["thead th"])
    heads = [e["text"] for e in page["probes"]["thead th"]]
    # The tick column comes first (item 280), then the name, then the six settings.
    assert heads[0] == "" and heads[1] == "Index"
    assert [h.startswith(f["label"]) for h, f in zip(heads[2:8], indexes_model()["fields"])] == [True] * 6, heads
    assert heads[8].startswith("Type") and heads[-1].startswith("Cold path"), heads


# ---------------------------------------------------- create and clone indexes (item 200)

NEW_INDEX = {"click": ".ea-new-index-open"}
INDEX_NAME = ".ea-new-index-name"
STAGE_INDEX = ".ea-new-index-stage"


def new_index_steps(name="splktest_x"):
    return [NEW_INDEX, {"fill": INDEX_NAME, "value": name}, {"click": STAGE_INDEX}]


def created_reply(*names, **extra):
    reply = {"results": [{"index": n, "status": "created", "created": True, "message": ""} for n in names],
             "created": len(names), "updated": 0, "unchanged": 0, "failed": 0}
    reply.update(extra)
    return reply


def test_new_index_opens_a_form_and_staging_puts_a_badged_row_first(node, tmp_path):
    page = indexes_page(node, tmp_path, [NEW_INDEX], probe=[".ea-new-index", ".ea-new-index-type option",
                                                              ".ea-new-index-app option", STAGE_INDEX])
    assert [e["text"] for e in page["probes"][".ea-new-index-type option"]] == ["Events", "Metrics"]
    assert [e["text"] for e in page["probes"][".ea-new-index-app option"]] == ["Easy Admin (easyadmin)",
                                                                             "Search & Reporting (search)"]
    assert page["probes"][STAGE_INDEX][0]["disabled"], "Stage waits for a name"
    page = indexes_page(node, tmp_path, new_index_steps(), probe=["tbody tr th .ea-user-name", ".ea-badge-new",
                                                                 ".ea-save", ".ea-new-index"])
    assert [e["text"] for e in page["probes"]["tbody tr th .ea-user-name"]][:2] == ["splktest_x", "web"]
    assert [e["text"] for e in page["probes"][".ea-badge-new"]] == ["new"]
    assert page["probes"][".ea-new-index"] == [], "the form closes"
    assert [e["text"] for e in page["probes"][".ea-save"]] == ["Save 1 change(s)"]
    assert 'Staged a new index "splktest_x". Save to create it.' in page["root_text"]


def test_a_new_index_is_saved_as_a_create_with_its_type_app_and_settings(node, tmp_path):
    steps = [NEW_INDEX, {"fill": INDEX_NAME, "value": "splktest_m"},
             {"fill": ".ea-new-index-type", "value": "metric", "change": True},
             {"fill": ".ea-new-index-app", "value": "easyadmin", "change": True}, {"click": STAGE_INDEX},
             type_value('input.ea-setting-input[data-index="splktest_m"][data-field="maxHotBuckets"]', "007")] + SAVE
    page = indexes_page(node, tmp_path, steps, post_answer=created_reply("splktest_m"))
    assert posted(page) == [{"changes": [], "new_indexes": [
        {"name": "splktest_m", "datatype": "metric", "app": "easyadmin", "clone_of": None,
         "values": {"maxHotBuckets": "7"}}]}]
    assert "Created 1 index(es)." in page["root_text"]
    assert "Updated" not in page["root_text"]


def test_a_new_index_defaults_to_events_in_search_with_no_settings_sent(node, tmp_path):
    page = indexes_page(node, tmp_path, new_index_steps() + SAVE, post_answer=created_reply("splktest_x"))
    assert posted(page)[0]["new_indexes"] == [
        {"name": "splktest_x", "datatype": "event", "app": "search", "clone_of": None, "values": {}}]


@pytest.mark.parametrize("name, sentence", [
    ("Main", "Use lower case: Splunk refuses capitals in index names."),
    ("_x", 'Start with a lower-case letter or a digit: names starting with "_" or "-" are Splunk\'s own.'),
    ("-x", 'Start with a lower-case letter or a digit'),
    ("x.y", 'Use lower-case letters, digits, "_" and "-" only.'),
    ("x y", 'Use lower-case letters, digits, "_" and "-" only.'),
    ("default", '"default" is reserved by Splunk and cannot name an index.'),
    ("kvstore", '"kvstore" is reserved by Splunk and cannot name an index.'),
    ("web", 'An index named "web" already exists.'),
    ("a" * 101, "An index name can be at most 100 characters."),
])
def test_a_bad_index_name_is_told_why_as_it_is_typed_and_cannot_be_staged(node, tmp_path, name, sentence):
    page = indexes_page(node, tmp_path, [NEW_INDEX, {"fill": INDEX_NAME, "value": name}],
                        probe=[".ea-new-index-note", STAGE_INDEX, INDEX_NAME])
    assert page["probes"][".ea-new-index-note"][0]["text"].startswith(sentence)
    assert page["probes"][STAGE_INDEX][0]["disabled"]
    assert page["probes"][INDEX_NAME][0]["attrs"]["aria-invalid"] == "true"
    page = indexes_page(node, tmp_path, [NEW_INDEX, {"fill": INDEX_NAME, "value": name}, {"click": STAGE_INDEX}])
    assert posted(page) == [] and ".ea-badge-new" not in page["root_text"]


def test_an_index_name_already_staged_is_refused_in_words(node, tmp_path):
    steps = new_index_steps() + [NEW_INDEX, {"fill": INDEX_NAME, "value": "splktest_x"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-new-index-note"])
    assert page["probes"][".ea-new-index-note"][0]["text"] == 'A new index named "splktest_x" is already staged.'


def test_a_name_that_would_use_another_indexs_folder_is_refused(node, tmp_path):
    model = indexes_model()
    web = [row for row in model["indexes"] if row["name"] == "web"][0]
    web["home_path"] = "$SPLUNK_DB/defaultdb/db"
    page = indexes_page(node, tmp_path, [NEW_INDEX, {"fill": INDEX_NAME, "value": "defaultdb"}],
                        model=model, probe=[".ea-new-index-note"])
    assert page["probes"][".ea-new-index-note"][0]["text"] == (
        'Splunk would keep this index in the folder $SPLUNK_DB/defaultdb, which index "web" already uses.')


def test_clone_suggests_a_name_copies_type_and_settings_and_sends_no_datatype(node, tmp_path):
    steps = [{"click": '.ea-clone[data-index="web"]'}]
    page = indexes_page(node, tmp_path, steps, probe=[INDEX_NAME, ".ea-new-index-title", ".ea-new-index-fixed",
                                                       ".ea-new-index-app"])
    assert page["probes"][INDEX_NAME][0]["value"] == "web_copy"
    assert [e["text"] for e in page["probes"][".ea-new-index-title"]] == ["Clone web"]
    assert [e["text"] for e in page["probes"][".ea-new-index-fixed"]] == ["Events, as web"]
    steps = [{"click": '.ea-clone[data-index="web"]'}, {"click": STAGE_INDEX}] + SAVE
    page = indexes_page(node, tmp_path, steps, post_answer=created_reply("web_copy"))
    assert posted(page) == [{"changes": [], "new_indexes": [
        {"name": "web_copy", "datatype": None, "app": "search", "clone_of": "web", "values": {
            "frozenTimePeriodInSecs": "188697600", "maxTotalDataSizeMB": "500000", "homePath.maxDataSizeMB": "0",
            "coldPath.maxDataSizeMB": "0", "maxDataSize": "auto", "maxHotBuckets": "3"}}]}]


def test_a_clone_of_an_index_in_an_app_that_cannot_be_offered_says_why(node, tmp_path):
    page = indexes_page(node, tmp_path, [{"uncheck": ".ea-hide-internal"}, {"click": '.ea-clone[data-index="_internal"]'}],
                        probe=[".ea-new-index-help"])
    text = page["probes"][".ea-new-index-help"][0]["text"]
    assert '"_internal" is defined in the app "system", which is not an app you can create indexes in' in text
    assert "so the app starts as Search & Reporting (search)" in text


def test_a_clone_copy_name_skips_names_in_use_and_staged(node, tmp_path):
    steps = [{"click": '.ea-clone[data-index="web"]'}, {"click": STAGE_INDEX}, {"click": '.ea-clone[data-index="web"]'}]
    page = indexes_page(node, tmp_path, steps, probe=[INDEX_NAME])
    assert page["probes"][INDEX_NAME][0]["value"] == "web_copy_2"


def test_a_refused_new_index_stays_staged_with_splunkds_reason_and_the_rest_go_on(node, tmp_path):
    reply = {"results": [{"index": "splktest_a", "status": "created", "created": True, "message": ""},
                         {"index": "splktest_b", "status": "error", "created": False,
                          "message": "Not created: An index with name=splktest_b already exists"}],
             "created": 1, "updated": 0, "unchanged": 0, "failed": 1}
    steps = new_index_steps("splktest_a") + new_index_steps("splktest_b") + SAVE
    page = indexes_page(node, tmp_path, steps, post_answer=reply, probe=[".ea-new-index-error", ".ea-badge-new"])
    assert [e["text"] for e in page["probes"][".ea-new-index-error"]] == [
        "Not created: An index with name=splktest_b already exists"]
    assert [e["text"] for e in page["probes"][".ea-badge-new"]] == ["new"]
    assert "Created 1 index(es). 1 could not be saved and still show as unsaved:" in page["root_text"]


def test_a_created_index_whose_setting_was_not_applied_is_reported_but_no_longer_staged(node, tmp_path):
    reply = {"results": [{"index": "splktest_a", "status": "error", "created": True,
                          "message": "Created, but Splunk did not apply maxHotBuckets as written."}],
             "created": 0, "updated": 0, "unchanged": 0, "failed": 1}
    page = indexes_page(node, tmp_path, new_index_steps("splktest_a") + SAVE, post_answer=reply, probe=[".ea-badge-new"])
    assert "splktest_a: Created, but Splunk did not apply maxHotBuckets as written." in page["root_text"]
    assert page["probes"][".ea-badge-new"] == []


def test_the_review_lists_each_new_index_and_counts_it_in_the_summary(node, tmp_path):
    steps = new_index_steps("splktest_a") + [type_value(WEB_HOT, "5"), {"click": ".ea-save"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-review-summary", ".ea-review-line", ".ea-review-apply"])
    assert page["probes"][".ea-review-summary"][0]["text"] == "Create 1 new index(es) and apply 1 change(s) to 1 index(es)?"
    texts = [e["text"] for e in page["probes"][".ea-review-line"]]
    assert any(t.startswith("Create index") and "Events index in app search. Splunk's defaults for every setting." in t
               for t in texts), texts
    assert page["probes"][".ea-review-apply"][0]["text"] == "Apply 2 change(s)"


def test_the_review_x_discards_a_new_index(node, tmp_path):
    steps = new_index_steps("splktest_a") + [{"click": ".ea-save"}, {"click": ".ea-review-discard"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-badge-new", ".ea-review"])
    assert page["probes"][".ea-badge-new"] == [] and page["probes"][".ea-review"] == []
    assert posted(page) == []


def test_the_row_x_discards_a_new_index_and_the_discard_button_drops_all(node, tmp_path):
    steps = new_index_steps("splktest_a") + [{"click": ".ea-discard-new"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-badge-new", ".ea-save"])
    assert page["probes"][".ea-badge-new"] == []
    assert 'Discarded the new index "splktest_a".' in page["root_text"]
    steps = new_index_steps("splktest_a") + new_index_steps("splktest_b") + [{"click": ".ea-discard"}]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-badge-new"])
    assert page["probes"][".ea-badge-new"] == []


def test_cancel_and_escape_close_the_form_and_stage_nothing(node, tmp_path):
    page = indexes_page(node, tmp_path, [NEW_INDEX, {"fill": INDEX_NAME, "value": "splktest_a"},
                                         {"click": ".ea-new-index-cancel"}], probe=[".ea-new-index", ".ea-badge-new"])
    assert page["probes"][".ea-new-index"] == [] and page["probes"][".ea-badge-new"] == []
    assert "ea-new-index-open" in page["active"]["classes"]
    page = indexes_page(node, tmp_path, [NEW_INDEX, {"focus": INDEX_NAME}, {"key": "Escape"}], probe=[".ea-new-index"])
    assert page["probes"][".ea-new-index"] == []


def test_a_staged_index_follows_the_filter_but_not_the_internal_box(node, tmp_path):
    steps = new_index_steps("splktest_a") + [{"fill": ".ea-filter", "value": "web"}]
    page = indexes_page(node, tmp_path, steps, probe=["tbody tr th .ea-user-name"])
    assert [e["text"] for e in page["probes"]["tbody tr th .ea-user-name"]] == ["web"]
    page = indexes_page(node, tmp_path, [{"fill": ".ea-filter", "value": "web"}] + new_index_steps("splktest_a"))
    assert 'The filter "web" hides it. Clear the filter to see it.' in page["root_text"]
    page = indexes_page(node, tmp_path, new_index_steps("splktest_a"), probe=["tbody tr th .ea-user-name"])
    assert "splktest_a" in [e["text"] for e in page["probes"]["tbody tr th .ea-user-name"]]


def test_export_leaves_a_staged_index_out_and_says_so(node, tmp_path):
    page = indexes_page(node, tmp_path, new_index_steps("splktest_a") + [{"click": "button.ea-export"}])
    assert "1 staged new index(es) were left out: the file holds what Splunk has saved." in page["root_text"]


def test_an_empty_staged_setting_is_not_sent_and_a_bad_one_blocks_save(node, tmp_path):
    field = 'input.ea-setting-input[data-index="splktest_a"][data-field="maxHotBuckets"]'
    steps = new_index_steps("splktest_a") + [type_value(field, "0")]
    page = indexes_page(node, tmp_path, steps, probe=[".ea-save", ".ea-setting-problem"])
    assert page["probes"][".ea-save"][0]["disabled"]
    assert page["probes"][".ea-setting-problem"][0]["text"].startswith("Must be at least 1.")
    steps = new_index_steps("splktest_a") + [type_value(field, "5"), type_value(field, "")] + SAVE
    page = indexes_page(node, tmp_path, steps, post_answer=created_reply("splktest_a"))
    assert posted(page)[0]["new_indexes"][0]["values"] == {}


def test_a_name_that_exists_after_the_reload_drops_the_staged_one_with_a_line(node, tmp_path):
    reply = {"results": [{"index": "splktest_a", "status": "error", "created": False,
                          "message": "Not created: An index with name=splktest_a already exists"}],
             "created": 0, "updated": 0, "unchanged": 0, "failed": 1}
    model = indexes_model()
    # The reload (after the save) lists the name, as if it was made elsewhere meanwhile.
    clone = dict(model["indexes"][0], name="splktest_a")
    page = indexes_page(node, tmp_path, new_index_steps("splktest_a") + SAVE, post_answer=reply,
                        later_models=[dict(model, indexes=model["indexes"] + [clone])], probe=[".ea-badge-new"])
    assert 'Splunk now has an index named "splktest_a", so the new index you staged with that name was dropped.' \
        in page["root_text"]
    # Only creates were asked for, so the message does not report "Updated 0 index(es)".
    assert "Created 0 index(es). 1 could not be saved and still show as unsaved:" in page["root_text"]
    assert "Updated" not in page["root_text"]
    assert page["probes"][".ea-badge-new"] == []


def test_a_caller_without_the_capability_has_no_new_index_or_clone(node, tmp_path):
    class ReadOnly(IndexesGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}
    model = _ok(indexes_core.handle_request("GET", None, ReadOnly()))
    page = indexes_page(node, tmp_path, [], model=model, probe=[".ea-new-index-open", ".ea-clone"])
    assert page["probes"][".ea-new-index-open"] == [] and page["probes"][".ea-clone"] == []


def test_with_no_app_to_create_in_new_index_and_clone_are_disabled_and_say_why(node, tmp_path):
    class NoApps(IndexesGateway):
        def list_apps(self):
            return []
    model = _ok(indexes_core.handle_request("GET", None, NoApps()))
    page = indexes_page(node, tmp_path, [], model=model, probe=[".ea-new-index-open", ".ea-clone"])
    why = "Your account cannot write to any app, so there is no app to create an index in."
    button = page["probes"][".ea-new-index-open"][0]
    assert button["disabled"] and button["attrs"]["title"] == why
    assert page["probes"][".ea-clone"][0]["disabled"]


def test_an_app_list_that_failed_is_said_on_the_disabled_button(node, tmp_path):
    class Failing(IndexesGateway):
        def list_apps(self):
            raise GatewayError("splunkd returned HTTP 503", status=503)
    model = _ok(indexes_core.handle_request("GET", None, Failing()))
    page = indexes_page(node, tmp_path, [], model=model, probe=[".ea-new-index-open"])
    button = page["probes"][".ea-new-index-open"][0]
    assert button["disabled"] and "splunkd returned HTTP 503" in button["attrs"]["title"]


# ------------------------------- how many users a role save reaches, in the review (item 205)

REVIEW_NOTES = ".ea-review-note"
TICK_IDLE_WEB = {"check": '.ea-cell input[data-role="idle"][data-field="srchIndexesAllowed"][data-item="web"]'}


class IdleRoleGateway(RolesGateway):
    """A role no user holds and no role imports."""

    def list_roles(self):
        return super(IdleRoleGateway, self).list_roles() + [{"name": "idle", "content": {}}]


def review_notes(node, tmp_path, steps, gateway=None, view="role_management"):
    model = _ok(core.handle_request("GET", None, gateway or RolesGateway()))
    page = run_page(node, tmp_path, view, model=model, steps=list(steps) + SAVE_ONLY,
                    probe=[REVIEW_NOTES, ".ea-review-line"])
    assert page["errors"] == [], failures(page)
    return [n["text"] for n in probe(page, REVIEW_NOTES)], page


def test_the_review_says_how_many_users_hold_each_changed_role_directly(node, tmp_path):
    notes, page = review_notes(node, tmp_path, [TICK_POWER_WEB, TICK_USER_WEB])
    assert notes[0] == ('Takes effect immediately for the users holding these roles directly: '
                        '"power" (1 user), "user" (2 users).')
    # It is a note, not a staged change: no review line carries it, so nothing about it can be discarded.
    assert [l["attrs"]["data-owner"] for l in lines(page)] == ["power", "user"]


def test_a_role_nobody_holds_says_0_users_and_one_nobody_imports_adds_no_importer_note(node, tmp_path):
    notes, _ = review_notes(node, tmp_path, [TICK_IDLE_WEB], IdleRoleGateway())
    assert notes == ['Takes effect immediately for the users holding these roles directly: "idle" (0 users).']


def test_roles_that_import_a_changed_role_are_named_without_a_number(node, tmp_path):
    # admin imports power, power imports user: a change to user reaches both, through the chain.
    notes, _ = review_notes(node, tmp_path, [TICK_USER_WEB])
    assert notes == ['Takes effect immediately for the users holding these roles directly: "user" (2 users).',
                     'Roles that import these roles pass the change on to their own users too: "admin", "power".']
    # power is changed too, so its holders are counted and it is not named again as an importer.
    notes, _ = review_notes(node, tmp_path, [TICK_USER_WEB, TICK_POWER_WEB])
    assert notes[1] == 'Roles that import these roles pass the change on to their own users too: "admin".'


def test_without_the_user_list_the_review_says_the_number_cannot_be_shown(node, tmp_path):
    notes, _ = review_notes(node, tmp_path, [TICK_POWER_WEB], NoListGateway())
    assert len(notes) == 2 and notes[0].startswith(
        'Takes effect immediately for every user holding these roles directly ("power"). ')
    assert "needs the edit_user capability" in notes[0]
    assert "0 users" not in notes[0]


def test_a_new_role_adds_no_user_count_note(node, tmp_path):
    steps = [{"click": ".ea-new-role-open"}, {"fill": ".ea-new-role-name", "value": "alpha"},
             {"click": ".ea-new-role-stage"}]
    notes, _ = review_notes(node, tmp_path, steps)
    assert [n for n in notes if "Takes effect" in n] == []


def deletion_review_notes(node, tmp_path, steps):
    page = delete_page(node, tmp_path, steps=list(steps) + SAVE_ONLY, probe=[REVIEW_NOTES])
    assert page["errors"] == [], failures(page)
    return [n["text"] for n in probe(page, REVIEW_NOTES)]


TICK_ANALYST_WEB = {"check": '.ea-cell input[data-role="analyst"][data-field="srchIndexesAllowed"][data-item="web"]'}


def test_a_staged_deletion_alone_adds_no_user_count_note(node, tmp_path):
    # Its own line already says who holds the role; a note would say it twice.
    notes = deletion_review_notes(node, tmp_path, [open_delete("analyst"), STAGE_DELETE])
    assert [n for n in notes if "Takes effect" in n or "pass the change on" in n] == [], notes


def test_an_importer_staged_for_deletion_in_the_same_save_is_not_named(node, tmp_path):
    # lead imports analyst: a change to analyst reaches lead's users, unless lead is deleted in the same save.
    notes = deletion_review_notes(node, tmp_path, [TICK_ANALYST_WEB])
    assert 'Roles that import these roles pass the change on to their own users too: "lead".' in notes, notes
    notes = deletion_review_notes(node, tmp_path, [TICK_ANALYST_WEB, open_delete("lead"), STAGE_DELETE])
    assert 'Takes effect immediately for the users holding these roles directly: "analyst" (1 user).' in notes
    assert [n for n in notes if "pass the change on" in n] == [], notes


def test_a_role_name_that_is_markup_is_a_note_of_text(node, tmp_path):
    odd = {"check": '.ea-cell input[data-role="a&b c/<i>"][data-field="srchIndexesAllowed"][data-item="web"]'}
    notes, page = review_notes(node, tmp_path, [odd], OddNamesGateway())
    assert notes == ['Takes effect immediately for the users holding these roles directly: "a&b c/<i>" (2 users).']


def test_a_long_list_of_changed_roles_is_cut_and_the_rest_counted(node, tmp_path):
    class ManyRoles(RolesGateway):
        def list_roles(self):
            return super(ManyRoles, self).list_roles() + [
                {"name": "bulk%02d" % n, "content": {}} for n in range(25)]
    steps = [{"check": '.ea-cell input[data-role="bulk%02d"][data-field="srchIndexesAllowed"][data-item="web"]' % n}
             for n in range(25)]
    notes, _ = review_notes(node, tmp_path, steps, ManyRoles())
    assert notes[0].endswith('"bulk19" (0 users), and 5 more.') and "bulk20" not in notes[0]


# ----------------------------------------------- the State filter on App management (item 207)

STATE_MENU = "select.ea-state-filter"
PARKED = {"Errors per hour": {"disabled": True}, "errors_only": {"disabled": True}}


def test_the_state_menu_offers_any_disabled_and_enabled_and_says_what_it_tests(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=toggle_model(**PARKED),
                    probe=[STATE_MENU + " option", STATE_MENU])
    assert page["errors"] == [], failures(page)
    assert options(page, STATE_MENU) == [("any", "Any state"), ("disabled", "Disabled"), ("enabled", "Enabled")]
    attrs = page["probes"][STATE_MENU][0]["attrs"]
    assert attrs["aria-label"] == "Filter objects by state" and "saved state" in attrs["title"], attrs


def test_choosing_disabled_shows_only_disabled_objects_in_boxes_and_table_and_says_so(node, tmp_path):
    model = toggle_model(**PARKED)
    steps = [pick(STATE_MENU, "disabled")]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps,
                    probe=[BOX_NAMES, ".ea-grid-wrap", ".ea-summary"])
    assert page["errors"] == [], failures(page)
    assert sorted(names(page, BOX_NAMES)) == ["Errors per hour", "errors_only"], names(page, BOX_NAMES)
    assert attr_of(page, ".ea-grid-wrap", "data-state-filter") == ["disabled"]
    summary = names(page, ".ea-summary")[0]
    assert summary.startswith("Showing 1 app and 2 objects (") and summary.split(").")[0].endswith(", state Disabled"), summary
    table = run_page(node, tmp_path, "app_management", model=model, steps=[TO_TABLE] + steps, probe=[ROW_NAMES])
    assert sorted(names(table)) == ["Errors per hour", "errors_only"], names(table)
    enabled = run_page(node, tmp_path, "app_management", model=model, steps=[pick(STATE_MENU, "enabled")], probe=[BOX_NAMES])
    assert names(enabled, BOX_NAMES) == ["Slow requests"], names(enabled, BOX_NAMES)


def test_state_combines_with_the_name_filter_and_an_empty_result_names_it(node, tmp_path):
    steps = [pick(STATE_MENU, "disabled"), {"fill": ".ea-filter", "value": "slow"}]
    page = run_page(node, tmp_path, "app_management", model=toggle_model(**PARKED), steps=steps, probe=[".ea-info"])
    assert page["errors"] == [], failures(page)
    assert [i["text"] for i in page["probes"][".ea-info"] if "match" in i["text"]] == [
        'No objects match the filters: "slow", state Disabled in the apps shown. Some types are hidden; '
        'choose "All" under "Types" to search every type.'], page["probes"][".ea-info"]
    table = run_page(node, tmp_path, "app_management", model=toggle_model(**PARKED), steps=[TO_TABLE] + steps,
                     probe=["table.ea-objtable"])
    assert table["probes"]["table.ea-objtable"] == []
    page = run_page(node, tmp_path, "app_management", model=toggle_model(), steps=[pick(STATE_MENU, "disabled")])
    assert "No app has objects matching the filters: state Disabled." in page["root_text"], page["root_text"]


def test_with_state_on_any_the_count_text_is_what_it_was(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=toggle_model(**PARKED), probe=[".ea-summary"])
    assert "state" not in names(page, ".ea-summary")[0].split(").")[0]


def test_a_staged_enable_does_not_move_an_object_out_of_the_disabled_list(node, tmp_path):
    model = toggle_model(**PARKED)
    steps = [tick(node, tmp_path, "errors_only", model=model), {"click": ENABLE}, pick(STATE_MENU, "disabled")]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert sorted(names(page, BOX_NAMES)) == ["Errors per hour", "errors_only"], "still disabled until Apply"
    assert "will be enabled" in page["root_text"]


def test_a_staged_disable_the_enabled_filter_hides_is_not_hidden_either(node, tmp_path):
    # Saved state again: the object being disabled stays on the Enabled list until Apply.
    model = toggle_model(**PARKED)
    steps = [tick(node, tmp_path, "Slow requests", model=model), {"click": DISABLE}, pick(STATE_MENU, "enabled")]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BOX_NAMES])
    assert names(page, BOX_NAMES) == ["Slow requests"], names(page, BOX_NAMES)


def test_a_staged_toggle_the_filter_hides_is_counted_as_hidden(node, tmp_path):
    model = toggle_model(**PARKED)
    ticked = tick(node, tmp_path, "Slow requests", model=model)
    steps = [ticked, {"click": DISABLE}, untick(ticked), pick(STATE_MENU, "disabled")]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, probe=[BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert "1 staged disable or enable is hidden by the filters." in page["root_text"], page["root_text"]


def test_a_staged_clone_matches_by_its_sources_state(node, tmp_path):
    model = toggle_model(**{"Errors per hour": {"disabled": True}})
    key = key_of(model, "Errors per hour")
    clone = [open_panel(key), {"click": 'button[data-fid="panel-clone"]'}]
    page = run_page(node, tmp_path, "app_management", model=model, details=PANEL_DETAILS,
                    steps=clone + [pick(STATE_MENU, "disabled")], probe=[".ea-clone"])
    assert page["errors"] == [], failures(page)
    assert "Errors per hour_clone1" in page["root_text"], page["root_text"]
    page = run_page(node, tmp_path, "app_management", model=model, details=PANEL_DETAILS,
                    steps=clone + [pick(STATE_MENU, "enabled")], probe=[".ea-clone"])
    assert "1 staged clone is hidden by the filters." in page["root_text"], page["root_text"]


def test_a_reload_keeps_the_state_choice(node, tmp_path):
    model = toggle_model(**PARKED)
    page = run_page(node, tmp_path, "app_management", model=model, later_models=[model],
                    steps=[pick(STATE_MENU, "disabled"), RELOAD], probe=[".ea-grid-wrap", BOX_NAMES])
    assert page["errors"] == [], failures(page)
    assert attr_of(page, ".ea-grid-wrap", "data-state-filter") == ["disabled"]
    assert sorted(names(page, BOX_NAMES)) == ["Errors per hour", "errors_only"]


def test_the_state_menu_keeps_focus_when_it_changes(node, tmp_path):
    page = run_page(node, tmp_path, "app_management", model=toggle_model(**PARKED),
                    steps=[{"focus": STATE_MENU}, pick(STATE_MENU, "disabled")], probe=[".ea-toolbar"])
    assert "ea-state-filter" in page["active"]["classes"], page["active"]


# ------------------------- Shift-click ticks a range of rows in the table (item 227)

STATUS = '.ea-sr-only[role="status"]'


def tick_step(nth, shift=False, selector=TABLE_TICKS):
    return {"tick": selector, "nth": nth, "shift": shift}


def ticked_rows(page):
    """The positions (in drawn order) of the table rows whose box is ticked."""
    drawn = [p["attrs"]["data-fid"] for p in page["probes"][TABLE_TICKS]]
    ticked = {p["attrs"]["data-fid"] for p in page["probes"][TABLE_TICKED]}
    return [i for i, fid in enumerate(drawn) if fid in ticked]


def range_page(node, tmp_path, steps, extra=(), model=None, **overrides):
    page = run_page(node, tmp_path, "app_management", model=model or big_model(6),
                    steps=[TO_TABLE] + list(steps),
                    probe=[TABLE_TICKS, TABLE_TICKED, SHOWN_TICK, SHOWN_TICK + ":checked", BAR, STATUS] + list(extra), **overrides)
    assert page["errors"] == [], failures(page)
    return page


def status_text(page):
    return page["probes"][STATUS][0]["text"]


def test_the_premise_of_the_range_tests_the_table_draws_eight_rows(node, tmp_path):
    page = range_page(node, tmp_path, [], extra=[ROW_NAMES])
    assert names(page) == ["Errors per hour"] + ["m000%d" % i for i in range(6)] + ["Slow requests"]
    assert len(page["probes"][TABLE_TICKS]) == 8


def test_a_shift_click_ticks_every_table_row_between_it_and_the_last_click(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(1), tick_step(4, shift=True)])
    assert ticked_rows(page) == [1, 2, 3, 4]
    assert bar_text(page).startswith("4 objects selected")
    assert "4 objects ticked; 4 objects selected." in status_text(page)
    assert page["probes"][SHOWN_TICK + ":checked"] == [], "a part of the rows: the header box is not fully ticked"
    assert page["active"]["attrs"]["data-fid"] == page["probes"][TABLE_TICKS][4]["attrs"]["data-fid"]


def test_a_shift_click_ranges_upward_and_unticks_to_match_the_clicked_box(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(5), tick_step(2, shift=True)])
    assert ticked_rows(page) == [2, 3, 4, 5]
    # Row 3 is ticked, so a Shift-click on it unticks; the anchor is still row 5.
    page = range_page(node, tmp_path, [tick_step(5), tick_step(2, shift=True), tick_step(3, shift=True)])
    assert ticked_rows(page) == [2]
    assert "3 objects unticked; 1 object selected." in status_text(page), status_text(page)
    # The anchor did not move: another Shift-click goes to row 5 again, row 7 here.
    page = range_page(node, tmp_path, [tick_step(5), tick_step(2, shift=True), tick_step(3, shift=True), tick_step(7, shift=True)])
    assert ticked_rows(page) == [2, 5, 6, 7]


def test_a_range_that_unticks_everything_says_nothing_is_selected(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(1), tick_step(3, shift=True), tick_step(3, shift=True)])
    # Row 3 is ticked; the Shift-click on it unticks 1..3 (the anchor is row 1).
    assert ticked_rows(page) == []
    assert "3 objects unticked; nothing selected." in status_text(page), status_text(page)
    assert "Tick objects to move" in bar_text(page)


def test_a_range_announces_the_count_of_the_selection_with_a_ticked_object_the_filter_does_not_match(node, tmp_path):
    # "Slow requests" is ticked, then the filter leaves only the m000n rows: its row stays listed (#358).
    steps = [tick_step(7), {"fill": ".ea-filter", "value": "m000"}, tick_step(0), tick_step(2, shift=True)]
    page = range_page(node, tmp_path, steps)
    assert status_text(page) == "3 objects ticked; 4 objects selected."
    # Unticking every row on show leaves the one that does not match, which stays listed and ticked.
    page = range_page(node, tmp_path, steps + [tick_step(2, shift=True)])
    assert ticked_rows(page) == [6], ticked_rows(page)
    assert status_text(page) == "3 objects unticked; 1 object selected."


def test_a_shift_click_with_no_anchor_acts_as_a_plain_click_and_becomes_the_anchor(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(2, shift=True)])
    assert ticked_rows(page) == [2]
    assert bar_text(page).startswith("1 object selected")
    page = range_page(node, tmp_path, [tick_step(2, shift=True), tick_step(4, shift=True)])
    assert ticked_rows(page) == [2, 3, 4]


def test_a_plain_click_after_a_range_moves_the_anchor_and_ticks_one_row(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(1), tick_step(3, shift=True), tick_step(6)])
    assert ticked_rows(page) == [1, 2, 3, 6]
    page = range_page(node, tmp_path, [tick_step(1), tick_step(3, shift=True), tick_step(6), tick_step(7, shift=True)])
    assert ticked_rows(page) == [1, 2, 3, 6, 7]


def test_a_shift_click_when_the_anchor_is_filtered_away_acts_as_a_plain_click(node, tmp_path):
    # The anchor is ticked then unticked, so the filter takes its row away (a ticked row would stay listed, #358).
    steps = [tick_step(0), tick_step(0), {"fill": ".ea-filter", "value": "m00"}, tick_step(2, shift=True)]
    page = range_page(node, tmp_path, steps)
    assert len(page["probes"][TABLE_TICKS]) == 6
    assert ticked_rows(page) == [2]
    assert bar_text(page).startswith("1 object selected"), bar_text(page)
    page = range_page(node, tmp_path, steps + [tick_step(4, shift=True)])
    assert ticked_rows(page) == [2, 3, 4]


def test_a_shift_click_ranges_over_the_order_drawn_now(node, tmp_path):
    # The table starts in name order, so one click on the Name header reverses it.
    descending = [{"click": 'button[data-sort="name"]'}]
    page = range_page(node, tmp_path, descending + [tick_step(1), tick_step(3, shift=True)], extra=[ROW_NAMES])
    shown = names(page)
    assert shown[0] == "Slow requests" and shown[-1] == "Errors per hour", shown
    assert ticked_rows(page) == [1, 2, 3]
    # The anchor row stays the anchor when the sort changes after it: the range follows the new order.
    page = range_page(node, tmp_path, [tick_step(0)] + descending + [tick_step(2, shift=True)], extra=[ROW_NAMES])
    shown = names(page)
    anchor = shown.index("Errors per hour")
    assert ticked_rows(page) == list(range(2, anchor + 1)), (shown, ticked_rows(page))


def test_a_shift_click_range_skips_a_staged_clone_row(node, tmp_path):
    clone = [{"click": ".ea-object-name"}, {"click": 'button[data-fid="panel-clone"]'}]
    page = run_page(node, tmp_path, "app_management", details=PANEL_DETAILS,
                    steps=clone + [TO_TABLE, tick_step(0), tick_step(2, shift=True)],
                    probe=[TABLE_TICKS, TABLE_TICKED, SHOWN_TICK, BAR, STATUS, "tr.ea-ghost", "tr.ea-ghost .ea-select"])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"]["tr.ea-ghost"]) == 1 and page["probes"]["tr.ea-ghost .ea-select"] == []
    assert ticked_rows(page) == [0, 1, 2]
    assert bar_text(page).startswith("3 objects selected")


def test_a_shift_click_range_stays_inside_the_1000_rows_drawn(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(0), tick_step(999, shift=True)], model=big_model(1200))
    assert len(page["probes"][TABLE_TICKS]) == 1000
    assert len(page["probes"][TABLE_TICKED]) == 1000
    assert bar_text(page).startswith("1000 objects selected")


def test_a_shift_click_in_boxes_ticks_one_box_and_sets_no_table_anchor(node, tmp_path):
    boxes = ".ea-object .ea-select"
    page = run_page(node, tmp_path, "app_management", model=big_model(6),
                    steps=[tick_step(0, selector=boxes), tick_step(3, shift=True, selector=boxes)],
                    probe=[boxes + ":checked", BAR])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][boxes + ":checked"]) == 2
    # Table anchor: Boxes clicks set none, so the first Shift-click in the table is a plain click.
    page = run_page(node, tmp_path, "app_management", model=big_model(6),
                    steps=[tick_step(0, selector=boxes), TO_TABLE, tick_step(5, shift=True)],
                    probe=[TABLE_TICKS, TABLE_TICKED, BAR])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][TABLE_TICKED]) == 2, "the one from Boxes and the one clicked"


def test_the_header_box_and_a_plain_change_do_not_set_the_anchor(node, tmp_path):
    steps = [{"check": SHOWN_TICK}, {"uncheck": SHOWN_TICK}, tick_step(4, shift=True)]
    page = range_page(node, tmp_path, steps)
    assert ticked_rows(page) == [4]


def test_a_range_redraws_the_bar_only_and_the_hint_names_the_shortcut(node, tmp_path):
    page = range_page(node, tmp_path, [], extra=[".ea-grid-wrap"])
    assert "Shift-click a second box to tick every row between." in bar_text(page)
    boxes = run_page(node, tmp_path, "app_management", probe=[BAR])
    assert "Shift-click" not in bar_text(boxes)
    steps = [tick_step(1), tick_step(3, shift=True)]
    page = range_page(node, tmp_path, steps, extra=[".ea-grid-wrap"])
    assert "Shift-click" not in bar_text(page)
    assert "ea-checked-by-test" not in page["root_text"]


def test_the_harness_tick_step_flips_the_box_and_sends_click_then_change(node, tmp_path):
    page = range_page(node, tmp_path, [tick_step(2)])
    assert ticked_rows(page) == [2]
    page = range_page(node, tmp_path, [tick_step(2), tick_step(2)])
    assert ticked_rows(page) == []


# ------------------------- the "(role default: ...)" choice of Default app (item 231)

DEFAULT_APP_OPTION = 'select.ea-setting-input[data-user="%s"][data-field="defaultApp"] option'


def role_default_model(roles, users):
    """``roles`` is {name: {content...}}, ``users`` is [(name, roles, own app or "", reported app)]."""
    entries = []
    for name, held, own, reported in users:
        entries.append({"name": name, "content": {
            "type": "Splunk", "roles": held, "realname": "", "email": "", "tz": "", "defaultApp": reported,
            "defaultAppIsUserOverride": bool(own), "defaultAppSourceRole": "user" if own else "system",
            "locked-out": False}})
    role_entries = [{"name": n, "content": c} for n, c in roles.items()]
    return users_core.build_model(entries, role_entries, ["search", "launcher", "sales"],
                                  {"username": "admin", "capabilities": ["edit_user"], "roles": ["admin"]})


def first_choice(node, tmp_path, model, user):
    selector = DEFAULT_APP_OPTION % user
    page = run_page(node, tmp_path, "user_management", model=model,
                    steps=[{"click": ".ea-tab", "nth": 1}], probe=[selector])
    assert page["errors"] == [], failures(page)
    return names(page, selector)[0]


def test_the_role_default_choice_names_what_the_roles_give_for_a_user_with_an_app_of_their_own(node, tmp_path):
    # Splunk reports bob's own app ("search") as his defaultApp; the roles give "sales" (not the
    # system default, so a fall back to it would fail here).
    model = role_default_model({"user": {}, "power": {"defaultApp": "sales"}},
                               [("bob", ["power", "user"], "search", "search")])
    assert first_choice(node, tmp_path, model, "bob") == "(role default: sales)"


def test_the_role_default_choice_is_system_default_when_no_role_sets_one(node, tmp_path):
    model = role_default_model({"user": {}, "power": {}}, [("bob", ["power", "user"], "search", "search")])
    assert first_choice(node, tmp_path, model, "bob") == "(role default: launcher)"


def test_the_role_default_choice_keeps_splunks_report_for_a_user_without_an_app_of_their_own(node, tmp_path):
    model = role_default_model({"user": {}, "power": {"defaultApp": "launcher"}},
                               [("alice", ["user"], "", "sales")])
    assert first_choice(node, tmp_path, model, "alice") == "(role default: sales)"


def test_the_role_default_choice_is_not_known_when_a_role_is_not_listed(node, tmp_path):
    # Both hold a role the list does not carry. Splunk's report is bob's own app, so it is not named
    # as the roles'; alice has no app of their own, so the report is what their roles give (item 380).
    model = role_default_model(
        {"user": {}},
        [("alice", ["ghost", "user"], "", "sales"), ("bob", ["ghost", "user"], "search", "search")])
    assert first_choice(node, tmp_path, model, "bob") == "(role default: not known)"
    assert first_choice(node, tmp_path, model, "alice") == "(role default: sales)"


def test_the_role_default_choice_is_not_known_when_splunk_reports_no_default_app(node, tmp_path):
    # An account with edit_user but not admin_all_objects was given no report for another user, who
    # may have an app of their own: "none" would be a guess.
    model = role_default_model({"user": {}}, [("bob", ["user"], "", "")])
    assert first_choice(node, tmp_path, model, "bob") == "(role default: not known)"


def test_the_role_default_choice_ignores_an_unlisted_role_the_users_roles_import(node, tmp_path):
    # defaultApp is not inherited, so a missing imported role does not stop the roles being worked out.
    model = role_default_model({"user": {}, "power": {"defaultApp": "sales", "imported_roles": ["ghost"]}},
                               [("bob", ["power", "user"], "search", "search")])
    assert first_choice(node, tmp_path, model, "bob") == "(role default: sales)"


def previous_endpoint(model):
    """``model`` as the previous version of the app's handler sends it: no role access values."""
    del model["limits"]
    for role in model["roles"]:
        del role["access"]
    return model


def test_nothing_is_worked_out_from_roles_the_previous_endpoint_sent_no_values_for(node, tmp_path):
    # Merging roles with no values would name launcher for bob, whose role gives sales (item 380).
    model = previous_endpoint(role_default_model(
        {"user": {}, "power": {"defaultApp": "sales"}},
        [("alice", ["power"], "", "sales"), ("bob", ["power"], "search", "search")]))
    assert first_choice(node, tmp_path, model, "bob") == "(role default: not known)"
    assert first_choice(node, tmp_path, model, "alice") == "(role default: sales)"
    assert app_columns(node, tmp_path, model) == {"alice": ("", "sales"), "bob": ("search", "")}


@pytest.mark.parametrize("undo", [
    {"click": '.ea-setting-cell .ea-discard-one[data-user="alice"][data-field="defaultApp"]'},
    {"click": ".ea-discard"}], ids=["cross", "discard-changes"])
def test_the_not_known_choice_can_be_left_and_come_back_to(node, tmp_path, undo):
    model = role_default_model({"user": {}}, [("alice", ["user"], "", "")])
    picked = run_page(node, tmp_path, "user_management", model=model,
                      steps=[SETTINGS, pick_app("alice", "search")])
    assert picked["errors"] == [], failures(picked)
    assert "Save 1 change(s)" in picked["root_text"], "the premise: a change is staged before it is undone"
    page = run_page(node, tmp_path, "user_management", model=model, probe=[DEFAULT_APP_OPTION % "alice"],
                    steps=[SETTINGS, pick_app("alice", "search"), undo])
    assert page["errors"] == [], failures(page)
    assert "Save changes" in page["root_text"]
    assert names(page, DEFAULT_APP_OPTION % "alice")[0] == "(role default: not known)"


def test_the_not_known_choice_is_staged_and_its_cross_brings_the_saved_app_back(node, tmp_path):
    # bob's own app is "search", and a role of theirs is not listed: the choice clears that app.
    chooser = 'select.ea-setting-input[data-user="bob"][data-field="defaultApp"]'
    cross = '.ea-setting-cell .ea-discard-one[data-user="bob"][data-field="defaultApp"]'

    def after(steps):
        page = run_page(node, tmp_path, "user_management", model=ghost_model(), steps=[SETTINGS] + steps,
                        probe=[chooser, cross, DEFAULT_APP_OPTION % "bob", ".ea-review-change"])
        assert page["errors"] == [], failures(page)
        assert names(page, DEFAULT_APP_OPTION % "bob")[0] == "(role default: not known)"
        return page, page["probes"][chooser][0]["value"], len(page["probes"][cross])

    page, value, crosses = after([pick_app("bob", "")])
    assert (value, crosses) == ("", 1)
    assert "Save 1 change(s)" in page["root_text"]
    page, _value, _crosses = after([pick_app("bob", "")] + SAVE_ONLY)
    assert names(page, ".ea-review-change") == ["search \u2192 (role default)"]
    page, value, crosses = after([pick_app("bob", ""), {"click": cross}])
    assert (value, crosses) == ("search", 0)
    assert "Save changes" in page["root_text"]


# ------------------------- the panel's Default app line when the app cannot be told (item 380)

APP_NOT_KNOWN = "Not known: your account cannot see all that decides it"
APP_LINE = ".ea-panel p.ea-access-item"


def app_line(node, tmp_path, model, steps):
    """The panel's whole Default app line, its "(unsaved; was ...)" part included."""
    page = run_page(node, tmp_path, "user_management", model=model, steps=steps, probe=[APP_LINE])
    assert page["errors"] == [], failures(page)
    lines = names(page, APP_LINE)
    assert len(lines) == 1, lines
    return lines[0]


def ghost_model():
    """alice (no app of their own) and bob (own app "search") hold a role the list does not carry."""
    return role_default_model(
        {"user": {}, "power": {"defaultApp": "sales"}},
        [("alice", ["ghost", "user"], "", "launcher"), ("bob", ["ghost", "user"], "search", "search")])


def tick_power(user):
    return {"check": '.ea-cell input[data-user="%s"][data-item="power"]' % user}


def test_clearing_an_own_app_does_not_name_an_app_when_a_role_is_not_listed(node, tmp_path):
    line = app_line(node, tmp_path, ghost_model(), OPEN_BOB + [SETTINGS, pick_app("bob", "")])
    assert line == APP_NOT_KNOWN + " (unsaved; was search, set on the user (overrides the roles))"


def test_a_role_tick_does_not_name_an_app_when_a_role_is_not_listed(node, tmp_path):
    # Saved, Splunk's report is alice's; once a role changes the page would have to work it out.
    assert app_line(node, tmp_path, ghost_model(), OPEN_ALICE) == "Splunk's default (launcher)"
    line = app_line(node, tmp_path, ghost_model(), OPEN_ALICE + [tick_power("alice")])
    assert line == APP_NOT_KNOWN + " (unsaved; was Splunk's default (launcher))"


def test_an_own_app_is_still_named_when_a_role_is_not_listed(node, tmp_path):
    # Passes without item 380 too: it holds the change back from hiding what is known.
    saved = "search, set on the user (overrides the roles)"
    assert app_line(node, tmp_path, ghost_model(), OPEN_BOB) == saved
    assert app_line(node, tmp_path, ghost_model(), OPEN_BOB + [tick_power("bob")]) == saved
    line = app_line(node, tmp_path, ghost_model(), OPEN_ALICE + [SETTINGS, pick_app("alice", "sales")])
    assert line == "sales, set on the user (overrides the roles) (unsaved; was Splunk's default (launcher))"


def test_an_unlisted_role_that_is_only_imported_does_not_hide_the_roles_app(node, tmp_path):
    # Passes without item 380 too: defaultApp is not inherited.
    model = role_default_model({"user": {}, "power": {"defaultApp": "sales", "imported_roles": ["ghost"]}},
                               [("bob", ["power", "user"], "search", "search")])
    line = app_line(node, tmp_path, model, OPEN_BOB + [SETTINGS, pick_app("bob", "")])
    assert line == 'sales, from "power" (unsaved; was search, set on the user (overrides the roles))'


def test_the_panel_names_no_app_when_splunk_reports_none(node, tmp_path):
    model = role_default_model({"user": {}, "power": {"defaultApp": "sales"}}, [("bob", ["user"], "", "")])
    assert app_line(node, tmp_path, model, OPEN_BOB) == APP_NOT_KNOWN
    # A role change cannot tell it either: the user may have an app of their own, which would win.
    assert app_line(node, tmp_path, model, OPEN_BOB + [tick_power("bob")]) == APP_NOT_KNOWN
    staged = app_line(node, tmp_path, model, OPEN_BOB + [SETTINGS, pick_app("bob", "search")])
    assert staged == "search, set on the user (overrides the roles) (unsaved; was %s)" % APP_NOT_KNOWN


# ------------------------- the Settings CSV's "defaultApp (from roles)" (item 329)

EXPORT_SETTINGS = [{"click": ".ea-tab", "nth": 1}, {"click": "button.ea-export"}]


def app_columns(node, tmp_path, model, steps=EXPORT_SETTINGS):
    """{user: (defaultApp, defaultApp (from roles))} as the Settings tab's file holds them."""
    page = run_page(node, tmp_path, "user_management", model=model, steps=steps)
    assert page["errors"] == [], failures(page)
    rows = csv_rows(page["downloads"][0])
    own, from_roles = rows[0].index("defaultApp"), rows[0].index("defaultApp (from roles)")
    return dict((row[0], (row[own], row[from_roles])) for row in rows[1:])


def test_the_settings_csv_gives_the_roles_app_for_a_user_with_an_app_of_their_own(node, tmp_path):
    # Splunk reports bob's and carol's own app as their defaultApp; bob's roles give "sales", carol's
    # set none. alice has no app of their own, so Splunk's report stays.
    model = role_default_model(
        {"user": {}, "power": {"defaultApp": "sales"}},
        [("alice", ["power"], "", "sales"), ("bob", ["power", "user"], "search", "search"),
         ("carol", ["user"], "search", "search")])
    assert app_columns(node, tmp_path, model) == {
        "alice": ("", "sales"), "bob": ("search", "sales"), "carol": ("search", "launcher")}


def test_the_settings_csv_leaves_the_roles_app_blank_when_it_cannot_be_worked_out(node, tmp_path):
    # Both hold a role the list does not carry. Only bob has an app of their own, which Splunk's
    # report would repeat; alice's report is the app their roles give, and is kept.
    model = role_default_model(
        {"user": {}},
        [("alice", ["ghost", "user"], "", "sales"), ("bob", ["ghost", "user"], "search", "search")])
    assert app_columns(node, tmp_path, model) == {"alice": ("", "sales"), "bob": ("search", "")}


def test_the_settings_csv_gives_the_saved_roles_app_not_an_unsaved_change_s(node, tmp_path):
    # "aaa" sorts before "power", so once saved it would decide bob's roles' app.
    model = role_default_model(
        {"aaa": {"defaultApp": "launcher"}, "power": {"defaultApp": "sales"}},
        [("bob", ["power"], "search", "search")])
    steps = [{"check": '.ea-cell input[data-user="bob"][data-item="aaa"]'}] + EXPORT_SETTINGS
    assert app_columns(node, tmp_path, model, steps) == {"bob": ("search", "sales")}


@pytest.mark.parametrize("path", [("apps", "easyadmin", "README.md"), ("splunkbase", "easyadmin", "listing.md")])
def test_the_docs_name_every_column_of_the_settings_csv(node, tmp_path, path):
    # The columns come from a real export, so a new one cannot be left out of the docs unseen.
    model = role_default_model({"user": {}}, [("alice", ["user"], "", "launcher")])
    page = run_page(node, tmp_path, "user_management", model=model, steps=EXPORT_SETTINGS)
    columns = csv_rows(page["downloads"][0])[0][1:]
    assert len(columns) == 7, columns
    with io.open(os.path.join(REPO_ROOT, *path), encoding="utf-8") as handle:
        text = handle.read()
    # The export's own bullet; the README's bullet about the tab itself has no colon there.
    bullets = [b for b in text.split("\n- ") if b.startswith("**Settings**: ")]
    assert len(bullets) == 1, len(bullets)
    assert [c for c in columns if "`%s`" % c not in bullets[0]] == []


# The README's word for each button of App management's selection bar. Clear selection changes no object.
BAR_VERBS = {"Move": "move", "Copy": "copy", "Edit permissions": "re-permission", "Disable": "disable",
             "Enable": "enable", "Export...": "export", "Delete": "delete", "Clear selection": None}


def test_the_readme_overview_lists_the_actions_of_the_selection_bar(node, tmp_path):
    # Read from the drawn bar, so a button added or taken out cannot leave the overview behind unseen.
    def bar_verbs(can_export):
        model = apps_model()
        model["can_export"] = can_export
        page = run_page(node, tmp_path, "app_management", model=model,
                        steps=[{"check": ".ea-object .ea-select"}], probe=[".ea-selection button"])
        assert page["errors"] == [], failures(page)
        return {BAR_VERBS[b["text"]] for b in page["probes"][".ea-selection button"]} - {None}

    everyone = bar_verbs(False)
    assert bar_verbs(True) - everyone == {"export"}, "export is the one action only some accounts get"
    with io.open(os.path.join(REPO_ROOT, "apps", "easyadmin", "README.md"), encoding="utf-8") as handle:
        bullets = [b for b in handle.read().split("\n- ") if b.startswith("**App management** shows")]
    assert len(bullets) == 1, len(bullets)
    bullet = " ".join(bullets[0].split())
    listed = re.search(r"select several and (.+?) them", bullet).group(1)
    assert set(re.split(r", | or ", listed)) == everyone
    assert "`admin_all_objects` can also export" in bullet


# ---------------------------------------------------------------- the theme on the app's own links

APP_URL = "/en-US/app/easyadmin"
# Splunk's app bar (a stand-in: links outside the page's root), the app icon, a link to another app,
# and one to a Splunk page.
NAV = [
    {"href": APP_URL, "text": "Easy Admin"},
    {"href": APP_URL + "/role_management", "text": "Role management"},
    {"href": APP_URL + "/user_management", "text": "User management"},
    {"href": APP_URL + "/index_management", "text": "Index management"},
    {"href": APP_URL + "/app_management", "text": "App management"},
    {"href": APP_URL + "/recent_changes", "text": "Recent changes"},
    {"href": "/en-US/app/search/search", "text": "Search"},
    {"href": "/en-US/manager/easyadmin/authorization/roles", "text": "Settings"},
]
UNTOUCHED = [n["href"] for n in NAV[6:]]


def nav_hrefs(page):
    """The app bar's links, in order, as the page left them."""
    return [a["attrs"]["href"] for a in page["probes"]["#appbar a"]]


def themed_nav(theme):
    return [APP_URL + "/role_management?theme=" + theme] + [
        n["href"] + "?theme=" + theme for n in NAV[1:6]] + UNTOUCHED


@pytest.mark.parametrize("theme, background", [("dark", DARK), ("light", LIGHT)])
@pytest.mark.parametrize("view", VIEWS)
def test_the_app_bar_links_carry_the_preferred_theme(node, tmp_path, view, theme, background):
    page = run_page(node, tmp_path, view, prefs={"theme": theme}, background=background,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert nav_hrefs(page) == themed_nav(theme)
    assert SHOWN[view] in page["root_text"]


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("prefs", [{"theme": "default"}, {"theme": "default_system_theme"}, {"theme": ""}, {}, None],
                         ids=["default", "system-without-matchMedia", "empty", "unset", "unreadable"])
def test_links_stay_as_they_are_without_a_light_or_dark_preference(node, tmp_path, view, prefs):
    page = run_page(node, tmp_path, view, prefs=prefs, nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert nav_hrefs(page) == [n["href"] for n in NAV]
    # The page still loads its data, with no new message.
    assert SHOWN[view] in page["root_text"]
    assert [r["url"] for r in page["requests"]] == [PREFS, PAGES[view][0]]


@pytest.mark.parametrize("view", VIEWS)
def test_no_link_is_changed_while_the_page_reloads_into_the_preferred_theme(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=LIGHT,
                    nav_links=NAV, probe=["#appbar a"],
                    steps=[{"hover": "#appbar a", "nth": 2}, {"mousedown": "#appbar a", "nth": 2}])
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1
    assert nav_hrefs(page) == [n["href"] for n in NAV]
    assert [r["url"] for r in page["requests"]] == [PREFS]


@pytest.mark.parametrize("step", ["hover", "focus", "mousedown", "click"])
@pytest.mark.parametrize("view", VIEWS)
def test_a_link_drawn_after_the_page_started_carries_the_theme_when_it_is_used(node, tmp_path, view, step):
    late = {"href": APP_URL + "/user_management?role=a%20b", "text": "Later"}
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=DARK, nav_links=NAV[:1],
                    probe=["#appbar a"],
                    steps=[{"add_link": late}, {step: "#appbar a", "nth": 1}])
    assert page["errors"] == [], failures(page)
    assert nav_hrefs(page) == [APP_URL + "/role_management?theme=dark",
                               APP_URL + "/user_management?role=a%20b&theme=dark"]


@pytest.mark.parametrize("view", VIEWS)
def test_links_a_page_must_not_change_are_left_alone(node, tmp_path, view):
    odd = [{"href": "#precedence", "text": "Precedence"},
           {"href": "javascript:void(0)", "text": "Script"},
           {"href": "http://other.test" + APP_URL + "/role_management", "text": "Other"},
           {"href": "http://[", "text": "Broken"},
           {"href": APP_URL + "/role_management?theme=dark", "text": "Already"}]
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=DARK, nav_links=odd,
                    probe=["#appbar a"], steps=[{"hover": "#appbar a", "nth": 3}])
    assert page["errors"] == [], failures(page)
    assert nav_hrefs(page) == [o["href"] for o in odd]
    assert SHOWN[view] in page["root_text"]


def test_the_users_link_in_a_role_carries_the_theme_when_it_is_used(node, tmp_path):
    # The link is drawn by the page after start(), so only the listeners can reach it.
    page = run_page(node, tmp_path, "role_management", prefs={"theme": "dark"}, background=DARK,
                    probe=['a.ea-role-users'])
    assert page["errors"] == [], failures(page)
    links = page["probes"]['a.ea-role-users']
    assert links, "Role management draws no link to User management for the model's roles"
    # Drawn after the first sweep, so until it is used it is as the page wrote it.
    assert all("theme=" not in a["attrs"]["href"] for a in links), links
    page = run_page(node, tmp_path, "role_management", prefs={"theme": "dark"}, background=DARK,
                    probe=['a.ea-role-users'],
                    steps=[{"hover": 'a.ea-role-users'}])
    assert page["errors"] == [], failures(page)
    hrefs = [a["attrs"]["href"] for a in page["probes"]['a.ea-role-users']]
    assert hrefs[0].endswith("&theme=dark") and "role=" in hrefs[0], hrefs


# ---------------------------------------------------------------- "system default" follows the operating system

SYSTEM = {"theme": "default_system_theme"}


@pytest.mark.parametrize("search", ["", "?theme=light"], ids=["no-parameter", "other-theme-in-the-address"])
@pytest.mark.parametrize("view", VIEWS)
def test_system_default_on_a_dark_system_reloads_once_into_dark(node, tmp_path, view, search):
    page = run_page(node, tmp_path, view, prefs=SYSTEM, system_dark=True, background=LIGHT, search=search,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1, page["reloads"]
    assert page["reloads"][0].endswith("?theme=dark"), page["reloads"]
    # The reload comes before any data is fetched, and no link is changed on a page about to go.
    assert [r["url"] for r in page["requests"]] == [PREFS]
    assert nav_hrefs(page) == [n["href"] for n in NAV]


@pytest.mark.parametrize("view", VIEWS)
def test_system_default_on_a_light_system_reloads_out_of_a_dark_address(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs=SYSTEM, system_dark=False, background=DARK, search="?theme=dark")
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1, page["reloads"]
    assert page["reloads"][0].endswith("?theme=light"), page["reloads"]
    assert [r["url"] for r in page["requests"]] == [PREFS]


@pytest.mark.parametrize("system_dark, background, theme", [(True, DARK, "dark"), (False, LIGHT, "light")],
                         ids=["dark", "light"])
@pytest.mark.parametrize("view", VIEWS)
def test_system_default_drawn_in_the_systems_theme_carries_it_on_the_links(node, tmp_path, view, system_dark,
                                                                           background, theme):
    page = run_page(node, tmp_path, view, prefs=SYSTEM, system_dark=system_dark, background=background,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert nav_hrefs(page) == themed_nav(theme)
    assert [r["url"] for r in page["requests"]] == [PREFS, PAGES[view][0]]
    assert SHOWN[view] in page["root_text"]
    assert ("ea-dark" in page["root_classes"]) is system_dark


@pytest.mark.parametrize("view", VIEWS)
def test_system_default_never_reloads_twice_when_splunk_ignores_the_address(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs=SYSTEM, system_dark=True, background=LIGHT, search="?theme=dark")
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert SHOWN[view] in page["root_text"]


@pytest.mark.parametrize("view", VIEWS)
def test_system_default_with_a_browser_that_cannot_answer_loads_as_before(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs=SYSTEM, system_dark="throws", background=DARK,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert nav_hrefs(page) == [n["href"] for n in NAV]
    assert [r["url"] for r in page["requests"]] == [PREFS, PAGES[view][0]]
    assert SHOWN[view] in page["root_text"]


@pytest.mark.parametrize("view", VIEWS)
def test_a_saved_light_theme_wins_over_a_dark_system(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "light"}, system_dark=True, background=LIGHT,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert nav_hrefs(page) == themed_nav("light")


@pytest.mark.parametrize("view", VIEWS)
def test_another_saved_value_does_not_follow_the_system(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "default"}, system_dark=True, background=LIGHT,
                    nav_links=NAV, probe=["#appbar a"])
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert nav_hrefs(page) == [n["href"] for n in NAV]
    assert SHOWN[view] in page["root_text"]


# ------------------------------------------------ the object panel's sections (#262)

def section_button(name):
    return 'button[data-fid="panel-section:%s"]' % name


SECTIONS = ("place", "perms", "settings")
SECTION_BUTTONS = [section_button(n) for n in SECTIONS]
SECTION_BODIES = ".ea-panel .ea-section-body"


def section_states(page):
    return [b["attrs"].get("aria-expanded") for b in (page["probes"].get(s, [None])[0] for s in SECTION_BUTTONS)]


def section_page(node, tmp_path, steps=(), probe=(), details=None, model=None, **overrides):
    model = model or toggle_model()
    steps = [open_panel(key_of(model, "errors_only"))] + list(steps)
    return run_page(node, tmp_path, "app_management", model=model, steps=steps,
                    probe=SECTION_BUTTONS + [SECTION_BODIES] + list(probe),
                    details=EDITABLE_DETAILS if details is None else details, **overrides)


def test_the_object_panel_has_three_sections_with_permissions_and_settings_collapsed(node, tmp_path):
    page = section_page(node, tmp_path)
    assert page["errors"] == [], failures(page)
    assert section_states(page) == ["true", "false", "false"]
    bodies = page["probes"][SECTION_BODIES]
    assert [b["attrs"].get("id") for b in bodies] == ["ea-section-" + n for n in SECTIONS]
    assert ["hidden" in b["attrs"] for b in bodies] == [False, True, True]
    controls = [page["probes"][s][0]["attrs"]["aria-controls"] for s in SECTION_BUTTONS]
    assert controls == [b["attrs"]["id"] for b in bodies]
    assert [page["probes"][s][0]["attrs"]["type"] for s in SECTION_BUTTONS] == ["button"] * 3


def test_a_heading_toggles_only_its_own_section_and_keeps_the_focus(node, tmp_path):
    page = section_page(node, tmp_path, steps=[{"click": section_button("perms")}])
    assert page["errors"] == [], failures(page)
    assert section_states(page) == ["true", "true", "false"]
    assert ["hidden" in b["attrs"] for b in page["probes"][SECTION_BODIES]] == [False, False, True]
    assert page["active"]["attrs"]["data-fid"] == "panel-section:perms"
    page = section_page(node, tmp_path, steps=[{"click": section_button("perms")}, {"click": section_button("place")},
                                               {"click": section_button("perms")}])
    assert section_states(page) == ["false", "false", "false"]
    assert page["active"]["attrs"]["data-fid"] == "panel-section:perms"


def test_open_and_closed_sections_are_kept_for_every_object_and_every_redraw(node, tmp_path):
    model = toggle_model()
    other = {"click": 'button[data-fid="open:%s"]' % key_of(model, "Slow requests")}
    page = section_page(node, tmp_path, model=model, steps=[
        {"click": section_button("settings")}, {"click": section_button("place")}, {"click": 'button[data-fid="panel-close"]'},
        other])
    assert page["errors"] == [], failures(page)
    assert section_states(page) == ["false", "false", "true"]
    # A redraw caused by staging something keeps them too.
    page = section_page(node, tmp_path, model=model, steps=[
        {"click": section_button("settings")}, {"click": 'button[data-fid="panel-clone"]'}])
    assert section_states(page) == ["true", "false", "true"]


def test_a_collapsed_heading_says_what_it_holds(node, tmp_path):
    page = section_page(node, tmp_path)
    summaries = [page["probes"][s][0]["text"] for s in SECTION_BUTTONS]
    assert summaries[1].endswith("This app only, owner nobody"), summaries
    assert summaries[2].endswith("1 setting"), summaries
    # An open section does not repeat it.
    page = section_page(node, tmp_path, steps=[{"click": section_button("perms")}])
    assert "owner nobody" not in page["probes"][section_button("perms")][0]["text"]
    page = section_page(node, tmp_path, details={"settings": [], "editable": False, "edit_note": None,
                                                 "explicit_note": None}, steps=[])
    assert page["probes"][section_button("settings")][0]["text"].endswith("0 settings")


def test_a_staged_change_is_marked_on_a_collapsed_heading_and_the_mark_goes_with_the_change(node, tmp_path):
    mark = ".ea-section-changed"
    stage = [{"click": section_button("perms")}, {"fill": "#ea-sharing", "value": "global", "change": True},
             {"click": section_button("perms")}]
    page = section_page(node, tmp_path, steps=stage, probe=[mark])
    assert page["errors"] == [], failures(page)
    assert names(page, mark) == ["changed"]
    assert section_states(page) == ["true", "false", "false"]
    undone = section_page(node, tmp_path, steps=stage + [{"click": 'button[data-fid="panel-undo"]'}], probe=[mark])
    assert undone["probes"][mark] == []
    # An open section shows the change itself, so no mark.
    page = section_page(node, tmp_path, steps=stage[:2], probe=[mark])
    assert page["probes"][mark] == []
    # A staged clone marks the App section; the cross on its badge is not needed to clear it: undo is.
    page = section_page(node, tmp_path, steps=[{"click": section_button("place")}, {"click": 'button[data-fid="panel-clone"]'}],
                        probe=[mark])
    assert names(page, mark) == ["changed"]


def test_a_collapsed_app_heading_says_a_staged_move_or_copy_as_the_row_does(node, tmp_path):
    # The object stays in its own app until Apply: the heading must not say it is already elsewhere.
    place = section_button("place")
    page = section_page(node, tmp_path, steps=[{"fill": "#ea-app", "value": "myapp", "change": True},
                                               {"click": place}])
    assert page["errors"] == [], failures(page)
    text = page["probes"][place][0]["text"]
    assert 'moving to "Myapp" (myapp)' in text and 'in "Myapp"' not in text, text
    assert text.endswith("changed"), text
    page = section_page(node, tmp_path, steps=[{"fill": "#ea-copy", "value": "launcher", "change": True},
                                               {"click": place}])
    assert page["errors"] == [], failures(page)
    text = page["probes"][place][0]["text"]
    assert 'in "Search" (search), copying to "Launcher" (launcher)' in text, text
    page = section_page(node, tmp_path, steps=[{"click": place}])
    assert page["probes"][place][0]["text"].endswith('in "Search" (search)')


def test_typing_in_a_collapsed_settings_section_is_kept_and_said_so(node, tmp_path):
    typing = ".ea-section-typing"
    steps = [{"click": section_button("settings")}] + EDIT_SETTING
    page = section_page(node, tmp_path, steps=steps + [{"click": section_button("settings")}],
                        probe=[typing, "#ea-edit-value"])
    assert page["errors"] == [], failures(page)
    assert names(page, typing) == ["typing not staged"]
    assert "hidden" in page["probes"][SECTION_BODIES][2]["attrs"]
    page = section_page(node, tmp_path, steps=steps + [{"click": section_button("settings")}] * 2,
                        probe=[typing, "#ea-edit-value"])
    assert page["probes"][typing] == []
    assert page["probes"]["#ea-edit-value"][0]["value"] == "index=_audit"


def test_settings_that_could_not_be_loaded_open_by_themselves(node, tmp_path):
    page = section_page(node, tmp_path, details={"error": "x"}, details_status=500)
    assert page["errors"] == [], failures(page)
    assert "Could not load the settings." in page["root_text"]
    assert section_states(page) == ["true", "false", "true"]
    assert "hidden" not in page["probes"][SECTION_BODIES][2]["attrs"]


def test_the_settings_subheadings_are_nested_under_their_section(node, tmp_path):
    page = section_page(node, tmp_path, steps=[{"click": section_button("settings")}],
                        details=dict(EDITABLE_DETAILS, addable=["description"]),
                        probe=[".ea-panel h3", ".ea-panel h4"])
    assert page["errors"] == [], failures(page)
    assert len(page["probes"][".ea-panel h3"]) == 3
    assert "Add a setting" in names(page, ".ea-panel h4")
    assert "Add a setting" not in " ".join(names(page, ".ea-panel h3"))


def test_the_page_moving_focus_into_a_collapsed_section_opens_it(node, tmp_path):
    # No control a person can reach does this today (Stage, Cancel and Discard sit inside the open
    # section), so the page's own Cancel handler is run while Settings is collapsed: its focus move
    # to the setting's Edit button must open the section rather than focus a hidden control.
    steps = [{"click": section_button("settings")}] + EDIT_SETTING + [
        {"click": section_button("settings")}, {"click": 'button[data-fid="setting-cancel:search"]'}]
    page = section_page(node, tmp_path, steps=steps)
    assert page["errors"] == [], failures(page)
    assert section_states(page) == ["true", "false", "true"]
    assert "hidden" not in page["probes"][SECTION_BODIES][2]["attrs"]
    assert page["active"]["attrs"]["data-fid"] == "setting-edit:search"


# ------------------------------- Hide read-only users and indexes (item 279)

RO_BOX = ".ea-hide-read-only"
SHOW_INTERNAL = {"uncheck": ".ea-hide-internal"}
RO_PROBES = LOGIN_PROBES + [RO_BOX, ".ea-export", ".ea-view-options .ea-check", ".ea-message"]
RO_HIDE_ON = [{"check": RO_BOX}]
RO_UNTICK = 'Untick "Hide read-only users" to see them.'


def ro_model(read_only=("dave",), capabilities=("edit_user",), only_read_only=False):
    """The sign-in model with the named users SAML (read-only); dave is the one by default."""
    entries = login_users()
    for entry in entries:
        entry["content"]["type"] = "SAML" if (only_read_only or entry["name"] in read_only) else "Splunk"
    return users_core.build_model(entries, [{"name": n, "content": {}} for n in ("user", "power", "admin")],
                                  ["search"], {"username": "admin", "capabilities": list(capabilities),
                                               "roles": ["admin"]}, now=LOGIN_NOW)


def ro_page(node, tmp_path, steps=(), tab="roles", model=None, **extra):
    steps = ([{"click": ".ea-tab", "nth": 1}] if tab != "roles" else []) + list(steps)
    page = run_page(node, tmp_path, "user_management", model=model or ro_model(), steps=steps,
                    probe=RO_PROBES, **extra)
    assert page["errors"] == [], failures(page)
    return page


def ro_stamp(page):
    return page["probes"][".ea-table-wrap"][0]["attrs"]["data-hide"]


def test_the_roles_tab_hides_read_only_users_when_the_box_is_ticked(node, tmp_path):
    page = ro_page(node, tmp_path)
    assert names(page, ".ea-view-options .ea-check") == [
        "Hide rows with no ticks", "Hide columns with no ticks", "Hide read-only users"]
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol", "dave"]
    assert ro_stamp(page) == ""
    page = ro_page(node, tmp_path, RO_HIDE_ON)
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol"]
    assert names(page, HIDDEN_NOTE) == ["Hidden: 1 read-only user(s)."]
    assert ro_stamp(page) == "readonly"
    page = ro_page(node, tmp_path, RO_HIDE_ON + [{"uncheck": RO_BOX}])
    assert "dave" in names(page, USER_NAMES) and names(page, HIDDEN_NOTE) in ([], [""])


def test_one_setting_serves_both_tabs(node, tmp_path):
    page = ro_page(node, tmp_path, RO_HIDE_ON + [{"click": ".ea-tab", "nth": 1}], tab="roles")
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol"]
    assert ro_stamp(page) == "readonly"
    assert names(page, HIDDEN_NOTE) == ["Hidden: 1 read-only user(s)."]
    # The box is drawn ticked on the tab it was ticked on (the probe cannot read a property, so
    # the grid's own stamp and the hidden user say it).
    assert "dave" not in names(page, USER_NAMES) and len(page["probes"][RO_BOX]) == 1
    page = ro_page(node, tmp_path, RO_HIDE_ON, tab="settings")
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol"]
    assert ro_stamp(page) == "readonly"


def test_read_only_users_are_hidden_in_the_note_after_the_other_hidden_counts(node, tmp_path):
    page = ro_page(node, tmp_path, RO_HIDE_ON + [{"check": ".ea-hide-empty-rows"}])
    assert ro_stamp(page) == "rows,readonly"
    assert names(page, HIDDEN_NOTE)[0].endswith("1 read-only user(s)."), names(page, HIDDEN_NOTE)


def test_without_edit_rights_there_is_no_read_only_box_and_the_note_row_stays_empty(node, tmp_path):
    model = ro_model(capabilities=())
    for tab in ("roles", "settings"):
        page = ro_page(node, tmp_path, tab=tab, model=model)
        assert page["probes"][RO_BOX] == []
    row = page["probes"][".ea-view-options"][0]
    assert "ea-note-only" in row["attrs"]["class"] and "ea-note-empty" in row["attrs"]["class"], row


def test_when_every_user_is_read_only_the_empty_state_names_the_box(node, tmp_path):
    model = ro_model(only_read_only=True)
    page = ro_page(node, tmp_path, RO_HIDE_ON, model=model)
    assert names(page, ".ea-empty") == ["Every user is read-only. " + RO_UNTICK]
    assert page["probes"][".ea-export"][0]["disabled"]
    page = ro_page(node, tmp_path, RO_HIDE_ON + [{"fill": ".ea-filter", "value": "a"}], model=model)
    assert names(page, ".ea-empty") == ["Every user that matches is read-only. " + RO_UNTICK]


def ro_no_ticks_model():
    """dave is read-only; nobody holds a role directly, so the no-ticks boxes can empty the grid."""
    model = ro_model()
    for entry in model["users"]:
        entry["roles"] = []
        entry["inherited"] = {}
    return model


@pytest.mark.parametrize("boxes, plain, with_read_only", [
    ([".ea-hide-empty-rows"],
     'No user shown has a tick. Untick "Hide rows with no ticks" to see them.',
     'No user shown has a tick. Untick "Hide rows with no ticks" or "Hide read-only users" to see them.'),
    ([".ea-hide-empty-columns"],
     'No role column shown has a tick. Untick "Hide columns with no ticks" to see them.',
     'No role column shown has a tick. Untick "Hide columns with no ticks" or "Hide read-only users" '
     'to see them.'),
    ([".ea-hide-empty-rows", ".ea-hide-empty-columns"],
     'No role column shown has a tick. Untick "Hide columns with no ticks" or "Hide rows with no ticks" '
     'to see them.',
     'No role column shown has a tick. Untick "Hide columns with no ticks", "Hide rows with no ticks" '
     'or "Hide read-only users" to see them.'),
])
def test_the_empty_states_for_no_ticks_name_the_read_only_box_only_when_it_hid_someone(
        node, tmp_path, boxes, plain, with_read_only):
    ticks = [{"check": box} for box in boxes]
    page = ro_page(node, tmp_path, ticks, model=ro_no_ticks_model())
    # Without the read-only box the wording is today's, byte for byte.
    assert names(page, ".ea-empty") == [plain]
    page = ro_page(node, tmp_path, ticks + RO_HIDE_ON, model=ro_no_ticks_model())
    assert names(page, ".ea-empty") == [with_read_only]


@pytest.mark.parametrize("tab", ["roles", "settings"])
def test_the_export_follows_the_read_only_box_and_says_so(node, tmp_path, tab):
    page = ro_page(node, tmp_path, RO_HIDE_ON + [{"click": "button.ea-export"}], tab=tab)
    rows = csv_rows(page["downloads"][0])
    assert sorted(row[0] for row in rows[1:]) == ["alice", "bob", "carol"]
    assert "1 read-only user(s) were left out." in page["root_text"]
    assert names(page, ".ea-export") == ["Export filtered CSV"]
    page = ro_page(node, tmp_path, [{"click": "button.ea-export"}], tab=tab)
    assert "read-only user(s) were left out" not in page["root_text"]
    assert names(page, ".ea-export") == ["Export CSV"]


def test_a_read_only_user_with_an_unsaved_change_stays_on_show(node, tmp_path):
    # carol is saved as a native user, staged, and Splunk then reports her as SAML.
    email = 'input.ea-setting-input[data-user="carol"][data-field="email"]'
    steps = [{"click": ".ea-tab", "nth": 1}, {"fill": email, "value": "c@example.com", "change": True},
             {"click": ".ea-reload"}] + RO_HIDE_ON
    page = run_page(node, tmp_path, "user_management", model=ro_model(read_only=()), steps=steps,
                    later_models=[ro_model(read_only=("carol", "dave"))], probe=RO_PROBES)
    assert page["errors"] == [], failures(page)
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol"]
    assert names(page, HIDDEN_NOTE) == ["Hidden: 1 read-only user(s)."]


def test_a_read_only_user_with_a_refused_value_stays_on_show(node, tmp_path):
    # A value too long to stage is held back with its message; it is still unsaved work, so the
    # box must not take it out of view (as Index management keeps an index with a refused value).
    email = 'input.ea-setting-input[data-user="carol"][data-field="email"]'
    steps = [{"click": ".ea-tab", "nth": 1}, {"fill": email, "value": "x" * 5000, "change": True},
             {"click": ".ea-reload"}] + RO_HIDE_ON
    page = run_page(node, tmp_path, "user_management", model=ro_model(read_only=()), steps=steps,
                    later_models=[ro_model(read_only=("carol", "dave"))], probe=RO_PROBES)
    assert page["errors"] == [], failures(page)
    assert sorted(names(page, USER_NAMES)) == ["alice", "bob", "carol"]
    assert names(page, HIDDEN_NOTE) == ["Hidden: 1 read-only user(s)."]


class ReadOnlyIndexes(IndexesGateway):
    """web is one the caller may not write (acl.can_write false), _internal is internal and read-only too."""

    def __init__(self, internal_writable=True):
        self.internal_writable = internal_writable

    def list_indexes(self):
        rows = super().list_indexes()
        rows[0]["acl"]["can_write"] = False
        rows[1]["acl"]["can_write"] = self.internal_writable
        return rows


RO_INDEX_PROBES = [".ea-view-options .ea-check", ".ea-hide-read-only", ".ea-hide-internal", ".ea-table-wrap", ".ea-hidden-note", ".ea-empty",
                   ".ea-export", ".ea-view-options", ".ea-index-name", ".ea-message"]


def ro_indexes_model(**kw):
    return _ok(indexes_core.handle_request("GET", None, ReadOnlyIndexes(**kw)))


def ro_indexes_page(node, tmp_path, steps=(), model=None, **extra):
    return indexes_page(node, tmp_path, list(steps), model=model or ro_indexes_model(),
                        probe=RO_INDEX_PROBES, **extra)


def test_the_index_premise_web_is_read_only_through_the_acl(node, tmp_path):
    model = ro_indexes_model()
    assert {row["name"]: row["editable"] for row in model["indexes"]} == {"web": False, "_internal": True}


def test_the_index_page_hides_read_only_indexes_when_the_box_is_ticked(node, tmp_path):
    page = ro_indexes_page(node, tmp_path)
    assert names(page, ".ea-view-options .ea-check") == [
        "Hide internal indexes", "Hide disabled indexes", "Hide read-only indexes"]
    assert "web" in page["root_text"]
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON + [{"uncheck": ".ea-hide-internal"}])
    assert "web" not in page["root_text"].replace("Hide read-only indexes", "") and "_internal" in page["root_text"]
    assert names(page, ".ea-hidden-note") == [
        '1 read-only index is hidden. Untick "Hide read-only indexes" to show it.']
    assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-hide"] == "readonly"
    assert names(page, ".ea-export") == ["Export filtered CSV"]


def test_both_index_boxes_each_get_their_own_sentence(node, tmp_path):
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON)
    assert names(page, ".ea-hidden-note") == [
        '1 internal index is hidden. Untick "Hide internal indexes" to show it. '
        '1 read-only index is hidden. Untick "Hide read-only indexes" to show it.']
    assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-hide"] == "internal,readonly"
    assert names(page, ".ea-empty")[0] == ('No indexes match these filters. Untick "Hide internal indexes" or '
                                           '"Hide read-only indexes" to see the ones they hide.')


def test_an_index_that_is_internal_and_read_only_is_counted_once_under_internal(node, tmp_path):
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON, model=ro_indexes_model(internal_writable=False))
    assert names(page, ".ea-hidden-note") == [
        '1 internal index is hidden. Untick "Hide internal indexes" to show it. '
        '1 read-only index is hidden. Untick "Hide read-only indexes" to show it.']
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON + [{"uncheck": ".ea-hide-internal"}],
                           model=ro_indexes_model(internal_writable=False))
    assert names(page, ".ea-hidden-note") == [
        '2 read-only indexes are hidden. Untick "Hide read-only indexes" to show them.']


def test_only_read_only_hiding_names_that_box_in_the_empty_state_and_the_export(node, tmp_path):
    model = ro_indexes_model()
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON + [{"uncheck": ".ea-hide-internal"},
                                                          {"fill": ".ea-filter", "value": '"web"'}], model=model)
    assert names(page, ".ea-empty") == [
        'No indexes match these filters. Untick "Hide read-only indexes" to see the read-only ones.']
    assert page["probes"][".ea-export"][0]["disabled"]
    page = ro_indexes_page(node, tmp_path, RO_HIDE_ON + [{"uncheck": ".ea-hide-internal"},
                                                          {"click": ".ea-export"}], model=model)
    assert "1 read-only index(es) were left out." in page["root_text"]
    assert [row[0] for row in csv_rows(page["downloads"][0])[1:]] == ["_internal"]


def test_without_indexes_edit_there_is_no_read_only_box(node, tmp_path):
    model = ro_indexes_model()
    model = dict(model, can_edit=False, indexes=[dict(row, editable=False) for row in model["indexes"]])
    page = ro_indexes_page(node, tmp_path, [], model=model)
    assert page["probes"][".ea-hide-read-only"] == []
    assert names(page, ".ea-view-options .ea-check") == ["Hide internal indexes", "Hide disabled indexes"]


def test_a_read_only_index_with_an_unsaved_change_stays_on_show(node, tmp_path):
    # web is editable when the page loads and read-only once Reload shows it again.
    editable = indexes_model()
    page = ro_indexes_page(node, tmp_path, [type_value(WEB_HOT, "5"), {"click": ".ea-reload"}] + RO_HIDE_ON,
                           model=editable, later_models=[ro_indexes_model()])
    assert "web" in page["root_text"].replace("Hide read-only indexes", "")
    assert "read-only index" not in " ".join(names(page, ".ea-hidden-note"))


# ------------------------------------------- copy a staged value to selected indexes (item 280)

class CopyGateway(IndexesGateway):
    """web, _internal and three more: two the account can change, one it cannot (can_write false).

    ``saved`` overrides a saved setting: {index: {setting: value}}."""

    saved = {}

    def list_indexes(self):
        listed = super(CopyGateway, self).list_indexes()
        template = listed[0]["content"]
        for name, can_write in (("app_logs", True), ("fw", True), ("audit_ro", False)):
            content = dict(template, **self.saved.get(name, {}))
            listed.append({"name": name, "content": content, "acl": {"app": "search", "can_write": can_write}})
        return listed


class FwHoldsFiveGateway(CopyGateway):
    saved = {"fw": {"maxHotBuckets": "5"}}


def copy_model(gateway=CopyGateway):
    return _ok(indexes_core.handle_request("GET", None, gateway()))


def tick_row(name):
    return {"tick": 'input.ea-select-row[data-index="%s"]' % name}


def cell_input(name, field="maxHotBuckets"):
    return 'input.ea-setting-input[data-index="%s"][data-field="%s"]' % (name, field)


def copy_button(name, field="maxHotBuckets"):
    return 'button.ea-copy-selected[data-index="%s"][data-field="%s"]' % (name, field)


STAGE_WEB_FIVE = type_value(WEB_HOT, "5")
COPY_WEB = {"click": copy_button("web")}
SELECT_ALL = {"tick": "input.ea-select-all"}


def copy_page(node, tmp_path, steps, gateway=CopyGateway, **extra):
    extra.setdefault("model", copy_model(gateway))
    return indexes_page(node, tmp_path, steps, **extra)


def visible(page, selector):
    return [e for e in page["probes"][selector] if "hidden" not in e["attrs"]]


def test_every_row_has_a_tick_box_and_a_read_only_one_is_disabled_with_the_reason(node, tmp_path):
    page = copy_page(node, tmp_path, [], probe=["input.ea-select-row", "input.ea-select-all", "td.ea-select-cell"])
    boxes = {e["attrs"]["data-index"]: e for e in page["probes"]["input.ea-select-row"]}
    assert sorted(boxes) == ["app_logs", "audit_ro", "fw", "web"]
    assert [n for n, e in boxes.items() if e["disabled"]] == ["audit_ro"]
    reason = "Splunk does not let your account change this index."
    assert boxes["audit_ro"]["attrs"]["title"] == reason
    cells = {e["attrs"].get("title") for e in page["probes"]["td.ea-select-cell"]}
    assert reason in cells
    head = page["probes"]["input.ea-select-all"]
    assert len(head) == 1 and not head[0]["disabled"]


def test_the_header_box_is_half_ticked_for_some_rows_and_ticks_or_clears_every_row_that_can_change(node, tmp_path):
    some = copy_page(node, tmp_path, [tick_row("web")], probe=["input.ea-select-all"])
    head = some["probes"]["input.ea-select-all"][0]
    assert head["indeterminate"] and not head["checked"] and not head["disabled"]
    every = copy_page(node, tmp_path, [SELECT_ALL], probe=["input.ea-select-all", "input.ea-select-row"])
    assert every["probes"]["input.ea-select-all"][0]["checked"]
    assert {e["attrs"]["data-index"] for e in every["probes"]["input.ea-select-row"] if e["checked"]} == \
        {"web", "app_logs", "fw"}
    none = copy_page(node, tmp_path, [SELECT_ALL, SELECT_ALL], probe=["input.ea-select-all", "input.ea-select-row"])
    assert not any(e["checked"] for e in none["probes"]["input.ea-select-row"])
    assert not none["probes"]["input.ea-select-all"][0]["checked"]
    # A half-ticked header box, ticked, selects them all.
    from_some = copy_page(node, tmp_path, [tick_row("web"), SELECT_ALL], probe=["input.ea-select-all"])
    assert from_some["probes"]["input.ea-select-all"][0]["checked"]


def test_ticking_keeps_the_rows_drawn_where_they_are(node, tmp_path):
    # The focused box is still the one on the page: ticking redraws nothing.
    page = copy_page(node, tmp_path, [tick_row("fw")])
    assert page["active"]["attrs"]["data-index"] == "fw" and "ea-select-row" in page["active"]["classes"]


def test_the_copy_button_names_how_many_rows_it_changes_and_the_source_row_is_not_counted(node, tmp_path):
    page = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw")],
                     probe=[copy_button("web")])
    button = visible(page, copy_button("web"))
    assert [e["text"] for e in button] == ["Copy to 2 selected"]
    assert button[0]["attrs"]["aria-label"] == "Copy to 2 selected: Max hot buckets 5 to 2 selected indexes"
    more = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("web"), tick_row("app_logs"), tick_row("fw")],
                     probe=[copy_button("web")])
    assert [e["text"] for e in visible(more, copy_button("web"))] == ["Copy to 2 selected"], "web is the source"
    one = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("fw")], probe=[copy_button("web")])
    assert visible(one, copy_button("web"))[0]["attrs"]["aria-label"] == \
        "Copy to 1 selected: Max hot buckets 5 to 1 selected index"
    gone = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("fw"), tick_row("fw")], probe=[copy_button("web")])
    assert visible(gone, copy_button("web")) == []


def test_copying_stages_the_value_on_every_selected_row_and_each_is_saved(node, tmp_path):
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw"), COPY_WEB]
    page = copy_page(node, tmp_path, steps + [{"click": ".ea-save"}, {"click": ".ea-review-apply"}],
                     probe=[".ea-save", ".ea-messages"])
    changes = posted(page)[0]["changes"]
    assert sorted((c["index"], c["field"], c["value"], c["previous"]) for c in changes) == [
        ("app_logs", "maxHotBuckets", "5", "3"), ("fw", "maxHotBuckets", "5", "3"),
        ("web", "maxHotBuckets", "5", "3")]
    staged = copy_page(node, tmp_path, steps, probe=[".ea-save", ".ea-messages", ".ea-discard-one",
                                                     cell_input("fw")])
    assert save_label(staged) == ["Save 3 change(s)"]
    assert "Copied Max hot buckets 5 to 2 selected indexes." in staged["root_text"]
    assert staged["probes"][cell_input("fw")][0]["value"] == "5"
    assert len(staged["probes"][".ea-discard-one"]) == 3, "each copied cell has its own x"
    assert posted(staged) == [], "nothing is sent before Apply"


def test_a_copy_to_a_row_that_already_holds_the_value_stages_nothing_for_it_and_says_so(node, tmp_path):
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw"), COPY_WEB]
    page = copy_page(node, tmp_path, steps, gateway=FwHoldsFiveGateway, probe=[".ea-save", ".ea-discard-one"])
    assert save_label(page) == ["Save 2 change(s)"]
    assert "Copied Max hot buckets 5 to 1 selected index." in page["root_text"]
    assert "1 already holds it, so nothing was staged for it." in page["root_text"]
    # The label counted it before the copy: "already holds it" is reported, not predicted.
    label = copy_page(node, tmp_path, steps[:3], gateway=FwHoldsFiveGateway, probe=[copy_button("web")])
    assert [e["text"] for e in visible(label, copy_button("web"))] == ["Copy to 2 selected"]


def test_a_copy_replaces_a_different_staged_value_and_a_refused_text_on_a_target(node, tmp_path):
    steps = [type_value(cell_input("app_logs"), "9"), type_value(cell_input("fw"), "abc"), STAGE_WEB_FIVE,
             tick_row("app_logs"), tick_row("fw"), COPY_WEB]
    page = copy_page(node, tmp_path, steps, probe=[cell_input("app_logs"), cell_input("fw"), ".ea-save",
                                                   ".ea-setting-problem"])
    assert [page["probes"][cell_input(n)][0]["value"] for n in ("app_logs", "fw")] == ["5", "5"]
    assert page["probes"][".ea-setting-problem"] == []
    assert save_label(page) == ["Save 3 change(s)"] and not page["probes"][".ea-save"][0]["disabled"]


def test_a_selected_row_the_filter_hides_is_not_counted_and_not_changed(node, tmp_path):
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw"), {"fill": ".ea-filter", "value": "w"}]
    page = copy_page(node, tmp_path, steps, probe=[copy_button("web")])
    assert [e["text"] for e in visible(page, copy_button("web"))] == ["Copy to 1 selected"]
    copied = copy_page(node, tmp_path, steps + [COPY_WEB])
    assert "1 selected index is hidden by the filters and was not changed." in copied["root_text"]
    done = copy_page(node, tmp_path, steps + [COPY_WEB, {"click": ".ea-save"}, {"click": ".ea-review-apply"}])
    assert sorted(c["index"] for c in posted(done)[0]["changes"]) == ["fw", "web"]
    # The hidden row is still selected: it is ticked again when the filter is cleared.
    back = copy_page(node, tmp_path, steps + [{"fill": ".ea-filter", "value": ""}], probe=["input.ea-select-row"])
    assert {e["attrs"]["data-index"] for e in back["probes"]["input.ea-select-row"] if e["checked"]} == \
        {"app_logs", "fw"}


def test_no_copy_button_for_refused_text_an_unstaged_cell_or_only_the_source_ticked(node, tmp_path):
    page = copy_page(node, tmp_path, [tick_row("fw"), type_value(WEB_HOT, "abc")], probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == []
    page = copy_page(node, tmp_path, [tick_row("fw")], probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == [], "nothing is staged"
    page = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("web")], probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == [], "only the source is ticked"
    # A value staged then typed back to the saved one is not staged: the button goes.
    page = copy_page(node, tmp_path, [tick_row("fw"), STAGE_WEB_FIVE, type_value(WEB_HOT, "3")],
                     probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == []


def test_a_value_changed_to_a_refused_one_removes_the_button_and_keeps_the_x(node, tmp_path):
    page = copy_page(node, tmp_path, [tick_row("fw"), STAGE_WEB_FIVE, type_value(WEB_HOT, "abc")],
                     probe=[".ea-copy-selected", '.ea-discard-one[data-index="web"]'])
    assert page["probes"][".ea-copy-selected"] == []
    assert len(page["probes"]['.ea-discard-one[data-index="web"]']) == 1


def test_a_staged_new_index_can_be_a_source_and_a_target(node, tmp_path):
    clone = [{"click": '.ea-clone[data-index="web"]'}, {"click": STAGE_INDEX}]
    page = copy_page(node, tmp_path, clone + [tick_row("fw")], probe=['.ea-copy-selected[data-index="web_copy"]'])
    shown = visible(page, '.ea-copy-selected[data-index="web_copy"]')
    assert shown and {e["text"] for e in shown} == {"Copy to 1 selected"}, "the clone's copied values count"
    steps = new_index_steps("splktest_x") + [STAGE_WEB_FIVE, tick_row("splktest_x"), COPY_WEB]
    target = copy_page(node, tmp_path, steps + SAVE, post_answer=created_reply("splktest_x"))
    values = posted(target)[0]["new_indexes"][0]["values"]
    assert values == {"maxHotBuckets": "5"}
    empty = copy_page(node, tmp_path, new_index_steps("splktest_x") + [tick_row("fw")],
                      probe=['.ea-copy-selected[data-index="splktest_x"]'])
    assert visible(empty, '.ea-copy-selected[data-index="splktest_x"]') == [], "an empty cell is Splunk's default"


def test_a_copy_that_lowers_retention_shows_the_lower_than_now_note_on_each_line(node, tmp_path):
    keep = "frozenTimePeriodInSecs"
    steps = [type_value(WEB_KEEP, "100"), tick_row("app_logs"), tick_row("fw"),
             {"click": copy_button("web", keep)}, {"click": ".ea-save"}]
    page = copy_page(node, tmp_path, steps)
    assert page["root_text"].count("Lower than now:") == 3


@pytest.mark.parametrize("then", [
    [{"click": '.ea-discard-one[data-index="fw"][data-field="maxHotBuckets"]'}],
    [type_value(cell_input("app_logs", "maxDataSize"), "10")],
    [{"click": ".ea-discard"}],
    [{"click": ".ea-save"}, {"click": ".ea-review-discard"}],
    [{"click": ".ea-reload"}],
])
def test_the_copy_message_goes_with_any_later_change_to_what_is_staged(node, tmp_path, then):
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw"), COPY_WEB]
    page = copy_page(node, tmp_path, steps, probe=[".ea-messages"])
    assert "Copied Max hot buckets 5" in page["root_text"]
    after = copy_page(node, tmp_path, steps + then)
    assert "Copied Max hot buckets 5" not in after["root_text"]


def test_ticking_does_not_clear_the_copy_message_and_reload_clears_the_selection(node, tmp_path):
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), COPY_WEB, tick_row("fw")]
    page = copy_page(node, tmp_path, steps)
    assert "Copied Max hot buckets 5 to 1 selected index." in page["root_text"]
    after = copy_page(node, tmp_path, steps + [{"click": ".ea-reload"}], probe=["input.ea-select-row"])
    assert not any(e["checked"] for e in after["probes"]["input.ea-select-row"])


def test_discarding_changes_keeps_the_selection_and_discarding_a_new_index_drops_it(node, tmp_path):
    page = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("fw"), {"click": ".ea-discard"}],
                     probe=["input.ea-select-row"])
    assert [e["attrs"]["data-index"] for e in page["probes"]["input.ea-select-row"] if e["checked"]] == ["fw"]
    staged = new_index_steps("splktest_x") + [tick_row("splktest_x"), {"click": ".ea-discard-new"}]
    again = copy_page(node, tmp_path, staged + new_index_steps("splktest_x"), probe=["input.ea-select-row"])
    assert not any(e["checked"] for e in again["probes"]["input.ea-select-row"]), "the name is a new row"


def test_without_the_right_to_edit_there_is_no_tick_column(node, tmp_path):
    class ReadOnly(CopyGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}
    page = copy_page(node, tmp_path, [], gateway=ReadOnly, probe=["input.ea-select-row", "input.ea-select-all",
                                                                  "thead th"])
    assert page["probes"]["input.ea-select-row"] == [] and page["probes"]["input.ea-select-all"] == []
    assert [e["text"] for e in page["probes"]["thead th"]][0] == "Index"


def test_pressing_copy_right_after_editing_the_value_copies_the_new_value(node, tmp_path):
    # change fires on mousedown, before the click: the button must survive it, and carry the new value.
    steps = [STAGE_WEB_FIVE, tick_row("app_logs"), tick_row("fw"),
             {"fill": WEB_HOT, "value": "7"}, {"mousedown": copy_button("web"), "hold": True},
             {"fill": WEB_HOT, "value": "7", "change": True}, {"release": True}, {"click": ".ea-save"},
             {"click": ".ea-review-apply"}]
    page = copy_page(node, tmp_path, steps)
    assert sorted((c["index"], c["value"]) for c in posted(page)[0]["changes"]) == [
        ("app_logs", "7"), ("fw", "7"), ("web", "7")]


def test_select_all_on_a_thousand_rows_then_copy_draws_once_and_is_quick(node, tmp_path):
    class Many(CopyGateway):
        def list_indexes(self):
            listed = super(Many, self).list_indexes()
            for n in range(1000):
                listed.append({"name": "bulk%04d" % n, "content": dict(listed[0]["content"]),
                               "acl": {"app": "search", "can_write": True}})
            return listed
    began = time.time()
    page = copy_page(node, tmp_path, [STAGE_WEB_FIVE, SELECT_ALL, COPY_WEB, {"click": ".ea-save"}], gateway=Many,
                     probe=[".ea-save"], timeout=THOUSAND_ROWS_SECONDS)
    assert time.time() - began < THOUSAND_ROWS_SECONDS
    assert "Copied Max hot buckets 5 to 1002 selected indexes." in page["root_text"]
    assert save_label(page) == ["Save 1003 change(s)"]


def test_a_row_still_drawn_after_its_change_is_discarded_is_still_counted_and_copied_to(node, tmp_path):
    # Hide internal indexes keeps a row with an unsaved change. Its x drops the change in place and the
    # row stays on the page until the next redraw, so a copy must reach what the person sees ticked.
    steps = [{"tick": "input.ea-hide-internal"}, type_value(cell_input("_internal"), "9"),
             {"tick": "input.ea-hide-internal"}, tick_row("_internal"), STAGE_WEB_FIVE,
             {"click": '.ea-discard-one[data-index="_internal"][data-field="maxHotBuckets"]'}]
    before = copy_page(node, tmp_path, steps, probe=[copy_button("web"), "input.ea-select-row"])
    assert "_internal" in [e["attrs"]["data-index"] for e in before["probes"]["input.ea-select-row"] if e["checked"]]
    assert [e["text"] for e in visible(before, copy_button("web"))] == ["Copy to 1 selected"]
    page = copy_page(node, tmp_path, steps + [COPY_WEB], probe=[".ea-save", cell_input("_internal")])
    assert "Copied Max hot buckets 5 to 1 selected index." in page["root_text"]
    assert "hidden by the filters" not in page["root_text"]
    assert save_label(page) == ["Save 2 change(s)"]
    assert page["probes"][cell_input("_internal")][0]["value"] == "5"


def test_a_copy_every_selected_index_already_holds_says_what_they_hold(node, tmp_path):
    one = copy_page(node, tmp_path, [STAGE_WEB_FIVE, tick_row("fw"), COPY_WEB], gateway=FwHoldsFiveGateway,
                    probe=[".ea-save", ".ea-messages"])
    assert [e["text"] for e in one["probes"][".ea-messages"]] == [
        "Nothing was staged: 1 selected index already holds Max hot buckets 5."]
    assert save_label(one) == ["Save 1 change(s)"]


def test_the_header_box_counts_only_the_indexes_it_ticks(node, tmp_path):
    page = copy_page(node, tmp_path, [], probe=["input.ea-select-all"])
    assert page["probes"]["input.ea-select-all"][0]["attrs"]["aria-label"] == \
        "Select all 3 indexes shown that you can change"
    # Only the read-only index on show: the box cannot be used and says why.
    none = copy_page(node, tmp_path, [{"fill": ".ea-filter", "value": "audit_ro"}], probe=["input.ea-select-all"])
    box = none["probes"]["input.ea-select-all"][0]
    assert box["disabled"] and box["attrs"]["title"] == box["attrs"]["aria-label"] == \
        "No index shown can be changed by your account"


def test_a_created_index_missing_after_a_failed_reload_is_not_called_hidden(node, tmp_path):
    # The save created it, but the table could not be read again: no filter hides it.
    steps = new_index_steps("splktest_x") + [tick_row("splktest_x"), tick_row("fw")] + SAVE + [STAGE_WEB_FIVE, COPY_WEB]
    page = copy_page(node, tmp_path, steps, post_answer=created_reply("splktest_x"), later_status=503)
    assert "Copied Max hot buckets 5 to 1 selected index." in page["root_text"]
    assert "hidden by the filters" not in page["root_text"]


# --------------------------------- Hide disabled indexes (item 281)

OFF_BOX = ".ea-hide-disabled"
OFF_ON = [{"check": OFF_BOX}]
OFF_PROBES = [".ea-view-options .ea-check", OFF_BOX, ".ea-hide-read-only", ".ea-table-wrap", ".ea-hidden-note",
              ".ea-empty", ".ea-export", ".ea-user-name", ".ea-badge-new", ".ea-save"]
DISABLED_ONE = '1 disabled index is hidden. Untick "Hide disabled indexes" to show it.'
INTERNAL_ONE = '1 internal index is hidden. Untick "Hide internal indexes" to show it.'


class DisabledIndexes(IndexesGateway):
    """web and _internal as IndexesGateway has them, one plain read-only index, and disabled ones:
    old_logs (only disabled), _old (internal too), locked (read-only too) and _gone (all three)."""

    extra = (("old_logs", True, True), ("_old", True, True), ("locked", True, False),
             ("_gone", True, False), ("audit_ro", False, False))

    def list_indexes(self):
        listed = super(DisabledIndexes, self).list_indexes()
        template = listed[0]["content"]
        for name, disabled, can_write in self.extra:
            listed.append({"name": name, "content": dict(template, disabled=disabled),
                           "acl": {"app": "search", "can_write": can_write}})
        return listed


class OneDisabledIndex(DisabledIndexes):
    extra = (("old_logs", True, True),)


def disabled_model(gateway=DisabledIndexes):
    return _ok(indexes_core.handle_request("GET", None, gateway()))


def off_page(node, tmp_path, steps=(), gateway=DisabledIndexes, **extra):
    extra.setdefault("model", disabled_model(gateway))
    return indexes_page(node, tmp_path, list(steps), probe=OFF_PROBES, **extra)


def off_rows(page):
    return sorted(names(page, ".ea-user-name"))


def off_stamp(page):
    return page["probes"][".ea-table-wrap"][0]["attrs"]["data-hide"]


def test_the_disabled_index_premise():
    rows = {row["name"]: (row["internal"], row["disabled"], row["editable"])
            for row in disabled_model()["indexes"]}
    assert rows == {"web": (False, False, True), "_internal": (True, False, True),
                    "old_logs": (False, True, True), "_old": (True, True, True),
                    "locked": (False, True, False), "_gone": (True, True, False),
                    "audit_ro": (False, False, False)}


def test_the_index_page_has_an_unticked_hide_disabled_box_between_the_others(node, tmp_path):
    page = off_page(node, tmp_path)
    assert names(page, ".ea-view-options .ea-check") == [
        "Hide internal indexes", "Hide disabled indexes", "Hide read-only indexes"]
    assert not page["probes"][OFF_BOX][0]["checked"]
    assert "old_logs" in off_rows(page) and off_stamp(page) == "internal"


@pytest.mark.parametrize("gateway, sentence, left", [
    (OneDisabledIndex, DISABLED_ONE, ["web"]),
    (DisabledIndexes, '2 disabled indexes are hidden. Untick "Hide disabled indexes" to show them.',
     ["audit_ro", "web"]),
])
def test_ticking_hide_disabled_takes_the_disabled_rows_out_and_says_so(node, tmp_path, gateway, sentence, left):
    page = off_page(node, tmp_path, OFF_ON, gateway=gateway)
    assert off_rows(page) == left
    note = names(page, ".ea-hidden-note")[0]
    assert note.endswith(sentence), note
    assert off_stamp(page) == "internal,disabled"
    assert names(page, ".ea-export") == ["Export filtered CSV"]
    back = off_page(node, tmp_path, OFF_ON + [{"uncheck": OFF_BOX}], gateway=gateway)
    assert "old_logs" in off_rows(back) and off_stamp(back) == "internal"
    assert "disabled index" not in " ".join(names(back, ".ea-hidden-note"))


def test_the_hide_disabled_box_stays_ticked_over_a_reload(node, tmp_path):
    page = off_page(node, tmp_path, OFF_ON + [{"click": ".ea-reload"}])
    assert page["probes"][OFF_BOX][0]["checked"]
    assert off_rows(page) == ["audit_ro", "web"] and off_stamp(page) == "internal,disabled"


def test_an_index_several_boxes_would_hide_is_counted_once_under_the_first(node, tmp_path):
    both = OFF_ON + [{"check": ".ea-hide-read-only"}]
    page = off_page(node, tmp_path, both)
    assert off_rows(page) == ["web"]
    assert names(page, ".ea-hidden-note") == [
        '3 internal indexes are hidden. Untick "Hide internal indexes" to show them. '
        '2 disabled indexes are hidden. Untick "Hide disabled indexes" to show them. '
        '1 read-only index is hidden. Untick "Hide read-only indexes" to show it.']
    assert off_stamp(page) == "internal,disabled,readonly"
    page = off_page(node, tmp_path, both + [SHOW_INTERNAL])
    assert off_rows(page) == ["_internal", "web"]
    assert names(page, ".ea-hidden-note") == [
        '4 disabled indexes are hidden. Untick "Hide disabled indexes" to show them. '
        '1 read-only index is hidden. Untick "Hide read-only indexes" to show it.']
    page = off_page(node, tmp_path, both + [SHOW_INTERNAL, {"uncheck": OFF_BOX}])
    assert off_rows(page) == ["_internal", "_old", "old_logs", "web"]
    assert names(page, ".ea-hidden-note") == [
        '3 read-only indexes are hidden. Untick "Hide read-only indexes" to show them.']


@pytest.mark.parametrize("filtered, boxes, sentence", [
    ('"old_logs"', OFF_ON, 'Untick "Hide disabled indexes" to see the disabled ones.'),
    # Disabled and read-only: counted under disabled, the only box named.
    ('"locked"', OFF_ON + [{"check": ".ea-hide-read-only"}],
     'Untick "Hide disabled indexes" to see the disabled ones.'),
    ("old", OFF_ON, 'Untick "Hide internal indexes" or "Hide disabled indexes" to see the ones they hide.'),
    ("lo", OFF_ON + [{"check": ".ea-hide-read-only"}], 'Untick "Hide disabled indexes" to see the disabled ones.'),
    ("d", OFF_ON + [{"check": ".ea-hide-read-only"}, SHOW_INTERNAL],
     'Untick "Hide disabled indexes" or "Hide read-only indexes" to see the ones they hide.'),
    ("_", OFF_ON + [{"check": ".ea-hide-read-only"}],
     'Untick "Hide internal indexes", "Hide disabled indexes" or "Hide read-only indexes" to see the ones '
     'they hide.'),
])
def test_the_index_empty_state_names_the_boxes_that_hid_something(node, tmp_path, filtered, boxes, sentence):
    page = off_page(node, tmp_path, boxes + [{"fill": ".ea-filter", "value": filtered}])
    assert names(page, ".ea-empty") == ["No indexes match these filters. " + sentence]
    assert page["probes"][".ea-export"][0]["disabled"]


def test_the_index_export_leaves_the_disabled_rows_out_and_says_so(node, tmp_path):
    steps = OFF_ON + [{"check": ".ea-hide-read-only"}, {"click": ".ea-export"}]
    page = off_page(node, tmp_path, steps)
    assert [row[0] for row in csv_rows(page["downloads"][0])[1:]] == ["web"]
    text = page["root_text"]
    internal, disabled, read_only = (text.index("%d %s index(es) were left out." % pair)
                                     for pair in ((3, "internal"), (2, "disabled"), (1, "read-only")))
    assert internal < disabled < read_only
    plain = off_page(node, tmp_path, [{"click": ".ea-export"}])
    assert "disabled index(es) were left out" not in plain["root_text"]


@pytest.mark.parametrize("typed", ["5", "abc"], ids=["staged", "refused"])
def test_a_disabled_index_with_unsaved_work_stays_on_show_until_it_is_discarded(node, tmp_path, typed):
    steps = [type_value(cell_input("old_logs"), typed)] + OFF_ON
    page = off_page(node, tmp_path, steps)
    assert "old_logs" in off_rows(page)
    assert names(page, ".ea-hidden-note")[0].endswith(DISABLED_ONE)   # locked only
    discard = {"click": '.ea-discard-one[data-index="old_logs"][data-field="maxHotBuckets"]'}
    again = off_page(node, tmp_path, steps + [discard, {"uncheck": OFF_BOX}] + OFF_ON)
    assert "old_logs" not in off_rows(again)


def test_a_staged_clone_of_a_disabled_index_is_not_hidden(node, tmp_path):
    steps = [{"click": '.ea-clone[data-index="old_logs"]'}, {"click": STAGE_INDEX}] + OFF_ON
    page = off_page(node, tmp_path, steps)
    assert "old_logs_copy" in off_rows(page) and "old_logs" not in off_rows(page)
    assert names(page, ".ea-badge-new") == ["new, copy of old_logs"]


def test_hide_disabled_works_without_indexes_edit(node, tmp_path):
    model = disabled_model()
    model = dict(model, can_edit=False, indexes=[dict(row, editable=False) for row in model["indexes"]])
    page = off_page(node, tmp_path, OFF_ON, model=model)
    assert page["probes"][".ea-hide-read-only"] == []
    assert names(page, ".ea-view-options .ea-check") == ["Hide internal indexes", "Hide disabled indexes"]
    assert off_rows(page) == ["audit_ro", "web"]
    assert off_stamp(page) == "internal,disabled"


def test_a_copy_does_not_reach_a_selected_index_that_hide_disabled_took_away(node, tmp_path):
    steps = [SHOW_INTERNAL, tick_row("_internal"), tick_row("old_logs")] + OFF_ON + [STAGE_WEB_FIVE, COPY_WEB]
    page = off_page(node, tmp_path, steps)
    assert "1 selected index is hidden by the filters and was not changed." in page["root_text"]
    done = off_page(node, tmp_path, steps + [{"click": ".ea-save"}, {"click": ".ea-review-apply"}])
    assert sorted(c["index"] for c in posted(done)[0]["changes"]) == ["_internal", "web"]


class DisabledRoleIndexes(RolesGateway):
    """RolesGateway with disabled indexes: zz_old (ticked on admin), _zz (internal too), and zz_live,
    enabled, that no role ticks. ``disabled`` empty makes them all enabled."""

    disabled = ("zz_old", "_zz")

    def list_roles(self):
        roles = super(DisabledRoleIndexes, self).list_roles()
        roles[0]["content"]["srchIndexesAllowed"] = ["main", "web", "zz_old", "zz*"]
        return roles

    def list_indexes(self):
        return [{"name": name, "content": {"datatype": "event", "disabled": name in self.disabled}}
                for name in ("main", "web", "_internal", "zz_old", "_zz", "zz_live")]


class NoDisabledRoleIndexes(DisabledRoleIndexes):
    disabled = ()


ROLE_PROBES = [GRID_NAMES, ".ea-view-options .ea-check", OFF_BOX, ".ea-table-wrap", ".ea-hidden-note",
               ".ea-empty", ".ea-export"]
COLUMN_FILTER = ".ea-column-filter"
# Role management's Reload has no class of its own: the toolbar's second button, after Export.
ROLES_RELOAD = {"click": ".ea-actions .btn", "nth": 1}
ROWS_BOX, COLUMNS_BOX = ".ea-hide-empty-rows", ".ea-hide-empty-columns"


def off_roles_model(gateway=DisabledRoleIndexes):
    return _ok(core.handle_request("GET", None, gateway()))


def off_roles_page(node, tmp_path, steps=(), gateway=DisabledRoleIndexes, **extra):
    extra.setdefault("model", off_roles_model(gateway))
    page = run_page(node, tmp_path, "role_management", steps=list(steps), probe=ROLE_PROBES, **extra)
    assert page["errors"] == [], failures(page)
    return page


def test_the_role_index_columns_premise():
    tab = off_roles_model()["tabs"][0]
    got = {c["name"]: (c["kind"], c["internal"], c["disabled"]) for c in tab["columns"]}
    assert got["zz_old"] == ("known", False, True) and got["_zz"] == ("known", True, True)
    assert got["zz_live"] == ("known", False, False) and got["zz*"] == ("wildcard", False, False)


def test_role_management_offers_hide_disabled_only_where_a_tab_has_a_disabled_index(node, tmp_path):
    page = off_roles_page(node, tmp_path)
    assert names(page, ".ea-view-options .ea-check") == [
        "Hide rows with no ticks", "Hide columns with no ticks", "Hide internal indexes",
        "Hide disabled indexes"]
    assert not page["probes"][OFF_BOX][0]["checked"]
    assert "zz_old" in names(page, GRID_NAMES)
    assert off_stamp(page) == "internal"
    # Either choice in Show has the same columns.
    assert len(off_roles_page(node, tmp_path, [SHOW_DEFAULT])["probes"][OFF_BOX]) == 1
    for tab in (TAB_CAPS, TAB_ROLES):
        assert off_roles_page(node, tmp_path, [tab])["probes"][OFF_BOX] == []
    none = off_roles_page(node, tmp_path, gateway=NoDisabledRoleIndexes)
    assert none["probes"][OFF_BOX] == []


def test_role_management_hides_disabled_index_columns_even_when_a_role_ticks_them(node, tmp_path):
    page = off_roles_page(node, tmp_path, OFF_ON)
    shown = names(page, GRID_NAMES)
    assert "zz_old" not in shown and "_zz" not in shown
    assert {"main", "web", "zz_live", "zz*"} <= set(shown)
    # _zz is internal and disabled: counted under internal only.
    assert names(page, ".ea-hidden-note") == ["Hidden: 2 internal index column(s), 1 disabled index column(s)."]
    assert off_stamp(page) == "internal,disabled"
    assert names(page, ".ea-export") == ["Export filtered CSV"]
    page = off_roles_page(node, tmp_path, OFF_ON + [SHOW_INTERNAL])
    assert names(page, ".ea-hidden-note") == ["Hidden: 2 disabled index column(s)."]
    assert off_stamp(page) == "disabled"


def test_the_disabled_count_comes_before_the_no_ticks_counts(node, tmp_path):
    page = off_roles_page(node, tmp_path, OFF_ON + [{"check": COLUMNS_BOX}])
    note = names(page, ".ea-hidden-note")[0]
    assert note.startswith("Hidden: 2 internal index column(s), 1 disabled index column(s), "), note
    assert note.endswith("column(s) with no ticks."), note
    assert off_stamp(page) == "internal,disabled,columns"


def test_the_roles_export_leaves_the_disabled_columns_out_and_says_so(node, tmp_path):
    page = off_roles_page(node, tmp_path, OFF_ON + [{"click": "button.ea-export"}])
    head = csv_rows(page["downloads"][0])[0]
    assert "zz_live" in head and "zz_old" not in head
    assert "1 disabled index column(s) were left out." in page["root_text"]


def test_a_disabled_column_with_an_unsaved_tick_stays_on_show(node, tmp_path):
    page = off_roles_page(node, tmp_path, [{"check": cellbox("user", "zz_old")}] + OFF_ON)
    assert "zz_old" in names(page, GRID_NAMES) and "_zz" not in names(page, GRID_NAMES)
    assert names(page, ".ea-hidden-note") == ["Hidden: 2 internal index column(s)."]
    # The change is to the other attribute: the column shown has none, so it is hidden.
    page = off_roles_page(node, tmp_path, [{"check": cellbox("user", "zz_old")}, SHOW_DEFAULT] + OFF_ON)
    assert "zz_old" not in names(page, GRID_NAMES)


def test_the_empty_grid_names_each_index_box_only_when_it_hid_a_column(node, tmp_path):
    only_old = {"fill": COLUMN_FILTER, "value": "zz_old"}
    page = off_roles_page(node, tmp_path, OFF_ON + [only_old])
    assert names(page, ".ea-empty") == [
        'The boxes above hide every column. Untick "Hide disabled indexes" to see them.']
    # The rows box hid no column: unticking it alone would leave the same empty grid, so it is not named.
    rows_too = OFF_ON + [{"check": ROWS_BOX}, only_old]
    page = off_roles_page(node, tmp_path, rows_too)
    assert names(page, ".ea-empty") == [
        'The boxes above hide every column. Untick "Hide disabled indexes" to see them.']
    page = off_roles_page(node, tmp_path, rows_too + [{"uncheck": ROWS_BOX}])
    assert names(page, ".ea-empty") == [
        'The boxes above hide every column. Untick "Hide disabled indexes" to see them.']
    page = off_roles_page(node, tmp_path, rows_too + [{"uncheck": OFF_BOX}])
    assert names(page, ".ea-empty") == [] and "zz_old" in names(page, GRID_NAMES)
    # The columns box takes "zz_live" and the disabled box "zz_old".
    two = {"fill": COLUMN_FILTER, "value": "zz_"}
    page = off_roles_page(node, tmp_path, OFF_ON + [{"check": COLUMNS_BOX}, two])
    assert names(page, ".ea-empty") == [
        'No column shown has a tick. Untick "Hide columns with no ticks" or "Hide disabled indexes" '
        'to see them.']
    every = {"fill": COLUMN_FILTER, "value": "zz"}
    page = off_roles_page(node, tmp_path, OFF_ON + [{"check": COLUMNS_BOX}, {"check": ROWS_BOX}, every])
    assert "zz*" in names(page, GRID_NAMES), "a wildcard is a grant: it stays, so this grid is not empty"


def test_the_empty_grid_names_both_index_boxes_in_order(node, tmp_path):
    class NoWildcard(DisabledRoleIndexes):
        def list_roles(self):
            return RolesGateway.list_roles(self)

    steps = OFF_ON + [{"check": COLUMNS_BOX}, {"check": ROWS_BOX}, {"fill": COLUMN_FILTER, "value": "zz"}]
    page = off_roles_page(node, tmp_path, steps, gateway=NoWildcard)
    assert names(page, ".ea-empty") == [
        'No column shown has a tick. Untick "Hide columns with no ticks", "Hide internal indexes", '
        '"Hide disabled indexes" or "Hide rows with no ticks" to see them.']


def test_a_reload_that_leaves_no_disabled_index_drops_the_box_and_what_it_hid(node, tmp_path):
    page = off_roles_page(node, tmp_path, OFF_ON + [ROLES_RELOAD],
                          later_models=[off_roles_model(NoDisabledRoleIndexes)])
    assert page["probes"][OFF_BOX] == []
    assert "zz_old" in names(page, GRID_NAMES)
    assert names(page, ".ea-hidden-note") == ["Hidden: 2 internal index column(s)."]
    assert off_stamp(page) == "internal"


# ------------------------------------------- copy a staged setting to selected users (item 284)

class SettingsGateway(UsersGateway):
    """alice and bob (above), carol and dan who can be changed, and sam who signs in through SAML.

    ``saved`` overrides a user's saved content: {user: {field: value}}."""

    saved = {}

    def list_users(self):
        listed = super(SettingsGateway, self).list_users()
        for name, kind in (("carol", "Splunk"), ("dan", "Splunk"), ("sam", "SAML")):
            listed.append({"name": name, "content": {
                "type": kind, "roles": ["user"], "realname": "", "email": "", "tz": "", "defaultApp": "launcher",
                "defaultAppIsUserOverride": False, "defaultAppSourceRole": "system", "locked-out": False}})
        for entry in listed:
            entry["content"].update(self.saved.get(entry["name"], {}))
        return listed


class CarolHoldsLondonGateway(SettingsGateway):
    saved = {"carol": {"tz": "Europe/London"}}


class CarolOwnAppGateway(SettingsGateway):
    saved = {"carol": {"defaultApp": "search", "defaultAppIsUserOverride": True, "defaultAppSourceRole": "user"}}


def settings_model(gateway=SettingsGateway):
    return _ok(users_core.handle_request("GET", None, gateway()))


def settings_page(node, tmp_path, steps, gateway=SettingsGateway, tab=True, **extra):
    extra.setdefault("model", settings_model(gateway))
    page = run_page(node, tmp_path, "user_management", steps=([SETTINGS] if tab else []) + steps, **extra)
    assert page["errors"] == [], failures(page)
    return page


SAVED = {"results": [], "updated": 3, "unchanged": 0, "failed": 0}


def tick_user(name):
    return {"tick": 'input.ea-select-user[data-user="%s"]' % name}


def user_field(name, field="tz"):
    return '.ea-setting-input[data-user="%s"][data-field="%s"]' % (name, field)


def user_copy(name, field="tz"):
    return 'button.ea-copy-selected[data-user="%s"][data-field="%s"]' % (name, field)


LONDON = "Europe/London"
ALICE_LONDON = type_value(user_field("alice"), LONDON)
ALICE_COPY = {"click": user_copy("alice")}
TWO_TICKED = [ALICE_LONDON, tick_user("carol"), tick_user("dan")]


def ticked(page):
    return sorted(e["attrs"]["data-user"] for e in page["probes"]["input.ea-select-user"] if e["checked"])


def test_every_user_has_a_tick_box_and_a_read_only_one_is_disabled_with_the_reason(node, tmp_path):
    page = settings_page(node, tmp_path, [], probe=["input.ea-select-user", "input.ea-select-all",
                                                    "td.ea-select-cell", "thead th"])
    boxes = {e["attrs"]["data-user"]: e for e in page["probes"]["input.ea-select-user"]}
    assert sorted(boxes) == ["alice", "bob", "carol", "dan", "sam"]
    assert [n for n, e in boxes.items() if e["disabled"]] == ["sam"]
    reason = [u for u in settings_model()["users"] if u["name"] == "sam"][0]["reason"]
    assert reason and boxes["sam"]["attrs"]["title"] == reason
    assert reason in {e["attrs"].get("title") for e in page["probes"]["td.ea-select-cell"]}
    assert boxes["carol"]["attrs"]["aria-label"] == "Select user carol"
    head = page["probes"]["input.ea-select-all"]
    assert len(head) == 1 and not head[0]["disabled"]
    assert head[0]["attrs"]["aria-label"] == "Select all 4 users shown that you can change"
    assert [e["text"] for e in page["probes"]["thead th"]][:2] == ["", "User"]


def test_the_users_header_box_is_half_ticked_for_some_and_ticks_or_clears_every_user_that_can_change(node, tmp_path):
    watched = ["input.ea-select-all", "input.ea-select-user", ".ea-table-wrap"]
    some = settings_page(node, tmp_path, [tick_user("carol")], probe=watched)
    head = some["probes"]["input.ea-select-all"][0]
    assert head["indeterminate"] and not head["checked"]
    assert some["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "1"
    every = settings_page(node, tmp_path, [tick_user("carol"), SELECT_ALL], probe=watched)
    assert every["probes"]["input.ea-select-all"][0]["checked"]
    assert ticked(every) == ["alice", "bob", "carol", "dan"]
    none = settings_page(node, tmp_path, [SELECT_ALL, SELECT_ALL], probe=watched)
    assert ticked(none) == [] and not none["probes"]["input.ea-select-all"][0]["checked"]
    assert none["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "0"
    # Only the SAML user on show: the box cannot be used and says why.
    cannot = settings_page(node, tmp_path, [{"fill": ".ea-filter", "value": "sam"}], probe=watched)
    box = cannot["probes"]["input.ea-select-all"][0]
    assert box["disabled"] and box["attrs"]["title"] == box["attrs"]["aria-label"] == \
        "No user shown can be changed by your account"


def test_ticking_a_user_keeps_the_table_drawn_where_it_is(node, tmp_path):
    page = settings_page(node, tmp_path, [tick_user("carol")])
    assert page["active"]["attrs"]["data-user"] == "carol" and "ea-select-user" in page["active"]["classes"]


def test_the_user_copy_button_counts_the_other_selected_users(node, tmp_path):
    two = settings_page(node, tmp_path, TWO_TICKED + [tick_user("alice")], probe=[user_copy("alice")])
    button = visible(two, user_copy("alice"))
    assert [e["text"] for e in button] == ["Copy to 2 selected"], "alice is the source"
    assert button[0]["attrs"]["aria-label"] == \
        "Copy to 2 selected: Time zone Europe/London to 2 selected users"
    one = settings_page(node, tmp_path, [ALICE_LONDON, tick_user("carol")], probe=[user_copy("alice")])
    assert visible(one, user_copy("alice"))[0]["attrs"]["aria-label"] == \
        "Copy to 1 selected: Time zone Europe/London to 1 selected user"
    gone = settings_page(node, tmp_path, [ALICE_LONDON, tick_user("carol"), tick_user("carol")],
                         probe=[user_copy("alice")])
    assert visible(gone, user_copy("alice")) == []


def test_copying_a_setting_stages_it_on_every_selected_user_and_each_is_saved(node, tmp_path):
    steps = TWO_TICKED + [ALICE_COPY]
    staged = settings_page(node, tmp_path, steps, probe=[".ea-save", ".ea-discard-one", user_field("dan"),
                                                         ".ea-tab-count"])
    assert save_label(staged) == ["Save 3 change(s)"]
    assert "Copied Time zone Europe/London to 2 selected users." in staged["root_text"]
    assert staged["probes"][user_field("dan")][0]["value"] == LONDON
    assert len(staged["probes"][".ea-discard-one"]) == 3, "each copied cell has its own x"
    assert [e["text"] for e in staged["probes"][".ea-tab-count"]] == ["3"]
    assert posted(staged) == [], "nothing is sent before Apply"
    assert staged["active"]["attrs"]["data-user"] == "alice" and "ea-copy-selected" in staged["active"]["classes"]
    done = settings_page(node, tmp_path, steps + SAVE)
    assert sorted((c["user"], c["field"], c["value"], c["previous"]) for c in posted(done)[0]["changes"]) == [
        ("alice", "tz", LONDON, ""), ("carol", "tz", LONDON, ""), ("dan", "tz", LONDON, "")]


@pytest.mark.parametrize("field,value,previous,words", [
    ("realname", "Sam Smith", "", "Full name Sam Smith"),
    ("email", "team@example.com", "", "Email team@example.com"),
    ("tz", "Asia/Tokyo", "", "Time zone Asia/Tokyo"),
    ("defaultApp", "search", "", "Default app search"),
])
def test_each_of_the_four_settings_can_be_copied(node, tmp_path, field, value, previous, words):
    steps = [type_value(user_field("alice", field), value), tick_user("carol"),
             {"click": user_copy("alice", field)}]
    page = settings_page(node, tmp_path, steps + SAVE)
    sent = {c["user"]: c for c in posted(page)[0]["changes"]}
    assert (sent["carol"]["field"], sent["carol"]["value"], sent["carol"]["previous"]) == (field, value, previous)
    staged = settings_page(node, tmp_path, steps)
    assert "Copied %s to 1 selected user." % words in staged["root_text"]


def test_an_emptied_setting_and_role_default_are_copied_like_any_value(node, tmp_path):
    class Set(SettingsGateway):
        saved = {"carol": {"tz": "Asia/Tokyo"}}
    empty = [type_value(user_field("bob"), ""), tick_user("carol"), {"click": user_copy("bob")}]
    page = settings_page(node, tmp_path, empty, gateway=Set, probe=[user_field("carol")])
    assert page["probes"][user_field("carol")][0]["value"] == ""
    assert "Copied Time zone (empty) to 1 selected user." in page["root_text"]
    done = settings_page(node, tmp_path, empty + SAVE, gateway=Set)
    assert ("carol", "", "Asia/Tokyo") in [(c["user"], c["value"], c["previous"]) for c in posted(done)[0]["changes"]]
    app = user_field("bob", "defaultApp")
    role_default = [type_value(app, ""), tick_user("carol"), {"click": user_copy("bob", "defaultApp")}]
    page = settings_page(node, tmp_path, role_default + SAVE, gateway=CarolOwnAppGateway)
    assert ("carol", "", "search") in [(c["user"], c["value"], c["previous"]) for c in posted(page)[0]["changes"]]
    said = settings_page(node, tmp_path, role_default, gateway=CarolOwnAppGateway)
    assert "Copied Default app (role default) to 1 selected user." in said["root_text"]


def test_a_copy_to_a_user_who_already_holds_the_value_stages_nothing_for_them_and_says_so(node, tmp_path):
    some = settings_page(node, tmp_path, TWO_TICKED + [ALICE_COPY], gateway=CarolHoldsLondonGateway,
                         probe=[".ea-save"])
    assert save_label(some) == ["Save 2 change(s)"]
    assert "Copied Time zone Europe/London to 1 selected user." in some["root_text"]
    assert "1 already holds it, so nothing was staged for it." in some["root_text"]
    every = settings_page(node, tmp_path, [ALICE_LONDON, tick_user("carol"), ALICE_COPY],
                          gateway=CarolHoldsLondonGateway, probe=[".ea-save", ".ea-messages"])
    assert [e["text"] for e in every["probes"][".ea-messages"]] == [
        "Nothing was staged: 1 selected user already holds Time zone Europe/London."]
    assert save_label(every) == ["Save 1 change(s)"]


def test_a_copy_replaces_a_different_staged_value_and_a_refused_text_on_a_selected_user(node, tmp_path):
    name = user_field("carol", "realname")
    steps = [type_value(user_field("carol", "realname"), "Other"),
             type_value(user_field("dan", "realname"), "x" * 1024),
             type_value(user_field("alice", "realname"), "Ops"),
             tick_user("carol"), tick_user("dan"), {"click": user_copy("alice", "realname")}]
    page = settings_page(node, tmp_path, steps, probe=[name, user_field("dan", "realname"), ".ea-save",
                                                       ".ea-setting-problem"])
    assert [page["probes"][s][0]["value"] for s in (name, user_field("dan", "realname"))] == ["Ops", "Ops"]
    assert page["probes"][".ea-setting-problem"] == []
    assert save_label(page) == ["Save 3 change(s)"]
    # The saved value copied over a staged one drops it, as typing it back would.
    back = [type_value(user_field("carol"), "Asia/Tokyo"), type_value(user_field("alice"), "x"),
            type_value(user_field("alice"), LONDON), tick_user("carol"), ALICE_COPY]
    dropped = settings_page(node, tmp_path, back, gateway=CarolHoldsLondonGateway,
                            probe=[user_field("carol"), ".ea-save"])
    assert dropped["probes"][user_field("carol")][0]["value"] == LONDON
    assert save_label(dropped) == ["Save 1 change(s)"]


@pytest.mark.parametrize("hide", [
    {"fill": ".ea-filter", "value": "a"},          # alice, carol, dan and sam have an "a"; bob does not
    {"fill": ".ea-inactive-days", "value": "30"},  # only those who have gone 30 days
])
def test_a_selected_user_the_filters_hide_is_not_counted_or_changed(node, tmp_path, hide):
    model = settings_model()
    model["last_login_reported"] = True
    for user in model["users"]:
        recent = user["name"] == "bob"
        user.update(last_login_status="signed_in" if recent else "never", last_login=1 if recent else None,
                    last_login_days=0 if recent else None)
    steps = [ALICE_LONDON, tick_user("bob"), tick_user("carol"), hide]
    page = settings_page(node, tmp_path, steps, model=model, probe=[user_copy("alice")])
    assert [e["text"] for e in visible(page, user_copy("alice"))] == ["Copy to 1 selected"]
    done = settings_page(node, tmp_path, steps + [ALICE_COPY] + SAVE, model=model)
    assert sorted(c["user"] for c in posted(done)[0]["changes"]) == ["alice", "carol"]
    copied = settings_page(node, tmp_path, steps + [ALICE_COPY], model=model)
    assert "1 selected user is hidden by the filters and was not changed." in copied["root_text"]
    back = settings_page(node, tmp_path, steps + [dict(hide, value="")], model=model,
                         probe=["input.ea-select-user"])
    assert ticked(back) == ["bob", "carol"]


def test_a_copy_pressed_before_a_typed_filter_has_redrawn_reaches_the_users_on_screen(node, tmp_path):
    steps = [ALICE_LONDON, tick_user("carol"), {"fill": ".ea-filter", "value": "alice", "drain": False},
             dict(ALICE_COPY, drain=False)]
    page = settings_page(node, tmp_path, steps)
    assert "Copied Time zone Europe/London to 1 selected user." in page["root_text"]
    assert "hidden by the filters" not in page["root_text"]


def test_no_user_copy_button_for_refused_text_an_unstaged_cell_or_only_the_source_ticked(node, tmp_path):
    long_name = type_value(user_field("alice", "realname"), "x" * 1024)
    for steps, why in (([tick_user("carol"), long_name], "refused"), ([tick_user("carol")], "nothing is staged"),
                       ([ALICE_LONDON, tick_user("alice")], "only the source is ticked"),
                       ([tick_user("carol"), ALICE_LONDON, type_value(user_field("alice"), "")], "typed back")):
        page = settings_page(node, tmp_path, steps, probe=[".ea-copy-selected"])
        assert visible(page, ".ea-copy-selected") == [], why
    turned = settings_page(node, tmp_path, [tick_user("carol"),
                                            type_value(user_field("alice", "realname"), "Ops"), long_name],
                           probe=[".ea-copy-selected", '.ea-discard-one[data-user="alice"]'])
    assert turned["probes"][".ea-copy-selected"] == []
    assert len(turned["probes"]['.ea-discard-one[data-user="alice"]']) == 1
    crossed = settings_page(node, tmp_path, [tick_user("carol"), ALICE_LONDON,
                                             {"click": '.ea-discard-one[data-user="alice"][data-field="tz"]'}],
                            probe=[".ea-copy-selected"])
    assert crossed["probes"][".ea-copy-selected"] == []


def test_pressing_copy_right_after_editing_a_setting_copies_the_new_value(node, tmp_path):
    steps = TWO_TICKED + [{"fill": user_field("alice"), "value": "Asia/Tokyo"},
                          {"mousedown": user_copy("alice"), "hold": True},
                          {"fill": user_field("alice"), "value": "Asia/Tokyo", "change": True},
                          {"release": True}] + SAVE
    page = settings_page(node, tmp_path, steps)
    assert sorted((c["user"], c["value"]) for c in posted(page)[0]["changes"]) == [
        ("alice", "Asia/Tokyo"), ("carol", "Asia/Tokyo"), ("dan", "Asia/Tokyo")]


def test_the_copy_message_is_not_taken_away_under_a_pressed_mouse_button(node, tmp_path):
    # change fires on mousedown: removing the message then would move the control being clicked, and
    # a browser would drop the click. It goes once the button is up.
    pressed = TWO_TICKED + [ALICE_COPY, {"mousedown": user_copy("alice"), "hold": True},
                            type_value(user_field("alice"), "Asia/Tokyo")]
    held = settings_page(node, tmp_path, pressed, probe=[".ea-messages"])
    assert "Copied Time zone Europe/London" in held["probes"][".ea-messages"][0]["text"]
    released = settings_page(node, tmp_path, pressed + [{"release": True}], probe=[".ea-messages"])
    assert [e["text"] for e in released["probes"][".ea-messages"]] == [
        "Copied Time zone Asia/Tokyo to 2 selected users."]
    other = TWO_TICKED + [ALICE_COPY, {"mousedown": ".ea-filter", "hold": True},
                          type_value(user_field("bob", "email"), "b@example.com"), {"release": True}]
    after = settings_page(node, tmp_path, other, probe=[".ea-messages"])
    assert [e["text"] for e in after["probes"][".ea-messages"]] == [""]


def test_index_managements_copy_message_also_waits_for_the_mouse_button(node, tmp_path):
    pressed = [STAGE_WEB_FIVE, tick_row("fw"), COPY_WEB, {"mousedown": copy_button("web"), "hold": True},
               type_value(WEB_HOT, "7")]
    held = copy_page(node, tmp_path, pressed, probe=[".ea-messages"])
    assert "Copied Max hot buckets 5" in held["probes"][".ea-messages"][0]["text"]
    released = copy_page(node, tmp_path, pressed + [{"release": True}], probe=[".ea-messages"])
    assert [e["text"] for e in released["probes"][".ea-messages"]] == [
        "Copied Max hot buckets 7 to 1 selected index."]


def held_on(selector):
    return {"mousedown": selector, "hold": True}


def test_a_copy_button_that_would_grow_or_shrink_a_row_waits_for_the_mouse_button(node, tmp_path):
    # The change that typing ends with fires as the mouse goes down on a tick box in a row below: a
    # button added there and then moves that box from under the pointer and the click misses it.
    bob = 'input.ea-select-user[data-user="bob"]'
    grow = [tick_user("carol"), held_on(bob), ALICE_LONDON]
    assert settings_page(node, tmp_path, grow, probe=[user_copy("alice")])["probes"][user_copy("alice")] == []
    after = settings_page(node, tmp_path, grow + [{"release": True}], probe=[user_copy("alice")])
    assert [e["text"] for e in visible(after, user_copy("alice"))] == ["Copy to 1 selected"]
    shrink = [tick_user("carol"), ALICE_LONDON, held_on(bob), type_value(user_field("alice"), "")]
    held = settings_page(node, tmp_path, shrink, probe=[user_copy("alice")])
    assert len(visible(held, user_copy("alice"))) == 1
    after = settings_page(node, tmp_path, shrink + [{"release": True}], probe=[user_copy("alice")])
    assert after["probes"][user_copy("alice")] == []


def test_a_copy_button_waiting_for_the_mouse_is_not_added_twice_when_the_click_redraws(node, tmp_path):
    steps = [tick_user("carol"), held_on(".ea-save"), ALICE_LONDON, {"release": True}]
    page = settings_page(node, tmp_path, steps + [{"click": ".ea-review-keep"}], probe=[user_copy("alice")])
    assert len(page["probes"][user_copy("alice")]) == 1
    gone = settings_page(node, tmp_path, [tick_user("carol"), held_on(".ea-reload"), ALICE_LONDON,
                                          {"release": True}], probe=[user_copy("alice")])
    assert len(gone["probes"][user_copy("alice")]) == 1 and visible(gone, user_copy("alice")) == []


def test_index_managements_copy_button_also_waits_for_the_mouse_button(node, tmp_path):
    steps = [tick_row("fw"), held_on('input.ea-select-row[data-index="app_logs"]'), STAGE_WEB_FIVE]
    assert copy_page(node, tmp_path, steps, probe=[copy_button("web")])["probes"][copy_button("web")] == []
    after = copy_page(node, tmp_path, steps + [{"release": True}], probe=[copy_button("web")])
    assert [e["text"] for e in visible(after, copy_button("web"))] == ["Copy to 1 selected"]


def test_choosing_from_a_list_or_ending_a_drag_does_not_leave_an_old_copy_message(node, tmp_path):
    copied = TWO_TICKED + [ALICE_COPY]
    # The list opens on mousedown: a choice made in it does not wait for a mouseup.
    app = user_field("bob", "defaultApp")
    chosen = settings_page(node, tmp_path, copied + [held_on(app), type_value(app, "search")],
                           probe=[".ea-messages"])
    assert [e["text"] for e in chosen["probes"][".ea-messages"]] == [""]
    # A browser sends dragend, and no mouseup, at the end of a drag.
    dragged = settings_page(node, tmp_path, copied + [held_on(".ea-user-open"), {"release": "drag"},
                                                      type_value(user_field("bob", "email"), "b@example.com")],
                            probe=[".ea-messages"])
    assert [e["text"] for e in dragged["probes"][".ea-messages"]] == [""]


COPIED = "Copied Time zone Europe/London"


@pytest.mark.parametrize("then", [
    [type_value(user_field("bob", "email"), "bob@example.com")],
    [{"click": '.ea-discard-one[data-user="carol"][data-field="tz"]'}],
    [{"click": ".ea-save"}, {"click": ".ea-review-discard"}],
    [{"click": ".ea-tab", "nth": 0}, {"check": '.ea-cell input[data-user="alice"][data-item="admin"]'}],
    [{"click": ".ea-tab", "nth": 0}, {"tick": "input.ea-select-column"}],
    [{"check": 'input.ea-action[data-user="alice"][data-action="force_password_change"]'}],
    [{"click": ".ea-discard"}],
    [{"click": ".ea-reload"}],
    [{"click": ".ea-save"}, {"click": ".ea-review-apply"}],
], ids=["field", "cell-x", "review-x", "role-tick", "column-tick", "action", "discard", "reload", "save"])
def test_the_user_copy_message_goes_with_any_later_change_to_what_is_staged(node, tmp_path, then):
    steps = TWO_TICKED + [ALICE_COPY]
    assert COPIED in settings_page(node, tmp_path, steps)["root_text"], "the premise"
    assert COPIED not in settings_page(node, tmp_path, steps + then, post_answer=SAVED)["root_text"]


def test_ticking_keeps_the_user_copy_message(node, tmp_path):
    page = settings_page(node, tmp_path, TWO_TICKED + [ALICE_COPY, tick_user("bob"), SELECT_ALL])
    assert COPIED in page["root_text"]


def test_user_ticks_survive_a_tab_change_discard_and_save_and_reload_clears_them(node, tmp_path):
    probe = ["input.ea-select-user"]
    for then in ([{"click": ".ea-tab", "nth": 0}, SETTINGS], [{"click": ".ea-discard"}], SAVE):
        page = settings_page(node, tmp_path, TWO_TICKED + then, probe=probe, post_answer=SAVED)
        assert ticked(page) == ["carol", "dan"], then
    page = settings_page(node, tmp_path, TWO_TICKED + [{"click": ".ea-reload"}], probe=probe)
    assert ticked(page) == []


def test_a_ticked_user_gone_after_a_save_is_dropped_from_the_selection(node, tmp_path):
    later = settings_model()
    later["users"] = [u for u in later["users"] if u["name"] != "dan"]
    gone_and_back = [later, settings_model()]
    steps = TWO_TICKED + SAVE + [type_value(user_field("bob", "email"), "b@example.com")] + SAVE
    page = settings_page(node, tmp_path, steps, later_models=gone_and_back, post_answer=SAVED,
                         probe=["input.ea-select-user"])
    assert ticked(page) == ["carol"], "a new user of the same name starts unticked"


def test_a_copied_default_app_shows_in_the_selected_users_open_panel(node, tmp_path):
    steps = [{"click": '.ea-user-open[data-user="carol"]'}, SETTINGS,
             type_value(user_field("alice", "defaultApp"), "search"), tick_user("carol"),
             {"click": user_copy("alice", "defaultApp")}]
    page = settings_page(node, tmp_path, steps, tab=False)
    text = panel_of(page, "carol")
    assert 'Includes an unsaved default app change: sets it to "search".' in text


def test_the_roles_tab_has_no_selection_and_its_row_boxes_still_work_after_selecting(node, tmp_path):
    watched = [".ea-select-user", ".ea-select-all", ".ea-select-cell", ".ea-copy-selected", ".ea-has-select",
               ".ea-save"]
    steps = TWO_TICKED + [{"click": ".ea-tab", "nth": 0}, {"tick": "input.ea-select-row"}]
    page = settings_page(node, tmp_path, steps, probe=watched)
    for selector in watched[:-1]:
        assert page["probes"][selector] == [], selector
    assert save_label(page) == ["Save 3 change(s)"], "alice's time zone and the two roles the row box ticked"


def test_without_edit_user_the_settings_tab_has_no_tick_column(node, tmp_path):
    class NoEdit(SettingsGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}
    page = settings_page(node, tmp_path, [], gateway=NoEdit,
                         probe=["input.ea-select-user", "input.ea-select-all", "thead th", ".ea-has-select"])
    assert page["probes"]["input.ea-select-user"] == [] and page["probes"]["input.ea-select-all"] == []
    assert page["probes"][".ea-has-select"] == []
    assert page["probes"]["thead th"][0]["text"] == "User"


def test_a_long_copied_value_is_cut_in_the_message_and_the_accessible_name(node, tmp_path):
    long_name = "n" * 200
    steps = [type_value(user_field("alice", "realname"), long_name), tick_user("carol")]
    button = user_copy("alice", "realname")
    label = settings_page(node, tmp_path, steps, probe=[button])["probes"][button][0]["attrs"]["aria-label"]
    assert label == "Copy to 1 selected: Full name %s\u2026 to 1 selected user" % ("n" * 60)
    done = settings_page(node, tmp_path, steps + [{"click": button}], probe=[".ea-messages",
                                                                             user_field("carol", "realname")])
    assert [e["text"] for e in done["probes"][".ea-messages"]] == [
        "Copied Full name %s\u2026 to 1 selected user." % ("n" * 60)]
    assert done["probes"][user_field("carol", "realname")][0]["value"] == long_name, "the value is not cut"


def test_select_all_on_a_thousand_users_then_copy_draws_once_and_is_quick(node, tmp_path):
    class Many(SettingsGateway):
        def list_users(self):
            listed = super(Many, self).list_users()
            for n in range(1000):
                listed.append({"name": "bulk%04d" % n, "content": dict(listed[0]["content"])})
            return listed
    began = time.time()
    page = settings_page(node, tmp_path, [ALICE_LONDON, SELECT_ALL, ALICE_COPY, {"click": ".ea-save"}],
                         gateway=Many, probe=[".ea-save"], timeout=THOUSAND_ROWS_SECONDS)
    assert time.time() - began < THOUSAND_ROWS_SECONDS
    assert "Copied Time zone Europe/London to 1002 selected users." in page["root_text"]
    assert "1 already holds it, so nothing was staged for it." in page["root_text"]
    assert save_label(page) == ["Save 1003 change(s)"]


# --------------------------- a time zone or email is checked at the field (item 357)

TZ_NOTE = "Not a time zone name. Enter one such as Europe/London, capitals included."
EMAIL_NOTE = "Not an email address. Enter one such as name@example.com."
PROBLEM = ".ea-setting-problem"
ALICE_TZ = user_field("alice")
ALICE_EMAIL = user_field("alice", "email")
BAD_TZ = type_value(ALICE_TZ, "Europe/Lundon")
ALICE_CROSS = '.ea-discard-one[data-user="alice"][data-field="tz"]'


class BadSettingsGateway(SettingsGateway):
    """alice's saved values are already badly formed: set by REST or a .conf file."""

    saved = {"alice": {"tz": "Bad/Zone", "email": "nope"}, "bob": {"email": " nope "}}


def judged(node, tmp_path, steps, field=ALICE_TZ, **extra):
    """The Settings page after ``steps``, probed for what one field's check can change."""
    extra.setdefault("probe", [PROBLEM, ".ea-save", ".ea-discard-one", ".ea-copy-selected", field])
    return settings_page(node, tmp_path, steps, **extra)


def field_note(page, field=ALICE_TZ):
    """The note tied to the field, or "", with its aria attributes asserted to agree."""
    attrs = page["probes"][field][0]["attrs"]
    notes = {e["attrs"]["id"]: e["text"] for e in page["probes"][PROBLEM]}
    if "aria-invalid" not in attrs:
        assert "aria-describedby" not in attrs, attrs
        return ""
    assert attrs["aria-invalid"] == "true", attrs
    return notes[attrs["aria-describedby"]]


def formats_without(*keys):
    model = settings_model()
    for field in model["fields"]:
        for key in keys:
            field.pop(key, None)
    return model


@pytest.mark.parametrize("name, value, note", [
    ("tz", "Europe/Lundon", TZ_NOTE),
    ("tz", "europe/london", TZ_NOTE),
    ("tz", "x y", TZ_NOTE),
    ("email", "nope", EMAIL_NOTE),
    ("email", "a@b@c", EMAIL_NOTE),
])
def test_a_badly_formed_value_is_marked_on_leaving_and_is_not_staged(node, tmp_path, name, value, note):
    field = user_field("alice", name)
    steps = [tick_user("carol"), type_value(field, value)]
    page = judged(node, tmp_path, steps, field)
    assert field_note(page, field) == note
    assert save_label(page) == ["Save changes"]
    assert page["probes"][".ea-copy-selected"] == []
    assert len(page["probes"][".ea-discard-one"]) == 1
    # Another change is saved without it.
    saved = settings_page(node, tmp_path, steps + [type_value(user_field("bob", "realname"), "Ops")] + SAVE)
    assert [(c["user"], c["field"]) for c in posted(saved)[0]["changes"]] == [("bob", "realname")]


def test_a_bad_value_drops_the_value_staged_before_it_in_that_cell(node, tmp_path):
    page = judged(node, tmp_path, [tick_user("carol"), ALICE_LONDON, BAD_TZ])
    assert field_note(page) == TZ_NOTE and save_label(page) == ["Save changes"]
    assert page["probes"][".ea-copy-selected"] == []


@pytest.mark.parametrize("field, value", [(ALICE_TZ, "Europe/Lundon"), (ALICE_EMAIL, "nope")])
def test_a_format_is_not_judged_while_the_value_is_first_typed(node, tmp_path, field, value):
    assert field_note(judged(node, tmp_path, [{"fill": field, "value": value}], field), field) == ""


def test_an_over_long_value_is_still_marked_at_once_while_typing(node, tmp_path):
    field = user_field("alice", "email")
    page = judged(node, tmp_path, [{"fill": field, "value": "x" * 1024}], field)
    assert field_note(page, field).startswith("Too long to save: 1,024 characters.")


def test_after_a_refusal_the_mark_follows_the_typing(node, tmp_path):
    good = {"fill": ALICE_TZ, "value": LONDON}
    assert field_note(judged(node, tmp_path, [BAD_TZ, good])) == ""
    assert field_note(judged(node, tmp_path, [BAD_TZ, good, {"fill": ALICE_TZ, "value": "Europe/L"}])) == TZ_NOTE
    # Left with a good value: it is staged, can be copied, and is judged afresh next time.
    left = judged(node, tmp_path, [tick_user("carol"), BAD_TZ, type_value(ALICE_TZ, LONDON)])
    assert field_note(left) == "" and save_label(left) == ["Save 1 change(s)"]
    assert texts(left, ".ea-copy-selected") == ["Copy to 1 selected"]
    again = judged(node, tmp_path, [BAD_TZ, type_value(ALICE_TZ, LONDON), {"fill": ALICE_TZ, "value": "Asia/"}])
    assert field_note(again) == ""


def test_an_empty_value_is_accepted_and_a_loaded_bad_one_is_left_alone(node, tmp_path):
    def page_after(steps, field=ALICE_TZ):
        return judged(node, tmp_path, steps, field, gateway=BadSettingsGateway)

    untouched = page_after([])
    assert field_note(untouched) == "" and untouched["probes"][PROBLEM] == []
    back = page_after([type_value(ALICE_TZ, "Bad/Zone2"), type_value(ALICE_TZ, "Bad/Zone")])
    assert field_note(back) == "" and save_label(back) == ["Save changes"]
    assert back["probes"][".ea-discard-one"] == []
    typed_back = page_after([type_value(ALICE_EMAIL, "nope2"), {"fill": ALICE_EMAIL, "value": "nope"}], ALICE_EMAIL)
    assert field_note(typed_back, ALICE_EMAIL) == ""
    spaced = page_after([type_value(ALICE_TZ, " Bad/Zone ")])
    assert field_note(spaced) == "" and save_label(spaced) == ["Save changes"]
    # A saved value with spaces round it, typed back exactly, is the saved value too.
    bob = user_field("bob", "email")
    exact = page_after([type_value(bob, "x"), type_value(bob, " nope ")], bob)
    assert field_note(exact, bob) == "" and save_label(exact) == ["Save changes"]
    emptied = page_after([type_value(ALICE_TZ, "")])
    assert field_note(emptied) == "" and save_label(emptied) == ["Save 1 change(s)"]


def test_without_zone_names_on_the_server_only_the_shape_is_checked(node, tmp_path):
    model = formats_without("names")
    accepted = judged(node, tmp_path, [type_value(ALICE_TZ, "Bad/Zone")], model=model)
    assert field_note(accepted) == "" and save_label(accepted) == ["Save 1 change(s)"]
    assert field_note(judged(node, tmp_path, [type_value(ALICE_TZ, "Bad Zone")], model=model)) == TZ_NOTE


def test_with_no_rules_in_the_answer_the_page_checks_no_format(node, tmp_path):
    # An endpoint process that still runs the previous version sends neither key.
    page = judged(node, tmp_path, [type_value(ALICE_TZ, "Bad Zone")], model=formats_without("names", "pattern"))
    assert field_note(page) == "" and save_label(page) == ["Save 1 change(s)"]


@pytest.mark.parametrize("value", ["__proto__", "constructor", "toString", "hasOwnProperty"])
def test_an_object_property_name_is_not_a_time_zone(node, tmp_path, value):
    assert field_note(judged(node, tmp_path, [type_value(ALICE_TZ, value)])) == TZ_NOTE


@pytest.mark.parametrize("then", [
    [{"click": ".ea-tab", "nth": 0}, SETTINGS],
    [{"click": ".ea-reload"}],
    [type_value(user_field("bob", "realname"), "Ops")] + SAVE,
], ids=["tab change", "reload", "save of another change"])
def test_a_refused_value_and_its_note_are_kept(node, tmp_path, then):
    page = judged(node, tmp_path, [BAD_TZ] + then, post_answer=SAVED)
    assert field_note(page) == TZ_NOTE
    assert page["probes"][ALICE_TZ][0]["value"] == "Europe/Lundon"
    assert save_label(page) == ["Save changes"]


@pytest.mark.parametrize("button", [ALICE_CROSS, ".ea-discard"], ids=["x", "discard changes"])
def test_discarding_takes_the_refused_value_and_its_note_away(node, tmp_path, button):
    # The redraw shows that the refused text is forgotten, not only taken off the screen.
    page = judged(node, tmp_path, [BAD_TZ, {"click": button}, {"click": ".ea-tab", "nth": 0}, SETTINGS])
    assert field_note(page) == "" and page["probes"][ALICE_TZ][0]["value"] == ""
    assert page["probes"][PROBLEM] == [] and page["probes"][".ea-discard-one"] == []


def test_a_copy_takes_the_place_of_a_refused_value(node, tmp_path):
    carol = user_field("carol")
    steps = [ALICE_LONDON, type_value(carol, "Bad Zone"), tick_user("carol"), ALICE_COPY]
    page = judged(node, tmp_path, steps, carol)
    assert field_note(page, carol) == "" and page["probes"][PROBLEM] == []
    assert save_label(page) == ["Save 2 change(s)"]


def test_a_reload_that_shows_the_refused_text_as_saved_ends_the_refusal(node, tmp_path):
    steps = [type_value(ALICE_TZ, "Bad/Zone"), {"click": ".ea-reload"}]
    page = judged(node, tmp_path, steps, later_models=[settings_model(BadSettingsGateway)])
    assert field_note(page) == "" and page["probes"][PROBLEM] == []
    assert page["probes"][".ea-discard-one"] == [] and save_label(page) == ["Save changes"]


def test_a_value_staged_without_rules_is_held_back_once_a_reload_brings_them(node, tmp_path):
    # The previous version's endpoint process sent no rules, so the page staged a bad zone; Apply
    # would refuse the whole save for it.
    steps = [tick_user("carol"), type_value(ALICE_TZ, "Bad Zone"), {"click": ".ea-reload"}]
    page = judged(node, tmp_path, steps, model=formats_without("names", "pattern"),
                  later_models=[settings_model()])
    assert field_note(page) == TZ_NOTE and save_label(page) == ["Save changes"]
    assert page["probes"][ALICE_TZ][0]["value"] == "Bad Zone"
    assert page["probes"][".ea-copy-selected"] == [] and len(page["probes"][".ea-discard-one"]) == 1


def test_a_reload_after_which_the_server_accepts_the_text_stages_it(node, tmp_path):
    steps = [type_value(ALICE_TZ, "Bad/Zone"), {"click": ".ea-reload"}]
    page = judged(node, tmp_path, steps, later_models=[formats_without("names")])
    assert field_note(page) == "" and page["probes"][PROBLEM] == []
    assert save_label(page) == ["Save 1 change(s)"] and len(page["probes"][".ea-discard-one"]) == 1


def test_the_format_note_waits_for_a_held_mouse_button(node, tmp_path):
    # Leaving a field happens as the mouse goes down on a row below: the note makes this row taller,
    # so it waits for that click.
    hold = {"mousedown": 'input.ea-select-user[data-user="bob"]', "hold": True}
    held = judged(node, tmp_path, [hold, BAD_TZ])
    assert field_note(held) == "" and held["probes"][PROBLEM] == []
    assert field_note(judged(node, tmp_path, [hold, BAD_TZ, {"release": True}])) == TZ_NOTE
    # A click that redraws the table has already marked the field: one note, not two.
    again = judged(node, tmp_path, [{"mousedown": ".ea-tab", "nth": 1, "hold": True}, BAD_TZ, {"release": True}])
    assert len(again["probes"][PROBLEM]) == 1 and field_note(again) == TZ_NOTE


@pytest.mark.parametrize("cells, words", [
    ([("bob", "email")], "1 setting cannot be saved as typed and is not included: bob / Email."),
    ([("bob", "email"), ("carol", "tz")],
     "2 settings cannot be saved as typed and are not included: bob / Email, carol / Time zone."),
    ([("bob", "email"), ("bob", "tz"), ("carol", "tz"), ("carol", "email"), ("dan", "tz"), ("alice", "email")],
     "6 settings cannot be saved as typed and are not included: bob / Email, bob / Time zone, "
     "carol / Time zone, carol / Email, dan / Time zone and 1 more."),
], ids=["one", "two", "more than five"])
def test_the_review_names_the_values_left_out_for_their_format(node, tmp_path, cells, words):
    steps = [type_value(user_field("dan", "realname"), "Dan")]
    steps += [type_value(user_field(user, name), "not right") for user, name in cells]
    page = settings_page(node, tmp_path, steps + SAVE_ONLY, probe=[".ea-review-note"])
    assert texts(page, ".ea-review-note") == [words]


def test_the_review_names_a_too_long_and_a_badly_formed_value_in_one_line(node, tmp_path):
    steps = [type_value(user_field("dan", "realname"), "Dan"), type_value(user_field("bob", "realname"), "x" * 1024),
             type_value(user_field("carol"), "Europe/Lundon")]
    page = settings_page(node, tmp_path, steps + SAVE_ONLY, probe=[".ea-review-note"])
    assert texts(page, ".ea-review-note") == [
        "2 settings cannot be saved as typed and are not included: bob / Full name, carol / Time zone."]


def test_the_page_accepts_the_same_time_zones_and_emails_as_the_server(node, tmp_path):
    """Python's and JavaScript's \\s differ, so the sent pattern is tried on every BMP character."""
    sent = {f["name"]: f.get("pattern") for f in settings_model()["fields"]}
    assert sent["tz"] and sent["email"]
    chars = [chr(i) for i in range(0x10000) if not 0xD800 <= i < 0xE000] + ["\U0001f600"]
    values = {
        "tz": ["Europe" + c for c in chars] + ["UTC\n", "a//b", "a/", "/a", "1a", "a", "Etc/GMT+10"],
        "email": ["a%sb@c" % c for c in chars] + ["a@b\n", "@b", "a@", "a@b@c", "a@b"],
    }
    given = tmp_path / "values.json"
    given.write_text(json.dumps({"values": values, "patterns": sent}), encoding="utf-8")
    script = ("const d = JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'));"
              "const out = {}; for (const k in d.values) { const r = new RegExp(d.patterns[k]);"
              "out[k] = d.values[k].map(v => r.test(v)); } process.stdout.write(JSON.stringify(out));")
    page = json.loads(subprocess.check_output([node, "-e", script, str(given)]))
    for name, rule in (("tz", users_core.TZ_RE), ("email", users_core.EMAIL_RE)):
        differs = [ascii(v) for v, accepted in zip(values[name], page[name])
                   if accepted != bool(rule.match(v) and not users_core.CONTROL_RE.search(v))]
        assert differs == [], name


# ------------------------------------------- copy a staged setting to selected roles (item 353)

class CopyRolesGateway(LockedAppGateway):
    """admin, power (default app locked for this account) and user, plus two roles that can be deleted:
    analyst, which imports user, and holder, which already holds a value of each kind."""

    def list_roles(self):
        roles = super(CopyRolesGateway, self).list_roles()
        roles.append({"name": "analyst", "content": {"imported_roles": ["user"]}})
        roles.append({"name": "holder", "content": {
            "srchJobsQuota": 7, "srchFilter": "host=a", "defaultApp": "search",
            "srchFederatedProvidersAllowed": ["b", "a"]}})
        return roles


ON_PROVIDERS, ON_RESTRICTIONS, ON_RESOURCES = ({"click": ".ea-tab", "nth": n} for n in (3, 4, 5))
ROLE_BOXES = "input.ea-select-role"
EVERY_ROLE = ["admin", "analyst", "holder", "power", "user"]


def copy_roles_model(gateway=CopyRolesGateway):
    model = _ok(core.handle_request("GET", None, gateway()))
    assert [t["id"] for t in model["tabs"]][3:] == ["providers", "restrictions", "resources"]
    return model


def copy_roles_page(node, tmp_path, steps=(), gateway=CopyRolesGateway, tab=ON_RESOURCES, **extra):
    extra.setdefault("model", copy_roles_model(gateway))
    extra.setdefault("get_answers", {APPS_URL: apps_answer()})
    page = run_page(node, tmp_path, "role_management", steps=([tab] if tab else []) + list(steps), **extra)
    assert page["errors"] == [], failures(page)
    return page


def tick_role(name):
    return {"tick": 'input.ea-select-role[data-role="%s"]' % name}


def role_field(name, field="srchJobsQuota"):
    return '.ea-setting-input[data-role="%s"][data-field="%s"]' % (name, field)


def role_copy(name, field="srchJobsQuota"):
    return 'button.ea-copy-selected[data-role="%s"][data-field="%s"]' % (name, field)


def type_role(name, value, field="srchJobsQuota"):
    return type_value(role_field(name, field), value)


ANALYST_NINE = type_role("analyst", "9")
ANALYST_COPY = {"click": role_copy("analyst")}
TWO_ROLES = [ANALYST_NINE, tick_role("holder"), tick_role("user")]
ROLE_COPIED = "Copied Standard user search limit 9"


def sent_values(page, body=0):
    return sorted((c["role"], c["field"], c["value"], c["previous"]) for c in posted(page)[body]["changes"])


def ticked_roles(page):
    return sorted(e["attrs"]["data-role"] for e in page["probes"][ROLE_BOXES] if e["checked"])


def texts(page, selector):
    return [e["text"] for e in page["probes"][selector]]


@pytest.mark.parametrize("tab", [ON_PROVIDERS, ON_RESTRICTIONS, ON_RESOURCES],
                         ids=["providers", "restrictions", "resources"])
def test_every_role_has_a_tick_box_on_each_settings_tab(node, tmp_path, tab):
    page = copy_roles_page(node, tmp_path, tab=tab, probe=[ROLE_BOXES, "input.ea-select-all", "thead th"])
    boxes = {e["attrs"]["data-role"]: e for e in page["probes"][ROLE_BOXES]}
    assert sorted(boxes) == EVERY_ROLE and not any(e["disabled"] for e in boxes.values())
    assert boxes["holder"]["attrs"]["aria-label"] == "Select role holder"
    head = page["probes"]["input.ea-select-all"]
    assert len(head) == 1 and head[0]["attrs"]["aria-label"] == "Select all 5 roles shown that you can change"
    assert head[0]["attrs"]["title"] == "Select every role shown that you can change"
    assert texts(page, "thead th")[:2] == ["", "Role"]


@pytest.mark.parametrize("nth", [0, 1, 2], ids=["indexes", "capabilities", "inheritance"])
def test_the_checkbox_tabs_have_no_selection_and_keep_their_tick_all_boxes(node, tmp_path, nth):
    watched = [ROLE_BOXES, "input.ea-select-all", ".ea-select-cell", ".ea-copy-selected", ".ea-has-select"]
    steps = TWO_ROLES + [{"click": ".ea-tab", "nth": nth}]
    page = copy_roles_page(node, tmp_path, steps, probe=watched + ["input.ea-select-row", ".ea-save"])
    for selector in watched:
        assert page["probes"][selector] == [], selector
    assert page["probes"]["input.ea-select-row"]
    ticked = copy_roles_page(node, tmp_path, steps + [{"tick": "input.ea-select-row"}], probe=[".ea-save"])
    assert save_label(ticked) != ["Save 1 change(s)"], "the row's tick-all box still stages its cells"


def test_the_role_header_box_is_half_ticked_for_some_and_ticks_or_clears_every_role_shown(node, tmp_path):
    watched = ["input.ea-select-all", ROLE_BOXES, ".ea-table-wrap"]
    some = copy_roles_page(node, tmp_path, [tick_role("holder")], probe=watched)
    head = some["probes"]["input.ea-select-all"][0]
    assert head["indeterminate"] and not head["checked"]
    assert some["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "1"
    assert some["active"]["attrs"]["data-role"] == "holder" and "ea-select-role" in some["active"]["classes"]
    every = copy_roles_page(node, tmp_path, [tick_role("holder"), SELECT_ALL], probe=watched)
    assert every["probes"]["input.ea-select-all"][0]["checked"] and ticked_roles(every) == EVERY_ROLE
    none = copy_roles_page(node, tmp_path, [SELECT_ALL, SELECT_ALL], probe=watched)
    assert ticked_roles(none) == [] and none["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "0"


def test_the_role_selection_is_one_across_the_settings_tabs_and_survives_the_checkbox_tabs(node, tmp_path):
    steps = [tick_role("holder"), tick_role("user")]
    for then in ([ON_PROVIDERS], [ON_RESTRICTIONS], [{"click": ".ea-tab", "nth": 0}, ON_RESOURCES]):
        page = copy_roles_page(node, tmp_path, steps + then, probe=[ROLE_BOXES, ".ea-table-wrap"])
        assert ticked_roles(page) == ["holder", "user"], then
        assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "2", then
    matrix = copy_roles_page(node, tmp_path, steps + [{"click": ".ea-tab", "nth": 0}], probe=[".ea-table-wrap"])
    assert matrix["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "0"


def test_the_role_copy_button_counts_the_other_selected_roles(node, tmp_path):
    two = copy_roles_page(node, tmp_path, TWO_ROLES + [tick_role("analyst")], probe=[role_copy("analyst")])
    button = visible(two, role_copy("analyst"))
    assert [e["text"] for e in button] == ["Copy to 2 selected"], "analyst is the source"
    assert button[0]["attrs"]["aria-label"] == \
        "Copy to 2 selected: Standard user search limit 9 to 2 selected roles"
    one = copy_roles_page(node, tmp_path, [ANALYST_NINE, tick_role("holder")], probe=[role_copy("analyst")])
    assert visible(one, role_copy("analyst"))[0]["attrs"]["aria-label"].endswith("to 1 selected role")
    gone = copy_roles_page(node, tmp_path, [ANALYST_NINE, tick_role("holder"), tick_role("holder")],
                           probe=[role_copy("analyst")])
    assert visible(gone, role_copy("analyst")) == []


def test_copying_a_role_setting_stages_it_on_every_selected_role_and_each_is_saved(node, tmp_path):
    steps = TWO_ROLES + [ANALYST_COPY]
    staged = copy_roles_page(node, tmp_path, steps, probe=[".ea-save", ".ea-discard-one",
                                                           role_field("user"), ".ea-tab-count"])
    assert save_label(staged) == ["Save 3 change(s)"]
    assert ROLE_COPIED + " to 2 selected roles." in staged["root_text"]
    assert staged["probes"][role_field("user")][0]["value"] == "9"
    assert len(staged["probes"][".ea-discard-one"]) == 3, "each copied cell has its own x"
    assert texts(staged, ".ea-tab-count") == ["3"]
    assert posted(staged) == [], "nothing is sent before Apply"
    assert staged["active"]["attrs"]["data-role"] == "analyst" and "ea-copy-selected" in staged["active"]["classes"]
    review = copy_roles_page(node, tmp_path, steps + SAVE_ONLY, probe=[".ea-review-change"])
    assert len(review["probes"][".ea-review-change"]) == 3
    done = copy_roles_page(node, tmp_path, steps + SAVE)
    assert sent_values(done) == [("analyst", "srchJobsQuota", "9", ""), ("holder", "srchJobsQuota", "9", "7"),
                                 ("user", "srchJobsQuota", "9", "")]


@pytest.mark.parametrize("tab,field,typed,value,previous,words", [
    (ON_PROVIDERS, "srchFederatedProvidersAllowed", "c, d", ["c", "d"], ["b", "a"],
     "Included federated providers c, d"),
    (ON_RESTRICTIONS, "srchFilter", "sourcetype=x", "sourcetype=x", "host=a", "Search filter sourcetype=x"),
    (ON_RESOURCES, "defaultApp", "launcher", "launcher", "search", "Default app launcher"),
    (ON_RESOURCES, "srchDiskQuota", "250", "250", "", "Disk space limit (MB) 250"),
], ids=["list", "filter", "app", "number"])
def test_each_kind_of_role_setting_can_be_copied(node, tmp_path, tab, field, typed, value, previous, words):
    steps = [type_role("analyst", typed, field), tick_role("holder"), {"click": role_copy("analyst", field)}]
    page = copy_roles_page(node, tmp_path, steps + SAVE, tab=tab)
    sent = {c["role"]: c for c in posted(page)[0]["changes"]}
    assert sorted(sent) == ["analyst", "holder"]
    assert (sent["holder"]["field"], sent["holder"]["value"], sent["holder"]["previous"]) == (field, value, previous)
    staged = copy_roles_page(node, tmp_path, steps, tab=tab)
    assert "Copied %s to 1 selected role." % words in staged["root_text"]


def test_a_role_that_already_holds_the_value_is_said_and_not_staged(node, tmp_path):
    field = "srchFederatedProvidersAllowed"
    # holder's list is b, a: the same providers in another order.
    steps = [type_role("analyst", "a, b", field), tick_role("holder"), {"click": role_copy("analyst", field)}]
    page = copy_roles_page(node, tmp_path, steps, tab=ON_PROVIDERS, probe=[".ea-messages", ".ea-save"])
    assert texts(page, ".ea-messages") == [
        "Nothing was staged: 1 selected role already holds Included federated providers a, b."]
    assert save_label(page) == ["Save 1 change(s)"]
    some = copy_roles_page(node, tmp_path, [type_role("analyst", "7"), tick_role("holder"), tick_role("user"),
                                            ANALYST_COPY], probe=[".ea-save"])
    assert save_label(some) == ["Save 2 change(s)"]
    assert "1 already holds it, so nothing was staged for it." in some["root_text"]


class SetOnAnalyst(CopyRolesGateway):
    """analyst has a saved filter and default app, and an inherited filter from user."""

    def list_roles(self):
        roles = super(SetOnAnalyst, self).list_roles()
        content = next(r for r in roles if r["name"] == "analyst")["content"]
        content.update({"srchFilter": "host=b", "defaultApp": "launcher", "imported_srchFilter": "host=user"})
        return roles


@pytest.mark.parametrize("tab,field,words", [
    (ON_RESTRICTIONS, "srchFilter", "Search filter (empty)"),
    (ON_RESOURCES, "defaultApp", "Default app (not set)"),
], ids=["filter", "app"])
def test_an_empty_search_filter_and_a_cleared_default_app_are_copied_like_any_value(node, tmp_path, tab, field,
                                                                                    words):
    steps = [type_role("holder", "", field), tick_role("analyst"), {"click": role_copy("holder", field)}]
    page = copy_roles_page(node, tmp_path, steps + SAVE, tab=tab, gateway=SetOnAnalyst)
    assert [(c[0], c[2]) for c in sent_values(page)] == [("analyst", ""), ("holder", "")]
    said = copy_roles_page(node, tmp_path, steps, tab=tab, gateway=SetOnAnalyst)
    assert "Copied %s to 1 selected role." % words in said["root_text"]


def test_a_copy_takes_the_sources_own_value_and_never_the_imported_one(node, tmp_path):
    steps = [type_role("analyst", "host=own", "srchFilter"), tick_role("holder"),
             {"click": role_copy("analyst", "srchFilter")}]
    seen = copy_roles_page(node, tmp_path, steps, tab=ON_RESTRICTIONS, gateway=SetOnAnalyst, probe=[".ea-imported"])
    assert "imported: host=user" in texts(seen, ".ea-imported"), "the premise: analyst shows an inherited value"
    page = copy_roles_page(node, tmp_path, steps + SAVE, tab=ON_RESTRICTIONS, gateway=SetOnAnalyst)
    assert {c["role"]: c["value"] for c in posted(page)[0]["changes"]} == {"analyst": "host=own",
                                                                          "holder": "host=own"}


def test_a_copy_replaces_a_different_staged_value_and_a_refused_text_on_a_selected_role(node, tmp_path):
    steps = [type_role("holder", "3"), type_role("user", "abc"), ANALYST_NINE,
             tick_role("holder"), tick_role("user"), ANALYST_COPY]
    page = copy_roles_page(node, tmp_path, steps, probe=[role_field("holder"), role_field("user"), ".ea-save",
                                                         ".ea-setting-problem"])
    assert [page["probes"][role_field(n)][0]["value"] for n in ("holder", "user")] == ["9", "9"]
    assert page["probes"][".ea-setting-problem"] == [] and save_label(page) == ["Save 3 change(s)"]
    # The saved value copied over a staged one drops it, as typing it back would.
    back = [type_role("holder", "3"), type_role("analyst", "7"), tick_role("holder"), ANALYST_COPY]
    dropped = copy_roles_page(node, tmp_path, back, probe=[role_field("holder"), ".ea-save", ".ea-discard-one"])
    assert dropped["probes"][role_field("holder")][0]["value"] == "7"
    assert save_label(dropped) == ["Save 1 change(s)"] and len(dropped["probes"][".ea-discard-one"]) == 1


def test_no_role_copy_button_for_refused_text_an_unstaged_cell_or_no_other_role_it_reaches(node, tmp_path):
    for steps, why in (([tick_role("holder"), type_role("analyst", "abc")], "refused"),
                       ([tick_role("holder")], "nothing is staged"),
                       ([ANALYST_NINE, tick_role("analyst")], "only the source is ticked"),
                       ([tick_role("holder"), ANALYST_NINE, type_role("analyst", "")], "typed back"),
                       ([type_role("analyst", "launcher", "defaultApp"), tick_role("power")], "only a locked role")):
        page = copy_roles_page(node, tmp_path, steps, probe=[".ea-copy-selected"])
        assert visible(page, ".ea-copy-selected") == [], why
    turned = copy_roles_page(node, tmp_path, [tick_role("holder"), ANALYST_NINE, type_role("analyst", "abc")],
                             probe=[".ea-copy-selected", ".ea-discard-one"])
    assert turned["probes"][".ea-copy-selected"] == [] and len(turned["probes"][".ea-discard-one"]) == 1
    crossed = copy_roles_page(node, tmp_path, [tick_role("holder"), ANALYST_NINE, {"click": ".ea-discard-one"}],
                              probe=[".ea-copy-selected"])
    assert crossed["probes"][".ea-copy-selected"] == []


def test_no_role_copy_button_for_an_app_that_is_gone_after_a_reload(node, tmp_path):
    later = copy_roles_model()
    later["apps"] = [a for a in later["apps"] if a != "launcher"]
    reload = {"click": ".ea-actions .btn", "nth": 1}
    pick = type_role("analyst", "launcher", "defaultApp")
    button = role_copy("analyst", "defaultApp")
    kept = copy_roles_page(node, tmp_path, [pick, reload, tick_role("holder")], probe=[button])
    assert len(visible(kept, button)) == 1, "the premise: the staged app survives a reload"
    gone = copy_roles_page(node, tmp_path, [pick, reload, tick_role("holder")], probe=[button],
                           later_models=[later])
    assert visible(gone, button) == []


STAGE_ANALYST_DELETION = [open_delete("analyst"), STAGE_DELETE]


def test_a_role_staged_for_deletion_loses_its_tick_and_no_copy_reaches_it(node, tmp_path):
    staged = [tick_role("analyst"), tick_role("holder")] + STAGE_ANALYST_DELETION
    page = copy_roles_page(node, tmp_path, staged, probe=[ROLE_BOXES, ".ea-table-wrap", "td.ea-select-cell"])
    box = [e for e in page["probes"][ROLE_BOXES] if e["attrs"]["data-role"] == "analyst"][0]
    assert box["disabled"] and not box["checked"] and box["attrs"]["title"] == "analyst is staged for deletion."
    assert "analyst is staged for deletion." in [e["attrs"].get("title") for e in page["probes"]["td.ea-select-cell"]]
    assert page["probes"][".ea-table-wrap"][0]["attrs"]["data-selected"] == "1"
    copied = copy_roles_page(node, tmp_path, staged + [type_role("user", "9"), {"click": role_copy("user")}] + SAVE)
    assert sorted(c["role"] for c in posted(copied)[0]["changes"]) == ["holder", "user"]
    undone = copy_roles_page(node, tmp_path, staged + SAVE_ONLY + [{"click": ".ea-review-discard"}],
                             probe=[ROLE_BOXES])
    assert ticked_roles(undone) == ["holder"], "undoing the deletion does not bring the tick back"
    assert not any(e["disabled"] for e in undone["probes"][ROLE_BOXES])
    every = copy_roles_page(node, tmp_path, STAGE_ANALYST_DELETION + [SELECT_ALL], probe=[ROLE_BOXES])
    assert ticked_roles(every) == ["admin", "holder", "power", "user"]


def test_the_role_header_box_says_why_when_every_role_shown_is_staged_for_deletion(node, tmp_path):
    steps = STAGE_ANALYST_DELETION + [{"fill": ".ea-role-filter", "value": '"analyst"'}]
    page = copy_roles_page(node, tmp_path, steps, probe=["input.ea-select-all"])
    box = page["probes"]["input.ea-select-all"][0]
    assert box["disabled"] and box["attrs"]["title"] == box["attrs"]["aria-label"] == \
        "Every role shown is staged for deletion"


NEW_X = "splktest_x"


def test_a_staged_new_role_can_be_ticked_and_receive_a_copy_and_be_copied_from(node, tmp_path):
    as_target = NEW_ROLE_STEPS + TWO_ROLES + [tick_role(NEW_X), ANALYST_COPY]
    page = copy_roles_page(node, tmp_path, as_target + SAVE)
    assert (NEW_X, "srchJobsQuota", "9", "") in sent_values(page)
    staged = copy_roles_page(node, tmp_path, as_target,
                             probe=['.ea-discard-one[data-role="%s"][data-field="srchJobsQuota"]' % NEW_X])
    assert len(list(staged["probes"].values())[0]) == 1, "a new role's copied cell has its own x too"
    as_source = NEW_ROLE_STEPS + [type_role(NEW_X, "11"), tick_role("holder"), {"click": role_copy(NEW_X)}]
    page = copy_roles_page(node, tmp_path, as_source + SAVE)
    assert ("holder", "srchJobsQuota", "11", "7") in sent_values(page)


def test_a_clone_receives_a_copy_and_only_a_value_typed_on_it_has_a_button(node, tmp_path):
    clone = [{"click": '.ea-clone[data-role="holder"]'}, {"click": ".ea-new-role-stage"}]
    page = copy_roles_page(node, tmp_path, clone + [tick_role("user"), tick_role("holder")],
                           probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == [], "a clone's starting values have no button"
    typed = clone + [type_role("holder_copy", "4"), tick_role("user"), {"click": role_copy("holder_copy")}]
    page = copy_roles_page(node, tmp_path, typed + SAVE)
    assert ("user", "srchJobsQuota", "4", "") in sent_values(page)
    to_clone = clone + [ANALYST_NINE, tick_role("holder_copy"), ANALYST_COPY]
    page = copy_roles_page(node, tmp_path, to_clone + SAVE)
    assert ("holder_copy", "srchJobsQuota", "9", "7") in sent_values(page)


def test_an_empty_provider_list_is_not_copied_to_a_new_role_and_the_message_says_so(node, tmp_path):
    field = "srchFederatedProvidersAllowed"
    steps = NEW_ROLE_STEPS + [type_role("holder", "", field), tick_role(NEW_X), tick_role("analyst"),
                              {"click": role_copy("holder", field)}]
    button = copy_roles_page(node, tmp_path, steps[:-1], tab=ON_PROVIDERS, probe=[role_copy("holder", field)])
    assert texts(button, role_copy("holder", field)) == ["Copy to 1 selected"]
    page = copy_roles_page(node, tmp_path, steps, tab=ON_PROVIDERS, probe=[".ea-messages .ea-message div"])
    assert texts(page, ".ea-messages .ea-message div") == [
        "Nothing was staged: 1 selected role already holds Included federated providers (empty).",
        "1 selected role was not changed: a new role starts with Splunk's default, and an empty list "
        "cannot be set before it is created."]
    done = copy_roles_page(node, tmp_path, steps + SAVE, tab=ON_PROVIDERS)
    assert [c["role"] for c in posted(done)[0]["changes"]] == ["holder"]
    # A new role that is the only tick has no button to press.
    only = NEW_ROLE_STEPS + [type_role("holder", "", field), tick_role(NEW_X)]
    page = copy_roles_page(node, tmp_path, only, tab=ON_PROVIDERS, probe=[".ea-copy-selected"])
    assert visible(page, ".ea-copy-selected") == []


def test_an_empty_provider_list_is_copied_to_a_clone(node, tmp_path):
    field = "srchFederatedProvidersAllowed"
    clone = [{"click": '.ea-clone[data-role="holder"]'}, {"click": ".ea-new-role-stage"}]
    steps = clone + [type_role("holder", "", field), tick_role("holder_copy"), {"click": role_copy("holder", field)}]
    page = copy_roles_page(node, tmp_path, steps + SAVE, tab=ON_PROVIDERS)
    assert [(c["role"], c["value"]) for c in posted(page)[0]["changes"] if c["field"] == field] == [
        ("holder", []), ("holder_copy", [])]


def test_discarding_a_ticked_new_role_drops_its_tick_and_a_created_role_keeps_it(node, tmp_path):
    for drop in (".ea-discard-role", ".ea-discard"):    # the x on its row, and Discard changes
        again = NEW_ROLE_STEPS + [tick_role(NEW_X), {"click": drop}] + NEW_ROLE_STEPS
        page = copy_roles_page(node, tmp_path, again, probe=[ROLE_BOXES])
        assert ticked_roles(page) == [], drop
    later = copy_roles_model()

    class Created(CopyRolesGateway):
        def list_roles(self):
            return super(Created, self).list_roles() + [{"name": NEW_X, "content": {}}]

    created = {"results": [{"role": NEW_X, "status": "created", "message": ""}], "created": 1, "updated": 0,
               "unchanged": 0, "failed": 0}
    page = copy_roles_page(node, tmp_path, NEW_ROLE_STEPS + [tick_role(NEW_X)] + SAVE, probe=[ROLE_BOXES],
                           post_answer=created, later_models=[copy_roles_model(Created)])
    assert ticked_roles(page) == [NEW_X]


def test_a_ticked_role_gone_after_a_save_is_dropped_from_the_selection(node, tmp_path):
    class Gone(CopyRolesGateway):
        def list_roles(self):
            return [r for r in super(Gone, self).list_roles() if r["name"] != "holder"]

    steps = [ANALYST_NINE, tick_role("holder"), tick_role("user")] + SAVE + [type_role("user", "3")] + SAVE
    page = copy_roles_page(node, tmp_path, steps, post_answer=SAVED, probe=[ROLE_BOXES],
                           later_models=[copy_roles_model(Gone), copy_roles_model()])
    assert ticked_roles(page) == ["user"], "a new role of the same name starts unticked"


def test_a_locked_default_app_is_left_out_of_the_count_and_the_copy_and_said(node, tmp_path):
    steps = [type_role("analyst", "launcher", "defaultApp"), tick_role("power"), tick_role("holder")]
    button = role_copy("analyst", "defaultApp")
    page = copy_roles_page(node, tmp_path, steps, probe=[button])
    assert texts(page, button) == ["Copy to 1 selected"]
    done = copy_roles_page(node, tmp_path, steps + [{"click": button}],
                           probe=[".ea-messages .ea-message div", POWER_APP])
    assert texts(done, ".ea-messages .ea-message div") == [
        "Copied Default app launcher to 1 selected role.",
        "1 selected role was not changed: only roles that can write user preferences (admin) can change "
        "a role's default app."]
    assert done["probes"][POWER_APP][0]["value"] == "search"
    saved = copy_roles_page(node, tmp_path, steps + [{"click": button}] + SAVE)
    assert sorted(c["role"] for c in posted(saved)[0]["changes"]) == ["analyst", "holder"]
    # The same ticks reach power with any other setting.
    other = copy_roles_page(node, tmp_path, [ANALYST_NINE, tick_role("power"), tick_role("holder")],
                            probe=[role_copy("analyst")])
    assert texts(other, role_copy("analyst")) == ["Copy to 2 selected"]


def test_a_selected_role_the_filter_hides_is_not_counted_or_changed(node, tmp_path):
    hide = {"fill": ".ea-role-filter", "value": "a"}   # admin and analyst
    steps = [ANALYST_NINE, tick_role("admin"), tick_role("user"), hide]
    page = copy_roles_page(node, tmp_path, steps, probe=[role_copy("analyst")])
    assert texts(page, role_copy("analyst")) == ["Copy to 1 selected"]
    done = copy_roles_page(node, tmp_path, steps + [ANALYST_COPY] + SAVE)
    assert sorted(c["role"] for c in posted(done)[0]["changes"]) == ["admin", "analyst"]
    copied = copy_roles_page(node, tmp_path, steps + [ANALYST_COPY])
    assert "1 selected role is hidden by the filters and was not changed." in copied["root_text"]
    back = copy_roles_page(node, tmp_path, steps + [dict(hide, value="")], probe=[ROLE_BOXES])
    assert ticked_roles(back) == ["admin", "user"]


def test_a_role_copy_pressed_before_a_typed_filter_has_redrawn_reaches_the_roles_on_screen(node, tmp_path):
    steps = [ANALYST_NINE, tick_role("holder"), {"fill": ".ea-role-filter", "value": "analyst", "drain": False},
             dict(ANALYST_COPY, drain=False)]
    page = copy_roles_page(node, tmp_path, steps)
    assert ROLE_COPIED + " to 1 selected role." in page["root_text"]
    assert "hidden by the filters" not in page["root_text"]


@pytest.mark.parametrize("then", [
    [type_role("admin", "3")],
    [{"click": '.ea-discard-one[data-role="holder"]'}],
    [{"click": ".ea-save"}, {"click": ".ea-review-discard"}],
    [{"click": ".ea-tab", "nth": 0}, {"check": '.ea-cell input[data-role="user"][data-item="web"]'}],
    [{"click": ".ea-tab", "nth": 0}, {"tick": "input.ea-select-column"}],
    [{"click": ".ea-new-role-open"}, {"fill": ".ea-new-role-name", "value": "splktest_x"},
     {"click": ".ea-new-role-stage"}],
    STAGE_ANALYST_DELETION,
    [{"click": ".ea-discard"}],
    [{"click": ".ea-actions .btn", "nth": 1}],
    SAVE,
], ids=["field", "cell-x", "review-x", "cell-tick", "column-tick", "new-role", "deletion", "discard", "reload",
        "save"])
def test_the_role_copy_message_goes_with_any_later_change_to_what_is_staged(node, tmp_path, then):
    steps = TWO_ROLES + [ANALYST_COPY]
    assert ROLE_COPIED in copy_roles_page(node, tmp_path, steps)["root_text"], "the premise"
    assert ROLE_COPIED not in copy_roles_page(node, tmp_path, steps + then, post_answer=SAVED)["root_text"]


def test_ticking_and_changing_tab_keep_the_role_copy_message(node, tmp_path):
    steps = TWO_ROLES + [ANALYST_COPY, tick_role("admin"), SELECT_ALL, ON_RESTRICTIONS]
    assert ROLE_COPIED in copy_roles_page(node, tmp_path, steps)["root_text"]


def test_role_ticks_survive_discard_and_save_and_reload_clears_them(node, tmp_path):
    for then in ([{"click": ".ea-discard"}], SAVE):
        page = copy_roles_page(node, tmp_path, TWO_ROLES + then, probe=[ROLE_BOXES], post_answer=SAVED)
        assert ticked_roles(page) == ["holder", "user"], then
    page = copy_roles_page(node, tmp_path, TWO_ROLES + [{"click": ".ea-actions .btn", "nth": 1}],
                           probe=[ROLE_BOXES])
    assert ticked_roles(page) == []


def test_a_failed_reload_after_a_save_leaves_the_role_page_usable_with_its_ticks(node, tmp_path):
    steps = TWO_ROLES + SAVE + [type_role("admin", "5"), {"click": role_copy("admin")}]
    page = copy_roles_page(node, tmp_path, steps, post_answer=SAVED, later_status=503, probe=[ROLE_BOXES])
    assert ticked_roles(page) == ["holder", "user"]
    assert "Copied Standard user search limit 5 to 2 selected roles." in page["root_text"]


def test_pressing_copy_right_after_editing_a_role_setting_copies_the_new_value(node, tmp_path):
    steps = TWO_ROLES + [{"fill": role_field("analyst"), "value": "12"},
                         {"mousedown": role_copy("analyst"), "hold": True},
                         type_role("analyst", "12"), {"release": True}] + SAVE
    page = copy_roles_page(node, tmp_path, steps)
    assert sorted((c["role"], c["value"]) for c in posted(page)[0]["changes"]) == [
        ("analyst", "12"), ("holder", "12"), ("user", "12")]


def test_a_role_copy_button_and_message_wait_for_a_pressed_mouse_button(node, tmp_path):
    box = 'input.ea-select-role[data-role="user"]'
    grow = [tick_role("holder"), {"mousedown": box, "hold": True}, ANALYST_NINE]
    assert copy_roles_page(node, tmp_path, grow, probe=[role_copy("analyst")])["probes"][role_copy("analyst")] == []
    after = copy_roles_page(node, tmp_path, grow + [{"release": True}], probe=[role_copy("analyst")])
    assert texts(after, role_copy("analyst")) == ["Copy to 1 selected"]
    shrink = [tick_role("holder"), ANALYST_NINE, {"mousedown": box, "hold": True}, type_role("analyst", "")]
    held = copy_roles_page(node, tmp_path, shrink, probe=[role_copy("analyst")])
    assert len(visible(held, role_copy("analyst"))) == 1
    gone = copy_roles_page(node, tmp_path, shrink + [{"release": True}], probe=[role_copy("analyst")])
    assert gone["probes"][role_copy("analyst")] == []
    pressed = TWO_ROLES + [ANALYST_COPY, {"mousedown": role_copy("analyst"), "hold": True},
                           type_role("analyst", "12")]
    held = copy_roles_page(node, tmp_path, pressed, probe=[".ea-messages"])
    assert ROLE_COPIED in texts(held, ".ea-messages")[0]
    released = copy_roles_page(node, tmp_path, pressed + [{"release": True}], probe=[".ea-messages"])
    assert texts(released, ".ea-messages") == ["Copied Standard user search limit 12 to 2 selected roles."]
    twice = [tick_role("holder"), {"mousedown": ".ea-save", "hold": True}, ANALYST_NINE, {"release": True},
             {"click": ".ea-review-keep"}]
    page = copy_roles_page(node, tmp_path, twice, probe=[role_copy("analyst")])
    assert len(page["probes"][role_copy("analyst")]) == 1


def test_a_role_copy_button_that_loses_its_last_target_waits_for_the_mouse_button(node, tmp_path):
    # Emptying a provider list takes the only ticked role, a new one, out of reach: the button goes,
    # and the row must not shrink under the pointer while that happens.
    field = "srchFederatedProvidersAllowed"
    button = role_copy("holder", field)
    steps = NEW_ROLE_STEPS + [tick_role(NEW_X), type_role("holder", "c", field),
                              {"mousedown": ".ea-role-filter", "hold": True}, type_role("holder", "", field)]
    held = copy_roles_page(node, tmp_path, steps, tab=ON_PROVIDERS, probe=[button])
    assert texts(held, button) == ["Copy to 1 selected"] and len(visible(held, button)) == 1
    after = copy_roles_page(node, tmp_path, steps + [{"release": True}], tab=ON_PROVIDERS, probe=[button])
    assert visible(after, button) == []


def test_a_tab_pressed_straight_after_typing_a_setting_opens(node, tmp_path):
    # change fires as the mouse goes down: a tab strip drawn anew then would take the pressed tab off
    # the page, and a browser gives no click for it. The counts follow once the button is up.
    typed = [tick_role("holder"), {"mousedown": ".ea-tab", "nth": 4, "hold": True}, ANALYST_NINE]
    held = copy_roles_page(node, tmp_path, typed, probe=[".ea-tab-count", ".ea-save"])
    assert held["probes"][".ea-tab-count"] == [] and save_label(held) == ["Save 1 change(s)"]
    page = copy_roles_page(node, tmp_path, typed + [{"release": True}],
                           probe=[".ea-tab-active", ".ea-tab-count", role_field("analyst", "srchFilter")])
    assert texts(page, ".ea-tab-active") == ["Restrictions"] and texts(page, ".ea-tab-count") == ["1"]
    assert len(page["probes"][role_field("analyst", "srchFilter")]) == 1
    users = settings_page(node, tmp_path, [{"mousedown": ".ea-tab", "nth": 0, "hold": True}, ALICE_LONDON,
                                           {"release": True}], probe=[".ea-tab-active", ".ea-tab-count", ".ea-save"])
    assert texts(users, ".ea-tab-active") == ["Roles"], "User management's tabs too"
    assert texts(users, ".ea-tab-count") == ["1"] and save_label(users) == ["Save 1 change(s)"]


@pytest.mark.parametrize("unfinished", ["", "-"])
def test_the_note_on_an_unfinished_number_waits_for_the_mouse_button(node, tmp_path, unfinished):
    # An empty or lone "-" number is only judged when the field is left, which is as the mouse goes down
    # on a row below: the note makes the row taller, so it waits for that click.
    box = 'input.ea-select-role[data-role="user"]'
    field = role_field("holder")
    steps = [{"mousedown": box, "hold": True}, type_role("holder", unfinished)]
    held = copy_roles_page(node, tmp_path, steps, probe=[".ea-setting-problem"])
    assert held["probes"][".ea-setting-problem"] == []
    after = copy_roles_page(node, tmp_path, steps + [{"release": True}], probe=[".ea-setting-problem", field])
    assert len(after["probes"][".ea-setting-problem"]) == 1
    assert after["probes"][field][0]["attrs"]["aria-invalid"] == "true"
    # A click that redraws the table has already marked the field: one note, not two.
    again = copy_roles_page(node, tmp_path, [{"mousedown": ".ea-tab", "nth": 5, "hold": True},
                                             type_role("holder", unfinished), {"release": True}],
                            probe=[".ea-setting-problem"])
    assert len(again["probes"][".ea-setting-problem"]) == 1


def test_a_copied_role_setting_updates_the_imported_line_of_roles_that_import_a_target(node, tmp_path):
    # power imports user: a value copied to user has to show on power's line, as a typed one would.
    steps = [RESOURCES, type_setting("rb", "srchJobsQuota", "20"), tick_role("user")]
    before = imported_lines(imported_page(node, tmp_path, steps))
    assert before[("power", "srchJobsQuota")] == same("3")
    lines = imported_lines(imported_page(node, tmp_path, steps + [{"click": role_copy("rb")}]))
    assert lines[("power", "srchJobsQuota")] == after_save("20", "3")


def test_without_edit_rights_the_role_settings_tabs_have_no_tick_column(node, tmp_path):
    class NoEdit(CopyRolesGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}
    page = copy_roles_page(node, tmp_path, gateway=NoEdit,
                           probe=[ROLE_BOXES, "input.ea-select-all", "thead th", ".ea-has-select"])
    assert page["probes"][ROLE_BOXES] == [] and page["probes"]["input.ea-select-all"] == []
    assert page["probes"][".ea-has-select"] == []
    assert texts(page, "thead th")[0] == "Role"
    helped = copy_roles_page(node, tmp_path, [{"toggle": ".ea-legend details"}], gateway=NoEdit)
    assert "An outlined cell" in helped["root_text"] and "Copy to N selected" not in helped["root_text"]


def test_the_role_settings_help_says_what_the_tick_boxes_do(node, tmp_path):
    page = copy_roles_page(node, tmp_path, [{"toggle": ".ea-legend details"}])
    assert "Tick the box beside a role to select it" in page["root_text"]
    assert "Copy to N selected" in page["root_text"]


def test_select_all_on_a_thousand_roles_then_copy_draws_once_and_is_quick(node, tmp_path):
    class Many(CopyRolesGateway):
        def list_roles(self):
            listed = super(Many, self).list_roles()
            listed.extend({"name": "bulk%04d" % n, "content": {}} for n in range(1000))
            return listed
    began = time.time()
    page = copy_roles_page(node, tmp_path, [ANALYST_NINE, SELECT_ALL, ANALYST_COPY], gateway=Many,
                           probe=[".ea-save"], timeout=THOUSAND_ROWS_SECONDS)
    assert time.time() - began < THOUSAND_ROWS_SECONDS
    assert ROLE_COPIED + " to 1004 selected roles." in page["root_text"]
    assert save_label(page) == ["Save 1005 change(s)"]


# ------------------------------------------ the deleted role's default app (item 294)

def deleted(role, default_app=None, message=""):
    result = {"role": role, "status": "deleted", "message": message}
    if default_app:
        result["default_app"] = default_app
    return result


def deletion_answer(*results):
    failed = sum(1 for result in results if result["status"] == "error")
    return {"results": list(results), "created": 0, "updated": 0,
            "deleted": len(results) - failed, "unchanged": 0, "failed": failed}


DELETE_TWO = [open_delete("analyst"), STAGE_DELETE, open_delete("lead"), STAGE_DELETE]


def message_box(page, kind):
    """The lines of the message box of one style, [] when there is no such box."""
    return [p["text"] for p in page["probes"][".ea-messages .ea-message.ea-%s div" % kind]]


def delete_and_save(node, tmp_path, answer, steps=(open_delete("analyst"), STAGE_DELETE)):
    page = delete_page(node, tmp_path, steps=list(steps) + SAVE, post_answer=answer,
                       probe=[".ea-messages .ea-message.ea-%s div" % kind
                              for kind in ("success", "info", "error")])
    assert page["errors"] == [], failures(page)
    return page


def test_a_removed_default_app_adds_one_summary_line_to_the_green_box(node, tmp_path):
    page = delete_and_save(node, tmp_path, deletion_answer(deleted("analyst", "removed")))
    assert message_box(page, "success") == [
        "Deleted 1 role(s).", "Also removed the default app saved for 1 deleted role."]
    assert message_box(page, "info") == [] and message_box(page, "error") == []


def test_the_summary_line_counts_the_roles_and_names_none(node, tmp_path):
    page = delete_and_save(node, tmp_path, deletion_answer(deleted("analyst", "removed"),
                                                           deleted("lead", "removed")), steps=DELETE_TWO)
    assert message_box(page, "success") == [
        "Deleted 2 role(s).", "Also removed the default app saved for 2 deleted roles."]


def test_a_default_app_left_behind_is_explained_in_the_information_box(node, tmp_path):
    message = 'Deleted, but its default app ("launcher") is still there <b>now</b>.'
    page = delete_and_save(node, tmp_path, deletion_answer(deleted("analyst", "left", message)))
    assert message_box(page, "info") == ["Deleted 1 role(s).", "analyst: " + message]
    assert message_box(page, "success") == [] and message_box(page, "error") == []
    assert "will be deleted" not in page["root_text"]   # no longer staged
    assert "Save changes" in page["root_text"]


def test_left_and_removed_beside_a_failure_follow_the_failures_in_the_red_box(node, tmp_path):
    answer = deletion_answer(deleted("analyst", "left", "Deleted, but left."),
                             deleted("lead", "removed"),
                             {"role": "mine", "status": "error", "message": "Not deleted: no"})
    page = delete_and_save(node, tmp_path, answer, steps=DELETE_TWO)
    assert message_box(page, "error") == [
        "Deleted 2 role(s); 1 could not be saved and still show as unsaved:",
        "mine: Not deleted: no",
        "analyst: Deleted, but left.",
        "Also removed the default app saved for 1 deleted role."]
    assert message_box(page, "success") == [] and message_box(page, "info") == []


def test_a_failed_reload_after_a_deletion_keeps_what_the_save_said(node, tmp_path):
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + SAVE, later_status=503,
                       post_answer=deletion_answer(deleted("analyst", "left", "Deleted, but left.")),
                       probe=[".ea-messages .ea-message.ea-%s div" % kind for kind in ("success", "info", "error")])
    assert page["errors"] == [], failures(page)
    lines = message_box(page, "error")
    assert lines[:2] == ["Deleted 1 role(s).", "analyst: Deleted, but left."] and len(lines) == 3
    assert lines[2].startswith("The roles could not be read again, so the table may show values from before the save: ")
    assert message_box(page, "success") == [] and message_box(page, "info") == []


def test_a_failed_reload_after_a_user_save_keeps_what_the_save_said(node, tmp_path):
    steps = [{"check": '.ea-cell input[data-user="alice"][data-item="admin"]'}] + SAVE
    answer = {"results": [{"user": "alice", "status": "updated", "message": ""}], "updated": 1,
              "unchanged": 0, "failed": 0}
    page = run_page(node, tmp_path, "user_management", steps=steps, post_answer=answer, later_status=503,
                    probe=[".ea-messages .ea-message.ea-error div"])
    assert page["errors"] == [], failures(page)
    lines = message_box(page, "error")
    assert lines[0] == "Updated 1 user(s)." and len(lines) == 2
    assert lines[1].startswith("The users could not be read again, so the table may show values from before the save: ")


def test_a_failed_reload_after_applying_to_objects_keeps_what_was_applied(node, tmp_path):
    model = toggle_model()
    answer = {"apps": [], "app_acls": [], "applied": 1, "failed": 0, "restart_required": False, "results": [
        {"key": key_of(model, "errors_only"), "status": "applied", "message": 'Disabled "errors_only".'}]}
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}, {"click": APPLY}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, post_answer=answer, later_status=503)
    assert page["errors"] == [], failures(page)
    assert "Applied changes to 1 object:" in page["root_text"]
    assert 'Disabled "errors_only".' in page["root_text"]
    assert "The apps could not be read again, so the page may show values from before the save: " in page["root_text"]
    assert "Could not load the apps." not in page["root_text"]


# ------------------------------ a save that was accepted but could not be checked (item 364)

NOTE_BOXES = [".ea-messages .ea-message.ea-%s div" % kind for kind in ("success", "info", "error")]
USER_NOTE = ("Saved, but Splunk could not be asked for the user's roles to check them "
             "(splunkd returned HTTP 503). Reload to see what Splunk holds.")
OBJECT_NOTE = ('Disabled search macro "errors_only". Saved, but Splunk could not be asked for its new state '
               "to check it (splunkd returned HTTP 503). Reload to see what Splunk holds.")
TICK_ADMINS = [{"check": '.ea-cell input[data-user="%s"][data-item="admin"]' % user} for user in ("alice", "bob")]


def user_answer(*results):
    count = lambda status: len([r for r in results if r[1] == status])
    return {"results": [{"user": u, "status": status, "message": message} for u, status, message in results],
            "updated": count("updated"), "unchanged": count("unchanged"), "failed": count("error")}


def saved_users(node, tmp_path, answer, after=(), **overrides):
    page = run_page(node, tmp_path, "user_management", steps=TICK_ADMINS + SAVE + list(after), post_answer=answer,
                    probe=NOTE_BOXES + [".ea-save"], **overrides)
    assert page["errors"] == [], failures(page)
    return page


def boxes(page):
    return tuple(message_box(page, kind) for kind in ("success", "info", "error"))


def test_user_saves_that_could_not_be_checked_are_told_in_the_information_box(node, tmp_path):
    # bob's note is not one to repeat: an unchanged user is counted, as before.
    answer = user_answer(("alice", "updated", USER_NOTE), ("carol", "updated", ""),
                         ("bob", "unchanged", "User already matched the requested state."))
    page = saved_users(node, tmp_path, answer)
    assert boxes(page) == ([], ["Updated 2 user(s). 1 already matched what you asked for.",
                                "alice: " + USER_NOTE], [])
    assert save_label(page) == ["Save changes"]   # the saved edit is no longer staged


def test_a_user_save_with_every_check_made_is_still_the_green_box(node, tmp_path):
    page = saved_users(node, tmp_path, user_answer(("alice", "updated", ""), ("bob", "updated", "")))
    assert boxes(page) == (["Updated 2 user(s)."], [], [])


def test_an_unchecked_user_save_is_told_beside_another_users_failure(node, tmp_path):
    answer = user_answer(("alice", "updated", USER_NOTE), ("bob", "error", "Role=admin is not grantable"))
    page = saved_users(node, tmp_path, answer)
    assert boxes(page) == ([], [], [
        "Updated 1 user(s); 1 could not be updated and still show as unsaved:",
        "bob: Role=admin is not grantable", "alice: " + USER_NOTE])
    assert save_label(page) == ["Save 1 change(s)"]   # only the failed one


def test_an_unchecked_user_save_is_still_told_when_the_users_cannot_be_read_again(node, tmp_path):
    page = saved_users(node, tmp_path, user_answer(("alice", "updated", USER_NOTE)), later_status=503)
    success, info, error = boxes(page)
    assert (success, info) == ([], [])
    assert error[:2] == ["Updated 1 user(s).", "alice: " + USER_NOTE] and len(error) == 3, error
    assert error[2].startswith("The users could not be read again, so the table may show values from before the save: ")


@pytest.mark.parametrize("box", [{"check": ".ea-select-column", "nth": 0}, {"check": ".ea-select-row", "nth": 0}],
                         ids=["column", "row"])
def test_the_note_of_an_unchecked_save_stays_when_a_row_or_column_box_is_ticked(node, tmp_path, box):
    page = saved_users(node, tmp_path, user_answer(("alice", "updated", USER_NOTE)), after=[box])
    assert save_label(page) != ["Save changes"], "the premise: the box staged something"
    assert boxes(page) == ([], ["Updated 1 user(s).", "alice: " + USER_NOTE], [])


def test_a_bulk_untick_that_keeps_a_role_says_so_in_place_of_the_note(node, tmp_path):
    # Column 2 is "user", the only role alice has: unticking it has something of its own to say.
    page = saved_users(node, tmp_path, user_answer(("alice", "updated", USER_NOTE)),
                       after=[{"uncheck": ".ea-select-column", "nth": 2}])
    assert message_box(page, "info") == ["1 user(s) kept user: a user must keep at least one role."]


def object_results(model, *results):
    return [{"key": key_of(model, name) if name in ("errors_only", "Errors per hour") else name,
             "status": status, "message": message, "unchecked": unchecked}
            for name, status, message, unchecked in results]


def applied_objects(node, tmp_path, results, **overrides):
    model = toggle_model()
    model["warnings"] = []   # their box has the information style too
    listed = object_results(model, *results)
    answer = {"apps": [], "app_acls": [], "restart_required": False, "results": listed,
              "applied": len([r for r in listed if r["status"] == "applied"]),
              "failed": len([r for r in listed if r["status"] == "error"])}
    steps = [tick(node, tmp_path, "errors_only"), {"click": DISABLE}, {"click": APPLY}]
    page = run_page(node, tmp_path, "app_management", model=model, steps=steps, post_answer=answer, probe=NOTE_BOXES,
                    **overrides)
    assert page["errors"] == [], failures(page)
    return page


def test_an_unchecked_disable_is_told_in_the_information_box(node, tmp_path):
    page = applied_objects(node, tmp_path, [("errors_only", "applied", OBJECT_NOTE, True),
                                            ("Errors per hour", "applied", 'Disabled "Errors per hour".', False)])
    assert boxes(page) == ([], ["Applied changes to 2 objects:", OBJECT_NOTE, 'Disabled "Errors per hour".'], [])


def test_a_checked_apply_is_still_the_green_box(node, tmp_path):
    page = applied_objects(node, tmp_path, [("errors_only", "applied", 'Disabled "errors_only".', False)])
    assert boxes(page) == (["Applied changes to 1 object:", 'Disabled "errors_only".'], [], [])


def test_every_note_is_shown_past_the_first_ten_objects(node, tmp_path):
    plain = [("plain%02d" % i, "applied", 'Disabled "plain%02d".' % i, False) for i in range(12)]
    notes = [("late%d" % i, "applied", "Note %d." % i, True) for i in range(11)]
    page = applied_objects(node, tmp_path, plain + notes)
    assert message_box(page, "info") == (
        ["Applied changes to 23 objects:"] + ["Note %d." % i for i in range(11)] +
        ['Disabled "plain%02d".' % i for i in range(10)] + ["...and 2 more."])


def test_an_unchecked_disable_is_told_beside_another_objects_failure(node, tmp_path):
    page = applied_objects(node, tmp_path, [
        ("errors_only", "applied", OBJECT_NOTE, True),
        ("Errors per hour", "error", '"Errors per hour": You do not have permission.', False),
        ("quiet", "applied", 'Disabled "quiet".', False)])
    assert boxes(page) == ([], [], [
        "Applied 2 changes; 1 item could not be changed and still show as staged:",
        '"Errors per hour": You do not have permission.', OBJECT_NOTE])


def test_an_unchecked_disable_is_still_told_when_the_apps_cannot_be_read_again(node, tmp_path):
    page = applied_objects(node, tmp_path, [("errors_only", "applied", OBJECT_NOTE, True)], later_status=503)
    success, info, error = boxes(page)
    assert (success, info) == ([], [])
    assert error[:2] == ["Applied changes to 1 object:", OBJECT_NOTE] and len(error) == 3, error
    assert error[2].startswith("The apps could not be read again, so the page may show values from before the save: ")


# ---------------------------------------- "imported:" values follow what is staged (item 313)

# Values that differ role by role, so it shows whose value a line is. A role or field not named
# here holds what splunkd gives a new role.
NEW_ROLE_VALUES = {"srchJobsQuota": 3, "rtSrchJobsQuota": 6, "srchDiskQuota": 100, "srchTimeWin": -1,
                   "srchTimeEarliest": -1, "srchFilter": "", "srchFederatedProvidersAllowed": ["*"],
                   "srchFederatedProvidersDefault": ["*"]}
ROLE_VALUES = {
    "admin": {"srchJobsQuota": 50, "rtSrchJobsQuota": 100, "srchDiskQuota": 10000, "srchTimeWin": 0},
    "power": {"srchJobsQuota": 10, "rtSrchJobsQuota": 20, "srchDiskQuota": 500, "srchTimeEarliest": 86400},
    "user": {"srchFilter": "host=user"},
    "rb": {"srchJobsQuota": 1, "srchTimeWin": 60, "srchFilter": "host=rb",
           "srchFederatedProvidersAllowed": ["prov_b"], "srchFederatedProvidersDefault": []},
    "rc": {"srchJobsQuota": 2, "srchFilter": "host=rc", "srchFederatedProvidersAllowed": ["prov_c"]},
    "analyst": {"srchJobsQuota": 8, "rtSrchJobsQuota": 12, "srchDiskQuota": 200, "srchTimeWin": 3600,
                "srchTimeEarliest": 7200, "srchFilter": "host=analyst",
                "srchFederatedProvidersAllowed": ["prov_a"]},
}


class ImportedGateway(InheritGateway):
    """InheritGateway's roles with settings, and the imported_* values splunkd would report."""
    VALUES = ROLE_VALUES

    def list_roles(self):
        roles = InheritGateway.list_roles(self)
        own = dict((role["name"], dict(NEW_ROLE_VALUES, **self.VALUES.get(role["name"], {})))
                   for role in roles)
        imports = dict((role["name"], role["content"]["imported_roles"]) for role in roles)
        for role in roles:
            seen, stack = set(), [role["name"]]
            while stack:
                for other in imports.get(stack.pop(), []):
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            seen.discard(role["name"])
            role["content"].update(own[role["name"]])
            for field in IMPORTED_RULED:
                sources = [(other, own[other][field] if isinstance(own[other][field], list)
                            else str(own[other][field])) for other in seen if other in own]
                role["content"]["imported_" + field] = splunkd_imported(field, sources)
        return roles


def imported_model(gateway=ImportedGateway):
    return _ok(core.handle_request("GET", None, gateway()))


SETTING_CELLS = "table.ea-settings td.ea-setting-cell"
SETTING_INPUTS = "table.ea-settings .ea-setting-input"
IMPORTED_LINES = "table.ea-settings .ea-imported"
IMPORTED_PROBES = [SETTING_CELLS, SETTING_INPUTS, IMPORTED_LINES, "table.ea-settings"]
SETTINGS_IDS = ("providers", "restrictions", "resources")
MAY_CHANGE = ("From imported roles, as saved: %s. Easy Admin cannot tell what your unsaved changes "
              "will make it.")
NOT_KNOWN = "Easy Admin cannot tell what the imported roles will give before you save."


def open_settings(tab_id):
    ids = [tab["id"] for tab in imported_model()["tabs"]]
    return {"click": ".ea-tab", "nth": ids.index(tab_id)}


RESOURCES, RESTRICTIONS, PROVIDERS = (open_settings(tab_id) for tab_id in
                                      ("resources", "restrictions", "providers"))


def setting_input(role, field):
    return '.ea-setting-input[data-role="%s"][data-field="%s"]' % (role, field)


def type_setting(role, field, value):
    return {"fill": setting_input(role, field), "value": value, "change": True}


def imports(role, other, on=True):
    """The steps that tick (or untick) ``other`` under ``role`` on the Inheritance tab."""
    return [TAB_ROLES, {"check" if on else "uncheck": cellbox(role, other)}]


def imported_page(node, tmp_path, steps, model=None, **overrides):
    page = run_page(node, tmp_path, "role_management", steps=list(steps), probe=IMPORTED_PROBES,
                    model=model or imported_model(), **overrides)
    assert page["errors"] == [], failures(page)
    return page


def imported_lines(page):
    """{(role, field): (the line, the cell's hover text)} of every line drawn on the settings tab."""
    cells, inputs = page["probes"][SETTING_CELLS], page["probes"][SETTING_INPUTS]
    shown = page["probes"][IMPORTED_LINES]
    assert len(cells) == len(inputs) > 0
    titled = [(cell, box) for cell, box in zip(cells, inputs) if cell["attrs"].get("title")]
    assert len(titled) == len(shown), "a line and its hover text come together"
    found = {}
    for (cell, box), line in zip(titled, shown):
        assert cell["text"].endswith(line["text"]), (cell["text"], line["text"])
        found[(box["attrs"]["data-role"], box["attrs"]["data-field"])] = (line["text"], cell["attrs"]["title"])
    return found


def server_lines(model, tab_id):
    """The lines and hover texts for what the endpoint itself answered, under the roles that import
    a role: what it reports for the others is inherited from nobody (item 376)."""
    tab = next(tab for tab in model["tabs"] if tab["id"] == tab_id)
    importing = set(role["name"] for role in model["roles"] if role["imported_roles"])
    found = {}
    for role, fields in tab["values"].items():
        if role not in importing:
            continue
        for field, loaded in fields.items():
            imported = loaded["imported"]
            text = ", ".join(imported) if isinstance(imported, list) else imported
            if text not in (None, ""):
                found[(role, field)] = ("imported: " + text, "From imported roles: " + text)
    return found


def after_save(value, saved=""):
    """A line the staged changes make differ from the saved one."""
    title = "From imported roles after Save: %s." % value
    return ("imported: %s" % value, title + (" Saved now: %s." % saved if saved != "" else ""))


def same(value):
    return ("imported: %s" % value, "From imported roles: %s" % value)


def of_role(lines, role):
    return dict((field, line) for (name, field), line in lines.items() if name == role)


@pytest.mark.parametrize("tab_id", SETTINGS_IDS)
def test_with_nothing_staged_every_imported_line_is_the_servers(node, tmp_path, tab_id):
    model = imported_model()
    page = imported_page(node, tmp_path, [open_settings(tab_id)], model=model)
    expected = server_lines(model, tab_id)
    assert expected and imported_lines(page) == expected


def test_ticking_an_import_shows_what_it_will_give_before_a_save(node, tmp_path):
    page = imported_page(node, tmp_path, imports("lead", "power") + [RESOURCES])
    assert of_role(imported_lines(page), "lead") == {
        "srchJobsQuota": after_save("10", "8"), "rtSrchJobsQuota": after_save("20", "12"),
        "srchDiskQuota": after_save("500", "200"), "srchTimeWin": same("3600"),
        "srchTimeEarliest": same("-1")}


def test_unticking_the_import_again_puts_the_saved_lines_back(node, tmp_path):
    model = imported_model()
    steps = imports("lead", "power") + imports("lead", "power", on=False) + [RESOURCES]
    page = imported_page(node, tmp_path, steps, model=model)
    assert imported_lines(page) == server_lines(model, "resources")


def test_an_import_staged_on_an_imported_role_reaches_its_importers(node, tmp_path):
    # analyst imports rb (which imports rc), and lead imports analyst.
    steps = imports("analyst", "rb")
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESTRICTIONS]))
    assert lines[("analyst", "srchFilter")] == after_save("host=rb OR host=rc OR host=user", "host=user")
    assert lines[("lead", "srchFilter")] == after_save(
        "host=analyst OR host=rb OR host=rc OR host=user", "host=analyst OR host=user")
    lines = imported_lines(imported_page(node, tmp_path, steps + [PROVIDERS]))
    assert lines[("lead", "srchFederatedProvidersAllowed")] == after_save(
        "*, prov_a, prov_b, prov_c", "*, prov_a")


def test_unticking_a_roles_last_import_takes_its_lines_away(node, tmp_path):
    steps = imports("lead", "analyst", on=False)
    for tab in (RESOURCES, RESTRICTIONS, PROVIDERS):
        lines = imported_lines(imported_page(node, tmp_path, steps + [tab]))
        assert not of_role(lines, "lead") and of_role(lines, "power"), tab


def test_a_staged_deletion_of_an_imported_role_shows_on_its_importers(node, tmp_path):
    stage = [open_delete("analyst"), STAGE_DELETE]
    answers = {"get_answers": {APPS_URL: apps_answer()}}
    lines = imported_lines(imported_page(node, tmp_path, stage + [RESOURCES], **answers))
    assert of_role(lines, "lead") == {}, "its only import is about to go"
    assert of_role(lines, "power"), "and the other rows keep theirs"
    assert of_role(lines, "analyst") == {}, "the row that is about to go shows none"
    model = imported_model()
    page = imported_page(node, tmp_path, stage + [{"click": ".ea-discard-delete"}, RESOURCES],
                         model=model, **answers)
    assert imported_lines(page) == server_lines(model, "resources")


def test_a_staged_new_role_shows_lines_only_once_it_imports_something(node, tmp_path):
    lines = imported_lines(imported_page(node, tmp_path, NEW_ROLE_STEPS + [RESOURCES]))
    assert not of_role(lines, "splktest_x")
    lines = imported_lines(imported_page(
        node, tmp_path, NEW_ROLE_STEPS + imports("splktest_x", "power") + [RESOURCES]))
    assert of_role(lines, "splktest_x") == {
        "srchJobsQuota": after_save("10"), "rtSrchJobsQuota": after_save("20"),
        "srchDiskQuota": after_save("500"), "srchTimeWin": after_save("-1"),
        "srchTimeEarliest": after_save("-1")}


def test_a_staged_clone_shows_what_its_imports_give(node, tmp_path):
    steps = [{"click": '.ea-clone[data-role="lead"]'}, {"click": ".ea-new-role-stage"}, RESOURCES]
    lines = imported_lines(imported_page(node, tmp_path, steps))
    assert of_role(lines, "lead_copy") == {
        "srchJobsQuota": after_save("8"), "rtSrchJobsQuota": after_save("12"),
        "srchDiskQuota": after_save("200"), "srchTimeWin": after_save("3600"),
        "srchTimeEarliest": after_save("-1")}


# The box left typed in and not left: a redraw would put the saved value back into it.
UNSENT = {"fill": setting_input("power", "rtSrchJobsQuota"), "value": "77"}


def setting_of(page, role, field):
    """What the drawn box holds: "no line" means nothing until the row is there."""
    return next(box["value"] for box in page["probes"][SETTING_INPUTS]
                if box["attrs"]["data-role"] == role and box["attrs"]["data-field"] == field)


def unsent_value(page):
    return setting_of(page, "power", "rtSrchJobsQuota")


def test_a_value_typed_on_an_imported_role_changes_its_importers_at_once(node, tmp_path):
    page = imported_page(node, tmp_path, [RESOURCES, UNSENT, type_setting("user", "srchJobsQuota", "20")])
    lines = imported_lines(page)
    assert lines[("power", "srchJobsQuota")] == after_save("20", "3")
    assert lines[("admin", "srchJobsQuota")] == after_save("20", "10")
    assert lines[("lead", "srchJobsQuota")] == after_save("20", "8")
    assert unsent_value(page) == "77", "the table was not drawn again"


@pytest.mark.parametrize("undo", [
    [{"click": '.ea-discard-one[data-role="user"]'}],
    [{"click": ".ea-save"}, {"click": ".ea-review-discard"}],
    [{"click": ".ea-discard"}],
    [type_setting("user", "srchJobsQuota", "3")],
], ids=["the-x", "the-reviews-x", "discard-changes", "typing-it-back"])
def test_undoing_a_typed_value_puts_the_saved_lines_back(node, tmp_path, undo):
    model = imported_model()
    page = imported_page(node, tmp_path, [RESOURCES, type_setting("user", "srchJobsQuota", "20")] + undo,
                         model=model)
    assert imported_lines(page) == server_lines(model, "resources")


def test_a_refused_value_is_not_shown_to_the_importers(node, tmp_path):
    model = imported_model()
    refused = type_setting("user", "srchJobsQuota", "lots")
    for steps in ([refused], [type_setting("user", "srchJobsQuota", "20"), refused]):
        page = imported_page(node, tmp_path, [RESOURCES] + steps, model=model)
        assert imported_lines(page) == server_lines(model, "resources"), steps


def test_a_typed_filter_and_provider_list_reach_the_importers(node, tmp_path):
    page = imported_page(node, tmp_path, [RESTRICTIONS, type_setting("power", "srchFilter", "  host=p  ")])
    assert imported_lines(page)[("admin", "srchFilter")] == after_save("host=p OR host=user", "host=user")
    page = imported_page(node, tmp_path, [
        PROVIDERS, type_setting("user", "srchFederatedProvidersAllowed", "b, a, b")])
    assert imported_lines(page)[("power", "srchFederatedProvidersAllowed")] == after_save("a, b", "*")


def test_an_importer_of_a_new_role_without_values_is_told_it_may_change(node, tmp_path):
    steps = NEW_ROLE_STEPS + imports("lead", "splktest_x")
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESOURCES]))
    lead = of_role(lines, "lead")
    assert lead["srchJobsQuota"] == ("imported (may change on Save): 8", MAY_CHANGE % "8")
    assert lead["srchTimeWin"] == ("imported (may change on Save): 3600", MAY_CHANGE % "3600")
    # An empty filter is known to be empty: the new role adds none.
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESTRICTIONS]))
    assert lines[("lead", "srchFilter")] == same("host=analyst OR host=user")
    # Once a value is typed on the new role, the line says it again.
    page = imported_page(node, tmp_path, steps + [RESOURCES, type_setting("splktest_x", "srchJobsQuota", "90")])
    assert imported_lines(page)[("lead", "srchJobsQuota")] == after_save("90", "8")


def test_a_new_role_that_imports_a_new_role_says_the_value_is_not_known(node, tmp_path):
    second = [{"click": ".ea-new-role-open"}, {"fill": ".ea-new-role-name", "value": "splktest_y"},
              {"click": ".ea-new-role-stage"}]
    steps = NEW_ROLE_STEPS + second + imports("splktest_y", "splktest_x") + [RESOURCES]
    lines = imported_lines(imported_page(node, tmp_path, steps))
    assert of_role(lines, "splktest_y")["srchJobsQuota"] == ("imported: not known until you save", NOT_KNOWN)


def test_a_role_the_account_cannot_see_makes_a_changed_value_unknown(node, tmp_path):
    # cyc_a imports ghost, which is not listed.
    model = imported_model()
    steps = imports("power", "cyc_a")
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESOURCES], model=model))
    assert lines[("power", "srchJobsQuota")] == ("imported (may change on Save): 3", MAY_CHANGE % "3")
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESTRICTIONS], model=model))
    assert lines[("power", "srchFilter")] == ("imported (may change on Save): host=user", MAY_CHANGE % "host=user")
    # With nothing staged the server's own values are shown for the same roles.
    lines = imported_lines(imported_page(node, tmp_path, [RESOURCES], model=model))
    assert lines == server_lines(model, "resources")


def test_a_splunk_that_combines_a_setting_otherwise_is_not_guessed_for(node, tmp_path):
    model = imported_model()
    values = next(tab for tab in model["tabs"] if tab["id"] == "resources")["values"]
    values["admin"]["srchJobsQuota"]["imported"] = "999"     # no rule here gives this
    page = imported_page(node, tmp_path, imports("lead", "power") + [RESOURCES], model=model)
    lead = of_role(imported_lines(page), "lead")
    assert lead["srchJobsQuota"] == ("imported (may change on Save): 8", MAY_CHANGE % "8")
    assert lead["rtSrchJobsQuota"] == after_save("20", "12"), "the other settings still follow"


def test_a_setting_splunk_reports_no_imported_value_for_never_gets_a_line(node, tmp_path):
    model = imported_model()
    for fields in next(tab for tab in model["tabs"] if tab["id"] == "resources")["values"].values():
        fields["srchDiskQuota"]["imported"] = None
    steps = NEW_ROLE_STEPS + imports("splktest_x", "power") + imports("lead", "power") + [RESOURCES]
    lines = imported_lines(imported_page(node, tmp_path, steps, model=model))
    assert not [key for key in lines if key[1] == "srchDiskQuota"], lines
    assert lines[("splktest_x", "srchJobsQuota")] == after_save("10")


def test_a_value_reported_for_some_roles_only_is_not_taken_away_without_a_word(node, tmp_path):
    # One role without the value is no reason to drop the saved line of another.
    model = imported_model()
    values = next(tab for tab in model["tabs"] if tab["id"] == "resources")["values"]
    values["user"]["srchJobsQuota"]["imported"] = None
    page = imported_page(node, tmp_path, imports("lead", "power") + [RESOURCES], model=model)
    lead = of_role(imported_lines(page), "lead")
    assert lead["srchJobsQuota"] == ("imported (may change on Save): 8", MAY_CHANGE % "8")
    assert lead["rtSrchJobsQuota"] == after_save("20", "12"), "the other settings still follow"


def test_typing_on_a_large_settings_tab_with_chained_imports_is_quick(node, tmp_path):
    class Large(ImportedGateway):
        SPEC = [("role%03d" % n, ["role%03d" % (n - 1)] if n else [], [], [], []) for n in range(200)]
        VALUES = {}

    steps = [RESOURCES] + [type_setting("role000", "srchJobsQuota", str(n)) for n in range(10, 20)]
    began = time.time()
    page = imported_page(node, tmp_path, steps, model=imported_model(Large))
    assert time.time() - began < 60
    assert imported_lines(page)[("role199", "srchJobsQuota")] == after_save("19", "3")


def test_a_line_waits_for_the_click_that_left_the_field(node, tmp_path):
    # The change fires as the mouse goes down on the next control; a line that appeared or went then
    # would move that control from under the pointer.
    model = imported_model()
    steps = [RESOURCES, type_setting("user", "rtSrchJobsQuota", "9"),
             {"mousedown": '.ea-discard-one[data-role="user"][data-field="rtSrchJobsQuota"]', "hold": True},
             type_setting("user", "srchJobsQuota", "20")]
    held = imported_lines(imported_page(node, tmp_path, steps, model=model))
    assert held[("power", "srchJobsQuota")] == same("3"), "not drawn while the button is down"
    lines = imported_lines(imported_page(node, tmp_path, steps + [{"release": True}], model=model))
    assert lines[("power", "srchJobsQuota")] == after_save("20", "3")
    assert lines[("power", "rtSrchJobsQuota")] == same("6"), "and the click on the x landed"


def test_the_export_says_how_many_imported_values_differ_on_the_page(node, tmp_path):
    export = {"click": ".ea-export"}
    note = 'value(s) were different on the page because of unsaved changes: the file holds what Splunk has saved.'
    page = imported_page(node, tmp_path, imports("lead", "power") + [RESOURCES, export])
    rows = dict((row[0], row) for row in csv_rows(page["downloads"][0]))
    assert rows["lead"][rows["role"].index("srchJobsQuota (imported)")] == "8", "the file holds what is saved"
    assert '3 "(imported)" ' + note in page["root_text"], page["root_text"]
    # A line that goes counts, and so does one that can no longer be worked out.
    page = imported_page(node, tmp_path, imports("lead", "analyst", on=False) + [RESTRICTIONS, export])
    assert '1 "(imported)" ' + note in page["root_text"], page["root_text"]
    page = imported_page(node, tmp_path, imports("power", "cyc_a") + [RESTRICTIONS, export])
    assert '2 "(imported)" ' + note in page["root_text"], "power, and admin who imports it"
    # Nothing staged, or inheritance left out of the file: nothing to say. A new role has no row.
    for steps in ([RESOURCES, export],
                  imports("lead", "power") + [RESOURCES, {"uncheck": "#ea-export-inherit"}, export],
                  NEW_ROLE_STEPS + imports("splktest_x", "power") + [RESOURCES, export]):
        page = imported_page(node, tmp_path, steps)
        assert note not in page["root_text"], (steps, page["root_text"])


def test_the_legend_says_the_imported_values_follow_unsaved_changes(node, tmp_path):
    page = imported_page(node, tmp_path, [RESOURCES, {"toggle": ".ea-legend details"}])
    assert '"imported" shows what its imported roles provide. It follows unsaved changes: it shows ' \
        'what Splunk will report after Save. A role that imports no role has no such line.' \
        in page["root_text"]


# ---------------------------------------- no line under a role that imports nothing (item 376)

class ImportlessGateway(ImportedGateway):
    """"zero" holds real zeros for "imp0" to import; "blind" imports only a role that is not listed."""
    SPEC = ImportedGateway.SPEC + [("zero", [], [], [], []), ("imp0", ["zero"], [], [], []),
                                   ("blind", ["ghost"], [], [], [])]
    VALUES = dict(ROLE_VALUES, zero={"srchJobsQuota": 0, "rtSrchJobsQuota": 0, "srchDiskQuota": 0})


EXPORT = {"click": ".ea-export"}
DIFFERENT = ' "(imported)" value(s) were different on the page'


def importless_page(node, tmp_path, steps, **overrides):
    return imported_page(node, tmp_path, steps, model=imported_model(ImportlessGateway), **overrides)


def exported(page):
    """{role: {column: cell}} of the one file the page downloaded."""
    rows = csv_rows(page["downloads"][0])
    return dict((row[0], dict(zip(rows[0], row))) for row in rows[1:])


def test_a_role_that_imports_nothing_has_no_line_but_an_imported_zero_keeps_its(node, tmp_path):
    page = importless_page(node, tmp_path, [RESOURCES])
    assert setting_of(page, "user", "srchJobsQuota") == "3", "the premise: the row is drawn"
    lines = imported_lines(page)
    for role in ("user", "rc", "site", "zero"):
        assert of_role(lines, role) == {}, role
    for role in ("imp0", "blind"):
        assert of_role(lines, role)["srchJobsQuota"] == same("0"), role
        assert of_role(lines, role)["srchTimeWin"] == same("-1"), role


def test_a_further_import_that_gives_the_same_value_leaves_the_line_as_saved(node, tmp_path):
    # imp0's 0 comes from "zero", and a 0 wins over the 3 of "user": nothing to call "after Save".
    page = importless_page(node, tmp_path, imports("imp0", "user") + [RESOURCES])
    assert of_role(imported_lines(page), "imp0")["srchJobsQuota"] == same("0")


def test_a_first_import_does_not_give_a_saved_value(node, tmp_path):
    page = importless_page(node, tmp_path, imports("rc", "user") + [RESOURCES])
    assert of_role(imported_lines(page), "rc") == {
        "srchJobsQuota": after_save("3"), "rtSrchJobsQuota": after_save("6"),
        "srchDiskQuota": after_save("100"), "srchTimeWin": after_save("-1"),
        "srchTimeEarliest": after_save("-1")}


def test_a_first_import_that_cannot_be_worked_out_gives_no_saved_value(node, tmp_path):
    lines = imported_lines(importless_page(node, tmp_path, imports("site", "blind") + [RESOURCES]))
    assert of_role(lines, "site")["srchJobsQuota"] == ("imported: not known until you save", NOT_KNOWN)


def test_unticking_a_first_import_again_leaves_no_line(node, tmp_path):
    steps = imports("site", "user") + imports("site", "user", on=False) + [RESOURCES, EXPORT]
    page = importless_page(node, tmp_path, steps)
    assert setting_of(page, "site", "srchJobsQuota") == "3"
    assert of_role(imported_lines(page), "site") == {}
    assert DIFFERENT not in page["root_text"]


def test_a_last_import_of_zeros_taken_away_is_counted_in_the_export_message(node, tmp_path):
    page = importless_page(node, tmp_path, imports("imp0", "zero", on=False) + [RESOURCES, EXPORT])
    assert setting_of(page, "imp0", "srchJobsQuota") == "3"
    assert of_role(imported_lines(page), "imp0") == {}
    assert exported(page)["imp0"]["srchJobsQuota (imported)"] == "0", "the import is still saved"
    assert "5" + DIFFERENT in page["root_text"], page["root_text"]


def test_unticking_an_import_the_account_cannot_see_takes_the_lines_away(node, tmp_path):
    page = importless_page(node, tmp_path, imports("blind", "ghost", on=False) + [RESOURCES])
    assert setting_of(page, "blind", "srchJobsQuota") == "3"
    assert of_role(imported_lines(page), "blind") == {}


@pytest.mark.parametrize("tab_id", SETTINGS_IDS)
def test_the_csv_leaves_imported_cells_empty_only_for_a_role_that_imports_nothing(node, tmp_path, tab_id):
    # "zero" gives "imp0" real zeros, and "blind" imports only a role that is not listed.
    model = imported_model(ImportlessGateway)
    page = imported_page(node, tmp_path, [open_settings(tab_id), EXPORT], model=model)
    rows = exported(page)
    tab = next(tab for tab in model["tabs"] if tab["id"] == tab_id)
    importing = set(role["name"] for role in model["roles"] if role["imported_roles"])
    assert {"imp0", "blind"} <= importing and not importing & {"user", "rc", "site", "zero"}
    expected = {}
    for role, fields in tab["values"].items():
        for field, loaded in fields.items():
            value = loaded["imported"]
            value = ", ".join(value) if isinstance(value, list) else value
            expected[(role, field)] = str(value) if role in importing and value is not None else ""
    assert dict(((role, column[:-len(" (imported)")]), cell) for role, row in rows.items()
                for column, cell in row.items() if column.endswith(" (imported)")) == expected
    if tab_id == "resources":
        # Not by the value: the 0 and -1 an import gives stay.
        for role in ("imp0", "blind"):
            assert (rows[role]["srchJobsQuota (imported)"], rows[role]["srchTimeWin (imported)"]) == ("0", "-1")
        for role in ("user", "zero"):
            assert (rows[role]["srchJobsQuota (imported)"], rows[role]["srchTimeWin (imported)"]) == ("", "")


@pytest.mark.parametrize("value", ["user", "zero"], ids=["other-values", "the-same-as-reported"])
def test_a_first_import_is_counted_for_every_line_the_empty_cells_lack(node, tmp_path, value):
    # The import is not saved, so the file's cells stay empty under all five lines the page draws,
    # also where the value equals the 0 or -1 Splunk reports for the role that imports nothing.
    page = importless_page(node, tmp_path, imports("site", value) + [RESOURCES, EXPORT])
    assert exported(page)["site"]["srchJobsQuota (imported)"] == ""
    assert len(of_role(imported_lines(page), "site")) == 5
    assert of_role(imported_lines(page), "site")["srchJobsQuota"] == \
        after_save("3" if value == "user" else "0")
    assert "5" + DIFFERENT in page["root_text"], page["root_text"]


def test_a_first_import_with_nothing_to_show_is_not_counted(node, tmp_path):
    # "zero" has no filter: no line under "site", and its cell is as empty as the page.
    page = importless_page(node, tmp_path, imports("site", "zero") + [RESTRICTIONS, EXPORT])
    assert exported(page)["site"]["srchFilter (imported)"] == ""
    assert of_role(imported_lines(page), "site") == {}
    assert DIFFERENT not in page["root_text"], page["root_text"]


def test_a_value_typed_on_an_imported_role_draws_nothing_under_the_role_itself(node, tmp_path):
    page = importless_page(node, tmp_path, [RESOURCES, type_setting("user", "srchJobsQuota", "0")])
    lines = imported_lines(page)
    assert lines[("power", "srchJobsQuota")] == after_save("0", "3")
    assert of_role(lines, "user") == {}


def test_hostile_names_a_cycle_and_markup_draw_as_text(node, tmp_path):
    class Hostile(ImportedGateway):
        SPEC = ImportedGateway.SPEC + [
            ("__proto__", [], [], [], []),
            ("constructor", ["__proto__"], [], [], []),
        ]
        VALUES = dict(ROLE_VALUES, **{"__proto__": {"srchFilter": '<b>"x"</b>', "srchJobsQuota": 40},
                                      "constructor": {"srchFilter": "toString"}})

    model = imported_model(Hostile)
    steps = imports("lead", "constructor")
    lines = imported_lines(imported_page(node, tmp_path, steps + [RESTRICTIONS], model=model))
    assert lines[("lead", "srchFilter")] == after_save(
        '<b>"x"</b> OR host=analyst OR host=user OR toString', "host=analyst OR host=user")
    lines = imported_lines(imported_page(
        node, tmp_path, steps + [RESOURCES, type_setting("__proto__", "srchJobsQuota", "70")], model=model))
    assert lines[("lead", "srchJobsQuota")] == after_save("70", "8")
    assert lines[("constructor", "srchJobsQuota")] == after_save("70", "40")
    # The fixture's cycle: a value typed inside it draws without looping.
    imported_page(node, tmp_path, [RESOURCES, type_setting("cyc_b", "srchJobsQuota", "5")], model=model)


# ---------------------------------------------------------------- "Show selected only" (#358)

ONLY = 'input[data-fid="selected-only"]'
ONLY_FILTERS = [".ea-filter", ".ea-app-filter", "button.ea-types-button", "select.ea-owner-filter",
                "select.ea-sharing-filter", "select.ea-state-filter", 'input[data-fid="builtin"]',
                'input[data-fid="hide-empty"]']
ONLY_COUNT = 'Showing only the selected objects: %s. Turn off "Show selected only" to use the filters again.'
FILTER_OFF = 'Turn off "Show selected only" to use this filter.'
BOX_APPS = "section.ea-app"
BOX_APP_META = ".ea-app-meta"


def box_tick(node, tmp_path, name, **overrides):
    """The step that ticks the named object's box (as shown in Boxes, built from the default model)."""
    return {"check": '.ea-select[data-fid="%s"]' % select_fid(node, tmp_path, name, **overrides)}


def only_page(node, tmp_path, steps, probe=(), **overrides):
    page = run_page(node, tmp_path, "app_management", steps=list(steps), probe=[ONLY, ".ea-summary", BAR] +
                    list(probe), **overrides)
    assert page["errors"] == [], failures(page)
    return page


def summary_of(page):
    return page["probes"][".ea-summary"][0]["text"]


def test_the_switch_is_drawn_only_while_something_is_selected_and_starts_off(node, tmp_path):
    slow = box_tick(node, tmp_path, "Slow requests")
    page = only_page(node, tmp_path, [])
    assert page["probes"][ONLY] == [], "nothing is selected"
    page = only_page(node, tmp_path, [slow], probe=[BAR + " label"])
    assert len(page["probes"][ONLY]) == 1 and page["probes"][ONLY][0]["checked"] is False
    assert page["probes"][BAR + " label"][0]["text"].strip() == "Show selected only"
    assert "aria-label" not in page["probes"][ONLY][0]["attrs"], "the visible label names it"
    # Not drawn again after the selection is cleared.
    page = only_page(node, tmp_path, [slow, {"click": 'button[data-fid="clear-selection"]'}])
    assert page["probes"][ONLY] == []


@pytest.mark.parametrize("table", [False, True], ids=["boxes", "table"])
def test_show_selected_only_lists_only_the_ticked_objects_in_the_apps_that_hold_them(node, tmp_path, table):
    view = [TO_TABLE] if table else []
    slow = box_tick(node, tmp_path, "Slow requests")
    probe = [ROW_NAMES, ".ea-object-name", BOX_APPS] + ONLY_FILTERS
    # The filter does not match the ticked object: it is listed beside the matching ones.
    steps = view + [slow, {"fill": ".ea-filter", "value": "errors_"}]
    before = only_page(node, tmp_path, steps, probe=probe)
    assert sorted(names(before, ROW_NAMES if table else ".ea-object-name")) == ["Slow requests", "errors_only"]
    on = only_page(node, tmp_path, steps + [{"check": ONLY}], probe=probe)
    assert names(on, ROW_NAMES if table else ".ea-object-name") == ["Slow requests"]
    assert summary_of(on) == ONLY_COUNT % "1 object in 1 app"
    assert [b["attrs"]["data-app"] for b in on["probes"][BOX_APPS]] == ([] if table else ["myapp"])
    # Every filter is disabled and says why; the name keeps its value.
    for selector in ONLY_FILTERS:
        control = on["probes"][selector][0]
        assert control["disabled"] is True, selector
    for selector in ONLY_FILTERS[:6]:
        assert on["probes"][selector][0]["attrs"]["title"] == FILTER_OFF, selector
    assert on["probes"][".ea-filter"][0]["value"] == "errors_"
    assert on["probes"][ONLY][0]["checked"] is True and on["probes"][ONLY][0]["disabled"] is False
    # Off again: the same rows as before it was turned on, the filters usable.
    off = only_page(node, tmp_path, steps + [{"check": ONLY}, {"uncheck": ONLY}], probe=probe)
    assert sorted(names(off, ROW_NAMES if table else ".ea-object-name")) == ["Slow requests", "errors_only"]
    assert summary_of(off) == summary_of(before)
    assert all(off["probes"][selector][0]["disabled"] is False for selector in ONLY_FILTERS)
    assert off["probes"][ONLY][0]["checked"] is False


def test_show_selected_only_counts_several_objects_and_apps_in_its_count_line(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, {"check": ONLY}]
    page = only_page(node, tmp_path, steps, probe=[ROW_NAMES])
    assert summary_of(page) == ONLY_COUNT % "3 objects in 2 apps"
    assert len(names(page)) == 3
    # A box of the built-in app the tick box hides is not drawn either (and is not called hidden).
    assert "hidden" not in summary_of(page)


def test_show_selected_only_keeps_a_box_to_the_ticked_objects_of_an_app_and_names_the_count(node, tmp_path):
    errors = box_tick(node, tmp_path, "errors_only")
    page = only_page(node, tmp_path, [errors, {"check": ONLY}], probe=[BOX_APPS, BOX_APP_META, ".ea-object-name"])
    assert [b["attrs"]["data-app"] for b in page["probes"][BOX_APPS]] == ["search"]
    assert [p["text"] for p in page["probes"][".ea-object-name"]] == ["errors_only"]
    assert "1 selected" in page["probes"][BOX_APP_META][0]["text"]


def test_show_selected_only_sums_staged_changes_it_does_not_list_and_the_toolbar_still_counts_them(node, tmp_path):
    model = toggle_model()
    errors = tick(node, tmp_path, "Errors per hour", model=model)
    slow = tick(node, tmp_path, "Slow requests", model=model)
    # Delete one object, untick it, tick another, then show only that one.
    for table in (False, True):
        steps = ([TO_TABLE] if table else []) + [errors, {"click": BAR_DELETE}, untick(errors), slow, {"check": ONLY}]
        page = run_page(node, tmp_path, "app_management", model=model, steps=steps,
                        probe=[".ea-hidden-staged-line", ".ea-hidden-staged", APPLY, ROW_NAMES, ".ea-object-name"])
        assert page["errors"] == [], failures(page)
        line = "1 staged deletion is not listed: only the selected objects are shown."
        assert [p["text"] for p in page["probes"][".ea-hidden-staged-line"]] == [line]
        assert page["probes"][".ea-hidden-staged"] == [], "one summed line, not one per box"
        assert "hidden by the filters" not in page["root_text"]
        assert page["probes"][APPLY][0]["text"] == "Apply changes to 1 object"
        assert names(page, ROW_NAMES if table else ".ea-object-name") == ["Slow requests"]


def test_a_ticked_object_with_a_staged_deletion_is_listed_not_counted_as_hidden(node, tmp_path):
    ticked = box_tick(node, tmp_path, "Slow requests")
    steps = [ticked, {"click": BAR_DELETE}, {"fill": ".ea-filter", "value": "errors"}]
    page = only_page(node, tmp_path, steps, probe=[BOX_NAMES, ".ea-hidden-staged"])
    assert "Slow requests" in names(page, BOX_NAMES)
    assert all("Slow requests" not in p["text"] for p in page["probes"][".ea-hidden-staged"])
    assert "staged deletion is hidden" not in page["root_text"]


def test_an_unticked_row_stays_listed_until_the_next_redraw(node, tmp_path):
    slow = box_tick(node, tmp_path, "Slow requests")
    errors = box_tick(node, tmp_path, "errors_only")
    steps = [slow, errors, {"fill": ".ea-filter", "value": "errors_"}, untick(slow)]
    page = only_page(node, tmp_path, steps, probe=[BOX_NAMES])
    assert sorted(names(page, BOX_NAMES)) == ["Slow requests", "errors_only"], "the row does not jump away"
    page = only_page(node, tmp_path, steps + [{"fill": ".ea-filter", "value": "errors_o"}], probe=[BOX_NAMES])
    assert names(page, BOX_NAMES) == ["errors_only"]


def test_the_select_all_boxes_act_on_every_row_drawn_ticked_only_ones_included(node, tmp_path):
    slow = box_tick(node, tmp_path, "Slow requests")
    steps = [TO_TABLE, slow, {"fill": ".ea-filter", "value": "errors_"}]
    page = only_page(node, tmp_path, steps, probe=[SHOWN_TICK])
    assert [s["attrs"]["aria-label"] for s in page["probes"][SHOWN_TICK]] == ["Select all 2 objects shown"]
    page = only_page(node, tmp_path, steps + [{"check": SHOWN_TICK}], probe=[TABLE_TICKED])
    assert len(page["probes"][TABLE_TICKED]) == 2 and "2 objects selected" in bar_text(page)


def switch_gone(page):
    assert page["probes"][ONLY] == [], "the switch is not drawn once nothing is selected"
    assert all(page["probes"][selector][0]["disabled"] is False for selector in ONLY_FILTERS), \
        "the filters are usable again"
    assert "Showing only the selected objects" not in summary_of(page)


@pytest.mark.parametrize("name,steps_after", [
    ("clear-selection", [{"click": 'button[data-fid="clear-selection"]'}]),
    ("untick-the-last", [{"uncheck": TABLE_TICKS}]),
    ("table-header", [{"uncheck": SHOWN_TICK}]),
    ("shift-range", [tick_step(0), tick_step(0, shift=True)]),
])
def test_show_selected_only_turns_itself_off_when_the_last_object_is_unticked_in_the_table(
        node, tmp_path, name, steps_after):
    first = [TO_TABLE, {"check": TABLE_TICKS}] if name in ("clear-selection", "untick-the-last") else \
        [TO_TABLE, {"check": SHOWN_TICK}]
    if name == "shift-range":
        first = [TO_TABLE, tick_step(0), tick_step(2, shift=True)]
        steps_after = [tick_step(2, shift=True)]
    page = only_page(node, tmp_path, first + [{"check": ONLY}] + steps_after, probe=ONLY_FILTERS + [ROW_NAMES])
    switch_gone(page)
    assert len(names(page)) == 3, "the filtered list is drawn again"


def test_show_selected_only_turns_itself_off_when_an_apps_select_all_clears_the_selection(node, tmp_path):
    page = only_page(node, tmp_path, [SELECT_SEARCH, {"check": ONLY}, {"uncheck": SELECT_SEARCH["check"]}],
                     probe=ONLY_FILTERS + [BOX_APPS])
    switch_gone(page)
    assert len(page["probes"][BOX_APPS]) == 2


def test_show_selected_only_turns_itself_off_when_a_single_box_is_unticked(node, tmp_path):
    slow = box_tick(node, tmp_path, "Slow requests")
    page = only_page(node, tmp_path, [slow, {"check": ONLY}, untick(slow)], probe=ONLY_FILTERS + [BOX_APPS])
    switch_gone(page)
    assert len(page["probes"][BOX_APPS]) == 2
    # The row is gone from the list it came back to: focus goes to "Filter objects by name" (the browser test
    # shows it staying on the box when the row is drawn again; the harness's click does not focus).
    page = only_page(node, tmp_path, [slow, {"fill": ".ea-filter", "value": "errors_"}, {"check": ONLY}, untick(slow)],
                     probe=ONLY_FILTERS + [BOX_NAMES])
    switch_gone(page)
    assert names(page, BOX_NAMES) == ["errors_only"]
    assert page["active"]["attrs"]["data-fid"] == "filter", page["active"]


def test_show_selected_only_turns_itself_off_after_an_apply_or_a_reload_that_removes_the_objects(node, tmp_path):
    slow_gone = apps_model()
    slow_gone["objects"] = [o for o in slow_gone["objects"] if o["name"] != "Slow requests"]
    slow = box_tick(node, tmp_path, "Slow requests")
    reload_ = {"click": 'button[data-fid="reload"]'}
    page = only_page(node, tmp_path, [slow, {"check": ONLY}, reload_], probe=ONLY_FILTERS, later_models=[slow_gone])
    switch_gone(page)
    answer = {"apps": [], "app_acls": [], "results": [], "applied": 1, "failed": 0}
    page = only_page(node, tmp_path, [slow, {"click": BAR_DELETE}, {"check": ONLY}, {"click": APPLY}],
                     probe=ONLY_FILTERS, later_models=[slow_gone], post_answer=answer)
    switch_gone(page)


def test_show_selected_only_with_over_a_thousand_selected_says_it_shows_the_first_thousand(node, tmp_path):
    steps = [TO_TABLE, {"check": SHOWN_TICK}, REVERSE, {"check": ONLY}]
    page = only_page(node, tmp_path, steps, model=big_model(1200), probe=[".ea-message", ROW_NAMES])
    # 1000 objects selected: the table draws all of them, so there is no cap message yet.
    assert len(names(page)) == 1000
    # Tick a second page of rows by sorting the other way and ticking again: 1202 selected, 1000 drawn.
    steps = [TO_TABLE, {"check": SHOWN_TICK}, REVERSE, {"fill": ".ea-filter", "value": ""}]
    more = [{"click": 'button[data-fid="view:boxes"]'}, {"check": '.ea-select-app[data-app="search"]'},
            {"check": '.ea-select-app[data-app="myapp"]'}, TO_TABLE, {"check": ONLY}]
    page = only_page(node, tmp_path, steps + more, model=big_model(1200), probe=[".ea-message", ROW_NAMES])
    messages = [m["text"] for m in page["probes"][".ea-message"]]
    assert any(m.startswith("Showing the first 1000 of 1202 selected objects; sort by another column, or the "
                            "other way, to see the rest.") for m in messages), messages
    assert not any("narrow them with the filters" in m for m in messages), messages
    assert "1202 objects selected (202 not shown in the table)" in bar_text(page), bar_text(page)



# The count line of the filtered list the switch gives back (the name filter "errors_" stays on).
BACK = "Nothing selected. Showing 1 app and 1 object (13 of 20 types)."


@pytest.mark.parametrize("name", ["untick", "clear-selection"])
def test_a_screen_reader_hears_the_filtered_list_come_back_when_the_switch_turns_itself_off(node, tmp_path, name):
    slow = box_tick(node, tmp_path, "Slow requests")
    end = untick(slow) if name == "untick" else {"click": 'button[data-fid="clear-selection"]'}
    page = only_page(node, tmp_path, [slow, {"fill": ".ea-filter", "value": "errors_"}, {"check": ONLY}, end],
                     probe=ONLY_FILTERS + [STATUS])
    switch_gone(page)
    assert status_text(page) == BACK, "not the switch's old count line"
    # The row or the button pressed is gone: focus is on the first filter, not on the page body.
    assert page["active"]["attrs"].get("data-fid") == "filter", page["active"]


def test_a_range_that_ends_the_switch_speaks_once_with_its_own_words(node, tmp_path):
    steps = [tick_step(0), tick_step(2, shift=True), {"check": ONLY}, tick_step(2, shift=True)]
    page = range_page(node, tmp_path, steps, extra=[ONLY])
    assert page["probes"][ONLY] == []
    assert status_text(page).startswith("3 objects unticked; nothing selected. Showing 2 apps and 8 objects"), \
        status_text(page)
    assert status_text(page).count("nothing selected") + status_text(page).count("Nothing selected") == 1


def test_an_apply_or_reload_that_ends_the_switch_says_so_after_its_own_message(node, tmp_path):
    slow_gone = apps_model()
    slow_gone["objects"] = [o for o in slow_gone["objects"] if o["name"] != "Slow requests"]
    slow = box_tick(node, tmp_path, "Slow requests")
    page = only_page(node, tmp_path, [slow, {"check": ONLY}, {"click": 'button[data-fid="reload"]'}],
                     probe=ONLY_FILTERS + [STATUS], later_models=[slow_gone])
    switch_gone(page)
    assert status_text(page).startswith("Nothing selected. Showing "), status_text(page)
    answer = {"apps": [], "app_acls": [], "results": [], "applied": 1, "failed": 0}
    page = only_page(node, tmp_path, [slow, {"click": BAR_DELETE}, {"check": ONLY}, {"click": APPLY}],
                     probe=ONLY_FILTERS + [STATUS], later_models=[slow_gone], post_answer=answer)
    switch_gone(page)
    text = status_text(page)
    assert "Nothing selected. Showing " in text and not text.startswith("Nothing selected."), \
        "the Apply's own message comes first: " + text



def test_the_summary_says_it_for_one_hidden_built_in_app_and_them_for_several(node, tmp_path):
    # The default model has one built-in app ("launcher"); a second one makes it plural.
    page = only_page(node, tmp_path, [])
    assert summary_of(page).endswith(' 1 built-in app is hidden; tick "Show Splunk\'s built-in apps" to see it.'), \
        summary_of(page)
    model = apps_model()
    extra = dict(next(a for a in model["apps"] if a["builtin"]), name="splunk_instrumentation", label="Instrumentation")
    model["apps"].append(extra)
    page = only_page(node, tmp_path, [], model=model)
    assert summary_of(page).endswith(' 2 built-in apps are hidden; tick "Show Splunk\'s built-in apps" to see them.'), \
        summary_of(page)


# ------------------------------- the reason in a line above the grid, for keyboard and touch (item 373)

REASON = ".ea-cell-reason"
REASON_NAME = ".ea-cell-reason-name"
REASON_WHY = ".ea-cell-reason-why"
REASON_PROBES = [REASON, REASON_NAME, REASON_WHY]
LAST_ROLE = "A user must keep at least one role."
ANALYST_LOCK = "analyst is staged for deletion, so no role can import it."


def locked_box(probed):
    """A box that cannot be changed but can still take focus."""
    return probed["attrs"].get("aria-disabled") == "true" and not probed["disabled"]


def reason_line(page):
    """What the line above the grid says, as (cell, reason), or None when it is empty."""
    lines = page["probes"][REASON]
    assert len(lines) == 1, "one line, kept in the page whether or not it says anything"
    names, whys = texts(page, REASON_NAME), texts(page, REASON_WHY)
    assert len(names) == len(whys) <= 1
    if not names:
        assert lines[0]["text"] == ""
        return None
    return names[0], whys[0]


def reason_page(node, tmp_path, steps=(), view="role_management", probe=(), **overrides):
    if view == "role_management":
        overrides.setdefault("model", inherit_model())
    page = run_page(node, tmp_path, view, steps=list(steps), probe=REASON_PROBES + list(probe), **overrides)
    assert page["errors"] == [], failures(page)
    return page


def lock_page(node, tmp_path, steps=(), probe=()):
    """Role management with analyst staged for deletion."""
    page = delete_page(node, tmp_path, steps=[open_delete("analyst"), STAGE_DELETE] + list(steps),
                       probe=REASON_PROBES + list(probe))
    assert page["errors"] == [], failures(page)
    return page


def tab_nth(name):
    return {"click": ".ea-tab", "nth": [t["id"] for t in delete_model()["tabs"]].index(name)}


def userbox(user, role):
    return '.ea-cell input[data-user="%s"][data-item="%s"]' % (user, role)


def inherited_users_model(roles=None, can_edit=True):
    """Every user holds only power, which imports user: one shaded box and one last role each."""
    entries = login_users()
    for entry in entries:
        entry["content"]["roles"] = [(roles or ["power"])[0]]
    holder = (roles or ["power"])[0]
    listed = [{"name": "user", "content": {}}, {"name": holder, "content": {"imported_roles": ["user"]}}]
    caps = ["edit_user"] if can_edit else []
    return entries[0]["name"], users_core.build_model(
        entries, listed, ["search"], {"username": "admin", "capabilities": caps, "roles": ["admin"]}, now=LOGIN_NOW)


WEBAPP = cellbox("power", "webapp")
WEBAPP_REASON = ("power / webapp:", "Matched by wildcard * on this role")


def test_focus_on_a_shaded_box_shows_its_reason_above_the_grid(node, tmp_path):
    page = reason_page(node, tmp_path, [TAB_INDEXES])
    assert reason_line(page) is None, "nothing has focus yet"
    page = reason_page(node, tmp_path, [TAB_INDEXES, {"focus": WEBAPP}])
    assert reason_line(page) == WEBAPP_REASON


@pytest.mark.parametrize("away", [
    {"focus": cellbox("power", "main")},          # a box with no reason
    {"focus": ".ea-table .ea-select-column"},     # a header control
    {"focus": ".ea-role-filter"},                 # out of the grid
    {"blur": True},                               # to nothing at all
], ids=["plain-box", "header-box", "filter", "blur"])
def test_the_line_empties_when_focus_leaves_the_shaded_box(node, tmp_path, away):
    assert reason_line(reason_page(node, tmp_path, [TAB_INDEXES, {"focus": WEBAPP}, away])) is None


def test_the_line_follows_the_focused_boxs_own_tick(node, tmp_path):
    main = cellbox("power", "main")   # listed by power and also got through user
    steps = [TAB_INDEXES, {"focus": main}, {"uncheck": main}]
    page = reason_page(node, tmp_path, steps)
    assert reason_line(page) == ("power / main:", "Inherited from imported role user")
    assert reason_line(reason_page(node, tmp_path, steps + [{"check": main}])) is None


def test_the_line_stays_with_a_focused_box_when_something_else_is_clicked(node, tmp_path):
    # No focusout came: the box is still the one in use.
    page = reason_page(node, tmp_path, [TAB_INDEXES, {"focus": WEBAPP}, {"click": ".ea-legend"}])
    assert reason_line(page) == WEBAPP_REASON


def test_clicking_a_cell_shows_its_reason_without_focus(node, tmp_path):
    steps = [TAB_INDEXES, {"click": "td.ea-effective"}]
    page = reason_page(node, tmp_path, steps, probe=["td.ea-effective", "td.ea-effective input"])
    cell, box = page["probes"]["td.ea-effective"][0], page["probes"]["td.ea-effective input"][0]
    assert reason_line(page) == (box["attrs"]["aria-label"] + ":", cell["attrs"]["title"])
    assert reason_line(reason_page(node, tmp_path, steps + [{"click": ".ea-legend"}])) is None
    assert reason_line(reason_page(node, tmp_path, steps + [{"click": cellbox("power", "main")}])) is None


def test_user_management_shows_the_reason_of_the_focused_box(node, tmp_path):
    name, model = inherited_users_model()
    page = reason_page(node, tmp_path, [{"focus": userbox(name, "user")}], view="user_management", model=model)
    assert reason_line(page) == (name + " / user:", "Inherited from role power")
    page = reason_page(node, tmp_path, [{"focus": userbox(name, "user")}, {"focus": ".ea-filter"}],
                       view="user_management", model=model)
    assert reason_line(page) is None


def test_the_line_says_so_when_the_focused_box_becomes_the_users_last_role(node, tmp_path):
    steps = [{"focus": userbox("bob", "power")}]
    page = reason_page(node, tmp_path, steps, view="user_management")
    assert reason_line(page) is None, "premise: bob holds two roles"
    steps.append({"uncheck": userbox("bob", "user")})
    page = reason_page(node, tmp_path, steps, view="user_management", probe=[userbox("bob", "power")])
    assert reason_line(page) == ("bob / power:", LAST_ROLE)
    assert locked_box(page["probes"][userbox("bob", "power")][0])
    steps.append({"check": userbox("bob", "user")})
    page = reason_page(node, tmp_path, steps, view="user_management", probe=[userbox("bob", "power")])
    assert reason_line(page) is None
    assert "aria-disabled" not in page["probes"][userbox("bob", "power")][0]["attrs"]


def test_a_last_role_that_is_also_inherited_says_it_is_the_last(node, tmp_path):
    # power and user import each other, and the user holds both: a held role has no inherited reason,
    # saved or left as the only one, and the one unticked is now what the other gives.
    name, model = chain_users_model(holds=("power", "user"), roles=[("power", ["user"]), ("user", ["power"])])
    steps = [{"focus": userbox(name, "user")}]
    page = reason_page(node, tmp_path, steps, view="user_management", model=model)
    assert reason_line(page) is None, "premise: a ticked box is never called inherited"
    steps.append({"uncheck": userbox(name, "power")})
    page = reason_page(node, tmp_path, steps, view="user_management", model=model)
    assert reason_line(page) == (name + " / user:", LAST_ROLE)
    assert user_shading(users_shading_page(node, tmp_path, model, steps), name) == {
        "power": "Inherited from role user"}


# ---------------------------------------- User management's shading follows unsaved role ticks (item 479)

# lead imports analyst, which imports power, which imports user. other imports nothing.
CHAIN = [("lead", ["analyst"]), ("analyst", ["power"]), ("power", ["user"]), ("user", []), ("other", [])]
AS_LEAD = {"analyst": "Inherited from role lead",
           "power": "Inherited from imported role analyst (through lead)",
           "user": "Inherited from imported role power (through lead)"}


def chain_users_model(holds=("lead",), roles=CHAIN):
    """(the first user's name, a model): every user holds ``holds``; ``roles`` is [(name, its imports)]."""
    entries = login_users()
    for entry in entries:
        entry["content"]["roles"] = list(holds)
    listed = [{"name": name, "content": {"imported_roles": list(imports)}} for name, imports in roles]
    return entries[0]["name"], users_core.build_model(
        entries, listed, ["search"], {"username": "admin", "capabilities": ["edit_user"], "roles": ["admin"]},
        now=LOGIN_NOW)


def users_shading_page(node, tmp_path, model, steps=(), also=(), **overrides):
    page = run_page(node, tmp_path, "user_management", model=model, steps=list(steps),
                    probe=DESCRIBED_PROBES + list(also), **overrides)
    assert page["errors"] == [], failures(page)
    described(page, "data-user")   # hover text and accessible description agree on every cell
    return page


def user_shading(page, who):
    """{role: hover reason} of the shaded cells in one user's row."""
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    assert len(cells) == len(boxes) > 0
    return dict((b["attrs"]["data-item"], c["attrs"].get("title")) for c, b in zip(cells, boxes)
                if b["attrs"]["data-user"] == who and "ea-effective" in c["attrs"]["class"].split())


def every_shading(page, model):
    return dict((user["name"], user_shading(page, user["name"])) for user in model["users"])


def column_box(model, role, step="check"):
    return {step: ".ea-select-column", "nth": [r["name"] for r in model["roles"]].index(role)}


def test_unticking_the_role_that_gave_the_others_names_the_one_that_will(node, tmp_path):
    name, model = chain_users_model()
    loaded = users_shading_page(node, tmp_path, model)
    assert user_shading(loaded, name) == AS_LEAD, "premise"
    page = users_shading_page(node, tmp_path, model,
                              [{"check": userbox(name, "power")}, {"uncheck": userbox(name, "lead")}])
    assert user_shading(page, name) == {"user": "Inherited from role power"}


def test_ticking_a_role_shades_what_it_brings_in_that_users_row_only(node, tmp_path):
    name, model = chain_users_model(holds=("other",))
    page = users_shading_page(node, tmp_path, model, [{"check": userbox(name, "lead")}])
    shaded = every_shading(page, model)
    assert shaded.pop(name) == AS_LEAD
    assert shaded == dict((other, {}) for other in shaded)


def test_a_ticked_box_is_never_shaded_saved_or_staged(node, tmp_path):
    name, model = chain_users_model(holds=("lead", "power"))
    page = users_shading_page(node, tmp_path, model, [{"check": userbox(name, "analyst")}])
    assert user_shading(page, name) == {"user": "Inherited from role power"}


def test_unticking_a_role_another_held_role_brings_leaves_it_shaded_and_outlined(node, tmp_path):
    name, model = chain_users_model(holds=("lead", "power"))
    assert "power" not in user_shading(users_shading_page(node, tmp_path, model), name), "premise: held"
    page = users_shading_page(node, tmp_path, model, [{"uncheck": userbox(name, "power")}])
    assert user_shading(page, name)["power"] == "Inherited from imported role analyst (through lead)"
    assert [(b["attrs"]["data-user"], b["attrs"]["data-item"]) for c, b in
            zip(page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS])
            if "ea-changed" in c["attrs"]["class"].split()] == [(name, "power")]


# ---------------------------------------- what drawing a cell of the user grid costs (item 485)

def sized_users_model(users, roles, shaded):
    """This many users and roles; each user holds the first role only, and when shaded it imports every other
    one, so all cells but the first column's are shaded and carry a reason."""
    names = ["sized_role_%02d" % i for i in range(roles)]
    name, model = chain_users_model(holds=names[:1],
                                    roles=[(n, names[1:] if shaded and not i else []) for i, n in enumerate(names)])
    template = [user for user in model["users"] if user["name"] == name][0]
    assert template["editable"], "premise: the first column's boxes are locked, not disabled"
    model["users"] = [dict(template, name="sized_user_%02d" % i) for i in range(users)]
    return model


@pytest.mark.parametrize("shaded", [True, False])
def test_drawing_a_user_grid_makes_no_jquery_object_for_a_cell(node, tmp_path, shaded):
    """As for Role management's grid: rows and columns may use jQuery (their number is small), so what is
    counted is the part that grows with rows times columns."""
    made = {}
    for users, roles in ((4, 5), (4, 15), (12, 5), (12, 15)):
        model = sized_users_model(users, roles, shaded)
        page = users_shading_page(node, tmp_path, model)
        assert len(page["probes"][GRID_INPUTS]) == users * roles
        assert sum(len(found) for found in every_shading(page, model).values()) == (
            users * (roles - 1) if shaded else 0), "premise: every column but the first, or none"
        made[users, roles] = page["jquery_objects"]
    per_cell = made[12, 15] - made[12, 5] - made[4, 15] + made[4, 5]
    assert per_cell == 0, "%.1f jQuery objects for each cell" % (per_cell / 80.0)


def test_a_redrawn_user_grid_shows_each_boxs_tick_outline_and_disabled_state(node, tmp_path):
    """The Settings tab and back, so every cell is drawn anew and not only changed in place."""
    name, model = chain_users_model(holds=("lead", "power"))
    fixed = set(user["name"] for user in model["users"] if not user["editable"])
    assert fixed and name not in fixed, "premise: a read-only user beside one who can be changed"
    page = users_shading_page(node, tmp_path, model, [
        {"uncheck": userbox(name, "power")}, {"check": userbox(name, "other")},
        {"click": ".ea-tab", "nth": 1}, {"click": ".ea-tab", "nth": 0}])
    cells, boxes = page["probes"][GRID_CELLS], page["probes"][GRID_INPUTS]
    drawn = [(b["attrs"]["data-user"], b["attrs"]["data-item"]) for b in boxes]
    assert drawn == [(user["name"], role["name"]) for user in model["users"] for role in model["roles"]]
    assert [b["attrs"]["aria-label"] for b in boxes] == ["%s / %s" % pair for pair in drawn]
    saved = set((user["name"], role) for user in model["users"] for role in ("lead", "power"))
    assert set(key for key, box in zip(drawn, boxes) if box["checked"]) == (
        saved - {(name, "power")}) | {(name, "other")}
    assert set(key for key, cell in zip(drawn, cells) if "ea-changed" in cell["attrs"]["class"].split()) == {
        (name, "power"), (name, "other")}
    assert set(key for key, box in zip(drawn, boxes) if box["disabled"]) == set(
        key for key in drawn if key[0] in fixed)


# x1 and x2 import user too; "10", __proto__ and constructor import each other round; names that sort one
# way by code point and another by UTF-16 unit both import shared.
PARITY_ROLES = CHAIN + [("x1", ["user"]), ("x2", ["user"]), ("10", ["__proto__"]), ("__proto__", ["constructor"]),
                        ("constructor", ["10"]), ("\uffee", ["shared"]), ("\U0001f600", ["shared"]),
                        ("shared", []), ("twice", ["power", "power"])]


@pytest.mark.parametrize("holds, ticks, unticks, exact", [
    (["lead"], ["power"], [], {"user": "Inherited from role power"}),
    (["lead", "power"], [], ["lead"], {}),
    (["lead", "other"], ["x1"], ["lead"], {}),
    (["lead"], ["x1"], [], {"user": "Inherited from role x1 and 1 other"}),
    (["lead"], ["x1", "x2"], [], {"user": "Inherited from role x1 and 2 others"}),
    (["user"], ["10"], [], {"__proto__": "Inherited from role 10",
                            "constructor": "Inherited from imported role __proto__ (through 10)"}),
    (["user"], ["\U0001f600", "\uffee"], [], {"shared": "Inherited from role \uffee and 1 other"}),
    (["user"], ["twice"], [], {"power": "Inherited from role twice"}),
    # ghost is not in the role list the page is given: it adds nothing and is neither named nor counted.
    (["ghost", "lead"], ["x1"], [], {"user": "Inherited from role x1 and 1 other"}),
    (["ghost", "other"], ["lead"], [], {"analyst": "Inherited from role lead"}),
], ids=["tick", "untick", "both", "second-importer", "third-importer", "cycle", "code-point-order",
        "listed-twice", "unlisted-held", "unlisted-beside-a-tick"])
def test_the_shading_of_unsaved_ticks_is_what_the_server_gives_after_save(node, tmp_path, holds, ticks, unticks,
                                                                          exact):
    name, before = chain_users_model(holds=holds, roles=PARITY_ROLES)
    after = chain_users_model(holds=[r for r in holds if r not in unticks] + ticks, roles=PARITY_ROLES)[1]
    drawn = set(role["name"] for role in before["roles"])
    loaded, want = [dict((role, why) for row in model["users"] if row["name"] == name
                         for role, why in row["inherited"].items() if role in drawn) for model in (before, after)]
    assert loaded != want, "premise: the ticks change the shading"
    steps = ([{"check": userbox(name, role)} for role in ticks] +
             [{"uncheck": userbox(name, role)} for role in unticks])
    shaded = user_shading(users_shading_page(node, tmp_path, before, steps), name)
    assert shaded == want
    assert dict((role, shaded.get(role)) for role in exact) == exact


def test_a_column_box_updates_the_shading_of_every_row_it_changes(node, tmp_path):
    _name, model = chain_users_model(holds=("other",))
    editable = [user["name"] for user in model["users"] if user["editable"]]
    read_only = [user["name"] for user in model["users"] if not user["editable"]]
    assert editable and read_only, "premise"
    page = users_shading_page(node, tmp_path, model, [column_box(model, "lead")])
    assert every_shading(page, model) == dict([(who, AS_LEAD) for who in editable] +
                                              [(who, {}) for who in read_only])
    name, model = chain_users_model(holds=("lead", "other"))
    page = users_shading_page(node, tmp_path, model, [column_box(model, "lead", "uncheck")])
    assert every_shading(page, model) == dict([(who, {}) for who in editable] +
                                              [(who, AS_LEAD) for who in read_only])


def test_a_row_box_updates_the_shading_of_its_row(node, tmp_path):
    name, model = chain_users_model()
    row = 'tr[data-row="%s"] .ea-select-row' % name
    page = users_shading_page(node, tmp_path, model, [{"check": row}])
    assert user_shading(page, name) == {}, "every box is ticked"
    # Unticking the row keeps the role held when the page loaded, and what it brings.
    page = users_shading_page(node, tmp_path, model, [{"check": row}, {"uncheck": row}])
    assert user_shading(page, name) == AS_LEAD


UNDONE = {
    "undo": [{"check": "lead"}, {"uncheck": "power"}],
    "review-x": [{"click": ".ea-save"},
                 {"click": '.ea-review-line[data-item="lead"] .ea-review-discard'},
                 {"click": '.ea-review-line[data-item="power"] .ea-review-discard'}],
    "discard": [{"click": ".ea-discard"}],
}


@pytest.mark.parametrize("way", sorted(UNDONE))
def test_a_tick_that_ends_brings_the_saved_shading_back(node, tmp_path, way):
    name, model = chain_users_model()
    stage = [{"check": userbox(name, "power")}, {"uncheck": userbox(name, "lead")}]
    staged = user_shading(users_shading_page(node, tmp_path, model, stage), name)
    assert staged == {"user": "Inherited from role power"}, "premise: the shading changed"
    back = [dict((step, userbox(name, value) if value in ("lead", "power") else value)
                 for step, value in action.items()) for action in UNDONE[way]]
    page = users_shading_page(node, tmp_path, model, stage + back, also=[".ea-save"])
    assert save_label(page) == ["Save changes"], "the premise: nothing is staged any more"
    assert user_shading(page, name) == AS_LEAD


def test_a_refused_save_keeps_the_staged_shading_and_a_made_one_shows_the_servers(node, tmp_path):
    name, model = chain_users_model()
    steps = [{"check": userbox(name, "power")}, {"uncheck": userbox(name, "lead")}] + SAVE
    refused = user_answer((name, "error", "Role=power is not grantable"))
    page = users_shading_page(node, tmp_path, model, steps, post_answer=refused)
    assert user_shading(page, name) == {"user": "Inherited from role power"}
    # Splunk now holds another set for this user than the one asked for (a change made elsewhere).
    later = chain_users_model(holds=("analyst",))[1]
    page = users_shading_page(node, tmp_path, model, steps, post_answer=user_answer((name, "updated", "")),
                              later_models=[later])
    assert user_shading(page, name) == {"power": "Inherited from role analyst",
                                        "user": "Inherited from imported role power (through analyst)"}


def test_a_user_with_nothing_staged_is_shown_the_servers_own_answer(node, tmp_path):
    # Only a user with a staged tick is worked out on the page: the others keep what the endpoint said.
    name, model = chain_users_model()
    [row for row in model["users"] if row["name"] == name][0]["inherited"] = {"user": "as the server said it"}
    other = model["users"][1]["name"]
    page = users_shading_page(node, tmp_path, model, [{"check": userbox(other, "power")}])
    assert user_shading(page, name) == {"user": "as the server said it"}


def test_a_staged_change_on_a_role_the_filter_hides_still_shades_the_roles_shown(node, tmp_path):
    name, model = chain_users_model(holds=("other",))
    only_user = {"fill": ".ea-role-filter", "value": "user"}
    page = users_shading_page(node, tmp_path, model, [{"check": userbox(name, "lead")}, only_user])
    assert [b["attrs"]["data-item"] for b in page["probes"][GRID_INPUTS]] == ["user"] * len(model["users"]), "premise"
    assert user_shading(page, name) == {"user": AS_LEAD["user"]}
    name, model = chain_users_model(holds=("lead", "other"))
    page = users_shading_page(node, tmp_path, model, [{"uncheck": userbox(name, "lead")}, only_user])
    assert user_shading(page, name) == {}


def test_the_reason_above_the_grid_follows_the_ticks_for_the_box_with_focus(node, tmp_path):
    name, model = chain_users_model(holds=("lead", "other"))
    line = name + " / user:"
    steps = [{"focus": userbox(name, "user")}]
    after = [(None, AS_LEAD["user"]),
             ({"check": userbox(name, "power")}, "Inherited from role power"),
             ({"uncheck": userbox(name, "power")}, AS_LEAD["user"]),
             ({"uncheck": userbox(name, "lead")}, None)]
    for step, reason in after:
        steps += [step] if step else []
        page = reason_page(node, tmp_path, steps, view="user_management", model=model)
        assert reason_line(page) == ((line, reason) if reason else None), steps
        shaded = users_shading_page(node, tmp_path, model, steps)
        assert user_shading(shaded, name).get("user") == reason, steps


EXPORT = {"click": ".ea-export"}
SHADED_OTHERWISE = ("%d cell(s) were shaded differently on the page because of unsaved changes: "
                    "the file's I cells are what Splunk has saved.")


@pytest.mark.parametrize("holds, steps, cells, count", [
    (("lead",), [], ["X", "I", "I", "I"], 0),
    (("lead",), [("check", "power"), ("uncheck", "lead")], ["X", "I", "I", "I"], 1),
    (("lead",), [("check", "power")], ["X", "I", "I", "I"], 0),
    (("lead", "other"), [("uncheck", "lead")], ["X", "I", "I", "I"], 3),
    (("other",), [("check", "lead")], ["", "", "", ""], 3),
    (("lead",), [("check", "power"), ("uncheck", "lead"), ("uncheck", "#ea-export-inherit")],
     ["X", "", "", ""], 0),
    (("other",), [("check", "lead"), ("click", ".ea-discard")], ["", "", "", ""], 0),
    (("other",), [("check", "lead"), ("fill", "user")], [None, None, None, ""], 1),
], ids=["nothing-staged", "one-fewer", "same-shading", "three-fewer", "three-more", "inheritance-off",
        "discarded", "only-the-columns-shown"])
def test_the_export_says_how_many_cells_the_page_shades_otherwise(node, tmp_path, holds, steps, cells, count):
    name, model = chain_users_model(holds=holds)
    roles = ["lead", "analyst", "power", "user"]

    def made(action, value):
        if action == "fill":
            return {"fill": ".ea-role-filter", "value": value}
        return {action: userbox(name, value) if value in roles else value}

    page = run_page(node, tmp_path, "user_management", model=model,
                    steps=[made(*step) for step in steps] + [EXPORT])
    assert page["errors"] == [], failures(page)
    rows = dict((row[0], row) for row in csv_rows(page["downloads"][0]))
    columns = rows["user"][1:]   # after the name column, which is headed "user" too
    assert [rows[name][1 + columns.index(role)] if role in columns else None for role in roles] == cells, "the saved state"
    if count:
        assert SHADED_OTHERWISE % count in page["root_text"], page["root_text"]
    else:
        assert "shaded differently" not in page["root_text"]


def test_the_users_help_says_the_shading_follows_unsaved_changes(node, tmp_path):
    page = run_page(node, tmp_path, "user_management", probe=[".ea-help p"])
    assert page["errors"] == [], failures(page)
    assert ("Shading follows unsaved changes: it shows what the user will have after Save."
            in " ".join(texts(page, ".ea-help p")))


def test_a_users_last_role_takes_focus_and_a_tick_changes_nothing(node, tmp_path):
    only = userbox("alice", "user")
    page = reason_page(node, tmp_path, [{"tick": only}], view="user_management", probe=[only, ".ea-save"])
    box = page["probes"][only][0]
    assert locked_box(box) and box["checked"]
    assert reason_line(page) == ("alice / user:", LAST_ROLE)
    assert [b["text"] for b in page["probes"][".ea-save"]] == ["Save changes"], "nothing staged"
    # On the cell, as on Role management, and in the box's description; no longer on the box itself.
    assert "title" not in box["attrs"] and box["attrs"]["aria-describedby"]


def test_a_box_locked_by_a_staged_deletion_takes_focus_and_a_tick_changes_nothing(node, tmp_path):
    box = cellbox("lead", "analyst")
    steps = [tab_nth("inheritance"), {"focus": box}]
    before = lock_page(node, tmp_path, steps, probe=[box, ".ea-save"])
    assert reason_line(before) == ("lead / analyst:", ANALYST_LOCK)
    after = lock_page(node, tmp_path, steps + [{"tick": box}], probe=[box, ".ea-save"])
    assert locked_box(after["probes"][box][0])
    assert after["probes"][box][0]["checked"] == before["probes"][box][0]["checked"]
    assert after["probes"][".ea-save"] == before["probes"][".ea-save"]
    assert reason_line(after) == ("lead / analyst:", ANALYST_LOCK)


def test_a_locked_box_stays_locked_when_its_row_is_shaded_again(node, tmp_path):
    box = cellbox("lead", "analyst")
    page = lock_page(node, tmp_path, [tab_nth("inheritance"), {"check": cellbox("lead", "power")}], probe=[box])
    assert locked_box(page["probes"][box][0])


def test_undoing_the_deletion_unlocks_the_boxes(node, tmp_path):
    box = cellbox("lead", "analyst")
    page = lock_page(node, tmp_path, [{"click": ".ea-discard-delete"}, tab_nth("inheritance")], probe=[box])
    assert "aria-disabled" not in page["probes"][box][0]["attrs"]


def test_a_header_box_leaves_a_locked_box_alone(node, tmp_path):
    steps = [tab_nth("inheritance")]
    locked, free = cellbox("solo", "analyst"), cellbox("solo", "lead")
    before = lock_page(node, tmp_path, steps, probe=[locked, free])
    after = lock_page(node, tmp_path, steps + [{"check": 'tr[data-row="solo"] .ea-select-row'}],
                      probe=[locked, free])
    assert after["probes"][free][0]["checked"] and not before["probes"][free][0]["checked"], "premise"
    assert after["probes"][locked][0]["checked"] == before["probes"][locked][0]["checked"]


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_on_a_read_only_page_a_click_shows_the_reason(node, tmp_path, view):
    if view == "role_management":
        model = inherit_model()
        model["can_edit"] = False
        first = [TAB_INDEXES]
    else:
        model = inherited_users_model(can_edit=False)[1]
        assert not model["can_edit"], "premise"
        first = []
    probes = ["td.ea-effective", "td.ea-effective input", ".ea-cell input"]
    page = reason_page(node, tmp_path, first + [{"click": "td.ea-effective"}], view=view, model=model, probe=probes)
    cell, box = page["probes"]["td.ea-effective"][0], page["probes"]["td.ea-effective input"][0]
    assert reason_line(page) == (box["attrs"]["aria-label"] + ":", cell["attrs"]["title"])
    # Still disabled, and so out of the arrow keys.
    assert all(b["disabled"] and "aria-disabled" not in b["attrs"] for b in page["probes"][".ea-cell input"])
    page = reason_page(node, tmp_path, first + [{"click": "td.ea-effective"}, {"click": ".ea-legend"}],
                       view=view, model=model)
    assert reason_line(page) is None


def test_the_row_of_a_user_who_cannot_be_changed_shows_its_reason_on_a_click(node, tmp_path):
    """The page can be edited, one user cannot: that row is as on a read-only page, its last role included."""
    _name, model = inherited_users_model()
    fixed = [user["name"] for user in model["users"] if not user["editable"]]
    assert model["can_edit"] and len(fixed) == 1, "premise"
    shaded, only = userbox(fixed[0], "user"), userbox(fixed[0], "power")
    page = reason_page(node, tmp_path, [{"click": shaded}], view="user_management", model=model,
                       probe=[shaded, only])
    assert reason_line(page) == (fixed[0] + " / user:", "Inherited from role power")
    for selector in (shaded, only):
        box = page["probes"][selector][0]
        assert box["disabled"] and "aria-disabled" not in box["attrs"], selector
    assert page["probes"][only][0]["checked"], "premise: a last role"
    page = reason_page(node, tmp_path, [{"click": shaded}, {"click": only}], view="user_management", model=model)
    assert reason_line(page) is None, "nothing to say: the row's tag says why it is read-only"


def test_a_role_named_like_an_object_property_shades_nobody(node, tmp_path):
    """The reasons are looked up by role name, and every plain object has a "constructor"."""
    name, model = inherited_users_model()
    model["roles"].append(dict(model["roles"][0], name="constructor", imported_roles=[]))
    box = userbox(name, "constructor")
    page = reason_page(node, tmp_path, [{"focus": box}, {"click": ".ea-export"}], view="user_management",
                       model=model, probe=["td.ea-effective input"])
    assert {b["attrs"]["data-item"] for b in page["probes"]["td.ea-effective input"]} == {"user"}
    header, first = csv_rows(page["downloads"][0])[:2]
    assert dict(zip(header, first))["constructor"] == "" and dict(zip(header, first))["user"] == "I"
    page = reason_page(node, tmp_path, [{"click": box}], view="user_management", model=model)
    assert reason_line(page) is None


# No index called __proto__: a name that starts with "_" is an internal index, hidden here.
@pytest.mark.parametrize("tab,name", [
    (TAB_INDEXES, "constructor"), (TAB_CAPS, "constructor"), (TAB_CAPS, "__proto__"),
    (TAB_ROLES, "constructor"), (TAB_ROLES, "__proto__"),
], ids=["index", "capability", "capability-proto", "role", "role-proto"])
def test_the_roles_csv_marks_only_real_inheritance_of_an_item_named_like_an_object_property(
        node, tmp_path, tab, name):
    """The server's reasons are looked up by column name, and every plain object has a "constructor"."""
    class Hostile(InheritGateway):
        # keeper lists an index, a capability and an import of that name; child gets the first two from
        # keeper, and the import through it.
        SPEC = [entry for entry in InheritGateway.SPEC if entry[0] != "site"] + [
            (name, [], [], [], []),
            ("keeper", [name], [name], [name], []),
            ("child", ["keeper"], [], [], []),
        ]

    model = _ok(core.handle_request("GET", None, Hostile()))
    page = inherit_page(node, tmp_path, [tab, {"click": ".ea-export"}], model=model)
    rows = csv_rows(page["downloads"][0])
    at = rows[0].index(name)
    marks = dict((row[0], row[at]) for row in rows[1:] if row[at])
    shaded = set(role for role, item in shading(page) if item == name)
    expected = {"keeper": "X", "child": "I"}
    if tab is TAB_INDEXES:   # these two list the wildcard *
        expected.update({"admin": "I", "power": "I"})
    assert marks == expected
    assert shaded == set(role for role in marks if marks[role] == "I"), "the file says what the grid shades"


@pytest.mark.parametrize("button", ["Reload", "Discard changes", "Undo the deletion"])
def test_the_line_drops_a_lock_that_is_gone(node, tmp_path, button):
    box = cellbox("lead", "analyst")
    steps = [tab_nth("inheritance"), {"focus": box}]
    page = lock_page(node, tmp_path, steps, probe=[".ea-actions button"])
    assert reason_line(page) == ("lead / analyst:", ANALYST_LOCK), "premise"
    if button == "Undo the deletion":
        away = {"click": ".ea-discard-delete"}
    else:
        away = {"click": ".ea-actions button", "nth": texts(page, ".ea-actions button").index(button)}
    # A reload keeps the staged deletion, so the lock is still true there: only the line is new.
    page = lock_page(node, tmp_path, steps + [away], probe=[box])
    assert reason_line(page) is None
    assert locked_box(page["probes"][box][0]) == (button == "Reload")


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_a_redraw_leaves_no_reason_of_a_cell_that_is_gone(node, tmp_path, view):
    # A reason shown by a click has no focus to lose, so only the redraw itself can take it away.
    if view == "role_management":
        model, first, field, kept = inherit_model(), [TAB_INDEXES], ".ea-role-filter", "admin"
    else:
        name, model = inherited_users_model()
        first, field, kept = [], ".ea-filter", name
    steps = first + [{"click": "td.ea-effective"}]
    assert reason_line(reason_page(node, tmp_path, steps, view=view, model=model))
    # No row left, then the same row drawn anew: either way the clicked cell is gone.
    for text in ("zzz_nothing_matches", kept):
        page = reason_page(node, tmp_path, steps + [{"fill": field, "value": text}], view=view, model=model)
        assert reason_line(page) is None, text


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_another_tab_starts_with_no_reason_and_a_settings_tab_has_no_line(node, tmp_path, view):
    if view == "role_management":
        model, first, box = inherit_model(), [TAB_INDEXES], WEBAPP
        matrix = TAB_CAPS
    else:
        name, model = inherited_users_model()
        first, box = [], userbox(name, "user")
        matrix = {"click": ".ea-tab", "nth": 0}
    steps = first + [{"focus": box}, {"click": ".ea-tab", "nth": SETTINGS_TAB[view]}]
    page = reason_page(node, tmp_path, steps, view=view, model=model, probe=[".ea-table.ea-settings"])
    assert page["probes"][".ea-table.ea-settings"], "premise: a settings table is drawn"
    assert page["probes"][REASON] == []
    assert reason_line(reason_page(node, tmp_path, steps + [matrix], view=view, model=model)) is None


def test_a_role_name_holding_markup_is_shown_as_text(node, tmp_path):
    markup = "<b>boss</b>"
    name, model = inherited_users_model(roles=[markup])
    page = reason_page(node, tmp_path, [{"focus": userbox(name, "user")}], view="user_management",
                       model=model, probe=[".ea-cell-reason b"])
    assert reason_line(page) == (name + " / user:", "Inherited from role %s" % markup)
    assert page["probes"][".ea-cell-reason b"] == []


@pytest.mark.parametrize("view", MATRIX_VIEWS)
def test_the_help_says_where_the_reason_shows(node, tmp_path, view):
    page = run_page(node, tmp_path, view, probe=[".ea-help p"])
    assert page["errors"] == [], failures(page)
    said = " ".join(texts(page, ".ea-help p"))
    assert "the line above the grid" in said
    assert "hover for the reason)" not in said


@pytest.mark.parametrize("view, lead", [
    ("role_management", "Nothing was saved. "), ("user_management", "Nothing was saved. "),
    ("index_management", "Nothing was saved. "), ("app_management", "Nothing was applied. "),
])
def test_a_save_refused_with_400_shows_the_servers_sentence(node, tmp_path, view, lead):
    """Item 383: the refusal of text that is not valid comes from the server, and each page shows it."""
    text = "Change 1: srchFilter for role power contains a character that is not valid text."
    steps = {
        "role_management": lambda: NEW_ROLE_STEPS + SAVE,
        "user_management": lambda: [SETTINGS, ALICE_LONDON] + SAVE,
        "index_management": lambda: [type_value(WEB_HOT, "5")] + SAVE,
        "app_management": lambda: [tick(node, tmp_path, "Errors per hour"), {"click": DISABLE}, {"click": APPLY}],
    }[view]()
    extra = {"model": toggle_model()} if view == "app_management" else {}
    if view == "user_management":
        extra["model"] = settings_model()
    page = run_page(node, tmp_path, view, steps=steps, post_status=400, post_answer=core.error_payload(text), **extra)
    assert page["errors"] == [], failures(page)
    assert len(posted(page)) == 1, "the premise: the save was sent"
    assert lead + text in page["root_text"]


# ------------------------------------------- copy a saved value from the focused cell (item 409)

class SavedRolesGateway(CopyRolesGateway):
    """CopyRolesGateway with a test's own saved content: {role: {attribute: value}}."""

    saved = {}

    def list_roles(self):
        roles = super(SavedRolesGateway, self).list_roles()
        for role in roles:
            role["content"] = dict(role["content"], **self.saved.get(role["name"], {}))
        return roles


def with_saved(gateway, saved):
    """``gateway`` holding these saved values too, on top of its own."""
    merged = {name: dict(values) for name, values in gateway.saved.items()}
    for name, values in saved.items():
        merged.setdefault(name, {}).update(values)
    return type("Saved" + gateway.__name__, (gateway,), {"saved": merged})


def roles_on(tab):
    def run(node, tmp_path, steps, gateway, **extra):
        return copy_roles_page(node, tmp_path, steps, gateway=gateway, tab=tab, **extra)
    return run


def users_run(node, tmp_path, steps, gateway, **extra):
    return settings_page(node, tmp_path, steps, gateway=gateway, **extra)


def indexes_run(node, tmp_path, steps, gateway, **extra):
    return copy_page(node, tmp_path, steps, gateway=gateway, **extra)


# source: a cell with a saved value; second: another one; empty: a row that can receive it.
SavedCase = collections.namedtuple(
    "SavedCase", "run gateway source button second second_button tick other filter typed reload tabs label sent")
FEDERATED = "srchFederatedProvidersAllowed"
FEDERATED_DEFAULT = "srchFederatedProvidersDefault"
ROLE_RELOAD = {"click": ".ea-actions .btn", "nth": 1}
PAGE_RELOAD = {"click": ".ea-reload"}
SAVED_CASES = {
    "providers": SavedCase(
        roles_on(ON_PROVIDERS),
        with_saved(SavedRolesGateway, {"holder": {FEDERATED_DEFAULT: ["c"]}}),
        role_field("holder", FEDERATED), role_copy("holder", FEDERATED),
        role_field("holder", FEDERATED_DEFAULT), role_copy("holder", FEDERATED_DEFAULT),
        tick_role("user"), 'input.ea-select-role[data-role="admin"]', ".ea-role-filter",
        "zz", ROLE_RELOAD, [{"click": ".ea-tab", "nth": 4}],
        "Copy to 1 selected: Included federated providers b, a to 1 selected role",
        [("user", FEDERATED, ["b", "a"], [])]),
    "restrictions": SavedCase(
        roles_on(ON_RESTRICTIONS),
        with_saved(SavedRolesGateway, {"analyst": {"srchFilter": "host=c"}}),
        role_field("holder", "srchFilter"), role_copy("holder", "srchFilter"),
        role_field("analyst", "srchFilter"), role_copy("analyst", "srchFilter"),
        tick_role("user"), 'input.ea-select-role[data-role="admin"]', ".ea-role-filter",
        "zz", ROLE_RELOAD, [{"click": ".ea-tab", "nth": 0}],
        "Copy to 1 selected: Search filter host=a to 1 selected role",
        [("user", "srchFilter", "host=a", "")]),
    "resources": SavedCase(
        roles_on(ON_RESOURCES),
        with_saved(SavedRolesGateway, {"holder": {"rtSrchJobsQuota": 2}}),
        role_field("holder"), role_copy("holder"),
        role_field("holder", "rtSrchJobsQuota"), role_copy("holder", "rtSrchJobsQuota"),
        tick_role("user"), 'input.ea-select-role[data-role="admin"]', ".ea-role-filter",
        "9", ROLE_RELOAD, [{"click": ".ea-tab", "nth": 4}, {"click": ".ea-tab", "nth": 5}],
        "Copy to 1 selected: Standard user search limit 7 to 1 selected role",
        [("user", "srchJobsQuota", "7", "")]),
    "users": SavedCase(
        users_run,
        with_saved(SettingsGateway, {"alice": {"tz": LONDON, "realname": "Alice"}}),
        user_field("alice"), user_copy("alice"),
        user_field("alice", "realname"), user_copy("alice", "realname"),
        tick_user("carol"), 'input.ea-select-user[data-user="dan"]', ".ea-filter",
        "Asia/Tokyo", PAGE_RELOAD, [{"click": ".ea-tab", "nth": 0}],
        "Copy to 1 selected: Time zone Europe/London to 1 selected user",
        [("carol", "tz", LONDON, "")]),
    "indexes": SavedCase(
        indexes_run, FwHoldsFiveGateway,
        cell_input("fw"), copy_button("fw"),
        cell_input("fw", "maxDataSize"), copy_button("fw", "maxDataSize"),
        tick_row("app_logs"), 'input.ea-select-row[data-index="web"]', ".ea-filter",
        "9", PAGE_RELOAD, [],
        "Copy to 1 selected: Max hot buckets 5 to 1 selected index",
        [("app_logs", "maxHotBuckets", "5", "3")]),
}


def own_app(name):
    """A user with a default app of their own, as splunkd reports one."""
    return {"defaultApp": name, "defaultAppIsUserOverride": True, "defaultAppSourceRole": "user"}


def every_saved_case(test):
    return pytest.mark.parametrize("case", list(SAVED_CASES.values()), ids=list(SAVED_CASES))(test)


def shown(page, selector):
    """The copy buttons a person can see: not hidden, and not one only keeping its place."""
    return [e for e in visible(page, selector) if "ea-copy-room" not in e["attrs"].get("class", "")]


def every_change(page):
    return sorted((c.get("role") or c.get("user") or c.get("index"), c["field"], c["value"], c["previous"])
                  for c in posted(page)[0]["changes"])


@every_saved_case
def test_a_focused_saved_value_is_copied_to_the_ticked_rows_from_the_keyboard(node, tmp_path, case):
    def run(steps, **extra):
        return case.run(node, tmp_path, steps, case.gateway, **extra)
    nobody = run([{"focus": case.source}], probe=[case.button])
    assert shown(nobody, case.button) == [], "no other row is ticked"
    held = [case.tick, {"focus": case.source}]
    button = shown(run(held, probe=[case.button]), case.button)
    assert [e["text"] for e in button] == ["Copy to 1 selected"]
    assert button[0]["attrs"]["aria-label"] == case.label
    # Tab goes from the field to the button, which is still there; Enter on it is a click.
    pressed = held + [{"key": "Tab"}, {"focus": case.button}, {"click": case.button}]
    copied = run(pressed, probe=[".ea-save", ".ea-discard-one", case.button])
    assert "ea-copy-selected" in copied["active"]["classes"]
    assert len(shown(copied, case.button)) == 1
    assert save_label(copied) == ["Save 1 change(s)"], "the source is not staged"
    assert len(copied["probes"][".ea-discard-one"]) == 1
    assert posted(copied) == [], "nothing is sent before Apply"
    assert every_change(run(pressed + SAVE)) == case.sent


@every_saved_case
def test_the_saved_value_button_goes_when_focus_leaves_its_cell(node, tmp_path, case):
    held = [case.tick, {"focus": case.source}]
    for leave in ([{"focus": case.other}], [{"focus": case.filter}], [{"blur": True}]):
        page = case.run(node, tmp_path, held + leave, case.gateway, probe=[case.button])
        assert page["probes"][case.button] == [], leave
    moved = case.run(node, tmp_path, held + [{"focus": case.second}], case.gateway,
                     probe=[case.button, case.second_button, ".ea-copy-selected"])
    assert moved["probes"][case.button] == []
    assert len(shown(moved, case.second_button)) == 1
    assert len(moved["probes"][".ea-copy-selected"]) == 1, "one unchanged value has a button at a time"


@pytest.mark.parametrize("run, gateway, ticked, source", [
    (roles_on(ON_RESOURCES), SavedRolesGateway, tick_role("user"), role_field("analyst")),
    (roles_on(ON_RESOURCES), SavedRolesGateway, tick_role("user"), role_field("analyst", "defaultApp")),
    (roles_on(ON_RESTRICTIONS), with_saved(SavedRolesGateway, {"analyst": {"imported_srchFilter": "host=user"}}),
     tick_role("user"), role_field("analyst", "srchFilter")),
    (roles_on(ON_RESTRICTIONS), with_saved(SavedRolesGateway, {"analyst": {"srchFilter": "  "}}),
     tick_role("user"), role_field("analyst", "srchFilter")),
    (roles_on(ON_PROVIDERS), SavedRolesGateway, tick_role("user"), role_field("analyst", FEDERATED)),
    (roles_on(ON_PROVIDERS), with_saved(SavedRolesGateway, {"analyst": {FEDERATED: [" "]}}),
     tick_role("user"), role_field("analyst", FEDERATED)),
    (users_run, with_saved(SettingsGateway, {"alice": {"realname": ""}}), tick_user("carol"),
     user_field("alice", "realname")),
    (users_run, with_saved(SettingsGateway, {"alice": {"defaultApp": ""}}), tick_user("carol"),
     user_field("alice", "defaultApp")),
    (users_run, with_saved(SettingsGateway, {"alice": {"tz": None}}), tick_user("carol"), user_field("alice")),
    (indexes_run, with_saved(CopyGateway, {"fw": {"maxHotBuckets": ""}}), tick_row("app_logs"), cell_input("fw")),
], ids=["role-empty", "role-app-not-set", "role-imported-only", "role-blank-text", "role-empty-list",
        "role-blank-list", "user-empty", "user-role-default", "user-not-reported", "index-empty"])
def test_an_unchanged_field_with_no_value_of_its_own_has_no_copy_button(node, tmp_path, run, gateway, ticked, source):
    page = run(node, tmp_path, [ticked, {"focus": source}], gateway, probe=[".ea-copy-selected"])
    assert "ea-setting-input" in page["active"]["classes"], "the premise: the field has focus"
    assert page["probes"][".ea-copy-selected"] == []


def test_a_staged_clones_starting_value_has_no_copy_button_until_it_is_changed(node, tmp_path):
    clone = [{"click": '.ea-clone[data-role="holder"]'}, {"click": ".ea-new-role-stage"}]
    steps = clone + [tick_role("user"), {"focus": role_field("holder_copy")}]
    page = copy_roles_page(node, tmp_path, steps, probe=[role_copy("holder_copy")])
    assert page["probes"][role_copy("holder_copy")] == []
    assert page["active"]["attrs"]["data-role"] == "holder_copy", "the premise: the clone's field has focus"
    typed = {"fill": role_field("holder_copy"), "value": "9", "change": True}
    changed = copy_roles_page(node, tmp_path, steps + [typed], probe=[role_copy("holder_copy")])
    assert [e["text"] for e in shown(changed, role_copy("holder_copy"))] == ["Copy to 1 selected"]


def test_a_field_the_account_cannot_change_is_not_a_source(node, tmp_path):
    page = settings_page(node, tmp_path, [tick_user("carol"), {"focus": user_field("sam")}],
                         gateway=with_saved(SettingsGateway, {"sam": {"tz": LONDON}}),
                         probe=[".ea-copy-selected", user_field("sam")])
    assert page["probes"][user_field("sam")][0]["disabled"], "the premise"
    assert page["probes"][".ea-copy-selected"] == []
    # A cell of the settings class with no settings field in it: nothing to copy, and no error.
    action = settings_page(node, tmp_path, [tick_user("carol"), {"focus": 'input.ea-action[data-user="alice"]'}],
                           probe=[".ea-copy-selected"])
    assert "ea-action" in action["active"]["classes"] and action["probes"][".ea-copy-selected"] == []


ROLE_REFUSALS = [
    ("srchFilter", "x" * 4097, ON_RESTRICTIONS),
    ("srchJobsQuota", "-1", ON_RESOURCES),
    ("srchJobsQuota", str(2 ** 53), ON_RESOURCES),
    ("defaultApp", "gone_app", ON_RESOURCES),
    (FEDERATED, ["a", "x" * 4097], ON_PROVIDERS),
    (FEDERATED, ["p%d" % n for n in range(1001)], ON_PROVIDERS),
]


@pytest.mark.parametrize("field, value, tab", ROLE_REFUSALS,
                         ids=["long-filter", "negative", "too-large", "unknown-app", "long-item", "too-many"])
def test_a_saved_role_value_the_server_would_refuse_elsewhere_has_no_button(node, tmp_path, field, value, tab):
    apps = copy_roles_model()["apps"]
    with pytest.raises(core.EasyAdminError):
        core.parse_changes([{"role": "user", "field": field, "value": value,
                             "previous": [] if isinstance(value, list) else ""}], app_names=lambda: apps)
    page = copy_roles_page(node, tmp_path, [tick_role("user"), {"focus": role_field("analyst", field)}], tab=tab,
                           gateway=with_saved(SavedRolesGateway, {"analyst": {field: value}}),
                           probe=[".ea-copy-selected"])
    assert page["active"]["attrs"]["data-field"] == field, "the premise: the field has focus"
    assert page["probes"][".ea-copy-selected"] == []


@pytest.mark.parametrize("field, value", [
    ("realname", "x" * 1024), ("tz", "Europe/Lundon"), ("email", "nope"), ("realname", "a\tb"),
    ("email", "a\x7f@b.example"),
], ids=["long-name", "time-zone", "email", "tab", "delete-character"])
def test_a_saved_user_value_the_server_would_refuse_elsewhere_has_no_button(node, tmp_path, field, value):
    with pytest.raises(core.EasyAdminError):
        users_core.parse_changes([{"user": "carol", "field": field, "value": value, "previous": ""}], ["user"])
    page = settings_page(node, tmp_path, [tick_user("carol"), {"focus": user_field("alice", field)}],
                         gateway=with_saved(SettingsGateway, {"alice": {field: value}}), probe=[".ea-copy-selected"])
    assert page["active"]["attrs"]["data-field"] == field, "the premise: the field has focus"
    assert page["probes"][".ea-copy-selected"] == []


def test_a_saved_default_app_the_page_does_not_list_has_no_button(node, tmp_path):
    gateway = with_saved(SettingsGateway, {"alice": own_app("gone_app")})
    model = settings_model(gateway)
    assert model["users"][0]["defaultApp"] == "gone_app" and "gone_app" not in model["apps"], "the premise"
    page = settings_page(node, tmp_path, [tick_user("carol"), {"focus": user_field("alice", "defaultApp")}],
                         gateway=gateway, probe=[".ea-copy-selected"])
    assert page["active"]["attrs"]["data-field"] == "defaultApp"
    assert page["probes"][".ea-copy-selected"] == []


def test_a_saved_role_default_app_has_no_button_when_splunk_did_not_list_the_apps(node, tmp_path):
    """Whether the account can see the app is not known, and a save that sets one is refused whole
    while the apps cannot be listed. The role's other saved values are still offered."""
    class NoAppsGateway(CopyRolesGateway):
        def list_apps(self):
            raise GatewayError("splunkd returned HTTP 503", status=503)

    assert copy_roles_model(NoAppsGateway)["apps_shown"] is False, "the premise"
    page = copy_roles_page(node, tmp_path, [tick_role("user"), {"focus": role_field("holder", "defaultApp")}],
                           gateway=NoAppsGateway, probe=[".ea-copy-selected"])
    assert page["active"]["attrs"]["data-field"] == "defaultApp", "the premise: the field has focus"
    assert page["probes"][".ea-copy-selected"] == []
    other = copy_roles_page(node, tmp_path, [tick_role("user"), {"focus": role_field("holder")}],
                            gateway=NoAppsGateway, probe=[role_copy("holder")])
    assert len(shown(other, role_copy("holder"))) == 1


@pytest.mark.parametrize("field, value", [
    ("maxHotBuckets", "0"), ("maxDataSize", "bogus"), ("frozenTimePeriodInSecs", str(2 ** 53)),
])
def test_a_saved_index_value_the_server_would_refuse_elsewhere_has_no_button(node, tmp_path, field, value):
    with pytest.raises(core.EasyAdminError):
        indexes_core.parse_changes([{"index": "app_logs", "field": field, "value": value, "previous": "1"}],
                                   ["app_logs"])
    page = copy_page(node, tmp_path, [tick_row("app_logs"), {"focus": cell_input("fw", field)}],
                     gateway=with_saved(CopyGateway, {"fw": {field: value}}), probe=[".ea-copy-selected"])
    assert page["active"]["attrs"]["data-field"] == field, "the premise: the field has focus"
    assert page["probes"][".ea-copy-selected"] == []


@pytest.mark.parametrize("run, gateway, ticked, source, button, sent", [
    (roles_on(ON_RESTRICTIONS), with_saved(SavedRolesGateway, {"analyst": {"srchFilter": " host=c\nOR host=d "}}),
     tick_role("user"), role_field("analyst", "srchFilter"), role_copy("analyst", "srchFilter"),
     [("user", "srchFilter", "host=c\nOR host=d", "")]),
    (roles_on(ON_PROVIDERS), with_saved(SavedRolesGateway, {"analyst": {FEDERATED: [" c ", " "]}}),
     tick_role("user"), role_field("analyst", FEDERATED), role_copy("analyst", FEDERATED),
     [("user", FEDERATED, ["c"], [])]),
    (roles_on(ON_RESOURCES), SavedRolesGateway, tick_role("user"), role_field("holder", "defaultApp"),
     role_copy("holder", "defaultApp"), [("user", "defaultApp", "search", "gone_app")]),
    (users_run, with_saved(SettingsGateway, {"alice": {"tz": " Europe/London "}}),
     tick_user("carol"), user_field("alice"), user_copy("alice"), [("carol", "tz", LONDON, "")]),
    (users_run, with_saved(SettingsGateway, {"alice": own_app("search")}),
     tick_user("carol"), user_field("alice", "defaultApp"), user_copy("alice", "defaultApp"),
     [("carol", "defaultApp", "search", "")]),
], ids=["role-filter-lines", "role-list", "role-app", "user-time-zone", "user-app"])
def test_a_saved_value_is_copied_as_typing_it_would_send_it(node, tmp_path, run, gateway, ticked, source,
                                                            button, sent):
    page = run(node, tmp_path, [ticked, {"focus": source}, {"click": button}] + SAVE, gateway)
    assert every_change(page) == sent


@every_saved_case
def test_a_staged_value_keeps_its_button_without_focus_and_the_x_brings_the_saved_one_back(node, tmp_path, case):
    typed = {"fill": case.source, "value": case.typed, "change": True}
    cell = case.source.split(".ea-setting-input")[1]
    x = ".ea-discard-one" + cell
    staged = [case.tick, {"focus": case.source}, typed]
    away = case.run(node, tmp_path, staged + [{"blur": True}], case.gateway, probe=[case.button])
    assert len(shown(away, case.button)) == 1, "a staged value's button stays"
    for how, steps in (("with the field focused", staged), ("from elsewhere", staged + [{"blur": True}])):
        page = case.run(node, tmp_path, steps + [{"click": x}], case.gateway, probe=[case.button])
        assert [e["attrs"]["aria-label"] for e in shown(page, case.button)] == [case.label], how
        assert 'data-field="%s"' % page["active"]["attrs"]["data-field"] in cell, how


@every_saved_case
def test_a_typed_value_is_what_the_pressed_button_copies_and_refused_text_copies_nothing(node, tmp_path, case):
    def press(value):
        # The order a browser sends: the button goes down, the field's change fires, then the click.
        return [case.tick, {"focus": case.source}, {"fill": case.source, "value": value},
                {"mousedown": case.button, "hold": True}, {"fill": case.source, "value": value, "change": True},
                {"focus": case.button}, {"release": True}]
    page = case.run(node, tmp_path, press(case.typed) + SAVE, case.gateway)
    wanted = [case.typed] if isinstance(case.sent[0][2], list) else case.typed
    assert [c[2] for c in every_change(page)] == [wanted, wanted]
    refused = case.run(node, tmp_path, press("x" * 4097), case.gateway, probe=[case.button, ".ea-discard-one"])
    assert shown(refused, case.button) == []
    assert len(refused["probes"][".ea-discard-one"]) == 1, "only the source holds anything: its refused text"


def press_below(case):
    """Focus the source, then press on another row's field and let go: the order a browser sends it."""
    return [case.tick, {"focus": case.source}, {"mousedown": case.other, "hold": True}, {"focus": case.other},
            {"release": True}]


@every_saved_case
def test_the_button_keeps_its_place_while_the_pointer_is_on_what_was_pressed(node, tmp_path, case):
    def run(steps):
        return case.run(node, tmp_path, steps, case.gateway, probe=[case.button])
    held = run(press_below(case))["probes"][case.button]
    assert len(held) == 1 and "ea-copy-room" in held[0]["attrs"]["class"] and "hidden" not in held[0]["attrs"]
    # Still there with the pointer on the pressed control; gone once it moves off.
    assert len(run(press_below(case) + [{"hover": case.other}])["probes"][case.button]) == 1
    assert run(press_below(case) + [{"hover": case.filter}])["probes"][case.button] == []
    # Typing moves no focus and leaves the pointer where it is: moving it still ends the wait.
    assert run(press_below(case) + [{"key": "a"}, {"hover": case.filter}])["probes"][case.button] == []
    # After Tab there is no pointer to keep still for: gone at the next move of focus.
    assert run(press_below(case) + [{"key": "Tab"}, {"focus": case.filter}])["probes"][case.button] == []
    # A touch tap sends mouseover and mousedown together: nothing moves between them.
    tap = press_below(case) + [{"hover": case.filter, "drain": False}, {"mousedown": case.filter, "hold": True}]
    assert len(run(tap)["probes"][case.button]) == 1
    assert run(tap + [{"release": True}, {"hover": case.source}])["probes"][case.button] == []
    # Back on the field it shows again.
    again = run(press_below(case) + [{"focus": case.source}])
    assert len(shown(again, case.button)) == 1


@every_saved_case
def test_a_button_keeping_its_place_is_not_collapsed_by_a_tick(node, tmp_path, case):
    steps = press_below(case) + [case.tick, case.tick]
    page = case.run(node, tmp_path, steps, case.gateway, probe=[case.button])
    held = page["probes"][case.button]
    assert len(held) == 1 and "ea-copy-room" in held[0]["attrs"]["class"] and "hidden" not in held[0]["attrs"]


@every_saved_case
def test_no_saved_value_button_is_left_once_the_table_is_drawn_again(node, tmp_path, case):
    held = [case.tick, {"focus": case.source}]
    copy = [{"focus": case.button}, {"click": case.button}]
    redraws = {
        "filter": [{"focus": case.filter}, {"fill": case.filter, "value": ""}],
        "reload": [case.reload],
        "discard": copy + [{"focus": case.source}, {"click": ".ea-discard"}],
        # A button that takes no focus when clicked, as in Safari: the focused field is drawn again
        # with something still marked as pressed.
        "discard by pointer": copy + [{"focus": case.source}, {"mousedown": case.filter, "hold": True},
                                      {"release": True}, {"click": ".ea-discard"}],
        "copy": copy + [{"blur": True}],
        "save": copy + [{"focus": case.source}] + SAVE,
    }
    if case.tabs:
        redraws["tab"] = case.tabs
    for how, steps in redraws.items():
        page = case.run(node, tmp_path, held + steps, case.gateway, probe=[case.button], post_answer=SAVED)
        assert page["probes"][case.button] == [], how


@every_saved_case
def test_the_help_text_says_a_saved_value_offers_the_button_while_its_field_has_focus(node, tmp_path, case):
    page = case.run(node, tmp_path, [], case.gateway)
    assert "A staged value then shows Copy to N selected, and so does a saved one while its field has focus" in \
        page["root_text"].replace("A value you have staged", "A staged value")


def test_the_role_help_does_not_offer_copying_to_an_account_that_cannot_edit(node, tmp_path):
    class ReadOnly(CopyRolesGateway):
        def current_context(self):
            return {"username": "bob", "capabilities": ["search"], "roles": ["user"]}

    assert copy_roles_model(ReadOnly)["can_edit"] is False, "the premise"
    page = copy_roles_page(node, tmp_path, gateway=ReadOnly)
    assert "An outlined cell is an unsaved change." in page["root_text"], "the premise: the help is drawn"
    assert "Copy to N selected" not in page["root_text"]


# ---- Settings Splunk does not report to the account (item 441)

class WithheldGateway(SettingsGateway):
    """The account is alice's, with edit_user only: Splunk leaves the time zone and default app of
    ``withheld`` out. sam, one of them, signs in through SAML and cannot be changed."""

    withheld = ("bob", "carol", "sam")
    capabilities = ("edit_user",)

    def current_context(self):
        return {"username": "alice", "capabilities": list(self.capabilities), "roles": ["user"]}

    def list_users(self):
        listed = super(WithheldGateway, self).list_users()
        for entry in listed:
            if entry["name"] in self.withheld:
                for key in ("tz", "defaultApp", "defaultAppIsUserOverride", "defaultAppSourceRole"):
                    del entry["content"][key]
        return listed


class AllOthersWithheldGateway(WithheldGateway):
    withheld = ("bob", "carol", "dan", "sam")


class ViewerGateway(WithheldGateway):
    capabilities = ()


class NothingWithheldGateway(WithheldGateway):
    withheld = ()


NOT_REPORTED_SPAN = "td.ea-setting-cell span.ea-none"
TZ_UNREPORTED = "Splunk does not report this user's time zone to your account."
APP_UNREPORTED = "Splunk does not report this user's default app to your account."
NEEDS_CAPABILITY = " It cannot be changed here: that needs the admin_all_objects capability too."
NOT_CHANGED_ONE = "1 selected user was not changed: Splunk does not report this setting to your account."
NOT_CHANGED_TWO = "2 selected users were not changed: Splunk does not report this setting to your account."


def unreported_cells(page):
    """(text, title) of each settings cell that says Splunk does not report the setting."""
    return [(e["text"], e["attrs"]["title"]) for e in page["probes"][NOT_REPORTED_SPAN]
            if e["attrs"].get("title", "").startswith("Splunk does not report this user's")]


def test_a_setting_splunk_does_not_report_is_words_with_nothing_to_change(node, tmp_path):
    controls = [user_field(n, f) for n in ("bob", "carol", "sam") for f in ("tz", "defaultApp")]
    copies = [user_copy(n, f) for n in ("bob", "carol", "sam") for f in ("tz", "defaultApp")]
    page = settings_page(node, tmp_path, [], gateway=WithheldGateway,
                         probe=[NOT_REPORTED_SPAN, DEFAULT_APP_OPTION % "bob"] + controls + copies)
    cells = unreported_cells(page)
    assert [text for text, _title in cells] == ["not reported"] * 6
    for selector in controls + copies + [DEFAULT_APP_OPTION % "bob"]:
        assert page["probes"][selector] == [], selector
    assert "not known" not in page["root_text"]


def test_a_setting_reported_empty_still_has_its_box_and_role_default_choice(node, tmp_path):
    page = settings_page(node, tmp_path, [], gateway=WithheldGateway,
                         probe=[user_field("alice"), DEFAULT_APP_OPTION % "alice"])
    assert page["probes"][user_field("alice")][0]["value"] == ""
    assert names(page, DEFAULT_APP_OPTION % "alice")[0] == "(role default: launcher)"


def test_the_hover_text_names_the_capability_only_where_the_user_could_otherwise_be_edited(node, tmp_path):
    page = settings_page(node, tmp_path, [], gateway=WithheldGateway, probe=[NOT_REPORTED_SPAN])
    # bob and carol can be edited; sam (SAML) cannot, so another capability would not help.
    assert [title for _text, title in unreported_cells(page)] == [
        TZ_UNREPORTED + NEEDS_CAPABILITY, APP_UNREPORTED + NEEDS_CAPABILITY] * 2 + [TZ_UNREPORTED, APP_UNREPORTED]
    viewer = settings_page(node, tmp_path, [], gateway=ViewerGateway, probe=[NOT_REPORTED_SPAN])
    assert [title for _text, title in unreported_cells(viewer)] == [TZ_UNREPORTED, APP_UNREPORTED] * 3


def test_full_name_and_email_of_a_user_with_unreported_settings_can_still_be_saved(node, tmp_path):
    steps = [type_value(user_field("bob", "realname"), "Bob"), type_value(user_field("bob", "email"), "b@c.d")]
    page = settings_page(node, tmp_path, steps + SAVE, gateway=WithheldGateway, post_answer=SAVED)
    assert sorted((c["user"], c["field"], c["value"]) for c in posted(page)[0]["changes"]) == [
        ("bob", "email", "b@c.d"), ("bob", "realname", "Bob")]


def test_the_settings_csv_says_not_reported_and_leaves_a_reported_empty_value_blank(node, tmp_path):
    page = settings_page(node, tmp_path, [{"click": "button.ea-export"}], gateway=WithheldGateway)
    rows = csv_rows(page["downloads"][0])
    at = [rows[0].index(h) for h in ("tz", "defaultApp", "defaultApp (from roles)")]
    got = dict((row[0], tuple(row[i] for i in at)) for row in rows[1:])
    assert got["bob"] == got["carol"] == got["sam"] == ("not reported", "not reported", "")
    assert got["alice"] == got["dan"] == ("", "", "launcher")


@pytest.mark.parametrize("field,value,words", [("tz", LONDON, "Time zone Europe/London"),
                                               ("defaultApp", "search", "Default app search")])
def test_a_copy_leaves_out_the_users_whose_setting_is_not_reported_and_says_how_many(
        node, tmp_path, field, value, words):
    staged = [type_value(user_field("alice", field), value), tick_user("bob"), tick_user("dan")]
    one = settings_page(node, tmp_path, staged, gateway=WithheldGateway, probe=[user_copy("alice", field)])
    assert [e["text"] for e in visible(one, user_copy("alice", field))] == ["Copy to 1 selected"]
    steps = staged + [tick_user("carol"), {"click": user_copy("alice", field)}]
    page = settings_page(node, tmp_path, steps, gateway=WithheldGateway, probe=[".ea-save"])
    assert save_label(page) == ["Save 2 change(s)"]
    assert "Copied %s to 1 selected user." % words in page["root_text"]
    assert NOT_CHANGED_TWO in page["root_text"] and NOT_CHANGED_ONE not in page["root_text"]
    done = settings_page(node, tmp_path, steps + SAVE, gateway=WithheldGateway, post_answer=SAVED)
    assert sorted(c["user"] for c in posted(done)[0]["changes"]) == ["alice", "dan"]
    single = settings_page(node, tmp_path, staged + [{"click": user_copy("alice", field)}],
                           gateway=WithheldGateway)
    assert NOT_CHANGED_ONE in single["root_text"]


def test_a_copy_with_nothing_left_out_says_nothing_of_it(node, tmp_path):
    page = settings_page(node, tmp_path, [ALICE_LONDON, tick_user("dan"), ALICE_COPY], gateway=WithheldGateway)
    assert "Copied Time zone Europe/London to 1 selected user." in page["root_text"]
    assert "not changed" not in page["root_text"]


def test_there_is_no_copy_button_when_no_selected_user_reports_the_setting(node, tmp_path):
    steps = [ALICE_LONDON, tick_user("bob"), tick_user("carol")]
    page = settings_page(node, tmp_path, steps, gateway=AllOthersWithheldGateway, probe=[user_copy("alice")])
    assert visible(page, user_copy("alice")) == []
    # Full name is reported for them, so it can be copied to them.
    name = settings_page(node, tmp_path, [type_value(user_field("alice", "realname"), "Ops"),
                                          tick_user("bob"), tick_user("carol")],
                         gateway=AllOthersWithheldGateway, probe=[user_copy("alice", "realname")])
    assert [e["text"] for e in visible(name, user_copy("alice", "realname"))] == ["Copy to 2 selected"]


DROPPED_ONE = ("This setting was dropped, because Splunk does not report it to your account and it cannot be "
               "changed here: ")
DROPPED_MANY = ("These settings were dropped, because Splunk does not report them to your account and they "
                "cannot be changed here: ")
USERS_RELOAD = {"click": ".ea-reload"}


def withheld_on_reload(node, tmp_path, steps, **extra):
    """A page that loads every setting and, from the second read on, is not told bob's or carol's."""
    return settings_page(node, tmp_path, steps, model=settings_model(NothingWithheldGateway),
                         later_models=[settings_model(WithheldGateway)], **extra)


def test_a_reload_with_nothing_staged_says_nothing_was_dropped(node, tmp_path):
    page = withheld_on_reload(node, tmp_path, [USERS_RELOAD], probe=[".ea-messages", user_field("bob")])
    assert page["probes"][user_field("bob")] == [], "the premise: the second read reports less"
    assert names(page, ".ea-messages") == [""]


def test_a_reload_that_no_longer_reports_a_staged_setting_drops_it_and_says_why(node, tmp_path):
    steps = [type_value(user_field("bob"), LONDON.replace("London", "Paris")),
             type_value(user_field("bob", "realname"), "Bob"), USERS_RELOAD]
    cross = '.ea-discard-one[data-user="bob"][data-field="tz"]'
    before = withheld_on_reload(node, tmp_path, steps[:-1], probe=[cross, user_copy("bob"), tick_user("bob")["tick"]])
    assert before["probes"][cross] and before["probes"][user_copy("bob")], "the premise: an x and a copy button"
    page = withheld_on_reload(node, tmp_path, steps, probe=[".ea-save", cross, user_copy("bob")])
    assert page["probes"][cross] == [] and page["probes"][user_copy("bob")] == []
    assert DROPPED_ONE + "bob / Time zone." in page["root_text"]
    assert "changed in Splunk since you staged them" not in page["root_text"]
    assert save_label(page) == ["Save 1 change(s)"]
    done = withheld_on_reload(node, tmp_path, steps + SAVE, post_answer=SAVED)
    assert [(c["user"], c["field"]) for c in posted(done)[0]["changes"]] == [("bob", "realname")]


def test_a_reload_that_no_longer_reports_a_setting_drops_the_text_it_refused_too(node, tmp_path):
    steps = [type_value(user_field("carol"), "Nowhere"), pick_app("bob", ""),
             type_value(user_field("alice", "realname"), "Al"), USERS_RELOAD]
    page = withheld_on_reload(node, tmp_path, steps + SAVE_ONLY, probe=[".ea-save"])
    assert DROPPED_MANY + "bob / Default app, carol / Time zone." in page["root_text"]
    # Nothing is left of the refused text: no field shows it, so nothing could clear it.
    assert "cannot be saved as typed" not in page["root_text"]
    assert save_label(page) == ["Save 1 change(s)"]
    alone = withheld_on_reload(node, tmp_path, [type_value(user_field("carol"), "Nowhere"), USERS_RELOAD],
                               probe=[".ea-discard"])
    assert DROPPED_ONE + "carol / Time zone." in alone["root_text"]
    assert alone["probes"][".ea-discard"][0]["disabled"]


BOB_REFUSED = {"results": [{"user": "bob", "status": "error", "message": "Refused."}],
               "updated": 0, "unchanged": 0, "failed": 1}


@pytest.mark.parametrize("extra,still", [([], False),
                                         ([type_value(user_field("bob", "realname"), "Bob")], True)],
                         ids=["nothing-left", "another-change-left"])
def test_a_failed_save_says_still_unsaved_only_while_something_is(node, tmp_path, extra, still):
    steps = [type_value(user_field("bob"), "Europe/Paris")] + extra + SAVE
    page = withheld_on_reload(node, tmp_path, steps, post_answer=BOB_REFUSED)
    assert DROPPED_ONE + "bob / Time zone." in page["root_text"]
    assert ("could not be updated and still show as unsaved:" in page["root_text"]) is still
    assert "Updated 0 user(s); 1 could not be updated" in page["root_text"]


def test_a_failed_save_whose_change_was_made_elsewhere_does_not_say_still_unsaved(node, tmp_path):
    steps = [type_value(user_field("carol"), "Europe/Paris")] + SAVE
    refused = dict(BOB_REFUSED, results=[dict(BOB_REFUSED["results"][0], user="carol")])
    page = settings_page(node, tmp_path, steps, model=settings_model(),
                         later_models=[settings_model(CarolHoldsLondonGateway)], post_answer=refused)
    assert "changed in Splunk since you staged them" in page["root_text"]
    assert "still show as unsaved" not in page["root_text"]


def test_the_panel_does_not_name_a_default_app_splunk_does_not_report(node, tmp_path):
    page = settings_page(node, tmp_path, OPEN_BOB, gateway=WithheldGateway)
    panel = panel_of(page, "bob")
    assert "Not known: your account cannot see all that decides it" in panel
    assert "unsaved" not in panel.split("Default app")[-1]


def test_how_this_page_works_says_what_not_reported_means(node, tmp_path):
    page = settings_page(node, tmp_path, [], gateway=WithheldGateway)
    assert ("A time zone or default app that reads not reported is one Splunk does not tell your account: "
            "it is not the same as empty, and cannot be changed here.") in page["root_text"]
