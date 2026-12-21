"""UI tests for the collapsible sections of App management's object panel (#262).

The panel has three sections: App, copy and clone (open at first), Permissions and Settings
(collapsed at first). Each works on a macro it creates in the search app (``easyadmin_ui_*``,
removed by the ``macro`` fixture).
"""

from playwright.sync_api import expect

from easyadmin_panel_sections import section_toggle
from test_easyadmin_apps_ui import (APP, READY, ROOT, VIEW, _apply, _filter, _object, _open,  # noqa: F401
                                    macro, q)

PANEL = ROOT + " .ea-panel"


def _open_panel(page, name):
    _filter(page, name)
    _object(page, "search", name).locator(".ea-object-name").click()
    page.locator(PANEL + " #ea-panel-title").wait_for()
    return page.locator(PANEL)


def _expanded(page, section):
    return section_toggle(page, section)


def test_the_panel_starts_with_permissions_and_settings_collapsed(open_view, macro, shot):
    name = macro()
    page = _open(open_view)
    panel = _open_panel(page, name)
    expect(_expanded(page, "place")).to_have_attribute("aria-expanded", "true")
    expect(_expanded(page, "perms")).to_have_attribute("aria-expanded", "false")
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "false")
    # What is hidden is still described, and the controls it holds are out of sight.
    expect(_expanded(page, "perms").locator(".ea-section-summary")).to_contain_text("This app only, owner ")
    expect(_expanded(page, "settings").locator(".ea-section-summary")).to_have_text("1 setting")
    expect(panel.locator("#ea-sharing")).to_be_hidden()
    expect(panel.locator(".ea-settings")).to_be_hidden()
    # Never collapsed: the actions, and the App section's fields.
    expect(panel.locator('button[data-fid="panel-delete"]')).to_be_visible()
    expect(panel.locator("#ea-app")).to_be_visible()
    # aria-controls names the body the heading opens.
    controls = _expanded(page, "perms").get_attribute("aria-controls")
    expect(panel.locator("#" + controls)).to_be_hidden()
    shot(page, "app_management_panel_sections_collapsed")


def test_the_keyboard_opens_and_closes_a_section_and_focus_stays_on_its_heading(open_view, macro, shot):
    name = macro()
    page = _open(open_view)
    panel = _open_panel(page, name)
    heading = _expanded(page, "perms")
    heading.focus()
    page.keyboard.press("Enter")
    expect(heading).to_have_attribute("aria-expanded", "true")
    expect(panel.locator("#ea-sharing")).to_be_visible()
    expect(heading).to_be_focused()
    expect(heading.locator(".ea-section-summary")).to_have_count(0)
    shot(page, "app_management_panel_permissions_open")
    page.keyboard.press("Space")
    expect(heading).to_have_attribute("aria-expanded", "false")
    expect(panel.locator("#ea-sharing")).to_be_hidden()
    expect(heading).to_be_focused()
    # Sections work on their own: Settings was not touched.
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "false")


def test_open_sections_carry_over_to_another_object_and_reset_on_reload(open_view, macro):
    first, second = macro(), macro()
    page = _open(open_view)
    _open_panel(page, first)
    _expanded(page, "settings").click()
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "true")
    expect(page.locator(PANEL + " .ea-settings")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(PANEL)).to_have_count(0)
    _open_panel(page, second)
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "true")
    expect(_expanded(page, "perms")).to_have_attribute("aria-expanded", "false")
    # Staging a change redraws the panel and keeps them.
    page.locator(PANEL + ' button[data-fid="panel-clone"]').click()
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "true")
    page.reload()
    page.wait_for_selector(READY)
    page.locator(ROOT + ' input[data-fid="builtin"]').check()
    page.wait_for_selector(ROOT + ' .ea-app[data-app="search"]')
    _open_panel(page, second)
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "false")


def test_a_staged_change_in_a_collapsed_section_is_marked_and_the_mark_goes_with_it(open_view, macro, shot):
    name = macro()
    page = _open(open_view)
    panel = _open_panel(page, name)
    mark = _expanded(page, "perms").locator(".ea-section-changed")
    _expanded(page, "perms").click()
    panel.locator("#ea-sharing").select_option("global")
    expect(mark).to_have_count(0)               # open: the change itself is in view
    _expanded(page, "perms").click()
    expect(mark).to_have_text("changed")
    expect(_expanded(page, "place").locator(".ea-section-changed")).to_have_count(0)
    shot(page, "app_management_panel_section_changed")
    # Undo staged changes takes the mark away.
    panel.locator('button[data-fid="panel-undo"]').click()
    expect(mark).to_have_count(0)
    # So does the cross on the object's own badge.
    _expanded(page, "perms").click()
    panel.locator("#ea-sharing").select_option("global")
    _expanded(page, "perms").click()
    expect(mark).to_have_text("changed")
    _object(page, "search", name).locator(".ea-discard-one").first.click()
    expect(page.locator(PANEL + ' button[data-fid="panel-section:perms"] .ea-section-changed')).to_have_count(0)


def test_typing_in_a_collapsed_settings_section_is_kept_and_said_so(open_view, macro):
    name = macro()
    page = _open(open_view)
    panel = _open_panel(page, name)
    _expanded(page, "settings").click()
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    _expanded(page, "settings").click()
    expect(panel.locator(".ea-settings")).to_be_hidden()
    expect(_expanded(page, "settings").locator(".ea-section-typing")).to_have_text("typing not staged")
    _expanded(page, "settings").click()
    expect(panel.locator("#ea-edit-value")).to_have_value("index=_audit")
    expect(_expanded(page, "settings").locator(".ea-section-typing")).to_have_count(0)
    # Cancel clears the typing, so the mark does not come back.
    panel.locator('button[data-fid="setting-cancel:definition"]').click()
    _expanded(page, "settings").click()
    expect(_expanded(page, "settings").locator(".ea-section-typing")).to_have_count(0)


def test_staging_a_setting_edit_marks_the_collapsed_settings_heading(open_view, macro):
    name = macro()
    page = _open(open_view)
    panel = _open_panel(page, name)
    _expanded(page, "settings").click()
    panel.locator('button[data-fid="setting-edit:definition"]').click()
    panel.locator("#ea-edit-value").fill("index=_audit")
    panel.locator('button[data-fid="setting-stage:definition"]').click()
    # Focus went to the control inside the open section, which stays open.
    expect(_expanded(page, "settings")).to_have_attribute("aria-expanded", "true")
    _expanded(page, "settings").click()
    expect(_expanded(page, "settings").locator(".ea-section-changed")).to_have_text("changed")
    _expanded(page, "settings").click()
    panel.locator('button[data-fid="setting-discard:definition"]').click()
    _expanded(page, "settings").click()
    expect(_expanded(page, "settings").locator(".ea-section-changed")).to_have_count(0)
