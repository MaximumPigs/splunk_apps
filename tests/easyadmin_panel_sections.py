"""Helpers for the UI tests of App management's object panel, whose Permissions and Settings
sections start collapsed (#262): a control inside a collapsed section is not visible, so a test
that acts on it opens the section first."""

from playwright.sync_api import expect

PANEL_SECTIONS = ("place", "perms", "settings")


def section_toggle(page, section, root="#easyadmin-apps"):
    return page.locator('%s .ea-panel button[data-fid="panel-section:%s"]' % (root, section))


def expand_panel_sections(page, *sections, root="#easyadmin-apps"):
    """Open the object panel's sections (all three by default) that are collapsed.

    The page keeps which are open for the visit, so one call after the first panel opens is enough
    until the page reloads; calling it again is harmless.
    """
    for section in sections or PANEL_SECTIONS:
        toggle = section_toggle(page, section, root)
        toggle.wait_for()
        if toggle.get_attribute("aria-expanded") == "false":
            toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
