"""UI tests for exporting a Role management tab to CSV, in a real browser.

The export is built in the page (no endpoint), so only a browser can run it.
Each test clicks the Export button inside ``expect_download()``, reads the
file the browser saved and parses it with ``csv.reader``. Roles come from
``sandbox`` only; nothing here saves anything.
"""

import csv
import re

import pytest
from playwright.sync_api import expect

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _box, _column_filter, _columns, _hide, _imported_lines,
                                    _open_tab, _prefix, _role_filter, _setting, _show_internal)

EXPORT = ROOT + " button.ea-export"
INHERIT = ROOT + " input.ea-export-inherit"
BOM = b"\xef\xbb\xbf"


def _export(page):
    """Click Export; return (suggested file name, rows) of the downloaded CSV."""
    with page.expect_download() as info:
        page.locator(EXPORT).click()
    download = info.value
    path = download.path()
    raw = open(path, "rb").read()
    assert raw.startswith(BOM), "the file should start with a UTF-8 byte order mark"
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert raw.endswith(b"\r\n")
    return download.suggested_filename, rows


def _row(rows, role):
    """The row of one role: exact match on the first cell, never a substring."""
    found = [r for r in rows[1:] if r[0] == role]
    assert len(found) == 1, "expected one row for %s, got %d" % (role, len(found))
    return found[0]


def _cell_of(rows, role, column):
    return _row(rows, role)[rows[0].index(column)]


def _message(page):
    return page.locator(ROOT + " .ea-message.ea-info").inner_text()


@pytest.fixture
def pair(sandbox):
    """A parent role listing _internal, and a child that imports it and lists main."""
    parent = sandbox.create_role(label="easyadmin_exp_p", srchIndexesAllowed="_internal")
    child = sandbox.create_role(label="easyadmin_exp_c", imported_roles=parent,
                                srchIndexesAllowed="main")
    return parent, child


def test_indexes_csv_marks_listed_and_inherited(open_view, pair, shot):
    """Listed cells say X, inherited (shaded) ones I, the rest are blank."""
    parent, child = pair
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    shot(page, "export-toolbar-matrix")
    name, rows = _export(page)
    assert re.match(r"^easyadmin-roles-indexes-srchIndexesAllowed-\d{4}-\d{2}-\d{2}\.csv$", name)
    assert rows[0][0] == "role"
    assert _cell_of(rows, child, "main") == "X"
    assert _cell_of(rows, child, "_internal") == "I"
    assert _cell_of(rows, parent, "_internal") == "X"
    assert _cell_of(rows, parent, "main") == ""
    assert "Exported " + name in _message(page)


def test_without_inheritance_only_listed_cells_are_marked(open_view, pair):
    """Unticking Show inheritance in CSV leaves the shaded cells blank, and it sticks."""
    parent, child = pair
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    page.locator(INHERIT).uncheck()
    _, rows = _export(page)
    assert _cell_of(rows, child, "_internal") == ""
    assert _cell_of(rows, child, "main") == "X"
    _open_tab(page, "Capabilities")
    _open_tab(page, "Indexes")
    assert not page.locator(INHERIT).is_checked()


def test_show_selector_picks_the_exported_attribute(open_view, sandbox):
    """The file holds only the attribute the Show selector shows."""
    role = sandbox.create_role(label="easyadmin_exp_d", srchIndexesAllowed="_internal",
                               srchIndexesDefault="main")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    page.locator(ROOT + " select.ea-field").select_option("srchIndexesDefault")
    page.wait_for_selector(READY)
    name, rows = _export(page)
    assert "srchIndexesDefault" in name
    assert _cell_of(rows, role, "main") == "X"
    assert _cell_of(rows, role, "_internal") != "X"


def test_export_follows_the_filter_and_says_so(open_view, sandbox):
    """Both filters narrow what is exported and the button and message say so."""
    role = sandbox.create_role(label="easyadmin_exp_f", srchIndexesAllowed="main")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export CSV"
    _column_filter(page, "main")
    # Updated by the filter's own input handler: no other click in between.
    assert button.inner_text().strip() == "Export filtered CSV"
    # A column typed in by the person is not Splunk's state, so never exported.
    page.locator(ROOT + " input.ea-add").fill("main_typed_here")
    page.locator(ROOT + " input.ea-add").press("Enter")
    _, rows = _export(page)
    assert rows[0][:2] == ["role", "user count"]
    assert len(rows[0]) > 2 and all("main" in c for c in rows[0][2:])
    assert "main_typed_here" not in rows[0]
    assert 'matching "main"' in _message(page)

    _column_filter(page, "splktest_matches_nothing")
    assert button.is_disabled()

    # The role filter is one for the page: it narrows the rows of every tab.
    _column_filter(page, "")
    _role_filter(page, role)
    assert button.inner_text().strip() == "Export filtered CSV"
    _, rows = _export(page)
    assert [r[0] for r in rows[1:]] == [role]
    assert 'roles matching "%s"' % role in _message(page)

    _open_tab(page, "Resources")
    _, rows = _export(page)
    assert [r[0] for r in rows[1:]] == [role]
    _role_filter(page, "")
    assert button.inner_text().strip() == "Export CSV"


def test_unsaved_changes_are_left_out_and_counted(open_view, pair):
    """The file holds what Splunk has saved; the page counts what it left out."""
    parent, child = pair
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _box(page, child, "_internal").check()
    _, rows = _export(page)
    assert _cell_of(rows, child, "_internal") != "X"
    assert "1 unsaved change(s) were left out" in _message(page)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


def test_settings_csv_has_imported_columns(open_view, sandbox, shot):
    """Settings tabs get an (imported) column per field, controlled by the option."""
    child = sandbox.create_role(label="easyadmin_exp_s", imported_roles="user",
                                srchTimeWin="-1", srchFederatedProvidersAllowed=["a", "b"])
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    shot(page, "export-toolbar-settings")
    _, rows = _export(page)
    head = rows[0]
    assert head[head.index("srchJobsQuota") + 1] == "srchJobsQuota (imported)"
    assert re.match(r"^\d+$", _cell_of(rows, child, "srchJobsQuota (imported)"))
    assert _cell_of(rows, child, "srchTimeWin") == "-1"

    page.locator(INHERIT).uncheck()
    _, rows = _export(page)
    assert not [c for c in rows[0] if c.endswith("(imported)")]

    _open_tab(page, "Providers")
    _, rows = _export(page)
    assert _cell_of(rows, child, "srchFederatedProvidersAllowed") == "a, b"


def test_the_csv_leaves_imported_cells_empty_for_a_role_that_imports_nothing(open_view, sandbox, shot):
    """Splunk answers 0 for a role that imports nothing as well; only an imported 0 is in the file."""
    zero = sandbox.create_role(label="easyadmin_exp_z", srchJobsQuota="0", srchTimeWin="-1")
    child = sandbox.create_role(label="easyadmin_exp_i", imported_roles=zero)
    model = sandbox.client.request("GET", "/services/easyadmin/roles")
    values = next(tab for tab in model["tabs"] if tab["id"] == "resources")["values"]
    assert [values[role]["srchJobsQuota"]["imported"] for role in (zero, child)] == ["0", "0"]

    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Resources")
    _, rows = _export(page)
    for column in ("srchJobsQuota (imported)", "srchTimeWin (imported)"):
        assert _cell_of(rows, zero, column) == "", column
    assert _cell_of(rows, child, "srchJobsQuota (imported)") == "0"
    assert _cell_of(rows, child, "srchTimeWin (imported)") == "-1"
    assert "(imported)" not in _message(page)

    # A first import, ticked and not saved: the page draws its lines, the file's cells stay empty.
    _role_filter(page, zero)
    _open_tab(page, "Inheritance")
    _box(page, zero, "user", field="imported_roles").check()
    _open_tab(page, "Resources")
    expect(page.locator(ROOT + " table.ea-settings .ea-imported").first).to_be_visible()
    lines = _imported_lines(page, zero)
    assert (zero, "srchJobsQuota") in lines, lines
    _, rows = _export(page)
    assert _cell_of(rows, zero, "srchJobsQuota (imported)") == ""
    expect(page.locator(ROOT + " .ea-message.ea-info")).to_contain_text(
        '%d "(imported)" value(s) were different on the page' % len(lines))
    shot(page, "export-imported-empty")


def test_values_with_commas_and_quotes_round_trip(open_view, sandbox):
    """Commas and quotes survive the CSV.

    The leading-apostrophe rule for formula-like cells is not covered here:
    splunkd refuses a srchFilter that starts with "=" (HTTP 400, "Invalid
    search filter"), so no such value can be set up through a role.
    """
    quoted = sandbox.create_role(label="easyadmin_exp_q", srchFilter='host="a,b"')
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Restrictions")
    _, rows = _export(page)
    assert _cell_of(rows, quoted, "srchFilter") == 'host="a,b"'


def test_formula_like_cells_get_a_leading_apostrophe(open_view, page, sandbox):
    """A cell a spreadsheet would run as a formula is written as text.

    splunkd will not store such a srchFilter, so the page's own model response
    is rewritten in the browser: the export sees the values it would see if a
    role held them. A plain whole number such as -1 is a real value and stays.
    """
    import json

    first = sandbox.create_role(label="easyadmin_exp_x1", srchFilter="host=a")
    second = sandbox.create_role(label="easyadmin_exp_x2", srchFilter="host=b")
    third = sandbox.create_role(label="easyadmin_exp_x3", srchFilter="host=c")
    injected = {first: '=HYPERLINK("http://x","y")', second: "@SUM(1)", third: "-2+3"}

    def rewrite(route):
        if route.request.method != "GET":
            route.continue_()
            return
        response = route.fetch()
        data = response.json()
        for tab in data["tabs"]:
            for role, text in injected.items():
                field = (tab.get("values") or {}).get(role, {}).get("srchFilter")
                if field is not None:
                    field["value"] = text
        route.fulfill(response=response, body=json.dumps(data),
                      headers={**response.headers, "content-type": "application/json"})

    page.route("**/services/easyadmin/roles?**", rewrite)
    open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Restrictions")
    _, rows = _export(page)
    assert _cell_of(rows, first, "srchFilter") == "'" + injected[first]
    assert _cell_of(rows, second, "srchFilter") == "'@SUM(1)"
    assert _cell_of(rows, third, "srchFilter") == "'-2+3"


def test_export_leaves_out_hidden_internal_indexes_and_says_so(sandbox, open_view):
    """The file follows the grid: hidden internal columns are not in it, and the page says so."""
    role = sandbox.create_role(label="easyadmin_exh", srchIndexesAllowed="main")
    page = open_view(APP, VIEW, ready=READY)
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export filtered CSV"
    _, rows = _export(page)
    assert "main" in rows[0] and "_internal" not in rows[0]
    assert re.search(r"\d+ internal index column\(s\) were left out\.", _message(page))

    _hide(page, "internal", False)
    assert button.inner_text().strip() == "Export CSV"
    _, rows = _export(page)
    assert "_internal" in rows[0] and "main" in rows[0]
    assert "left out" not in _message(page)


def test_export_follows_the_rows_and_columns_boxes(sandbox, open_view):
    """Hiding rows or columns with no ticks narrows the file and each says what it left out."""
    ticked = sandbox.create_role(label="easyadmin_exr", srchIndexesAllowed="main")
    bare = sandbox.create_role(label="easyadmin_exr")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _role_filter(page, _prefix(ticked))
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export filtered CSV"
    _hide(page, "rows", True)
    _hide(page, "columns", True)
    _, rows = _export(page)
    assert rows[0] == ["role", "user count", "main"]
    assert [r[0] for r in rows[1:]] == [ticked]
    message = _message(page)
    assert "1 role(s) with no ticks were left out." in message
    assert re.search(r"\d+ column\(s\) with no ticks were left out\.", message)

    _hide(page, "rows", False)
    _hide(page, "columns", False)
    _, rows = _export(page)
    assert {r[0] for r in rows[1:]} == {ticked, bare}
