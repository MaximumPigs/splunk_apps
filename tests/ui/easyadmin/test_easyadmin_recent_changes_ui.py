"""UI tests for easyadmin's Recent changes page, in a real browser.

The live tests prove what the page's search returns; these prove what only a browser
shows: the table lists a change made through the app, each filter narrows it, a range
with nothing in it says so, a user who cannot search _internal is told why instead of
seeing an empty table, and the page follows the user's light/dark theme.

Every change is made to a throwaway ``splktest_`` role or user from ``sandbox``. The rows
are found by the role's name cell with ``:text-is()``: the log is full of other tests' lines.
"""

import json
import re
import time

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import write_user_prefs

APP = "easyadmin"
VIEW = "recent_changes"
TABLE = "#ea_changes"
# The table exists only once the search has returned rows.
READY = TABLE + " table"
NO_ACCESS = 'h3:text-is("You cannot search the index that holds this log")'
EMPTY = "No changes made through Easy Admin match these filters in this time range"
ROLES_ENDPOINT = "/services/easyadmin/roles"
# A day in 2020, long before anything in the log: a range that holds no change.
LONG_AGO = [("form.ea_time.earliest", "1577836800"), ("form.ea_time.latest", "1577923200")]
CHECKING = "Checking whether you can search the index that holds the change log..."
CHECK_FAILED = 'h3:text-is("Could not check whether you can search the index that holds this log")'
# Every search the dashboard dispatches (the access check first): Splunk Web posts to search/v2/jobs.
DISPATCH = re.compile(r".*/search/(?:v2/)?jobs(?:\?.*)?$")


@pytest.fixture
def role(sandbox):
    return sandbox.create_role(label="easyadmin_rcui", srchIndexesAllowed="main")


def _edit(sandbox, role):
    """Edit the role through the app's own endpoint (as the owner's token) and wait until it is searchable."""
    client = sandbox.client
    model = client.request("GET", ROLES_ENDPOINT)
    previous = next(t for t in model["tabs"] if any(f["name"] == "srchFilter" for f in t["fields"]))["values"][role]["srchFilter"]["value"]
    summary = client.request("POST", ROLES_ENDPOINT, json_body={"changes": [
        {"role": role, "field": "srchFilter", "value": "index=main", "previous": previous}]})
    assert summary["updated"] == 1, summary
    deadline = time.time() + 90
    spl = 'search index=_internal source=*easyadmin.log "role=%s" | head 1' % role
    while not client.oneshot(spl, earliest="-15m", latest="now"):
        assert time.time() < deadline, "the change never reached _internal"
        time.sleep(3)


def _pick(page, label, value):
    """Choose an option of one of Splunk's own dropdowns, as a person would."""
    page.locator('.input-dropdown:has(label:text-is("%s")) button[data-test="select"]' % label).click()
    page.locator('[data-test="option"][data-test-value="%s"]' % value).click()


def _row(page, role):
    return page.locator(TABLE + ' tbody tr:has(td:text-is("%s"))' % role)


def test_a_change_is_listed_and_the_filters_narrow_the_table(sandbox, role, open_view, shot, page_log):
    _edit(sandbox, role)
    page = open_view(APP, VIEW, ready=READY, settle_ms=1000)
    shot(page, "recent_changes-table")
    row = _row(page, role)
    row.wait_for()
    cells = [c.strip() for c in row.locator("td").all_inner_texts()]
    # Time, User, Page, Action, Changed, Result, Details.
    assert cells[2:6] == ["Role management", "Edit role", role, "Applied"], cells
    assert cells[6].startswith("updated ") and "srchFilter" in cells[6]
    # The count says how many, with a thousands separator, and the Time cell stays on one line.
    # The count is set when the search is done, which can be just after the rows show: wait for
    # the visible line (a hidden one still holds the raw $ea_count_text$ token).
    expect(page.locator('p:visible:has-text("in this time range, newest first")').first).to_contain_text(
        re.compile(r"^[\d,]+ changes? in this time range, newest first\."))
    time_cell = row.locator("td").first
    assert time_cell.evaluate("el => getComputedStyle(el).whiteSpace") == "nowrap"
    assert time_cell.bounding_box()["height"] < 2 * row.locator("td").nth(1).bounding_box()["height"] + 40
    assert [h.strip() for h in page.locator(TABLE + " th").all_inner_texts()][:6] == [
        "Time", "User", "Page", "Action", "Changed", "Result"]

    # Another action leaves this row out; its own action brings it back.
    _pick(page, "Action", "edit_user")
    row.wait_for(state="detached")
    shot(page, "recent_changes-filtered-by-action")
    _pick(page, "Action", "edit_role")
    row.wait_for()
    assert not page.get_by_text(CHECKING).is_visible()
    assert page_log(page).page_errors == []


def test_a_range_with_no_changes_says_so(web, page, shot):
    try:
        web.open_view(page, APP, VIEW, params=LONG_AGO)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    page.get_by_text(EMPTY).wait_for()
    shot(page, "recent_changes-empty")
    # The explanation about access is not shown to someone who has access.
    assert not page.locator(NO_ACCESS).is_visible()


def test_a_user_who_cannot_search_internal_is_told_why(sandbox, web, shot):
    narrow = sandbox.create_role(label="easyadmin_rcui_narrow", imported_roles="user", srchIndexesAllowed="main")
    # The app is for administrators; read access is what lets this user open the page at all.
    acl = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    sandbox.set_app_permissions(APP, read=list((acl.get("perms") or {}).get("read") or []) + [narrow])
    name, password = sandbox.create_user(roles=[narrow], label="easyadmin_rcui_narrow")
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=NO_ACCESS)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the narrow user failed: %s" % exc)
    shot(page, "recent_changes-no-access")
    # A retrying assertion: the view may still be filling in when the heading has appeared.
    expect(page.locator("body")).to_contain_text("_internal")
    expect(page.locator("body")).to_contain_text("ask an administrator", ignore_case=True)
    # No table, no filters, and no "no changes" message: there is nothing to filter or to count.
    page.wait_for_timeout(1500)
    # (Splunk keeps a panel whose token is unmet in the page, hidden: so check what is visible.)
    assert not page.locator(TABLE + " table").is_visible()
    assert not page.locator('.input-dropdown label:text-is("User")').is_visible()
    assert not page.get_by_text(EMPTY).is_visible()
    assert not page.get_by_text(CHECKING).is_visible()


def test_the_table_fits_its_panel_at_1280_px(open_view, shot):
    """Names and JSON in User, Changed and Details have no space to wrap at: without the
    stylesheet the table was 1,465 px in a 1,260 px panel and Details sat behind a scrollbar."""
    page = open_view(APP, VIEW, ready=READY, settle_ms=1000)
    page.set_viewport_size({"width": 1280, "height": 900})
    page.wait_for_timeout(500)
    shot(page, "recent_changes-1280", full_page=False)
    table = page.locator(READY).bounding_box()
    panel = page.locator(TABLE).bounding_box()
    assert table["x"] + table["width"] <= panel["x"] + panel["width"] + 1, (table, panel)
    # Page, Action and Result keep whole words: no "Applie d".
    result = page.locator(TABLE + ' tbody td:nth-child(6):text-is("Applied")').first
    assert result.evaluate("el => getComputedStyle(el).overflowWrap") != "anywhere"


def _dispatches(page, answer):
    """Route every search dispatch of the tab to ``answer(route)``; other requests pass."""
    def handle(route):
        if route.request.method == "POST":
            answer(route)
        else:
            route.continue_()
    page.route(DISPATCH, handle)


def test_the_page_says_it_is_checking_access_while_the_check_runs(web, page, shot):
    held = []
    _dispatches(page, held.append)
    try:
        web.open_view(page, APP, VIEW, ready_selector="text=" + CHECKING)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    shot(page, "recent_changes-checking")
    assert held, "the access check was never dispatched"
    assert not page.locator(NO_ACCESS).is_visible()
    assert not page.locator(CHECK_FAILED).is_visible()
    for route in held:
        route.abort()


def test_a_check_that_splunk_refuses_says_so_and_what_to_do(web, page, shot):
    """A dispatch splunkd refuses (a search quota, no right to search) raises the search's error event."""
    _dispatches(page, lambda route: route.fulfill(status=503, content_type="application/json", body=json.dumps(
        {"messages": [{"type": "ERROR", "text": "The maximum number of concurrent searches has been reached."}]})))
    try:
        web.open_view(page, APP, VIEW, ready_selector=CHECK_FAILED)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    shot(page, "recent_changes-check-failed")
    expect(page.locator("body")).to_contain_text("Reload the page")
    expect(page.locator("body")).to_contain_text("ask an administrator")
    # Not "checking" for ever, and nothing to filter.
    assert not page.get_by_text(CHECKING).is_visible()
    assert not page.locator('.input-dropdown label:text-is("User")').is_visible()
    assert not page.locator(NO_ACCESS).is_visible()


_DARK_JS = """() => {
    const lin = (v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); };
    const body = document.querySelector('.dashboard-body') || document.body;
    for (let n = body.parentNode; n && n.nodeType === 1; n = n.parentNode) {
        const m = /rgba?\\(\\s*([\\d.]+)[,\\s]+([\\d.]+)[,\\s]+([\\d.]+)(?:[,\\s/]+([\\d.]+%?))?/.exec(getComputedStyle(n).backgroundColor);
        if (m && !(m[4] !== undefined && parseFloat(m[4]) === 0)) {
            return 0.2126 * lin(m[1]) + 0.7152 * lin(m[2]) + 0.0722 * lin(m[3]) < 0.2;
        }
    }
    return false;
}"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_page_follows_the_users_theme(sandbox, web, shot, theme):
    """With no ?theme=, a Classic dashboard draws light; the page reloads once in the saved theme."""
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_rcui_theme")
    # Written directly: the user is deleted at the end, so there is nothing to put back.
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    shot(page, "recent_changes-theme-%s" % theme)
    assert page.evaluate(_DARK_JS) == (theme == "dark")
    if theme == "dark":
        # It asked for the theme once (and a URL that names it is never reloaded again).
        assert "theme=dark" in page.url
