"""UI tests for Disable and Enable on App management, in a real browser.

Each test makes its own macros in the search app (``easyadmin_uidis_*``) and deletes them
afterwards. They check what a person sees and, after Apply, what splunkd says through the admin
REST client.
"""

import json
import time
import urllib.parse

import pytest
from playwright.sync_api import expect

from splk.rest import SplunkError

APP = "easyadmin"
VIEW = "app_management"
ROOT = "#easyadmin-apps"
READY = ROOT + " .ea-grid"
TABLE = ROOT + " table.ea-objtable"
PANEL = ROOT + " .ea-panel"


def q(name):
    return urllib.parse.quote(name, safe="")


@pytest.fixture
def macros(sandbox_client):
    made = []

    def create(count=1):
        names = []
        for _ in range(count):
            name = "easyadmin_uidis_%d_%d" % (int(time.time() * 1000), len(made))
            sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros",
                                   {"name": name, "definition": "index=_internal"})
            made.append(name)
            names.append(name)
        return names

    yield create
    for name in made:
        try:
            sandbox_client.request("DELETE", "/servicesNS/nobody/search/admin/macros/%s" % q(name))
        except SplunkError:
            pass


def _state(client, name):
    entry = client.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(name))["entry"][0]
    return str(entry["content"]["disabled"]).lower() in ("1", "true"), entry["acl"]


def _open(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    page.wait_for_selector(ROOT + ' .ea-app[data-app="search"]')
    return page


def _object(page, name):
    return page.locator('%s .ea-app[data-app="search"] .ea-object:has(.ea-object-name:text-is("%s"))' % (ROOT, name))


def _filter(page, text):
    page.locator(ROOT + " .ea-filter").fill(text)
    page.wait_for_function("([sel, text]) => { const w = document.querySelector(sel);"
                           " return !!w && w.getAttribute('data-filter') === text; }",
                           arg=[ROOT + " .ea-grid-wrap", text])


def _apply(page):
    seen = {}

    def answer(dialog):
        seen["message"] = dialog.message
        dialog.accept()
    page.once("dialog", answer)
    page.locator(ROOT + " .ea-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(READY)
    return seen.get("message")


def _badges(row):
    return [t.strip() for t in row.locator(".ea-tags .ea-badge").all_inner_texts()]


def test_disable_and_enable_two_macros_from_the_selection_bar(open_view, macros, sandbox_client, shot):
    first, second = macros(2)
    page = _open(open_view)
    _filter(page, "easyadmin_uidis_")
    for name in (first, second):
        _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
    for name in (first, second):
        assert any(b.startswith("will be disabled") for b in _badges(_object(page, name)))
        # The row is not struck through: that is for a deletion only.
        assert "ea-deleted" not in _object(page, name).get_attribute("class")
    assert "Staged 2 objects to be disabled. Apply to disable them." in page.locator(ROOT + " .ea-messages").inner_text()
    assert page.locator(ROOT + " .ea-apply").inner_text() == "Apply changes to 2 objects"
    shot(page, "app_management_staged_disable")
    # Nothing is written before Apply.
    assert _state(sandbox_client, first)[0] is False

    before = _state(sandbox_client, first)[1]
    prompt = _apply(page)
    assert prompt == "Apply changes to 2 objects: disable 2 objects?"
    for name in (first, second):
        assert _state(sandbox_client, name)[0] is True
        assert "disabled" in _badges(_object(page, name))
    after = _state(sandbox_client, first)[1]
    assert (after["owner"], after["sharing"], after["perms"]) == (before["owner"], before["sharing"], before["perms"])
    assert 'Disabled search macro "%s".' % first in page.locator(ROOT + " .ea-message.ea-success").inner_text()

    # And back: Enable stages "will be enabled".
    for name in (first, second):
        _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="enable-selected"]').click()
    assert any(b.startswith("will be enabled") for b in _badges(_object(page, first)))
    assert page.locator(ROOT + " .ea-messages").inner_text().count("Staged 2 objects to be enabled.") == 1
    assert _apply(page) == "Apply changes to 2 objects: enable 2 objects?"
    assert all(_state(sandbox_client, n)[0] is False for n in (first, second))


def test_a_mixed_selection_stages_what_it_can_and_says_what_it_left(open_view, macros, sandbox_client):
    already, fresh = macros(2)
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/disable" % q(already), {})
    page = _open(open_view)
    _filter(page, "easyadmin_uidis_")
    for name in (already, fresh):
        _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
    text = page.locator(ROOT + " .ea-messages").inner_text()
    assert "Staged 1 object to be disabled. Apply to disable it." in text
    assert "1 was already disabled." in text
    assert not [b for b in _badges(_object(page, already)) if b.startswith("will be")]
    assert any(b.startswith("will be disabled") for b in _badges(_object(page, fresh)))


def test_the_cross_on_the_badge_unstages_and_focus_stays_on_the_name(open_view, macros):
    (name,) = macros()
    page = _open(open_view)
    _filter(page, name)
    _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
    cross = _object(page, name).locator("button.ea-discard-one")
    assert cross.get_attribute("aria-label") == "Discard staged change: will be disabled (%s)" % name
    cross.click()
    assert not [b for b in _badges(_object(page, name)) if b.startswith("will be")]
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    assert page.evaluate("document.activeElement.getAttribute('data-fid')").startswith("open:")
    assert page.evaluate("document.activeElement.textContent") == name


def test_the_panel_button_disables_then_enables_and_keeps_staging_reversible(open_view, macros, sandbox_client):
    (name,) = macros()
    page = _open(open_view)
    _filter(page, name)
    _object(page, name).locator(".ea-object-name").click()
    page.wait_for_selector(PANEL + " .ea-panel-actions")
    button = page.locator(PANEL + ' button[data-fid="panel-toggle"]')
    assert button.inner_text() == "Disable object" and button.is_enabled()
    button.click()
    assert "Staged: will be disabled. Apply to make the change." in page.locator(PANEL).inner_text()
    untoggle = page.locator(PANEL + ' button[data-fid="panel-untoggle"]')
    assert untoggle.inner_text() == "Keep enabled"
    untoggle.click()
    assert page.locator(PANEL + ' button[data-fid="panel-toggle"]').inner_text() == "Disable object"
    assert page.locator(ROOT + " .ea-apply").is_disabled()
    page.locator(PANEL + ' button[data-fid="panel-toggle"]').click()
    assert _apply(page) == "Apply changes to 1 object: disable 1 object?"
    assert _state(sandbox_client, name)[0] is True
    _object(page, name).locator(".ea-object-name").click()
    page.wait_for_selector(PANEL + ' button[data-fid="panel-toggle"]')
    assert page.locator(PANEL + ' button[data-fid="panel-toggle"]').inner_text() == "Enable object"
    page.locator(PANEL + ' button[data-fid="panel-toggle"]').click()
    assert page.locator(PANEL + ' button[data-fid="panel-untoggle"]').inner_text() == "Keep disabled"
    assert _apply(page) == "Apply changes to 1 object: enable 1 object?"
    assert _state(sandbox_client, name)[0] is False


def test_an_object_that_cannot_be_toggled_shows_the_button_disabled_with_the_reason(open_view, sandbox_client):
    stamp = int(time.time() * 1000)
    stanza, cls = "easyadmin_uidis_st_%d" % stamp, "easyadmin_uidis_%d" % stamp
    sandbox_client.request("POST", "/servicesNS/nobody/search/data/props/extractions",
                           {"name": cls, "stanza": stanza, "type": "EXTRACT", "value": r"pq=(?<pq>\d+)"})
    name = "%s : EXTRACT-%s" % (stanza, cls)
    try:
        page = _open(open_view)
        _filter(page, cls)
        _object(page, name).locator(".ea-object-name").click()
        page.wait_for_selector(PANEL + ' button[data-fid="panel-toggle"]')
        button = page.locator(PANEL + ' button[data-fid="panel-toggle"]')
        assert button.is_disabled()
        reason = page.locator(PANEL + " .ea-toggle-reason")
        assert reason.inner_text() == "Splunk cannot disable or enable objects of this type through its REST API."
        expect(reason).to_be_visible()
        # The bar says so too, for a selection of it.
        _object(page, name).locator(".ea-select").check()
        page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
        assert "1 object cannot be disabled here" in page.locator(ROOT + " .ea-messages").inner_text()
        assert page.locator(ROOT + " .ea-apply").is_disabled()
    finally:
        try:
            sandbox_client.request("DELETE", "/servicesNS/nobody/search/data/props/extractions/%s" % q(name))
        except SplunkError:
            pass


def test_the_table_shows_the_staged_disable_in_the_state_column(open_view, macros, shot):
    (name,) = macros()
    page = _open(open_view)
    _filter(page, name)
    _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
    page.locator(ROOT + ' button[data-fid="view:table"]').click()
    page.wait_for_selector(TABLE)
    row = page.locator('%s tr.ea-row:has(.ea-object-name:text-is("%s"))' % (TABLE, name))
    assert "will be disabled" in row.inner_text()
    assert "ea-deleted" not in (row.get_attribute("class") or "")
    shot(page, "app_management_table_staged_disable")


STATE_MENU = ROOT + " select.ea-state-filter"


def _choose_state(page, value):
    """Pick a State and wait for the grid drawn with it."""
    page.locator(STATE_MENU).select_option(value)
    page.wait_for_function("([sel, text]) => { const w = document.querySelector(sel);"
                           " return !!w && w.getAttribute('data-state-filter') === text; }",
                           arg=[ROOT + " .ea-grid-wrap", value])


def test_the_state_filter_lists_only_disabled_objects_then_only_enabled_ones(open_view, macros, sandbox_client, shot):
    parked, live = macros(2)
    sandbox_client.request("POST", "/servicesNS/nobody/search/admin/macros/%s/disable" % q(parked), {})
    page = _open(open_view)
    _filter(page, "easyadmin_uidis_")
    assert page.locator(STATE_MENU + " option").all_inner_texts() == ["Any state", "Disabled", "Enabled"]
    assert _object(page, parked).count() == 1 and _object(page, live).count() == 1

    _choose_state(page, "disabled")
    assert _object(page, parked).count() == 1 and _object(page, live).count() == 0
    sentence = page.locator(ROOT + " .ea-summary").inner_text().split(").")[0]
    assert sentence.startswith("Showing 1 app and 1 object (") and sentence.endswith(", state Disabled"), sentence
    shot(page, "app_management_state_disabled")

    # The same list in the table, with the grey badge in the State column.
    page.locator(ROOT + ' button[data-fid="view:table"]').click()
    page.wait_for_selector(TABLE)
    rows = page.locator(TABLE + " tr.ea-row .ea-object-name").all_inner_texts()
    assert rows == [parked], rows
    page.locator(ROOT + ' button[data-fid="view:boxes"]').click()
    page.wait_for_selector(ROOT + " .ea-grid")

    # A staged Enable does not take the object off the Disabled list: the saved state is what is tested.
    _object(page, parked).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="enable-selected"]').click()
    assert any(b.startswith("will be enabled") for b in _badges(_object(page, parked)))
    assert _object(page, parked).count() == 1
    # A ticked object stays listed whatever the filters say (#358), so untick it before the next filter.
    page.locator(ROOT + ' button[data-fid="clear-selection"]').click()

    _choose_state(page, "enabled")
    assert _object(page, parked).count() == 0 and _object(page, live).count() == 1

    # Nothing matches: the page says which filters are on.
    _filter(page, "easyadmin_uidis_zzz")
    assert 'No objects match the filters: "easyadmin_uidis_zzz", state Enabled' in page.locator(ROOT).inner_text()
    _choose_state(page, "any")


def test_a_disable_that_could_not_be_checked_is_shown_applied_with_its_note(open_view, macros, sandbox_client, shot):
    """A read back cannot be made to fail on a real Splunk, so the disable is made for real and only
    the note is put into its answer; the unit tests hold what the handler does when it fails."""
    (name,) = macros(1)
    page = _open(open_view)
    _filter(page, name)
    _object(page, name).locator(".ea-select").check()
    page.locator(ROOT + ' button[data-fid="disable-selected"]').click()
    note = ('Disabled search macro "%s". Saved, but Splunk could not be asked for its new state to check it '
            '(splunkd returned HTTP 503). Reload to see what Splunk holds.' % name)
    sent = []

    def handle(route):
        if route.request.method != "POST":
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        sent.append(dict(document["results"][0]))
        document["results"][0].update({"message": note, "unchecked": True})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/apps?**", handle)

    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .ea-apply").click()
    box = page.locator(ROOT + " .ea-messages .ea-message.ea-info", has_text="Applied changes")
    expect(box.locator("div")).to_have_text(["Applied changes to 1 object:", note])
    page.locator(ROOT + " .ea-busy").wait_for(state="detached")
    page.wait_for_selector(READY)
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-message.ea-error")).to_have_count(0)
    # The server said it had checked: the note above is the only thing this test put in.
    assert [(r["status"], r["unchecked"]) for r in sent] == [("applied", False)]
    assert _state(sandbox_client, name)[0] is True
    for theme in ("light", "dark"):
        page.locator(ROOT).evaluate("(root, dark) => root.classList.toggle('ea-dark', dark)", theme == "dark")
        shot(page, "app_management-unchecked-apply-%s" % theme)
