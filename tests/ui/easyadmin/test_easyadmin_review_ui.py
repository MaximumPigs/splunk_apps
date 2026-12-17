"""UI tests for the Review changes panel on Role and User management (item 175), in a real browser.

Save no longer asks with a browser confirm box: it opens a panel that lists every staged change, each
with its own x, and Apply sends them. These tests prove what only a browser shows: the panel is a
modal dialog with focus in it, a change a filter hides is listed and tagged, the x undoes the change
in the grid behind it, a long value is cut, and the panel follows the page's theme and font size.

Everything lands on a throwaway role or user made through ``sandbox`` (``splktest_*``).
"""

import pytest
from playwright.sync_api import expect

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _as_set, _box, _classes, _open_tab, _role,
                                    _setting, _show_internal)
import test_easyadmin_users_ui as users_ui

REVIEW = ROOT + " .ea-review"
USERS_REVIEW = users_ui.ROOT + " .ea-review"


@pytest.fixture
def role(sandbox):
    return sandbox.create_role(label="easyadmin_ui", srchIndexesAllowed="main")


@pytest.fixture
def roles_page(open_view, role):
    return _show_internal(open_view(APP, VIEW, ready=READY))


@pytest.fixture
def native_dialogs(page):
    """Every native dialog the page opens (there must be none): the review replaces the confirm box."""
    seen = []

    def answer(dialog):
        seen.append(dialog.message)
        dialog.dismiss()
    page.on("dialog", answer)
    return seen


def _save_count(page, root=ROOT):
    return page.locator(root + " .ea-save").inner_text().strip()


def _open_review(page, root=ROOT):
    page.locator(root + " .ea-save").click()
    page.wait_for_selector(root + " .ea-review")


def _line(page, owner, item=None, root=ROOT):
    selector = '%s .ea-review-line[data-owner="%s"]' % (root, owner)
    if item is not None:
        selector += '[data-item="%s"]' % item
    return page.locator(selector)


def _active(page):
    return page.evaluate("() => { const a = document.activeElement; return a ? "
                         "(a.className || a.tagName) : ''; }")


def _inside_review(page, root=ROOT):
    return page.evaluate("(root) => !!document.activeElement && !!document.activeElement.closest(root + ' .ea-review')",
                         root)


def _hex_to_rgb(value):
    value = value.strip().lstrip("#")
    return "rgb(%d, %d, %d)" % tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


# ---------------------------------------------------------------- role management

def test_save_opens_a_modal_review_and_sends_nothing(roles_page, role, native_dialogs, shot):
    page = roles_page
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" and "/services/easyadmin/" in r.url else None)
    _box(page, role, "_internal").check()
    _open_review(page)
    panel = page.locator(REVIEW)
    assert panel.get_attribute("role") == "dialog"
    assert panel.get_attribute("aria-modal") == "true"
    title_id = panel.get_attribute("aria-labelledby")
    assert page.locator(REVIEW + " #" + title_id).inner_text() == "Review changes"
    assert page.evaluate("() => document.activeElement.id") == title_id     # focus lands on the heading
    assert page.locator(REVIEW + " .ea-review-summary").inner_text() == "Apply 1 change(s) to 1 role(s)?"
    line = _line(page, role)
    assert line.count() == 1
    assert line.locator(".ea-review-where").inner_text() == "Indexes / Included"
    assert line.locator(".ea-review-item").inner_text() == "_internal"
    assert line.locator(".ea-review-change").inner_text() == "unticked → ticked"
    assert page.locator(REVIEW + " .ea-review-apply").inner_text() == "Apply 1 change(s)"
    shot(page, "role_management-review")
    page.wait_for_timeout(300)
    assert posts == [] and native_dialogs == []


def test_a_change_a_filter_hides_is_listed_and_tagged(roles_page, role, shot):
    """The motivating case: a tick on a role Filter roles hides is still saved, and the review says so."""
    page = roles_page
    _box(page, role, "_internal").check()
    page.locator(ROOT + " .ea-role-filter").fill("power")
    page.wait_for_function("() => document.querySelector('%s .ea-table-wrap')"
                           ".getAttribute('data-role-filter') === 'power'" % ROOT)
    assert page.locator(ROOT + ' input[data-role="%s"]' % role).count() == 0     # the grid no longer shows it
    _open_review(page)
    line = _line(page, role)
    assert line.count() == 1
    assert line.locator(".ea-review-hidden").inner_text() == "hidden by filter"
    assert line.locator(".ea-review-where").inner_text() == "Indexes / Included"
    shot(page, "role_management-review-hidden")


def test_the_x_undoes_the_change_in_the_grid_and_apply_sends_the_rest(roles_page, role, sandbox_client):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_tab(page, "Capabilities")
    _box(page, role, "schedule_search", field="capabilities").check()
    _open_tab(page, "Indexes")
    assert _save_count(page) == "Save 2 change(s)"
    _open_review(page)
    assert page.locator(REVIEW + " .ea-review-line").count() == 2
    # Lines follow the tab order: Indexes first.
    assert _line(page, role, "_internal").count() == 1
    _line(page, role, "_internal").locator(".ea-review-discard").click()

    assert page.locator(REVIEW + " .ea-review-line").count() == 1
    assert page.locator(REVIEW + " .ea-review-summary").inner_text() == "Apply 1 change(s) to 1 role(s)?"
    assert page.locator(REVIEW + " .ea-review-apply").inner_text() == "Apply 1 change(s)"
    assert _save_count(page) == "Save 1 change(s)"            # the page behind dropped at once
    box = _box(page, role, "_internal")
    assert not box.is_checked() and "ea-changed" not in _classes(box.locator("xpath=ancestor::td[1]"))
    assert page.locator(ROOT + " .ea-tab:has-text('Indexes') .ea-tab-count").count() == 0
    assert "ea-review-discard" in _active(page)               # focus moved to the x that is left

    page.locator(REVIEW + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    content = _role(sandbox_client, role)
    assert _as_set(content["srchIndexesAllowed"]) == {"main"}
    assert "schedule_search" in _as_set(content["capabilities"])
    assert "ea-role-filter" in _active(page)                  # nothing failed: focus is on the filter


def test_the_last_x_closes_the_review_and_sends_nothing(roles_page, role, sandbox_client):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_review(page)
    page.locator(REVIEW + " .ea-review-discard").click()
    assert page.locator(REVIEW).count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert "Nothing left to save: every change was discarded." in \
        page.locator(ROOT + " .ea-messages").inner_text()
    assert "ea-role-filter" in _active(page)
    assert _as_set(_role(sandbox_client, role)["srchIndexesAllowed"]) == {"main"}


@pytest.mark.parametrize("close", ["keep", "escape", "backdrop"])
def test_keeping_the_review_open_or_closing_it_keeps_everything_staged(roles_page, role, close):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_review(page)
    if close == "keep":
        page.locator(REVIEW + " .ea-review-keep").click()
    elif close == "escape":
        page.keyboard.press("Escape")
    else:
        page.locator(ROOT + " .ea-review-backdrop").click(position={"x": 20, "y": 20})
    assert page.locator(REVIEW).count() == 0
    assert _save_count(page) == "Save 1 change(s)"
    assert _box(page, role, "_internal").is_checked()
    assert "ea-save" in _active(page)                          # focus is back on Save


def test_tab_stays_inside_the_review(roles_page, role):
    page = roles_page
    _box(page, role, "_internal").check()
    _open_review(page)
    page.keyboard.press("Shift+Tab")
    assert _inside_review(page)
    assert "ea-review-apply" in _active(page)                  # wrapped from the heading to the last control
    page.keyboard.press("Tab")
    assert _inside_review(page)
    assert "ea-review-discard" in _active(page)                # and on from the last to the first
    for _ in range(6):
        page.keyboard.press("Tab")
        assert _inside_review(page)


def test_a_long_value_is_cut_until_it_is_hovered_or_focused(roles_page, role, shot):
    page = roles_page
    _open_tab(page, "Restrictions")
    long_value = "sourcetype=" + "a" * 4000
    _setting(page, role, "srchFilter").fill(long_value)
    _setting(page, role, "srchFilter").press("Tab")
    _open_review(page)
    cut = page.locator(REVIEW + " .ea-review-cut")
    assert cut.count() == 1
    assert cut.get_attribute("title") == long_value and cut.get_attribute("tabindex") == "0"
    assert cut.evaluate("el => getComputedStyle(el).whiteSpace") == "nowrap"
    assert cut.inner_text().endswith("…") and len(cut.inner_text()) == 61
    # The rest of the panel is still on screen, whatever the value's length.
    box = page.locator(REVIEW + " .ea-review-apply").bounding_box()
    viewport = page.viewport_size
    assert box and box["y"] + box["height"] <= viewport["height"]
    shot(page, "role_management-review-long-value")
    cut.hover()
    assert cut.evaluate("el => getComputedStyle(el).whiteSpace") == "normal"
    page.mouse.move(5, 5)
    assert cut.evaluate("el => getComputedStyle(el).whiteSpace") == "nowrap"
    cut.focus()
    assert cut.evaluate("el => getComputedStyle(el).whiteSpace") == "normal"
    box = page.locator(REVIEW + " .ea-review-apply").bounding_box()
    assert box and box["y"] + box["height"] <= viewport["height"]


def test_the_panel_reads_at_the_pages_font_size_and_in_both_palettes(roles_page, role, shot):
    page = roles_page
    _open_tab(page, "Restrictions")        # the settings table fixes 12px; the panel must not inherit that
    _setting(page, role, "srchFilter").fill("sourcetype=x")
    _setting(page, role, "srchFilter").press("Tab")
    _open_review(page)
    page_size = page.locator(ROOT).evaluate("el => getComputedStyle(el).fontSize")
    assert page.locator(REVIEW + " .ea-review-line").evaluate("el => getComputedStyle(el).fontSize") == page_size
    assert page.locator(REVIEW + " .ea-review-summary").evaluate("el => getComputedStyle(el).fontSize") == page_size
    for dark in (False, True):
        # The page's own class decides the palette (the follow-user-theme pattern): set it, do not trust ?theme=.
        page.evaluate("([root, dark]) => document.querySelector(root).classList.toggle('ea-dark', dark)",
                      [ROOT, dark])
        bg = page.evaluate("(root) => getComputedStyle(document.querySelector(root)).getPropertyValue('--ea-bg')", ROOT)
        assert page.locator(REVIEW).evaluate("el => getComputedStyle(el).backgroundColor") == _hex_to_rgb(bg)
        shot(page, "role_management-review-" + ("dark" if dark else "light"))


def test_a_staged_new_role_is_listed_and_its_x_acts_like_the_row_x(roles_page, role, native_dialogs):
    page = roles_page
    page.locator(ROOT + " .ea-new-role-open").click()
    page.locator(ROOT + " .ea-new-role-name").fill("splktest_review_x")
    page.locator(ROOT + " .ea-new-role-stage").click()
    _open_review(page)
    line = _line(page, "splktest_review_x")
    assert line.get_attribute("data-kind") == "new"
    assert line.locator(".ea-review-change").inner_text() == "Create role"
    assert page.locator(REVIEW + " .ea-review-summary").inner_text() == "Create 1 new role(s)?"
    line.locator(".ea-review-discard").click()
    assert page.locator(REVIEW).count() == 0
    assert page.locator(ROOT + " th.ea-role-new").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert native_dialogs == []        # nothing else staged imports it, so no confirmation was needed


def test_saving_your_own_role_warns_in_the_review(roles_page, sandbox):
    page = roles_page
    sandbox.remember("role", "admin", ["srchIndexesAllowed", "srchIndexesDefault"])
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesDefault")
    page.wait_for_selector(READY)
    _box(page, "admin", "_audit", field="srchIndexesDefault").check()
    _open_review(page)
    note = page.locator(REVIEW + " .ea-review-note").first
    assert 'This changes role(s) you hold yourself ("admin")' in note.inner_text()
    assert note.get_attribute("role") == "alert"
    page.locator(REVIEW + " .ea-review-keep").click()
    page.locator(ROOT + " .ea-discard").click()


# ---------------------------------------------------------------- user management

@pytest.fixture
def user(sandbox):
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uui")
    return name


def test_user_save_lists_settings_and_actions_and_closes_the_access_panel(open_view, native_dialogs, shot, user):
    root = users_ui.ROOT
    page = open_view(users_ui.APP, users_ui.VIEW, ready=users_ui.READY)
    users_ui._open_tab(page, "Settings")
    users_ui._input(page, user, "realname").fill("Review Test")
    users_ui._input(page, user, "realname").press("Tab")
    users_ui._action(page, user, "force_password_change").check()
    page.locator('%s .ea-user-open[data-user="%s"]' % (root, user)).click()
    page.wait_for_selector(root + " .ea-panel")
    _open_review(page, root)
    assert page.locator(root + " .ea-panel").count() == 0           # one right-hand panel at a time
    assert page.locator(USERS_REVIEW).get_attribute("aria-modal") == "true"
    assert page.locator(USERS_REVIEW + " .ea-review-summary").inner_text() == "Apply 2 change(s) to 1 user(s)?"
    assert _line(page, user, root=root).count() == 2
    texts = page.locator(USERS_REVIEW + " .ea-review-where").all_inner_texts()
    assert texts == ["Settings / Full name", "Settings / Require a new password"]
    assert page.locator(USERS_REVIEW + " .ea-review-change").all_inner_texts() == ["(empty) → Review Test"]
    shot(page, "user_management-review")
    page.keyboard.press("Escape")
    assert page.locator(USERS_REVIEW).count() == 0
    assert _save_count(page, root) == "Save 2 change(s)"
    assert native_dialogs == []


def test_the_x_cannot_leave_a_user_with_no_role(sandbox, open_view, user):
    """The user holds only "user". Tick another role and untick "user": the x on the new role's line would
    leave no role, which the grid never allows and splunkd refuses, so it is disabled and says why. Once
    the untick is discarded, the other x works again."""
    other = sandbox.create_role(label="easyadmin_uui", srchIndexesAllowed="main")
    root = users_ui.ROOT
    page = open_view(users_ui.APP, users_ui.VIEW, ready=users_ui.READY)
    users_ui._box(page, user, other).check()
    users_ui._box(page, user, "user").uncheck()
    _open_review(page, root)
    locked = _line(page, user, other, root=root).locator(".ea-review-discard")
    assert locked.is_disabled()
    assert locked.get_attribute("title") == "A user must keep at least one role."
    assert _line(page, user, other, root=root).locator(".ea-review-line-note").inner_text() == (
        'Kept: "%s" would have no role left. Discard the change to "user" first.' % user)
    _line(page, user, "user", root=root).locator(".ea-review-discard").click()
    assert _line(page, user, "user", root=root).count() == 0
    assert not locked.is_disabled()
    assert _line(page, user, other, root=root).locator(".ea-review-line-note").count() == 0
    assert users_ui._box(page, user, "user").is_checked()
    page.keyboard.press("Escape")
    assert _save_count(page, root) == "Save 1 change(s)"


def test_the_review_says_how_many_users_a_role_save_reaches(roles_page, role, sandbox, shot):
    """Item 205: one note under the question, in text, and no line to discard for it."""
    page = roles_page
    holder, _ = sandbox.create_user(roles=[role], label="easyadmin_rev1")
    page.reload()
    page.wait_for_selector(READY)
    _show_internal(page)
    _box(page, role, "_internal").check()
    _open_review(page)
    note = page.locator(REVIEW + " .ea-review-note", has_text="Takes effect immediately")
    expect(note).to_have_text(
        'Takes effect immediately for the users holding these roles directly: "%s" (1 user).' % role)
    assert note.get_attribute("role") is None   # information, not an alert
    assert _line(page, role).count() == 1       # the note is not a staged line
    shot(page, "role_management-review-users")
    page.locator(REVIEW + " .ea-review-keep").click()
    page.locator(ROOT + " .ea-discard").click()
