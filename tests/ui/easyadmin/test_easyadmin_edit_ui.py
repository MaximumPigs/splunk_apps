"""UI tests for editing on easyadmin's role management page, in a real browser.

``test_easyadmin_ui.py`` is read-only. These click, type and save, so every
change lands on roles created through ``sandbox`` (named ``splktest_*``),
which are deleted after each test. The environment guard snapshots every
role, user and app permission around each test and fails any test that
leaves something changed; tests that could touch a real role (the own-role
warning) also record it with ``sandbox.remember`` so it is put back.

Each test checks the page (what a person sees) and, after a save, splunkd
itself through the admin REST client (what was really written).
"""

import json
import re

import pytest

from playwright.sync_api import expect

from splk import ui as splk_ui

APP = "easyadmin"
VIEW = "role_management"
ROOT = "#easyadmin-roles"
READY = ROOT + " table.ea-table"


# ------------------------------------------------------------------ helpers

def _box(page, role, item, field="srchIndexesAllowed"):
    """The checkbox for one role, attribute and item (the app's own data attributes)."""
    return page.locator('%s input[data-role="%s"][data-field="%s"][data-item="%s"]'
                        % (ROOT, role, field, item))


def _setting(page, role, field):
    return page.locator('%s .ea-setting-input[data-role="%s"][data-field="%s"]'
                        % (ROOT, role, field))


def _cell(locator):
    """The table cell around an input, which carries ea-changed / ea-effective."""
    return locator.locator("xpath=ancestor::td[1]")


def _classes(locator):
    return (locator.get_attribute("class") or "").split()


def _column_header(page, name):
    """A column header by its exact name (has_text is a substring match and finds the wrong one)."""
    return page.locator('%s th.ea-column:has(.ea-column-name:text-is("%s"))' % (ROOT, name))


def _background(locator):
    return locator.evaluate("el => getComputedStyle(el).backgroundColor")


def _add_column(page, name):
    page.locator(ROOT + " input.ea-add").fill(name)
    page.locator(ROOT + " input.ea-add").press("Enter")


_HIDE_BOXES = {"internal": "ea-hide-internal", "disabled": "ea-hide-disabled",
               "rows": "ea-hide-empty-rows", "columns": "ea-hide-empty-columns"}


def _hide(page, which, on):
    """Set one of the hide boxes ("internal", "disabled", "rows", "columns") and wait for the redraw.

    The grid carries a ``data-hide`` stamp naming the boxes it was drawn with, so the
    wait is for the stamp the boxes now call for, not for a pause.
    """
    page.locator("%s input.%s" % (ROOT, _HIDE_BOXES[which])).set_checked(on)
    page.wait_for_function(
        """() => {
            const root = document.querySelector('#easyadmin-roles');
            const names = [['internal', '.ea-hide-internal'], ['disabled', '.ea-hide-disabled'],
                           ['rows', '.ea-hide-empty-rows'], ['columns', '.ea-hide-empty-columns']];
            const want = names.filter(n => { const b = root.querySelector('input' + n[1]);
                                             return b && b.checked; }).map(n => n[0]).join(',');
            const wrap = root.querySelector('.ea-table-wrap');
            return !!wrap && wrap.getAttribute('data-hide') === want;
        }""")


def _show_internal(page):
    """Untick Hide internal indexes, which is ticked when the page opens."""
    if page.locator(ROOT + " input.ea-hide-internal").is_checked():
        _hide(page, "internal", False)
    return page


def _columns(page):
    """The column names drawn, exactly."""
    return [n.strip() for n in page.locator(ROOT + " .ea-column-name").all_inner_texts()]


def _note(page):
    return page.locator(ROOT + " .ea-hidden-note").inner_text().strip()


def _open_tab(page, label):
    page.locator(ROOT + " .ea-tab", has_text=label).first.click()
    page.wait_for_selector(READY)


def _review_text(page):
    """What the Review changes panel says: its summary, then each note, as the old confirmation did."""
    summary = page.locator(ROOT + " .ea-review-summary").inner_text()
    notes = page.locator(ROOT + " .ea-review-note").all_inner_texts()
    return "\n\n".join([summary] + notes)


def _reach(question, role):
    """The review's text for a save of one role nobody holds (item 205): the question, then the note
    of who the save reaches. A sandbox role has no users, so the note says 0 users."""
    return ('%s\n\nTakes effect immediately for the users holding these roles directly: "%s" (0 users).'
            % (question, role))


def _save(page, accept=True):
    """Click Save; read the review; Apply (or Keep editing). Returns the review's text."""
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_selector(ROOT + " .ea-review")
    message = _review_text(page)
    if not accept:
        page.locator(ROOT + " .ea-review-keep").click()
        page.locator(ROOT + " .ea-review").wait_for(state="detached")
        return message
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    # After a save the page shows its message, then calls load(), which
    # first re-renders the OLD model with "Working..." and only later the
    # new one. The message alone appears during that intermediate render,
    # so also wait for "Working..." to go: only then is the new model shown.
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    return message


def _role(splunk_client, role):
    return splunk_client.request("GET", "/services/authorization/roles/%s" % role)["entry"][0]["content"]


def _as_set(value):
    if value in (None, ""):
        return set()
    return set(value) if isinstance(value, list) else {value}


@pytest.fixture
def role(sandbox):
    """A throwaway role with only the main index, created before the page opens."""
    return sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main")


@pytest.fixture
def roles_page(open_view, role):
    # Internal indexes are hidden when the page opens; most tests tick _internal.
    return _show_internal(open_view(APP, VIEW, ready=READY))


# ------------------------------------------------------- pending changes

def test_ticking_marks_the_cell_and_counts_the_change(roles_page, role, shot):
    """An unsaved change is outlined, counted on its tab and on the Save button."""
    page = roles_page
    box = _box(page, role, "_internal")
    assert not box.is_checked()
    assert page.locator(ROOT + " .ea-save").is_disabled()

    box.check()
    shot(page, "edit-pending-change")
    assert "ea-changed" in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-tab-active .ea-tab-count").inner_text() == "1"
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"

    # Flipping it back means there is nothing to save.
    box.uncheck()
    assert "ea-changed" not in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_discard_drops_every_pending_change(roles_page, role):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Capabilities")
    _box(page, role, "schedule_search", field="capabilities").check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    page.locator(ROOT + " .ea-discard").click()
    assert not _box(page, role, "schedule_search", field="capabilities").is_checked()
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.locator(ROOT + " .ea-tab-count").count() == 0


def test_reload_keeps_pending_changes(roles_page, role):
    page = roles_page
    _box(page, role, "_internal").check()
    page.locator(ROOT + " .ea-actions button", has_text="Reload").click()
    page.wait_for_selector(READY)
    box = _box(page, role, "_internal")
    assert box.is_checked() and "ea-changed" in _classes(_cell(box))


def test_leaving_with_unsaved_changes_asks_first(roles_page, role):
    """The browser asks before a page with unsaved changes is left."""
    page = roles_page
    _box(page, role, "_internal").check()
    seen = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.accept()
    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    assert seen == ["beforeunload"]


# ---------------------------------------------------------------- saving

def test_save_writes_the_change_to_splunkd(roles_page, role, sandbox_client, shot):
    """Save confirms, applies, reports success, and the cell becomes a plain tick."""
    page = roles_page
    _box(page, role, "_internal").check()
    message = _save(page)
    shot(page, "edit-saved")

    assert message == _reach("Apply 1 change(s) to 1 role(s)?", role)
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Updated 1 role(s)."
    box = _box(page, role, "_internal")
    assert box.is_checked() and "ea-changed" not in _classes(_cell(box))
    assert _as_set(_role(sandbox_client, role)["srchIndexesAllowed"]) == {"main", "_internal"}


def test_one_save_covers_every_tab(roles_page, role, sandbox_client):
    """Changes on several tabs go in one save, one confirmation."""
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Capabilities")
    _box(page, role, "schedule_search", field="capabilities").check()
    _open_tab(page, "Inheritance")
    _box(page, role, "user", field="imported_roles").check()
    _open_tab(page, "Resources")
    quota = _setting(page, role, "srchJobsQuota")
    quota.fill("7")
    quota.press("Tab")

    assert _save(page) == _reach("Apply 4 change(s) to 1 role(s)?", role)
    content = _role(sandbox_client, role)
    assert "_internal" in _as_set(content["srchIndexesAllowed"])
    assert "schedule_search" in _as_set(content["capabilities"])
    assert _as_set(content["imported_roles"]) == {"user"}
    assert str(content["srchJobsQuota"]) == "7"


def test_show_selector_switches_the_attribute(roles_page, role, sandbox_client):
    """The Indexes tab's Show selector edits the chosen attribute."""
    page = roles_page
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesDefault")
    page.wait_for_selector(READY)
    box = _box(page, role, "_internal", field="srchIndexesDefault")
    box.check()
    _save(page)
    content = _role(sandbox_client, role)
    assert _as_set(content.get("srchIndexesDefault")) == {"_internal"}
    assert _as_set(content["srchIndexesAllowed"]) == {"main"}


def test_text_and_list_settings_save(roles_page, role, sandbox_client):
    """A text setting is typed as is; a list is typed comma-separated, repeats dropped."""
    page = roles_page
    _open_tab(page, "Restrictions")
    search_filter = _setting(page, role, "srchFilter")
    search_filter.fill("sourcetype=splktest")
    search_filter.press("Tab")
    _open_tab(page, "Providers")
    providers = _setting(page, role, "srchFederatedProvidersAllowed")
    providers.fill("splktest_a, splktest_b, splktest_a")
    providers.press("Tab")
    _save(page)

    content = _role(sandbox_client, role)
    assert content["srchFilter"] == "sourcetype=splktest"
    assert _as_set(content["srchFederatedProvidersAllowed"]) == {"splktest_a", "splktest_b"}


def _discard(page, role, field):
    """The per-field discard button inside a settings cell (never found by its text)."""
    return _cell(_setting(page, role, field)).locator(".ea-discard-one")


def _is_focused(locator):
    return locator.evaluate("n => n === document.activeElement")


def test_each_staged_setting_has_its_own_discard_button(roles_page, role, sandbox_client, shot):
    """A staged free-text change has an x that drops that change alone."""
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Resources")
    assert page.locator(ROOT + " .ea-discard-one").count() == 0

    quota = _setting(page, role, "srchJobsQuota")
    window = _setting(page, role, "srchTimeWin")
    quota_before = quota.input_value()
    window_before = window.input_value()
    quota.fill("7")
    quota.press("Tab")
    window.fill("1234")
    window.press("Tab")
    assert _discard(page, role, "srchJobsQuota").count() == 1
    assert _discard(page, role, "srchTimeWin").count() == 1
    assert _discard(page, role, "srchJobsQuota").get_attribute("aria-label") == (
        "Discard the unsaved change to Standard user search limit for " + role)
    # A cell nobody changed has no button.
    assert _discard(page, role, "srchDiskQuota").count() == 0
    shot(page, "edit-setting-discard")

    _discard(page, role, "srchJobsQuota").click()
    assert quota.input_value() == quota_before
    assert "ea-changed" not in _classes(_cell(quota))
    assert _discard(page, role, "srchJobsQuota").count() == 0
    assert _is_focused(quota)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"
    assert page.locator(ROOT + " .ea-tab-active .ea-tab-count").inner_text() == "1"
    assert "ea-changed" in _classes(_cell(window))
    assert _discard(page, role, "srchTimeWin").count() == 1

    assert _save(page) == _reach("Apply 2 change(s) to 1 role(s)?", role)
    content = _role(sandbox_client, role)
    assert str(content["srchTimeWin"]) == "1234"
    assert str(content["srchJobsQuota"]) == quota_before
    assert "_internal" in _as_set(content["srchIndexesAllowed"])


def test_typing_more_then_discarding_drops_the_staged_change(roles_page, role):
    """Clicking the x while still typing blurs the input first; the click must still land."""
    page = roles_page
    _open_tab(page, "Restrictions")
    search_filter = _setting(page, role, "srchFilter")
    before = search_filter.input_value()
    search_filter.fill("sourcetype=splktest_one")
    search_filter.press("Tab")
    assert _discard(page, role, "srchFilter").count() == 1

    search_filter.fill("sourcetype=splktest_two")   # no Tab: still editing
    _discard(page, role, "srchFilter").click()
    assert search_filter.input_value() == before
    assert "ea-changed" not in _classes(_cell(search_filter))
    assert _discard(page, role, "srchFilter").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.locator(ROOT + " .ea-tab-count").count() == 0


def test_discarding_a_list_setting_puts_back_the_list(roles_page, role):
    page = roles_page
    _open_tab(page, "Providers")
    providers = _setting(page, role, "srchFederatedProvidersAllowed")
    before = providers.input_value()
    providers.fill("splktest_a, splktest_b")
    providers.press("Tab")
    assert _discard(page, role, "srchFederatedProvidersAllowed").count() == 1

    _discard(page, role, "srchFederatedProvidersAllowed").click()
    assert providers.input_value() == before
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_add_a_column_by_name(roles_page, role, sandbox_client):
    """A typed name becomes a highlighted 'added here' column that can be ticked and saved."""
    page = roles_page
    _add_column(page, "splktest_added_index")
    header = _column_header(page, "splktest_added_index")
    assert header.locator(".ea-badge").inner_text() == "added here"
    assert "ea-column-added" in _classes(header)

    _box(page, role, "splktest_added_index").check()
    _save(page)
    assert "splktest_added_index" in _as_set(_role(sandbox_client, role)["srchIndexesAllowed"])
    # After the reload it is an entry this instance has no index for, and an ordinary column.
    header = _column_header(page, "splktest_added_index")
    assert header.locator(".ea-badge").inner_text() == "not known here"
    assert "ea-column-added" not in _classes(header)
    assert "ea-added" not in _classes(_cell(_box(page, role, "splktest_added_index")))


def test_added_column_is_highlighted_until_discarded(roles_page, role, shot):
    """The request: an added column is highlighted until it is applied or discarded."""
    page = roles_page
    discard = page.locator(ROOT + " .ea-discard")
    assert discard.is_disabled()

    _add_column(page, "splktest_added_index")
    header = _column_header(page, "splktest_added_index")
    cell = _cell(_box(page, role, "splktest_added_index"))
    assert "ea-column-added" in _classes(header)
    assert "ea-added" in _classes(cell)
    # The colour differs from an ordinary column's (not only a class), and the badge stays.
    ordinary_header = _column_header(page, "_internal")
    ordinary_cell = _cell(_box(page, role, "_internal"))
    assert _background(header) != _background(ordinary_header)
    assert _background(cell) != _background(ordinary_cell)
    assert header.locator(".ea-badge").inner_text() == "added here"
    shot(page, "edit-added-column")

    # Nothing to save, but there is something to discard, from the click on.
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert discard.is_enabled()

    # A tick in it keeps both the highlight and the changed outline, and survives Reload.
    _box(page, role, "splktest_added_index").check()
    assert "ea-added" in _classes(cell) and "ea-changed" in _classes(cell)
    page.locator(ROOT + " .ea-actions button", has_text="Reload").click()
    page.wait_for_selector(READY)
    assert "ea-column-added" in _classes(_column_header(page, "splktest_added_index"))
    assert _box(page, role, "splktest_added_index").is_checked()

    discard.click()
    assert _column_header(page, "splktest_added_index").count() == 0
    assert page.locator(ROOT + " .ea-tab-count").count() == 0
    assert page.locator(ROOT + " .ea-discard").is_disabled()


def test_added_column_without_ticks_survives_a_save(roles_page, role):
    """Not applied and not discarded: an empty added column stays highlighted across a save."""
    page = roles_page
    _add_column(page, "splktest_added_index")
    _box(page, role, "_internal").check()
    _save(page)
    assert "ea-column-added" in _classes(_column_header(page, "splktest_added_index"))
    assert "ea-added" in _classes(_cell(_box(page, role, "splktest_added_index")))


# ---------------------------------------------------------------- errors

def test_setting_changed_elsewhere_is_refused_and_kept(roles_page, role, sandbox, sandbox_client):
    """If someone changes a setting after the page loaded, the save says so."""
    page = roles_page
    _open_tab(page, "Resources")
    sandbox.update("role", role, srchJobsQuota="5")      # "someone else", after load
    quota = _setting(page, role, "srchJobsQuota")
    quota.fill("9")
    quota.press("Tab")
    _save(page)

    error = page.locator(ROOT + " .ea-message.ea-error").inner_text()
    assert "could not be updated and still show as unsaved" in error
    assert "Changed elsewhere since the page loaded: srchJobsQuota" in error
    assert "ea-changed" in _classes(_cell(_setting(page, role, "srchJobsQuota")))
    assert str(_role(sandbox_client, role)["srchJobsQuota"]) == "5"


def test_refused_role_is_listed_and_stays_unsaved(roles_page, role, sandbox_client):
    """A value splunkd refuses is reported with splunkd's reason; the edit is kept."""
    page = roles_page
    _open_tab(page, "Capabilities")
    page.locator(ROOT + " input.ea-add").fill("splktest_no_such_capability")
    page.locator(ROOT + " input.ea-add").press("Enter")
    _box(page, role, "splktest_no_such_capability", field="capabilities").check()
    _save(page)

    error = page.locator(ROOT + " .ea-message.ea-error").inner_text()
    assert "Updated 0 role(s); 1 could not be updated" in error
    assert role in error
    box = _box(page, role, "splktest_no_such_capability", field="capabilities")
    assert box.is_checked() and "ea-changed" in _classes(_cell(box))
    # Still not applied, so still highlighted.
    assert "ea-column-added" in _classes(_column_header(page, "splktest_no_such_capability"))
    assert "splktest_no_such_capability" not in _as_set(_role(sandbox_client, role)["capabilities"])


def test_saving_your_own_role_warns_first(roles_page, sandbox):
    """The confirmation names roles the signed-in user holds. Declined, nothing changes."""
    page = roles_page
    # Should the dialog ever be accepted, admin is still put back.
    sandbox.remember("role", "admin", ["srchIndexesAllowed", "srchIndexesDefault"])
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesDefault")
    page.wait_for_selector(READY)
    _box(page, "admin", "_audit", field="srchIndexesDefault").check()

    message = _save(page, accept=False)
    assert 'This changes role(s) you hold yourself ("admin")' in message
    assert "can lock you out of this page" in message
    # Declining leaves the change pending, unsent.
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    page.locator(ROOT + " .ea-discard").click()


# --------------------------------------------------------------- reading

def test_inherited_capability_is_shaded_with_its_reason(open_view, sandbox):
    """A shaded cell is effective through an imported role; hovering says why."""
    child = sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main",
                                imported_roles="user")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Capabilities")
    box = _box(page, child, "change_own_password", field="capabilities")
    cell = _cell(box)
    assert not box.is_checked()
    assert "ea-effective" in _classes(cell)
    assert cell.get_attribute("title") == "Inherited from imported role user"


def test_imported_value_is_shown_under_a_setting(open_view, sandbox, shot):
    """Settings tabs show what imported roles provide beneath the role's own value."""
    child = sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main",
                                imported_roles="user")
    page = open_view(APP, VIEW, ready=READY)
    # Evidence of each settings tab's layout, for the UX review.
    for label in ("Providers", "Restrictions"):
        _open_tab(page, label)
        shot(page, "tab-" + label.lower())
    legend = page.locator(ROOT + " .ea-legend")
    # The wording is behind "How this page works"; open it so every word is read.
    legend.locator("summary").click()
    # Only a tab with list fields explains lists.
    assert "comma-separated" not in legend.inner_text()
    _open_tab(page, "Resources")
    shot(page, "tab-resources")
    # The value note is in view without opening anything: it is not inside the disclosure.
    assert page.locator(ROOT + " .ea-legend-note").inner_text() == \
        "A search job limit of 0 means no limit. A time limit of -1 is unset."
    assert page.locator(ROOT + " .ea-help .ea-legend-note").count() == 0
    assert "comma-separated" not in legend.inner_text()
    cell = _cell(_setting(page, child, "srchJobsQuota"))
    assert re.match(r"^imported: \d+$", cell.locator(".ea-imported").inner_text().strip())


NOTHING = "splktest_matches_nothing"


def _role_filter(page, text):
    """Fill "Filter roles" and wait for the grid it produces.

    The page filters after a pause in typing, so what is on screen right after a
    fill is the old grid: wait for the render that carries the new text.
    """
    page.locator(ROOT + " input.ea-role-filter").fill(text)
    page.wait_for_function(
        "(text) => { const w = document.querySelector('#easyadmin-roles .ea-table-wrap');"
        " return !!w && w.getAttribute('data-role-filter') === text; }", arg=text)


def _column_filter(page, text):
    """Fill "Filter columns" and wait for the grid it produces (it waits for a pause too)."""
    page.locator(ROOT + " input.ea-column-filter").fill(text)
    page.wait_for_function(
        "(text) => { const w = document.querySelector('#easyadmin-roles .ea-table-wrap');"
        " return !!w && w.getAttribute('data-column-filter') === text; }", arg=text)


def _rows(page):
    """The role names drawn, exactly (never has_text: names share prefixes)."""
    return [n.strip() for n in page.locator(ROOT + " th.ea-role .ea-role-name").all_inner_texts()]


def _empty(page):
    return page.locator(ROOT + " .ea-empty").inner_text()


def test_role_and_column_filters_narrow_a_checkbox_tab_together(roles_page, role, shot):
    """Indexes has Filter roles and Filter columns; each narrows its own axis."""
    page = roles_page
    assert page.locator(ROOT + " input.ea-role-filter").get_attribute("aria-label") == "Filter roles"
    assert page.locator(ROOT + " input.ea-column-filter").get_attribute("aria-label") == "Filter columns"

    _role_filter(page, role)
    assert _rows(page) == [role]

    _column_filter(page, "_inter")
    names = [n.strip() for n in page.locator(ROOT + " .ea-column-name").all_inner_texts()]
    assert names and all("_inter" in n for n in names)
    assert _rows(page) == [role]
    shot(page, "role-filter")

    _column_filter(page, NOTHING)
    assert _empty(page) == 'No columns match "%s".' % NOTHING
    _column_filter(page, "")

    _role_filter(page, NOTHING)
    assert _empty(page) == 'No roles match "%s".' % NOTHING

    _column_filter(page, NOTHING)
    assert _empty(page) == 'No roles match "%s" and no columns match "%s".' % (NOTHING, NOTHING)


def test_role_filter_is_shared_by_every_tab(roles_page, role):
    """One role filter for the whole page: its text and its narrowing follow the person."""
    page = roles_page
    _role_filter(page, role)
    for label in ("Capabilities", "Inheritance", "Providers", "Restrictions", "Resources"):
        _open_tab(page, label)
        assert page.locator(ROOT + " input.ea-role-filter").input_value() == role
        assert _rows(page) == [role]
    # The settings tabs have the one role filter and no other.
    assert page.locator(ROOT + " input.ea-filter").count() == 0
    assert page.locator(ROOT + " input.ea-column-filter").count() == 0

    _role_filter(page, NOTHING)
    assert _empty(page) == 'No roles match "%s".' % NOTHING
    # No role matches, so there is no table to wait for: wait for the message.
    page.locator(ROOT + " .ea-tab", has_text="Indexes").first.click()
    page.wait_for_selector(ROOT + " .ea-empty")
    assert page.locator(ROOT + " input.ea-role-filter").input_value() == NOTHING
    assert _empty(page) == 'No roles match "%s".' % NOTHING


def test_a_quoted_role_filter_is_an_exact_name_as_on_user_management(roles_page, role, shot):
    """Item 206: "name" in double quotes shows only that role, ignoring case, on every tab."""
    page = roles_page
    _role_filter(page, '"%s"' % role.upper())
    assert _rows(page) == [role]
    shot(page, "role-filter-quoted")
    _open_tab(page, "Resources")
    assert page.locator(ROOT + " input.ea-role-filter").input_value() == '"%s"' % role.upper()
    assert _rows(page) == [role]
    # A name that only starts like a role is no role: the page says so, as User management does.
    _role_filter(page, '"%s"' % role[:-1])
    assert _empty(page) == 'No role is called "%s".' % role[:-1]
    # Without the quotes it is still a substring.
    _role_filter(page, role[:-1])
    assert role in _rows(page)
    assert "double quotes" in page.locator(ROOT + " input.ea-role-filter").get_attribute("title")


def test_role_filter_waits_for_a_pause_and_keeps_focus(roles_page, role):
    """Typing filters once, after the pause; focus, caret and pending ticks survive."""
    page = roles_page
    box = _box(page, role, "_internal")
    box.check()

    page.evaluate("""(root) => {
        window.__eaDraws = {tables: 0, bars: 0};
        const count = (node, selector) => node.nodeType === 1
            ? (node.matches(selector) ? 1 : 0) + node.querySelectorAll(selector).length : 0;
        new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    window.__eaDraws.tables += count(node, 'table.ea-table');
                    window.__eaDraws.bars += count(node, '.ea-toolbar');
                }
            }
        }).observe(document.querySelector(root), {childList: true, subtree: true});
    }""", ROOT)
    page.locator(ROOT + " input.ea-role-filter").click()
    page.locator(ROOT + " input.ea-role-filter").press_sequentially(role, delay=40)
    page.wait_for_function(
        "(text) => { const w = document.querySelector('#easyadmin-roles .ea-table-wrap');"
        " return !!w && w.getAttribute('data-role-filter') === text; }", arg=role)
    # Not one redraw per character, and the toolbar (and so the focus) untouched.
    assert page.evaluate("() => Object.assign({}, window.__eaDraws)") == {"tables": 1, "bars": 0}
    focus = page.evaluate("() => { const a = document.activeElement;"
                          " return [a.className, a.value, a.selectionStart]; }")
    assert "ea-role-filter" in focus[0].split() and focus[1] == role and focus[2] == len(role)

    # Hiding the role keeps its pending change; showing it again draws it as before.
    _role_filter(page, NOTHING)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    _role_filter(page, role)
    box = _box(page, role, "_internal")
    assert box.is_checked() and "ea-changed" in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


def test_a_failed_first_load_offers_a_retry(web, page):
    page.route("**/services/easyadmin/roles?**", lambda route: route.fulfill(
        status=500, body=json.dumps({"messages": [{"type": "ERROR", "text": "boom"}]}),
        headers={"content-type": "application/json"}))
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .ea-retry")
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    error = page.locator(ROOT + " .ea-message.ea-error")
    assert "boom" in error.inner_text()
    # The outcome is announced to a screen reader, as on User management.
    assert error.get_attribute("role") == "alert"
    box = page.locator(ROOT + " .ea-messages")
    assert box.get_attribute("role") == "status" and box.get_attribute("aria-live") == "polite"
    page.unroute("**/services/easyadmin/roles?**")
    page.locator(ROOT + " .ea-retry").click()
    page.wait_for_selector(READY)


def test_column_filter_waits_for_a_pause_and_keeps_focus(roles_page):
    """Typing in Filter columns redraws the grid once, after the pause, and keeps the caret."""
    page = roles_page
    page.evaluate("""(root) => {
        window.__eaDraws = {tables: 0, bars: 0};
        const count = (node, selector) => node.nodeType === 1
            ? (node.matches(selector) ? 1 : 0) + node.querySelectorAll(selector).length : 0;
        new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    window.__eaDraws.tables += count(node, 'table.ea-table');
                    window.__eaDraws.bars += count(node, '.ea-toolbar');
                }
            }
        }).observe(document.querySelector(root), {childList: true, subtree: true});
    }""", ROOT)
    page.locator(ROOT + " input.ea-column-filter").click()
    page.locator(ROOT + " input.ea-column-filter").press_sequentially("_int", delay=40)
    page.wait_for_function(
        "(text) => { const w = document.querySelector('#easyadmin-roles .ea-table-wrap');"
        " return !!w && w.getAttribute('data-column-filter') === text; }", arg="_int")
    assert page.evaluate("() => Object.assign({}, window.__eaDraws)") == {"tables": 1, "bars": 0}
    focus = page.evaluate("() => { const a = document.activeElement;"
                          " return [a.className, a.value, a.selectionStart]; }")
    assert "ea-column-filter" in focus[0].split() and focus[1] == "_int" and focus[2] == 4
    names = [n.strip() for n in page.locator(ROOT + " .ea-column-name").all_inner_texts()]
    assert names and all("_int" in n for n in names)


def test_grid_headers_have_scope_and_filters_have_hover_text(roles_page):
    """Header cells say what they head (a screen reader reads a cell with its headers)."""
    page = roles_page

    def scopes(selector):
        return page.locator(ROOT + " " + selector).evaluate_all("els => els.map(e => e.getAttribute('scope'))")

    assert scopes("th.ea-corner") == ["col"]
    assert scopes("th.ea-column") and set(scopes("th.ea-column")) == {"col"}
    assert scopes("th.ea-role") and set(scopes("th.ea-role")) == {"row"}
    assert page.locator(ROOT + " input.ea-role-filter").get_attribute("title")
    assert page.locator(ROOT + " input.ea-column-filter").get_attribute("title")
    assert page.locator(ROOT + " button.ea-export").get_attribute("type") == "button"

    _open_tab(page, "Resources")
    assert scopes("th.ea-corner") == ["col", "col"]     # the tick column's header and Role
    assert scopes("th.ea-setting") and set(scopes("th.ea-setting")) == {"col"}
    assert scopes("th.ea-role") and set(scopes("th.ea-role")) == {"row"}
    assert page.locator(ROOT + " input.ea-role-filter").get_attribute("title")


# ------------------------------------------------- tick boxes in the headers

def _column_box(page, name):
    """The tick-all box in a column's header, by the column's exact name."""
    return page.locator('%s th.ea-column:has(.ea-column-name:text-is("%s")) .ea-select-column'
                        % (ROOT, name))


def _row_box(page, name):
    """The tick-all box in a role's row header, by the role's exact name."""
    return page.locator('%s th.ea-role:has(.ea-role-name:text-is("%s")) .ea-select-row'
                        % (ROOT, name))


def _prefix(name):
    """The part of a sandbox name shared by roles made with one label."""
    return name.rsplit("_", 1)[0] + "_"


def _indeterminate(locator):
    return locator.evaluate("el => el.indeterminate")


def test_a_column_box_ticks_that_column_for_every_role_shown(sandbox, open_view):
    """The box in a column header ticks the column for the roles shown, and only those."""
    first = sandbox.create_role(label="easyadmin_ta", srchIndexesAllowed="main")
    second = sandbox.create_role(label="easyadmin_ta", srchIndexesAllowed="main")
    other = sandbox.create_role(label="easyadmin_tb", srchIndexesAllowed="main")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _role_filter(page, _prefix(first))
    shown = _rows(page)
    assert first in shown and second in shown and other not in shown

    box = _column_box(page, "_internal")
    assert box.count() == 1
    assert not box.is_checked() and not _indeterminate(box)
    box.click()
    for name in (first, second):
        assert _box(page, name, "_internal").is_checked()
        assert "ea-changed" in _classes(_cell(_box(page, name, "_internal")))
    assert box.is_checked() and not _indeterminate(box)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    _role_filter(page, "")
    assert not _box(page, other, "_internal").is_checked()
    _role_filter(page, _prefix(first))
    box = _column_box(page, "_internal")
    assert box.is_checked()
    box.click()
    assert not _box(page, first, "_internal").is_checked()
    assert not _box(page, second, "_internal").is_checked()
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_a_row_box_ticks_every_column_shown_and_saves(roles_page, role, sandbox_client):
    """The box in a role's header ticks every column shown for it, and the save writes them."""
    page = roles_page
    _role_filter(page, role)
    _column_filter(page, "_int")
    names = [n.strip() for n in page.locator(ROOT + " .ea-column-name").all_inner_texts()]
    assert names and all("_int" in n for n in names)

    box = _row_box(page, role)
    assert box.count() == 1
    assert not box.is_checked() and not _indeterminate(box)
    _box(page, role, names[0]).check()
    assert _indeterminate(box)
    box.click()
    for name in names:
        assert _box(page, role, name).is_checked()
    assert box.is_checked() and not _indeterminate(box)
    _save(page)
    assert _as_set(_role(sandbox_client, role)["srchIndexesAllowed"]) == set(names) | {"main"}


def test_on_inheritance_a_row_box_leaves_out_the_roles_own_column(sandbox, open_view):
    """A role cannot import itself, so its own column is not ticked by the row box."""
    first = sandbox.create_role(label="easyadmin_ti")
    second = sandbox.create_role(label="easyadmin_ti")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Inheritance")
    prefix = _prefix(first)
    _role_filter(page, prefix)
    _column_filter(page, prefix)
    box = _row_box(page, first)
    assert box.count() == 1
    box.click()
    field = "imported_roles"
    assert _box(page, first, second, field).is_checked()
    assert not _box(page, first, first, field).is_checked()
    assert "ea-changed" not in _classes(_cell(_box(page, first, first, field)))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


# ------------------------------------------------- the hide boxes (item 132)

ENDPOINT = "/splunkd/__raw/services/easyadmin/roles?output_mode=json"
INTERNAL_BOX = ROOT + " input.ea-hide-internal"


def _model(web, page):
    """The page's own model, fetched as the browser's session does."""
    return page.evaluate(
        """async (url) => (await (await fetch(url, {credentials: "same-origin",
            headers: {"X-Requested-With": "XMLHttpRequest"}})).json())""",
        web.url(ENDPOINT))


def test_internal_indexes_are_hidden_at_first_and_can_be_shown(web, sandbox, open_view, shot):
    """Hide internal indexes starts ticked, names what it hid, and leaves wildcards alone."""
    sandbox.create_role(label="easyadmin_hi", srchIndexesAllowed="_*")
    page = open_view(APP, VIEW, ready=READY)
    model = _model(web, page)
    indexes = [t for t in model["tabs"] if t["id"] == "indexes"][0]
    internal = [c["name"] for c in indexes["columns"] if c.get("internal") and c["kind"] != "wildcard"]
    wild = [c["name"] for c in indexes["columns"] if c.get("internal") and c["kind"] == "wildcard"]
    assert "_internal" in internal

    box = page.locator(INTERNAL_BOX)
    assert box.count() == 1 and box.is_checked()
    assert page.locator(ROOT + " label.ea-check:has(input.ea-hide-internal)").inner_text().strip() \
        == "Hide internal indexes"
    shown = _columns(page)
    assert "main" in shown and not set(internal) & set(shown)
    # A wildcard is a grant, not an index: it stays on show.
    assert set(wild) <= set(shown) and "_*" in shown
    assert _note(page) == "Hidden: %d internal index column(s)." % len(internal)
    assert page.locator(ROOT + " .ea-table-wrap").get_attribute("data-hide") == "internal"
    shot(page, "hide-internal-on")

    _hide(page, "internal", False)
    assert set(internal) <= set(_columns(page))
    assert _note(page) == ""
    shot(page, "hide-internal-off")

    # Not drawn where there is no internal index to hide.
    _open_tab(page, "Capabilities")
    assert page.locator(INTERNAL_BOX).count() == 0
    assert page.locator(ROOT + " input.ea-hide-empty-rows").count() == 1
    assert page.locator(ROOT + " input.ea-hide-empty-columns").count() == 1
    # Nor on a settings tab.
    _open_tab(page, "Resources")
    assert page.locator(ROOT + " .ea-view-options").count() == 0


def test_disabled_index_columns_are_hidden_when_the_box_is_ticked(sandbox, page, web, shot):
    """Item 281. The model is stubbed (render-only, nothing is saved): main is reported as disabled,
    so no index has to be disabled for the test."""
    role = sandbox.create_role(label="easyadmin_hd", srchIndexesAllowed="main")

    def handle(route):
        response = route.fetch()
        document = response.json()
        for tab in document["tabs"]:
            if tab["id"] == "indexes":
                for column in tab["columns"]:
                    if column["name"] == "main":
                        column["disabled"] = True
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/roles?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    _role_filter(page, role)
    label = page.locator(ROOT + " label.ea-check:has(input.ea-hide-disabled)")
    expect(label).to_have_text("Hide disabled indexes")
    box = page.locator(ROOT + " input.ea-hide-disabled")
    expect(box).not_to_be_checked()
    assert "main" in _columns(page)

    # From the keyboard: the box keeps the focus, only the grid is redrawn.
    box.focus()
    page.keyboard.press("Space")
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-hide="internal,disabled"]')
    expect(box).to_be_checked()
    expect(box).to_be_focused()
    assert "main" not in _columns(page)
    expect(page.locator(ROOT + " .ea-hidden-note")).to_contain_text("disabled index column(s)")
    shot(page, "hide-disabled-on")

    _hide(page, "disabled", False)
    assert "main" in _columns(page)
    expect(page.locator(ROOT + " .ea-hidden-note")).not_to_contain_text("disabled")

    # Not drawn where there is no disabled index to hide.
    _open_tab(page, "Capabilities")
    expect(page.locator(ROOT + " input.ea-hide-disabled")).to_have_count(0)


def test_hide_rows_with_no_ticks_keeps_roles_with_a_tick(sandbox, open_view, shot):
    """A role with no tick in the columns shown is hidden, and counted."""
    ticked = sandbox.create_role(label="easyadmin_hr", srchIndexesAllowed="main")
    bare = sandbox.create_role(label="easyadmin_hr")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _role_filter(page, _prefix(ticked))
    assert set(_rows(page)) == {ticked, bare}
    assert page.locator(ROOT + " input.ea-hide-empty-rows").is_checked() is False

    _hide(page, "rows", True)
    assert _rows(page) == [ticked]
    assert _note(page) == "Hidden: 1 row(s) with no ticks."
    shot(page, "hide-rows-on")

    _hide(page, "rows", False)
    assert set(_rows(page)) == {ticked, bare}
    assert _note(page) == ""


def test_hide_columns_with_no_ticks_follows_the_roles_shown(sandbox, open_view):
    """Only the columns a role shown ticks stay; a column added by hand stays too."""
    ticked = sandbox.create_role(label="easyadmin_hc", srchIndexesAllowed="main")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _role_filter(page, ticked)
    before = _columns(page)
    assert "main" in before and len(before) > 1

    _hide(page, "columns", True)
    assert _columns(page) == ["main"]
    assert _note(page) == "Hidden: %d column(s) with no ticks." % (len(before) - 1)

    _add_column(page, "splktest_added_column")
    assert _columns(page) == ["main", "splktest_added_column"]
    assert "ea-column-added" in _classes(_column_header(page, "splktest_added_column"))

    _hide(page, "columns", False)
    assert set(before) <= set(_columns(page))


def test_a_line_with_an_unsaved_change_stays_on_show(sandbox, open_view):
    """Unticking a role's last box stages a change, so its row and column stay."""
    only = sandbox.create_role(label="easyadmin_hs", srchIndexesAllowed="main")
    page = open_view(APP, VIEW, ready=READY)
    _role_filter(page, only)
    _hide(page, "rows", True)
    _hide(page, "columns", True)
    assert _rows(page) == [only] and _columns(page) == ["main"]

    _box(page, only, "main").uncheck()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    # A redraw (the internal box) keeps the row and the column: they hold a change.
    _hide(page, "internal", False)
    assert _rows(page) == [only] and _columns(page) == ["main"]
    assert "ea-changed" in _classes(_cell(_box(page, only, "main")))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"

    # A change made while internal indexes show keeps that column once they are hidden.
    _hide(page, "columns", False)
    _box(page, only, "_internal").check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"
    _hide(page, "columns", True)
    _hide(page, "internal", True)
    assert set(_columns(page)) == {"main", "_internal"}


def test_a_tick_added_then_removed_is_no_change_and_the_row_hides(sandbox, open_view):
    """A line stays only for a change that is still a change."""
    ticked = sandbox.create_role(label="easyadmin_hu", srchIndexesAllowed="main")
    bare = sandbox.create_role(label="easyadmin_hu")
    page = open_view(APP, VIEW, ready=READY)
    _role_filter(page, _prefix(ticked))
    _box(page, bare, "main").check()
    _hide(page, "rows", True)
    assert set(_rows(page)) == {ticked, bare}

    _box(page, bare, "main").uncheck()
    assert page.locator(ROOT + " .ea-save").is_disabled()
    _hide(page, "internal", False)
    assert _rows(page) == [ticked]


def test_empty_messages_name_the_box_that_hid_everything(sandbox, open_view, shot):
    """When the boxes leave nothing, the message says which boxes to untick."""
    bare = sandbox.create_role(label="easyadmin_he")
    page = open_view(APP, VIEW, ready=READY)
    _role_filter(page, bare)
    _hide(page, "rows", True)
    assert _empty(page) == 'No role shown has a tick. Untick "Hide rows with no ticks" to see them.'
    shot(page, "hide-rows-empty")

    _hide(page, "columns", True)
    assert _empty(page) == ('No column shown has a tick. Untick "Hide columns with no ticks", '
                            '"Hide internal indexes" or "Hide rows with no ticks" to see them.')
    # The name filters keep their own messages.
    _role_filter(page, NOTHING)
    assert _empty(page) == 'No roles match "%s".' % NOTHING
    _role_filter(page, bare)
    _hide(page, "rows", False)
    _hide(page, "columns", False)
    assert _rows(page) == [bare]


def test_header_boxes_act_on_the_columns_shown_after_hiding(sandbox, open_view):
    """The column box ticks the column it sits over, whichever columns were hidden before it."""
    one = sandbox.create_role(label="easyadmin_hb", srchIndexesAllowed="main")
    two = sandbox.create_role(label="easyadmin_hb")
    three = sandbox.create_role(label="easyadmin_hb", srchIndexesAllowed="_internal")
    page = open_view(APP, VIEW, ready=READY)
    _role_filter(page, _prefix(one))
    _hide(page, "internal", False)
    _hide(page, "columns", True)
    assert set(_columns(page)) == {"main", "_internal"}

    _column_box(page, "main").click()
    assert _box(page, two, "main").is_checked()
    assert not _box(page, two, "_internal").is_checked()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    _row_box(page, two).click()   # main is already ticked: ticks the other drawn column only
    assert _box(page, two, "_internal").is_checked()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 3 change(s)"
    # Nothing outside the drawn columns was touched.
    _hide(page, "columns", False)
    ticked = page.locator('%s input[data-role="%s"]:checked' % (ROOT, two)).count()
    assert ticked == 2


# ------------------------------------------------------------- read-only

def test_read_only_user_sees_a_read_only_page(web, sandbox, shot):
    """A user without edit_roles sees every value but no Save, and disabled cells."""
    viewer = sandbox.create_role(label="easyadmin_ro", imported_roles="user",
                                 srchIndexesAllowed="main")
    name, password = sandbox.create_user(roles=[viewer], label="easyadmin_ro")
    # The app is visible to admin and sc_admin only; open it to this role.
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer])

    # A second context in the session's browser: a second SplunkWeb would
    # start a second sync Playwright, which Playwright refuses.
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    shot(page, "read-only")
    info = page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert "Read-only: your account does not hold the edit_roles" in info
    assert page.locator(ROOT + " .ea-save").count() == 0
    assert page.locator(ROOT + " .ea-cell input").first.is_disabled()
    assert page.locator(ROOT + " .ea-select-column").first.is_disabled()
    assert page.locator(ROOT + " .ea-select-row").first.is_disabled()
    # Export changes nothing, so a read-only user may use it.
    assert page.locator(ROOT + " button.ea-export").is_enabled()


# ------------------------------------------------- angled column names

JS_ANGLE_CHECK = """(root) => {
    const table = document.querySelector(root + " table.ea-table");
    const head = table.tHead.getBoundingClientRect();
    const labels = Array.from(table.querySelectorAll("th.ea-column .ea-column-label"));
    const m = new DOMMatrix(getComputedStyle(labels[0]).transform);
    const out = {angle: Math.atan2(m.b, m.a) * 180 / Math.PI, outside: [], covers: [], wide: []};
    labels.forEach((label) => {
        const r = label.getBoundingClientRect();
        const th = label.closest("th");
        const box = th.querySelector(".ea-select-column").getBoundingClientRect();
        const name = label.querySelector(".ea-column-name").textContent;
        if (r.top < head.top - 1) { out.outside.push(name); }
        if (r.bottom > box.top + 1) { out.covers.push(name); }
        if (th.getBoundingClientRect().width >= 48) { out.wide.push(name); }
    });
    return out;
}"""

JS_WITHIN_LINES = """(root) => {
    // Item 140: every name sits between the two slanted grid lines of its own column. The lines
    // are the strip (th::before) behind the name; the name's corners are worked out from its
    // pre-transform box and computed matrix, then measured across the lines.
    const table = document.querySelector(root + " table.ea-table");
    const out = {offending: [], strips: []};
    const a = 40 * Math.PI / 180, sin = Math.sin(a), cos = Math.cos(a);
    table.querySelectorAll("th.ea-column").forEach((th) => {
        const label = th.querySelector(".ea-column-label");
        const name = label.querySelector(".ea-column-name").textContent;
        const strip = getComputedStyle(th, "::before");
        const c = new DOMMatrix(strip.transform).c;
        if (strip.content === "none" || !c || strip.borderRightWidth !== "1px"
                || Math.abs(Math.atan(1 / Math.abs(c)) * 180 / Math.PI - 40) > 1) {
            out.strips.push(name + " (" + strip.content + ", " + strip.transform + ", " + strip.borderRightWidth + ")");
            return;
        }
        const r = th.getBoundingClientRect();
        const ox = r.left + th.clientLeft + label.offsetLeft;
        const oy = r.top + th.clientTop + label.offsetTop + label.offsetHeight;
        const m = new DOMMatrix(getComputedStyle(label).transform);
        const w = label.offsetWidth, h = label.offsetHeight;
        // A point on the right-hand line: the strip's bottom-right corner.
        const y0 = r.top + th.clientTop + th.clientHeight - parseFloat(strip.bottom);
        const x0 = r.right - 1;
        const across = (r.width) * sin;
        [[0, 0], [w, 0], [0, -h], [w, -h]].forEach((pt) => {
            const p = m.transformPoint(new DOMPoint(pt[0], pt[1]));
            const d = (ox + p.x - x0) * -sin + (oy + p.y - y0) * -cos;
            if (d < -1 || d > across + 1) { out.offending.push(name + " " + d.toFixed(1) + "/" + across.toFixed(1)); }
        });
    });
    return out;
}"""

JS_STICKY_CHECK = """(root) => {
    const wrap = document.querySelector(root + " .ea-table-wrap");
    if (wrap.scrollHeight <= wrap.clientHeight) { return null; }
    wrap.scrollTop = 200;
    const head = document.querySelector(root + " table.ea-table thead").getBoundingClientRect();
    return head.top - wrap.getBoundingClientRect().top;
}"""


def _assert_names_rise_at_an_angle(page):
    """Names rise to the right at 40 degrees (a computed matrix angle of -40), the header row is
    tall enough for the longest one, no name covers a tick box, each column stays one box wide,
    every name lies between its column's two slanted grid lines (item 140) and the header row stays at the top of the grid when it scrolls."""
    found = page.evaluate(JS_ANGLE_CHECK, ROOT)
    assert abs(found["angle"] + 40) <= 1, found
    assert found["outside"] == [], "names cut off above the header: %s" % found
    assert found["covers"] == [], "names reach down over a tick box: %s" % found
    assert found["wide"] == [], "columns wider than one box: %s" % found
    inside = page.evaluate(JS_WITHIN_LINES, ROOT)
    assert inside["strips"] == [], "no slanted grid line behind these names: %s" % inside
    assert inside["offending"] == [], "names written outside their grid lines: %s" % inside
    offset = page.evaluate(JS_STICKY_CHECK, ROOT)
    if offset is not None:
        assert abs(offset) <= 1, "header row left the top of the grid: %s" % offset


def test_column_names_rise_at_an_angle(sandbox, open_view, shot):
    """Role names across the top of the Inheritance tab, one with a long name."""
    sandbox.create_role(label="easyadmin_angled_long_name")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Inheritance")
    _assert_names_rise_at_an_angle(page)
    shot(page, "angled-column-names")


# ------------------------------------------- the x on an added column (item 137)

def _column_x(page, name):
    """The x inside one added column's header."""
    return _column_header(page, name).locator(".ea-discard-column")


def test_an_added_column_has_its_own_discard_button(roles_page, role, sandbox_client, shot):
    """Every added column has an x before its name; it drops that column and its ticks only."""
    page = roles_page
    _open_tab(page, "Indexes")
    long_name = "splktest_added_a_" + "x" * 43
    _add_column(page, long_name)
    _add_column(page, "splktest_added_b")
    _box(page, role, long_name).check()
    _box(page, role, "splktest_added_b").check()
    _box(page, role, "_internal").check()

    for name in (long_name, "splktest_added_b"):
        assert _column_header(page, name).locator(".ea-discard-column").count() == 1
    assert _column_header(page, "_internal").locator(".ea-discard-column").count() == 0
    assert _column_x(page, long_name).get_attribute("aria-label") == "Discard the added column " + long_name
    # The label is capped at 220px wide: the x comes first so a long name cannot push it out.
    x = _column_x(page, long_name)
    expect(x).to_be_visible()
    box, header = x.bounding_box(), page.locator(ROOT + " table.ea-table thead tr").bounding_box()
    assert box["y"] >= header["y"] - 1 and box["y"] + box["height"] <= header["y"] + header["height"] + 1, (box, header)
    shot(page, "edit-added-column-discard")
    _assert_names_rise_at_an_angle(page)

    x.click()
    assert _column_header(page, long_name).count() == 0
    assert _column_x(page, "splktest_added_b").count() == 1
    assert _box(page, role, "splktest_added_b").is_checked()
    assert "ea-changed" in _classes(_cell(_box(page, role, "_internal")))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"
    assert page.locator(ROOT + " .ea-tab-active .ea-tab-count").inner_text() == "2"
    assert _is_focused(page.locator(ROOT + " input.ea-add"))
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().strip() == (
        'Discarded the added column "%s" and its 1 unsaved tick(s).' % long_name)

    assert _save(page) == _reach("Apply 2 change(s) to 1 role(s)?", role)
    content = _as_set(_role(sandbox_client, role)["srchIndexesAllowed"])
    assert {"splktest_added_b", "_internal"} <= content
    assert long_name not in content


def test_discarding_an_added_column_drops_its_ticks_on_every_attribute(roles_page, role):
    """The Indexes tab has Allowed and Default: ticks under both go with the column."""
    page = roles_page
    _open_tab(page, "Indexes")
    _add_column(page, "splktest_added_c")
    _box(page, role, "splktest_added_c").check()
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesDefault")
    page.wait_for_selector(READY)
    _box(page, role, "splktest_added_c", "srchIndexesDefault").check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    _column_x(page, "splktest_added_c").click()
    assert _column_header(page, "splktest_added_c").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.locator(ROOT + " .ea-tab-count").count() == 0
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesAllowed")
    page.wait_for_selector(READY)
    assert _column_header(page, "splktest_added_c").count() == 0


# ------------------------------------------- the 16 MB cap on one save (item 162)
#
# The endpoint refuses a body over 16 MB with HTTP 413. The page refuses first, at the click on
# Save, before the confirmation, so the browser never uploads a body only to have it refused.
# Reaching 16 MB through the page would take a pasted multi-MB value, so these tests open the page
# with ?ea_max_request_bytes=<n>, a hook that can only lower the cap (as on the other two pages).
# One staged role change is about 70 bytes of JSON, so a cap of 30 bytes is always exceeded.

ERROR = ROOT + " .ea-message.ea-error"


def _open_capped(web, page, cap):
    web.open(page, "/app/%s/%s?ea_max_request_bytes=%s" % (APP, VIEW, cap), READY)
    return _show_internal(page)


def _click_save_recording(page):
    """Click Save and return what it asked (the review's text, or a native dialog's) and every request
    to the endpoint it caused. An open review is answered with Keep editing, so nothing is sent."""
    dialogs = []
    posts = []

    def refuse(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()

    def seen(request):
        if request.method == "POST" and "/services/easyadmin/roles" in request.url:
            posts.append(request.url)
    page.on("dialog", refuse)
    page.on("request", seen)
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_timeout(300)  # a request that was going to be sent has been by now
    if page.locator(ROOT + " .ea-review").count():
        dialogs.append(_review_text(page))
        page.locator(ROOT + " .ea-review-keep").click()
    page.remove_listener("dialog", refuse)
    page.remove_listener("request", seen)
    return dialogs, posts


def test_a_save_over_the_cap_is_refused_before_it_is_sent_and_keeps_every_edit(
        web, page, role, sandbox_client, shot):
    _open_capped(web, page, 30)
    box = _box(page, role, "_internal")
    box.check()
    dialogs, posts = _click_save_recording(page)
    assert dialogs == []   # nothing was asked: the page refused before the review opened
    assert posts == []     # and nothing was sent
    message = page.locator(ERROR)
    assert message.get_attribute("role") == "alert"
    text = message.inner_text()
    assert text.startswith("Nothing was saved. This save is ")
    assert text.endswith(" bytes, and one save can send at most 30 bytes. Save the changes in smaller batches.")
    shot(page, "role_management-over-cap")
    # Every staged change is still staged and counted, and nothing reached splunkd.
    assert "ea-changed" in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    assert _as_set(_role(sandbox_client, role)["srchIndexesAllowed"]) == {"main"}
    # Unticking the cell ends the refusal: it described a set that no longer exists.
    box.uncheck()
    assert page.locator(ERROR).count() == 0


def test_a_setting_over_the_cap_stays_typed_and_the_x_clears_the_refusal(web, page, role):
    _open_capped(web, page, 300)
    _open_tab(page, "Restrictions")
    long_value = "sourcetype=" + "a" * 400
    _setting(page, role, "srchFilter").fill(long_value)
    _setting(page, role, "srchFilter").press("Tab")
    assert _click_save_recording(page) == ([], [])
    assert "at most 300 bytes" in page.locator(ERROR).inner_text()
    assert _setting(page, role, "srchFilter").input_value() == long_value
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    _discard(page, role, "srchFilter").click()
    assert page.locator(ERROR).count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def _limit_in_force(page):
    """The cap the page enforces, read from the loaded shared module."""
    return page.evaluate("require('easyadmin_common').requestLimit()")


@pytest.mark.parametrize("cap", ["99999999999", "16777217", "0", "-5", "abc", ""])
def test_the_test_hook_cannot_raise_the_cap_or_turn_it_off(web, page, role, cap):
    _open_capped(web, page, cap)
    assert _limit_in_force(page) == 16 * 1024 * 1024
    _box(page, role, "_internal").check()
    assert _click_save_recording(page) == ([_reach("Apply 1 change(s) to 1 role(s)?", role)], [])
    assert page.locator(ERROR).count() == 0


def test_a_shorter_change_set_saves_under_the_same_cap(web, page, role, sandbox_client):
    """Not a blanket refusal: a cap that fits the body lets the save through to the confirmation."""
    _open_capped(web, page, 4000)
    _box(page, role, "_internal").check()
    assert _save(page) == _reach("Apply 1 change(s) to 1 role(s)?", role)
    assert page.locator(ERROR).count() == 0
    assert _as_set(_role(sandbox_client, role)["srchIndexesAllowed"]) == {"main", "_internal"}


def test_a_row_box_and_discard_each_end_the_refusal(web, page, role):
    """Every control that changes what is staged clears a refusal that described the old set."""
    _open_capped(web, page, 30)
    _box(page, role, "_internal").check()
    assert _click_save_recording(page) == ([], [])
    assert page.locator(ERROR).count() == 1
    _open_tab(page, "Capabilities")
    assert page.locator(ERROR).count() == 1  # a tab change alone does not change what is staged
    page.locator('%s tr:has(.ea-role-name:text-is("%s")) .ea-select-row' % (ROOT, role)).click()
    assert page.locator(ERROR).count() == 0
    assert _click_save_recording(page) == ([], [])
    assert page.locator(ERROR).count() == 1
    page.locator(ROOT + " .ea-discard").click()
    assert page.locator(ERROR).count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_a_column_box_reload_and_an_added_columns_x_each_end_the_refusal(web, page, role):
    """The other paths that change or reload what is staged clear the refusal too."""
    _open_capped(web, page, 30)
    _box(page, role, "_internal").check()
    assert _click_save_recording(page) == ([], [])
    assert page.locator(ERROR).count() == 1
    _column_box(page, "_internal").click()
    assert page.locator(ERROR).count() == 0
    assert _click_save_recording(page) == ([], [])
    assert page.locator(ERROR).count() == 1
    page.locator(ROOT + " .ea-actions button", has_text="Reload").click()
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    assert page.locator(ERROR).count() == 0
    _add_column(page, "splktest_added_cap")
    _box(page, role, "splktest_added_cap").check()
    assert _click_save_recording(page) == ([], [])
    assert page.locator(ERROR).count() == 1
    _column_x(page, "splktest_added_cap").click()
    assert page.locator(ERROR).count() == 0
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().strip().startswith(
        'Discarded the added column "splktest_added_cap"')


# ------------- a setting value the server would refuse, marked as it is typed (item 165)

SEARCH_FILTER = "srchFilter"
PROVIDERS = "srchFederatedProvidersAllowed"
QUOTA = "srchJobsQuota"
EMOJI = "\U0001f600"


def _long_note(count):
    return "Too long to save: {:,} characters. Easy Admin saves at most 4,096.".format(count)


def _problem(page, role, field):
    return _cell(_setting(page, role, field)).locator(".ea-setting-problem")


def _marked(page, role, field):
    return _setting(page, role, field).get_attribute("aria-invalid") == "true"


def _save_label(page):
    return page.locator(ROOT + " .ea-save").inner_text().strip()


def _distinct(count):
    return ",".join("v%d" % n for n in range(count))


# The note's colour in each palette (--ea-danger in easyadmin_roles.css).
DANGER = {"light": "rgb(176, 40, 27)", "dark": "rgb(255, 138, 128)"}


def _draw_palette(page, theme):
    """Draw the page's own content in ``theme`` by setting the class the page sets itself.

    ?theme= alone does not do it: the page follows the signed-in user's saved theme, so on a box
    whose user prefers dark a "light" screenshot came out dark. Splunk's chrome around the panel
    keeps its theme; any render() puts the page's own theme back."""
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])


def _colour(locator):
    return locator.evaluate("node => getComputedStyle(node).color")


def test_a_setting_over_4096_characters_is_marked_as_typed_and_not_staged(open_view, role, shot):
    page = open_view(APP, VIEW, theme="light", ready=READY)
    _open_tab(page, "Restrictions")
    field = _setting(page, role, SEARCH_FILTER)
    field.fill("A" * 5000)                       # no blur: the mark comes while typing
    assert _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(5000)
    assert _problem(page, role, SEARCH_FILTER).get_attribute("role") == "alert"
    assert field.get_attribute("aria-describedby") == \
        _problem(page, role, SEARCH_FILTER).get_attribute("id")
    field.blur()
    assert _save_label(page) == "Save changes"
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert "ea-changed" not in _classes(_cell(field))
    assert page.locator(ROOT + " .ea-tab-count").count() == 0
    assert field.input_value() == "A" * 5000
    assert _discard(page, role, SEARCH_FILTER).count() == 1
    _draw_palette(page, "light")
    assert _colour(_problem(page, role, SEARCH_FILTER)) == DANGER["light"]
    shot(page, "role_management-setting-too-long-light")
    # A redraw (tab switch) keeps what was typed and the mark.
    _open_tab(page, "Resources")
    _open_tab(page, "Restrictions")
    assert _setting(page, role, SEARCH_FILTER).input_value() == "A" * 5000
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(5000)
    # So does Reload, which draws the grid again from the server.
    page.locator(ROOT + " .ea-actions button:text-is('Reload')").click()
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    assert _setting(page, role, SEARCH_FILTER).input_value() == "A" * 5000
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(5000)
    # The same in the dark theme.
    page = open_view(APP, VIEW, theme="dark", ready=READY)
    _open_tab(page, "Restrictions")
    _setting(page, role, SEARCH_FILTER).fill("B" * 4100)
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(4100)
    _draw_palette(page, "dark")
    assert _colour(_problem(page, role, SEARCH_FILTER)) == DANGER["dark"]
    shot(page, "role_management-setting-too-long-dark")


def test_4096_characters_are_accepted_and_counted_as_characters(roles_page, role):
    page = roles_page
    _open_tab(page, "Restrictions")
    field = _setting(page, role, SEARCH_FILTER)
    field.fill("A" * 4097)
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(4097)
    field.fill("A" * 4096)
    field.blur()
    assert not _marked(page, role, SEARCH_FILTER)
    assert _save_label(page) == "Save 1 change(s)"
    # 4,096 emoji are 8,192 UTF-16 units but 4,096 characters, as the server counts them.
    field.fill(EMOJI * 4096)
    field.blur()
    assert not _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).count() == 0
    assert _save_label(page) == "Save 1 change(s)"
    field.fill(EMOJI * 4097)
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(4097)
    # Spaces around the text do not count: the page saves it trimmed.
    field.fill("  " + "A" * 4096 + "  ")
    assert not _marked(page, role, SEARCH_FILTER)


def test_a_whole_number_field_is_marked_the_same_way(roles_page, role):
    page = roles_page
    _open_tab(page, "Resources")
    field = _setting(page, role, QUOTA)
    field.fill("1" * 5000)
    assert _problem(page, role, QUOTA).inner_text() == _long_note(5000)
    field.blur()
    assert _save_label(page) == "Save changes"


# ------------- a whole number the server would refuse, marked as it is typed (item 173)

TIME_WIN = "srchTimeWin"
STANDARD_USER_LIMIT = "Standard user search limit"
NEGATIVE = "Cannot be negative. Enter 0 or more."
NOT_WHOLE_LIMIT = "Not a whole number. Enter digits only, such as 10."
NOT_WHOLE_TIME = ("Not a whole number. Enter digits, with a minus sign if negative, "
                  "such as 3600 or -1.")
TOO_LARGE = "Too large to save. Easy Admin saves at most 9,007,199,254,740,991."
TOO_SMALL = "Too small to save. Easy Admin saves at least -9,007,199,254,740,991."
LIMIT_FIELDS = ("cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota", "srchJobsQuota",
                "rtSrchJobsQuota", "srchDiskQuota")


@pytest.fixture
def time_role(sandbox):
    """A role whose search time window is 0, so -1 is a change."""
    return sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main", srchTimeWin="0")


def test_a_negative_limit_is_marked_as_typed_and_not_staged(roles_page, role, shot):
    page = roles_page
    _open_tab(page, "Resources")
    for field_name in LIMIT_FIELDS:
        field = _setting(page, role, field_name)
        field.fill("-1")                          # no blur: the mark comes while typing
        assert _marked(page, role, field_name), field_name
        assert _problem(page, role, field_name).inner_text() == NEGATIVE
        assert _problem(page, role, field_name).get_attribute("role") == "alert"
        assert field.get_attribute("aria-describedby") == \
            _problem(page, role, field_name).get_attribute("id")
        field.fill("-0")
        assert _problem(page, role, field_name).inner_text() == NEGATIVE
        field.blur()
        assert _save_label(page) == "Save changes"
        assert page.locator(ROOT + " .ea-save").is_disabled()
        assert "ea-changed" not in _classes(_cell(field))
        assert page.locator(ROOT + " .ea-tab-count").count() == 0
        assert field.input_value() == "-0"
        assert _discard(page, role, field_name).count() == 1
    field = _setting(page, role, QUOTA)
    field.fill("-1")
    _draw_palette(page, "light")
    assert _colour(_problem(page, role, QUOTA)) == DANGER["light"]
    shot(page, "role_management-setting-negative-light")
    _draw_palette(page, "dark")
    assert _colour(_problem(page, role, QUOTA)) == DANGER["dark"]
    shot(page, "role_management-setting-negative-dark")


def test_text_that_is_not_a_whole_number_is_marked_and_an_emptied_field_is_judged_on_leaving(
        roles_page, role):
    page = roles_page
    _open_tab(page, "Resources")
    field = _setting(page, role, QUOTA)
    for text in ("abc", "1.5", "1e3", "+5", "10 20"):
        field.fill(text)
        assert _problem(page, role, QUOTA).inner_text() == NOT_WHOLE_LIMIT, text
    time = _setting(page, role, TIME_WIN)
    time.fill("abc")
    assert _problem(page, role, TIME_WIN).inner_text() == NOT_WHOLE_TIME
    # Emptied: not judged while typing, judged on leaving.
    field.fill("")
    assert _problem(page, role, QUOTA).count() == 0 and not _marked(page, role, QUOTA)
    field.blur()
    assert _problem(page, role, QUOTA).inner_text() == NOT_WHOLE_LIMIT
    assert _save_label(page) == "Save changes"
    assert _discard(page, role, QUOTA).count() == 1


def test_an_unfinished_minus_sign_is_not_marked_and_a_time_field_takes_a_negative_number(
        open_view, time_role, sandbox_client):
    # Opened here, not through roles_page: the role must exist before the page lists the roles.
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    role = time_role
    _open_tab(page, "Resources")
    field = _setting(page, role, TIME_WIN)
    assert field.input_value() == "0"
    field.fill("")
    field.press_sequentially("-")
    assert _problem(page, role, TIME_WIN).count() == 0 and not _marked(page, role, TIME_WIN)
    field.press_sequentially("1")
    assert _problem(page, role, TIME_WIN).count() == 0 and not _marked(page, role, TIME_WIN)
    field.blur()
    assert not _marked(page, role, TIME_WIN)
    assert _save_label(page) == "Save 1 change(s)"
    assert "ea-changed" in _classes(_cell(field))
    _save(page)
    assert str(_role(sandbox_client, role)[TIME_WIN]) == "-1"   # splunkd gives a number


def test_the_largest_whole_number_is_accepted_and_one_more_is_marked(roles_page, role):
    page = roles_page
    _open_tab(page, "Resources")
    field = _setting(page, role, QUOTA)
    field.fill("9007199254740992")
    assert _problem(page, role, QUOTA).inner_text() == TOO_LARGE
    field.blur()
    assert _save_label(page) == "Save changes"
    field.fill("9007199254740991")
    field.blur()
    assert not _marked(page, role, QUOTA)
    assert _save_label(page) == "Save 1 change(s)"
    time = _setting(page, role, TIME_WIN)
    time.fill("-9007199254740992")
    assert _problem(page, role, TIME_WIN).inner_text() == TOO_SMALL
    time.fill("-9007199254740991")
    assert not _marked(page, role, TIME_WIN)
    # Leading zeros and spaces are accepted; the page saves the text trimmed.
    field.fill("  007 ")
    assert not _marked(page, role, QUOTA)


def test_returning_a_whole_number_to_the_loaded_value_leaves_it_unmarked_and_unstaged(
        roles_page, role):
    page = roles_page
    _open_tab(page, "Resources")
    field = _setting(page, role, QUOTA)
    loaded = field.input_value()
    field.fill("-1")
    field.blur()
    assert _discard(page, role, QUOTA).count() == 1
    field.fill(" " + loaded + " ")
    field.blur()
    assert not _marked(page, role, QUOTA)
    assert _problem(page, role, QUOTA).count() == 0
    assert _save_label(page) == "Save changes"
    assert "ea-changed" not in _classes(_cell(field))
    assert _discard(page, role, QUOTA).count() == 0


def test_a_refused_whole_number_survives_a_tab_change_and_is_named_when_other_changes_are_saved(
        roles_page, role, sandbox_client):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Resources")
    before = _role(sandbox_client, role).get(QUOTA)
    field = _setting(page, role, QUOTA)
    field.fill("-1")
    field.blur()
    _open_tab(page, "Restrictions")
    _open_tab(page, "Resources")
    assert _setting(page, role, QUOTA).input_value() == "-1"
    assert _problem(page, role, QUOTA).inner_text() == NEGATIVE
    message = _save(page)
    assert message.startswith("Apply 1 change(s) to 1 role(s)?")
    assert message.endswith(
        "\n\n1 setting cannot be saved as typed and is not included: %s / %s."
        % (role, STANDARD_USER_LIMIT))
    content = _role(sandbox_client, role)
    assert "_internal" in _as_set(content["srchIndexesAllowed"])
    assert content.get(QUOTA) == before
    assert _setting(page, role, QUOTA).input_value() == "-1"
    assert _problem(page, role, QUOTA).inner_text() == NEGATIVE


def test_a_held_back_value_the_server_now_holds_is_dropped_on_reload(roles_page, role, sandbox):
    """Review of item 173: text equal to the loaded value is neither marked nor held back, and
    Reload applies the same rule when someone else saved that very text (splunkd stores a
    4,097-character search filter). Before, the field lost its mark but kept its x, Discard
    changes stayed on, and a save named it as left out."""
    page = roles_page
    _open_tab(page, "Restrictions")
    text = "A" * 4097
    field = _setting(page, role, SEARCH_FILTER)
    field.fill(text)
    field.blur()
    assert _marked(page, role, SEARCH_FILTER)
    assert _discard(page, role, SEARCH_FILTER).count() == 1
    sandbox.update("role", role, srchFilter=text)        # "someone else", after load
    page.locator(ROOT + " .ea-actions button:text-is('Reload')").click()
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    assert _setting(page, role, SEARCH_FILTER).input_value() == text
    assert not _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).count() == 0
    assert _discard(page, role, SEARCH_FILTER).count() == 0
    assert page.locator(ROOT + " .ea-discard").is_disabled()
    assert _save_label(page) == "Save changes"


def test_a_list_is_refused_for_too_many_values_or_one_long_value(roles_page, role):
    page = roles_page
    _open_tab(page, "Providers")
    field = _setting(page, role, PROVIDERS)
    many = "Too many values to save: 1,001. Easy Admin saves at most 1,000."
    field.fill(_distinct(1001))
    assert _problem(page, role, PROVIDERS).inner_text() == many
    field.blur()
    assert _save_label(page) == "Save changes"
    # 1,001 entries of which two are the same are 1,000 values: the page sends them de-duplicated.
    field.fill(_distinct(1000) + ",v0")
    field.blur()
    assert not _marked(page, role, PROVIDERS)
    assert _save_label(page) == "Save 1 change(s)"
    # Empty entries are not values.
    field.fill("a,,b, ,")
    assert not _marked(page, role, PROVIDERS)
    # One value over the limit is named by its own length, not the list's.
    field.fill("ok, " + "A" * 5000)
    assert _problem(page, role, PROVIDERS).inner_text() == (
        "Too long to save: one value is 5,000 characters. Easy Admin saves at most 4,096 per value.")
    field.fill("A" * 4100 + "," + "B" * 6000)
    assert "one value is 6,000 characters" in _problem(page, role, PROVIDERS).inner_text()
    field.blur()
    assert _save_label(page) == "Save changes"
    # Both rules fail: the count wins, as the server checks it first.
    field.fill(_distinct(1001) + "," + "A" * 5000)
    assert _problem(page, role, PROVIDERS).inner_text().startswith("Too many values to save: 1,002.")


def test_the_x_a_shorter_value_and_discard_changes_each_end_the_refusal(roles_page, role):
    page = roles_page
    _open_tab(page, "Restrictions")
    field = _setting(page, role, SEARCH_FILTER)
    before = field.input_value()
    field.fill("sourcetype=splktest")
    field.blur()
    assert _save_label(page) == "Save 1 change(s)"
    field.fill("A" * 5000)
    field.blur()
    # The staged edit is gone with the text that replaced it; the x stays to put the value back.
    assert _save_label(page) == "Save changes"
    assert _discard(page, role, SEARCH_FILTER).count() == 1
    _discard(page, role, SEARCH_FILTER).click()
    assert field.input_value() == before
    assert not _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).count() == 0
    assert _is_focused(field)
    assert _discard(page, role, SEARCH_FILTER).count() == 0
    # Not only the screen: a redraw must not bring the refused text back.
    _open_tab(page, "Resources")
    _open_tab(page, "Restrictions")
    assert _setting(page, role, SEARCH_FILTER).input_value() == before
    assert not _marked(page, role, SEARCH_FILTER)

    field = _setting(page, role, SEARCH_FILTER)
    field.fill("A" * 5000)
    field.blur()
    field.fill("sourcetype=splktest")
    field.blur()
    assert not _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).count() == 0
    assert _save_label(page) == "Save 1 change(s)"

    field.fill("A" * 5000)
    field.blur()
    page.locator(ROOT + " .ea-discard").click()       # discard what is staged, then the refusal
    page.locator(ROOT + " .ea-discard").wait_for(state="visible")
    field = _setting(page, role, SEARCH_FILTER)
    field.fill("A" * 5000)
    field.blur()
    assert page.locator(ROOT + " .ea-discard").is_enabled()   # only a refused value exists
    page.locator(ROOT + " .ea-discard").click()
    assert not _marked(page, role, SEARCH_FILTER)
    assert _setting(page, role, SEARCH_FILTER).input_value() == before


def test_saving_other_changes_says_the_long_value_is_left_out(
        roles_page, role, sandbox_client):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Restrictions")
    before = _role(sandbox_client, role).get(SEARCH_FILTER)
    _setting(page, role, SEARCH_FILTER).fill("A" * 5000)
    _setting(page, role, SEARCH_FILTER).blur()
    message = _save(page)
    assert message.startswith("Apply 1 change(s) to 1 role(s)?")
    assert message.endswith(
        "\n\n1 setting cannot be saved as typed and is not included: %s / Search filter." % role)
    content = _role(sandbox_client, role)
    assert "_internal" in _as_set(content["srchIndexesAllowed"])
    assert content.get(SEARCH_FILTER) == before
    assert _setting(page, role, SEARCH_FILTER).input_value() == "A" * 5000
    assert _marked(page, role, SEARCH_FILTER)
    assert _problem(page, role, SEARCH_FILTER).inner_text() == _long_note(5000)


def test_leaving_with_only_a_refused_value_asks_first(roles_page, role):
    page = roles_page
    _open_tab(page, "Restrictions")
    _setting(page, role, SEARCH_FILTER).fill("A" * 5000)
    _setting(page, role, SEARCH_FILTER).blur()
    seen = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.accept()
    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    assert seen == ["beforeunload"]


# ------------------------------------------- the legend: sample cells and "How this page works" (item 176)

HELP = ROOT + " details.ea-help"


def test_the_help_is_closed_at_first_opens_from_the_keyboard_and_survives_a_redraw(open_view, role):
    page = open_view(APP, VIEW, ready=READY)
    assert page.locator(HELP).count() == 1
    assert page.locator(HELP).get_attribute("open") is None
    assert page.locator(ROOT + " .ea-key .ea-key-label").all_inner_texts() == [
        "Ticked: on the role", "Shaded: inherited", "Outlined: unsaved", "Amber: added here"]
    # Closed: the wording is not on screen.
    assert "Click an outlined cell again" not in page.locator(ROOT + " .ea-legend").inner_text()
    page.locator(HELP + " summary").focus()
    page.keyboard.press("Enter")
    page.locator(HELP + "[open]").wait_for()
    assert "Click an outlined cell again to undo that change." in page.locator(HELP).inner_text()
    # A redraw (switching tab) keeps it open, and the page's next visit starts closed.
    _open_tab(page, "Capabilities")
    assert page.locator(HELP + "[open]").count() == 1
    page.reload()
    page.wait_for_selector(READY)
    assert page.locator(HELP).get_attribute("open") is None
    # Space closes it again.
    page.locator(HELP + " summary").focus()
    page.keyboard.press("Space")
    page.locator(HELP + "[open]").wait_for()
    page.keyboard.press("Space")
    page.locator(HELP + ":not([open])").wait_for()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sample_cells_look_like_the_grid_cells(open_view, sandbox, theme, shot):
    child = sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main", imported_roles="user")
    page = open_view(APP, VIEW, theme=theme, ready=READY)
    _open_tab(page, "Capabilities")
    _draw_palette(page, theme)
    _add_column(page, "splktest_added_column")
    real_inherited = _cell(_box(page, child, "change_own_password", field="capabilities"))
    real_added = page.locator(ROOT + " td.ea-added").first
    ticked = _box(page, child, "search", field="capabilities")
    if not ticked.is_checked():
        ticked.check()
    real_changed = _cell(ticked)
    page.mouse.move(0, 0)
    sample = lambda state: page.locator(ROOT + " .ea-key-sample.ea-" + state)
    assert _background(sample("effective")) == _background(real_inherited)
    assert _background(sample("added")) == _background(real_added)
    shadow = "el => getComputedStyle(el).boxShadow"
    assert sample("changed").evaluate(shadow) == real_changed.evaluate(shadow)
    shot(page, "legend-key-" + theme)


def test_a_sample_checkbox_cannot_be_ticked_or_stage_anything(open_view, role):
    page = open_view(APP, VIEW, ready=READY)
    before = page.locator(ROOT + " .ea-save").inner_text()
    sample = page.locator(ROOT + " .ea-key-sample input[type=checkbox]").first
    was = sample.is_checked()
    # Inert and pointer-less: a real click lands on whatever is under the sample, and a forced
    # one does nothing.
    sample.click(force=True, no_wait_after=True)
    assert sample.is_checked() == was
    assert page.locator(ROOT + " .ea-save").inner_text() == before
    assert page.locator(ROOT + " .ea-key-sample [data-item]").count() == 0


# ------------------------------------------------- the Default app choice (item 192)

@pytest.fixture
def app_role(sandbox):
    """A throwaway role whose default app is search, created before the page opens."""
    return sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main", defaultApp="search")


def test_the_default_app_is_a_choice_that_stages_and_saves(open_view, app_role, sandbox_client, shot):
    """The cell is a list of apps, not free text: picking one stages it, the x puts the saved app
    back, and Save writes the pick (read back through splunkd)."""
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _open_tab(page, "Resources")
    select = _setting(page, app_role, "defaultApp")
    assert select.evaluate("el => el.tagName") == "SELECT"
    assert select.input_value() == "search"
    options = select.locator("option").all_inner_texts()
    assert options[0] == "(not set)"
    assert "launcher" in options and options.count("search") == 1

    select.select_option("launcher")
    select.blur()
    assert "ea-changed" in _classes(_cell(select))
    assert _discard(page, app_role, "defaultApp").count() == 1
    assert _save_label(page) == "Save 1 change(s)"
    shot(page, "edit-default-app-staged")

    _discard(page, app_role, "defaultApp").click()
    assert select.input_value() == "search"
    assert _discard(page, app_role, "defaultApp").count() == 0

    select.select_option("launcher")
    select.blur()
    _save(page)
    assert _role(sandbox_client, app_role)["defaultApp"] == "launcher"


# ------------------------------------------------- a default app the account cannot change (item 228)

def test_a_default_app_the_account_cannot_change_is_disabled_and_says_why(sandbox, web, shot):
    """An account that holds edit_roles but cannot write user preferences sees the role's saved
    default app locked, with the reason, while the role's other settings stay editable. A role
    with no default app keeps its choice (there is no object to refuse)."""
    target = sandbox.create_role(label="easyadmin_ui_dapp", srchIndexesAllowed="main", defaultApp="search")
    editor_role = sandbox.create_role(label="easyadmin_ui_dappe", imported_roles="user",
                                      capabilities="edit_roles")
    # The app is for administrators; read access is what lets this user open the page at all.
    acl = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    sandbox.set_app_permissions(APP, read=list((acl.get("perms") or {}).get("read") or []) + [editor_role])
    name, password = sandbox.create_user(roles=[editor_role], label="easyadmin_ui_dappu")
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the editor failed: %s" % exc)
    _show_internal(page)
    _open_tab(page, "Resources")
    _role_filter(page, target)
    select = _setting(page, target, "defaultApp")
    assert select.is_disabled()
    assert select.input_value() == "search"
    note = _cell(select).locator(".ea-setting-note")
    assert note.inner_text().startswith("Only roles that can write user preferences (")
    assert note.inner_text().endswith(") can change a role's default app.")
    assert select.get_attribute("aria-describedby") == note.get_attribute("id")
    assert _setting(page, target, "cumulativeSrchJobsQuota").is_enabled()
    shot(page, "role_management-default-app-locked")


# ------------------------------------------- shading follows what is staged (item 230)

def _is_shaded(page, role, item, field="srchIndexesAllowed"):
    return "ea-effective" in _classes(_cell(_box(page, role, item, field=field)))


def test_an_entry_a_role_lists_and_also_inherits_stays_shaded_when_unticked(open_view, sandbox, shot):
    """The role keeps `main` through its import after Save, so unticking it must not look like a removal."""
    parent = sandbox.create_role(label="easyadmin_ui_par", srchIndexesAllowed="main")
    child = sandbox.create_role(label="easyadmin_ui_kid", srchIndexesAllowed="main", imported_roles=parent)
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    box = _box(page, child, "main")
    cell = _cell(box)
    assert box.is_checked() and not _is_shaded(page, child, "main"), "premise: ticked, so not shaded"
    box.uncheck()
    assert not box.is_checked()
    assert "ea-changed" in _classes(cell)
    assert "ea-effective" in _classes(cell)
    assert cell.get_attribute("title") == "Inherited from imported role %s" % parent
    shot(page, "role_management-unticked-but-inherited")
    box.check()
    assert "ea-changed" not in _classes(cell) and "ea-effective" not in _classes(cell)
    assert not cell.get_attribute("title")


def test_a_shaded_or_locked_box_is_described_with_the_cells_reason(open_view, sandbox):
    """The browser's accessible description of a box is what its cell's hover text says (item 311)."""
    parent = sandbox.create_role(label="easyadmin_ui_dp", srchIndexesAllowed="main")
    child = sandbox.create_role(label="easyadmin_ui_dk", imported_roles=parent)
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    box = _box(page, child, "main")
    inherited = "Inherited from imported role %s" % parent
    expect(box).to_have_accessible_description(inherited)
    # The words are for a screen reader only: they take no room, and they sit inside the grid's own
    # scroll box, so those of the far rows and columns cannot stretch the page.
    hidden = _cell(box).locator(".ea-cell-why")
    assert hidden.bounding_box()["width"] <= 1
    assert "ea-table-wrap" in hidden.evaluate("node => node.offsetParent.className")
    box.check()
    expect(box).to_have_accessible_description("")
    box.uncheck()
    expect(box).to_have_accessible_description(inherited)
    page.locator('%s .ea-delete[data-role="%s"]' % (ROOT, parent)).click()
    page.locator(ROOT + " .ea-delete-panel .ea-delete-none").wait_for()
    page.locator(ROOT + " .ea-delete-stage").click()
    own = _box(page, parent, "main")
    expect(own).to_have_accessible_description("%s is staged for deletion." % parent)
    expect(_box(page, child, "main")).to_have_accessible_description("")
    page.locator(ROOT + " .ea-discard-delete").click()
    expect(_box(page, parent, "main")).to_have_accessible_description("")
    expect(_box(page, child, "main")).to_have_accessible_description(inherited)


def test_ticking_an_import_shades_what_it_gives_without_a_save(open_view, sandbox):
    """Staging an import shades its capabilities on the Capabilities tab and its imports on Inheritance."""
    plain = sandbox.create_role(label="easyadmin_ui_plain", srchIndexesAllowed="main")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _open_tab(page, "Inheritance")
    assert not _is_shaded(page, plain, "user", field="imported_roles"), "premise"
    _box(page, plain, "power", field="imported_roles").check()
    # power imports user: the page works that out from the roles' own lists, before any save.
    shaded = _cell(_box(page, plain, "user", field="imported_roles"))
    assert "ea-effective" in _classes(shaded)
    assert shaded.get_attribute("title") == "Inherited from imported role power"
    _open_tab(page, "Capabilities")
    assert _is_shaded(page, plain, "schedule_search", field="capabilities")
    _open_tab(page, "Inheritance")
    _box(page, plain, "power", field="imported_roles").uncheck()
    assert not _is_shaded(page, plain, "user", field="imported_roles")


def test_the_page_shades_what_the_server_says_when_nothing_is_staged(open_view, sandbox):
    """On real splunkd, every drawn cell is shaded, and says why, exactly as the server's own map does."""
    grand = sandbox.create_role(label="easyadmin_ui_pg", srchIndexesAllowed=["summary", "_intern*"])
    parent = sandbox.create_role(label="easyadmin_ui_pp", srchIndexesAllowed="main", srchIndexesDefault="main",
                                 capabilities="search", imported_roles=grand)
    other = sandbox.create_role(label="easyadmin_ui_pq", srchIndexesAllowed=["main", "_intern*"])
    child = sandbox.create_role(label="easyadmin_ui_pc", srchIndexesAllowed="web*",
                                imported_roles=[parent, other])
    model = sandbox.client.request("GET", "/services/easyadmin/roles")
    indexes = next(tab for tab in model["tabs"] if tab["id"] == "indexes")
    said = indexes["cells"][child]["srchIndexesAllowed"]["effective"]
    # The graph gives a route, a count and a wildcard, so the comparison below covers them.
    assert said["summary"] == "Inherited from imported role %s (through %s)" % (grand, parent)
    assert said["main"] == "Inherited from imported role %s and 1 other" % parent
    assert said["_internal"] == \
        "Matched by wildcard _intern* inherited from imported role %s and 1 other" % other
    page = _show_internal(open_view(APP, VIEW, ready=READY))

    for tab in model["tabs"]:
        if tab["type"] != "matrix":
            continue
        _open_tab(page, tab["label"])
        for field in tab["fields"]:
            if len(tab["fields"]) > 1:
                page.locator(ROOT + " select.ea-field").select_option(field["name"])
                page.wait_for_selector(READY)
            drawn = page.locator(ROOT + " .ea-cell input[data-item]").evaluate_all(
                """boxes => boxes.map(b => [b.getAttribute('data-role'), b.getAttribute('data-item'),
                    b.closest('td').classList.contains('ea-effective'), b.closest('td').getAttribute('title') || ''])""")
            assert drawn, (tab["id"], field["name"])
            for role, item, shaded, title in drawn:
                expected = tab["cells"].get(role, {}).get(field["name"], {}).get("effective", {}).get(item)
                assert shaded == bool(expected), (tab["id"], field["name"], role, item, title, expected)
                if expected:
                    assert title == expected, (role, item)


def test_a_reason_with_an_import_staged_is_the_one_shown_after_the_save(open_view, sandbox):
    """The role in between has the capability set too: Splunk will list it on the imported role only."""
    low = sandbox.create_role(label="easyadmin_ui_sl", srchIndexesAllowed="main", capabilities="edit_tcp")
    middle = sandbox.create_role(label="easyadmin_ui_sm", srchIndexesAllowed="main", capabilities="edit_tcp")
    child = sandbox.create_role(label="easyadmin_ui_sc", imported_roles=middle)
    page = _show_internal(open_view(APP, VIEW, ready=READY))

    def reasons():
        found = []
        for label, field, item in (("Capabilities", "capabilities", "edit_tcp"),
                                   ("Indexes", "srchIndexesAllowed", "main")):
            _open_tab(page, label)
            # A new role lists main itself: untick it, so that the cell says what the imports give.
            box = _box(page, child, item, field=field)
            if box.is_checked():
                box.uncheck()
            found.append(_cell(box).get_attribute("title"))
        return found

    assert reasons() == ["Inherited from imported role %s" % middle] * 2, "premise: as saved"
    _open_tab(page, "Inheritance")
    _box(page, middle, low, field="imported_roles").check()
    staged = reasons()
    assert staged == ["Inherited from imported role %s (through %s)" % (low, middle),
                      "Inherited from imported role %s and 1 other" % middle]
    _save(page)
    assert _as_set(_role(sandbox.client, middle).get("imported_roles")) == {low}, "premise: saved"
    assert reasons() == staged


# ------------------------------------------- "imported:" values follow what is staged (item 313)

# Each box's role and setting, the line under it and the cell's hover text.
_IMPORTED_JS = """inputs => inputs.map(input => {
    const cell = input.closest('td'), line = cell.querySelector('.ea-imported');
    return [input.getAttribute('data-role'), input.getAttribute('data-field'),
            line ? line.textContent : '', cell.getAttribute('title') || ''];
})"""

_IMPORTED_VALUES = {
    "srchJobsQuota": "7", "rtSrchJobsQuota": "9", "srchDiskQuota": "250", "srchTimeWin": "3600",
    "srchTimeEarliest": "86400", "srchFilter": "host=splktest_imported",
    "srchFederatedProvidersAllowed": "splktest_prov_a", "srchFederatedProvidersDefault": "splktest_prov_b",
}


def _imported_lines(page, role=None):
    """{(role, field): (line, hover text)} on the settings tab on show."""
    drawn = page.locator(ROOT + " table.ea-settings .ea-setting-input").evaluate_all(_IMPORTED_JS)
    assert drawn
    return dict(((r, field), (line, title)) for r, field, line, title in drawn
                if (line or title) and role in (None, r))


def _imported_line(page, role, field):
    return _cell(_setting(page, role, field)).locator(".ea-imported")


def _settings_tabs(client):
    model = client.request("GET", "/services/easyadmin/roles")
    return [tab for tab in model["tabs"] if tab["type"] == "settings"]


def _importing_roles(client):
    """The roles that import a role: only they have "imported" lines."""
    model = client.request("GET", "/services/easyadmin/roles")
    return set(role["name"] for role in model["roles"] if role["imported_roles"])


def test_the_imported_lines_are_the_servers_when_nothing_is_staged(open_view, sandbox):
    """On real splunkd, every line and hover text on the three tabs is what the endpoint answered,
    and a role that imports nothing has none although the endpoint answers 0 for it."""
    parent = sandbox.create_role(label="easyadmin_ui_ip", **_IMPORTED_VALUES)
    child = sandbox.create_role(label="easyadmin_ui_ic", imported_roles=parent)
    tabs = _settings_tabs(sandbox.client)
    assert len(tabs) == 3
    importing = _importing_roles(sandbox.client)
    assert child in importing and parent not in importing
    resources = next(tab for tab in tabs if tab["id"] == "resources")
    assert resources["values"][parent]["srchJobsQuota"]["imported"] == "0"
    page = open_view(APP, VIEW, ready=READY)
    for tab in tabs:
        _open_tab(page, tab["label"])
        expected = {}
        for role, fields in tab["values"].items():
            if role not in importing:
                continue
            for field, loaded in fields.items():
                value = loaded["imported"]
                value = ", ".join(value) if isinstance(value, list) else value
                if value not in (None, ""):
                    expected[(role, field)] = ("imported: " + value, "From imported roles: " + value)
        assert expected and _imported_lines(page) == expected, tab["id"]


def test_a_ticked_import_shows_its_values_before_the_save_as_splunk_reports_them_after(open_view, sandbox):
    parent = sandbox.create_role(label="easyadmin_ui_ip", **_IMPORTED_VALUES)
    child = sandbox.create_role(label="easyadmin_ui_ic", srchIndexesAllowed="main")
    tabs = _settings_tabs(sandbox.client)
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    expect(_setting(page, child, "srchJobsQuota")).to_be_visible()
    expect(_imported_line(page, child, "srchJobsQuota")).to_have_count(0)
    _open_tab(page, "Inheritance")
    _box(page, child, parent, field="imported_roles").check()

    before = {}
    for tab in tabs:
        _open_tab(page, tab["label"])
        before.update(_imported_lines(page, child))
    assert dict((field, line) for (_role, field), (line, _title) in before.items()) == \
        dict((field, "imported: " + value) for field, value in _IMPORTED_VALUES.items())
    assert before[(child, "srchJobsQuota")][1] == "From imported roles after Save: 7."
    assert before[(child, "srchFilter")][1] == "From imported roles after Save: host=splktest_imported."

    _save(page)
    content = sandbox.client.request("GET", "/services/authorization/roles/" + child)["entry"][0]["content"]
    after = {}
    for tab in tabs:
        _open_tab(page, tab["label"])
        after.update(_imported_lines(page, child))
    assert dict((key, line) for key, (line, _title) in after.items()) == \
        dict((key, line) for key, (line, _title) in before.items())
    for (_role, field), (line, title) in after.items():
        value = content["imported_" + field]
        value = ", ".join(value) if isinstance(value, list) else str(value)
        assert (line, title) == ("imported: " + value, "From imported roles: " + value), field

    # The last import unticked: the lines and their hover texts go before the save.
    _open_tab(page, "Inheritance")
    _box(page, child, parent, field="imported_roles").uncheck()
    for tab in tabs:
        _open_tab(page, tab["label"])
        assert _imported_lines(page, child) == {}, tab["id"]


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_imported_values_follow_typed_values_and_staged_roles(open_view, sandbox, shot, theme):
    """A value typed on an imported role, and the two ways a value cannot be known before a save."""
    parent = sandbox.create_role(label="easyadmin_ui_ip", srchJobsQuota="7", rtSrchJobsQuota="9",
                                 srchFilter="host=splktest_a_long_search_filter_that_does_not_fit_under_its_field")
    child = sandbox.create_role(label="easyadmin_ui_ic", imported_roles=parent)
    page = open_view(APP, VIEW, theme=theme, ready=READY)
    _draw_palette(page, theme)
    _role_filter(page, "splktest_")
    _open_tab(page, "Resources")
    line = _imported_line(page, child, "srchJobsQuota")
    expect(line).to_have_text("imported: 7")
    # The imported role imports nothing itself: no line beside its own values.
    expect(_setting(page, parent, "srchJobsQuota")).to_be_visible()
    expect(_imported_line(page, parent, "srchJobsQuota")).to_have_count(0)

    # Typed and left: the importer's line follows at once, and the x puts it back.
    _setting(page, parent, "srchJobsQuota").fill("11")
    _setting(page, parent, "srchJobsQuota").press("Tab")
    expect(line).to_have_text("imported: 11")
    expect(_cell(_setting(page, child, "srchJobsQuota"))).to_have_attribute(
        "title", "From imported roles after Save: 11. Saved now: 7.")
    expect(_imported_line(page, child, "rtSrchJobsQuota")).to_have_text("imported: 9")
    # A real click on the x, which the line's redraw must not move from under the pointer.
    page.locator('%s .ea-discard-one[data-role="%s"]' % (ROOT, parent)).click()
    expect(line).to_have_text("imported: 7")

    # A new role has no values until Splunk picks them.
    for name, imported in (("splktest_ui_new_a", None), ("splktest_ui_new_b", "splktest_ui_new_a")):
        page.locator(ROOT + " .ea-new-role-open").click()
        page.locator(ROOT + " input.ea-new-role-name").fill(name)
        page.locator(ROOT + " .ea-new-role-stage").click()
        if imported:
            _open_tab(page, "Inheritance")
            _box(page, name, imported, field="imported_roles").check()
    _box(page, child, "splktest_ui_new_a", field="imported_roles").check()
    _open_tab(page, "Resources")
    _draw_palette(page, theme)
    expect(line).to_have_text("imported (may change on Save): 7")
    unknown = _imported_line(page, "splktest_ui_new_b", "srchJobsQuota")
    expect(unknown).to_have_text("imported: not known until you save")
    # Neither short sentence is cut by the line's width.
    for locator in (line, unknown):
        assert locator.evaluate("node => node.scrollWidth <= node.clientWidth"), locator.inner_text()
    shot(page, "imported-unsaved-resources-" + theme)
    _open_tab(page, "Restrictions")
    _draw_palette(page, theme)
    long = _imported_line(page, child, "srchFilter")
    expect(long).to_contain_text("imported: host=splktest_a_long_search_filter")
    shot(page, "imported-unsaved-restrictions-" + theme)
    _open_tab(page, "Providers")
    _draw_palette(page, theme)
    shot(page, "imported-unsaved-providers-" + theme)
