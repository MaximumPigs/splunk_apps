"""UI tests for moving between the checkbox grids with the arrow keys (item 178), in a real browser.

A grid is one tab stop: Tab goes in on one box and the next Tab leaves; the arrow keys move between
the grid's boxes and header buttons, Home and End to the ends of a row, Ctrl+Home and Ctrl+End to the
first and last box, Space ticks. These tests press the real keys and read where focus lands, what
scrolls, and what the browser paints. Nothing is saved: every role and user is a throwaway made
through ``sandbox`` (``splktest_*``), and the only change the tests make is a staged tick that is
never applied.
"""

import json
import os

import pytest

from test_easyadmin_column_highlight_ui import BIG_GRID_LOAD_MS, _big_roles, _time_moves
from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _box, _cell, _classes, _draw_palette,
                                    _open_tab, _role_filter, _show_internal)
import test_easyadmin_users_ui as users_ui

GRID = ROOT + " table.ea-table:not(.ea-settings)"
USERS_GRID = users_ui.ROOT + " table.ea-table:not(.ea-settings)"

WHERE = """() => {
    const el = document.activeElement;
    const cell = el.closest('td, th');
    return {tag: el.tagName.toLowerCase(), cls: el.className, label: el.getAttribute('aria-label'),
            role: el.getAttribute('data-role'), item: el.getAttribute('data-item'),
            inGrid: !!el.closest('table.ea-table'), tabindex: el.getAttribute('tabindex'),
            cell: cell ? cell.cellIndex : null};
}"""


def _where(page):
    return page.evaluate(WHERE)


def _stops(page, grid):
    """The labels of every control in the grid that is in the Tab order."""
    return page.evaluate(
        """grid => Array.from(document.querySelectorAll(grid + ' input, ' + grid + ' button'))
              .filter(el => el.tabIndex >= 0).map(el => el.getAttribute('aria-label') || el.textContent)""",
        grid)


def _scroll(page, root):
    return page.evaluate(
        "root => { const w = document.querySelector(root + ' .ea-table-wrap');"
        " return [window.scrollY, w.scrollTop, w.scrollLeft]; }", root)


def _press(page, *keys):
    for key in keys:
        page.keyboard.press(key)


@pytest.fixture
def child(sandbox):
    """A role that gets `user` and so its capabilities through an import."""
    return sandbox.create_role(label="easyadmin_gk", srchIndexesAllowed="main", imported_roles="user")


@pytest.fixture
def caps(open_view, child):
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _open_tab(page, "Capabilities")
    return page


# ---------------------------------------------------------------- role management

def test_tab_goes_into_the_grid_on_one_box_and_the_next_tab_leaves_it(caps, child):
    page = caps
    assert len(_stops(page, GRID)) == 1, "the whole grid is one tab stop"
    page.locator(ROOT + " .ea-help summary").focus()
    page.keyboard.press("Tab")
    inside = _where(page)
    assert inside["inGrid"] and inside["tag"] == "input" and inside["tabindex"] == "0"
    page.keyboard.press("Tab")
    assert not _where(page)["inGrid"], "the second Tab must leave the grid"
    page.keyboard.press("Shift+Tab")
    assert _where(page) == inside, "Shift+Tab comes back to the same box"
    page.keyboard.press("Shift+Tab")
    assert not _where(page)["inGrid"]


def test_the_first_tab_stop_is_the_first_roles_first_box(caps, child):
    page = caps
    first = page.locator(GRID + " tbody tr").first.locator("td.ea-cell input").first
    assert first.get_attribute("tabindex") == "0"
    assert page.locator(GRID).get_attribute("role") == "grid"
    assert page.locator(GRID).get_attribute("aria-label") == "Capabilities for each role"


def test_arrows_move_between_boxes_and_space_ticks_like_a_click(caps, child):
    page = caps
    start = _box(page, child, "schedule_search", field="capabilities")
    start.focus()
    here = _where(page)
    page.keyboard.press("ArrowRight")
    right = _where(page)
    assert right["role"] == child and right["item"] != here["item"] and right["cell"] == here["cell"] + 1
    page.keyboard.press("ArrowDown")
    down = _where(page)
    assert down["item"] == right["item"] and down["role"] != child
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowLeft")
    assert _where(page)["label"] == here["label"]
    # Space does what a click does: stages the tick, outlines the cell, counts it.
    page.keyboard.press("ArrowRight")
    target = _box(page, child, right["item"], field="capabilities")
    was = target.is_checked()
    page.keyboard.press("Space")
    assert target.is_checked() != was
    assert "ea-changed" in _classes(_cell(target))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    page.keyboard.press("Space")
    assert target.is_checked() == was
    assert page.locator(ROOT + " .ea-save").is_disabled()


def _row_boxes(page, role):
    return page.locator('%s tbody tr[data-row="%s"] td.ea-cell input' % (GRID, role))


def test_arrows_reach_the_headers_buttons_and_boxes_in_order(caps, child):
    page = caps
    _row_boxes(page, child).first.focus()
    page.keyboard.press("ArrowLeft")
    # Delete... (item 189) is the last control of a local role's header, after Clone...: a refused one
    # is aria-disabled, not disabled, so the arrow keys still reach it.
    button = _where(page)
    assert button["tag"] == "button" and button["label"].startswith("Delete " + child)
    page.keyboard.press("ArrowLeft")
    button = _where(page)
    assert button["tag"] == "button" and button["label"] == "Clone " + child
    page.keyboard.press("ArrowLeft")
    assert "ea-select-row" in _where(page)["cls"]
    page.keyboard.press("ArrowLeft")      # the edge: nothing further left
    assert "ea-select-row" in _where(page)["cls"]
    _row_boxes(page, child).nth(3).focus()
    page.keyboard.press("Home")
    assert "ea-select-row" in _where(page)["cls"]
    page.keyboard.press("End")
    assert _row_boxes(page, child).last.evaluate("el => el === document.activeElement")
    # Up from the first role's row reaches the column's tick-all box.
    page.locator(GRID + " tbody tr").first.locator("td.ea-cell input").nth(2).focus()
    page.keyboard.press("ArrowUp")
    assert "ea-select-column" in _where(page)["cls"]


def test_ctrl_home_and_ctrl_end_go_to_the_first_and_last_box(caps, child):
    page = caps
    _box(page, child, "schedule_search", field="capabilities").focus()
    page.keyboard.press("Control+Home")
    first = _where(page)
    assert first["cell"] == 1 and first["tag"] == "input" and "ea-select" not in first["cls"]
    assert page.locator(GRID + " tbody tr").first.locator("td.ea-cell input").first.evaluate(
        "el => el === document.activeElement")
    page.keyboard.press("Control+End")
    last = _where(page)
    assert page.locator(GRID + " tbody tr").last.locator("td.ea-cell input").last.evaluate(
        "el => el === document.activeElement"), last


def test_an_edge_keeps_focus_and_the_page_does_not_scroll(caps, child):
    page = caps
    page.locator(GRID + " tbody tr").first.locator("th input.ea-select-row").focus()
    before = _scroll(page, ROOT)
    here = _where(page)
    for key in ("ArrowLeft", "ArrowUp"):
        page.keyboard.press(key)
        assert _where(page) == here and _scroll(page, ROOT) == before
    page.locator(GRID + " thead input.ea-select-column").first.focus()
    here = _where(page)
    page.keyboard.press("ArrowUp")
    assert _where(page) == here and _scroll(page, ROOT) == before


def test_a_cell_moved_to_is_never_left_under_the_sticky_headers(caps, child):
    page = caps
    page.set_viewport_size({"width": 700, "height": 600})
    wrap = page.locator(ROOT + " .ea-table-wrap")
    wrap.evaluate("w => { w.scrollTop = w.scrollHeight; w.scrollLeft = w.scrollWidth; }")
    page.locator(GRID + " tbody tr").last.locator("td.ea-cell input").last.focus()

    def uncovered():
        return page.evaluate(
            """() => { const el = document.activeElement; const r = el.getBoundingClientRect();
                       const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                       return hit === el; }""")

    assert uncovered()
    # Up until the cell would be behind the sticky header row, Left until behind the role column.
    for _ in range(12):
        page.keyboard.press("ArrowUp")
        assert uncovered(), _where(page)
    for _ in range(12):
        page.keyboard.press("ArrowLeft")
        assert uncovered(), _where(page)
    assert _where(page)["inGrid"]
    page.keyboard.press("Control+End")
    assert uncovered()
    page.keyboard.press("Control+Home")
    assert uncovered()


COVER = """(box, frac) => {
    // Scrolls the grid so the box sits behind the sticky header row and role column, `frac` of it
    // past their edges, and says whether the box is what is drawn at its centre.
    const w = box.closest('.ea-table-wrap');
    w.scrollIntoView({block: 'start'});   // the grid's box in the viewport, top first
    const at = box.getBoundingClientRect(), wr = w.getBoundingClientRect();
    const head = box.closest('table').tHead.getBoundingClientRect().height;
    const side = box.closest('tr').cells[0].getBoundingClientRect().width;
    w.scrollTop += (at.top - wr.top - w.clientTop) - head + at.height * frac;
    w.scrollLeft += (at.left - wr.left - w.clientLeft) - side + at.width * frac;
    const r = box.getBoundingClientRect();
    return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === box;
}"""


def test_tab_back_into_the_grid_brings_the_held_box_out_from_under_the_sticky_headers(caps, child):
    # The grid scrolled (wheel, scrollbar) after the box was left: Tab back in must not land on a
    # box hidden behind the role column. A browser only scrolls a focused box inside the scroll box.
    page = caps
    page.set_viewport_size({"width": 700, "height": 600})
    box = _row_boxes(page, child).nth(5)
    box.focus()
    page.locator(ROOT + " .ea-help summary").focus()
    assert box.evaluate(COVER, 0.5) is False, "the box must start under the sticky headers"
    page.keyboard.press("Tab")
    assert _where(page)["label"] == box.get_attribute("aria-label")
    assert page.evaluate(
        """() => { const el = document.activeElement; const r = el.getBoundingClientRect();
                   return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === el; }""")


def test_a_click_on_a_box_partly_under_the_sticky_column_still_ticks_it(caps, child):
    # Bringing a focused box into view is for the keyboard only: scrolling it on a click would move
    # it from under the pointer between mousedown and mouseup, and the click would be lost.
    page = caps
    page.set_viewport_size({"width": 700, "height": 600})
    box = _row_boxes(page, child).nth(5)
    box.evaluate(COVER, 0.7)
    r = box.bounding_box()
    was = box.is_checked()
    page.mouse.click(r["x"] + r["width"] * 0.85, r["y"] + r["height"] * 0.85)
    assert box.is_checked() != was
    page.keyboard.press("Space")     # put it back: nothing is staged when the test ends
    assert box.is_checked() == was


def test_the_focused_box_has_a_visible_ring_in_both_themes(caps, child, shot):
    page = caps
    box = _box(page, child, "schedule_search", field="capabilities")
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        page.locator(ROOT + " .ea-help summary").focus()
        page.keyboard.press("Tab")
        assert _where(page)["inGrid"]
        box.focus()
        page.keyboard.press("ArrowRight")
        ring = page.evaluate(
            """() => { const s = getComputedStyle(document.activeElement);
                       return {style: s.outlineStyle, width: s.outlineWidth, colour: s.outlineColor,
                               shadow: s.boxShadow}; }""")
        assert (ring["style"] != "none" and ring["width"] != "0px") or ring["shadow"] != "none", ring
        shot(page, "role_management-grid-keys-%s" % theme)


def test_a_redraw_keeps_the_place_and_falls_back_to_the_first_cell(caps, child):
    page = caps
    _box(page, child, "schedule_search", field="capabilities").focus()
    page.keyboard.press("ArrowRight")
    where = _where(page)
    _role_filter(page, child)
    assert _stops(page, GRID) == [where["label"]], "the same role and column keeps the tab stop"
    # Focus was in the filter, and typing there must not lose it to the grid.
    assert "ea-role-filter" in page.evaluate("() => document.activeElement.className")
    # Filtered so the remembered role is gone: the first cell.
    _role_filter(page, "")
    _role_filter(page, "power")
    first = page.locator(GRID + " tbody tr").first.locator("td.ea-cell input").first
    assert _stops(page, GRID) == [first.get_attribute("aria-label")]
    # Nothing matches: no grid, no error, and the grid comes back with a stop.
    _role_filter(page, "zzz_nothing")
    assert page.locator(GRID).count() == 0 and "No roles match" in page.locator(ROOT + " .ea-empty").inner_text()
    _role_filter(page, "")
    assert len(_stops(page, GRID)) == 1


def test_focus_that_was_in_the_grid_is_still_in_it_after_a_redraw_removes_its_element(caps, child):
    page = caps
    _box(page, child, "schedule_search", field="capabilities").focus()
    page.keyboard.press("ArrowRight")
    where = _where(page)
    # A click from script does not move focus, so the grid is redrawn (Reload draws it twice) under
    # a focus that is in it: the element held goes, and focus must not fall to the page body.
    page.evaluate("() => Array.from(document.querySelectorAll('#easyadmin-roles .ea-actions button'))"
                  ".find(b => b.textContent.trim() === 'Reload').click()")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    after = _where(page)
    assert after["inGrid"] and after["label"] == where["label"], after
    assert _stops(page, GRID) == [where["label"]]


def test_focus_that_was_elsewhere_is_not_taken_by_a_redraw(caps, child):
    page = caps
    _box(page, child, "schedule_search", field="capabilities").focus()
    page.locator(ROOT + " .ea-help summary").focus()
    page.evaluate("() => Array.from(document.querySelectorAll('#easyadmin-roles .ea-actions button'))"
                  ".find(b => b.textContent.trim() === 'Reload').click()")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    assert not _where(page)["inGrid"]


def test_focus_in_the_grid_stays_in_the_grid_when_it_is_redrawn(caps, child):
    page = caps
    _box(page, child, "schedule_search", field="capabilities").focus()
    page.keyboard.press("ArrowRight")
    where = _where(page)
    # Switch the attribute away and back: the grid is redrawn, the keyboard is where it was.
    _open_tab(page, "Indexes")
    _open_tab(page, "Capabilities")
    assert page.locator(GRID).get_attribute("aria-label") == "Capabilities for each role"
    assert _stops(page, GRID) == [where["label"]], "returning to a tab finds the place left there"
    page.locator(ROOT + " .ea-help summary").focus()
    page.keyboard.press("Tab")
    assert _where(page)["label"] == where["label"]


def test_a_settings_tab_keeps_its_own_tab_order(caps, child):
    page = caps
    _open_tab(page, "Restrictions")
    controls = page.evaluate(
        "() => Array.from(document.querySelectorAll('#easyadmin-roles table.ea-settings input, "
        "#easyadmin-roles table.ea-settings button')).map(e => e.getAttribute('tabindex'))")
    assert controls and all(t is None for t in controls)
    assert page.locator(ROOT + " table.ea-settings").get_attribute("role") is None


def test_the_help_names_the_keys(caps):
    page = caps
    page.locator(ROOT + " .ea-help summary").click()
    text = page.locator(ROOT + " .ea-help").inner_text()
    assert "arrow keys move between boxes" in text and "Tab moves on past the grid" in text


# ---------------------------------------------------------------- user management

@pytest.fixture
def user(sandbox, child):
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_gku")
    return name


@pytest.fixture
def users(open_view, user, child):
    return open_view(APP, users_ui.VIEW, ready=users_ui.READY)


def _user_boxes(page, user):
    return page.locator('%s tbody tr[data-row="%s"] td.ea-cell input' % (USERS_GRID, user))


def _tab_stops(page, grid):
    """Whether each control holding tabindex 0 in the grid is disabled (there must be one, enabled)."""
    return page.evaluate(
        """grid => Array.from(document.querySelectorAll(grid + ' input, ' + grid + ' button'))
              .filter(el => el.getAttribute('tabindex') === '0').map(el => el.disabled)""", grid)


def test_the_user_grid_is_one_tab_stop_and_the_users_name_is_in_the_arrow_keys(users, user, child):
    page = users
    assert len(_stops(page, USERS_GRID)) == 1
    assert page.locator(USERS_GRID).get_attribute("aria-label") == "Roles of each user"
    page.locator(users_ui.ROOT + " .ea-help summary").focus()
    page.keyboard.press("Tab")
    assert _where(page)["inGrid"]
    page.keyboard.press("Tab")
    assert not _where(page)["inGrid"], "the second Tab must leave the grid"
    # Left of the row's first box: the user's name (a button), then the row's tick-all box.
    _user_boxes(page, user).first.focus()
    page.keyboard.press("ArrowLeft")
    name = _where(page)
    assert name["tag"] == "button" and "ea-user-open" in name["cls"], name
    page.keyboard.press("ArrowLeft")
    assert "ea-select-row" in _where(page)["cls"]
    page.keyboard.press("ArrowLeft")
    assert "ea-select-row" in _where(page)["cls"], "the edge"


def test_arrows_reach_the_box_the_last_role_guard_locks(users, user, child):
    page = users
    boxes = _user_boxes(page, user)
    held = users_ui._box(page, user, "user")
    assert held.get_attribute("aria-disabled") == "true" and not held.evaluate("el => el.disabled"), (
        "premise: the user's only role cannot be unticked, and its box can take focus")
    labels = boxes.evaluate_all("els => els.map(el => el.getAttribute('aria-label'))")
    at = labels.index(held.get_attribute("aria-label"))
    assert 0 < at, "premise: a box to the left of the held role"
    boxes.nth(at - 1).focus()
    page.keyboard.press("ArrowRight")
    assert _where(page)["label"] == labels[at]
    page.keyboard.press("ArrowLeft")
    assert _where(page)["label"] == labels[at - 1]


def test_the_tab_stop_stays_on_a_box_the_guard_locks(users, user, child):
    page = users
    second = users_ui._box(page, user, child)
    first = users_ui._box(page, user, "user")
    second.check()                      # the second role: now `user` can be unticked
    assert second.evaluate("el => document.activeElement === el")
    assert _tab_stops(page, USERS_GRID) == [False]
    # Untick `user` without moving focus: `second` is now the only role, so its box is locked,
    # and it stays the tab stop and focused.
    first.evaluate("el => el.click()")
    assert second.get_attribute("aria-disabled") == "true" and second.get_attribute("tabindex") == "0"
    assert second.evaluate("el => document.activeElement === el")
    assert _tab_stops(page, USERS_GRID) == [False], "the grid keeps one tab stop"
    # Tab from before the grid lands on it, and the grid is still one stop.
    page.locator(users_ui.ROOT + " .ea-help summary").focus()
    page.keyboard.press("Tab")
    assert _where(page)["label"] == second.get_attribute("aria-label")


def test_space_on_a_users_name_opens_the_panel_and_escape_returns_to_it(users, user, child):
    page = users
    _user_boxes(page, user).first.focus()
    page.keyboard.press("ArrowLeft")
    name = _where(page)
    assert name["tag"] == "button" and "ea-user-open" in name["cls"]
    page.keyboard.press("Space")
    page.wait_for_selector(users_ui.ROOT + " #ea-panel-title")
    page.keyboard.press("Escape")
    back = _where(page)
    assert back["tag"] == "button" and back["label"] == name["label"] and back["tabindex"] == "0"


# ---------------------------------------------------------------- a large grid

FOCUS_FIRST = "root => document.querySelector(root + ' table.ea-table tbody tr td.ea-cell input').focus()"

TIME_KEYS = """([root, first, count, key]) => {
  const times = [];
  for (let i = first; i < first + count; i += 1) {
    const before = document.activeElement;
    const start = performance.now();
    before.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
    getComputedStyle(document.querySelector(root + ' table.ea-table tbody tr:nth-child(1) td:nth-child(3)'))
        .backgroundColor;      // forces the style recalculation the move (and its highlight) causes
    if (document.activeElement === before) { throw new Error('the key did not move focus: ' + key); }
    times.push(performance.now() - start);
  }
  return times;
}"""

GRID_SIZE = """(root) => {
  return {rows: document.querySelectorAll(root + ' table.ea-table tbody tr').length,
          cols: document.querySelectorAll(root + ' table.ea-table colgroup col').length,
          stops: Array.from(document.querySelectorAll(root + ' table.ea-table input')).filter(
              e => e.getAttribute('tabindex') === '0').length};
}"""


def test_a_key_move_across_a_large_role_grid_stays_under_two_frames(open_view, page, artifacts):
    """500 roles x 200 indexes (100,000 boxes): one arrow key, highlight included, with about a
    fifth of the cells shaded, as inherited access draws them.

    Right and Down are judged apart: Right also moves the column highlight and costs several times as
    much, so a median of the two together can pass while Right alone is slow.
    """
    def handle(route):
        if route.request.method != "GET":
            route.continue_()
            return
        response = route.fetch()
        route.fulfill(response=response, body=json.dumps(_big_roles(response.json())),
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/roles?**", handle)
    open_view(APP, VIEW)
    page.wait_for_selector(ROOT + " th.ea-role >> text=perf_role_499", timeout=BIG_GRID_LOAD_MS)
    assert page.locator(GRID + " tbody td.ea-effective").count() == 495 * 40, \
        "premise: about a fifth of the 100,000 cells are shaded"
    page.evaluate(FOCUS_FIRST, ROOT)
    timed = {key: _time_moves(page, TIME_KEYS, ROOT, extra=[key]) for key in ("ArrowRight", "ArrowDown")}
    seen = page.evaluate(GRID_SIZE, ROOT)
    medians = {key: median for key, (median, _batches, _clock) in timed.items()}
    with open(os.path.join(artifacts, "grid-keys-perf.json"), "w") as handle_:
        json.dump({"rows": seen["rows"], "columns": seen["cols"] - 1, "cpu_median_ms": medians,
                   "cpu_batches_ms": {key: batches for key, (_median, batches, _clock) in timed.items()},
                   "clock_times_ms": {key: clock for key, (_median, _batches, clock) in timed.items()}},
                  handle_, indent=2)
    assert seen["cols"] - 1 == 200 and seen["rows"] >= 500 and seen["stops"] == 1
    for key, median in medians.items():
        assert median < 33, "%s took %.1f ms of CPU (median), more than two frames" % (key, median)
