"""UI tests for deleting roles on the role management page (item 189), in a real browser.

Every role and user is a ``splktest_`` one from ``sandbox``. A real built-in role is never deleted:
the tests only look at its row. After a save the test reads splunkd itself, not only the page.
Role names are found by their name element with ``:text-is()``, never by a substring of the row
(``Delete role`` is a substring of ``Delete role <name>?`` and of ``Undo the deletion``).
"""

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.rest import SplunkError
from splk.sandbox import role_prefs_path
from easyadmin_panel_sections import expand_panel_sections

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _as_set, _draw_palette, _open_tab,
                                    _save, _show_internal)

PANEL = ROOT + " .ea-delete-panel"
TITLE = PANEL + " .ea-delete-title"
STAGE = PANEL + " .ea-delete-stage"
CANCEL = PANEL + " .ea-delete-cancel"


def _delete_button(page, role):
    return page.locator('%s .ea-delete[data-role="%s"]' % (ROOT, role))


def _row(page, role):
    return page.locator('%s th.ea-role:has(.ea-role-name:text-is("%s"))' % (ROOT, role))


@pytest.fixture
def doomed(sandbox):
    """A role a user holds (with another role) and another role imports, and the two of them."""
    role = sandbox.create_role(label="easyadmin_uidel")
    importer = sandbox.create_role(label="easyadmin_uiimp", imported_roles=role)
    user, _password = sandbox.create_user(roles=[role, "user"], label="easyadmin_uidelu")
    return role, importer, user


@pytest.fixture
def roles_page(open_view, doomed):
    return _show_internal(open_view(APP, VIEW, ready=READY))


def _text(locator):
    return " ".join(locator.inner_text().split())


def _has_role_prefs(client, role):
    try:
        client.request("GET", role_prefs_path(role))
    except SplunkError as error:
        assert error.status == 404, error
        return False
    return True


def _stage_delete(page, role):
    _delete_button(page, role).click()
    page.locator(PANEL + " .ea-delete-none").wait_for()
    page.locator(STAGE).click()


def test_delete_lists_who_is_affected_stages_the_deletion_and_applies_it(roles_page, doomed, sandbox, shot):
    page = roles_page
    role, importer, user = doomed
    splunk = sandbox.client

    _delete_button(page, role).click()
    page.locator(PANEL).wait_for()
    assert page.locator(TITLE).inner_text() == "Delete role %s?" % role
    assert "ea-delete-title" in page.evaluate("() => document.activeElement.className")
    panel = _text(page.locator(PANEL))
    assert "Users who hold it directly (1):" in panel and user in panel
    assert "They lose %s at Save and keep their other roles." % role in panel
    assert "Roles that import it (1):" in panel and importer in panel
    # The lookup of objects finishes: nothing names this role in a permission.
    page.locator(PANEL + " .ea-delete-none").wait_for()
    assert _text(page.locator(PANEL + " .ea-delete-none")) == \
        "No object or app you can see names it in its permissions."
    shot(page, "role_management-delete-panel")

    # Escape closes it, stages nothing, and puts focus back on the row's Delete.
    page.keyboard.press("Escape")
    page.locator(PANEL).wait_for(state="detached")
    assert page.locator(ROOT + " th.ea-role-deleting").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.evaluate("() => document.activeElement.getAttribute('data-role')") == role
    assert "ea-delete" in page.evaluate("() => document.activeElement.className")

    # Cancel does the same.
    _delete_button(page, role).click()
    page.locator(CANCEL).click()
    page.locator(PANEL).wait_for(state="detached")

    _delete_button(page, role).click()
    page.locator(STAGE).click()
    row = page.locator('%s th.ea-role-deleting:has(.ea-role-name:text-is("%s"))' % (ROOT, role))
    assert row.count() == 1
    assert row.locator(".ea-role-name").evaluate("el => getComputedStyle(el).textDecorationLine") == "line-through"
    assert row.locator(".ea-badge-delete").inner_text() == "will be deleted"
    assert row.locator(".ea-discard-delete").get_attribute("aria-label") == "Undo the deletion of %s" % role
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().startswith(
        'Staged the deletion of "%s". Save to delete it.' % role)
    # Splunk has not been asked: the role is still there.
    assert role in [e["name"] for e in splunk.request(
        "GET", "/services/authorization/roles", {"count": 0})["entry"]]
    # Its row cannot be ticked, and nor can its column on the Inheritance tab.
    assert page.locator('%s input[data-role="%s"]:not(:disabled):not([aria-disabled="true"])'
                        % (ROOT, role)).count() == 0
    _open_tab(page, "Inheritance")
    other = page.locator('%s input[data-role="%s"][data-field="imported_roles"][data-item="%s"]'
                         % (ROOT, importer, role))
    assert other.is_disabled()
    shot(page, "role_management-delete-staged")

    asked = _save(page)
    assert asked == "Delete 1 role(s)?"
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Deleted 1 role(s)."
    assert _row(page, role).count() == 0
    names = [e["name"] for e in splunk.request("GET", "/services/authorization/roles", {"count": 0})["entry"]]
    assert role not in names and importer in names
    content = splunk.request("GET", "/services/authentication/users/%s" % user)["entry"][0]["content"]
    assert _as_set(content["roles"]) == {"user"}


def test_the_review_lists_the_deletion_with_its_counts_and_its_x_undoes_it(roles_page, doomed):
    page = roles_page
    role, importer, user = doomed
    _delete_button(page, role).click()
    page.locator(PANEL + " .ea-delete-none").wait_for()
    page.locator(STAGE).click()
    page.locator(ROOT + " .ea-save").click()
    line = page.locator(ROOT + " .ea-review-line[data-kind='delete'][data-owner='%s']" % role)
    line.wait_for()
    assert line.locator(".ea-review-change").inner_text() == "Delete role"
    assert line.locator(".ea-review-line-note").inner_text() == "Held by 1 user directly; imported by 1 role."
    line.locator(".ea-review-discard").click()
    page.locator(ROOT + " .ea-review").wait_for(state="detached")
    assert page.locator(ROOT + " th.ea-role-deleting").count() == 0
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().strip() == \
        "Nothing left to save: every change was discarded."


def test_the_row_x_and_discard_changes_undo_a_staged_deletion(roles_page, doomed):
    page = roles_page
    role = doomed[0]
    _delete_button(page, role).click()
    page.locator(STAGE).click()
    page.locator(ROOT + " .ea-discard-delete").click()
    assert page.locator(ROOT + " th.ea-role-deleting").count() == 0
    assert page.evaluate("() => document.activeElement.getAttribute('data-role')") == role   # back on Delete...
    _delete_button(page, role).click()
    page.locator(STAGE).click()
    page.locator(ROOT + " .ea-discard").click()
    assert page.locator(ROOT + " th.ea-role-deleting").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_a_built_in_role_has_no_delete_and_nothing_is_ever_sent_for_it(roles_page):
    page = roles_page
    for name in ("admin", "power", "user"):
        assert _row(page, name).count() == 1
        assert _delete_button(page, name).count() == 0, name
        assert _row(page, name).locator(".ea-clone").count() == 1   # the rest of the header is there


def test_a_role_that_is_a_users_only_role_is_refused_with_the_reason(open_view, sandbox):
    solo = sandbox.create_role(label="easyadmin_uisolo")
    user, _password = sandbox.create_user(roles=[solo], label="easyadmin_uisolou")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    button = _delete_button(page, solo)
    # Playwright reads aria-disabled as disabled: the property is what proves it is not the attribute.
    assert button.get_attribute("aria-disabled") == "true"
    assert button.evaluate("el => el.disabled") is False
    assert button.get_attribute("title").startswith("1 user holds only %s (%s)." % (solo, user))
    assert button.get_attribute("title") in button.get_attribute("aria-label")
    button.click(force=True)   # a refused one can still be activated: it says why
    assert page.locator(PANEL).count() == 0
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().startswith("1 user holds only %s (%s)." % (solo, user))
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_your_own_role_is_refused_so_nobody_locks_themselves_out(sandbox, web, shot):
    own = sandbox.create_role(label="easyadmin_uiown", imported_roles="user",
                              capabilities=["edit_roles", "edit_user"])
    name, password = sandbox.create_user(roles=[own], label="easyadmin_uiownu")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [own])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as a role editor failed: %s" % exc)
    button = _delete_button(page, own)
    reason = "You hold %s yourself. Deleting it could lock you out." % own
    assert button.get_attribute("aria-disabled") == "true"
    assert button.get_attribute("title") == reason
    button.click(force=True)
    assert page.locator(ROOT + " .ea-message.ea-info").inner_text().strip() == reason
    assert page.locator(ROOT + " .ea-save").is_disabled()
    shot(page, "role_management-delete-refused")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_panel_and_the_staged_row_read_in_both_themes(roles_page, doomed, shot, theme):
    page = roles_page
    role = doomed[0]
    _delete_button(page, role).click()
    page.locator(PANEL + " .ea-delete-none").wait_for()
    _draw_palette(page, theme)
    shot(page, "role_management-delete-panel-%s" % theme)
    page.locator(STAGE).click()
    _draw_palette(page, theme)
    shot(page, "role_management-delete-staged-%s" % theme)


def test_a_deleted_role_still_named_by_an_object_shows_as_an_ordinary_row_in_its_permissions(
        open_view, sandbox, shot):
    """What a deleted role leaves behind, seen in App management's Edit permissions panel."""
    import time
    splunk = sandbox.client
    role = sandbox.create_role(label="easyadmin_uigone")
    name = "splktest_ui_%d" % int(time.time() * 1000)
    splunk.request("POST", "/servicesNS/nobody/search/admin/macros", {"name": name, "definition": "index=_internal"})
    try:
        splunk.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % name,
                       {"sharing": "app", "owner": "nobody", "perms.read": "admin,%s" % role,
                        "perms.write": role})
        sandbox.delete_role(role)
        page = open_view(APP, "app_management", ready="#easyadmin-apps .ea-grid")
        page.locator("#easyadmin-apps .ea-filter").fill(name)
        row = page.locator('#easyadmin-apps .ea-app[data-app="search"] .ea-object:has(.ea-object-name:text-is("%s"))' % name)
        row.wait_for()
        row.locator(".ea-object-name").click()
        expand_panel_sections(page)
        page.wait_for_selector("#easyadmin-apps #ea-panel-title")
        gone = page.locator('#easyadmin-apps .ea-panel table.ea-perms th:text-is("%s")' % role)
        assert gone.count() == 1
        read = page.locator('#easyadmin-apps .ea-panel input[data-fid$="read:%s"]' % role)
        write = page.locator('#easyadmin-apps .ea-panel input[data-fid$="write:%s"]' % role)
        assert read.is_checked() and write.is_checked()
        shot(page, "app_management-deleted-role-in-permissions")
    finally:
        splunk.request("DELETE", "/servicesNS/nobody/search/admin/macros/%s" % name)


def test_deleting_a_role_with_a_default_app_says_it_was_removed_too(open_view, sandbox, shot):
    role = sandbox.create_role(label="easyadmin_uiapp", defaultApp="launcher")
    assert _has_role_prefs(sandbox.client, role)
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _stage_delete(page, role)
    _save(page)
    expect(page.locator(ROOT + " .ea-message.ea-success div")).to_have_text(
        ["Deleted 1 role(s).", "Also removed the default app saved for 1 deleted role."])
    assert not _has_role_prefs(sandbox.client, role)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        shot(page, "role_management-deleted-default-app-%s" % theme)


def test_a_default_app_that_cannot_be_removed_is_explained_beside_the_deletion(sandbox, web, shot):
    editor = sandbox.create_role(label="easyadmin_uiprefed", imported_roles="user",
                                 capabilities=["edit_roles", "edit_user"])
    name, password = sandbox.create_user(roles=[editor], label="easyadmin_uiprefu")
    role = sandbox.create_role(label="easyadmin_uileft", defaultApp="launcher")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [editor])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as a role editor failed: %s" % exc)
    _show_internal(page)
    _stage_delete(page, role)
    page.locator(ROOT + " .ea-save").click()
    page.locator(ROOT + " .ea-review-apply").click()
    # Not the green box: something was left behind.
    info = page.locator(ROOT + " .ea-message.ea-info", has_text="Deleted 1 role(s).")
    expect(info.locator("div")).to_have_text([
        "Deleted 1 role(s).",
        '%s: Deleted, but its default app ("launcher") is still in Splunk\'s user preferences: only roles '
        'that can write user preferences (admin) can remove it. A new role named "%s" would start with '
        'it, so check its default app if you create one.' % (role, role)])
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-message.ea-error")).to_have_count(0)
    expect(_row(page, role)).to_have_count(0)
    assert _has_role_prefs(sandbox.client, role)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        shot(page, "role_management-deleted-default-app-left-%s" % theme)


def test_a_failed_reload_after_a_deletion_keeps_what_the_save_said(open_view, sandbox, shot):
    role = sandbox.create_role(label="easyadmin_uireload", defaultApp="launcher")
    page = _show_internal(open_view(APP, VIEW, ready=READY))
    _stage_delete(page, role)

    def handle(route):
        # The save goes through; only reading the roles again fails.
        if route.request.method == "GET":
            route.fulfill(status=503, content_type="application/json",
                          body='{"messages": [{"type": "ERROR", "text": "Splunk is busy."}]}')
        else:
            route.continue_()
    page.route("**/services/easyadmin/roles?**", handle)
    _save(page)
    # Not the reload's error alone: the role is gone, and the table still shows it.
    expect(page.locator(ROOT + " .ea-message.ea-error div")).to_have_text([
        "Deleted 1 role(s).", "Also removed the default app saved for 1 deleted role.",
        "The roles could not be read again, so the table may show values from before the save: Splunk is busy."])
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_count(0)
    assert not _has_role_prefs(sandbox.client, role)
    for theme in ("light", "dark"):
        _draw_palette(page, theme)
        shot(page, "role_management-deleted-reload-failed-%s" % theme)
