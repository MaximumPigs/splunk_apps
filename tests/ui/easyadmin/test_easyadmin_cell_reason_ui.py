"""UI tests for the line above a checkbox grid that says why a cell is shaded or locked (item 373).

The reason is otherwise a ``title``, which only a mouse shows. These press the real keys and click
the real mouse on Role management and User management: what a browser does with a disabled box, a
cancelled click and a grid that must not move is not something the page tests can tell.

Nothing is saved. Every role and user is a throwaway made through ``sandbox`` (``splktest_*``); the
read-only page, the large grid and the long names are the real answer altered in the browser.
"""

import json

import pytest
from playwright.sync_api import expect

from test_easyadmin_column_highlight_ui import _big_roles
from test_easyadmin_edit_ui import APP, READY, ROOT, VIEW, _box, _cell, _draw_palette, _open_tab
import test_easyadmin_users_ui as users_ui
from easyadmin_ui_scan import assert_accessible

LAST_ROLE = "A user must keep at least one role."
FROM_USER = "Inherited from imported role user"
USERS = users_ui.ROOT


def _line(page, root=ROOT):
    return page.locator(root + " .ea-cell-reason")


def _grid_top(page, root=ROOT):
    """Where the grid starts in the document: it must not move when the line fills or empties."""
    return page.locator(root + " .ea-table-wrap").evaluate(
        "node => node.getBoundingClientRect().top + window.scrollY")


def _says(page, box, why, root=ROOT):
    """The line reads `<row> / <column>: <why>`, the cell named as the box is."""
    expect(_line(page, root).locator(".ea-cell-reason-name")).to_have_text(box.get_attribute("aria-label") + ":")
    expect(_line(page, root).locator(".ea-cell-reason-why")).to_have_text(why)


def _empty(page, root=ROOT):
    expect(_line(page, root)).to_have_text("")


def _focused(box):
    return box.evaluate("node => document.activeElement === node")


def _state(box):
    return box.evaluate("node => [node.checked, node.disabled, node.getAttribute('aria-disabled')]")


def _mouse_click(page, locator):
    """A real click at the middle of an element: Playwright's own waits for an aria-disabled box to be
    enabled, and a person's mouse does not."""
    locator.scroll_into_view_if_needed()
    spot = locator.bounding_box()
    page.mouse.click(spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2)


def _stub(page, endpoint, alter):
    """Serve the page's real answer as ``alter`` leaves it. Reads only."""
    def handle(route):
        if route.request.method != "GET":
            route.abort()
            return
        response = route.fetch()
        route.fulfill(response=response, body=json.dumps(alter(response.json())),
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/%s?**" % endpoint, handle)


def _read_only(model):
    return dict(model, can_edit=False)


WILD = "Matched by wildcard perf_idx_* on this role"


def _shaded_roles(model, n_roles, n_cols):
    """``_big_roles`` with every box shaded. The page works the shading out from what each role lists,
    so each made-up role lists a wildcard that matches the made-up indexes."""
    grown = _big_roles(model, n_roles=n_roles, n_cols=n_cols)
    indexes = next(tab for tab in grown["tabs"] if tab["id"] == "indexes")
    for per_field in indexes["cells"].values():
        per_field["srchIndexesAllowed"]["explicit"] = ["perf_idx_*"]
    return grown


@pytest.fixture
def child(sandbox):
    """A role that gets `user`, and so its capabilities, through an import."""
    return sandbox.create_role(label="easyadmin_why", srchIndexesAllowed="main", imported_roles="user")


@pytest.fixture
def holder(sandbox, child):
    """A user whose only role is ``child``: that box is locked and the `user` box is shaded."""
    name, _password = sandbox.create_user(roles=[child], label="easyadmin_whyu")
    return name


@pytest.fixture
def caps(open_view, child):
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Capabilities")
    return page


@pytest.fixture
def users(open_view, holder):
    return open_view(APP, users_ui.VIEW, ready=users_ui.READY)


def _search(page, child):
    """A box the child role does not list and gets from `user`."""
    return _box(page, child, "search", field="capabilities")


def _stage_deletion(page, role):
    page.locator('%s th.ea-role:has(.ea-role-name:text-is("%s")) .ea-delete' % (ROOT, role)).click()
    page.locator(ROOT + " .ea-delete-stage").click()
    page.locator('%s th.ea-role-deleting:has(.ea-role-name:text-is("%s"))' % (ROOT, role)).wait_for()


# ---------------------------------------------------------------- role management

def test_the_keyboard_shows_a_shaded_cells_reason_and_the_grid_does_not_move(caps, child):
    page = caps
    box = _search(page, child)
    assert not box.is_checked(), "premise: inherited, not listed"
    why = FROM_USER
    assert _cell(box).get_attribute("title") == why
    _empty(page)
    top = _grid_top(page)
    box.focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowLeft")
    assert _focused(box)
    _says(page, box, why)
    assert _grid_top(page) == top
    page.keyboard.press("Space")           # listed now: nothing to explain
    _empty(page)
    page.keyboard.press("Space")
    _says(page, box, why)
    # Out of the grid.
    page.locator(ROOT + " .ea-role-filter").focus()
    _empty(page)
    assert _grid_top(page) == top
    # The mouse, on the cell beside the box: the reason, and no tick.
    _cell(box).click(position={"x": 3, "y": 3})
    _says(page, box, why)
    assert not box.is_checked()


def test_a_redraw_with_focus_in_the_grid_leaves_the_line_in_step(caps, child):
    page = caps
    box = _search(page, child)
    box.focus()
    _says(page, box, FROM_USER)
    # The filter redraws after a pause; by then the person can be back in the grid. The focused box
    # is taken off the page and the page puts focus on its replacement.
    filtered = """([root, text]) => {
        const field = document.querySelector(root + ' .ea-role-filter');
        field.value = text;
        field.dispatchEvent(new Event('input', {bubbles: true}));
    }"""
    page.evaluate(filtered, [ROOT, child])
    page.wait_for_selector('%s .ea-table-wrap[data-role-filter="%s"]' % (ROOT, child))
    assert _focused(box), "premise: focus came back to the same cell"
    _says(page, box, FROM_USER)
    page.evaluate(filtered, [ROOT, "zzz_no_such_role"])
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-role-filter="zzz_no_such_role"]')
    _empty(page)


def test_a_box_locked_by_a_staged_deletion_is_reached_and_cannot_be_changed(open_view, child, shot):
    page = open_view(APP, VIEW, ready=READY)
    _stage_deletion(page, child)
    _open_tab(page, "Capabilities")
    box = _search(page, child)
    right = _box(page, child, "schedule_search", field="capabilities")
    before = _state(box)
    assert before[1:] == [False, "true"], "locked, not disabled"
    why = "%s is staged for deletion." % child
    save = page.locator(ROOT + " .ea-save")
    assert save.inner_text().strip() == "Save 1 change(s)"
    _mouse_click(page, box)
    assert _state(box) == before
    _says(page, box, why)
    assert _focused(box)
    page.keyboard.press("Space")
    assert _state(box) == before and save.inner_text().strip() == "Save 1 change(s)"
    # The arrow keys pass along the locked row, each box saying why.
    right.focus()
    _says(page, right, why)
    box.focus()
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        assert float(box.evaluate("node => getComputedStyle(node).opacity")) == 1.0, "its ring is not faded"
        assert float(right.evaluate("node => getComputedStyle(node).opacity")) < 1.0, "a locked box is dimmed"
        shot(page, "role_management-cell-reason-locked-%s" % theme)
        assert_accessible(page, APP, VIEW, "cell-reason-locked-%s" % theme)


def test_a_shaded_cells_reason_reads_in_both_themes(caps, child, shot):
    page = caps
    box = _search(page, child)
    box.focus()
    _says(page, box, FROM_USER)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        shot(page, "role_management-cell-reason-%s" % theme)
        assert_accessible(page, APP, VIEW, "cell-reason-%s" % theme)


def test_a_tap_on_a_disabled_box_of_a_read_only_page_shows_the_reason(open_view, page, child):
    _stub(page, "roles", _read_only)
    open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Capabilities")
    box = _search(page, child)
    assert box.evaluate("node => node.disabled"), "premise: nobody can change this page"
    _mouse_click(page, box)
    _says(page, box, FROM_USER)
    page.locator(ROOT + " .ea-legend").click(position={"x": 3, "y": 3})
    _empty(page)


def test_the_line_stays_on_screen_at_the_last_row_of_a_tall_grid(open_view, page, shot):
    _stub(page, "roles", lambda model: _shaded_roles(model, n_roles=80, n_cols=20))
    open_view(APP, VIEW, ready=READY)
    page.wait_for_selector(ROOT + " th.ea-role >> text=perf_role_079")
    wrap = page.locator(ROOT + " .ea-table-wrap")
    assert wrap.evaluate("node => node.scrollHeight > node.clientHeight"), "premise: the grid scrolls"
    page.locator(ROOT + " td.ea-cell input").first.focus()
    page.keyboard.press("Control+End")
    box = _box(page, "perf_role_079", "perf_idx_019")
    assert _focused(box)
    _says(page, box, WILD)
    assert _line(page).evaluate(
        "node => { const r = node.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }")
    shot(page, "role_management-cell-reason-last-row", full_page=False)


def test_a_very_long_name_is_cut_and_the_line_keeps_its_height(open_view, page, shot):
    long_name = "perf_role_" + "very_long_" * 12

    def alter(model):
        grown = _shaded_roles(model, n_roles=3, n_cols=6)
        return json.loads(json.dumps(grown).replace("perf_role_", long_name))

    _stub(page, "roles", alter)
    open_view(APP, VIEW, ready=READY)
    box = _box(page, long_name + "000", "perf_idx_000")
    line = _line(page)
    height = line.evaluate("node => node.offsetHeight")
    top = _grid_top(page)
    box.focus()
    _says(page, box, WILD)
    assert line.evaluate("node => node.offsetHeight") == height and _grid_top(page) == top
    name = line.locator(".ea-cell-reason-name")
    assert name.evaluate("node => node.scrollWidth > node.clientWidth"), "premise: too long for the line"
    why = line.locator(".ea-cell-reason-why")
    assert why.evaluate("node => node.scrollWidth <= node.clientWidth"), "the reason is read whole"
    # A narrow window: the two on a row each, still a fixed height.
    page.set_viewport_size({"width": 640, "height": 800})
    page.locator(ROOT + " .ea-role-filter").focus()
    _empty(page)
    narrow_height, narrow_top = line.evaluate("node => node.offsetHeight"), _grid_top(page)
    box.focus()
    _says(page, box, WILD)
    assert line.evaluate("node => node.offsetHeight") == narrow_height > height
    assert _grid_top(page) == narrow_top
    assert why.evaluate("node => node.scrollWidth <= node.clientWidth")
    shot(page, "role_management-cell-reason-narrow", full_page=False)


def test_a_routed_and_counted_reason_is_on_hover_in_the_line_and_read_out(open_view, page, sandbox, shot):
    """The longest form of the reason (item 426): the role that lists the item, the import it comes
    through and how many more list it, in both themes and in a narrow window."""
    grand = sandbox.create_role(label="easyadmin_why_ga", srchIndexesAllowed="main", capabilities="edit_tcp")
    first = sandbox.create_role(label="easyadmin_why_pa", srchIndexesAllowed="main", imported_roles=grand)
    second = sandbox.create_role(label="easyadmin_why_pb", srchIndexesAllowed="main", capabilities="edit_udp")
    third = sandbox.create_role(label="easyadmin_why_pc", srchIndexesAllowed="main", capabilities="edit_tcp")
    fourth = sandbox.create_role(label="easyadmin_why_pd", srchIndexesAllowed="main", capabilities="edit_tcp")
    kid = sandbox.create_role(label="easyadmin_why_k", srchIndexesAllowed="main",
                              imported_roles=[first, second, third])
    top = sandbox.create_role(label="easyadmin_why_t", srchIndexesAllowed="main", imported_roles=kid)
    others = sandbox.create_role(label="easyadmin_why_o", srchIndexesAllowed="main",
                                 imported_roles=[third, fourth, first])
    open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Capabilities")
    cases = (
        (top, "edit_udp", "Inherited from imported role %s (through %s)" % (second, kid)),
        (others, "edit_tcp", "Inherited from imported role %s and 2 others" % third),
        (top, "edit_tcp", "Inherited from imported role %s (through %s) and 1 other" % (third, kid)),
    )
    for role, item, why in cases:
        box = _box(page, role, item, field="capabilities")
        assert _cell(box).get_attribute("title") == why
        expect(box).to_have_accessible_description(why)
        box.focus()
        _says(page, box, why)
    box = _box(page, others, "edit_tcp", field="capabilities")
    box.focus()
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        shot(page, "role_management-cell-reason-routed-%s" % theme)
        assert_accessible(page, APP, VIEW, "cell-reason-routed-%s" % theme)
    # A narrow window gives the reason a row of its own; whatever is cut there, the hover text and
    # the description still say it whole.
    page.set_viewport_size({"width": 640, "height": 800})
    box = _box(page, top, "edit_tcp", field="capabilities")
    box.focus()
    why = "Inherited from imported role %s (through %s) and 1 other" % (third, kid)
    _says(page, box, why)
    assert _cell(box).get_attribute("title") == why
    shot(page, "role_management-cell-reason-routed-narrow", full_page=False)


def test_an_inheritance_tab_reason_names_the_importing_role_its_route_and_the_others(open_view, page, sandbox,
                                                                                     shot):
    """A shaded role box (item 468) names the role whose own imports hold it, in both themes."""
    # splunkd keeps imports in name order, and the label is the start of a sandbox role's name.
    power = sandbox.create_role(label="easyadmin_why_ia", imported_roles="user")
    analyst = sandbox.create_role(label="easyadmin_why_ib", imported_roles=power)
    other = sandbox.create_role(label="easyadmin_why_id", imported_roles="user")
    side = sandbox.create_role(label="easyadmin_why_ic", imported_roles=other)
    lead = sandbox.create_role(label="easyadmin_why_il", imported_roles=[side, analyst])
    open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Inheritance")
    routed = "Inherited from imported role %s (through %s) and 1 other" % (power, analyst)
    for item, why in ((power, "Inherited from imported role %s" % analyst), ("user", routed)):
        box = _box(page, lead, item, field="imported_roles")
        assert _cell(box).get_attribute("title") == why
        expect(box).to_have_accessible_description(why)
        box.focus()
        _says(page, box, why)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        shot(page, "role_management-cell-reason-importer-%s" % theme)
        assert_accessible(page, APP, VIEW, "cell-reason-importer-%s" % theme)


# ---------------------------------------------------------------- user management

def test_the_keyboard_reaches_a_users_last_role_and_cannot_untick_it(users, holder, child, shot):
    page = users
    held = users_ui._box(page, holder, child)
    inherited = users_ui._box(page, holder, "user")
    save = page.locator(USERS + " .ea-save")
    assert _state(held) == [True, False, "true"], "locked, not disabled"
    top = _grid_top(page, USERS)
    inherited.focus()
    _says(page, inherited, "Inherited from role %s" % child, USERS)
    assert _grid_top(page, USERS) == top
    held.focus()
    _says(page, held, LAST_ROLE, USERS)
    page.keyboard.press("Space")
    _mouse_click(page, held)
    assert _state(held) == [True, False, "true"] and save.is_disabled()
    _says(page, held, LAST_ROLE, USERS)
    for theme in ("light", "dark"):
        page.evaluate("([root, dark]) => document.querySelector(root).classList.toggle('ea-dark', dark)",
                      [USERS, theme == "dark"])
        page.mouse.move(0, 0)
        shot(page, "user_management-cell-reason-%s" % theme)
        assert_accessible(page, APP, users_ui.VIEW, "cell-reason-%s" % theme)
    # A second role frees the first, and Space on it then unticks it.
    inherited.focus()
    page.keyboard.press("Space")
    assert _state(held) == [True, False, None]
    held.focus()
    _empty(page, USERS)
    page.keyboard.press("Space")
    assert not held.is_checked()


def test_a_tap_on_a_disabled_box_of_a_read_only_users_page_shows_the_reason(open_view, page, holder, child):
    _stub(page, "users", _read_only)
    open_view(APP, users_ui.VIEW, ready=users_ui.READY)
    box = users_ui._box(page, holder, "user")
    assert box.evaluate("node => node.disabled"), "premise: nobody can change this page"
    _mouse_click(page, box)
    _says(page, box, "Inherited from role %s" % child, USERS)
    page.locator(USERS + " .ea-legend").click(position={"x": 3, "y": 3})
    _empty(page, USERS)
