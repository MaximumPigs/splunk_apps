"""Role management's "Copy to N selected" on the settings tabs, in a real browser (item 353).

Only sandbox roles are ever ticked: the table is filtered to their name prefix before the header box
is used, which would otherwise reach the owner's own roles. Each save is checked in splunkd.
"""

import json
import re

import pytest

from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import write_user_prefs

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _as_set, _open_tab, _role, _save,
                                    _setting)
from easyadmin_ui_scan import assert_accessible

LABEL = "easyadmin_rcp"
NAME_FORM = ROOT + " .ea-new-role"


def _tick(page, role):
    return page.locator('%s input.ea-select-role[data-role="%s"]' % (ROOT, role))


def _copy_button(page, role, field):
    return page.locator('%s .ea-copy-selected[data-role="%s"][data-field="%s"]' % (ROOT, role, field))


def _type_and_leave(page, role, field, value):
    _setting(page, role, field).fill(value)
    _setting(page, role, field).blur()


def _prefix(name):
    """The part of a sandbox name shared by roles made with one label."""
    return name.rsplit("_", 1)[0] + "_"


def _filter_roles(page, text):
    page.locator(ROOT + " .ea-role-filter").fill(text)
    page.wait_for_selector('%s .ea-table-wrap[data-role-filter="%s"]' % (ROOT, text))


def _message(page):
    return page.locator(ROOT + " .ea-message.ea-info")


def _stage_new_role(page, name):
    page.locator(ROOT + " .ea-new-role-open").click()
    page.locator(NAME_FORM + " input.ea-new-role-name").fill(name)
    page.locator(NAME_FORM + " .ea-new-role-stage").click()


def _stage_deletion(page, role):
    page.locator('%s .ea-delete[data-role="%s"]' % (ROOT, role)).click()
    page.locator(ROOT + " .ea-delete-panel .ea-delete-none").wait_for()
    page.locator(ROOT + " .ea-delete-panel .ea-delete-stage").click()


def _roles(sandbox, count, **attributes):
    """``count`` throwaway roles sharing a prefix, read back before any page opens."""
    names = [sandbox.create_role(label=LABEL, **attributes) for _ in range(count)]
    for name in names:
        content = _role(sandbox.client, name)
        for key, value in attributes.items():
            assert str(value) in str(content.get(key)), (name, key, content.get(key))
    return names


def test_settings_of_all_four_kinds_are_copied_to_selected_roles_and_saved(sandbox, open_view, shot):
    source, first, second = _roles(sandbox, 3, srchJobsQuota="4")
    splunk = sandbox.client
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    _filter_roles(page, _prefix(source))
    _type_and_leave(page, source, "srchJobsQuota", "9")
    button = _copy_button(page, source, "srchJobsQuota")
    expect(button).to_be_hidden()                      # nobody else is ticked yet
    _tick(page, first).check()
    _tick(page, second).check()
    expect(button).to_have_text("Copy to 2 selected")
    expect(button).to_have_attribute(
        "aria-label", "Copy to 2 selected: Standard user search limit 9 to 2 selected roles")
    button.click()
    expect(_setting(page, first, "srchJobsQuota")).to_have_value("9")
    expect(_setting(page, second, "srchJobsQuota")).to_have_value("9")
    expect(_message(page)).to_contain_text("Copied Standard user search limit 9 to 2 selected roles.")
    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 3 change(s)")
    expect(button).to_be_focused()
    _setting(page, source, "defaultApp").select_option("search")
    _copy_button(page, source, "defaultApp").click()
    expect(_message(page)).to_contain_text("Copied Default app search to 2 selected roles.")
    shot(page, "role_management-copied")

    # The same roles are ticked on the other two settings tabs.
    _open_tab(page, "Restrictions")
    expect(_tick(page, first)).to_be_checked()
    expect(_tick(page, second)).to_be_checked()
    _type_and_leave(page, source, "srchFilter", "sourcetype=splktest_copied")
    _copy_button(page, source, "srchFilter").click()
    expect(_setting(page, second, "srchFilter")).to_have_value("sourcetype=splktest_copied")
    _open_tab(page, "Providers")
    expect(_tick(page, first)).to_be_checked()
    _type_and_leave(page, source, "srchFederatedProvidersAllowed", "splktest_provider")
    _copy_button(page, source, "srchFederatedProvidersAllowed").click()
    expect(_setting(page, second, "srchFederatedProvidersAllowed")).to_have_value("splktest_provider")

    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 12 change(s)")
    assert "Apply 12 change(s) to 3 role(s)?" in _save(page)
    for name in (source, first, second):
        content = _role(splunk, name)
        assert str(content["srchJobsQuota"]) == "9", name
        assert content["defaultApp"] == "search", name
        assert content["srchFilter"] == "sourcetype=splktest_copied", name
        assert _as_set(content["srchFederatedProvidersAllowed"]) == {"splktest_provider"}, name
    # Still ticked after the save.
    expect(_tick(page, first)).to_be_checked()


def test_a_new_role_receives_a_copy_and_a_role_staged_for_deletion_cannot_be_ticked(sandbox, open_view, shot):
    source, plain, doomed = _roles(sandbox, 3, srchFederatedProvidersAllowed="splktest_provider")
    splunk = sandbox.client
    created = _prefix(source) + "new"
    sandbox.track("role", created)                     # the app creates it: swept with the rest
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Providers")
    _filter_roles(page, _prefix(source))
    _tick(page, doomed).check()
    _stage_new_role(page, created)
    _stage_deletion(page, doomed)
    box = _tick(page, doomed)
    expect(box).to_be_disabled()
    expect(box).not_to_be_checked()
    expect(box).to_have_attribute("title", doomed + " is staged for deletion.")
    header = page.locator(ROOT + " input.ea-select-all")
    expect(header).to_have_attribute("aria-label", "Select all 3 roles shown that you can change")
    header.check()
    expect(box).not_to_be_checked()
    expect(_tick(page, created)).to_be_checked()

    # An empty list reaches the saved role and not the new one, and the page says why.
    _type_and_leave(page, source, "srchFederatedProvidersAllowed", "")
    button = _copy_button(page, source, "srchFederatedProvidersAllowed")
    expect(button).to_have_text("Copy to 1 selected")
    button.click()
    expect(_message(page)).to_contain_text("Copied Included federated providers (empty) to 1 selected role.")
    expect(_message(page)).to_contain_text(
        "1 selected role was not changed: a new role starts with Splunk's default, and an empty list "
        "cannot be set before it is created.")
    expect(_setting(page, plain, "srchFederatedProvidersAllowed")).to_have_value("")
    shot(page, "role_management-copy-left-out")

    _open_tab(page, "Resources")
    _type_and_leave(page, source, "srchJobsQuota", "9")
    button = _copy_button(page, source, "srchJobsQuota")
    expect(button).to_have_text("Copy to 2 selected")   # plain and the new role, not the doomed one
    button.click()
    expect(_setting(page, created, "srchJobsQuota")).to_have_value("9")
    expect(_setting(page, doomed, "srchJobsQuota")).not_to_have_value("9")
    before = str(_role(splunk, doomed)["srchJobsQuota"])
    page.locator('%s .ea-discard-delete[data-role="%s"]' % (ROOT, doomed)).click()
    expect(_tick(page, doomed)).to_be_enabled()
    expect(_tick(page, doomed)).not_to_be_checked()     # undoing does not bring the tick back
    _save(page)
    assert str(_role(splunk, created)["srchJobsQuota"]) == "9"
    assert str(_role(splunk, plain)["srchJobsQuota"]) == "9"
    assert str(_role(splunk, doomed)["srchJobsQuota"]) == before
    # What the README says of a new role: nothing was sent for its providers, so it has every one.
    assert _as_set(_role(splunk, created)["srchFederatedProvidersAllowed"]) == {"*"}
    assert _as_set(_role(splunk, plain)["srchFederatedProvidersAllowed"]) == set()
    assert _as_set(_role(splunk, doomed)["srchFederatedProvidersAllowed"]) == {"splktest_provider"}
    expect(_tick(page, created)).to_be_checked()        # a created role keeps its tick


def test_copy_and_tick_boxes_take_a_real_click_straight_after_typing(sandbox, open_view):
    """The change that typing ends with fires as the mouse goes down: nothing may move the button or
    the box from under the pointer."""
    source, first, second = _roles(sandbox, 3)
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    _filter_roles(page, _prefix(source))
    # The rows as drawn, top to bottom: the box clicked below must be under the field typed in.
    drawn = page.locator(ROOT + " tbody .ea-role-name").all_inner_texts()
    source, first, second = [n.strip() for n in drawn]
    _type_and_leave(page, source, "srchJobsQuota", "9")
    _tick(page, first).check()
    _tick(page, second).check()
    button = _copy_button(page, source, "srchJobsQuota")
    button.click()
    expect(_message(page)).to_contain_text("Copied Standard user search limit 9")
    _setting(page, source, "srchJobsQuota").fill("12")    # not left: the click ends the typing
    button.click()
    expect(_message(page)).to_contain_text("Copied Standard user search limit 12 to 2 selected roles.")
    expect(_setting(page, second, "srchJobsQuota")).to_have_value("12")
    expect(button).to_be_focused()

    # A message goes away above the table, and a button appears in the row: the click still lands.
    _setting(page, source, "rtSrchJobsQuota").fill("7")
    _tick(page, second).click()
    expect(_tick(page, second)).not_to_be_checked()
    expect(_copy_button(page, source, "rtSrchJobsQuota")).to_have_text("Copy to 1 selected")
    expect(button).to_have_text("Copy to 1 selected")
    expect(_message(page)).to_have_count(0)

    # A number emptied and left is refused with a note that makes its row taller.
    row = _setting(page, source, "srchDiskQuota").locator("xpath=ancestor::tr[1]")
    height = row.bounding_box()["height"]
    _setting(page, source, "srchDiskQuota").fill("")
    _tick(page, second).click()
    expect(_tick(page, second)).to_be_checked()
    expect(_setting(page, source, "srchDiskQuota")).to_have_attribute("aria-invalid", "true")
    assert row.bounding_box()["height"] > height, "the premise"

    # A tab pressed straight after typing opens, though its strip is drawn anew with the new count.
    _setting(page, source, "cumulativeSrchJobsQuota").fill("8")
    page.locator(ROOT + ' .ea-tab:has-text("Restrictions")').click()
    expect(_setting(page, source, "srchFilter")).to_be_visible()
    expect(_tick(page, second)).to_be_checked()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_role_tick_boxes_and_copy_button_are_readable_in_both_themes(sandbox, web, shot, theme):
    """With a new role, a role staged for deletion and a locked default app (stubbed: no role on the
    dev target locks one for an admin) on show; the UX audit's axe scan runs while the button and then
    the message are drawn. Nothing is saved."""
    source, other, locked, doomed = _roles(sandbox, 4)
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_rcp_theme")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    reason = "Only roles that can write user preferences (admin) can change a role's default app."

    def handle(route):
        response = route.fetch()
        document = response.json()
        resources = next(t for t in document["tabs"] if t["id"] == "resources")
        resources["values"][locked]["defaultApp"]["locked"] = reason
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    try:
        page = web.new_user_page(name, password)
        page.route("**/services/easyadmin/roles?**", handle)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    expect(page.locator(ROOT)).to_have_class(re.compile(r"\bea-dark\b") if theme == "dark"
                                             else re.compile(r"^(?!.*\bea-dark\b)"))
    _open_tab(page, "Resources")
    _filter_roles(page, _prefix(source))
    _stage_new_role(page, _prefix(source) + "new")
    _stage_deletion(page, doomed)
    page.locator(ROOT + " input.ea-select-all").check()
    # A saved value's button, shown while its field has focus (item 409).
    _setting(page, source, "srchJobsQuota").focus()
    saved = _copy_button(page, source, "srchJobsQuota")
    expect(saved).to_have_text("Copy to 3 selected")
    assert saved.bounding_box()["height"] >= 24
    shot(page, "role_management-copy-saved-" + theme)
    assert_accessible(page, APP, VIEW, "role-copy-saved-" + theme)
    _setting(page, source, "defaultApp").select_option("search")
    button = _copy_button(page, source, "defaultApp")
    expect(button).to_have_text("Copy to 2 selected")   # other and the new one, not the locked one
    assert button.bounding_box()["height"] >= 24
    button.focus()
    shot(page, "role_management-copy-button-" + theme)
    assert_accessible(page, APP, VIEW, "role-copy-button-" + theme)
    button.click()
    expect(_message(page)).to_contain_text("Copied Default app search to 2 selected roles.")
    expect(_message(page)).to_contain_text("1 selected role was not changed: only roles that can write")
    shot(page, "role_management-copy-message-" + theme)
    assert_accessible(page, APP, VIEW, "role-copy-message-" + theme)
    for tab, field, value in (("Restrictions", "srchFilter", "sourcetype=a_long_enough_filter " * 4),
                              ("Providers", "srchFederatedProvidersAllowed", "splktest_provider")):
        _open_tab(page, tab)
        _type_and_leave(page, source, field, value)
        expect(_copy_button(page, source, field)).to_have_text("Copy to 3 selected")
        shot(page, "role_management-copy-%s-%s" % (tab.lower(), theme))
        assert_accessible(page, APP, VIEW, "role-copy-%s-%s" % (tab.lower(), theme))


def test_the_tick_and_role_columns_stay_put_when_settings_scroll_sideways(sandbox, open_view, shot):
    role = _roles(sandbox, 1)[0]
    page = open_view(APP, VIEW, ready=READY)
    page.set_viewport_size({"width": 1000, "height": 800})
    _open_tab(page, "Resources")
    _filter_roles(page, role)
    shot(page, "role_management-settings-narrow")
    wrap = page.locator(ROOT + " .ea-table-wrap")
    row = '%s tbody tr:has(th.ea-role .ea-role-name:text-is("%s"))' % (ROOT, role)
    tick, name = page.locator(row + " td.ea-select-cell"), page.locator(row + " th.ea-role")
    tick.scroll_into_view_if_needed()
    before = [tick.bounding_box(), name.bounding_box()]
    assert abs(before[1]["x"] - (before[0]["x"] + before[0]["width"])) <= 1, "no gap or overlap"
    wrap.evaluate("el => { el.scrollLeft = 300; }")
    expect(wrap).to_have_js_property("scrollLeft", 300)
    after = [tick.bounding_box(), name.bounding_box()]
    assert [round(b["x"]) for b in after] == [round(b["x"]) for b in before]
    assert abs(after[1]["x"] - (after[0]["x"] + after[0]["width"])) <= 1
    head = page.locator(ROOT + " thead th.ea-select-head").bounding_box()
    assert round(head["x"]) == round(after[0]["x"])
    shot(page, "role_management-settings-scrolled")


def test_the_tick_column_does_not_narrow_the_role_column_at_1280_wide(sandbox, open_view, shot):
    role = _roles(sandbox, 1)[0]
    page = open_view(APP, VIEW, ready=READY)
    page.set_viewport_size({"width": 1280, "height": 800})
    _open_tab(page, "Resources")
    _filter_roles(page, role)
    shot(page, "role_management-settings-1280")
    head = page.locator(ROOT + " thead th.ea-name-head")
    with_ticks = head.bounding_box()["width"]
    # The same table with the tick column taken out, which is how it was drawn before it had one.
    page.evaluate("""root => {
        document.querySelectorAll(root + ' .ea-select-cell, ' + root + ' .ea-select-head').forEach(c => c.remove());
    }""", ROOT)
    without = head.bounding_box()["width"]
    assert with_ticks >= without - 1, "%s with the tick column, %s without" % (with_ticks, without)


# ------------------------------------------------- a saved value, from the focused field (item 409)

def test_a_saved_search_filter_is_copied_from_the_keyboard_and_saved(sandbox, open_view, shot):
    source = _roles(sandbox, 1, srchFilter="sourcetype=splktest_saved")[0]
    first, second = _roles(sandbox, 2)
    splunk = sandbox.client
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Restrictions")
    _filter_roles(page, _prefix(source))
    _tick(page, first).check()
    _tick(page, second).check()
    button = _copy_button(page, source, "srchFilter")
    expect(button).to_have_count(0)                     # nothing is staged and nothing has focus
    _setting(page, source, "srchFilter").focus()
    expect(button).to_have_text("Copy to 2 selected")
    expect(button).to_have_attribute(
        "aria-label", "Copy to 2 selected: Search filter sourcetype=splktest_saved to 2 selected roles")
    shot(page, "role_management-copy-saved-focused")
    page.keyboard.press("Tab")
    expect(button).to_be_focused()
    page.keyboard.press("Enter")
    expect(_setting(page, first, "srchFilter")).to_have_value("sourcetype=splktest_saved")
    expect(_setting(page, second, "srchFilter")).to_have_value("sourcetype=splktest_saved")
    expect(_message(page)).to_contain_text("Copied Search filter sourcetype=splktest_saved to 2 selected roles.")
    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 2 change(s)")
    expect(button).to_be_focused()
    page.locator(ROOT + " .ea-role-filter").focus()
    expect(button).to_have_count(0)                     # gone with the focus
    assert "Apply 2 change(s) to 2 role(s)?" in _save(page)
    for name in (source, first, second):
        assert _role(splunk, name)["srchFilter"] == "sourcetype=splktest_saved", name


def test_clicks_below_a_saved_values_button_land_where_they_are_aimed(sandbox, open_view, shot):
    """The button goes as focus moves to a lower row. Its row must not shrink under the pointer: the
    second click of a double-click would press a copy button."""
    source = _roles(sandbox, 3, srchJobsQuota="4")[0]
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    _filter_roles(page, _prefix(source))
    top, below, third = [n.strip() for n in page.locator(ROOT + " tbody .ea-role-name").all_inner_texts()]
    _tick(page, third).check()
    button = _copy_button(page, top, "srchJobsQuota")
    row = _setting(page, top, "srchJobsQuota").locator("xpath=ancestor::tr[1]")
    plain = row.bounding_box()["height"]
    _setting(page, top, "srchJobsQuota").click()
    expect(button).to_have_text("Copy to 1 selected")
    held = row.bounding_box()["height"]
    assert held > plain, "the premise: the button makes its row taller"

    lower = _setting(page, below, "srchJobsQuota")
    box = lower.bounding_box()
    page.mouse.move(box["x"] + 8, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.up()
    page.wait_for_timeout(200)      # a person's double-click: the page has time to redraw between
    page.mouse.down(click_count=2)
    page.mouse.up(click_count=2)
    expect(lower).to_be_focused()
    assert abs(lower.bounding_box()["y"] - box["y"]) <= 1, "the field moved under the pointer"
    assert lower.evaluate("e => e.selectionEnd - e.selectionStart") > 0, "the double-click selects text"
    expect(button).to_be_hidden()
    assert row.bounding_box()["height"] == held, "the place is kept"
    expect(page.locator(ROOT + " .ea-save")).to_be_disabled()
    expect(_message(page)).to_have_count(0)
    page.mouse.move(2, 2)           # off the field: the place is given up
    expect(button).to_have_count(0)
    assert row.bounding_box()["height"] < held
    shot(page, "role_management-copy-saved-moved-on")

    _setting(page, top, "srchJobsQuota").click()
    expect(button).to_be_visible()
    _tick(page, below).click()
    expect(_tick(page, below)).to_be_checked()
    expect(button).to_be_hidden()
