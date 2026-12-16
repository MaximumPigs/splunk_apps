"""UI tests for the per-role user count on Role management and the link into User management
(item 182), in a real browser.

Roles and users are throwaway ones from ``sandbox``. Role rows are found by the name element with
``:text-is()``, never by a substring of the row (sandbox names share prefixes).
"""

import csv
import re

import pytest

from splk import ui as splk_ui

APP = "easyadmin"
ROLES = "role_management"
USERS = "user_management"
ROLES_ROOT = "#easyadmin-roles"
USERS_ROOT = "#easyadmin-users"
ROLES_READY = ROLES_ROOT + " table.ea-table"
USERS_READY = USERS_ROOT + " table.ea-table"


def _header(page, role):
    """The row header of one role."""
    return page.locator('%s th.ea-role:has(.ea-role-name:text-is("%s"))' % (ROLES_ROOT, role))


def _count(page, role):
    return _header(page, role).locator(".ea-role-users")


@pytest.fixture
def held(sandbox):
    """A role two users hold directly, a third user who reaches it through another role."""
    role = sandbox.create_role(label="easyadmin_ru", imported_roles="user")
    outer = sandbox.create_role(label="easyadmin_ruo", imported_roles=role)
    first, _ = sandbox.create_user(roles=[role], label="easyadmin_ru1")
    second, _ = sandbox.create_user(roles=[role, "user"], label="easyadmin_ru2")
    third, _ = sandbox.create_user(roles=[outer], label="easyadmin_ru3")
    return role, outer, sorted([first, second], key=str.lower), third


def test_each_role_shows_how_many_users_hold_it_and_who(open_view, held, shot):
    role, outer, names, _third = held
    page = open_view(APP, ROLES, ready=ROLES_READY)
    assert _count(page, role).inner_text() == "2 users"
    assert _count(page, role).get_attribute("title") == "Users holding %s directly: %s" % (role, ", ".join(names))
    assert _count(page, outer).inner_text() == "1 user"   # directly held, not inherited
    # A role nobody holds: plain text, no link.
    unused = page.locator(ROLES_ROOT + " .ea-role-users-zero").first
    assert unused.inner_text() == "0 users" and unused.evaluate("el => el.tagName") == "SPAN"
    # The header stays on one line.
    assert _header(page, role).evaluate("el => el.getBoundingClientRect().height") < 60
    shot(page, "role_users-count")


def test_the_count_is_on_every_tab(open_view, held):
    role = held[0]
    page = open_view(APP, ROLES, ready=ROLES_READY)
    for label in ("Indexes", "Capabilities", "Inheritance", "Resources", "Providers"):
        page.locator(ROLES_ROOT + " .ea-tab", has_text=label).first.click()
        page.wait_for_selector(ROLES_READY)
        assert _count(page, role).inner_text() == "2 users", label


def test_the_count_opens_user_management_on_exactly_those_users(open_view, held, page, shot):
    role, _outer, names, third = held
    open_view(APP, ROLES, ready=ROLES_READY)
    _count(page, role).click()
    page.wait_for_selector(USERS_READY)
    assert page.locator(USERS_ROOT + " input.ea-role-filter").input_value() == '"%s"' % role
    assert page.locator(USERS_ROOT + " input.ea-hide-empty-rows").is_checked()
    rows = page.locator(USERS_ROOT + " th.ea-user .ea-user-name").all_inner_texts()
    assert sorted(rows, key=str.lower) == names, (rows, names)
    assert third not in rows   # reaches the role only through another one
    # One role column, the exact one: the other roles with this name as a prefix are not shown.
    columns = page.locator(USERS_ROOT + " thead th.ea-column").all_inner_texts()
    assert len(columns) == 1 and role in columns[0]
    shot(page, "role_users-user-management")
    # Both controls stay editable: clearing them brings everyone back.
    page.locator(USERS_ROOT + " input.ea-hide-empty-rows").uncheck()
    page.locator(USERS_ROOT + " input.ea-role-filter").fill("")
    page.wait_for_function(
        "() => document.querySelectorAll('#easyadmin-users th.ea-user .ea-user-name').length > 3")


# A malformed escape (?role=%E0%A4%A) never reaches the page: Splunk Web answers 404 itself
# (seen), so that case is covered by the page-script tests only.
@pytest.mark.parametrize("value, expected", [
    ("nosuch_role_182", 'No role is called "nosuch_role_182".'),
    ("", None),
])
def test_the_role_in_the_address_is_used_or_ignored_safely(web, page, page_log, value, expected):
    path = splk_ui.view_path(APP, USERS) + "?role=" + value
    web.open(page, path, USERS_READY if expected is None else USERS_ROOT + " .ea-empty")
    if expected:
        assert expected in page.locator(USERS_ROOT + " .ea-empty").inner_text()
    else:
        assert page.locator(USERS_ROOT + " input.ea-role-filter").input_value() == ""
    assert not page_log(page).page_errors


def test_the_count_is_in_the_csv(open_view, held):
    role = held[0]
    page = open_view(APP, ROLES, ready=ROLES_READY)
    for label in (None, "Resources"):
        if label:
            page.locator(ROLES_ROOT + " .ea-tab", has_text=label).first.click()
            page.wait_for_selector(ROLES_READY)
        with page.expect_download() as info:
            page.locator(ROLES_ROOT + " button.ea-export").click()
        with open(info.value.path(), encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        assert rows[0][:2] == ["role", "user count"]
        assert [r[1] for r in rows[1:] if r[0] == role] == ["2"]


def test_a_user_without_edit_user_is_told_the_count_is_not_shown(sandbox, web, shot):
    viewer_role = sandbox.create_role(label="easyadmin_ru_ro", imported_roles="user")
    name, password = sandbox.create_user(roles=[viewer_role], label="easyadmin_ru_ro")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer_role])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, ROLES, ready_selector=ROLES_READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as a plain user failed: %s" % exc)
    shown = page.locator(ROLES_ROOT + " .ea-role-users")
    assert shown.count() > 0
    assert set(shown.all_inner_texts()) == {"users not shown"}
    assert page.locator(ROLES_ROOT + " a.ea-role-users").count() == 0
    assert "edit_user" in shown.first.get_attribute("title")
    shot(page, "role_users-not-shown")
