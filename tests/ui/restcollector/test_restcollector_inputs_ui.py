"""UI tests for restcollector's Inputs page, in a real browser.

The node harness tests (tests/test_restcollector_page_scripts.py) prove the page's logic and
wording against made-up answers; these prove what only a browser against a real splunkd shows:
the list draws the collectors splunkd holds (host only, never the query), the switch, clone and
delete change splunkd, a user without the admin role gets a read-only list, and the palette
follows the user's theme.

Every collector is created through ``sandbox`` (``splktest_*``, deleted after each test). Rows are
found by the page's own ``data-name`` attribute, never by a substring of a row's text.
"""

import urllib.parse
import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import modinput_name

from restcollector_ui_helpers import APP, SCHEME, error_answer, is_disabled

VIEW = "inputs"
ROOT = "#restcollector-inputs"
# A table once the list has loaded and drawn, or the empty message when there are no collectors.
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
ENDPOINT = "**/services/restcollector/collectors*"
READ_ONLY = ("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add, change or "
             "delete collectors.")


def _row(page, stanza):
    return page.locator('%s tr[data-name="%s"]' % (ROOT, stanza))


def _theme_preference(page):
    """The signed-in user's saved theme ("light", "dark" or None), read as the page's script reads it."""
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
    text = str(stored or "").strip().lower()
    return text if text in ("light", "dark") else None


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


def test_add_and_edit_point_at_splunks_own_input_form(collector, open_view, web):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    add = page.locator(ROOT + " .rc-add").get_attribute("href")
    assert add.endswith("/manager/restcollector/data/inputs/restcollector/_new?action=edit"), add
    edit = _row(page, made.stanza).locator(".rc-edit")
    expect(edit).to_have_attribute("aria-label", "Edit %s" % made.stanza)
    href = edit.get_attribute("href")
    assert href.endswith("/manager/restcollector/data/inputs/restcollector/%s?action=edit" % made.stanza), href
    # Until the app has its own form, the links must lead somewhere that exists.
    # The link already carries the locale, so it is joined to the page's own address.
    response = page.goto(urllib.parse.urljoin(page.url, href))
    assert response is not None and response.status < 400, href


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


# ------------------------------------------------------------------ clone

def test_a_clone_is_a_disabled_copy_with_the_same_settings(collector, sandbox, open_view, inputs, shot):
    made = collector()
    clone = made.stanza + "-CLONE"
    # Tracked before the click, so a failure part-way still removes it.
    sandbox.track("modinput", modinput_name(SCHEME, clone))
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-clone").click()
    expect(_row(page, clone)).to_have_count(1)
    expect(page.locator(ROOT + " .rc-status")).to_have_text(
        'Cloned "%s" as "%s". The copy is disabled and starts with no saved state: check its settings, then '
        "enable it." % (made.stanza, clone))
    expect(_row(page, clone).locator(".rc-switch")).to_have_attribute("aria-checked", "false")
    expect(_row(page, clone).locator(".rc-result")).to_have_text("Not run yet")
    shot(page, "inputs-after-clone")
    copy, source = inputs(clone), inputs(made.stanza)
    assert copy is not None and is_disabled(copy)
    assert not is_disabled(source)
    assert copy["collect_url"] == source["collect_url"] and copy["interval"] == source["interval"]
    # A second clone is refused, and nothing new appears.
    _row(page, made.stanza).locator(".rc-clone").click()
    expect(page.locator(ROOT + " .rc-alert-text")).to_have_text(
        'A collector named "%s" already exists. Rename or delete it, then clone again.' % clone)
    expect(_row(page, clone)).to_have_count(1)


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
    shot(page, "inputs-common-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .rc-alert[role="alert"]')
    expect(alert).to_have_count(1)
    expect(alert).to_contain_text('"restcollector_common"')
    expect(alert).to_contain_text("Reload the page")
    expect(page.locator(ROOT)).not_to_contain_text("Loading collectors")
