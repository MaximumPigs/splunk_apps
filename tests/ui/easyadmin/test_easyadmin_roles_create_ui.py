"""UI tests for New role and Clone on the role management page (item 181), in a real browser.

Every role is a ``splktest_`` name, tracked with the sandbox before the page saves it, so what a
test leaves behind is deleted. After a save the test reads splunkd itself, not only the page.
"""

import pytest

from splk import ui as splk_ui
from splk.sandbox import new_name

from test_easyadmin_edit_ui import (APP, READY, ROOT, VIEW, _as_set, _box, _classes, _draw_palette,
                                    _open_tab, _role, _save, _setting, _show_internal)

OPEN = ROOT + " .ea-new-role-open"
FORM = ROOT + " .ea-new-role"
NAME = FORM + " input.ea-new-role-name"
STAGE = FORM + " .ea-new-role-stage"
CANCEL = FORM + " .ea-new-role-cancel"
NOTE = FORM + " .ea-new-role-note"

# --ea-changed in each palette (easyadmin_roles.css): the amber every unsaved change uses.
CHANGED = {"light": "rgb(184, 110, 0)", "dark": "rgb(240, 160, 48)"}


@pytest.fixture
def roles_page(open_view):
    return _show_internal(open_view(APP, VIEW, ready=READY))


def _new_row(page, name):
    return page.locator('%s th.ea-role-new:has(.ea-role-name:text-is("%s"))' % (ROOT, name))


def _reload(page):
    """Reload, so a role made through REST after the page opened is in the grid."""
    page.locator(ROOT + " .ea-actions button:text-is('Reload')").click()
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)


def _stage(page, name):
    page.locator(OPEN).click()
    page.locator(NAME).fill(name)
    page.locator(STAGE).click()


def test_a_new_role_is_staged_ticked_and_created(roles_page, sandbox, shot):
    page = roles_page
    splunk = sandbox.client
    name = new_name("easyadmin_ui_new")
    sandbox.track("role", name)
    page.locator(OPEN).click()
    assert page.locator(STAGE).is_disabled()          # nothing typed: disabled, and no error yet
    assert page.locator(NOTE).count() == 0
    shot(page, "role_management-new-role-form")
    page.locator(NAME).fill(name)
    assert page.locator(STAGE).is_enabled()
    page.locator(STAGE).click()

    assert _new_row(page, name).count() == 1
    assert 'Staged a new role "%s". Save to create it.' % name in \
        page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    assert "ea-save" in page.evaluate("() => document.activeElement.className")

    _open_tab(page, "Capabilities")
    assert _new_row(page, name).count() == 1          # the new row is on every tab
    _box(page, name, "search", field="capabilities").check()
    _open_tab(page, "Resources")
    quota = _setting(page, name, "srchJobsQuota")
    assert quota.get_attribute("placeholder") == "Splunk default"
    quota.fill("5")
    quota.blur()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 3 change(s)"

    asked = _save(page)
    assert asked == "Create 1 new role(s)?"
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Created 1 role(s)."
    assert _new_row(page, name).count() == 0          # now a saved role
    content = _role(splunk, name)
    assert "search" in _as_set(content["capabilities"])
    assert str(content["srchJobsQuota"]) == "5"


@pytest.mark.parametrize("typed, message", [
    ("Bad", "Use lower case: Splunk saves role names in lower case."),
    ("a:b", 'Use lower-case letters, digits, "_", "-" and ".", starting with a letter or digit.'),
    ("a b", 'Use lower-case letters, digits, "_", "-" and ".", starting with a letter or digit.'),
    ("_x", 'Use lower-case letters, digits, "_", "-" and ".", starting with a letter or digit.'),
    ("power", 'A role named "power" already exists.'),
    ("POWER", "Use lower case: Splunk saves role names in lower case."),
    ("x" * 101, "A role name can be at most 100 characters."),
])
def test_a_bad_name_is_refused_as_it_is_typed(roles_page, typed, message):
    page = roles_page
    page.locator(OPEN).click()
    page.locator(NAME).fill(typed)
    assert page.locator(NOTE).inner_text() == message
    assert page.locator(NOTE).get_attribute("role") == "alert"
    assert page.locator(NAME).get_attribute("aria-invalid") == "true"
    assert page.locator(NAME).get_attribute("aria-describedby") == page.locator(NOTE).get_attribute("id")
    assert page.locator(STAGE).is_disabled()
    # Enter does not stage it either.
    page.locator(NAME).press("Enter")
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.locator(ROOT + " th.ea-role-new").count() == 0


def test_a_staged_name_is_refused_a_second_time_and_empty_says_so_once_typed(roles_page, sandbox):
    page = roles_page
    name = new_name("easyadmin_ui_twice")
    sandbox.track("role", name)
    _stage(page, name)
    page.locator(OPEN).click()
    page.locator(NAME).fill(name)
    assert page.locator(NOTE).inner_text() == 'A new role named "%s" is already staged.' % name
    page.locator(NAME).fill("")
    assert page.locator(NOTE).inner_text() == "Enter a role name."


def test_cancel_and_escape_close_the_form_and_give_focus_back(roles_page):
    page = roles_page
    page.locator(OPEN).click()
    assert "ea-new-role-name" in page.evaluate("() => document.activeElement.className")
    page.locator(CANCEL).click()
    assert page.locator(FORM).count() == 0
    assert "ea-new-role-open" in page.evaluate("() => document.activeElement.className")
    page.locator(OPEN).click()
    page.locator(NAME).press("Escape")
    assert page.locator(FORM).count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_the_form_keeps_what_was_typed_across_a_tab_change(roles_page):
    page = roles_page
    page.locator(OPEN).click()
    page.locator(NAME).fill("splktest_draft")
    _open_tab(page, "Capabilities")
    assert page.locator(NAME).input_value() == "splktest_draft"


def test_a_clone_starts_from_its_sources_own_settings_and_saves_exactly(roles_page, sandbox, shot):
    page = roles_page
    splunk = sandbox.client
    imported = sandbox.create_role(label="easyadmin_ui_imp")
    source = sandbox.create_role(
        label="easyadmin_ui_src", srchIndexesAllowed="main", imported_roles=imported,
        srchJobsQuota="4", srchIndexesDisallowed="_audit", grantable_roles="user",
        **{"kvstore_create.deny_list": "foo"})
    # A role made over REST holds Splunk's five default capabilities; a clone of power or admin
    # does not, so replace them with exactly one.
    splunk.request("POST", "/services/authorization/roles/%s" % source, {"capabilities": "schedule_search"})
    _reload(page)

    clone = source + "_copy"
    sandbox.track("role", clone)
    page.locator('%s .ea-clone[data-role="%s"]' % (ROOT, source)).click()
    assert page.locator(NAME).input_value() == clone
    assert page.locator(FORM + " .ea-new-role-title").inner_text() == "Clone " + source
    help_text = page.locator(FORM + " .ea-new-role-help").inner_text()
    for attribute in ("srchIndexesDisallowed", "grantable_roles", "kvstore_create.deny_list"):
        assert attribute in help_text
    shot(page, "role_management-clone-form")
    page.locator(STAGE).click()

    assert 'It starts with the ticks and settings set on "%s" itself' % source in \
        page.locator(ROOT + " .ea-message.ea-info").inner_text()
    # The source's own ticks, shown as staged changes on the new row.
    assert _box(page, clone, "main").is_checked()
    assert "ea-changed" in _classes(_box(page, clone, "main").locator("xpath=ancestor::td[1]"))
    _open_tab(page, "Capabilities")
    assert _box(page, clone, "schedule_search", field="capabilities").is_checked()
    assert not _box(page, clone, "search", field="capabilities").is_checked()
    _open_tab(page, "Inheritance")
    assert _box(page, clone, imported, field="imported_roles").is_checked()
    _open_tab(page, "Resources")
    quota = _setting(page, clone, "srchJobsQuota")
    assert quota.input_value() == "4"
    shot(page, "role_management-staged-clone")
    quota.fill("6")
    quota.blur()

    _save(page)
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Created 1 role(s)."
    made = _role(splunk, clone)
    assert _as_set(made["capabilities"]) == {"schedule_search"}       # not the five defaults
    assert _as_set(made["srchIndexesAllowed"]) == {"main"}
    assert _as_set(made["imported_roles"]) == {imported}
    assert str(made["srchJobsQuota"]) == "6"
    assert _as_set(made["srchIndexesDisallowed"]) == {"_audit"}
    assert _as_set(made["grantable_roles"]) == {"user"}
    assert _as_set(made["kvstore_create.deny_list"]) == {"foo"}


def test_a_new_role_can_be_imported_by_an_existing_role_in_the_same_save(roles_page, sandbox):
    page = roles_page
    splunk = sandbox.client
    importer = sandbox.create_role(label="easyadmin_ui_importer")
    _reload(page)
    name = new_name("easyadmin_ui_chain")
    sandbox.track("role", name)
    _stage(page, name)
    _open_tab(page, "Inheritance")
    column = page.locator('%s th.ea-column:has(.ea-column-name:text-is("%s"))' % (ROOT, name))
    assert column.count() == 1 and "new role" in column.inner_text()
    _box(page, importer, name, field="imported_roles").check()
    # The question, then the note of who the save reaches (item 205): only the existing role is
    # counted, the new one holds nobody yet.
    assert _save(page) == ("Create 1 new role(s) and apply 1 change(s) to 1 role(s)?\n\n"
                           'Takes effect immediately for the users holding these roles directly: "%s" (0 users).'
                           % importer)
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == \
        "Created 1 role(s); updated 1 role(s)."
    assert _as_set(_role(splunk, importer)["imported_roles"]) == {name}


def test_the_cross_discards_a_staged_role_and_the_imports_of_it(roles_page, sandbox):
    page = roles_page
    importer = sandbox.create_role(label="easyadmin_ui_imp2")
    _reload(page)
    name = new_name("easyadmin_ui_discard")
    _stage(page, name)
    _open_tab(page, "Inheritance")
    _box(page, importer, name, field="imported_roles").check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    asked = {}

    def answer(dialog):
        asked["text"] = dialog.message
        dialog.accept()
    page.once("dialog", answer)
    page.locator('%s .ea-discard-role[data-role="%s"]' % (ROOT, name)).click()
    assert asked["text"] == "Discard the new role %s and 1 staged change(s) that import it?" % name
    assert page.locator(ROOT + " th.ea-role-new").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert page.locator(ROOT + " .ea-tab-count").count() == 0


def test_leaving_with_a_staged_role_asks_first(roles_page):
    page = roles_page
    _stage(page, new_name("easyadmin_ui_gone"))
    # A staged role alone is an unsaved change: the browser asks before the page is left.
    seen = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.accept()
    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    assert seen == ["beforeunload"]


def test_discard_changes_removes_every_staged_role(roles_page):
    page = roles_page
    _stage(page, new_name("easyadmin_ui_gone"))
    assert page.locator(ROOT + " th.ea-role-new").count() == 1
    page.locator(ROOT + " .ea-discard").click()
    assert page.locator(ROOT + " th.ea-role-new").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_save_says_when_the_form_still_holds_a_name_that_is_not_staged(roles_page, sandbox):
    page = roles_page
    staged = new_name("easyadmin_ui_kept")
    sandbox.track("role", staged)
    _stage(page, staged)
    page.locator(OPEN).click()
    page.locator(NAME).fill("splktest_not_staged")
    asked = _save(page, accept=False)
    assert asked.startswith("Create 1 new role(s)?")
    assert 'The form for "splktest_not_staged" is still open: it is not staged, so it is not created.' in asked


def test_a_staged_role_stays_when_empty_rows_are_hidden_and_is_left_out_of_the_csv(roles_page, sandbox):
    page = roles_page
    name = new_name("easyadmin_ui_csv")
    _stage(page, name)
    page.locator(ROOT + " input.ea-hide-empty-rows").set_checked(True)
    page.wait_for_function("() => document.querySelector('#easyadmin-roles .ea-table-wrap')"
                           ".getAttribute('data-hide').indexOf('rows') !== -1")
    assert _new_row(page, name).count() == 1          # the row is the change: never hidden
    with page.expect_download() as download:
        page.locator(ROOT + " button.ea-export").click()
    path = download.value.path()
    with open(path, encoding="utf-8") as handle:
        assert name not in handle.read()
    assert "1 unsaved change(s) were left out" in page.locator(ROOT + " .ea-message.ea-info").inner_text()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_staged_row_is_marked_in_both_themes(open_view, sandbox, shot, theme):
    page = open_view(APP, VIEW, theme=theme, ready=READY)
    name = new_name("easyadmin_ui_theme")
    _stage(page, name)
    _draw_palette(page, theme)
    header = _new_row(page, name)
    style = header.evaluate("el => { const s = getComputedStyle(el);"
                            " return {style: s.outlineStyle, colour: s.outlineColor}; }")
    assert style == {"style": "dashed", "colour": CHANGED[theme]}
    badge = header.locator(".ea-badge-new")
    assert badge.inner_text() == "new"                # the mark is text, not colour alone
    shot(page, "role_management-staged-role-" + theme)


def test_a_read_only_user_has_neither_new_role_nor_clone(web, sandbox):
    viewer = sandbox.create_role(label="easyadmin_ui_ro", imported_roles="user", srchIndexesAllowed="main")
    name, password = sandbox.create_user(roles=[viewer], label="easyadmin_ui_ro")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    assert page.locator(OPEN).count() == 0
    assert page.locator(ROOT + " .ea-clone").count() == 0


def test_a_clone_splunk_refuses_for_a_grant_only_user_says_what_it_copied(web, sandbox, shot):
    """Item 194: the refusal a grant-only user meets on the page names the copied hidden attribute."""
    splunk = sandbox.client
    source = sandbox.create_role(label="easyadmin_ui_deny", imported_roles="user", srchIndexesDisallowed="_audit")
    # One capability the grantor holds, so only the hidden deny list can be what Splunk refuses.
    splunk.request("POST", "/services/authorization/roles/%s" % source, {"capabilities": "search"})
    grantor = sandbox.create_role(label="easyadmin_ui_grantor", imported_roles="user",
                                  capabilities="edit_roles_grantable")
    splunk.request("POST", "/services/authorization/roles/%s" % grantor, {"grantable_roles": ["user", source]})
    name, password = sandbox.create_user(roles=[grantor], label="easyadmin_ui_grantor")
    current = splunk.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [grantor])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Grant-only session failed: %s" % exc)
    _show_internal(page)

    clone = source + "_copy"
    sandbox.track("role", clone)
    page.locator('%s .ea-clone[data-role="%s"]' % (ROOT, source)).click()
    page.locator(STAGE).click()
    _save(page)

    error = page.locator(ROOT + " .ea-message.ea-error")
    text = error.inner_text()
    assert error.get_attribute("role") == "alert"
    assert '%s: Not created: Splunk refused to create the clone of "%s".' % (clone, source) in text, text
    # Item 229: the attribute that can be the cause comes first; the values every new role has, after.
    own, _, defaults = text.partition("every new role already has")
    assert "srchIndexesDisallowed=_audit" in own and "queuedSearchQuota" not in own, text
    assert "queuedSearchQuota=0" in defaults and "srchAllowAdvancedCron=1" in defaults, text
    assert "Ask someone with edit_roles to make the clone" in text, text
    assert "Splunk said: " in text, text
    # Refused, not lost: the clone is still staged so it can be discarded or retried.
    assert _new_row(page, clone).count() == 1
    shot(page, "role_management-clone-refused")
    roles = splunk.request("GET", "/services/authorization/roles", {"count": 0})["entry"]
    assert clone not in [entry["name"] for entry in roles]


def test_a_staged_clone_shows_what_it_inherits_like_its_source(roles_page, sandbox, shot):
    page = roles_page
    # power imports user, so a role that imports power reaches user through it.
    source = sandbox.create_role(label="easyadmin_ui_inh", imported_roles="power")
    _reload(page)
    clone = source + "_copy"
    sandbox.track("role", clone)
    page.locator('%s .ea-clone[data-role="%s"]' % (ROOT, source)).click()
    page.locator(STAGE).click()
    _open_tab(page, "Inheritance")
    cell = _box(page, clone, "user", field="imported_roles").locator("xpath=ancestor::td[1]")
    source_cell = _box(page, source, "user", field="imported_roles").locator("xpath=ancestor::td[1]")
    assert "ea-effective" in _classes(source_cell), "premise: the source's row is shaded"
    assert "ea-effective" in _classes(cell)
    assert cell.get_attribute("title") == source_cell.get_attribute("title")
    # The shaded cell is not a staged tick: only power, which the clone copies, is ticked.
    assert not _box(page, clone, "user", field="imported_roles").is_checked()
    assert _box(page, clone, "power", field="imported_roles").is_checked()
    shot(page, "role_management-staged-clone-inherited")


def test_a_staged_clone_stops_shading_what_an_unticked_import_gave(roles_page, sandbox, shot):
    """The clone's shading follows the imports staged for it, not its source's (item 230)."""
    page = roles_page
    source = sandbox.create_role(label="easyadmin_ui_inh2", imported_roles="power")
    _reload(page)
    clone = source + "_copy"
    sandbox.track("role", clone)
    page.locator('%s .ea-clone[data-role="%s"]' % (ROOT, source)).click()
    page.locator(STAGE).click()
    _open_tab(page, "Inheritance")
    cell = _box(page, clone, "user", field="imported_roles").locator("xpath=ancestor::td[1]")
    source_cell = _box(page, source, "user", field="imported_roles").locator("xpath=ancestor::td[1]")
    assert "ea-effective" in _classes(cell), "premise: the clone is shaded through power"
    _box(page, clone, "power", field="imported_roles").uncheck()
    assert "ea-effective" not in _classes(cell)
    assert not cell.get_attribute("title")
    assert "ea-effective" in _classes(source_cell), "the source keeps what it inherits"
    shot(page, "role_management-staged-clone-import-unticked")
