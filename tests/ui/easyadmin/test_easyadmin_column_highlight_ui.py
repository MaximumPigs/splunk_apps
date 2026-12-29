"""UI tests for the column highlight on Role and User management (item 177), in a real browser.

Pointing at a box, or moving to it with the keyboard, lights its whole column as the row already
is: a ``<col>`` for plain cells, the header and its slanted strip, and the shaded or amber cells
(which keep their own hover shade). These tests read the computed colours the browser paints, in
both themes, and time a large grid. Nothing is saved: every role and user is a throwaway made
through ``sandbox`` (``splktest_*``), and the only change the tests make is a staged tick that is
never applied.
"""

import json
import os

import pytest

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _add_column, _box, _cell, _classes,
                                    _column_header, _draw_palette, _open_tab, _show_internal)
import test_easyadmin_users_ui as users_ui

CLEAR = "rgba(0, 0, 0, 0)"
GRID = "table.ea-table:not(.ea-settings)"


def _paint(page, root, name):
    """What a palette colour (``--ea-hover``...) is as the browser computes it, in the page's theme."""
    return page.evaluate(
        """([root, name]) => {
            const probe = document.createElement('div');
            probe.style.background = 'var(' + name + ')';
            document.querySelector(root).appendChild(probe);
            const colour = getComputedStyle(probe).backgroundColor;
            probe.remove();
            return colour;
        }""", [root, name])


def _bg(locator):
    return locator.evaluate("el => getComputedStyle(el).backgroundColor")


def _assert_tint_shows(page, root, hover, names=("--ea-bg", "--ea-head", "--ea-effective")):
    """Item 201: the painted hover tint is not the page's, the header's or a shaded (or amber) cell's
    own colour. How far it is from them (the faint #f7f9fa it replaced) is pinned by the asset test
    test_the_light_hover_tint_shows_on_a_plain_cell. A name the page does not define paints as
    transparent and would make the comparison vacuous, so that is refused."""
    for name in names:
        colour = _paint(page, root, name)
        assert colour != CLEAR, "premise: the page defines %s" % name
        assert hover != colour, "the hover tint equals %s" % name


def _before_bg(locator):
    return locator.evaluate("el => getComputedStyle(el, '::before').backgroundColor")


def _underlined(locator):
    return locator.evaluate("el => getComputedStyle(el).textDecorationLine") == "underline"


def _lit(page, root):
    """The index of the column carrying the highlight (its <col>), or None when none does."""
    found = page.evaluate(
        """root => Array.from(document.querySelectorAll(root + ' col.ea-col-hover')).map(
            c => Array.from(c.parentNode.children).indexOf(c))""", root)
    assert len(found) <= 1, found
    return found[0] if found else None


def _column_index(page, root, header):
    return header.evaluate("th => th.cellIndex")


def _col(page, root, index):
    return page.locator("%s %s colgroup col" % (root, GRID)).nth(index)


# ---------------------------------------------------------------- role management

@pytest.fixture
def child(sandbox):
    """A role that gets `user` and so its capabilities through an import: shaded cells."""
    return sandbox.create_role(label="easyadmin_ch", srchIndexesAllowed="main", imported_roles="user")


@pytest.fixture
def role_page(open_view, child):
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _open_tab(page, "Capabilities")
    return page


def test_pointing_at_a_box_tints_its_column_in_both_themes(role_page, child, shot):
    page = role_page
    name = "change_own_password"
    box = _box(page, child, name, field="capabilities")
    shaded = _cell(box)
    assert "ea-effective" in _classes(shaded), "premise: the child holds this through an import"
    header = _column_header(page, name)
    index = _column_index(page, ROOT, header)
    # A cell of the same column that is neither shaded nor added: its colour is the <col>'s.
    plain = page.locator("%s %s tbody td:nth-child(%d):not(.ea-effective)" % (ROOT, GRID, index + 1)).first
    assert plain.count() == 1, "premise: another role's cell in this column is plain"
    assert _lit(page, ROOT) is None
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        box.hover()
        assert _lit(page, ROOT) == index
        hover = _paint(page, ROOT, "--ea-hover")
        assert _bg(_col(page, ROOT, index)) == hover
        _assert_tint_shows(page, ROOT, hover, ("--ea-bg", "--ea-head", "--ea-effective", "--ea-added-bg"))
        assert _bg(plain) == CLEAR, "a plain cell must be transparent so its column shows"
        assert _bg(shaded) == _paint(page, ROOT, "--ea-effective-hover")
        assert _bg(header) == hover and _before_bg(header) == hover
        assert _underlined(header.locator(".ea-column-name"))
        shot(page, "role_management-column-highlight-%s" % theme)
        # A row header is not in a column: the highlight goes.
        page.locator(ROOT + " th.ea-role").first.hover()
        assert _lit(page, ROOT) is None
        assert _bg(header) != hover
        assert not _underlined(header.locator(".ea-column-name"))
        assert "ea-col-hover" not in _classes(shaded)


def test_an_added_column_under_the_pointer_keeps_its_amber(open_view, child, shot):
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _add_column(page, "splktest_ch_added")
    box = _box(page, child, "splktest_ch_added")
    cell = _cell(box)
    header = _column_header(page, "splktest_ch_added")
    assert "ea-added" in _classes(cell)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        page.mouse.move(0, 0)
        box.hover()
        amber = _paint(page, ROOT, "--ea-added-hover")
        assert _bg(cell) == amber and _bg(header) == amber and _before_bg(header) == amber
        shot(page, "role_management-column-highlight-added-%s" % theme)


def test_a_staged_tick_keeps_its_outline_under_the_column_highlight(role_page, child):
    page = role_page
    box = _box(page, child, "schedule_search", field="capabilities")
    box.check()
    cell = _cell(box)
    assert "ea-changed" in _classes(cell)
    outline = cell.evaluate("el => getComputedStyle(el).boxShadow")
    page.mouse.move(0, 0)
    box.hover()
    assert cell.evaluate("el => getComputedStyle(el).boxShadow") == outline != "none"
    box.uncheck()


def test_keyboard_focus_tints_the_column(role_page, child):
    page = role_page
    page.mouse.move(0, 0)                      # the pointer is outside the table
    first = _box(page, child, "admin_all_objects", field="capabilities")
    first.focus()
    first_index = _lit(page, ROOT)
    assert first_index is not None
    assert first_index == _column_index(page, ROOT, _column_header(page, "admin_all_objects"))
    # The next box in the row, the next column. Tab would leave the grid now (item 178).
    page.keyboard.press("ArrowRight")
    assert _lit(page, ROOT) == first_index + 1
    # The pointer's column wins while it is over the grid; focus comes back when it leaves.
    _box(page, child, "admin_all_objects", field="capabilities").hover()
    assert _lit(page, ROOT) == first_index
    page.locator(ROOT + " .ea-role-filter").focus()
    assert _lit(page, ROOT) == first_index     # focus left the grid, the pointer still holds a column
    page.mouse.move(0, 0)
    assert _lit(page, ROOT) is None


def test_a_settings_tab_and_a_redraw_never_keep_a_highlight(role_page, child):
    page = role_page
    _box(page, child, "admin_all_objects", field="capabilities").hover()
    assert _lit(page, ROOT) is not None
    page.locator(ROOT + " .ea-role-filter").fill("zzz_no_such_role")
    page.wait_for_function("() => document.querySelector('%s .ea-table-wrap')"
                           ".getAttribute('data-role-filter') === 'zzz_no_such_role'" % ROOT)
    assert page.locator(ROOT + " col.ea-col-hover, " + ROOT + " .ea-col-hover").count() == 0
    page.locator(ROOT + " .ea-role-filter").fill("")
    _open_tab(page, "Restrictions")
    # Not the first cell of the row: that is the tick box beside the role.
    cell = page.locator(ROOT + " table.ea-settings tbody td.ea-setting-cell").first
    cell.hover()
    cell.locator("input").focus()
    assert page.locator(ROOT + " .ea-col-hover").count() == 0


# How long the large grid may take to appear. The tests that load it time what happens on it, not
# the load, which on a shaded grid in the dark theme has taken over the usual 30 s.
BIG_GRID_LOAD_MS = 120000


def _big_roles(model, n_roles=500, n_cols=200, n_bases=5):
    """The real answer with the Indexes tab grown to n_roles x n_cols; about a fifth of the cells
    shaded.

    The page works the shading out from each role's own list and imports, not from "effective": the
    first n_bases roles list every n_bases-th index each and every other role imports one of them.
    It reads the imports from the Inheritance tab's cells, so they go there, not only in "roles".
    """
    model = json.loads(json.dumps(model))
    tabs = {tab["id"]: tab for tab in model["tabs"]}
    template = tabs["indexes"]["columns"][0]
    columns = [dict(template, name="perf_idx_%03d" % i, kind="known", internal=False, disabled=False)
               for i in range(n_cols)]
    names = ["perf_role_%03d" % i for i in range(n_roles)]
    cells, imports = {}, {}
    for r, name in enumerate(names):
        listed = [c["name"] for c in columns[r % n_bases::n_bases]]
        base = r < n_bases
        imports[name] = [] if base else [names[r % n_bases]]
        # A dict for each field: a caller changes one field's list and not the other's.
        cells[name] = {field: {"explicit": listed if base else [],
                               "effective": {} if base else dict.fromkeys(listed, "Inherited from an imported role")}
                       for field in ("srchIndexesAllowed", "srchIndexesDefault")}
    tabs["indexes"]["columns"], tabs["indexes"]["cells"] = columns, cells
    tabs["inheritance"]["cells"] = {
        name: {"imported_roles": {"explicit": imports[name], "effective": {}}} for name in names}
    model["roles"] = [{"name": name, "imported_roles": imports[name]} for name in names]
    # The other tabs list only the real roles; the page draws just the Indexes tab.
    return model


def _time_moves(page, moves, root, count=40, batch=10, extra=()):
    """Runs ``moves`` in batches and times them by the page's own CPU time, not by the clock.

    The clock also counts the time the browser waits for a CPU: on a busy host an arrow key took about
    twice as long as alone (41.7 ms against 20.4), and a limit on that measures the host. The time
    counted is the script's and that of the style and layout work it causes. Not ``TaskDuration``: on
    these grids it read some 0.8 s in each second of doing nothing. Returns the median batch's CPU time
    per move, each batch's, and each move's time by the clock (for the report).
    """
    cdp = page.context.new_cdp_session(page)
    cdp.send("Performance.enable", {"timeDomain": "threadTicks"})

    def cpu_seconds():
        values = {m["name"]: m["value"] for m in cdp.send("Performance.getMetrics")["metrics"]}
        return values["ScriptDuration"] + values["RecalcStyleDuration"] + values["LayoutDuration"]

    per_move, clock = [], []
    for first in range(0, count, batch):
        before = cpu_seconds()
        clock += page.evaluate(moves, [root, first, batch, *extra])
        per_move.append((cpu_seconds() - before) * 1000 / batch)
    cdp.detach()
    return sorted(per_move)[len(per_move) // 2], per_move, clock


TIME_MOVES = """([root, first, count]) => {
  const boxes = Array.from(document.querySelectorAll(root + ' table.ea-table:not(.ea-settings) tbody tr:nth-child(250) td.ea-cell input'));
  const probe = document.querySelector(root + ' table.ea-table:not(.ea-settings) tbody tr:nth-child(1) td:nth-child(3)');
  const times = [];
  for (let i = first; i < first + count; i += 1) {
    const box = boxes[i * 3];
    const start = performance.now();
    box.dispatchEvent(new MouseEvent('mouseover', {bubbles: true}));
    getComputedStyle(probe).backgroundColor;      // forces the style recalculation the move causes
    times.push(performance.now() - start);
  }
  return times;
}"""

MOVED_TO = """(root) => {
  const boxes = Array.from(document.querySelectorAll(root + ' table.ea-table:not(.ea-settings) tbody tr:nth-child(250) td.ea-cell input'));
  const last = boxes[39 * 3].closest('td').cellIndex;
  const lit = Array.from(document.querySelectorAll(root + ' col.ea-col-hover')).map(
      c => Array.from(c.parentNode.children).indexOf(c));
  return {last, lit, rows: document.querySelectorAll(root + ' table.ea-table tbody tr').length,
          cols: document.querySelectorAll(root + ' table.ea-table colgroup col').length};
}"""


def test_moving_the_highlight_across_a_large_role_grid_stays_under_a_frame(open_view, page, artifacts):
    """500 roles x 200 indexes (100,000 boxes): one move of the highlight must fit in a frame."""
    def handle(route):
        if route.request.method != "GET":
            route.continue_()
            return
        response = route.fetch()
        route.fulfill(response=response, body=json.dumps(_big_roles(response.json())),
                      headers={**response.headers, "content-type": "application/json"})
    page.route("**/services/easyadmin/roles?**", handle)
    open_view(APP, VIEW)      # no internal index among the stubbed columns: no hide box
    page.wait_for_selector(ROOT + " th.ea-role >> text=perf_role_499", timeout=BIG_GRID_LOAD_MS)
    # 495 importing roles x the 40 indexes of the base role each imports: the time below is only
    # that of the page an administrator with inherited access sees if the grid really is shaded.
    shaded = page.locator("%s %s tbody td.ea-effective" % (ROOT, GRID))
    assert shaded.count() == 495 * 40, "premise: about a fifth of the 100,000 cells are shaded"
    median, batches, clock = _time_moves(page, TIME_MOVES, ROOT)
    seen = page.evaluate(MOVED_TO, ROOT)
    times = sorted(clock)
    report = os.path.join(artifacts, "column-highlight-perf.json")
    with open(report, "w") as handle_:
        json.dump({"rows": seen["rows"], "columns": seen["cols"] - 1, "cpu_median_ms": median,
                   "cpu_batches_ms": batches, "clock_median_ms": times[len(times) // 2],
                   "clock_max_ms": times[-1], "clock_times_ms": clock}, handle_, indent=2)
    assert seen["cols"] - 1 == 200 and seen["rows"] >= 500
    assert seen["lit"] == [seen["last"]], "the 40th column is the one lit"
    assert median < 16, "moving the highlight took %.1f ms of CPU (median), more than a frame" % median


# ---------------------------------------------------------------- user management

@pytest.fixture
def holder(sandbox, child):
    """A user who holds `child`, and so holds `user` through it (a shaded cell)."""
    name, _password = sandbox.create_user(roles=[child], label="easyadmin_chu")
    return name


def test_user_grid_column_highlight(open_view, holder, child, shot):
    page = open_view(APP, users_ui.VIEW, ready=users_ui.READY)
    root = users_ui.ROOT
    box = page.locator('%s input[data-user="%s"][data-item="user"]' % (root, holder))
    cell = box.locator("xpath=ancestor::td[1]")
    assert "ea-effective" in _classes(cell), "premise: the user holds `user` through their role"
    header = page.locator('%s th.ea-column:has(.ea-column-name:text-is("user"))' % root)
    index = header.evaluate("th => th.cellIndex")
    for theme in ("light", "dark"):
        page.evaluate("([root, dark]) => document.querySelector(root).classList.toggle('ea-dark', dark)",
                      [root, theme == "dark"])
        page.mouse.move(0, 0)
        box.hover()
        assert _lit(page, root) == index
        hover = _paint(page, root, "--ea-hover")
        assert _bg(_col(page, root, index)) == hover
        _assert_tint_shows(page, root, hover)
        assert _bg(cell) == _paint(page, root, "--ea-effective-hover")
        assert _bg(header) == hover and _before_bg(header) == hover
        assert _underlined(header.locator(".ea-column-name"))
        shot(page, "user_management-column-highlight-%s" % theme)
        page.mouse.move(0, 0)
        assert _lit(page, root) is None
    box.focus()
    assert _lit(page, root) == index
