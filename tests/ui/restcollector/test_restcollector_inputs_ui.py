"""UI tests for restcollector's Inputs page, in a real browser.

The node harness tests (tests/test_restcollector_page_scripts.py) prove the page's logic and
wording against made-up answers; these prove what only a browser against a real splunkd shows:
the list draws the collectors splunkd holds (host only, never the query), the switch and
delete change splunkd, a user without the admin role gets a read-only list, and the palette
follows the user's theme.

Every collector is created through ``sandbox`` (``splktest_*``, deleted after each test). Rows are
found by the page's own ``data-name`` attribute, never by a substring of a row's text.
"""

import json

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk import ux
from splk.sandbox import write_user_prefs

from restcollector_ui_helpers import APP, error_answer, is_disabled

VIEW = "inputs"
ROOT = "#restcollector-inputs"
# A table once the list has loaded and drawn, or the empty message when there are no collectors.
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
ENDPOINT = "**/services/restcollector/collectors*"
READ_ONLY = ("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add, change or "
             "delete collectors. Saved state is shown only to those roles, as it can hold an API cursor or token.")


def _row(page, stanza):
    return page.locator('%s tr[data-name="%s"]' % (ROOT, stanza))


def _theme_preference(page):
    """The theme the signed-in user's pages want ("light", "dark" or None), worked out as the page's
    script does: "system default" asks the browser."""
    stored = page.evaluate(
        """async () => {
            const get = async (url) => {
                const response = await fetch(url, {credentials: "same-origin",
                                                   headers: {"X-Requested-With": "XMLHttpRequest"}});
                if (!response.ok) { throw new Error("HTTP " + response.status + " from " + url); }
                return (await response.json()).entry[0].content;
            };
            const base = "/splunkd/__raw";
            const user = (await get(base + "/services/authentication/current-context?output_mode=json")).username;
            return (await get(base + "/servicesNS/" + encodeURIComponent(user)
                              + "/user-prefs/data/user-prefs/general?output_mode=json")).theme;
        }"""
    )
    if stored == "default_system_theme":
        dark = page.evaluate("() => window.matchMedia('(prefers-color-scheme: dark)').matches")
        return "dark" if dark else "light"
    return stored if stored in ("light", "dark") else None


# ------------------------------------------------------------------ the list

def test_the_list_shows_a_collector_with_its_host_and_never_its_query(collector, open_view, shot, page_log, target):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    shot(page, "inputs-list")
    row = _row(page, made.stanza)
    expect(row).to_have_count(1)
    expect(row.locator(".rc-host")).to_have_text("splktest.invalid")
    expect(row.locator(".rc-schedule")).to_have_text("Every hour")
    expect(row.locator(".rc-schedule")).to_have_attribute("title", "3600 seconds")
    expect(row.locator(".rc-index")).to_have_text(target.test_index)
    expect(row.locator(".rc-account")).to_have_text("None")
    expect(row.locator(".rc-app")).to_have_text(APP)
    expect(row.locator(".rc-switch")).to_have_attribute("aria-checked", "true")
    expect(row.locator(".rc-switch")).to_have_attribute("aria-label", "Enable %s" % made.stanza)
    expect(row.locator(".rc-result")).not_to_have_text("")
    # The query of the URL can hold a key: it is in no part of the page.
    assert made.marker not in page.content()
    assert page_log(page).page_errors == []


def test_the_count_and_the_filter_narrow_the_table_after_a_pause(collector, open_view):
    first = collector()
    second = collector()
    page = open_view(APP, VIEW, ready=READY)
    expect(_row(page, first.stanza)).to_have_count(1)
    expect(_row(page, second.stanza)).to_have_count(1)
    page.locator(ROOT + " .rc-filter").fill(first.stanza)
    # The table is redrawn after a pause in typing and names the filter it was drawn with.
    page.wait_for_selector('%s .rc-table-wrap[data-filter="%s"]' % (ROOT, first.stanza))
    expect(_row(page, first.stanza)).to_have_count(1)
    expect(_row(page, second.stanza)).to_have_count(0)
    expect(page.locator(ROOT + " .rc-count")).to_contain_text("1 of ")
    # The host is searched too.
    page.locator(ROOT + " .rc-filter").fill("splktest.invalid")
    page.wait_for_selector('%s .rc-table-wrap[data-filter="splktest.invalid"]' % ROOT)
    expect(_row(page, first.stanza)).to_have_count(1)
    expect(_row(page, second.stanza)).to_have_count(1)
    page.locator(ROOT + " .rc-filter").fill("no-such-collector-anywhere")
    page.wait_for_selector(ROOT + ' .rc-table-wrap[data-filter="no-such-collector-anywhere"]')
    expect(page.locator(ROOT + " .rc-empty")).to_have_text('No collector matches "no-such-collector-anywhere".')
    expect(page.locator(ROOT + " .rc-filter")).to_have_value("no-such-collector-anywhere")


def test_add_edit_and_clone_are_links_that_open_the_apps_own_form(collector, open_view):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    expect(page.locator(ROOT + " .rc-add")).to_have_attribute("href", "#add")
    row = _row(page, made.stanza)
    expect(row.locator(".rc-edit")).to_have_attribute("aria-label", "Edit %s" % made.stanza)
    expect(row.locator(".rc-edit")).to_have_attribute("href", "#edit=%s" % made.stanza)
    expect(row.locator(".rc-clone")).to_have_attribute("href", "#clone=%s" % made.stanza)
    row.locator(".rc-edit").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text('Edit the collector "%s"' % made.stanza)
    # The address names the form, so a reload reopens it.
    assert page.url.endswith("#edit=%s" % made.stanza), page.url
    page.reload()
    # A whole page load gets the time open_view gives one (30 s): expect's own 5 s is too short on a busy host.
    page.wait_for_selector(ROOT + " .rc-form-title")
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text('Edit the collector "%s"' % made.stanza)


# ------------------------------------------------------------------ the switch

def test_the_switch_disables_and_enables_and_splunkd_agrees(collector, open_view, inputs):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    switch = _row(page, made.stanza).locator(".rc-switch")
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(_row(page, made.stanza).locator(".rc-state")).to_have_text("Disabled")
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Disabled "%s".' % made.stanza)
    assert is_disabled(inputs(made.stanza))
    # Focus stays on the switch after the redraw, so the keyboard can carry on.
    expect(switch).to_be_focused()
    page.keyboard.press("Space")
    expect(switch).to_have_attribute("aria-checked", "true")
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Enabled "%s".' % made.stanza)
    assert not is_disabled(inputs(made.stanza))


def test_a_refused_switch_stays_as_it_was_and_says_why(collector, open_view, inputs):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    refusal = error_answer(403, "You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can "
                                "add, change or delete collectors.")
    page.route(ENDPOINT, lambda route: route.fulfill(**refusal) if route.request.method == "POST"
               else route.continue_())
    switch = _row(page, made.stanza).locator(".rc-switch")
    switch.click()
    expect(page.locator(ROOT + " .rc-alert-text")).to_contain_text("only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add")
    expect(switch).to_have_attribute("aria-checked", "true")
    expect(switch).to_be_enabled()
    assert not is_disabled(inputs(made.stanza))


# ------------------------------------------------------------------ delete

def test_delete_asks_first_cancel_keeps_it_and_ok_removes_it(collector, open_view, inputs):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    asked = []

    def answer(accept):
        def handle(dialog):
            asked.append(dialog.message)
            dialog.accept() if accept else dialog.dismiss()
        return handle

    page.once("dialog", answer(False))
    _row(page, made.stanza).locator(".rc-delete").click()
    expect(_row(page, made.stanza)).to_have_count(1)
    assert inputs(made.stanza) is not None
    assert len(asked) == 1
    assert asked[0].startswith('Delete the collector "%s"? It stops collecting and its settings are removed.' % made.stanza)
    assert "Its saved state is kept" in asked[0]

    page.once("dialog", answer(True))
    _row(page, made.stanza).locator(".rc-delete").click()
    expect(_row(page, made.stanza)).to_have_count(0)
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Deleted "%s".' % made.stanza)
    assert len(asked) == 2
    assert inputs(made.stanza) is None


# ------------------------------------------------------------------ states

def test_an_endpoint_error_is_an_alert_with_retry_that_loads_again(collector, open_view, shot):
    collector()

    def fail(route):
        route.fulfill(**error_answer(503, "The collectors could not be read; check that Splunk is running."))

    # Open once to get a tab, then break the endpoint and load again.
    page = open_view(APP, VIEW, ready=READY)
    page.route(ENDPOINT, fail)
    page.locator(ROOT + " .rc-refresh").click()
    alert = page.locator(ROOT + " .rc-alert-text")
    expect(alert).to_have_text("The collectors could not be read; check that Splunk is running.")
    retry = page.locator(ROOT + " .rc-retry")
    expect(retry).to_be_visible()
    shot(page, "inputs-error")
    page.unroute(ENDPOINT, fail)
    retry.click()
    expect(page.locator(ROOT + " table")).to_have_count(1)
    expect(alert).to_have_text("")
    expect(retry).to_be_hidden()


def test_a_user_who_may_not_change_collectors_sees_a_read_only_list(reader_page, web, shot):
    page = reader_page()
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    shot(page, "inputs-read-only")
    expect(page.locator(ROOT + " .rc-note")).to_have_text(READ_ONLY)
    for gone in (".rc-add", ".rc-switch", ".rc-edit", ".rc-clone", ".rc-delete"):
        expect(page.locator(ROOT + " " + gone)).to_have_count(0)


# ------------------------------------------------------------------ theme

def test_the_page_follows_the_users_theme_and_loads_its_data_once(web, open_view, collector):
    collector()
    page = open_view(APP, VIEW, ready=READY)
    preference = _theme_preference(page)
    if preference is None:
        pytest.skip("signed-in user has no light/dark theme preference")
    other = "light" if preference == "dark" else "dark"
    fetched = []

    def on_request(request):
        if request.method == "GET" and request.url.split("?")[0].endswith("/services/restcollector/collectors"):
            fetched.append(request.frame.url)

    page.on("request", on_request)
    try:
        page = open_view(APP, VIEW, theme=other, ready=READY)
        page.wait_for_timeout(1000)  # a late second request would land here
    finally:
        page.remove_listener("request", on_request)
    assert "theme=%s" % preference in page.url
    assert len(fetched) == 1, "the list was fetched %d times: %r" % (len(fetched), fetched)
    assert "theme=%s" % preference in fetched[0], "fetched while still in the other theme"
    classes = page.locator(ROOT).get_attribute("class") or ""
    assert ("rc-dark" in classes.split()) == (preference == "dark"), classes


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_common_script_that_does_not_load_is_reported_not_left_loading(open_view, page, shot, theme):
    page.route("**/restcollector_common.js*", lambda route: route.abort())
    page = open_view(APP, VIEW, theme=theme, ready=ROOT + " .rc-alert")
    # The script that reloads the page in the saved theme is the one blocked, so ?theme= decides here.
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    shot(page, "inputs-common-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .rc-alert[role="alert"]')
    expect(alert).to_have_count(1)
    expect(alert).to_contain_text('"restcollector_common"')
    expect(alert).to_contain_text("Reload the page")
    expect(page.locator(ROOT)).not_to_contain_text("Loading collectors")


# ------------------------------------------------------------------ a name too long for its column

# Measured in the page: the text nodes of a cell are grouped by the top of each character's box, so a
# name drawn over five lines gives five groups. A character is found with a Range over its text node.
_LINES = """(cell) => {
    const lines = new Map();
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        for (let i = 0; i < node.data.length; i++) {
            const range = document.createRange();
            range.setStart(node, i);
            range.setEnd(node, i + 1);
            const box = range.getClientRects()[0];
            if (!box) { continue; }
            const top = Math.round(box.top);
            lines.set(top, (lines.get(top) || "") + node.data[i]);
        }
    }
    return Array.from(lines.keys()).sort((a, b) => a - b).map((top) => lines.get(top));
}"""

SHORT = "example_mock_records"
SNAKE = "a_much_longer_collector_name_for_the_weekly_billing_export_job_eu_west"
UNBROKEN = "y" * 80
# Has break characters, but its middle part alone is wider than the column.
MIXED = "billing_" + "x" * 60 + "_eu"
LONGEST = "z" * 1017
FAILED_MESSAGE = ("The API answered HTTP 401 Unauthorized; check the account's credentials. "
                  "See https://api.example.com/v2/orders/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")


def _listed(names):
    now = 1_700_000_000
    rows = []
    for name in names:
        failed = name == "failing_collector"
        rows.append({"name": name, "app": "restcollector", "enabled": True, "host": "api.example.com",
                     "interval": 300, "index": "main", "sourcetype": "restcollector", "account": "shop",
                     "last_run": {"finished": now, "ok": not failed, "records": None if failed else 5,
                                  "pages": None if failed else 1, "message": FAILED_MESSAGE if failed else ""}})
    return {"can_edit": True, "collectors": rows}


# The width a 36ch cap allows in the failed result cell's own font, measured in the page.
_CAP = """(cell) => {
    const probe = document.createElement("span");
    probe.style.cssText = "display:inline-block;width:36ch;padding:0;border:0";
    cell.appendChild(probe);
    const cap = probe.getBoundingClientRect().width;
    probe.remove();
    const style = getComputedStyle(cell);
    const content = cell.getBoundingClientRect().width - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    return {cap: cap, content: content};
}"""

# Each row's cells, left to right, with how far any of them draws past its own box.
_ROW_BOXES = """(table) => Array.from(table.querySelectorAll("tbody tr")).map((row) =>
    Array.from(row.children).map((c) => {
        const box = c.getBoundingClientRect();
        return {left: box.left, right: box.right, spill: c.scrollWidth - c.clientWidth};
    }))"""


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_collector_name_is_not_broken_in_the_middle_of_a_word(sandbox, web, shot, theme):
    # The page follows the signed-in user's saved theme over ``?theme=``, so a throwaway admin holds each one.
    user, password = sandbox.create_user(roles=["admin"], label="rcui_names_theme")
    write_user_prefs(sandbox.client, user, {"theme": theme})
    names = [SHORT, SNAKE, UNBROKEN, MIXED, LONGEST, "failing_collector"]
    answer = _listed(names)
    try:
        page = web.new_user_page(user, password)
        page.route(ENDPOINT, lambda route: route.fulfill(status=200, content_type="application/json",
                                                           body=json.dumps(answer)))
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=500)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    cell = lambda name: _row(page, name).locator("th.rc-name")  # noqa: E731
    expect(cell(SHORT)).to_have_count(1)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    shot(page, "inputs-long-names-%s" % theme)

    # A typical name is on one line, and no name cell is narrower than 14em.
    assert page.evaluate(_LINES, cell(SHORT).element_handle()) == [SHORT]
    for name in names:
        box = cell(name).evaluate("(c) => ({w: c.getBoundingClientRect().width, "
                                  "f: parseFloat(getComputedStyle(c).fontSize)})")
        assert box["w"] >= 14 * box["f"], (name[:30], box)

    # A name with break characters wraps after one of them: every line but the last ends in "_".
    snake_lines = page.evaluate(_LINES, cell(SNAKE).element_handle())
    assert "".join(snake_lines) == SNAKE
    assert len(snake_lines) > 1, snake_lines
    assert all(line.endswith("_") for line in snake_lines[:-1]), snake_lines

    # A part wider than the column breaks inside, but only after the name has broken at its "_".
    mixed_lines = page.evaluate(_LINES, cell(MIXED).element_handle())
    assert "".join(mixed_lines) == MIXED
    assert mixed_lines[0] == "billing_", mixed_lines
    assert mixed_lines[-1].endswith("_eu") or mixed_lines[-1] == "eu", mixed_lines

    # The longest legal name is shown in full and does not widen the cell past the page's list wrapper.
    assert "".join(page.evaluate(_LINES, cell(LONGEST).element_handle())) == LONGEST
    assert "".join(page.evaluate(_LINES, cell(UNBROKEN).element_handle())) == UNBROKEN
    wrap = page.locator(ROOT + " .rc-table-wrap").evaluate("(w) => w.getBoundingClientRect().width")
    assert cell(LONGEST).evaluate("(c) => c.getBoundingClientRect().width") <= wrap

    # A failed result is at least 12em wide, no wider than its 36ch cap, and wraps at spaces, not inside a
    # word; the URL, which has no space, is broken over lines rather than widening the cell.
    failed = _row(page, "failing_collector").locator(".rc-result-failed")
    size = failed.evaluate("(c) => ({w: c.getBoundingClientRect().width, f: parseFloat(getComputedStyle(c).fontSize)})")
    assert size["w"] >= 12 * size["f"], size
    cap = failed.evaluate(_CAP)
    assert cap["content"] <= cap["cap"] + 1, cap
    lines = page.evaluate(_LINES, failed.element_handle())
    text = "".join(lines)
    assert text == "Failed: " + FAILED_MESSAGE
    before_url = text.index("https://")
    # Every line that ends before the URL ends at a space: nothing is cut inside a word.
    consumed = 0
    before, holding_url = 0, 0
    for line in lines:
        consumed += len(line)
        if consumed <= before_url:
            assert line.endswith(" "), lines
            before += 1
        else:
            holding_url += 1
    assert before >= 2, lines
    # The URL alone is longer than 36ch, so it is drawn over more than one line.
    assert holding_url >= 2, lines


LIMIT_WARNING = "Incomplete: stopped at page_limit"
# The longest message a run records: discover and its items, three causes.
LONG_WARNING = ("Incomplete: discover stopped at discover_page_limit; 1000 of 1000 discovered items stopped "
                "at the 600-second paging limit per run, page_limit or a repeated next-page value")


def _stopped():
    def row(name, ok, message, records=500, pages=50):
        return {"name": name, "app": "restcollector", "enabled": True, "host": "api.example.com",
                "interval": 300, "index": "main", "sourcetype": "restcollector", "account": "shop",
                "last_run": {"finished": 1_700_000_000, "ok": ok, "records": records, "pages": pages,
                             "message": message}}
    return {"can_edit": True, "collectors": [
        row("at_page_limit", True, LIMIT_WARNING),
        row("many_causes", True, LONG_WARNING),
        row("healthy", True, ""),
        row("failing_collector", False, "the server answered HTTP 500 to the collect_url request",
            None, None)]}


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_run_that_left_pages_uncollected_is_warned_about_on_its_row(sandbox, web, shot, theme):
    # The page follows the signed-in user's saved theme over ``?theme=``, so a throwaway admin holds each one.
    user, password = sandbox.create_user(roles=["admin"], label="rcui_stop_theme")
    write_user_prefs(sandbox.client, user, {"theme": theme})
    answer = _stopped()
    try:
        page = web.new_user_page(user, password)
        page.route(ENDPOINT, lambda route: route.fulfill(status=200, content_type="application/json",
                                                           body=json.dumps(answer)))
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=500)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    cell = lambda name: _row(page, name).locator(".rc-result")  # noqa: E731
    expect(cell("at_page_limit")).to_have_text("500 records, 50 pages. " + LIMIT_WARNING)
    expect(cell("many_causes")).to_have_text("500 records, 50 pages. " + LONG_WARNING)
    expect(cell("healthy")).to_have_text("500 records, 50 pages")
    expect(cell("healthy")).to_have_class("rc-result rc-result-ok")
    expect(cell("at_page_limit")).to_have_class("rc-result rc-result-incomplete")
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes

    # The counts keep the row's colour; the warning has its own, which is not the failed one.
    colour = "(e) => getComputedStyle(e).color"
    warned = cell("at_page_limit").locator(".rc-result-warning")
    assert cell("at_page_limit").evaluate(colour) == cell("healthy").evaluate(colour)
    assert warned.evaluate(colour) not in (cell("healthy").evaluate(colour),
                                            cell("failing_collector").evaluate(colour))
    shot(page, "inputs-incomplete-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "inputs-incomplete-%s" % theme)
    # On a hovered row too, whose background differs.
    warned.hover()
    ux.assert_accessible(page, APP, VIEW, "inputs-incomplete-hover-%s" % theme)

    page.set_viewport_size({"width": 1024, "height": 900})
    wrap = page.locator(ROOT + " .rc-table-wrap")
    long_cell = cell("many_causes")
    size = long_cell.evaluate("(c) => ({w: c.getBoundingClientRect().width, "
                              "f: parseFloat(getComputedStyle(c).fontSize)})")
    assert size["w"] >= 12 * size["f"], size
    fits = long_cell.evaluate(_CAP)
    assert fits["content"] <= fits["cap"] + 1, fits
    lines = page.evaluate(_LINES, long_cell.element_handle())
    assert "".join(lines) == "500 records, 50 pages. " + LONG_WARNING
    assert len(lines) > 2, lines
    # Every line but the last ends where a word does (a space, or the hyphen of "next-page").
    assert all(line.endswith((" ", "-")) for line in lines[:-1]), lines
    for row in wrap.locator("table").evaluate(_ROW_BOXES):
        assert row[-2]["spill"] <= 0, row
        for left, right in zip(row, row[1:]):
            assert left["right"] <= right["left"] + 1, row
    # The result column is past the edge at this width: scroll to it to see it. Only after the boxes
    # are measured, as the name column stays in view and then lies over the columns scrolled under it.
    wrap.evaluate("(w) => { w.scrollLeft = w.scrollWidth; }")
    shot(page, "inputs-incomplete-narrow-%s" % theme)


def test_a_list_too_wide_for_the_page_scrolls_in_its_own_box(open_view, page, shot):
    """Narrower than every column needs: the list scrolls sideways in its focusable region, the page does
    not, and no cell draws over its neighbour."""
    answer = _listed([SHORT, SNAKE, LONGEST, "failing_collector"])
    page.route(ENDPOINT, lambda route: route.fulfill(status=200, content_type="application/json",
                                                       body=json.dumps(answer)))
    page.set_viewport_size({"width": 1024, "height": 900})
    page = open_view(APP, VIEW, ready=READY)
    expect(_row(page, SHORT)).to_have_count(1)
    wrap = page.locator(ROOT + " .rc-table-wrap")
    expect(wrap).to_have_attribute("tabindex", "0")
    expect(wrap).to_have_attribute("role", "region")
    expect(wrap).to_have_attribute("aria-label", "Collectors")
    sizes = wrap.evaluate("(w) => ({scroll: w.scrollWidth, client: w.clientWidth, "
                          "root: document.getElementById('restcollector-inputs').getBoundingClientRect().right, "
                          "right: w.getBoundingClientRect().right})")
    assert sizes["scroll"] > sizes["client"], sizes
    assert sizes["right"] <= sizes["root"] + 1, sizes
    shot(page, "inputs-long-names-narrow")
    for row in wrap.locator("table").evaluate(_ROW_BOXES):
        for left, right in zip(row, row[1:]):
            assert left["right"] <= right["left"] + 1, row
        assert all(c["spill"] <= 1 for c in row), row
    # The keyboard reaches what is off to the right.
    wrap.focus()
    for _ in range(5):
        page.keyboard.press("ArrowRight")
    expect(wrap).to_be_focused()
    page.wait_for_function("(w) => w.scrollLeft > 0", arg=wrap.element_handle())
    # Scrolled, the names stay at the box's left edge, so each row still says which collector it is.
    left = wrap.evaluate("(w) => w.getBoundingClientRect().left")
    name = _row(page, SHORT).locator("th.rc-name")
    assert abs(name.evaluate("(c) => c.getBoundingClientRect().left") - left) <= 1
    heading = wrap.locator("thead th").first
    expect(heading).to_have_text("Name")
    assert abs(heading.evaluate("(c) => c.getBoundingClientRect().left") - left) <= 1
    # Nothing scrolled under the name shows through it.
    colours = name.evaluate("(c) => getComputedStyle(c).backgroundColor")
    assert colours not in ("rgba(0, 0, 0, 0)", "transparent"), colours
    shot(page, "inputs-long-names-narrow-scrolled")
