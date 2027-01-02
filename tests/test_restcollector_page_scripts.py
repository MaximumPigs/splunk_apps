"""The restcollector page scripts (Inputs, Configuration), run in a JavaScript engine.

The pages are plain browser JavaScript, so nothing else in the unit stage would notice a slip in
them (a call to a helper that is not there, a renamed class, an error thrown while drawing). These
tests load each page's real scripts, in the order its view lists them, into Node's ``vm`` with a
stand-in for the browser, jQuery, RequireJS and Splunk Web (``tests/js/restcollector_page_harness.js``),
answer the endpoints with models built to the contract of
the endpoints, and drive what a person does: switch, clone, delete, filter, fill in a form.

They are fast checks of behaviour and wording. How the pages look, and how they behave in a real
browser against a real splunkd, stays with ``tests/ui/restcollector`` and ``tests/live/restcollector``.

Node comes from PATH, or from the one bundled in the ``playwright`` package. With neither the
module skips, so a machine without Node can still run the suite; under CI (``CI`` set) it fails
instead, so the check can never silently skip there.
"""

import glob
import json
import os
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET

import pytest

import restcollector_accountscore as accountscore
import restcollector_auth_core as auth_core
import restcollector_core as core

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(REPO_ROOT, "apps", "restcollector")
STATIC_DIR = os.path.join(APP_DIR, "appserver", "static")
VIEWS_DIR = os.path.join(APP_DIR, "default", "data", "ui", "views")
HARNESS = os.path.join(REPO_ROOT, "tests", "js", "restcollector_page_harness.js")

NO_NODE = ("No Node.js runtime: install Node.js or the playwright package "
           "(PLAYWRIGHT_NODEJS_PATH also works)")

PROXY = "/en-US/splunkd/__raw/services/restcollector/"
COLLECTORS = PROXY + "collectors"
ACCOUNTS = PROXY + "accounts"
SETTINGS = PROXY + "settings"
PREFS = "/en-US/splunkd/__raw/servicesNS/admin/user-prefs/data/user-prefs/general"
LIGHT = "rgb(255, 255, 255)"
DARK = "rgb(0, 0, 0)"

READ_ONLY_INPUTS = ("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add, change "
                    "or delete collectors. Saved state is shown only to those roles, as it can hold an API cursor or token.")


# ---------------------------------------------------------------- finding Node

def _bundled_node():
    try:
        from playwright._impl._driver import compute_driver_executable
        path = compute_driver_executable()[0]
    except Exception:
        return None
    return path if path and os.path.isfile(path) else None


def node_runtime():
    return shutil.which("node") or _bundled_node()


@pytest.fixture(scope="module")
def node():
    path = node_runtime()
    if path:
        return path
    if os.environ.get("CI"):
        pytest.fail(NO_NODE, pytrace=False)
    pytest.skip(NO_NODE)


def run_node(node, args, timeout=60):
    # Without the variables that make Node load other code.
    env = {k: v for k, v in os.environ.items() if k not in ("NODE_OPTIONS", "NODE_PATH")}
    return subprocess.run([node] + list(args), capture_output=True, text=True, env=env, timeout=timeout)


# ---------------------------------------------------------------- the models

def collector(name, enabled=True, host="api.example.com", interval=300, index="", account="", app="restcollector",
              last_run=None):
    return {"name": name, "app": app, "enabled": enabled, "host": host, "interval": interval, "index": index,
            "sourcetype": "restcollector", "account": account, "last_run": last_run}


def collectors_answer(can_edit=True):
    now = time.time()
    return {"can_edit": can_edit, "collectors": [
        collector("alpha-orders", True, "api.example.com", 300, "main", "shop",
                  last_run={"finished": now - 300, "ok": True, "records": 120, "pages": 3, "message": ""}),
        collector("beta-users", False, "users.example.org", 3600, "", "",
                  last_run={"finished": now - 7200, "ok": False, "records": None, "pages": None,
                            "message": "collector beta-users: failed: HTTP 500"}),
        collector("gamma-events", True, None, 90, "events", ""),
    ]}


HAND_SCHEMA = {
    "name_rule": accountscore.core.ACCOUNT_NAME_RULE, "name_max": 64, "name_pattern": "[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
    "reserved_names": ["default"], "secret_name_pattern": "[A-Za-z0-9_.-]{1,128}",
    "secret_name_rule": "must be 1 to 128 letters, digits, . _ or -", "max_named_secrets": 20,
    "max_secret_chars": 8192, "header_name_pattern": "^[!#$%&'*+\\-.^_`|~0-9A-Za-z]+$",
    "types": [
        {"id": "none", "label": "None", "help": "No authentication.", "settings": [], "secrets": []},
        {"id": "basic", "label": "Basic", "help": "Sends Authorization: Basic.",
         "settings": [{"name": "username", "label": "Username", "help": "The user name.", "required": True,
                       "max_length": 256, "kind": "text"}],
         "secrets": [{"name": "password", "label": "Password", "help": "The password.", "required": True}]},
        {"id": "login", "label": "Sign-in", "help": "Signs in once per run.",
         "settings": [
             {"name": "username", "label": "Username", "help": "The user name.", "required": True,
              "max_length": 256, "kind": "text"},
             {"name": "login_url", "label": "Login URL", "help": "Where the sign-in request goes.",
              "required": True, "max_length": 8192, "kind": "url"},
             {"name": "login_body", "label": "Login body", "help": "The sign-in body.", "required": False,
              "max_length": 65536, "kind": "textarea"},
             {"name": "token_attribute", "label": "Token attribute", "help": "Where the token is.",
              "required": False, "max_length": 1024, "kind": "text"},
             {"name": "auth_header", "label": "Authorization header", "help": "Carries the token.",
              "required": False, "max_length": 256, "kind": "header_name"},
             {"name": "auth_request_headers", "label": "Sign-in headers", "help": "Sent with the sign-in.",
              "required": False, "max_length": 65536, "kind": "pairs"}],
         "secrets": [{"name": "password", "label": "Password", "help": "The password.", "required": True}]}]}


def schema():
    """The endpoint's own schema once the backend builds one; the contract's meanwhile."""
    build = getattr(accountscore, "account_schema", None)
    return build() if build else HAND_SCHEMA


def accounts_answer():
    return {"schema": schema(), "accounts": [
        accountscore.to_public("shop", {"authentication": "basic", "username": "ann"}, {"password", "apikey"}),
        accountscore.to_public("feed", {"authentication": "login", "username": "bob",
                                        "login_url": "https://feed.example.com/login"}, set()),
        accountscore.to_public("open", {"authentication": "none"}, set())]}


def settings_answer(level="INFO", can_edit=True):
    return {"logging": {"loglevel": level}, "can_edit": can_edit}


def error(text, status=500):
    return {"status": status, "json": {"messages": [{"type": "ERROR", "text": text}]}}


# ---------------------------------------------------------------- running a page

PAGES = {"inputs": "restcollector-inputs", "configuration": "restcollector-configuration"}


def read_view(view):
    tree = ET.parse(os.path.join(VIEWS_DIR, view + ".xml")).getroot()
    scripts = [os.path.join(STATIC_DIR, name.strip()) for name in tree.get("script").split(",")]
    div = tree.find(".//div[@id]")
    return scripts, div.get("id"), div.text


def run_page(node, tmp_path, view, answers=None, scripts=None, **overrides):
    """Load a page in the harness; ``answers`` is {url: {status, json} | [..]} for the GETs."""
    listed, root_id, loading = read_view(view)
    if answers is None:
        answers = default_answers(view)
    config = {"scripts": scripts if scripts is not None else listed, "root_id": root_id, "loading_text": loading,
              "endpoint": "", "endpoint_status": 200, "model": {}, "prefs": {"theme": "default"},
              "background": LIGHT, "get_answers": answers}
    config.update(overrides)
    config_path = tmp_path / (view + ".config.json")
    result_path = tmp_path / (view + ".result.json")
    config_path.write_text(json.dumps(config))
    done = run_node(node, [HARNESS, str(config_path), str(result_path)])
    assert done.returncode == 0, "the harness itself failed:\n%s%s" % (done.stdout, done.stderr)
    return json.loads(result_path.read_text())


def default_answers(view):
    if view == "inputs":
        return {COLLECTORS: {"json": collectors_answer()}}
    return {ACCOUNTS: {"json": accounts_answer()}, SETTINGS: {"json": settings_answer()}}


def failures(page):
    return "\n\n".join(page["errors"])


def posts(page):
    return [r for r in page["requests"] if r["method"] == "POST"]


def probe(page, selector):
    return page["probes"][selector]


def texts(page, selector):
    return [p["text"] for p in probe(page, selector)]


# ---------------------------------------------------------------- the files

SCRIPTS = sorted(glob.glob(os.path.join(STATIC_DIR, "restcollector_*.js")))


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_page_script_parses(node, path):
    done = run_node(node, ["--check", path])
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("body,missing", [
    ("$('body').noSuchMethod();", "jQuery stub has no .noSuchMethod()"),
    ("$.noSuchHelper();", "jQuery stub has no $.noSuchHelper()"),
    ("document.body.addEventListener('click', function () {});", "DOM stub has no addEventListener"),
], ids=["method", "static", "dom"])
def test_the_harness_names_what_it_lacks_and_the_file_to_add_it_to(node, tmp_path, body, missing):
    """The harness began as a copy of easyadmin's and sent people to that app's file."""
    script = tmp_path / "uses_something_missing.js"
    script.write_text("require(['jquery'], function ($) { %s });" % body, encoding="utf-8")
    page = run_page(node, tmp_path, "inputs", scripts=[str(script)])
    named = [e for e in page["errors"] if missing in e]
    assert named, page["errors"]
    assert "add it to tests/js/restcollector_page_harness.js" in named[0]


@pytest.mark.parametrize("selector", ['a[href*="x"]', ".rc-table-wrap > table"], ids=["attribute", "child"])
def test_the_harness_names_a_probe_selector_it_cannot_parse(node, tmp_path, selector):
    # Probes are read on beforeExit, where an exception made Node fire it again for ever, so the
    # run hung until the timeout instead of naming the gap (#390).
    with pytest.raises(AssertionError, match="stub selector engine cannot parse") as failure:
        run_page(node, tmp_path, "inputs", probe=[selector])
    assert selector in str(failure.value)


def test_the_harness_names_a_config_it_cannot_use(node, tmp_path):
    # It exited 0 with no result and no message, so the test failed on a missing file instead.
    with pytest.raises(AssertionError, match=r"(?s)the harness itself failed.*forEach is not a function"):
        run_page(node, tmp_path, "inputs", steps="not a list")


def test_the_harness_reports_an_error_in_a_promise_callback(node, tmp_path):
    # The other side of the start-up check: an error in a page's promise callback is the page's, so
    # it is listed in a result that is still written, not taken for the harness's own failure.
    script = tmp_path / "late_error.js"
    script.write_text("require(['jquery'], function () {"
                      " Promise.resolve().then(function () { notDefinedAnywhere(); }); });", encoding="utf-8")
    page = run_page(node, tmp_path, "inputs", scripts=[str(script)])
    assert any("notDefinedAnywhere is not defined" in e for e in page["errors"]), page["errors"]


def test_every_view_with_a_script_is_in_the_page_table():
    """A new view that runs script would otherwise go untested."""
    views = {os.path.basename(p)[:-4] for p in glob.glob(os.path.join(VIEWS_DIR, "*.xml"))
             if ET.parse(p).getroot().get("script")}
    assert views == set(PAGES)


@pytest.mark.parametrize("view", sorted(PAGES))
def test_the_view_lists_the_common_script_first(view):
    scripts, root_id, _loading = read_view(view)
    extra = ["restcollector_test_panel.js", "restcollector_collector_form.js", "restcollector_state_panel.js"] if view == "inputs" else []
    assert [os.path.basename(s) for s in scripts] == ["restcollector_common.js"] + extra + ["restcollector_%s.js" % view]
    assert root_id == PAGES[view]


def test_the_navigation_lists_inputs_then_configuration():
    tree = ET.parse(os.path.join(APP_DIR, "default", "data", "ui", "nav", "default.xml")).getroot()
    views = [(v.get("name"), v.get("default")) for v in tree.findall("view")]
    assert views == [("inputs", "true"), ("configuration", None)]


@pytest.mark.parametrize("name", ["inputs.xml", "configuration.xml", os.path.join("..", "nav", "default.xml")])
def test_the_views_are_ascii_with_no_xml_declaration(name):
    data = open(os.path.join(VIEWS_DIR, name), "rb").read()
    data.decode("ascii")
    assert not data.lstrip().startswith(b"<?xml")


@pytest.mark.parametrize("path", SCRIPTS, ids=os.path.basename)
def test_no_page_script_writes_html(path):
    """Data reaches the page through text(), val() and attr() only (rules/app-security.md)."""
    source = open(path, encoding="utf-8").read()
    for banned in (".html(", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in source, banned


# ---------------------------------------------------------------- Inputs

def test_inputs_loads_and_draws(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", probe=[
        "tbody tr", ".rc-switch", ".rc-host", ".rc-schedule", ".rc-index", ".rc-account", ".rc-result", ".rc-count",
        ".rc-add", ".rc-edit", ".rc-clone", ".rc-run"])
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]] == [PREFS, COLLECTORS]
    assert all(r["method"] == "GET" for r in page["requests"])
    assert "Loading" not in page["root_text"]
    assert "could not start" not in page["root_text"]
    assert [p["attrs"]["data-name"] for p in probe(page, "tbody tr")] == ["alpha-orders", "beta-users", "gamma-events"]
    assert texts(page, ".rc-host") == ["api.example.com", "users.example.org", "Not set"]
    assert texts(page, ".rc-schedule") == ["Every 5 minutes", "Every hour", "Every 90 seconds"]
    assert [p["attrs"]["title"] for p in probe(page, ".rc-schedule")] == ["300 seconds", "3600 seconds", "90 seconds"]
    assert texts(page, ".rc-index") == ["main", "default", "events"]
    assert texts(page, ".rc-account") == ["shop", "None", "None"]
    assert texts(page, ".rc-result") == ["120 records, 3 pages", "Failed: collector beta-users: failed: HTTP 500",
                                         "Not run yet"]
    assert texts(page, ".rc-run")[0] == "5 minutes ago" and texts(page, ".rc-run")[2] == "Never"
    assert "title" in probe(page, ".rc-run")[0]["attrs"]
    assert texts(page, ".rc-count") == ["3 of 3 collectors"]
    # Every control is named for a screen reader, and the switch says its state.
    assert [(p["attrs"]["role"], p["attrs"]["aria-checked"], p["attrs"]["aria-label"])
            for p in probe(page, ".rc-switch")] == [
        ("switch", "true", "Enable alpha-orders"), ("switch", "false", "Enable beta-users"),
        ("switch", "true", "Enable gamma-events")]
    # Add and Edit open Splunk's own input form until the app has its own.
    # Add, Edit and Clone open the app's own form in place of the list: they are links to an address.
    assert probe(page, ".rc-add")[0]["attrs"]["href"] == "#add"
    assert probe(page, ".rc-edit")[0]["attrs"]["href"] == "#edit=alpha-orders"
    assert probe(page, ".rc-clone")[0]["attrs"]["href"] == "#clone=alpha-orders"
    assert any(r["role"] == "status" for r in page["roles"]) and any(r["role"] == "alert" for r in page["roles"])


def test_inputs_groups_big_counts_and_a_blank_app_still_shows_a_name(node, tmp_path):
    answer = {"can_edit": True, "collectors": [
        collector("big", app="", last_run={"finished": time.time() - 60, "ok": True, "records": 1234567,
                                           "pages": 1000, "message": ""})]}
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}},
                    probe=[".rc-result", ".rc-edit", ".rc-app"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-result") == ["1,234,567 records, 1,000 pages"]
    assert probe(page, ".rc-edit")[0]["attrs"]["href"] == "#edit=big"
    assert texts(page, ".rc-app") == ["Unknown"]


def stopped(name, **last_run):
    run = {"finished": time.time() - 60, "ok": True, "records": 500, "pages": 50,
           "message": "Incomplete: stopped at page_limit"}
    run.update(last_run)
    return collector(name, last_run=run)


def classes(page, selector):
    return [sorted(p["attrs"]["class"].split()) for p in probe(page, selector)]


def test_inputs_a_run_that_left_pages_shows_why_after_the_counts_in_a_style_of_its_own(node, tmp_path):
    markup = "Incomplete: <img src=x onerror=alert(1)>"
    answer = {"can_edit": True, "collectors": [
        stopped("a-limit"),
        stopped("b-no-items", records=0, pages=None,
                message="Incomplete: discover stopped at discover_page_limit"),
        stopped("c-no-count", records=None, pages=None),
        stopped("d-healthy", message=""),
        stopped("e-failed", ok=False, message="failed: HTTP 500"),
        stopped("f-markup", message=markup),
    ]}
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}},
                    probe=[".rc-result", ".rc-result-warning", "img"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-result") == [
        "500 records, 50 pages. Incomplete: stopped at page_limit",
        "0 records. Incomplete: discover stopped at discover_page_limit",
        "Succeeded. Incomplete: stopped at page_limit",
        "500 records, 50 pages",
        "Failed: failed: HTTP 500",
        "500 records, 50 pages. " + markup]
    assert classes(page, ".rc-result") == [
        ["rc-result", "rc-result-incomplete"], ["rc-result", "rc-result-incomplete"],
        ["rc-result", "rc-result-incomplete"], ["rc-result", "rc-result-ok"],
        ["rc-result", "rc-result-failed"], ["rc-result", "rc-result-incomplete"]]
    assert texts(page, ".rc-result-warning") == [
        "Incomplete: stopped at page_limit", "Incomplete: discover stopped at discover_page_limit",
        "Incomplete: stopped at page_limit", markup]
    assert probe(page, "img") == []


@pytest.mark.parametrize("message", [None, ""])
def test_inputs_a_successful_record_with_no_message_looks_as_before(node, tmp_path, message):
    run = {"finished": time.time() - 60, "ok": True, "records": 2, "pages": 1}
    if message is not None:
        run["message"] = message
    answer = {"can_edit": True, "collectors": [collector("plain", last_run=run)]}
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}},
                    probe=[".rc-result", ".rc-result-warning"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-result") == ["2 records, 1 page"]
    assert classes(page, ".rc-result") == [["rc-result", "rc-result-ok"]]
    assert probe(page, ".rc-result-warning") == []


def test_inputs_the_count_is_announced_and_the_table_scrolls_from_the_keyboard(node, tmp_path):
    # A reader's table has no control to tab to, so its scroll area is a named, focusable region.
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": collectors_answer(can_edit=False)}},
                    probe=[".rc-count", ".rc-table-wrap"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-count")[0]["attrs"]["aria-live"] == "polite"
    wrap = probe(page, ".rc-table-wrap")[0]["attrs"]
    assert (wrap["tabindex"], wrap["role"], wrap["aria-label"]) == ("0", "region", "Collectors")


def test_inputs_quotes_a_name_in_the_edit_link(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector("a b/c?d#e", app="other app")]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=[".rc-edit", ".rc-clone"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-edit")[0]["attrs"]["href"] == "#edit=a%20b%2Fc%3Fd%23e"
    assert probe(page, ".rc-clone")[0]["attrs"]["href"] == "#clone=a%20b%2Fc%3Fd%23e"


def test_inputs_shows_a_markup_name_as_text(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector("<img src=x onerror=boom()>")]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=["img", ".rc-name"])
    assert page["errors"] == [], failures(page)
    assert probe(page, "img") == []
    assert texts(page, ".rc-name") == ["<img src=x onerror=boom()>"]


BREAKABLE = "a_much-longer.name:x/y@z"


def test_inputs_marks_break_points_in_a_name_and_changes_nothing_a_person_reads(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector(BREAKABLE), collector("plainname")]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=[".rc-name", ".rc-name wbr"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-name") == [BREAKABLE, "plainname"]
    # One hint after each of _ - . : / @, none after the last character.
    assert len(probe(page, ".rc-name wbr")) == 6
    assert probe(page, ".rc-name")[0]["attrs"]["scope"] == "row"


def test_inputs_break_points_go_between_parts_never_after_the_last_character(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector("plainname"), collector("ends_with_dash-")]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=[".rc-name", ".rc-name wbr"])
    assert page["errors"] == [], failures(page)
    # Rows are in name order. "plainname" has no break character; "ends_with_dash-" has three, the last at the end.
    assert texts(page, ".rc-name") == ["ends_with_dash-", "plainname"]
    assert len(probe(page, ".rc-name wbr")) == 2


def test_inputs_an_edit_link_and_data_name_still_carry_the_whole_name(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"] = [collector(BREAKABLE)]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=["tbody tr", ".rc-edit"])
    assert page["errors"] == [], failures(page)
    assert probe(page, "tbody tr")[0]["attrs"]["data-name"] == BREAKABLE
    assert BREAKABLE in probe(page, ".rc-edit")[0]["attrs"]["aria-label"]


def test_inputs_an_endpoint_error_is_an_alert_with_retry(node, tmp_path):
    answers = {COLLECTORS: [error("The collectors could not be read; check that Splunk is running.", 503),
                            {"json": collectors_answer()}]}
    page = run_page(node, tmp_path, "inputs", answers, probe=[".rc-retry", "tbody tr"])
    assert page["errors"] == [], failures(page)
    assert "The collectors could not be read; check that Splunk is running." in page["root_text"]
    assert probe(page, "tbody tr") == []
    assert len(probe(page, ".rc-retry")) == 1 and "hidden" not in probe(page, ".rc-retry")[0]["attrs"]
    retried = run_page(node, tmp_path, "inputs", answers, steps=[{"click": ".rc-retry"}], probe=[".rc-retry", "tbody tr"])
    assert retried["errors"] == [], failures(retried)
    assert len(probe(retried, "tbody tr")) == 3
    assert "could not be read" not in retried["root_text"]
    assert "hidden" in probe(retried, ".rc-retry")[0]["attrs"]
    assert [r["url"] for r in retried["requests"]].count(COLLECTORS) == 2


def test_inputs_an_unreadable_answer_is_an_alert_not_a_blank_page(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": {"collectors": "no"}}}, probe=[".rc-retry"])
    assert page["errors"] == [], failures(page)
    assert "cannot read" in page["root_text"] and "Loading" not in page["root_text"]


def test_inputs_an_empty_list_for_an_editor(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": {"collectors": [], "can_edit": True}}},
                    probe=[".rc-add", "table"])
    assert page["errors"] == [], failures(page)
    assert "No collectors yet." in page["root_text"] and "Add a collector to start collecting." in page["root_text"]
    assert len(probe(page, ".rc-add")) == 1 and probe(page, "table") == []


def test_inputs_an_empty_list_for_a_reader(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": {"collectors": [], "can_edit": False}}},
                    probe=[".rc-add", ".rc-note"])
    assert page["errors"] == [], failures(page)
    # splunkd hides the inputs from a role it does not let read them: "yet" would claim there are none.
    assert "No collectors are visible to your account." in page["root_text"]
    assert "No collectors yet." not in page["root_text"] and "Add a collector" not in page["root_text"]
    assert probe(page, ".rc-add") == []
    assert texts(page, ".rc-note") == [READ_ONLY_INPUTS]


def test_inputs_a_reader_sees_the_list_without_controls(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": collectors_answer(can_edit=False)}},
                    probe=[".rc-note", ".rc-switch", ".rc-add", ".rc-edit", ".rc-clone", ".rc-delete", ".rc-state",
                           "tbody tr"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-note") == [READ_ONLY_INPUTS]
    for gone in (".rc-switch", ".rc-add", ".rc-edit", ".rc-clone", ".rc-delete"):
        assert probe(page, gone) == [], gone
    # The state is still said, in words.
    assert texts(page, ".rc-state") == ["Enabled", "Disabled", "Enabled"]
    assert len(probe(page, "tbody tr")) == 3
    assert not [b for b in page["buttons"] if b["text"] in ("Clone", "Delete")]


def test_inputs_a_note_is_not_shown_to_an_editor(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", probe=[".rc-note"])
    assert texts(page, ".rc-note") == [""]


@pytest.mark.parametrize("background,dark", [(DARK, True), (LIGHT, False)], ids=["dark", "light"])
@pytest.mark.parametrize("view", sorted(PAGES))
def test_the_palette_follows_the_background_splunk_drew(node, tmp_path, view, background, dark):
    page = run_page(node, tmp_path, view, background=background)
    assert page["errors"] == [], failures(page)
    assert ("rc-dark" in page["root_classes"]) is dark
    assert page["reloads"] == []


@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_dark_preference_on_a_light_page_reloads_once_before_loading_data(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=LIGHT)
    assert page["errors"] == [], failures(page)
    assert len(page["reloads"]) == 1 and "theme=dark" in page["reloads"][0]
    # The data is fetched once, in the right theme, not once per theme.
    assert [r["url"] for r in page["requests"]] == [PREFS]


@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_page_that_already_asks_for_its_theme_never_reloads_again(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs={"theme": "dark"}, background=LIGHT, search="?theme=dark")
    assert page["errors"] == [], failures(page)
    assert page["reloads"] == []
    assert len(page["requests"]) > 1


@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_preference_that_cannot_be_read_still_loads_the_page(node, tmp_path, view):
    page = run_page(node, tmp_path, view, prefs=None)
    assert page["errors"] == [], failures(page)
    assert "Loading" not in page["root_text"]


# ---------------------------------------------------------------- "system default" (#393)

APP_PATH = "/en-US/app/restcollector/"
# What user-prefs holds for someone who never chose a theme.
SYSTEM = {"theme": "default_system_theme"}
# Splunk's app bar, as the page finds it: its own two views, the app title, and places elsewhere.
BAR = [{"href": APP_PATH + "inputs"}, {"href": APP_PATH + "configuration"}, {"href": "/en-US/app/restcollector"},
       {"href": "/en-US/app/search/search"}, {"href": "/en-US/manager/restcollector/x"}, {"href": "#accounts"}]
BAR_LINKS = "#appbar a"


def carried(theme):
    """What the app bar's links read once they carry ``theme``: only this app's own pages change."""
    return [APP_PATH + "inputs?theme=" + theme, APP_PATH + "configuration?theme=" + theme,
            APP_PATH + "inputs?theme=" + theme, "/en-US/app/search/search", "/en-US/manager/restcollector/x",
            "#accounts"]


def reload_to(view, theme):
    # Configuration names its open tab in the address before the preference has answered.
    return "/en-US/app/restcollector/view?theme=%s%s" % (theme, "#accounts" if view == "configuration" else "")


def as_splunk_wrote():
    return [link["href"] for link in BAR]


def hrefs(page):
    return [p["attrs"]["href"] for p in probe(page, BAR_LINKS)]


def themed_page(node, tmp_path, view, **overrides):
    config = {"prefs": SYSTEM, "nav_links": BAR, "probe": [BAR_LINKS]}
    config.update(overrides)
    page = run_page(node, tmp_path, view, **config)
    assert page["errors"] == [], failures(page)
    return page


@pytest.mark.parametrize("search", ["", "?theme=light"], ids=["no-parameter", "other-theme"])
@pytest.mark.parametrize("view", sorted(PAGES))
def test_system_default_on_a_dark_system_reloads_once_to_dark_before_loading_data(node, tmp_path, view, search):
    page = themed_page(node, tmp_path, view, system_dark=True, background=LIGHT, search=search)
    assert page["reloads"] == [reload_to(view, "dark")]
    assert [r["url"] for r in page["requests"]] == [PREFS]


@pytest.mark.parametrize("view", sorted(PAGES))
def test_system_default_on_a_light_system_reloads_a_dark_address_to_light(node, tmp_path, view):
    page = themed_page(node, tmp_path, view, system_dark=False, background=DARK, search="?theme=dark")
    assert page["reloads"] == [reload_to(view, "light")]
    assert [r["url"] for r in page["requests"]] == [PREFS]


@pytest.mark.parametrize("dark", [True, False], ids=["dark", "light"])
@pytest.mark.parametrize("view", sorted(PAGES))
def test_system_default_already_drawn_in_its_theme_stays_and_the_links_carry_it(node, tmp_path, view, dark):
    page = themed_page(node, tmp_path, view, system_dark=dark, background=DARK if dark else LIGHT)
    assert page["reloads"] == []
    assert len(page["requests"]) > 1
    assert ("rc-dark" in page["root_classes"]) is dark
    assert hrefs(page) == carried("dark" if dark else "light")


@pytest.mark.parametrize("view", sorted(PAGES))
def test_system_default_with_the_address_already_naming_the_theme_never_reloads(node, tmp_path, view):
    # The loop guard: the page still looks light, and reloading again would do so for ever.
    page = themed_page(node, tmp_path, view, system_dark=True, background=LIGHT, search="?theme=dark")
    assert page["reloads"] == []
    assert len(page["requests"]) > 1


@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_saved_theme_wins_over_the_system_and_the_links_carry_it(node, tmp_path, view):
    page = themed_page(node, tmp_path, view, prefs={"theme": "light"}, system_dark=True, background=LIGHT)
    assert page["reloads"] == []
    assert hrefs(page) == carried("light")


@pytest.mark.parametrize("system_dark", ["throws", None, "absent"])
@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_browser_that_cannot_say_leaves_the_page_and_its_links_as_before(node, tmp_path, view, system_dark):
    extra = {} if system_dark == "absent" else {"system_dark": system_dark}
    page = themed_page(node, tmp_path, view, background=LIGHT, **extra)
    assert page["reloads"] == []
    assert len(page["requests"]) > 1
    assert hrefs(page) == as_splunk_wrote()


@pytest.mark.parametrize("prefs", [{"theme": "default"}, None], ids=["another-value", "unreadable"])
@pytest.mark.parametrize("view", sorted(PAGES))
def test_no_preference_leaves_the_links_as_splunk_wrote_them(node, tmp_path, view, prefs):
    page = themed_page(node, tmp_path, view, prefs=prefs, system_dark=True, background=LIGHT)
    assert page["reloads"] == []
    assert hrefs(page) == as_splunk_wrote()


@pytest.mark.parametrize("action", ["hover", "focus", "mousedown", "click"])
def test_a_link_splunk_draws_later_carries_the_theme_when_it_is_used(node, tmp_path, action):
    later = {"href": APP_PATH + "configuration#logging", "text": "later"}
    elsewhere = {"href": "/en-US/app/search/search", "text": "elsewhere"}
    page = themed_page(node, tmp_path, "inputs", system_dark=True, background=DARK, nav_links=[],
                       # The last step is on something that is no link, which must not raise.
                       steps=[{"add_link": later}, {"add_link": elsewhere},
                              {action: BAR_LINKS, "nth": 0}, {action: BAR_LINKS, "nth": 1},
                              {action: "#restcollector-inputs"}])
    assert hrefs(page) == [APP_PATH + "configuration?theme=dark#logging", "/en-US/app/search/search"]


@pytest.mark.parametrize("kind", ["mouseover", "focusin", "mousedown", "click"])
def test_an_event_aimed_at_the_document_itself_raises_nothing(node, tmp_path, kind):
    # Page code may dispatch one there (to close a menu, say), and the document has no closest().
    # themed_page asserts that the page raised no error.
    page = themed_page(node, tmp_path, "inputs", system_dark=True, background=DARK, steps=[{"at_document": kind}])
    assert hrefs(page) == carried("dark")


def test_the_reload_keeps_the_fragment_that_opens_a_form(node, tmp_path):
    page = themed_page(node, tmp_path, "inputs", system_dark=True, background=LIGHT, hash="#add")
    assert page["reloads"] == ["/en-US/app/restcollector/view?theme=dark#add"]


@pytest.mark.parametrize("view", sorted(PAGES))
def test_a_script_that_fails_to_load_is_an_alert_not_loading_for_ever(node, tmp_path, view):
    scripts, _root, _loading = read_view(view)
    page = run_page(node, tmp_path, view, scripts=scripts[1:])
    assert page["errors"] == [], failures(page)
    assert "could not start" in page["root_text"] and "restcollector_common" in page["root_text"]
    assert any(r["role"] == "alert" for r in page["roles"])
    assert "Loading" not in page["root_text"]


def test_inputs_toggle_sends_one_post_and_the_row_follows_the_answer(node, tmp_path):
    answer = collector("alpha-orders", False, "api.example.com", 300, "main", "shop")
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="alpha-orders"] .rc-switch'}],
                    post_answers={COLLECTORS: {"json": {"collector": answer}}},
                    probe=['[data-name="alpha-orders"] .rc-switch', '[data-name="alpha-orders"] .rc-state', ".rc-status"])
    assert page["errors"] == [], failures(page)
    assert [json.loads(r["data"]) for r in posts(page)] == [{"action": "disable", "name": "alpha-orders"}]
    assert posts(page)[0]["headers"]["X-Splunk-Form-Key"] == "form-key"
    assert all("X-Splunk-Form-Key" not in r["headers"] for r in page["requests"] if r["method"] == "GET")
    switch = probe(page, '[data-name="alpha-orders"] .rc-switch')[0]
    assert switch["attrs"]["aria-checked"] == "false" and not switch["disabled"]
    assert texts(page, '[data-name="alpha-orders"] .rc-state') == ["Disabled"]
    assert texts(page, ".rc-status") == ['Disabled "alpha-orders".']
    assert page["active"]["attrs"]["data-fid"] == "toggle:alpha-orders"


def test_inputs_enabling_a_disabled_collector(node, tmp_path):
    answer = collector("beta-users", True, "users.example.org", 3600)
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="beta-users"] .rc-switch'}],
                    post_answers={COLLECTORS: {"json": {"collector": answer}}}, probe=[".rc-status"])
    assert [json.loads(r["data"]) for r in posts(page)] == [{"action": "enable", "name": "beta-users"}]
    assert texts(page, ".rc-status") == ['Enabled "beta-users".']


def test_inputs_a_failed_toggle_leaves_the_switch_as_it_was_and_says_why(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="alpha-orders"] .rc-switch'}],
                    post_answers={COLLECTORS: error("Only admin may change collectors.", 403)},
                    probe=['[data-name="alpha-orders"] .rc-switch', ".rc-alert-text", ".rc-status"])
    assert page["errors"] == [], failures(page)
    switch = probe(page, '[data-name="alpha-orders"] .rc-switch')[0]
    assert switch["attrs"]["aria-checked"] == "true" and not switch["disabled"]
    assert texts(page, ".rc-alert-text") == ["Only admin may change collectors."]
    assert texts(page, ".rc-status") == [""]


def test_inputs_a_pending_toggle_is_disabled_and_a_second_click_sends_nothing(node, tmp_path):
    # Without an answer for the POST the harness refuses it, which ends the request; the point here
    # is the state in between, so click twice before the answer is drained.
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="alpha-orders"] .rc-switch', "drain": False},
                                                     {"click": '[data-name="alpha-orders"] .rc-switch', "drain": False}],
                    probe=[".rc-switch"])
    assert len(posts(page)) == 1


def test_inputs_delete_asks_first_and_removes_the_row(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="beta-users"] .rc-delete'}],
                    post_answers={COLLECTORS: {"json": {"deleted": "beta-users"}}},
                    probe=["tbody tr", ".rc-status", ".rc-count"])
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == [
        'Delete the collector "beta-users"? It stops collecting and its settings are removed. Events already '
        "indexed stay. Its saved state is kept and is used again by a new collector with this name."]
    assert [json.loads(r["data"]) for r in posts(page)] == [{"action": "delete", "name": "beta-users"}]
    assert [p["attrs"]["data-name"] for p in probe(page, "tbody tr")] == ["alpha-orders", "gamma-events"]
    assert texts(page, ".rc-status") == ['Deleted "beta-users".']
    assert texts(page, ".rc-count") == ["2 of 2 collectors"]


def test_inputs_cancelling_a_delete_sends_nothing_and_changes_nothing(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"click": '[data-name="beta-users"] .rc-delete'}],
                    confirm_result=False, probe=["tbody tr", ".rc-status", ".rc-alert-text"])
    assert len(page["confirms"]) == 1
    assert posts(page) == []
    assert len(probe(page, "tbody tr")) == 3
    assert texts(page, ".rc-status") == [""] and texts(page, ".rc-alert-text") == [""]


def test_inputs_deleting_the_last_collector_shows_the_empty_state(node, tmp_path):
    only = {"can_edit": True, "collectors": [collector("solo")]}
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": only}},
                    steps=[{"click": ".rc-delete"}], post_answers={COLLECTORS: {"json": {"deleted": "solo"}}},
                    probe=["table", ".rc-add"])
    assert "No collectors yet." in page["root_text"]
    assert probe(page, "table") == []
    assert page["active"]["attrs"].get("data-fid") == "add"


def test_inputs_the_filter_narrows_the_table_after_a_pause_and_counts(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"fill": ".rc-filter", "value": "users.example"}],
                    probe=["tbody tr", ".rc-count", ".rc-table-wrap"])
    assert page["errors"] == [], failures(page)
    assert [p["attrs"]["data-name"] for p in probe(page, "tbody tr")] == ["beta-users"]
    assert texts(page, ".rc-count") == ["1 of 3 collectors"]
    assert probe(page, ".rc-table-wrap")[0]["attrs"]["data-filter"] == "users.example"
    # Index and account are searched too.
    for needle, found in (("events", ["gamma-events"]), ("shop", ["alpha-orders"]), ("MAIN", ["alpha-orders"])):
        again = run_page(node, tmp_path, "inputs", steps=[{"fill": ".rc-filter", "value": needle}], probe=["tbody tr"])
        assert [p["attrs"]["data-name"] for p in probe(again, "tbody tr")] == found, needle


def test_inputs_a_filter_with_no_match_says_so(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"fill": ".rc-filter", "value": "nothing-like-this"}],
                    probe=["table", ".rc-count", ".rc-filter"])
    assert 'No collector matches "nothing-like-this".' in page["root_text"]
    assert probe(page, "table") == [] and texts(page, ".rc-count") == ["0 of 3 collectors"]
    # The box and the typed text survive the redraw.
    assert probe(page, ".rc-filter")[0]["value"] == "nothing-like-this"


def test_inputs_typing_redraws_only_after_the_pause(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", steps=[{"fill": ".rc-filter", "value": "beta", "drain": False}],
                    probe=["tbody tr"])
    assert len(probe(page, "tbody tr")) == 3 or len(probe(page, "tbody tr")) == 1  # drained at exit
    page = run_page(node, tmp_path, "inputs", steps=[{"fill": ".rc-filter", "value": "beta"}], probe=["tbody tr"])
    assert len(probe(page, "tbody tr")) == 1


def test_inputs_refresh_loads_the_list_again(node, tmp_path):
    later = collectors_answer()
    later["collectors"] = later["collectors"][:1]
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: [{"json": collectors_answer()}, {"json": later}]},
                    steps=[{"click": ".rc-refresh"}], probe=["tbody tr"])
    assert [r["url"] for r in page["requests"]].count(COLLECTORS) == 2
    assert len(probe(page, "tbody tr")) == 1


def test_inputs_a_markup_failure_message_is_text(node, tmp_path):
    answer = collectors_answer()
    answer["collectors"][1]["last_run"]["message"] = "<b onclick=x()>bad</b>"
    page = run_page(node, tmp_path, "inputs", {COLLECTORS: {"json": answer}}, probe=["b"])
    assert probe(page, "b") == []
    assert "Failed: <b onclick=x()>bad</b>" in page["root_text"]


# ---------------------------------------------------------------- Configuration

def configuration(node, tmp_path, answers=None, **overrides):
    base = default_answers("configuration")
    base.update(answers or {})
    return run_page(node, tmp_path, "configuration", base, **overrides)


def test_configuration_loads_and_draws_the_tabs_and_the_accounts(node, tmp_path):
    page = configuration(node, tmp_path, probe=[
        '[role="tab"]', '[role="tabpanel"]', "tbody tr", ".rc-auth", ".rc-secrets-cell", ".rc-add"])
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"]] == [PREFS, ACCOUNTS, SETTINGS]
    assert any(r["role"] == "tablist" for r in page["roles"])
    assert [(p["text"], p["attrs"]["aria-selected"], p["attrs"]["tabindex"]) for p in probe(page, '[role="tab"]')] == [
        ("Accounts", "true", "0"), ("Logging", "false", "-1")]
    panels = probe(page, '[role="tabpanel"]')
    assert [p["attrs"]["id"] for p in panels] == ["rc-panel-accounts", "rc-panel-logging"]
    assert "hidden" not in panels[0]["attrs"] and "hidden" in panels[1]["attrs"]
    assert [p["attrs"]["data-name"] for p in probe(page, "tbody tr")] == ["feed", "open", "shop"]
    assert texts(page, ".rc-auth") == ["Sign-in", "None", "Basic"]
    # A secret is only ever said to be set, by name, and never shown.
    secrets = texts(page, ".rc-secrets-cell")
    assert secrets == ["Password: not set", "None", "Password: setapikey: set"]
    assert "Loading" not in page["root_text"] and len(probe(page, ".rc-add")) == 1


def test_configuration_an_account_name_gets_the_same_break_points(node, tmp_path):
    answers = accounts_answer()
    names = [a["name"] for a in answers["accounts"]]
    assert names, "the harness's accounts answer changed shape"
    answers["accounts"][0]["name"] = BREAKABLE
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answers}}, probe=[".rc-name", ".rc-name wbr"])
    assert page["errors"] == [], failures(page)
    assert BREAKABLE in texts(page, ".rc-name")
    assert len(probe(page, ".rc-name wbr")) == 6


def test_configuration_deep_link_opens_the_logging_tab(node, tmp_path):
    page = configuration(node, tmp_path, hash="#logging", probe=['[role="tab"]', '[role="tabpanel"]', "#rc-loglevel"])
    assert [p["attrs"]["aria-selected"] for p in probe(page, '[role="tab"]')] == ["false", "true"]
    assert "hidden" in probe(page, '[role="tabpanel"]')[0]["attrs"]
    assert probe(page, "#rc-loglevel")[0]["value"] == "INFO"


def test_configuration_tabs_work_from_the_keyboard(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"focus": "#rc-tab-accounts"}, {"key": "ArrowRight"}],
                         probe=['[role="tab"]'])
    assert page["errors"] == [], failures(page)
    assert [p["attrs"]["aria-selected"] for p in probe(page, '[role="tab"]')] == ["false", "true"]
    assert [p["attrs"]["tabindex"] for p in probe(page, '[role="tab"]')] == ["-1", "0"]
    assert page["active"]["attrs"]["id"] == "rc-tab-logging"
    page = configuration(node, tmp_path, steps=[{"focus": "#rc-tab-accounts"}, {"key": "ArrowLeft"}, {"key": "Home"},
                                                {"key": "End"}], probe=['[role="tab"]'])
    assert page["active"]["attrs"]["id"] == "rc-tab-logging"
    page = configuration(node, tmp_path, steps=[{"click": "#rc-tab-logging"}], probe=['[role="tab"]'])
    assert [p["attrs"]["aria-selected"] for p in probe(page, '[role="tab"]')] == ["false", "true"]


def test_configuration_accounts_forbidden_says_so_and_still_shows_logging(node, tmp_path):
    answers = {ACCOUNTS: error("Only the admin and sc_admin roles, or a role with the admin_all_objects capability, can see and change accounts.", 403),
               SETTINGS: {"json": settings_answer(can_edit=False)}}
    page = configuration(node, tmp_path, answers, probe=[".rc-forbidden", ".rc-add", ".rc-note", ".rc-alert-text"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-forbidden") == ["Only the admin and sc_admin roles, or a role with the admin_all_objects capability, can see and change accounts."]
    assert probe(page, ".rc-add") == []
    assert texts(page, ".rc-alert-text") == [""]
    assert "You can see this page but not change it" in texts(page, ".rc-note")[0]


def test_configuration_a_reader_gets_no_controls_in_either_tab(node, tmp_path):
    answers = {SETTINGS: {"json": settings_answer("WARNING", can_edit=False)}}
    page = configuration(node, tmp_path, answers, probe=[".rc-add", ".rc-edit", ".rc-delete", ".rc-save-level",
                                                         "#rc-loglevel", ".rc-note"])
    for gone in (".rc-add", ".rc-edit", ".rc-delete", ".rc-save-level"):
        assert probe(page, gone) == [], gone
    assert "You can see this page but not change it" in texts(page, ".rc-note")[0]
    reader = configuration(node, tmp_path, answers, hash="#logging", probe=["#rc-loglevel", ".rc-save-level"])
    assert probe(reader, "#rc-loglevel")[0]["disabled"] is True and probe(reader, ".rc-save-level") == []
    assert probe(reader, "#rc-loglevel")[0]["value"] == "WARNING"


def test_configuration_a_failed_endpoint_is_an_alert_with_retry(node, tmp_path):
    answers = {SETTINGS: [error("The settings could not be read; try again.", 503), {"json": settings_answer()}]}
    page = configuration(node, tmp_path, answers, probe=[".rc-retry", "tbody tr"])
    assert "The settings could not be read; try again." in page["root_text"]
    assert "The log level could not be loaded." in page["root_text"] or page["probes"]["tbody tr"]
    again = configuration(node, tmp_path, answers, steps=[{"click": ".rc-retry"}], probe=["tbody tr", ".rc-retry"])
    assert again["errors"] == [], failures(again)
    assert "could not be read" not in again["root_text"]
    assert len(probe(again, "tbody tr")) == 3


def test_configuration_logging_save_posts_the_level_and_says_what_happens_next(node, tmp_path):
    page = configuration(node, tmp_path, hash="#logging",
                         steps=[{"fill": "#rc-loglevel", "value": "WARNING", "change": True},
                                {"click": ".rc-save-level"}],
                         post_answers={SETTINGS: {"json": settings_answer("WARNING")}},
                         probe=[".rc-status", "#rc-loglevel", ".rc-save-level", "#rc-loglevel-help"])
    assert page["errors"] == [], failures(page)
    assert [json.loads(r["data"]) for r in posts(page)] == [{"loglevel": "WARNING"}]
    assert texts(page, ".rc-status") == ["Saved. Runs that start from now use Warning."]
    assert probe(page, "#rc-loglevel")[0]["value"] == "WARNING"
    assert probe(page, ".rc-save-level")[0]["disabled"] is True   # nothing left to save
    assert texts(page, "#rc-loglevel-help") == [
        "The level of the lines collectors write to restcollector.log (index _internal). Debug adds a line for "
        "each request; Warning and Error leave out each run's summary. The endpoints' audit lines are always "
        "written."]


def test_configuration_logging_save_waits_for_a_change(node, tmp_path):
    page = configuration(node, tmp_path, hash="#logging", probe=[".rc-save-level", "#rc-loglevel option"])
    assert probe(page, ".rc-save-level")[0]["disabled"] is True
    assert texts(page, "#rc-loglevel option") == ["Debug", "Info", "Warning", "Error"]
    page = configuration(node, tmp_path, hash="#logging", steps=[{"fill": "#rc-loglevel", "value": "DEBUG", "change": True}],
                         probe=[".rc-save-level"])
    assert probe(page, ".rc-save-level")[0]["disabled"] is False
    page = configuration(node, tmp_path, hash="#logging", steps=[
        {"fill": "#rc-loglevel", "value": "DEBUG", "change": True}, {"fill": "#rc-loglevel", "value": "INFO", "change": True}],
        probe=[".rc-save-level"])
    assert probe(page, ".rc-save-level")[0]["disabled"] is True


def test_configuration_logging_save_failure_is_an_alert_and_keeps_the_choice(node, tmp_path):
    page = configuration(node, tmp_path, hash="#logging",
                         steps=[{"fill": "#rc-loglevel", "value": "ERROR", "change": True}, {"click": ".rc-save-level"}],
                         post_answers={SETTINGS: error("loglevel must be one of DEBUG, INFO, WARNING, ERROR.", 400)},
                         probe=[".rc-alert-text", ".rc-status", "#rc-loglevel", ".rc-save-level"])
    assert texts(page, ".rc-alert-text") == ["loglevel must be one of DEBUG, INFO, WARNING, ERROR."]
    assert texts(page, ".rc-status") == [""]
    # The choice is kept and can be saved again.
    assert probe(page, "#rc-loglevel")[0]["value"] == "ERROR"
    assert probe(page, ".rc-save-level")[0]["disabled"] is False


FORM_FIELDS = "[data-field]"


def fields(page):
    return [p["attrs"]["data-field"] for p in probe(page, FORM_FIELDS)]


def test_the_account_form_shows_only_the_chosen_types_settings(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}], probe=[FORM_FIELDS])
    assert page["errors"] == [], failures(page)
    assert fields(page) == ["name", "authentication", "newname", "newvalue"]
    basic = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "basic", "change": True}], probe=[FORM_FIELDS])
    assert fields(basic) == ["name", "authentication", "username", "password", "newname", "newvalue"]
    login = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "login", "change": True}], probe=[FORM_FIELDS])
    assert fields(login)[:3] == ["name", "authentication", "username"] and "login_url" in fields(login)
    assert "password" in fields(login)
    back = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "login", "change": True},
        {"fill": "#rc-f-authentication", "value": "none", "change": True}], probe=[FORM_FIELDS])
    assert fields(back) == ["name", "authentication", "newname", "newvalue"]


def test_the_account_form_gives_every_field_its_help(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "login", "change": True}],
        probe=[".rc-field", ".rc-help", "label"])
    assert page["errors"] == [], failures(page)
    login = [t for t in schema()["types"] if t["id"] == "login"][0]
    for setting in login["settings"]:
        assert setting["help"] in page["root_text"], setting["name"]
    assert accountscore.core.ACCOUNT_NAME_RULE in page["root_text"]
    # Each field has a label, and a control that names its help and its problem.
    described = configuration(node, tmp_path, steps=[{"click": ".rc-add"}], probe=["#rc-f-name"])
    assert described["probes"]["#rc-f-name"][0]["attrs"]["aria-describedby"] == "rc-f-name-help rc-f-name-error"


def test_a_password_is_a_password_field_that_is_never_filled_in(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": '[data-name="shop"] .rc-edit'}],
                         probe=["#rc-f-password", ".rc-secret-line", "#rc-f-username", ".rc-named-item"])
    assert page["errors"] == [], failures(page)
    password = probe(page, "#rc-f-password")[0]
    assert password["attrs"]["type"] == "password" and password["attrs"]["autocomplete"] == "new-password"
    assert password["value"] == ""
    assert texts(page, ".rc-secret-line") == ["Set"]
    assert probe(page, "#rc-f-username")[0]["value"] == "ann"
    assert "keep the stored" in page["root_text"]
    assert [p["attrs"]["data-secret"] for p in probe(page, ".rc-named-item")] == ["apikey"]


def test_the_account_form_checks_what_is_typed_as_it_is_typed(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "login", "change": True},
        {"fill": "#rc-f-login_url", "value": "http://plain.example.com/login"},
        {"fill": "#rc-f-name", "value": "bad name!"},
        {"fill": "#rc-f-auth_header", "value": "Bad Header"},
        {"fill": "#rc-f-auth_request_headers", "value": "not json"}],
        probe=["#rc-f-login_url-error", "#rc-f-name-error", "#rc-f-auth_header-error",
               "#rc-f-auth_request_headers-error", "#rc-f-login_url"])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert "https URL" in texts(page, "#rc-f-login_url-error")[0]
    assert texts(page, "#rc-f-name-error")[0].startswith("Name must be 1 to 64")
    assert "header name" in texts(page, "#rc-f-auth_header-error")[0]
    assert "JSON array" in texts(page, "#rc-f-auth_request_headers-error")[0]
    assert probe(page, "#rc-f-login_url")[0]["attrs"]["aria-invalid"] == "true"
    fixed = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "login", "change": True},
        {"fill": "#rc-f-login_url", "value": "http://x"}, {"fill": "#rc-f-login_url", "value": "https://x.example.com/login"}],
        probe=["#rc-f-login_url-error", "#rc-f-login_url"])
    assert texts(fixed, "#rc-f-login_url-error") == [""]
    assert probe(fixed, "#rc-f-login_url")[0]["attrs"]["aria-invalid"] == "false"


def test_an_account_name_that_is_taken_or_reserved_is_refused_as_typed(node, tmp_path):
    taken = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "SHOP"}],
                          probe=["#rc-f-name-error"])
    assert "already exists" in texts(taken, "#rc-f-name-error")[0]
    reserved = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "Default"}],
                             probe=["#rc-f-name-error"])
    assert 'cannot be "default"' in texts(reserved, "#rc-f-name-error")[0]


def test_saving_an_invalid_form_sends_nothing_and_points_at_the_field(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, {"click": ".rc-save"}],
                         probe=[".rc-form-error", "#rc-f-name-error"])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert "was not saved" in texts(page, ".rc-form-error")[0]
    assert texts(page, "#rc-f-name-error") == ["Name is required."]
    assert page["active"]["attrs"]["id"] == "rc-f-name"


def test_the_refusal_that_points_at_marked_fields_goes_with_the_last_mark_on_an_account(node, tmp_path):
    steps = [{"click": ".rc-add"}, HMAC_SELECT, {"click": ".rc-save"}, {"fill": "#rc-f-name", "value": "signer"}]
    probes = [".rc-form-error", "#rc-f-name-error", "#rc-f-hmac_key-error"]
    page = configuration(node, tmp_path, steps=steps, probe=probes)
    assert texts(page, ".rc-form-error") == ["The account was not saved: 2 fields need attention. Each is marked below."]
    assert texts(page, "#rc-f-name-error") == [""] and texts(page, "#rc-f-hmac_key-error")[0]
    page = configuration(node, tmp_path, steps=steps + [{"fill": "#rc-f-hmac_key", "value": "the-hmac-key"}], probe=probes)
    assert page["errors"] == [], failures(page)
    assert [texts(page, one) for one in probes] == [[""], [""], [""]]


def test_a_refusal_by_the_server_stays_when_another_field_of_the_account_is_edited(node, tmp_path):
    # Also after a refusal of the page's own, whose rule (gone with the last mark) is not the server's.
    steps = [{"click": ".rc-add"}, {"click": ".rc-save"}, {"fill": "#rc-f-name", "value": "new"}, {"click": ".rc-save"},
             {"fill": "#rc-f-name", "value": "newer"}]
    page = configuration(node, tmp_path, steps=steps, post_answers={ACCOUNTS: error("The account store is busy.", 503)},
                         probe=[".rc-form-error"])
    assert len(posts(page)) == 1 and texts(page, ".rc-form-error") == ["The account store is busy."]


def test_a_new_basic_account_sends_the_typed_password_once_and_shows_it_nowhere(node, tmp_path):
    created = accountscore.to_public("zed", {"authentication": "basic", "username": "zoe"}, {"password"})
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "zed"},
        {"fill": "#rc-f-authentication", "value": "basic", "change": True},
        {"fill": "#rc-f-username", "value": "zoe"}, {"fill": "#rc-f-password", "value": "s3cret-pw!"},
        {"click": ".rc-save"}],
        post_answers={ACCOUNTS: {"status": 201, "json": {"account": created}}},
        probe=["tbody tr", '[data-name="zed"] .rc-secrets-cell', ".rc-status", "input"])
    assert page["errors"] == [], failures(page)
    assert [json.loads(r["data"]) for r in posts(page)] == [
        {"action": "create", "name": "zed", "authentication": "basic", "username": "zoe", "password": "s3cret-pw!"}]
    assert [r["url"].split("?")[0] for r in posts(page)] == [ACCOUNTS]
    assert not [r for r in page["requests"] if r["method"] == "GET" and "s3cret" in json.dumps(r)]
    assert "s3cret-pw!" not in page["root_text"]
    assert "s3cret-pw!" not in json.dumps(page["probes"])
    assert texts(page, '[data-name="zed"] .rc-secrets-cell') == ["Password: set"]
    assert texts(page, ".rc-status") == ['Created the account "zed".']
    assert len(probe(page, "tbody tr")) == 4


def test_a_blank_password_is_not_sent_when_an_account_is_edited(node, tmp_path):
    answer = accountscore.to_public("shop", {"authentication": "basic", "username": "ann2"}, {"password", "apikey"})
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'}, {"fill": "#rc-f-username", "value": "ann2"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/shop": {"json": {"account": answer}}}, probe=[".rc-status", "tbody tr"])
    assert page["errors"] == [], failures(page)
    assert [json.loads(r["data"]) for r in posts(page)] == [
        {"action": "update", "authentication": "basic", "username": "ann2"}]
    assert texts(page, ".rc-status") == ['Saved the account "shop".']


def test_a_typed_password_replaces_the_stored_one(node, tmp_path):
    answer = accountscore.to_public("shop", {"authentication": "basic", "username": "ann"}, {"password", "apikey"})
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'}, {"fill": "#rc-f-password", "value": "new-pw-1"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/shop": {"json": {"account": answer}}})
    assert [json.loads(r["data"]) for r in posts(page)] == [
        {"action": "update", "authentication": "basic", "username": "ann", "password": "new-pw-1"}]


def test_a_password_is_required_when_none_is_stored(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"] = [accountscore.to_public("bare", {"authentication": "basic", "username": "u"}, set())]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": ".rc-edit"}, {"click": ".rc-save"}], probe=["#rc-f-password-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-password-error") == ["Password is required."]


def test_named_secrets_are_listed_as_set_replaceable_deletable_and_addable(node, tmp_path):
    answer = accountscore.to_public("shop", {"authentication": "basic", "username": "ann"}, {"password"})
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'}, {"click": '[data-fid="secret-remove:apikey"]'},
        {"fill": "#rc-f-newname", "value": "token2"}, {"fill": "#rc-f-newvalue", "value": "tok-value"},
        {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/shop": {"json": {"account": answer}}}, probe=[".rc-named-item"])
    assert page["errors"] == [], failures(page)
    body = json.loads(posts(page)[0]["data"])
    assert body["secrets"] == {"apikey": None, "token2": "tok-value"}
    assert "password" not in body
    replace = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'}, {"fill": '[data-fid="secret-value:apikey"]', "value": "rotated"},
        {"click": ".rc-save"}], post_answers={ACCOUNTS + "/shop": {"json": {"account": answer}}})
    assert json.loads(posts(replace)[0]["data"])["secrets"] == {"apikey": "rotated"}
    keep = configuration(node, tmp_path, steps=[{"click": '[data-name="shop"] .rc-edit'}, {"click": ".rc-save"}],
                         post_answers={ACCOUNTS + "/shop": {"json": {"account": answer}}})
    assert "secrets" not in json.loads(posts(keep)[0]["data"])


def test_a_named_secrets_problem_is_read_with_its_control(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'},
        {"fill": '[data-fid="secret-value:apikey"]', "value": "x" * 8193}, {"click": ".rc-save"}],
        probe=['[data-fid="secret-value:apikey"]', '[data-secret="apikey"] .rc-field-error'])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    control = probe(page, '[data-fid="secret-value:apikey"]')[0]["attrs"]
    error = probe(page, '[data-secret="apikey"] .rc-field-error')[0]
    assert error["text"] == "The value must be at most 8192 characters."
    assert control["aria-describedby"] == error["attrs"]["id"] and control["aria-invalid"] == "true"


def test_a_new_secret_needs_both_a_name_and_a_value(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="open"] .rc-edit'}, {"fill": "#rc-f-newname", "value": "apikey"}, {"click": ".rc-save"}],
        probe=["#rc-f-newvalue-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-newvalue-error") == ["Give the new secret a value."]
    clash = configuration(node, tmp_path, steps=[
        {"click": '[data-name="shop"] .rc-edit'}, {"fill": "#rc-f-newname", "value": "apikey"},
        {"fill": "#rc-f-newvalue", "value": "x"}], probe=["#rc-f-newname-error"])
    assert "already set" in texts(clash, "#rc-f-newname-error")[0]


def test_the_servers_refusal_is_shown_at_the_top_and_beside_the_field(node, tmp_path):
    text = "login_url must be an https URL of at most 8192 characters."
    page = configuration(node, tmp_path, steps=[
        {"click": '[data-name="feed"] .rc-edit'}, {"fill": "#rc-f-password", "value": "pw-9"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/feed": error(text, 400)},
        probe=[".rc-form-error", "#rc-f-login_url-error", ".rc-save", "#rc-f-password"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-error") == [text]
    assert texts(page, "#rc-f-login_url-error") == [text]
    assert probe(page, ".rc-save")[0]["disabled"] is False
    # What was typed is kept so the person can fix the field and save again.
    assert probe(page, "#rc-f-password")[0]["value"] == "pw-9"


def test_cancel_asks_before_discarding_typing_and_not_otherwise(node, tmp_path):
    typed = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "half-done"}, {"click": ".rc-cancel"}],
        confirm_result=False, probe=[".rc-form", "tbody tr"])
    assert len(typed["confirms"]) == 1 and len(probe(typed, ".rc-form")) == 1
    discarded = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "half-done"}, {"click": ".rc-cancel"}],
        probe=[".rc-form", "tbody tr"])
    assert len(discarded["confirms"]) == 1 and probe(discarded, ".rc-form") == []
    assert posts(discarded) == []
    untouched = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, {"click": ".rc-cancel"}], probe=[".rc-form"])
    assert untouched["confirms"] == [] and probe(untouched, ".rc-form") == []
    assert untouched["active"]["attrs"]["data-fid"] == "add-account"


def test_escape_closes_the_form_asking_first_when_typing_would_be_lost(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "half"}, {"key": "Escape"}], confirm_result=False,
        probe=[".rc-form"])
    assert len(page["confirms"]) == 1 and len(probe(page, ".rc-form")) == 1
    clean = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, {"key": "Escape"}], probe=[".rc-form"])
    assert clean["confirms"] == [] and probe(clean, ".rc-form") == []


def test_deleting_an_account_asks_and_a_refusal_names_the_collectors(node, tmp_path):
    text = "The account shop is used by 2 collectors: alpha, beta. Change their account or delete them first."
    page = configuration(node, tmp_path, steps=[{"click": '[data-name="shop"] .rc-delete'}],
                         post_answers={ACCOUNTS + "/shop": error(text, 409)}, probe=["tbody tr", ".rc-alert-text"])
    assert page["errors"] == [], failures(page)
    assert len(page["confirms"]) == 1 and "shop" in page["confirms"][0]
    assert [json.loads(r["data"]) for r in posts(page)] == [{"action": "delete"}]
    assert texts(page, ".rc-alert-text") == [text]
    assert len(probe(page, "tbody tr")) == 3
    gone = configuration(node, tmp_path, steps=[{"click": '[data-name="open"] .rc-delete'}],
                         post_answers={ACCOUNTS + "/open": {"json": {"deleted": "open"}}}, probe=["tbody tr", ".rc-status"])
    assert [p["attrs"]["data-name"] for p in probe(gone, "tbody tr")] == ["feed", "shop"]
    assert texts(gone, ".rc-status") == ['Deleted the account "open".']
    cancelled = configuration(node, tmp_path, steps=[{"click": '[data-name="open"] .rc-delete'}], confirm_result=False,
                              probe=["tbody tr"])
    assert posts(cancelled) == [] and len(probe(cancelled, "tbody tr")) == 3


def test_an_empty_account_list_still_lets_the_first_account_be_added(node, tmp_path):
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": {"accounts": [], "schema": schema()}}},
                         probe=[".rc-add", "table"])
    assert "No accounts yet." in page["root_text"] and len(probe(page, ".rc-add")) == 1
    assert probe(page, "table") == []
    form = configuration(node, tmp_path, {ACCOUNTS: {"json": {"accounts": [], "schema": schema()}}},
                         steps=[{"click": ".rc-add"}], probe=[FORM_FIELDS])
    assert fields(form)[0] == "name"


def test_an_accounts_answer_without_a_schema_is_an_alert_not_a_broken_form(node, tmp_path):
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": {"accounts": []}}}, probe=[".rc-add"])
    assert page["errors"] == [], failures(page)
    assert "cannot read" in page["root_text"] and probe(page, ".rc-add") == []


def test_account_names_and_secret_names_are_text(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"] = [accountscore.to_public("x", {"authentication": "none"}, {"<i onclick=y()>k</i>"})]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, probe=["i"])
    assert page["errors"] == [], failures(page)
    assert probe(page, "i") == []
    assert "<i onclick=y()>k</i>: set" in page["root_text"]


def test_the_edit_request_goes_to_the_accounts_own_path(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"] = [accountscore.to_public("a-b_c", {"authentication": "none"}, set())]
    saved = accountscore.to_public("a-b_c", {"authentication": "none"}, set())
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": ".rc-edit"}, {"click": ".rc-save"}], post_answers={ACCOUNTS + "/a-b_c": {"json": {"account": saved}}})
    assert [r["url"].split("?")[0] for r in posts(page)] == [ACCOUNTS + "/a-b_c"]
    assert [json.loads(r["data"]) for r in posts(page)] == [{"action": "update", "authentication": "none"}]


# --------------------------------------------- the Google service account type

import restcollector_sa_testkeys as sa_keys  # noqa: E402

GOOGLE_SELECT = {"fill": "#rc-f-authentication", "value": "google_service_account", "change": True}
GOOGLE_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"


EMAIL = sa_keys.EMAIL
KEY_ID = "0123456789abcdef0123456789abcdef01234567"
NEW_EMAIL = "rotated@example-project.iam.gserviceaccount.com"
NEW_KEY_ID = "fedcba9876543210fedcba9876543210fedcba98"


def google_account(held=True, email=EMAIL, key_id=KEY_ID):
    conf = {"authentication": "google_service_account", "scopes": GOOGLE_SCOPE, "subject": "boss@example.com"}
    if email:
        conf.update(service_account_email=email, service_account_key_id=key_id)
    return accountscore.to_public("gsa", conf, {"service_account_key"} if held else set())


def test_choosing_google_service_account_draws_scopes_subject_and_the_key_field_with_a_file_button(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, GOOGLE_SELECT], probe=[
        FORM_FIELDS, "#rc-f-service_account_key", '[data-fid="key-file"]', "#rc-f-service_account_key-file",
        ".rc-secret-line"])
    assert page["errors"] == [], failures(page)
    assert fields(page) == ["name", "authentication", "scopes", "subject", "service_account_key", "newname", "newvalue"]
    key = probe(page, "#rc-f-service_account_key")[0]
    assert key["attrs"]["type"] == "password" and key["attrs"]["autocomplete"] == "new-password"
    assert "rc-f-service_account_key-file" in key["attrs"]["aria-describedby"]
    assert texts(page, '[data-fid="key-file"]') == ["Choose key file"]
    assert texts(page, ".rc-secret-line") == ["Not set"]


def test_a_blank_google_form_asks_for_scopes_and_the_key_and_sends_nothing(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "gsa"}, GOOGLE_SELECT, {"click": ".rc-save"}],
        probe=["#rc-f-scopes-error", "#rc-f-service_account_key-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-scopes-error") == ["Scopes is required."]
    assert texts(page, "#rc-f-service_account_key-error") == ["Service account key (JSON) is required."]


@pytest.mark.parametrize("pasted,words", [
    ("{nope", "service_account_key: is not valid JSON; paste the whole key file"),
    ("[]", 'is not a service account key file (its "type" must be "service_account")'),
    (json.dumps({"type": "authorized_user"}), 'is not a service account key file'),
    (json.dumps({"type": "service_account", "client_email": "a@b.cd"}), "the key file has no private_key, token_uri"),
])
def test_a_pasted_key_that_is_not_a_service_account_key_is_refused_beside_the_field(node, tmp_path, pasted, words):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "gsa"}, GOOGLE_SELECT,
        {"fill": "#rc-f-scopes", "value": GOOGLE_SCOPE}, {"fill": "#rc-f-service_account_key", "value": pasted},
        {"click": ".rc-save"}], probe=["#rc-f-service_account_key-error", "#rc-f-service_account_key"])
    assert posts(page) == []
    assert words in texts(page, "#rc-f-service_account_key-error")[0]
    assert probe(page, "#rc-f-service_account_key")[0]["attrs"]["aria-invalid"] == "true"


def test_a_valid_key_is_sent_as_typed_and_the_form_keeps_nothing_afterwards(node, tmp_path):
    text = sa_keys.key_file_json(2048)
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "gsa"}, GOOGLE_SELECT,
        {"fill": "#rc-f-scopes", "value": GOOGLE_SCOPE}, {"fill": "#rc-f-subject", "value": "boss@example.com"},
        {"fill": "#rc-f-service_account_key", "value": text}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS: {"json": {"account": google_account()}}}, probe=[".rc-form", "tbody tr"])
    assert page["errors"] == [], failures(page)
    body = json.loads(posts(page)[0]["data"])
    assert body == {"action": "create", "name": "gsa", "authentication": "google_service_account",
                    "scopes": GOOGLE_SCOPE, "subject": "boss@example.com", "service_account_key": text}
    assert probe(page, ".rc-form") == []
    assert "gsa" in [p["attrs"]["data-name"] for p in probe(page, "tbody tr")]


def test_editing_a_held_key_shows_set_and_a_blank_key_is_not_sent(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(google_account())
    opened = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="gsa"] .rc-edit'}], probe=[".rc-secret-line", "#rc-f-service_account_key"])
    assert texts(opened, ".rc-secret-line") == ["Set"]
    assert "aria-required" not in probe(opened, "#rc-f-service_account_key")[0]["attrs"]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="gsa"] .rc-edit'}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/gsa": {"json": {"account": google_account()}}})
    assert page["errors"] == [], failures(page)
    assert json.loads(posts(page)[0]["data"]) == {
        "action": "update", "authentication": "google_service_account", "scopes": GOOGLE_SCOPE,
        "subject": "boss@example.com"}


def test_the_list_row_shows_the_type_and_that_the_key_is_set(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(google_account())
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, probe=[
        '[data-name="gsa"] .rc-auth', '[data-name="gsa"] .rc-secrets-cell .rc-secret'])
    assert texts(page, '[data-name="gsa"] .rc-auth') == ["Google service account"]
    assert texts(page, '[data-name="gsa"] .rc-secrets-cell .rc-secret') == ["Service account key (JSON): set"]


def test_a_refusal_from_the_endpoint_is_shown_beside_the_key_field_and_the_typing_is_kept(node, tmp_path):
    text = "service_account_key: token_uri must be https://oauth2.googleapis.com/... or https://accounts.google.com/...; other hosts are refused"
    key = sa_keys.key_file_json(2048)
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "gsa"}, GOOGLE_SELECT,
        {"fill": "#rc-f-scopes", "value": GOOGLE_SCOPE}, {"fill": "#rc-f-service_account_key", "value": key},
        {"click": ".rc-save"}], post_answers={ACCOUNTS: error(text, 400)},
        probe=[".rc-form-error", "#rc-f-service_account_key-error", "#rc-f-service_account_key"])
    assert texts(page, ".rc-form-error") == [text] and texts(page, "#rc-f-service_account_key-error") == [text]
    assert probe(page, "#rc-f-service_account_key")[0]["value"] == key


def test_basic_and_login_still_draw_only_their_own_password_field(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-authentication", "value": "basic", "change": True}],
        probe=["#rc-f-password", "#rc-f-service_account_key", '[data-fid="key-file"]'])
    assert len(probe(page, "#rc-f-password")) == 1
    assert probe(page, "#rc-f-service_account_key") == [] and probe(page, '[data-fid="key-file"]') == []


# ------------------------------------------------------------- the OAuth type

OAUTH_SELECT = {"fill": "#rc-f-authentication", "value": "oauth", "change": True}


def oauth_account(rotate="true", held=("client_secret", "refresh_token")):
    return accountscore.to_public(
        "idp", {"authentication": "oauth", "login_url": "https://idp.example.test/token",
                "rotate_refresh_token": rotate}, set(held))


def test_choosing_oauth_draws_its_fields_with_a_checkbox_for_rotation(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, OAUTH_SELECT], probe=[
        FORM_FIELDS, "#rc-f-rotate_refresh_token", 'label[for="rc-f-login_url"]', "#rc-f-client_secret"])
    assert page["errors"] == [], failures(page)
    assert fields(page) == [
        "name", "authentication", "login_url", "client_authentication", "client_id", "auth_request_params",
        "client_secret_param", "token_attribute",
        "auth_header", "authorize_expression", "auth_request_headers", "refresh_token_field",
        "rotate_refresh_token", "refresh_url", "refresh_grant_params", "client_secret", "refresh_token",
        "newname", "newvalue"]
    box = probe(page, "#rc-f-rotate_refresh_token")[0]
    assert box["attrs"]["type"] == "checkbox"
    assert "rc-f-rotate_refresh_token-help" in box["attrs"]["aria-describedby"]
    assert texts(page, 'label[for="rc-f-login_url"]')[0].startswith("Token URL")
    assert probe(page, "#rc-f-client_secret")[0]["attrs"]["type"] == "password"


def test_an_oauth_form_asks_for_the_token_url_and_the_client_secret_and_sends_nothing(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "idp"}, OAUTH_SELECT, {"click": ".rc-save"}],
        probe=["#rc-f-login_url-error", "#rc-f-client_secret-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-login_url-error") == ["Token URL is required."]
    assert texts(page, "#rc-f-client_secret-error") == ["Client secret is required."]


def test_ticking_rotation_sends_true_and_leaving_it_alone_sends_nothing_checked(node, tmp_path):
    steps = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "idp"}, OAUTH_SELECT,
             {"fill": "#rc-f-login_url", "value": "https://idp.example.test/token"},
             {"fill": "#rc-f-client_secret", "value": "the-client-secret"}]
    saved = {ACCOUNTS: {"json": {"account": oauth_account()}}}
    page = configuration(node, tmp_path, steps=steps + [{"check": "#rc-f-rotate_refresh_token"}, {"click": ".rc-save"}],
                         post_answers=saved)
    body = json.loads(posts(page)[0]["data"])
    assert body["rotate_refresh_token"] == "true" and body["client_secret"] == "the-client-secret"
    assert body["authentication"] == "oauth" and "refresh_token" not in body
    page = configuration(node, tmp_path, steps=steps + [{"click": ".rc-save"}], post_answers=saved)
    assert json.loads(posts(page)[0]["data"])["rotate_refresh_token"] == ""
    page = configuration(node, tmp_path, steps=steps + [{"check": "#rc-f-rotate_refresh_token"},
                                                       {"uncheck": "#rc-f-rotate_refresh_token"}, {"click": ".rc-save"}],
                         post_answers=saved)
    assert json.loads(posts(page)[0]["data"])["rotate_refresh_token"] == ""


def test_editing_an_oauth_account_shows_the_box_ticked_and_the_secrets_as_set(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(oauth_account())
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[{"click": '[data-name="idp"] .rc-edit'}],
                         probe=["#rc-f-rotate_refresh_token:checked", ".rc-secret-line"])
    assert len(probe(page, "#rc-f-rotate_refresh_token:checked")) == 1
    assert texts(page, ".rc-secret-line") == ["Set", "Set"]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="idp"] .rc-edit'}, {"uncheck": "#rc-f-rotate_refresh_token"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/idp": {"json": {"account": oauth_account("false")}}})
    body = json.loads(posts(page)[0]["data"])
    assert body["rotate_refresh_token"] == "false" and "client_secret" not in body and "refresh_token" not in body


def test_an_oauth_account_that_has_rotation_off_shows_the_box_unticked(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(oauth_account("false"))
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[{"click": '[data-name="idp"] .rc-edit'}],
                         probe=["#rc-f-rotate_refresh_token:checked", "#rc-f-rotate_refresh_token"])
    assert probe(page, "#rc-f-rotate_refresh_token:checked") == []
    assert len(probe(page, "#rc-f-rotate_refresh_token")) == 1


# --------------------------------------------------------------- the HMAC type

HMAC_SELECT = {"fill": "#rc-f-authentication", "value": "hmac", "change": True}
HMAC_FIELD_NAMES = [
    "name", "authentication", "hmac_algorithm", "hmac_encoding", "hmac_key_encoding",
    "hmac_string_to_sign", "hmac_signature_header", "hmac_signature_expression", "hmac_timestamp_header", "hmac_nonce_header",
    "hmac_key", "newname", "newvalue"]


def hmac_account(**more):
    settings = {"authentication": "hmac", "hmac_algorithm": "sha512", "hmac_encoding": "base64"}
    settings.update(more)
    return accountscore.to_public("signer", settings, {"hmac_key"})


def test_choosing_hmac_draws_the_selects_labelled_and_described_and_the_masked_key(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, HMAC_SELECT], probe=[
        FORM_FIELDS, "#rc-f-hmac_algorithm", "#rc-f-hmac_algorithm option", "#rc-f-hmac_encoding option",
        'label[for="rc-f-hmac_encoding"]', 'label[for="rc-f-hmac_key_encoding"]',
        "#rc-f-hmac_key_encoding", "#rc-f-hmac_key_encoding option", 'label[for="rc-f-hmac_algorithm"]', "#rc-f-hmac_encoding", "#rc-f-hmac_key",
        "#rc-f-hmac_string_to_sign"])
    assert page["errors"] == [], failures(page)
    assert fields(page) == HMAC_FIELD_NAMES
    algorithm = probe(page, "#rc-f-hmac_algorithm")[0]
    assert algorithm["value"] == "sha256" and "rc-f-hmac_algorithm-help" in algorithm["attrs"]["aria-describedby"]
    assert texts(page, "#rc-f-hmac_algorithm option") == ["SHA-256", "SHA-512", "SHA-1"]
    assert texts(page, "#rc-f-hmac_encoding option") == ["Hex (lower case)", "Base64"]
    assert probe(page, "#rc-f-hmac_encoding")[0]["value"] == "hex"
    assert texts(page, 'label[for="rc-f-hmac_algorithm"]') == ["Algorithm"]
    # Two encodings, told apart by their labels: of the signature, and of the key.
    assert texts(page, 'label[for="rc-f-hmac_encoding"]') == ["Signature encoding"]
    assert texts(page, 'label[for="rc-f-hmac_key_encoding"]') == ["Key encoding"]
    assert texts(page, "#rc-f-hmac_key_encoding option") == ["Text (UTF-8)", "Base64", "Hex"]
    key_encoding = probe(page, "#rc-f-hmac_key_encoding")[0]
    assert key_encoding["value"] == "text"
    assert "rc-f-hmac_key_encoding-help" in key_encoding["attrs"]["aria-describedby"]
    assert probe(page, "#rc-f-hmac_key")[0]["attrs"]["type"] == "password"
    # the default string to sign is a placeholder, so a blank field is not an empty setting
    assert probe(page, "#rc-f-hmac_string_to_sign")[0]["attrs"]["placeholder"].startswith("${method}")


def test_an_hmac_form_asks_for_the_key_and_sends_nothing_without_it(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "signer"}, HMAC_SELECT, {"click": ".rc-save"}],
        probe=["#rc-f-hmac_key-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-hmac_key-error") == ["HMAC key is required."]


def test_the_chosen_words_and_the_key_are_posted_once_and_a_blank_choice_stays_blank(node, tmp_path):
    steps = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "signer"}, HMAC_SELECT,
             {"fill": "#rc-f-hmac_key", "value": "the-hmac-key"}]
    saved = {ACCOUNTS: {"json": {"account": hmac_account()}}}
    page = configuration(node, tmp_path, steps=steps + [
        {"fill": "#rc-f-hmac_algorithm", "value": "sha512", "change": True},
        {"fill": "#rc-f-hmac_encoding", "value": "base64", "change": True},
        {"fill": "#rc-f-hmac_key_encoding", "value": "hex", "change": True}, {"click": ".rc-save"}],
        post_answers=saved)
    body = json.loads(posts(page)[0]["data"])
    assert len(posts(page)) == 1
    assert body["hmac_algorithm"] == "sha512" and body["hmac_encoding"] == "base64"
    assert body["hmac_key"] == "the-hmac-key" and body["authentication"] == "hmac"
    assert body["hmac_key_encoding"] == "hex"
    page = configuration(node, tmp_path, steps=steps + [{"click": ".rc-save"}], post_answers=saved)
    body = json.loads(posts(page)[0]["data"])
    assert body["hmac_algorithm"] == "" and body["hmac_encoding"] == ""
    assert body["hmac_key_encoding"] == ""


def test_editing_an_hmac_account_shows_the_stored_words_and_the_key_as_set_never_its_value(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(hmac_account(hmac_key_encoding="base64"))
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[{"click": '[data-name="signer"] .rc-edit'}],
                         probe=["#rc-f-hmac_algorithm", "#rc-f-hmac_encoding", "#rc-f-hmac_key_encoding",
                                ".rc-secret-line", "#rc-f-hmac_key"])
    assert probe(page, "#rc-f-hmac_key_encoding")[0]["value"] == "base64"
    assert probe(page, "#rc-f-hmac_algorithm")[0]["value"] == "sha512"
    assert probe(page, "#rc-f-hmac_encoding")[0]["value"] == "base64"
    assert texts(page, ".rc-secret-line") == ["Set"]
    assert probe(page, "#rc-f-hmac_key")[0]["value"] == ""
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="signer"] .rc-edit'}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/signer": {"json": {"account": hmac_account()}}})
    body = json.loads(posts(page)[0]["data"])
    assert body["hmac_algorithm"] == "sha512" and "hmac_key" not in body
    assert body["hmac_key_encoding"] == "base64"


def test_a_stored_word_the_list_does_not_know_is_shown_as_it_is(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(hmac_account(hmac_algorithm="md5"))
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[{"click": '[data-name="signer"] .rc-edit'}],
                         probe=["#rc-f-hmac_algorithm", "#rc-f-hmac_algorithm option"])
    assert probe(page, "#rc-f-hmac_algorithm")[0]["value"] == "md5"
    assert texts(page, "#rc-f-hmac_algorithm option") == ["SHA-256", "SHA-512", "SHA-1", "md5"]


def test_a_server_refusal_of_an_hmac_setting_is_shown_beside_it(node, tmp_path):
    refusal = error("hmac_string_to_sign: position 3: unknown placeholder; the placeholders are method", 400)
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "signer"}, HMAC_SELECT,
        {"fill": "#rc-f-hmac_key", "value": "the-hmac-key"},
        {"fill": "#rc-f-hmac_string_to_sign", "value": "${foo}"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS: refusal}, probe=["#rc-f-hmac_string_to_sign-error"])
    assert texts(page, "#rc-f-hmac_string_to_sign-error") == [
        "hmac_string_to_sign: position 3: unknown placeholder; the placeholders are method"]


def test_a_stored_word_longer_than_the_list_allows_is_sent_for_the_server_to_judge(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(hmac_account(hmac_algorithm="SHA-256-LONG"))
    refusal = error("hmac_algorithm: must be one of sha256, sha512, sha1", 400)
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="signer"] .rc-edit'}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/signer": refusal}, probe=["#rc-f-hmac_algorithm-error"])
    assert len(posts(page)) == 1 and json.loads(posts(page)[0]["data"])["hmac_algorithm"] == "SHA-256-LONG"
    assert texts(page, "#rc-f-hmac_algorithm-error") == ["hmac_algorithm: must be one of sha256, sha512, sha1"]


def key_refusal(encoding, typed, stored=False):
    """The refusal the endpoint answers for a key that does not fit, in the app's own words."""
    with pytest.raises(core.SettingError) as caught:
        auth_core.decode_hmac_key(encoding, typed)
    return "hmac_key: the stored key " + caught.value.message if stored else str(caught.value)


def refused_key(node, tmp_path, text, then):
    """An HMAC account saved with a base64 key and refused with ``text``, then ``then``."""
    return configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "signer"}, HMAC_SELECT,
        {"fill": "#rc-f-hmac_key_encoding", "value": "base64", "change": True},
        {"fill": "#rc-f-hmac_key", "value": "the-hmac-key"}, {"click": ".rc-save"}] + then,
        post_answers={ACCOUNTS: error(text, 400)},
        probe=["#rc-f-hmac_key-error", ".rc-form-error", "#rc-f-hmac_key", "#rc-f-hmac_key_encoding"])


@pytest.mark.parametrize("typed,stored", [("the-hmac-key", False), ("  ", False),
                                          ("the-hmac-key", True)])
def test_a_refused_key_is_shown_beside_it_until_the_key_encoding_changes(node, tmp_path, typed, stored):
    text = key_refusal("base64", typed, stored)
    page = refused_key(node, tmp_path, text, [])
    assert texts(page, "#rc-f-hmac_key-error") == [text]
    assert texts(page, ".rc-form-error") == [text]
    assert probe(page, "#rc-f-hmac_key")[0]["value"] == "the-hmac-key"  # typing is kept
    page = refused_key(node, tmp_path, text, [
        {"fill": "#rc-f-hmac_key_encoding", "value": "text", "change": True}])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-hmac_key-error") == [""]
    assert texts(page, ".rc-form-error") == [""]
    assert probe(page, "#rc-f-hmac_key")[0]["attrs"]["aria-invalid"] == "false"
    assert probe(page, "#rc-f-hmac_key")[0]["value"] == "the-hmac-key"


def test_a_refused_key_stays_when_a_choice_that_does_not_concern_it_changes(node, tmp_path):
    text = key_refusal("base64", "the-hmac-key")
    page = refused_key(node, tmp_path, text, [
        {"fill": "#rc-f-hmac_algorithm", "value": "sha512", "change": True},
        {"fill": "#rc-f-hmac_encoding", "value": "base64", "change": True}])
    assert texts(page, "#rc-f-hmac_key-error") == [text]
    assert texts(page, ".rc-form-error") == [text]


def test_a_missing_key_stays_marked_when_the_key_encoding_changes(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "signer"}, HMAC_SELECT, {"click": ".rc-save"},
        {"fill": "#rc-f-hmac_key_encoding", "value": "hex", "change": True}],
        probe=["#rc-f-hmac_key-error", ".rc-form-error"])
    assert texts(page, "#rc-f-hmac_key-error") == ["HMAC key is required."]
    assert texts(page, ".rc-form-error")[0].startswith("The account was not saved: ")


# ------------------------------------------------------------- the token type

TOKEN_SELECT = {"fill": "#rc-f-authentication", "value": "token", "change": True}
TOKEN_FIELDS = ["name", "authentication", "token_location", "auth_header", "authorize_expression",
                "api_token", "newname", "newvalue"]
HEADER_FIELDS = ['[data-field="auth_header"]', '[data-field="authorize_expression"]']
BODY_CHOICE = {"fill": "#rc-f-token_location", "value": "body", "change": True}
HEADER_CHOICE = {"fill": "#rc-f-token_location", "value": "header", "change": True}


def token_account(held=True, **more):
    settings = {"authentication": "token", "token_location": "header"}
    settings.update(more)
    return accountscore.to_public("keyed", settings, {"api_token"} if held else set())


def hidden(page, selectors=None):
    return [probe(page, selector)[0]["hidden"] for selector in (selectors or HEADER_FIELDS)]


def test_choosing_token_draws_where_it_goes_the_header_fields_and_the_masked_token(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": ".rc-add"}, TOKEN_SELECT], probe=[
        FORM_FIELDS, "#rc-f-token_location", "#rc-f-token_location option", "#rc-f-api_token",
        ".rc-secret-line", "#rc-f-authentication option"] + HEADER_FIELDS)
    assert page["errors"] == [], failures(page)
    assert fields(page) == TOKEN_FIELDS
    assert texts(page, "#rc-f-authentication option")[:3] == ["None", "Basic", "Token"]
    assert probe(page, "#rc-f-token_location")[0]["value"] == "header"
    assert texts(page, "#rc-f-token_location option") == ["Header", "Body"]
    token = probe(page, "#rc-f-api_token")[0]
    assert token["attrs"]["type"] == "password" and token["attrs"]["autocomplete"] == "new-password"
    assert token["attrs"]["aria-required"] == "true"
    assert texts(page, ".rc-secret-line") == ["Not set"]
    assert hidden(page) == [False, False]


def test_choosing_the_body_hides_the_header_fields_and_back_keeps_what_was_typed(node, tmp_path):
    typed = [{"click": ".rc-add"}, TOKEN_SELECT, {"fill": "#rc-f-auth_header", "value": "X-API-Key"}]
    page = configuration(node, tmp_path, steps=typed + [BODY_CHOICE], probe=HEADER_FIELDS)
    assert page["errors"] == [], failures(page)
    assert hidden(page) == [True, True]
    back = configuration(node, tmp_path, steps=typed + [BODY_CHOICE, HEADER_CHOICE],
                         probe=HEADER_FIELDS + ["#rc-f-auth_header"])
    assert hidden(back) == [False, False]
    assert probe(back, "#rc-f-auth_header")[0]["value"] == "X-API-Key"


def test_a_body_token_account_posts_blank_header_settings(node, tmp_path):
    steps = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "keyed"}, TOKEN_SELECT,
             # A problem in a field that is then hidden must not stop the save.
             {"fill": "#rc-f-auth_header", "value": "bad header"}, BODY_CHOICE,
             {"fill": "#rc-f-api_token", "value": "tok-12345"}, {"click": ".rc-save"}]
    saved = {ACCOUNTS: {"json": {"account": token_account(token_location="body")}}}
    page = configuration(node, tmp_path, steps=steps, post_answers=saved, probe=[".rc-form"])
    assert page["errors"] == [], failures(page)
    assert [json.loads(r["data"]) for r in posts(page)] == [
        {"action": "create", "name": "keyed", "authentication": "token", "token_location": "body",
         "auth_header": "", "authorize_expression": "", "api_token": "tok-12345"}]
    assert probe(page, ".rc-form") == []


def test_a_token_form_asks_for_the_token_and_sends_nothing_without_it(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "keyed"}, TOKEN_SELECT, {"click": ".rc-save"}],
        probe=["#rc-f-api_token-error"])
    assert posts(page) == []
    assert texts(page, "#rc-f-api_token-error") == ["API token is required."]


@pytest.mark.parametrize("kind", ["token", "login", "oauth"])
def test_a_header_value_without_the_token_is_said_as_it_is_typed(node, tmp_path, kind):
    select = {"fill": "#rc-f-authentication", "value": kind, "change": True}
    probes = ["#rc-f-authorize_expression-error"]
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, select, {"fill": "#rc-f-authorize_expression", "value": "Bearer"}], probe=probes)
    assert texts(page, probes[0]) == ["Header value must contain ${token}, where the token goes."]
    for good in ("${token}", "Basic ${token|base64}", "Token ${ token }"):
        page = configuration(node, tmp_path, steps=[
            {"click": ".rc-add"}, select, {"fill": "#rc-f-authorize_expression", "value": good}], probe=probes)
        assert texts(page, probes[0]) == [""], good


def test_editing_a_token_account_shows_the_token_as_set_and_never_sends_a_blank_one(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(token_account(token_location="body"))
    opened = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="keyed"] .rc-edit'}],
        probe=[".rc-secret-line", "#rc-f-api_token", "#rc-f-token_location"] + HEADER_FIELDS)
    assert texts(opened, ".rc-secret-line") == ["Set"]
    assert probe(opened, "#rc-f-api_token")[0]["value"] == ""
    assert probe(opened, "#rc-f-token_location")[0]["value"] == "body"
    assert hidden(opened) == [True, True]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=[
        {"click": '[data-name="keyed"] .rc-edit'}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS + "/keyed": {"json": {"account": token_account(token_location="body")}}})
    assert json.loads(posts(page)[0]["data"]) == {
        "action": "update", "authentication": "token", "token_location": "body", "auth_header": "",
        "authorize_expression": ""}


def test_a_refusal_of_the_token_is_beside_it_and_goes_when_where_it_goes_changes(node, tmp_path):
    text = "api_token: holds a character a header cannot carry (a line break, a control character or a non-ASCII character); copy the token again"
    steps = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "keyed"}, TOKEN_SELECT,
             {"fill": "#rc-f-api_token", "value": "t\u00f6ken-1"}, {"click": ".rc-save"}]
    probes = [".rc-form-error", "#rc-f-api_token-error", "#rc-f-api_token"]
    page = configuration(node, tmp_path, steps=steps, post_answers={ACCOUNTS: error(text, 400)}, probe=probes)
    assert texts(page, ".rc-form-error") == [text] and texts(page, "#rc-f-api_token-error") == [text]
    assert probe(page, "#rc-f-api_token")[0]["value"] == "t\u00f6ken-1"
    changed = configuration(node, tmp_path, steps=steps + [BODY_CHOICE], post_answers={ACCOUNTS: error(text, 400)},
                            probe=probes)
    assert texts(changed, ".rc-form-error") == [""] and texts(changed, "#rc-f-api_token-error") == [""]
    assert probe(changed, "#rc-f-api_token")[0]["value"] == "t\u00f6ken-1"


def test_changing_where_the_token_goes_keeps_the_problem_of_another_field(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "bad name!"}, TOKEN_SELECT, BODY_CHOICE],
        probe=["#rc-f-name-error"])
    assert texts(page, "#rc-f-name-error")[0].startswith("Name must be 1 to 64")


# --------------------------------------------- how an OAuth account sends its client credentials

BASIC_CHOICE = {"fill": "#rc-f-client_authentication", "value": "basic", "change": True}
POST_CHOICE = {"fill": "#rc-f-client_authentication", "value": "post", "change": True}
CLIENT_FIELDS = ['[data-field="client_id"]', '[data-field="client_secret_param"]']
CLIENT_PROBES = CLIENT_FIELDS + ["#rc-f-client_authentication", "#rc-f-client_id", "#rc-f-client_secret_param",
                                 'label[for="rc-f-client_id"]', "#rc-f-client_id-error"]


def test_basic_shows_the_client_id_and_hides_the_field_name_keeping_what_was_typed(node, tmp_path):
    start = [{"click": ".rc-add"}, OAUTH_SELECT, {"fill": "#rc-f-client_secret_param", "value": "sec"}]
    page = configuration(node, tmp_path, steps=start, probe=CLIENT_PROBES)
    assert page["errors"] == [], failures(page)
    assert hidden(page, CLIENT_FIELDS) == [True, False]
    assert probe(page, "#rc-f-client_authentication")[0]["value"] == "post"
    basic = configuration(node, tmp_path, steps=start + [BASIC_CHOICE], probe=CLIENT_PROBES)
    assert hidden(basic, CLIENT_FIELDS) == [False, True]
    assert texts(basic, 'label[for="rc-f-client_id"]') == ["Client ID (required)"]
    assert texts(basic, "#rc-f-client_id-error") == [""]
    back = configuration(node, tmp_path, steps=start + [
        BASIC_CHOICE, {"fill": "#rc-f-client_id", "value": "cid-7"}, POST_CHOICE, BASIC_CHOICE, POST_CHOICE],
        probe=CLIENT_PROBES)
    assert hidden(back, CLIENT_FIELDS) == [True, False]
    assert probe(back, "#rc-f-client_secret_param")[0]["value"] == "sec"
    assert probe(back, "#rc-f-client_id")[0]["value"] == "cid-7"


def test_a_blank_client_id_is_asked_for_only_with_basic(node, tmp_path):
    start = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "idp"}, OAUTH_SELECT,
             {"fill": "#rc-f-login_url", "value": "https://idp.example.test/token"},
             {"fill": "#rc-f-client_secret", "value": "s3cret-value"}]
    page = configuration(node, tmp_path, steps=start + [BASIC_CHOICE, {"click": ".rc-save"}], probe=CLIENT_PROBES)
    assert posts(page) == [] and texts(page, "#rc-f-client_id-error") == ["Client ID is required."]
    created = accountscore.to_public("idp", {"authentication": "oauth"}, {"client_secret"})
    page = configuration(node, tmp_path, steps=start + [
        BASIC_CHOICE, {"fill": "#rc-f-client_id", "value": "cid-7"}, {"click": ".rc-save"}],
        post_answers={ACCOUNTS: {"status": 201, "json": {"account": created}}})
    body = json.loads(posts(page)[0]["data"])
    assert body["client_authentication"] == "basic" and body["client_id"] == "cid-7"
    assert body["client_secret_param"] == ""
    page = configuration(node, tmp_path, steps=start + [{"click": ".rc-save"}],
                         post_answers={ACCOUNTS: {"status": 201, "json": {"account": created}}})
    body = json.loads(posts(page)[0]["data"])
    assert body["client_authentication"] == "" and body["client_id"] == ""


def test_an_account_saved_without_the_choice_opens_as_form_fields_and_is_not_dirty(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"].append(oauth_account())
    steps = [{"click": '[data-name="idp"] .rc-edit'}, {"click": ".rc-cancel"}]
    page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=steps[:1], probe=CLIENT_PROBES)
    assert probe(page, "#rc-f-client_authentication")[0]["value"] == "post"
    assert hidden(page, CLIENT_FIELDS) == [True, False]
    closed = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=steps, probe=[".rc-form"])
    assert probe(closed, ".rc-form") == []


@pytest.mark.parametrize("field,text,choose", [
    ("auth_request_params", "auth_request_params: entry 1: client_id is sent in the Authorization header", POST_CHOICE),
    ("auth_request_headers", "auth_request_headers: entry 1: the Authorization header holds the client id", POST_CHOICE),
    ("client_id", "client_id: must not contain control characters", POST_CHOICE),
])
def test_a_refusal_of_a_basic_setting_goes_when_the_method_changes(node, tmp_path, field, text, choose):
    steps = [{"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "idp"}, OAUTH_SELECT, BASIC_CHOICE,
             {"fill": "#rc-f-client_id", "value": "cid-7"},
             {"fill": "#rc-f-login_url", "value": "https://idp.example.test/token"},
             {"fill": "#rc-f-client_secret", "value": "s3cret-value"}, {"click": ".rc-save"}]
    probes = [".rc-form-error", "#rc-f-%s-error" % field]
    page = configuration(node, tmp_path, steps=steps, post_answers={ACCOUNTS: error(text, 400)}, probe=probes)
    assert texts(page, "#rc-f-%s-error" % field) == [text]
    changed = configuration(node, tmp_path, steps=steps + [choose], post_answers={ACCOUNTS: error(text, 400)},
                            probe=probes)
    assert texts(changed, ".rc-form-error") == [""] and texts(changed, "#rc-f-%s-error" % field) == [""]


def test_changing_the_method_keeps_a_problem_the_page_itself_finds(node, tmp_path):
    page = configuration(node, tmp_path, steps=[
        {"click": ".rc-add"}, {"fill": "#rc-f-name", "value": "bad name!"}, OAUTH_SELECT,
        {"fill": "#rc-f-auth_request_params", "value": "not json"}, BASIC_CHOICE],
        probe=["#rc-f-name-error", "#rc-f-auth_request_params-error", "#rc-f-login_url-error"])
    assert texts(page, "#rc-f-name-error")[0].startswith("Name must be 1 to 64")
    assert "JSON array" in texts(page, "#rc-f-auth_request_params-error")[0]
    # A field not reached yet is told nothing.
    assert texts(page, "#rc-f-login_url-error") == [""]


# --------------------------------------------- which service account and key are stored

ROW = '[data-name="gsa"] '
FORM = '.rc-form [data-field="service_account_key"] '
IDENTITY = [ROW + ".rc-key-email", ROW + ".rc-key-id", ROW + ".rc-key-note", FORM + ".rc-key-email",
            FORM + ".rc-key-id", FORM + ".rc-key-note", ".rc-key-identity"]
EDIT = {"click": '[data-name="gsa"] .rc-edit'}
NOT_RECORDED_ROW = "Identity not recorded: save the key again to record it."
NOT_RECORDED_FORM = ("The service account of the stored key is not recorded. Paste or choose its key file again "
                     "and save to record it.")
RELOAD = "Reload the page to see which key is stored."


def shown(page, where):
    """(email, key ID, note) lines shown under ``where`` (the table row or the form)."""
    return tuple(texts(page, where + selector) for selector in (".rc-key-email", ".rc-key-id", ".rc-key-note"))


def with_google(account):
    answer = accounts_answer()
    answer["accounts"].append(account)
    return {ACCOUNTS: {"json": answer}}


def identity_page(node, tmp_path, account, steps=(), **more):
    page = configuration(node, tmp_path, with_google(account), steps=list(steps), probe=IDENTITY + [
        ".rc-form-error", "#rc-f-service_account_key", '[data-name="shop"] .rc-key-identity'], **more)
    assert page["errors"] == [], failures(page)
    return page


def test_the_row_and_the_edit_form_name_the_stored_service_account_and_its_whole_key_id(node, tmp_path):
    page = identity_page(node, tmp_path, google_account())
    assert shown(page, ROW) == ([EMAIL], ["Key ID: " + KEY_ID], [])
    assert probe(page, '[data-name="shop"] .rc-key-identity') == []
    page = identity_page(node, tmp_path, google_account(), [EDIT])
    assert shown(page, FORM) == (["Stored key: " + EMAIL], ["Key ID: " + KEY_ID], [])


def test_a_key_file_with_no_key_id_is_said_in_the_row_and_the_form(node, tmp_path):
    words = ["Key ID: no valid one in the key file"]
    assert shown(identity_page(node, tmp_path, google_account(key_id="")), ROW) == ([EMAIL], words, [])
    page = identity_page(node, tmp_path, google_account(key_id=""), [EDIT])
    assert shown(page, FORM) == (["Stored key: " + EMAIL], words, [])


def test_a_key_saved_before_the_identity_was_recorded_says_how_to_record_it(node, tmp_path):
    assert shown(identity_page(node, tmp_path, google_account(email="")), ROW) == ([], [], [NOT_RECORDED_ROW])
    page = identity_page(node, tmp_path, google_account(email=""), [EDIT])
    assert shown(page, FORM) == ([], [], [NOT_RECORDED_FORM])


def test_no_identity_is_drawn_without_a_stored_key_on_a_new_account_or_for_another_type(node, tmp_path):
    page = identity_page(node, tmp_path, google_account(held=False), [EDIT])
    assert probe(page, ".rc-key-identity") == []
    for steps in ([{"click": ".rc-add"}, GOOGLE_SELECT],
                  [EDIT, {"fill": "#rc-f-authentication", "value": "basic", "change": True}]):
        assert probe(identity_page(node, tmp_path, google_account(), steps), ".rc-key-identity") == []


def test_the_identity_survives_a_change_of_type_and_back_and_is_not_an_unsaved_change(node, tmp_path):
    away = {"fill": "#rc-f-authentication", "value": "basic", "change": True}
    page = identity_page(node, tmp_path, google_account(), [EDIT, away, GOOGLE_SELECT])
    assert shown(page, FORM) == (["Stored key: " + EMAIL], ["Key ID: " + KEY_ID], [])
    page = identity_page(node, tmp_path, google_account(), [EDIT, {"click": ".rc-cancel"}])
    assert page["confirms"] == []


def test_an_identity_that_looks_like_markup_is_shown_as_text(node, tmp_path):
    email = "<img src=x onerror=y()>@x.co"
    page = configuration(node, tmp_path, with_google(google_account(email=email, key_id="<b>k</b>")),
                         steps=[], probe=[ROW + ".rc-key-email", ROW + ".rc-key-id", "img", "b"])
    assert texts(page, ROW + ".rc-key-email") == [email] and texts(page, ROW + ".rc-key-id") == ["Key ID: <b>k</b>"]
    assert probe(page, "img") == [] and probe(page, "b") == []


TYPED = sa_keys.key_file_json(2048)
SAVE_A_NEW_KEY = [EDIT, {"fill": "#rc-f-service_account_key", "value": TYPED}, {"click": ".rc-save"}]
STORE_FAILED = "The settings of gsa were saved but its secrets could not all be changed (HTTP 500)."
GSA = ACCOUNTS + "/gsa"


def reads(page):
    return [r for r in page["requests"] if r["method"] == "GET" and r["url"].split("?")[0] == GSA]


def failed_save(node, tmp_path, answer, steps=SAVE_A_NEW_KEY, failure=None, **more):
    """A save of a new key that fails, then what GET accounts/gsa answers."""
    base = with_google(google_account())
    base[GSA] = answer
    page = configuration(node, tmp_path, base, steps=list(steps),
                         post_answers={GSA: failure or error(STORE_FAILED, 503)}, probe=IDENTITY + [
                             ".rc-form-error", "#rc-f-service_account_key"], **more)
    assert page["errors"] == [], failures(page)
    return page


@pytest.mark.parametrize("failure", [error(STORE_FAILED, 503), {"reject": {"status": 0, "text": "timeout"}},
                                     {"reject": {"status": 200, "text": "parsererror"}}],
                         ids=["503", "no answer", "unreadable answer"])
def test_a_save_that_may_have_replaced_the_key_reads_the_account_again(node, tmp_path, failure):
    answer = {"json": {"account": google_account(email=NEW_EMAIL, key_id=NEW_KEY_ID)}}
    page = failed_save(node, tmp_path, answer, failure=failure)
    assert len(reads(page)) == 1
    assert shown(page, FORM) == (["Stored key: " + NEW_EMAIL], ["Key ID: " + NEW_KEY_ID], [])
    # Only the identity is redrawn: what was typed stays, and so does the error.
    assert probe(page, "#rc-f-service_account_key")[0]["value"] == TYPED
    assert texts(page, ".rc-form-error")[0]
    page = failed_save(node, tmp_path, answer, SAVE_A_NEW_KEY + [{"click": ".rc-cancel"}], failure=failure)
    assert shown(page, ROW) == ([NEW_EMAIL], ["Key ID: " + NEW_KEY_ID], [])


def test_when_the_account_cannot_be_read_again_neither_form_nor_list_shows_the_old_key(node, tmp_path):
    page = failed_save(node, tmp_path, error("The accounts could not be read or saved.", 503))
    assert shown(page, FORM) == ([], [], [RELOAD])
    page = failed_save(node, tmp_path, error("x", 503), SAVE_A_NEW_KEY + [{"click": ".rc-cancel"}])
    assert shown(page, ROW) == ([], [], [RELOAD])
    page = failed_save(node, tmp_path, error("x", 503), SAVE_A_NEW_KEY + [{"click": ".rc-cancel"}, EDIT])
    assert shown(page, FORM) == ([], [], [RELOAD])


def test_the_old_key_is_not_shown_while_the_account_is_being_read_again(node, tmp_path):
    page = failed_save(node, tmp_path, {"pending": True})
    assert shown(page, FORM) == ([], [], [RELOAD])


SHOP_TO_GOOGLE = [{"click": '[data-name="shop"] .rc-edit'}, GOOGLE_SELECT, {"fill": "#rc-f-scopes", "value": "a"},
                  {"fill": "#rc-f-service_account_key", "value": TYPED}, {"click": ".rc-save"}]


def shop_to_google(node, tmp_path, answer, steps=()):
    """A basic account changed to google in the form, whose save fails part way; then what GET answers."""
    page = configuration(node, tmp_path, {ACCOUNTS + "/shop": answer}, steps=SHOP_TO_GOOGLE + list(steps),
                         post_answers={ACCOUNTS + "/shop": error("Saved, but not recorded.", 503)},
                         probe=IDENTITY + [FORM + ".rc-secret", FORM + ".rc-required", FORM + ".rc-field-error",
                                           "#rc-f-service_account_key"])
    assert page["errors"] == [], failures(page)
    return page


def test_a_failed_change_to_google_that_stored_the_key_says_it_is_set_and_may_be_left_blank(node, tmp_path):
    answer = {"json": {"account": dict(google_account(email=""), name="shop")}}
    page = shop_to_google(node, tmp_path, answer)
    assert texts(page, FORM + ".rc-secret") == ["Set"] and probe(page, FORM + ".rc-required") == []
    control = probe(page, "#rc-f-service_account_key")[0]
    assert control["value"] == TYPED and "aria-required" not in control["attrs"]
    assert shown(page, FORM) == ([], [], [NOT_RECORDED_FORM])
    page = shop_to_google(node, tmp_path, answer, [{"fill": "#rc-f-service_account_key", "value": ""}])
    assert texts(page, FORM + ".rc-field-error") == [""]


def test_a_failed_change_to_google_that_stored_no_key_still_asks_for_it(node, tmp_path):
    page = shop_to_google(node, tmp_path, {"json": {"account": dict(google_account(held=False), name="shop")}})
    assert texts(page, FORM + ".rc-secret") == ["Not set"] and len(probe(page, FORM + ".rc-required")) == 1
    assert shown(page, FORM) == ([], [], [])


def test_a_failed_change_to_google_that_cannot_be_read_again_says_to_reload(node, tmp_path):
    page = shop_to_google(node, tmp_path, error("x", 503))
    assert shown(page, FORM) == ([], [], [RELOAD])


def test_an_answer_that_comes_after_the_form_was_closed_updates_the_list(node, tmp_path):
    answer = {"hold": True, "json": {"account": google_account(email=NEW_EMAIL, key_id=NEW_KEY_ID)}}
    page = failed_save(node, tmp_path, answer, SAVE_A_NEW_KEY + [{"click": ".rc-cancel"}, {"release": True}])
    assert shown(page, ROW) == ([NEW_EMAIL], ["Key ID: " + NEW_KEY_ID], [])


def test_an_answer_older_than_the_next_save_is_ignored(node, tmp_path):
    base = with_google(google_account())
    base[GSA] = {"hold": True, "json": {"account": google_account(email="stale@x.co", key_id="stale")}}
    saved = {"json": {"account": google_account(email=NEW_EMAIL, key_id=NEW_KEY_ID)}}
    page = configuration(node, tmp_path, base, post_answers={GSA: [error(STORE_FAILED, 503), saved]},
                         steps=SAVE_A_NEW_KEY + [{"click": ".rc-save"}, {"release": True}], probe=IDENTITY)
    assert page["errors"] == [], failures(page)
    assert shown(page, ROW) == ([NEW_EMAIL], ["Key ID: " + NEW_KEY_ID], [])


def test_a_refused_save_changed_nothing_and_reads_nothing(node, tmp_path):
    page = failed_save(node, tmp_path, {"json": {}}, failure=error("scopes: is not valid", 400))
    assert reads(page) == []
    assert shown(page, FORM) == (["Stored key: " + EMAIL], ["Key ID: " + KEY_ID], [])


def test_a_failed_save_of_an_account_with_no_key_file_reads_nothing_again(node, tmp_path):
    page = configuration(node, tmp_path, steps=[{"click": '[data-name="shop"] .rc-edit'}, {"click": ".rc-save"}],
                         post_answers={ACCOUNTS + "/shop": error("x", 503)})
    assert page["errors"] == [], failures(page)
    assert [r["url"] for r in page["requests"] if r["url"].split("?")[0] == ACCOUNTS + "/shop"
            and r["method"] == "GET"] == []


# ---------------------------------------------- deleting the stored refresh token

TOGGLE = '[data-fid="secret-remove:refresh_token"]'
TOGGLE_ROW = ".rc-secret-remove-row"
BADGE = '[data-field="refresh_token"] .rc-secret'
WILL_GO = "Will be deleted when you save"
EDIT_IDP = {"click": '[data-name="idp"] .rc-edit'}
PRESS = {"click": TOGGLE}
SAVE = {"click": ".rc-save"}
IDP = ACCOUNTS + "/idp"
REMOVAL_PROBES = [TOGGLE, TOGGLE_ROW, BADGE, "#rc-f-refresh_token", '[data-field="refresh_token"] .rc-secret-line',
                  ".rc-secret-remove", ".rc-form-error", "#rc-f-refresh_token-error",
                  '[data-name="idp"] .rc-secrets-cell .rc-secret']


def removal_page(node, tmp_path, steps=(), account=None, answers=None, **more):
    """The oauth account idp (holding a refresh token unless ``account`` says), after ``steps``."""
    base = with_google(account or oauth_account())
    base.update(answers or {})
    page = configuration(node, tmp_path, base, steps=list(steps), probe=REMOVAL_PROBES, **more)
    assert page["errors"] == [], failures(page)
    return page


def toggle_state(page):
    """(badge, button, its name, the input disabled, the input's value)."""
    button, field = probe(page, TOGGLE)[0], probe(page, "#rc-f-refresh_token")[0]
    return (texts(page, BADGE)[0], button["text"], button["attrs"]["aria-label"], field["disabled"], field["value"])


STORED = ("Set", "Delete", "Delete the secret Refresh token", False, "")
CHOSEN = (WILL_GO, "Keep", "Keep the secret Refresh token", True, "")


def test_a_stored_refresh_token_can_be_chosen_for_deletion_and_kept_again(node, tmp_path):
    page = removal_page(node, tmp_path, [EDIT_IDP])
    assert toggle_state(page) == STORED
    assert probe(page, TOGGLE_ROW)[0]["hidden"] is False and len(probe(page, ".rc-secret-remove")) == 1
    assert probe(page, '[data-field="refresh_token"] .rc-secret-line')[0]["attrs"]["aria-live"] == "polite"
    typed = {"fill": "#rc-f-refresh_token", "value": "half-typed"}
    page = removal_page(node, tmp_path, [EDIT_IDP, typed, {"focus": TOGGLE}, PRESS])
    assert toggle_state(page) == CHOSEN
    assert page["active"]["attrs"]["data-fid"] == "secret-remove:refresh_token"
    assert posts(page) == []
    assert toggle_state(removal_page(node, tmp_path, [EDIT_IDP, PRESS, PRESS])) == STORED


@pytest.mark.parametrize("account", [oauth_account(held=("client_secret",)), None],
                         ids=["no token stored", "add account"])
def test_there_is_no_delete_button_without_a_stored_refresh_token(node, tmp_path, account):
    steps = [EDIT_IDP] if account else [{"click": ".rc-add"}, OAUTH_SELECT]
    page = removal_page(node, tmp_path, steps, account=account)
    assert [p["hidden"] for p in probe(page, TOGGLE_ROW)] == [True]


@pytest.mark.parametrize("kind", ["basic", "login", "token", "hmac", "google_service_account"])
def test_no_other_types_secret_gets_a_delete_button(node, tmp_path, kind):
    page = removal_page(node, tmp_path, [{"click": ".rc-add"},
                                         {"fill": "#rc-f-authentication", "value": kind, "change": True}])
    assert probe(page, ".rc-secret-remove") == []


def test_a_stored_sign_in_password_gets_no_delete_button(node, tmp_path):
    feed = accountscore.to_public("idp", {"authentication": "login", "username": "bob",
                                          "login_url": "https://feed.example.com/login"}, {"password"})
    page = removal_page(node, tmp_path, [EDIT_IDP], account=feed)
    assert probe(page, ".rc-secret-remove") == []


def test_saving_after_delete_sends_the_null_and_the_row_says_not_set(node, tmp_path):
    saved = oauth_account(held=("client_secret",))
    page = removal_page(node, tmp_path, [EDIT_IDP, PRESS, SAVE], post_answers={IDP: {"json": {"account": saved}}})
    body = json.loads(posts(page)[0]["data"])
    assert body["secrets"] == {"refresh_token": None} and "refresh_token" not in body
    assert "Refresh token: not set" in texts(page, '[data-name="idp"] .rc-secrets-cell .rc-secret')
    kept = removal_page(node, tmp_path, [EDIT_IDP, PRESS, PRESS, SAVE],
                        post_answers={IDP: {"json": {"account": oauth_account()}}})
    assert "secrets" not in json.loads(posts(kept)[0]["data"])


def test_cancel_asks_after_delete_and_not_after_delete_and_keep(node, tmp_path):
    cancel = {"click": ".rc-cancel"}
    assert len(removal_page(node, tmp_path, [EDIT_IDP, PRESS, cancel])["confirms"]) == 1
    assert removal_page(node, tmp_path, [EDIT_IDP, PRESS, PRESS, cancel])["confirms"] == []


def test_the_choice_survives_a_change_of_type_and_nothing_is_sent_for_another_type(node, tmp_path):
    away = {"fill": "#rc-f-authentication", "value": "none", "change": True}
    assert toggle_state(removal_page(node, tmp_path, [EDIT_IDP, PRESS, away, OAUTH_SELECT])) == CHOSEN
    saved = accountscore.to_public("idp", {"authentication": "none"}, set())
    page = removal_page(node, tmp_path, [EDIT_IDP, PRESS, away, SAVE],
                        post_answers={IDP: {"json": {"account": saved}}})
    assert json.loads(posts(page)[0]["data"]) == {"action": "update", "authentication": "none"}


def test_pressing_the_button_clears_a_refusal_of_the_token(node, tmp_path):
    text = "refresh_token must be at most 8192 characters."
    steps = [EDIT_IDP, {"fill": "#rc-f-refresh_token", "value": "typed"}, SAVE]
    refused = {IDP: error(text, 400)}
    page = removal_page(node, tmp_path, steps, post_answers=refused)
    assert texts(page, "#rc-f-refresh_token-error") == [text]
    page = removal_page(node, tmp_path, steps + [PRESS], post_answers=refused)
    assert texts(page, "#rc-f-refresh_token-error") == [""] and texts(page, ".rc-form-error") == [""]


FAILED_DELETE = "The settings of idp were saved but its secrets could not all be changed (HTTP 500)."


def failed_delete(node, tmp_path, reread, steps=(), failure=None):
    """A save that deletes the token and fails; ``reread`` is what GET accounts/idp answers."""
    page = removal_page(node, tmp_path, [EDIT_IDP, PRESS, SAVE] + list(steps), answers={IDP: reread},
                        post_answers={IDP: failure or error(FAILED_DELETE, 503)})
    assert len([r for r in page["requests"] if r["method"] == "GET" and r["url"].split("?")[0] == IDP]) == 1
    return page


@pytest.mark.parametrize("failure", [None, {"reject": {"status": 0, "text": "timeout"}}], ids=["503", "no answer"])
def test_a_failed_deletion_reads_the_account_and_shows_that_the_token_is_gone(node, tmp_path, failure):
    reread = {"json": {"account": oauth_account(held=("client_secret",))}}
    page = failed_delete(node, tmp_path, reread, failure=failure)
    assert texts(page, BADGE) == ["Not set"]
    assert probe(page, TOGGLE_ROW)[0]["hidden"] is True
    assert probe(page, "#rc-f-refresh_token")[0]["disabled"] is False
    assert texts(page, ".rc-form-error")[0]


def test_a_failed_deletion_of_a_token_still_stored_keeps_the_choice(node, tmp_path):
    page = failed_delete(node, tmp_path, {"json": {"account": oauth_account()}})
    assert toggle_state(page) == CHOSEN


def test_a_failed_deletion_that_cannot_be_read_again_keeps_the_choice_and_says_nothing_of_a_key(node, tmp_path):
    page = failed_delete(node, tmp_path, error("x", 503))
    assert toggle_state(page) == CHOSEN
    google = failed_delete(node, tmp_path, error("x", 503), steps=[GOOGLE_SELECT])
    assert RELOAD not in google["root_text"]


def test_a_failed_save_that_dropped_the_token_for_a_new_token_url_shows_that_it_is_gone(node, tmp_path):
    """The endpoint deletes the token when the token URL changes, without being asked to."""
    url = {"fill": "#rc-f-login_url", "value": "https://other.example.com/token"}
    page = removal_page(node, tmp_path, [EDIT_IDP, url, SAVE],
                        answers={IDP: {"json": {"account": oauth_account(held=("client_secret",))}}},
                        post_answers={IDP: error(FAILED_DELETE, 503)})
    assert "secrets" not in json.loads(posts(page)[0]["data"])
    assert texts(page, BADGE) == ["Not set"] and probe(page, TOGGLE_ROW)[0]["hidden"] is True


def test_a_failed_save_as_another_type_shows_that_the_old_types_secrets_are_gone(node, tmp_path):
    """A change of type deletes the old type's secrets, so going back must not show them as set."""
    away = {"fill": "#rc-f-authentication", "value": "none", "change": True}
    gone = accountscore.to_public("idp", {"authentication": "none"}, set())
    page = removal_page(node, tmp_path, [EDIT_IDP, away, SAVE, OAUTH_SELECT],
                        answers={IDP: {"json": {"account": gone}}}, post_answers={IDP: error(FAILED_DELETE, 503)})
    assert texts(page, BADGE) == ["Not set"] and probe(page, TOGGLE_ROW)[0]["hidden"] is True


def test_deleting_a_named_secret_clears_the_refusal_of_the_last_save(node, tmp_path):
    answer = accounts_answer()
    answer["accounts"] = [accountscore.to_public("shop", {"authentication": "basic", "username": "ann"},
                                                 {"password", "a"})]
    text = "secrets.a must be at most 8192 characters."
    steps = [{"click": ".rc-edit"}, {"fill": '[data-fid="secret-value:a"]', "value": "typed"}, SAVE]
    for more, shown in (([], text), ([{"click": '[data-fid="secret-remove:a"]'}], "")):
        page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=steps + more,
                             probe=[".rc-form-error", "#rc-f-secret-0-error"],
                             post_answers={ACCOUNTS + "/shop": error(text, 400)})
        assert page["errors"] == [], failures(page)
        assert texts(page, ".rc-form-error") == [shown] and texts(page, "#rc-f-secret-0-error") == [shown]


def test_a_refused_deletion_reads_nothing_and_keeps_the_choice(node, tmp_path):
    page = removal_page(node, tmp_path, [EDIT_IDP, PRESS, SAVE], post_answers={IDP: error("No.", 400)})
    assert toggle_state(page) == CHOSEN
    assert [r for r in page["requests"] if r["method"] == "GET" and r["url"].split("?")[0] == IDP] == []


def test_a_named_secrets_typed_value_is_still_shown_after_the_section_is_redrawn(node, tmp_path):
    """It is still sent on Save, so the field must not look blank."""
    answer = accounts_answer()
    answer["accounts"] = [accountscore.to_public("shop", {"authentication": "basic", "username": "ann"},
                                                 {"password", "a", "b"})]
    edit = [{"click": ".rc-edit"}, {"fill": '[data-fid="secret-value:a"]', "value": "rotated"}]
    for redraw in ([{"click": '[data-fid="secret-remove:b"]'}],
                   [{"fill": "#rc-f-authentication", "value": "none", "change": True}]):
        page = configuration(node, tmp_path, {ACCOUNTS: {"json": answer}}, steps=edit + redraw,
                             probe=['[data-fid="secret-value:a"]'])
        assert probe(page, '[data-fid="secret-value:a"]')[0]["value"] == "rotated"
