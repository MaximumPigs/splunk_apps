"""UI tests for the saved state panel of restcollector's Inputs page, in a real browser.

The node harness tests (tests/test_restcollector_state_panel_scripts.py) prove the panel's logic and
wording against the endpoint's own code; these prove what only a browser against a real splunkd
shows: the panel reads and writes the KV store through the app's endpoint, a refusal reaches the
person in the panel, Back returns to the list, and both themes are readable (the axe scan of the
UX audit is run on the open panel, since ``ux.toml`` states can only click and select and the
panel needs a collector that has state).

The collector is disabled before its state is written, so no run can be going: a change or a delete
is refused (409) while a run is. Its URL is on ``.invalid``, which fails at once.
"""

import time

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk import ux
from splk.sandbox import modinput_name, write_user_prefs

from restcollector_ui_helpers import APP, SCHEME

VIEW = "inputs"
ROOT = "#restcollector-inputs"
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
ENDPOINT = "/services/restcollector/state"
PANEL = ROOT + " .rc-state-panel"
TEXT = PANEL + " .rc-state-text"


def read(client, stanza):
    return client.request("GET", ENDPOINT, {"collector": stanza})


def change(client, **body):
    return client.request("POST", ENDPOINT, json_body=body)


@pytest.fixture
def saved(collector, sandbox):
    """A collector that keeps ``newest`` and ``cursor``, stopped, holding ``{"newest": 1700000000}``."""
    def make(**settings):
        made = collector(state_tracking="true", state_update_expression="newest=epoch,cursor=next",
                         state_merge_expression="newest=greatest", retry_type="disabled", **settings)
        sandbox.disable_modinput(SCHEME, made.stanza)
        deadline = time.time() + 120
        while read(sandbox.client, made.stanza)["running"] and time.time() < deadline:
            time.sleep(3)   # the one run at creation has not ended yet
        change(sandbox.client, action="set", collector=made.stanza, state={"newest": 1700000000})
        return made
    return make


def open_panel(open_view, made):
    page = open_view(APP, VIEW, ready=READY)
    expect(page.locator('%s tr[data-name="%s"]' % (ROOT, made.stanza))).to_have_count(1)
    page.locator('%s [data-fid="state:%s"]' % (ROOT, made.stanza)).click()
    expect(page.locator(TEXT)).to_have_count(1)
    return page


def test_the_panel_opens_from_the_row_shows_the_record_and_back_returns_to_the_row(saved, open_view, shot):
    made = saved()
    page = open_panel(open_view, made)
    shot(page, "state-panel")
    expect(page.locator(PANEL + " .rc-form-title")).to_have_text('Saved state of "%s"' % made.stanza)
    expect(page.locator(TEXT)).to_have_value('{\n  "newest": 1700000000\n}')
    expect(page.locator(PANEL + " .rc-state-keys")).to_have_text("Keys this collector keeps: cursor, newest")
    expect(page.locator(PANEL + " .rc-state-written")).to_contain_text("Last written")
    expect(page.locator(ROOT + " .rc-list")).to_be_hidden()
    assert page.url.endswith("#state=" + made.stanza)
    page.locator(PANEL + " .rc-cancel").click()
    expect(page.locator(PANEL)).to_have_count(0)
    expect(page.locator(ROOT + " .rc-list")).to_be_visible()
    focused = page.evaluate("document.activeElement && document.activeElement.getAttribute('data-fid')")
    assert focused == "state:" + made.stanza


def test_the_address_reopens_the_panel_after_a_reload(saved, open_view):
    made = saved()
    page = open_panel(open_view, made)
    page.reload()
    # A whole page load gets the time open_view gives one (30 s): expect's own 5 s is too short on a busy host.
    page.wait_for_selector(TEXT)
    expect(page.locator(TEXT)).to_have_value('{\n  "newest": 1700000000\n}')


def test_a_change_is_saved_through_the_endpoint_and_shown_from_its_answer(saved, open_view, sandbox):
    made = saved()
    page = open_panel(open_view, made)
    page.locator(TEXT).fill('{"newest": 1700000500, "cursor": "abc"}')
    page.locator(PANEL + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved the state of "%s".' % made.stanza)
    expect(page.locator(TEXT)).to_have_value('{\n  "cursor": "abc",\n  "newest": 1700000500\n}')
    assert read(sandbox.client, made.stanza)["records"][0]["state"] == {"cursor": "abc", "newest": 1700000500}


def test_a_text_the_page_refuses_sends_nothing_and_stays_as_typed(saved, open_view, sandbox):
    made = saved()
    page = open_panel(open_view, made)
    page.locator(TEXT).fill('{"newest": ')
    page.locator(PANEL + " .rc-save").click()
    expect(page.locator(PANEL + " .rc-state-refusal")).to_contain_text("The JSON could not be read")
    expect(page.locator(TEXT)).to_have_value('{"newest": ')
    page.locator(TEXT).fill('{"bogus": 1}')
    page.locator(PANEL + " .rc-save").click()
    expect(page.locator(PANEL + " .rc-state-refusal")).to_have_text(
        "bogus is not a key this collector keeps (state_update_expression keeps: cursor, newest). "
        "Remove it, or add it to state_update_expression in Edit.")
    assert read(sandbox.client, made.stanza)["records"][0]["state"] == {"newest": 1700000000}


def test_a_change_made_since_the_page_read_is_refused_and_nothing_is_overwritten(saved, open_view, sandbox):
    made = saved()
    page = open_panel(open_view, made)
    time.sleep(1.1)   # the record's `updated` is in whole seconds
    change(sandbox.client, action="set", collector=made.stanza, state={"newest": 1700000100})
    page.locator(TEXT).fill('{"newest": 1700000900}')
    page.locator(PANEL + " .rc-save").click()
    expect(page.locator(PANEL + " .rc-state-refusal")).to_contain_text("changed after you opened it")
    assert read(sandbox.client, made.stanza)["records"][0]["state"] == {"newest": 1700000100}
    # Refresh with unsaved text asks first; accepting reads the saved state again.
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.locator(PANEL + " .rc-refresh").click()
    expect(page.locator(TEXT)).to_have_value('{\n  "newest": 1700000100\n}')
    assert asked == ["Discard your changes to the saved state? They have not been saved."]


def test_delete_asks_first_cancel_keeps_the_record_and_ok_removes_it(saved, open_view, sandbox):
    made = saved()
    page = open_panel(open_view, made)
    questions = []

    def answer(accept):
        def handle(dialog):
            questions.append(dialog.message)
            dialog.accept() if accept else dialog.dismiss()
        return handle

    page.once("dialog", answer(False))
    page.locator(PANEL + " .rc-delete").click()
    assert read(sandbox.client, made.stanza)["records"][0]["state"] == {"newest": 1700000000}
    page.once("dialog", answer(True))
    page.locator(PANEL + " .rc-delete").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Deleted the saved state of "%s".' % made.stanza)
    expect(page.locator(PANEL + " .rc-empty")).to_have_text("No saved state yet: the next run starts as a first run.")
    assert read(sandbox.client, made.stanza)["records"] == []
    assert len(questions) == 2 and questions[0] == questions[1]
    assert "This cannot be undone." in questions[0] and "first run" in questions[0]
    assert "${state.<key>}" in questions[0]


OWN_UNUSED = ("Not used by a run: this record was kept from before discover_type was set, and with discover_type a "
              "run reads only each discovered item's state. Delete it to remove it; the next run is not affected.")


def test_the_collectors_own_record_left_from_before_discover_says_a_run_ignores_it_and_deletes_alone(
        saved, open_view, sandbox, shot):
    """The item records left from when discover_type was set (the other case of the hint) need a discover run
    against the mock; the node harness covers them against the endpoint's own code."""
    made = saved()
    # splunkd validates the whole input on an update: a discover collector's URL names the item (${id}).
    sandbox.update("modinput", modinput_name(SCHEME, made.stanza), discover_type="item_list", discover_items='["g1"]',
                   collect_url="https://splktest.invalid/v1/items/${id}?apikey=%s" % made.marker)
    before = read(sandbox.client, made.stanza)   # setup asserts its premise: discover is on, the own record is left
    assert before["discover"] is True and [r["item"] for r in before["records"]] == [""], before
    page = open_panel(open_view, made)
    expect(page.locator(PANEL + " .rc-state-item")).to_have_text("The collector's own state")
    expect(page.locator(PANEL + " .rc-state-unused")).to_have_text(OWN_UNUSED)
    expect(page.locator(TEXT)).to_have_attribute("aria-describedby", page.locator(PANEL + " .rc-state-unused")
                                                  .get_attribute("id"))
    shot(page, "state-unused")
    ux.assert_accessible(page, APP, VIEW, "state-unused")
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.accept()))
    page.locator(PANEL + " .rc-delete").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Deleted the saved state of "%s".' % made.stanza)
    assert asked == ['Delete the collector\'s own saved state of "%s"? This cannot be undone. Runs do not use it while '
                     'discover_type is set, so deleting it does not affect the next run.' % made.stanza]
    assert read(sandbox.client, made.stanza)["records"] == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_panel_is_readable_in_both_themes(saved, sandbox, web, shot, theme):
    """The page follows the signed-in user's saved theme, so a throwaway admin holds each one; the
    axe scan of the UX audit is run on the open panel (a collector with state is needed to open it)."""
    made = saved()
    name, password = sandbox.create_user(roles=["admin"], label="rcui_state_theme")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    page.locator('%s [data-fid="state:%s"]' % (ROOT, made.stanza)).click()
    expect(page.locator(TEXT)).to_have_count(1)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    shot(page, "saved-state-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "saved-state-%s" % theme)
    # The textarea takes its colours from the palette in both themes: not Splunk's own for the tag.
    colours = page.locator(TEXT).evaluate("e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color]")
    assert colours[0] != colours[1]
    if theme == "dark":
        assert colours[0] != "rgb(255, 255, 255)", colours


def test_a_collector_that_keeps_no_state_says_so_and_cannot_be_saved(collector, sandbox, open_view, shot):
    made = collector(state_tracking="false", retry_type="disabled")
    sandbox.disable_modinput(SCHEME, made.stanza)
    page = open_view(APP, VIEW, ready=READY)
    page.locator('%s [data-fid="state:%s"]' % (ROOT, made.stanza)).click()
    expect(page.locator(PANEL + " .rc-note")).to_contain_text("Saved state is off for")
    expect(page.locator(PANEL + " .rc-save")).to_have_count(0)
    shot(page, "state-off")


def test_a_user_who_may_not_change_collectors_has_no_saved_state_action(reader_page, web):
    page = reader_page()
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    expect(page.locator(ROOT + " .rc-state-link")).to_have_count(0)
    page.evaluate("window.location.hash = '#state=anything'")
    page.wait_for_timeout(500)
    expect(page.locator(PANEL)).to_have_count(0)
