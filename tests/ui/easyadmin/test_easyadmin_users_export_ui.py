"""UI tests for exporting a User management tab to CSV, in a real browser.

The export is built in the page (no endpoint), so only a browser can run it.
Each test clicks Export inside ``expect_download()``, reads the file the
browser saved and parses it with ``csv.reader``. Users and roles come from
``sandbox`` only; nothing here saves anything.
"""

import csv
import re

from test_easyadmin_users_ui import APP, READY, ROOT, VIEW, _box, _hide, _open_tab

EXPORT = ROOT + " button.ea-export"
INHERIT = ROOT + " input.ea-export-inherit"
FILTER = ROOT + " .ea-filter"
BOM = b"\xef\xbb\xbf"


def _export(page):
    """Click Export; return (suggested file name, rows) of the downloaded CSV."""
    with page.expect_download() as info:
        page.locator(EXPORT).click()
    download = info.value
    path = download.path()
    raw = open(path, "rb").read()
    assert raw.startswith(BOM), "the file should start with a UTF-8 byte order mark"
    assert raw.endswith(b"\r\n")
    with open(path, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    return download.suggested_filename, rows


def _cell_of(rows, user, column):
    """One cell: the row is found by an exact match on the first cell.

    The column is looked up after the first one: the first header is "user", which is
    also the name of a built-in role, so a plain ``index`` would return the name column.
    """
    found = [r for r in rows[1:] if r[0] == user]
    assert len(found) == 1, "expected one row for %s, got %d" % (user, len(found))
    return found[0][rows[0].index(column, 1)]


def _message(page):
    return page.locator(ROOT + " .ea-message.ea-info").inner_text()


def _filter(page, text):
    page.locator(FILTER).fill(text)
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, text))


def test_roles_csv_marks_held_and_inherited_roles(sandbox, open_view, shot):
    """A held role says X, one reached through another role I, the rest are blank."""
    outer = sandbox.create_role(label="easyadmin_uex_o", imported_roles="user")
    name, _password = sandbox.create_user(roles=[outer], label="easyadmin_uex")
    page = open_view(APP, VIEW, ready=READY)
    shot(page, "export-toolbar-users")
    file_name, rows = _export(page)
    assert re.match(r"^easyadmin-users-roles-\d{4}-\d{2}-\d{2}\.csv$", file_name)
    assert rows[0][0] == "user"
    assert _cell_of(rows, name, outer) == "X"
    assert _cell_of(rows, name, "user") == "I"
    assert "Exported " + file_name in _message(page)


def test_without_inheritance_only_held_roles_are_marked(sandbox, open_view):
    """Unticking Show inheritance in CSV leaves the shaded cells blank, and it sticks."""
    outer = sandbox.create_role(label="easyadmin_uex_o", imported_roles="user")
    name, _password = sandbox.create_user(roles=[outer], label="easyadmin_uex")
    page = open_view(APP, VIEW, ready=READY)
    page.locator(INHERIT).uncheck()
    _, rows = _export(page)
    assert _cell_of(rows, name, outer) == "X"
    assert _cell_of(rows, name, "user") == ""
    _open_tab(page, "Settings")
    _open_tab(page, "Roles")
    assert not page.locator(INHERIT).is_checked()


def test_settings_csv_has_a_row_per_user_and_the_roles_default_app(sandbox, open_view, shot):
    """The Settings tab exports the saved fields, and the option adds the roles' default app."""
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uex")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    shot(page, "export-toolbar-users-settings")
    file_name, rows = _export(page)
    assert re.match(r"^easyadmin-users-settings-\d{4}-\d{2}-\d{2}\.csv$", file_name)
    assert rows[0] == ["user", "realname", "email", "tz", "defaultApp", "defaultApp (from roles)",
                       "last_successful_login", "locked_out"]
    assert _cell_of(rows, name, "defaultApp") == ""
    assert _cell_of(rows, name, "defaultApp (from roles)") != ""
    assert _cell_of(rows, name, "locked_out") == "No"

    page.locator(INHERIT).uncheck()
    _, rows = _export(page)
    assert rows[0] == ["user", "realname", "email", "tz", "defaultApp", "last_successful_login",
                       "locked_out"]


def test_settings_csv_names_the_roles_app_for_a_user_with_an_app_of_their_own(sandbox, open_view):
    """Item 329: Splunk reports a user's own app as their defaultApp, so the roles' column must not
    repeat it. The role's app is not the system default (launcher), so a fall back to that would fail."""
    role = sandbox.create_role(label="easyadmin_uex_d", imported_roles="user", defaultApp="search")
    own, _ = sandbox.create_user(roles=[role], label="easyadmin_uex")
    plain, _ = sandbox.create_user(roles=[role], label="easyadmin_uex")
    sandbox.client.request("POST", "/services/authentication/users/%s" % own, {"defaultApp": "easyadmin"})
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _, rows = _export(page)
    got = {name: (_cell_of(rows, name, "defaultApp"), _cell_of(rows, name, "defaultApp (from roles)"))
           for name in (own, plain)}
    assert got == {own: ("easyadmin", "search"), plain: ("", "search")}


def test_export_follows_the_filter_and_says_so(sandbox, open_view):
    """The user filter narrows the rows on both tabs, and the button and message say so."""
    first, _p1 = sandbox.create_user(roles=["user"], label="easyadmin_uex_fa")
    second, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_uex_fb")
    page = open_view(APP, VIEW, ready=READY)
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export CSV"
    _filter(page, first)
    assert button.inner_text().strip() == "Export filtered CSV"
    _, rows = _export(page)
    assert [r[0] for r in rows[1:]] == [first]
    assert 'users matching "%s"' % first in _message(page)

    _open_tab(page, "Settings")
    _, rows = _export(page)
    assert [r[0] for r in rows[1:]] == [first]

    _filter(page, "no-such-user-anywhere")
    assert button.is_disabled()
    _filter(page, "")
    assert button.inner_text().strip() == "Export CSV"
    assert not button.is_disabled()
    assert second


def test_unsaved_changes_are_left_out_and_counted(sandbox, open_view):
    """The file holds what Splunk has saved; the page counts what it left out."""
    role = sandbox.create_role(label="easyadmin_uex_r", imported_roles="user")
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uex")
    page = open_view(APP, VIEW, ready=READY)
    _box(page, name, role).check()
    _, rows = _export(page)
    assert _cell_of(rows, name, role) != "X"
    assert "1 unsaved change(s) were left out" in _message(page)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


def test_values_with_commas_and_quotes_round_trip_and_formulas_become_text(sandbox, open_view):
    """A full name keeps its comma and quotes, and one a spreadsheet would run is written as text."""
    quoted, _p1 = sandbox.create_user(roles=["user"], label="easyadmin_uex_q",
                                      realname='Doe, "Jo"')
    formula, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_uex_f",
                                       realname="=SUM(1,2)")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _, rows = _export(page)
    assert _cell_of(rows, quoted, "realname") == 'Doe, "Jo"'
    assert _cell_of(rows, formula, "realname") == "'=SUM(1,2)"


def test_export_follows_the_hide_columns_box_and_says_so(sandbox, open_view):
    """With Hide columns with no ticks the file holds only the roles of the users shown."""
    held = sandbox.create_role(label="easyadmin_uxh", imported_roles="user")
    name, _password = sandbox.create_user(roles=[held], label="easyadmin_uxh")
    page = open_view(APP, VIEW, ready=READY)
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export CSV"
    _filter(page, name)
    _hide(page, "columns", True)
    assert button.inner_text().strip() == "Export filtered CSV"
    _, rows = _export(page)
    assert rows[0] == ["user", held]
    assert [r[0] for r in rows[1:]] == [name]
    assert re.search(r"\d+ role column\(s\) with no ticks were left out\.", _message(page))

    _hide(page, "columns", False)
    _filter(page, "")
    assert button.inner_text().strip() == "Export CSV"
    _, rows = _export(page)
    assert len(rows[0]) > 2 and "left out" not in _message(page)


def test_export_follows_filter_roles_and_says_so(sandbox, open_view):
    """The file holds only the role columns the filter leaves; Settings has none to narrow."""
    held = sandbox.create_role(label="easyadmin_uxr", imported_roles="user")
    name, _password = sandbox.create_user(roles=[held], label="easyadmin_uxr")
    page = open_view(APP, VIEW, ready=READY)
    assert page.locator(ROOT + " input.ea-role-filter").count() == 1
    button = page.locator(EXPORT)
    assert button.inner_text().strip() == "Export CSV"
    _filter(page, name)
    page.locator(ROOT + " input.ea-role-filter").fill(held)
    page.wait_for_function(
        "(text) => document.querySelector('#easyadmin-users .ea-table-wrap')"
        ".getAttribute('data-role-filter') === text", arg=held)
    assert button.inner_text().strip() == "Export filtered CSV"
    _, rows = _export(page)
    assert rows[0] == ["user", held]
    assert [r[0] for r in rows[1:]] == [name]
    assert 'Only the role columns matching "%s" were exported.' % held in _message(page)

    _open_tab(page, "Settings")
    _filter(page, "")
    assert button.inner_text().strip() == "Export CSV"
    _, rows = _export(page)
    assert rows[0][:2] == ["user", "realname"]

    _open_tab(page, "Roles")
    page.locator(ROOT + " input.ea-role-filter").fill("")
    page.wait_for_function(
        "() => document.querySelector('#easyadmin-users .ea-table-wrap')"
        ".getAttribute('data-role-filter') === ''")
    assert button.inner_text().strip() == "Export CSV"


def test_settings_csv_has_each_users_last_sign_in_as_utc_or_never(sandbox, open_view):
    """A user who signed in has an ISO 8601 UTC time; one who never did says never (item 183)."""
    seen, password = sandbox.create_user(roles=["user"], label="easyadmin_uexs")
    never, _p = sandbox.create_user(roles=["user"], label="easyadmin_uexn")
    sandbox.client.as_user(seen, password)  # a REST sign-in sets the time
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _, rows = _export(page)
    assert re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$", _cell_of(rows, seen, "last_successful_login"))
    assert _cell_of(rows, never, "last_successful_login") == "never"
