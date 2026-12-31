"""UI tests for easyadmin's user management page, in a real browser.

The live tests prove the endpoint and the handler's writes; these prove what
only a browser shows: the grid and table render, staged changes are outlined
and counted, the save confirmation says what it will do (and warns about the
signed-in user's own roles), and a save lands in splunkd.

Every change lands on users and roles created through ``sandbox`` (named
``splktest_*``), which are deleted after each test; never on the owner's
account. The own-account test signs in as a throwaway user that holds the
``admin`` role, so the page's own-roles warning is seen without any risk to
the owner. Rows are found by their name cell with ``:text-is()`` or by the
app's own data attributes, never by a substring of the row's text (sandbox
names share prefixes).
"""

import json
import re

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.rest import SplunkError
from splk.sandbox import write_user_prefs
from easyadmin_ui_scan import assert_accessible

APP = "easyadmin"
VIEW = "user_management"
ROOT = "#easyadmin-users"
# The grid exists only once the model has loaded and rendered.
READY = ROOT + " table.ea-table"
ENDPOINT = "/splunkd/__raw/services/easyadmin/users?output_mode=json"


# ------------------------------------------------------------------ helpers

def _box(page, user, role):
    """The role checkbox for one user (the app's own data attributes)."""
    return page.locator('%s input[data-user="%s"][data-item="%s"]' % (ROOT, user, role))


def _input(page, user, field):
    return page.locator('%s .ea-setting-input[data-user="%s"][data-field="%s"]' % (ROOT, user, field))


def _action(page, user, action):
    return page.locator('%s input.ea-action[data-user="%s"][data-action="%s"]' % (ROOT, user, action))


def _name_cell(page, user):
    return page.locator('%s th.ea-user .ea-user-name:text-is("%s")' % (ROOT, user))


def _cell(locator):
    """The table cell around an input, which carries ea-changed / ea-effective."""
    return locator.locator("xpath=ancestor::td[1]")


def _classes(locator):
    return (locator.get_attribute("class") or "").split()


def _open_help(page):
    """Open "How this page works" (closed at first) unless it is already open."""
    if page.locator(ROOT + " details.ea-help[open]").count() == 0:
        page.locator(ROOT + " .ea-help summary").click()
    page.locator(ROOT + " details.ea-help[open]").wait_for()


def _open_tab(page, label):
    page.locator(ROOT + " .ea-tab:text-is('%s')" % label).click()
    page.wait_for_selector(READY)


def _review_text(page):
    """What the Review changes panel says: its summary, then each note, as the old confirmation did."""
    summary = page.locator(ROOT + " .ea-review-summary").inner_text()
    notes = page.locator(ROOT + " .ea-review-note").all_inner_texts()
    return "\n\n".join([summary] + notes)


def _save(page, accept=True):
    """Click Save; read the review; Apply (or Keep editing). Returns the review's text."""
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_selector(ROOT + " .ea-review")
    message = _review_text(page)
    if not accept:
        page.locator(ROOT + " .ea-review-keep").click()
        page.locator(ROOT + " .ea-review").wait_for(state="detached")
        return message
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    # The message shows while the old model is still drawn; wait for the
    # reload ("Working...") to finish so the new model is what is on show.
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    return message


def _content(splunk, user):
    return splunk.request("GET", "/services/authentication/users/%s" % user)["entry"][0]["content"]


def _roles(splunk, user):
    value = _content(splunk, user).get("roles")
    return set(value) if isinstance(value, list) else {value} if value else set()


@pytest.fixture
def splunk(sandbox):
    """The admin REST client the sandbox uses: what was really written, read from splunkd."""
    return sandbox.client


@pytest.fixture
def role(sandbox):
    return sandbox.create_role(label="easyadmin_uui", imported_roles="user")


@pytest.fixture
def user(sandbox):
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uui")
    return name


@pytest.fixture
def users_page(open_view, user, role):
    # Both exist before the page loads, or the grid would not have the role's column.
    return open_view(APP, VIEW, ready=READY)


def _theme_preference(web, page):
    """The theme the page should be in for the signed-in user ("light", "dark" or None).

    Read inside the page, as the browser's own session, the way the page's
    script does it: current-context for the name, then that user's user-prefs.
    The rule is the page's: a saved light or dark, the browser's setting for
    "system default", and otherwise none.
    """
    stored = page.evaluate(
        """async () => {
            const get = async (url) => {
                const response = await fetch(url, {credentials: "same-origin",
                                                   headers: {"X-Requested-With": "XMLHttpRequest"}});
                if (!response.ok) { throw new Error("HTTP " + response.status + " from " + url); }
                return (await response.json()).entry[0].content;
            };
            const base = "/splunkd/__raw";
            const user = (await get(base + "/services/authentication/current-context?output_mode=json")).username;
            return (await get(base + "/servicesNS/" + encodeURIComponent(user)
                              + "/user-prefs/data/user-prefs/general?output_mode=json")).theme;
        }"""
    )
    if stored == "default_system_theme":
        dark = page.evaluate("() => window.matchMedia('(prefers-color-scheme: dark)').matches")
        return "dark" if dark else "light"
    return stored if stored in ("light", "dark") else None


# ---------------------------------------------------------------- rendering

def test_user_grid_renders(open_view, shot, page_log, user, role):
    """The page loads the user model and draws one row per user and one column per role."""
    page = open_view(APP, VIEW, ready=READY)
    shot(page, "user_management")
    assert _name_cell(page, user).count() == 1
    assert _box(page, user, "user").is_checked()
    assert not _box(page, user, role).is_checked()
    labels = [t.strip() for t in page.locator(ROOT + " .ea-tab").all_inner_texts()]
    assert labels == ["Roles", "Settings"]
    assert page_log(page).page_errors == []


def test_the_settings_tab_has_a_row_per_user_and_the_documented_columns(users_page, user, shot):
    page = users_page
    _open_tab(page, "Settings")
    shot(page, "user_management-settings")
    heads = [t.strip().split("\n")[0] for t in page.locator(ROOT + " thead th").all_inner_texts()]
    assert heads == ["", "User", "Full name", "Email", "Time zone", "Default app",
                     "Last sign-in", "Locked out", "Next sign-in"]
    assert _input(page, user, "realname").count() == 1
    assert _input(page, user, "defaultApp").evaluate("e => e.tagName") == "SELECT"
    # Nobody is locked out, so there is no Unlock box on this row.
    assert _action(page, user, "unlock").count() == 0


def test_a_role_inherited_through_another_is_shaded_with_its_reason(sandbox, open_view, shot):
    """The reason names the role that imports the shaded one: a role the user holds, or one further up
    with the held role it comes through and how many more import it too."""
    # splunkd keeps imports in name order, and the label is the start of a sandbox role's name.
    inner = sandbox.create_role(label="easyadmin_uuia", imported_roles="user")
    outer = sandbox.create_role(label="easyadmin_uuib", imported_roles=inner)
    side = sandbox.create_role(label="easyadmin_uuid", imported_roles="user")
    second = sandbox.create_role(label="easyadmin_uuic", imported_roles=side)
    name, _password = sandbox.create_user(roles=[second, outer], label="easyadmin_uui")
    page = open_view(APP, VIEW, ready=READY)
    routed = "Inherited from imported role %s (through %s) and 1 other" % (inner, outer)
    for role, why in ((inner, "Inherited from role %s" % outer), ("user", routed)):
        box = _box(page, name, role)
        cell = _cell(box)
        assert "ea-effective" in _classes(cell), role
        assert cell.get_attribute("title") == why
        assert not box.is_checked()
        # A screen reader hears the same words on the box, from a hidden span inside the grid's scroll box.
        expect(box).to_have_accessible_description(why)
        box.focus()
        expect(page.locator(ROOT + " .ea-cell-reason-why")).to_have_text(why)
    hidden = cell.locator(".ea-cell-why")
    assert hidden.bounding_box()["width"] <= 1
    assert "ea-table-wrap" in hidden.evaluate("node => node.offsetParent.className")
    for theme in ("light", "dark"):
        page.evaluate("([root, dark]) => document.querySelector(root).classList.toggle('ea-dark', dark)",
                      [ROOT, theme == "dark"])
        page.mouse.move(0, 0)
        shot(page, "user_management-inherited-reason-%s" % theme)
        assert_accessible(page, APP, VIEW, "inherited-reason-%s" % theme)


def _shaded(page, user, role, why):
    """The box's cell is shaded and says ``why`` on hover and to a screen reader; None: not shaded."""
    box = _box(page, user, role)
    if why is None:
        expect(_cell(box)).not_to_have_class(re.compile(r"\bea-effective\b"))
        expect(_cell(box)).not_to_have_attribute("title", re.compile("^Inherited"))
        return
    expect(_cell(box)).to_have_class(re.compile(r"\bea-effective\b"))
    expect(_cell(box)).to_have_attribute("title", why)
    expect(box).to_have_accessible_description(why)


def test_the_shading_follows_unsaved_ticks_and_is_what_splunk_gives_after_save(splunk, sandbox, open_view, shot):
    """Item 479: before a save, the grid shades what each user will have after it, in the server's words."""
    middle = sandbox.create_role(label="easyadmin_uuma", imported_roles="user")
    top = sandbox.create_role(label="easyadmin_uumb", imported_roles=middle)
    moved, _password = sandbox.create_user(roles=[top], label="easyadmin_uumc")
    kept, _password = sandbox.create_user(roles=[top, middle], label="easyadmin_uumd")
    assert _roles(splunk, kept) == {top, middle}, "premise: splunkd keeps a role another held one imports"
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .ea-filter").fill("splktest_easyadminuum")   # a sandbox name drops the label's "_"
    expect(page.locator(ROOT + " table.ea-table tbody tr")).to_have_count(2)
    from_top, from_middle = "Inherited from role %s" % top, "Inherited from role %s" % middle
    _shaded(page, moved, middle, from_top)
    _shaded(page, moved, "user", "Inherited from imported role %s (through %s)" % (middle, top))

    # A tick by the keyboard: the box with focus stops being called inherited, and the line goes with it.
    _box(page, moved, middle).focus()
    line = page.locator(ROOT + " .ea-cell-reason-why")
    expect(line).to_have_text(from_top)
    page.keyboard.press("Space")
    expect(_box(page, moved, middle)).to_be_checked()
    _shaded(page, moved, middle, None)
    expect(line).to_have_count(0)
    expect(_box(page, moved, middle)).to_have_accessible_description("")
    _shaded(page, moved, "user", from_middle)
    # The role that gave the others is unticked: what is left comes through the one just ticked.
    _box(page, moved, top).uncheck()
    _shaded(page, moved, top, None)
    _shaded(page, moved, "user", from_middle)
    # Unticked, and another held role still brings it: shaded and outlined together.
    _box(page, kept, middle).uncheck()
    _shaded(page, kept, middle, from_top)
    assert "ea-changed" in _classes(_cell(_box(page, kept, middle)))
    _box(page, kept, middle).focus()
    expect(line).to_have_text(from_top)
    for theme in ("light", "dark"):
        page.evaluate("([root, dark]) => document.querySelector(root).classList.toggle('ea-dark', dark)",
                      [ROOT, theme == "dark"])
        page.mouse.move(0, 0)
        shot(page, "user_management-unsaved-shading-%s" % theme)
        assert_accessible(page, APP, VIEW, "unsaved-shading-%s" % theme)

    _save(page)
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_text("Updated 2 user(s).")
    assert _roles(splunk, moved) == {middle}
    assert _roles(splunk, kept) == {top}
    # The same shading, now from the server.
    _shaded(page, moved, top, None)
    _shaded(page, moved, "user", from_middle)
    _shaded(page, kept, middle, from_top)
    _shaded(page, kept, "user", "Inherited from imported role %s (through %s)" % (middle, top))


# ----------------------------------------------------------------- staging

def test_ticking_marks_the_cell_counts_it_and_saves(splunk, users_page, user, role, shot):
    page = users_page
    box = _box(page, user, role)
    assert page.locator(ROOT + " .ea-save").is_disabled()
    box.check()
    shot(page, "user_management-pending")
    assert "ea-changed" in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-tab-active .ea-tab-count").inner_text() == "1"
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"

    prompt = _save(page)
    assert prompt == "Apply 1 change(s) to 1 user(s)?"  # and no own-account warning
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Updated 1 user(s)."
    assert _roles(splunk, user) == {"user", role}
    assert _box(page, user, role).is_checked()
    assert page.locator(ROOT + " .ea-save").is_disabled()  # nothing left staged


def test_flipping_a_cell_back_leaves_nothing_to_save(users_page, user, role):
    page = users_page
    box = _box(page, user, role)
    box.check()
    box.uncheck()
    assert "ea-changed" not in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_discard_drops_every_staged_change(splunk, users_page, user, role):
    page = users_page
    _box(page, user, role).check()
    _open_tab(page, "Settings")
    _input(page, user, "realname").fill("Someone")
    _input(page, user, "realname").blur()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"
    page.locator(ROOT + " .ea-discard").click()
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert _input(page, user, "realname").input_value() == ""
    assert _roles(splunk, user) == {"user"}


def test_the_last_role_cannot_be_unticked(users_page, user, role):
    page = users_page
    only = _box(page, user, "user")
    assert only.is_checked() and only.is_disabled()
    assert "at least one role" in (_cell(only).get_attribute("title") or "")
    # With a second role ticked, either can be unticked again.
    _box(page, user, role).check()
    assert not only.is_disabled()
    _box(page, user, role).uncheck()
    assert only.is_disabled()


# ------------------------------------------------- tick boxes in the headers

def _column_box(page, role):
    """The tick-all box in a role's column header, by the role's exact name."""
    return page.locator('%s th.ea-column:has(.ea-column-name:text-is("%s")) .ea-select-column'
                        % (ROOT, role))


def _row_box(page, user):
    """The tick-all box in a user's row header, by the user's exact name."""
    return page.locator('%s th.ea-user:has(.ea-user-name:text-is("%s")) .ea-select-row' % (ROOT, user))


def _indeterminate(locator):
    return locator.evaluate("el => el.indeterminate")


def _filter_users(page, text):
    page.locator(ROOT + " .ea-filter").fill(text)
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, text))


def _prefix(name):
    """The part of a sandbox name shared by users made with one label."""
    return name.rsplit("_", 1)[0] + "_"


def _info_lines(page):
    return [t.strip() for t in page.locator(ROOT + " .ea-messages .ea-message.ea-info div").all_inner_texts()]


def test_a_role_column_box_ticks_the_role_for_every_user_shown_and_saves(sandbox, open_view, role, splunk):
    first, _p1 = sandbox.create_user(roles=["user"], label="easyadmin_uui_ca")
    second, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_uui_ca")
    page = open_view(APP, VIEW, ready=READY)
    _filter_users(page, _prefix(first))
    box = _column_box(page, role)
    assert box.count() == 1
    box.click()
    assert _box(page, first, role).is_checked() and _box(page, second, role).is_checked()
    assert box.is_checked() and not _indeterminate(box)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"
    _save(page)
    assert _roles(splunk, first) == {"user", role}
    assert _roles(splunk, second) == {"user", role}


def test_unticking_a_role_column_keeps_each_users_last_role(sandbox, open_view, role):
    first, _p1 = sandbox.create_user(roles=["user", role], label="easyadmin_uui_cb")
    second, _p2 = sandbox.create_user(roles=[role], label="easyadmin_uui_cb")
    page = open_view(APP, VIEW, ready=READY)
    _filter_users(page, _prefix(first))
    box = _column_box(page, role)
    assert box.count() == 1
    assert box.is_checked()
    box.click()
    assert not _box(page, first, role).is_checked()
    assert _box(page, second, role).is_checked() and _box(page, second, role).is_disabled()
    assert _indeterminate(box)
    assert _info_lines(page) == ["1 user(s) kept %s: a user must keep at least one role." % role]
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    # Ticking the column again keeps nothing back, so the old note goes.
    box.click()
    assert _box(page, first, role).is_checked()
    assert _info_lines(page) == []


def test_a_user_row_box_ticks_every_role_and_unticking_keeps_the_role_held(users_page, user):
    page = users_page
    box = _row_box(page, user)
    assert box.count() == 1
    columns = page.locator(ROOT + " th.ea-column").count()
    assert columns > 1
    box.click()
    assert box.is_checked() and not _indeterminate(box)
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save %d change(s)" % (columns - 1)
    box.click()
    assert _box(page, user, "user").is_checked() and _box(page, user, "user").is_disabled()
    assert page.locator('%s input[data-user="%s"]:checked' % (ROOT, user)).count() == 1
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert _info_lines(page) == ["%s keeps user: a user must keep at least one role." % user]
    # Not saved: ticking every role would grant admin to a throwaway user for nothing.


# -------------------------------------------------------- own account

def test_changing_your_own_roles_warns_and_is_still_allowed(splunk, sandbox, web, role, shot):
    """Owner's decision on #68: allowed, with a warning naming the signed-in account.

    The signed-in user here is a throwaway holding admin, never the owner's account.
    """
    name, password = sandbox.create_user(roles=["admin", role], label="easyadmin_uui_self")
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)

    assert page.locator(ROOT + " .ea-you").count() == 1
    assert "ea-changed" not in _classes(_cell(_box(page, name, role)))
    _box(page, name, role).uncheck()
    shot(page, "user_management-own-account")

    # Dismissed: the warning is shown and nothing is written.
    prompt = _save(page, accept=False)
    assert prompt.startswith("Apply 1 change(s) to 1 user(s)?")
    assert "your own account" in prompt and name in prompt
    assert _roles(splunk, name) == {"admin", role}

    # Accepted: the change goes through.
    _save(page)
    assert _roles(splunk, name) == {"admin"}


# ----------------------------------------------------------- settings

def test_settings_are_edited_in_the_table_and_saved_together(splunk, users_page, user, shot):
    page = users_page
    _open_tab(page, "Settings")
    _input(page, user, "realname").fill("Test Person")
    _input(page, user, "realname").blur()
    _input(page, user, "tz").fill("Australia/Sydney")
    _input(page, user, "tz").blur()
    _input(page, user, "defaultApp").select_option("search")
    shot(page, "user_management-settings-pending")
    assert "ea-changed" in _classes(_cell(_input(page, user, "tz")))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 3 change(s)"

    assert _save(page) == "Apply 3 change(s) to 1 user(s)?"
    content = _content(splunk, user)
    assert (content["realname"], content["tz"], content["defaultApp"]) == (
        "Test Person", "Australia/Sydney", "search")
    assert _input(page, user, "realname").input_value() == "Test Person"


def test_a_refused_setting_stays_staged_with_its_error(splunk, users_page, user):
    """A value the page does not check but the app refuses (a tab in a name) comes back as a
    per-request error."""
    page = users_page
    _open_tab(page, "Settings")
    before = _content(splunk, user).get("realname")
    _input(page, user, "realname").fill("A\tB")
    _input(page, user, "realname").blur()
    expect(_input(page, user, "realname")).to_have_value("A\tB")  # the premise: the field keeps a tab
    _save(page)
    error = page.locator(ROOT + " .ea-message.ea-error").inner_text()
    assert "control character" in error and user in error  # names the user, not "Change 1"
    assert page.locator(ROOT + " .ea-message.ea-error").get_attribute("role") == "alert"
    assert _content(splunk, user).get("realname") == before
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


def test_unlock_is_offered_only_on_a_locked_out_row(splunk, sandbox, open_view, shot):
    locked, password = sandbox.create_user(roles=["user"], label="easyadmin_uui_lk")
    fine, _fine_password = sandbox.create_user(roles=["user"], label="easyadmin_uui_ok")
    for _attempt in range(10):
        try:
            splunk.as_user(locked, "definitely-wrong-password")
        except SplunkError:
            pass
        if _content(splunk, locked).get("locked-out") is True:
            break
    else:
        pytest.fail("could not lock %s out" % locked)

    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    shot(page, "user_management-locked")
    assert _action(page, locked, "unlock").count() == 1
    assert _action(page, fine, "unlock").count() == 0

    _action(page, locked, "unlock").check()
    assert "ea-changed" in _classes(_cell(_action(page, locked, "unlock")))
    _save(page)
    assert _content(splunk, locked).get("locked-out") is False
    assert _action(page, locked, "unlock").count() == 0
    splunk.as_user(locked, password)  # signs in again


def test_requiring_a_new_password_is_staged_and_saved(splunk, sandbox, open_view):
    name, password = sandbox.create_user(roles=["user"], label="easyadmin_uui_pw")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _action(page, name, "force_password_change").check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    _save(page)
    # Splunk does not report it, so the box is clear again, but the sign-in asks.
    assert not _action(page, name, "force_password_change").is_checked()
    with pytest.raises(SplunkError) as error:
        splunk.as_user(name, password)
    assert "change your password" in str(error.value)


def test_reload_keeps_what_is_staged(users_page, user, role):
    page = users_page
    _box(page, user, role).check()
    page.locator(ROOT + " .ea-toolbar button:text-is('Reload')").click()
    page.wait_for_selector(READY)
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    assert _box(page, user, role).is_checked()
    assert "ea-changed" in _classes(_cell(_box(page, user, role)))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


def test_a_setting_changed_elsewhere_after_staging_is_dropped_with_a_message(splunk, users_page, user):
    page = users_page
    _open_tab(page, "Settings")
    _input(page, user, "realname").fill("Mine")
    _input(page, user, "realname").blur()
    splunk.request("POST", "/services/authentication/users/%s" % user, {"realname": "Theirs"})
    _save(page)  # refused: Changed elsewhere; the reload then drops the stuck edit
    message = page.locator(ROOT + " .ea-messages").inner_text()
    assert "Changed elsewhere" in message and "dropped" in message
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert _input(page, user, "realname").input_value() == "Theirs"


def test_a_failed_first_load_offers_a_retry(web, page):
    page.route("**/services/easyadmin/users?**", lambda route: route.fulfill(
        status=500, body=json.dumps({"messages": [{"type": "ERROR", "text": "boom"}]}),
        headers={"content-type": "application/json"}))
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .ea-retry")
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    assert "boom" in page.locator(ROOT + " .ea-message.ea-error").inner_text()
    page.unroute("**/services/easyadmin/users?**")
    page.locator(ROOT + " .ea-retry").click()
    page.wait_for_selector(READY)


# ---------------------------------------------------------- read-only

def test_a_user_that_signs_in_elsewhere_is_listed_read_only_with_a_sign_in_tag(page, web, user, role, shot):
    """No LDAP or SAML on the dev target, so the model is stubbed to report one as such.

    This proves the page's handling of the model's ``editable`` and ``reason``; what the
    real ``type`` values are is not observed (see the README).
    """
    reason = "Signed in through LDAP: roles come from its group mappings, so change them there."

    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["users"]:
            if row["name"] == user:
                row.update({"type": "LDAP", "editable": False, "reason": reason})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    shot(page, "user_management-read-only-user")
    assert _box(page, user, "user").is_disabled()
    assert _box(page, user, "user").is_checked()
    assert _row_box(page, user).is_disabled()
    # A column box leaves a read-only user's cells alone.
    _column_box(page, role).click()
    assert not _box(page, user, role).is_checked()
    assert "ea-changed" not in _classes(_cell(_box(page, user, role)))
    header = page.locator(ROOT + ' th.ea-user:has(.ea-user-name:text-is("%s"))' % user)
    # The sentence is no longer drawn as a line: the sign-in type is a tag and the
    # reason is its hover text (and read by screen readers).
    assert header.locator(".ea-reason").count() == 0
    assert header.locator(".ea-signin").inner_text() == "LDAP"
    assert header.locator(".ea-signin").get_attribute("title") == reason
    assert header.locator(".ea-sr-only").text_content() == reason
    assert header.locator(".ea-readonly").inner_text() == "read-only"
    assert header.locator(".ea-readonly").get_attribute("title") == reason
    # The key shows a read-only sample; the full sentence is in "How this page works".
    assert "Read-only: managed elsewhere" in page.locator(ROOT + " .ea-key").inner_text()
    _open_help(page)
    assert ("is read-only and tagged with how it signs in (such as SAML); hover the tag for why."
            in page.locator(ROOT + " .ea-legend").inner_text())
    _open_tab(page, "Settings")
    for field in ("realname", "email", "tz", "defaultApp"):
        assert _input(page, user, field).is_disabled()
    assert _action(page, user, "force_password_change").is_disabled()


def test_hide_read_only_users_on_both_tabs(page, web, user, shot):
    """The box hides the users tagged read-only, on both tabs, and says how many.

    No LDAP or SAML on the dev target, so the model is stubbed (render-only, nothing is saved):
    the sandbox user is reported as a SAML user, which the page tags read-only.
    """
    reason = "Signed in through SAML: roles come from its group mappings, so change them there."

    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["users"]:
            if row["name"] == user:
                row.update({"type": "SAML", "editable": False, "reason": reason})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    box = page.locator(ROOT + " label.ea-check:has(input.ea-hide-read-only)")
    assert box.inner_text().strip() == "Hide read-only users"
    assert page.locator(ROOT + " input.ea-hide-read-only").is_checked() is False
    assert user in _user_rows(page)
    _hide(page, "readonly", True)
    assert user not in _user_rows(page)
    assert page.locator(ROOT + " .ea-hidden-note").inner_text().strip() == "Hidden: 1 read-only user(s)."
    shot(page, "user_management-hide-read-only-roles")
    _open_tab(page, "Settings")
    assert page.locator(ROOT + " input.ea-hide-read-only").is_checked()
    assert user not in _user_rows(page)
    assert page.locator(ROOT + ' .ea-table-wrap').get_attribute("data-hide") == "readonly"
    shot(page, "user_management-hide-read-only-settings")
    _hide(page, "readonly", False)
    assert user in _user_rows(page)
    assert page.locator(ROOT + " .ea-hidden-note").inner_text().strip() == ""


def test_user_badges_sit_under_the_name_inside_the_cell(page, web, user, shot):
    """The marks go on a line below the name, so a long name cannot push them past the grid.

    The model is stubbed (render-only, nothing is saved): the sandbox user is read-only with
    type SAML, and a copy of it with a long name that has no spaces is added. The signed-in
    account carries the "you" mark without any stubbing.
    """
    long_name = "splktest_" + "a_really_quite_long_username_" * 2

    def handle(route):
        response = route.fetch()
        document = response.json()
        copy = None
        for row in document["users"]:
            if row["name"] == user:
                row.update({"type": "SAML", "editable": False, "reason": "Signed in through SAML."})
                copy = dict(row, name=long_name)
        assert copy is not None, "the sandbox user is not in the model"
        document["users"].append(copy)
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))

    def check(tab):
        cells = [page.locator(ROOT + " th.ea-user:has(.ea-you)"),
                 page.locator(ROOT + ' th.ea-user:has(.ea-user-name:text-is("%s"))' % user),
                 page.locator(ROOT + ' th.ea-user:has(.ea-user-name:text-is("%s"))' % long_name)]
        for cell in cells:
            assert cell.count() == 1, tab
            cell_box = cell.bounding_box()
            name_box = cell.locator(".ea-user-name").bounding_box()
            assert name_box["x"] + name_box["width"] <= cell_box["x"] + cell_box["width"] + 1, \
                "%s: the name leaves the cell" % tab
            badges = cell.locator(".ea-badge")
            assert badges.count() >= 1, tab
            for index in range(badges.count()):
                box = badges.nth(index).bounding_box()
                assert box["y"] >= name_box["y"] + name_box["height"] - 1, \
                    "%s: a badge is not below the name" % tab
                assert box["x"] >= cell_box["x"] - 1, "%s: a badge leaves the cell on the left" % tab
                assert box["x"] + box["width"] <= cell_box["x"] + cell_box["width"] + 1, \
                    "%s: a badge leaves the cell on the right" % tab
            assert cell.evaluate("el => el.scrollWidth <= el.clientWidth"), "%s: the cell scrolls" % tab
            # The cell must not simply grow to fit a long name: its own max-width is 280px.
            assert cell_box["width"] <= 310, "%s: the cell is %dpx wide" % (tab, cell_box["width"])

    check("Roles")
    shot(page, "user_management-badges-roles")
    _open_tab(page, "Settings")
    check("Settings")
    shot(page, "user_management-badges-settings")


def test_the_settings_columns_do_not_squeeze_user_names(page, web, user, shot):
    """A short name stays on one line and a long one wraps inside a column that keeps its width.

    The model is stubbed (render-only, nothing is saved): copies of the sandbox user give a short
    and a long name, and copies of a role make the Roles grid wide enough to squeeze it too.
    """
    long_name = "splktest_" + "a_really_quite_long_username_" * 2

    def handle(route):
        response = route.fetch()
        document = response.json()
        row = next(r for r in document["users"] if r["name"] == user)
        names = {r["name"] for r in document["users"]}
        document["users"] += [dict(row, name=n) for n in ("admin", long_name) if n not in names]
        role = document["roles"][0]
        document["roles"] += [dict(role, name="splktest_filler_%02d" % i, imported_roles=[])
                              for i in range(60)]
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    page.set_viewport_size({"width": 1280, "height": 800})
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))

    def lines(name):
        # One client rectangle for each line the name's text is drawn on.
        return _name_cell(page, name).evaluate(
            "el => { const r = document.createRange(); r.selectNodeContents(el); return r.getClientRects().length; }")

    def check(tab):
        for name in ("admin", long_name):
            cell = page.locator(ROOT + ' th.ea-user:has(.ea-user-name:text-is("%s"))' % name)
            expect(cell).to_have_count(1)
            width = cell.bounding_box()["width"]
            assert 180 <= width <= 310, "%s: the cell of %s is %dpx wide" % (tab, name, width)
            assert cell.evaluate("el => el.scrollWidth <= el.clientWidth"), "%s: %s overflows" % (tab, name)
        assert lines("admin") == 1, "%s: a short name is broken" % tab
        assert lines(long_name) > 1, "%s: the long name does not wrap" % tab
        expect(_name_cell(page, long_name)).to_have_attribute("title", "Show the effective access of " + long_name)

    check("Roles")
    _open_tab(page, "Settings")
    shot(page, "user_management-settings-long-names")
    check("Settings")


def test_a_user_without_edit_user_sees_the_page_read_only(sandbox, web, shot):
    viewer_role = sandbox.create_role(label="easyadmin_uui_ro", imported_roles="user")
    name, password = sandbox.create_user(roles=[viewer_role], label="easyadmin_uui_ro")
    # The app is visible to admin and sc_admin only; open it to this role.
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer_role])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    shot(page, "user_management-read-only")
    info = page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert "Read-only: your account does not hold the edit_user capability" in info
    assert page.locator(ROOT + " .ea-save").count() == 0
    _open_tab(page, "Settings")
    assert page.locator(ROOT + " .ea-select-user, " + ROOT + " .ea-select-all").count() == 0
    assert page.locator(ROOT + " thead th").first.inner_text().strip() == "User"
    _open_tab(page, "Roles")
    # Every row is read-only without edit_user, so the box would only empty the page.
    assert page.locator(ROOT + " .ea-hide-read-only").count() == 0
    assert _box(page, name, viewer_role).is_disabled()
    assert page.locator(ROOT + " .ea-select-column").first.is_disabled()
    assert page.locator(ROOT + " .ea-select-row").first.is_disabled()


def test_a_user_without_edit_user_can_read_their_theme_preference(sandbox, web):
    """The page reads the theme from the user's own prefs, so no extra rights are needed.

    A refused read would leave such a user in whichever theme Splunk drew.
    """
    viewer_role = sandbox.create_role(label="easyadmin_uui_pref", imported_roles="user")
    name, password = sandbox.create_user(roles=[viewer_role], label="easyadmin_uui_pref")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer_role])
    statuses = []
    try:
        page = web.new_user_page(name, password)
        # Splunk Web reads the same endpoint for itself, so this sees more than the
        # page's own request; what matters is that none of them is refused.
        own = "/servicesNS/%s/user-prefs/data/user-prefs/general" % name
        page.on("response", lambda r: statuses.append(r.status)
                if r.url.split("?")[0].endswith(own) else None)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    assert statuses and set(statuses) == {200}, "preference requests answered %r" % statuses


# ------------------------------------------------------------- filter

def test_the_filter_narrows_the_rows_after_a_pause(sandbox, open_view):
    first, _p1 = sandbox.create_user(roles=["user"], label="easyadmin_uui_fa")
    second, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_uui_fb")
    page = open_view(APP, VIEW, ready=READY)
    assert _name_cell(page, first).count() == 1 and _name_cell(page, second).count() == 1
    page.locator(ROOT + " .ea-filter").fill(first)
    # The grid is redrawn after a pause in typing and names the filter it was drawn with.
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, first))
    assert _name_cell(page, first).count() == 1
    assert _name_cell(page, second).count() == 0
    page.locator(ROOT + " .ea-filter").fill("no-such-user-anywhere")
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-filter="no-such-user-anywhere"]')
    assert page.locator(ROOT + " .ea-empty").inner_text() == 'No users match "no-such-user-anywhere".'


# ------------------------------------------------------------- hide boxes (item 132)

def _hide(page, which, on):
    """Set a hide box ("rows", "columns" or "readonly") and wait for the redraw it causes."""
    cls = {"rows": "ea-hide-empty-rows", "columns": "ea-hide-empty-columns",
           "readonly": "ea-hide-read-only"}[which]
    page.locator("%s input.%s" % (ROOT, cls)).set_checked(on)
    page.wait_for_function(
        """() => {
            const root = document.querySelector('#easyadmin-users');
            const names = [['rows', '.ea-hide-empty-rows'], ['columns', '.ea-hide-empty-columns'],
                           ['readonly', '.ea-hide-read-only']];
            const want = names.filter(n => { const box = root.querySelector('input' + n[1]); return box && box.checked; })
                              .map(n => n[0]).join(',');
            return root.querySelector('.ea-table-wrap').getAttribute('data-hide') === want;
        }""")


def _filter_users(page, text):
    page.locator(ROOT + " .ea-filter").fill(text)
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, text))


def _role_columns(page):
    return [n.strip() for n in page.locator(ROOT + " .ea-column-name").all_inner_texts()]


def _user_rows(page):
    return [n.strip() for n in page.locator(ROOT + " .ea-user-name").all_inner_texts()]


def test_hide_columns_with_no_ticks_shows_only_roles_held_by_users_shown(sandbox, open_view, shot):
    """Filtered to one user, only the roles that user holds stay as columns."""
    held = sandbox.create_role(label="easyadmin_uhc", imported_roles="user")
    name, _password = sandbox.create_user(roles=[held], label="easyadmin_uhc")
    page = open_view(APP, VIEW, ready=READY)
    assert page.locator(ROOT + " input.ea-hide-empty-columns").is_checked() is False
    assert page.locator(ROOT + " label.ea-check:has(input.ea-hide-empty-columns)").inner_text().strip() \
        == "Hide columns with no ticks"
    all_roles = _role_columns(page)
    assert held in all_roles and len(all_roles) > 2
    _filter_users(page, name)

    _hide(page, "columns", True)
    assert _role_columns(page) == [held]
    assert page.locator(ROOT + " .ea-hidden-note").inner_text().strip() \
        == "Hidden: %d role column(s) with no ticks." % (len(all_roles) - 1)
    shot(page, "users-hide-columns")

    _hide(page, "columns", False)
    assert set(all_roles) <= set(_role_columns(page))
    assert page.locator(ROOT + " .ea-hidden-note").inner_text().strip() == ""


def test_hide_rows_with_no_ticks_on_users(sandbox, open_view):
    """The two boxes are on the Roles tab only, and a user with a role shown stays.

    Item 279 added Hide read-only users to both tabs, so the Settings tab now has one box (and
    its row is shown) and the Roles tab has three: this is an intended change of behaviour.
    """
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uhr")
    page = open_view(APP, VIEW, ready=READY)
    assert page.locator(ROOT + " input.ea-hide-empty-rows").count() == 1
    _filter_users(page, name)
    _hide(page, "rows", True)
    assert _user_rows(page) == [name]
    _open_tab(page, "Settings")
    # The Settings tab has only Hide read-only users, so its row is shown with that one box.
    assert page.locator(ROOT + " .ea-view-options input").count() == 1
    assert page.locator(ROOT + " .ea-view-options input.ea-hide-read-only").count() == 1
    expect(page.locator(ROOT + " .ea-view-options")).to_be_visible()
    _open_tab(page, "Roles")
    assert page.locator(ROOT + " .ea-view-options input").count() == 3
    expect(page.locator(ROOT + " .ea-view-options")).to_be_visible()


def test_a_staged_change_keeps_its_user_and_role_on_show(sandbox, open_view):
    """A role ticked for a user stays as a column while the change is unsaved."""
    other = sandbox.create_role(label="easyadmin_uhs", imported_roles="user")
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_uhs")
    page = open_view(APP, VIEW, ready=READY)
    _filter_users(page, name)
    _box(page, name, other).check()
    _hide(page, "columns", True)
    assert set(_role_columns(page)) == {"user", other}
    _box(page, name, other).uncheck()
    _hide(page, "columns", False)
    _hide(page, "columns", True)
    assert _role_columns(page) == ["user"]
    assert page.locator(ROOT + " .ea-save").is_disabled()


def test_the_column_box_follows_the_column_after_hiding(sandbox, open_view):
    """data-col-index indexes the drawn columns, so the box ticks the role it sits over."""
    held = sandbox.create_role(label="easyadmin_uhb", imported_roles="user")
    first, _p1 = sandbox.create_user(roles=[held], label="easyadmin_uhb")
    second, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_uhb")
    page = open_view(APP, VIEW, ready=READY)
    prefix = first.rsplit("_", 1)[0] + "_"
    _filter_users(page, prefix)
    _hide(page, "columns", True)
    assert set(_role_columns(page)) == {held, "user"}
    box = page.locator('%s th.ea-column:has(.ea-column-name:text-is("%s")) .ea-select-column' % (ROOT, held))
    box.click()
    assert _box(page, second, held).is_checked()
    assert _box(page, first, held).is_checked()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"


# ------------------------------------------------------------- Filter roles (item 133)

NOTHING = "no-such-role-anywhere"


def _filter_roles(page, text):
    """Fill "Filter roles" and wait for the redraw that carries the text.

    The grid is redrawn after a pause in typing, so right after a fill the old
    grid is still on screen. The attribute is compared in the page: a CSS
    attribute selector breaks on quotes in the text.
    """
    page.locator(ROOT + " input.ea-role-filter").fill(text)
    page.wait_for_function(
        "(text) => { const w = document.querySelector('#easyadmin-users .ea-table-wrap');"
        " return !!w && w.getAttribute('data-role-filter') === text; }", arg=text)


def _has_role_filter(page):
    """Fail fast (not by timeout) when the field does not exist."""
    assert page.locator(ROOT + " input.ea-role-filter").count() == 1


def test_filter_roles_narrows_the_role_columns_after_a_pause(sandbox, open_view, shot):
    first = sandbox.create_role(label="easyadmin_ufr_a", imported_roles="user")
    second = sandbox.create_role(label="easyadmin_ufr_b", imported_roles="user")
    name, _password = sandbox.create_user(roles=[first], label="easyadmin_ufr")
    page = open_view(APP, VIEW, ready=READY)
    _has_role_filter(page)
    field = page.locator(ROOT + " input.ea-role-filter")
    assert field.get_attribute("aria-label") == "Filter roles"
    assert field.get_attribute("placeholder") == "Filter roles"
    assert page.locator(ROOT + " input.ea-filter").get_attribute("title")
    before_users = _user_rows(page)
    assert {first, second} <= set(_role_columns(page))

    _filter_roles(page, first)
    assert _role_columns(page) == [first]
    assert _user_rows(page) == before_users
    shot(page, "users-filter-roles")

    _filter_roles(page, first.upper())
    assert _role_columns(page) == [first]

    _filter_roles(page, NOTHING)
    assert page.locator(ROOT + " .ea-empty").inner_text() == 'No roles match "%s".' % NOTHING

    _filter_roles(page, first)
    _open_tab(page, "Settings")
    assert page.locator(ROOT + " input.ea-role-filter").count() == 0
    _open_tab(page, "Roles")
    assert page.locator(ROOT + " input.ea-role-filter").input_value() == first
    assert _role_columns(page) == [first]
    assert name in _user_rows(page)

    _filter_roles(page, "")
    assert {first, second} <= set(_role_columns(page))


def test_filter_roles_with_hide_rows_lists_who_holds_a_role(sandbox, open_view):
    held = sandbox.create_role(label="easyadmin_ufh", imported_roles="user")
    holder, _p1 = sandbox.create_user(roles=[held], label="easyadmin_ufh_u")
    other, _p2 = sandbox.create_user(roles=["user"], label="easyadmin_ufh_u")
    page = open_view(APP, VIEW, ready=READY)
    _has_role_filter(page)
    # The sandbox strips underscores from a label, so take the shared prefix from the names.
    _filter_users(page, holder.rsplit("_", 1)[0])
    assert set(_user_rows(page)) == {holder, other}
    _filter_roles(page, held)
    _hide(page, "rows", True)
    assert _user_rows(page) == [holder]
    assert page.locator(ROOT + " .ea-hidden-note").inner_text().strip() \
        == "Hidden: 1 user(s) with no ticks."


def test_a_role_hidden_by_filter_roles_still_counts_as_held(sandbox, open_view):
    """The last-role guard counts the roles a user holds, not only the columns drawn."""
    held = sandbox.create_role(label="easyadmin_ufg", imported_roles="user")
    name, _password = sandbox.create_user(roles=["user", held], label="easyadmin_ufg")
    page = open_view(APP, VIEW, ready=READY)
    _has_role_filter(page)
    _filter_users(page, name)
    _filter_roles(page, held)
    assert _role_columns(page) == [held]
    assert _box(page, name, held).is_enabled()
    _box(page, name, held).uncheck()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    _box(page, name, held).check()
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save changes"
    # Every shown role ticked, so the row box unticks: the hidden role is the one kept.
    page.locator('%s tr:has(.ea-user-name:text-is("%s")) .ea-select-row' % (ROOT, name)).click()
    assert not _box(page, name, held).is_checked()
    assert "keeps" not in page.locator(ROOT + " .ea-messages").inner_text()


def test_a_change_on_a_role_hidden_by_filter_roles_is_kept(sandbox, open_view):
    wanted = sandbox.create_role(label="easyadmin_ufk_a", imported_roles="user")
    other = sandbox.create_role(label="easyadmin_ufk_b", imported_roles="user")
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_ufk")
    page = open_view(APP, VIEW, ready=READY)
    _has_role_filter(page)
    _filter_users(page, name)
    _box(page, name, wanted).check()
    _filter_roles(page, other)
    assert _role_columns(page) == [other]
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    _filter_roles(page, "")
    assert _box(page, name, wanted).is_checked()
    assert "ea-changed" in _classes(_cell(_box(page, name, wanted)))


# -------------------------------------------------------------- theme

def test_page_follows_the_users_theme(web, open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    preference = _theme_preference(web, page)
    if preference not in ("light", "dark"):
        pytest.skip("signed-in user has no light/dark theme preference (got %r)" % preference)
    shot(page, "user_management-preference-%s" % preference)
    dark = "ea-dark" in (page.get_attribute(ROOT, "class") or "")
    assert dark == (preference == "dark")


# ------------------------------------------------- angled column names

JS_ANGLE_CHECK = """(root) => {
    const table = document.querySelector(root + " table.ea-table");
    const head = table.tHead.getBoundingClientRect();
    const labels = Array.from(table.querySelectorAll("th.ea-column .ea-column-label"));
    const m = new DOMMatrix(getComputedStyle(labels[0]).transform);
    const out = {angle: Math.atan2(m.b, m.a) * 180 / Math.PI, outside: [], covers: [], wide: []};
    labels.forEach((label) => {
        const r = label.getBoundingClientRect();
        const th = label.closest("th");
        const box = th.querySelector(".ea-select-column").getBoundingClientRect();
        const name = label.querySelector(".ea-column-name").textContent;
        if (r.top < head.top - 1) { out.outside.push(name); }
        if (r.bottom > box.top + 1) { out.covers.push(name); }
        if (th.getBoundingClientRect().width >= 48) { out.wide.push(name); }
    });
    return out;
}"""

JS_WITHIN_LINES = """(root) => {
    // Item 140: every name sits between the two slanted grid lines of its own column. The lines
    // are the strip (th::before) behind the name; the name's corners are worked out from its
    // pre-transform box and computed matrix, then measured across the lines.
    const table = document.querySelector(root + " table.ea-table");
    const out = {offending: [], strips: []};
    const a = 40 * Math.PI / 180, sin = Math.sin(a), cos = Math.cos(a);
    table.querySelectorAll("th.ea-column").forEach((th) => {
        const label = th.querySelector(".ea-column-label");
        const name = label.querySelector(".ea-column-name").textContent;
        const strip = getComputedStyle(th, "::before");
        const c = new DOMMatrix(strip.transform).c;
        if (strip.content === "none" || !c || strip.borderRightWidth !== "1px"
                || Math.abs(Math.atan(1 / Math.abs(c)) * 180 / Math.PI - 40) > 1) {
            out.strips.push(name + " (" + strip.content + ", " + strip.transform + ", " + strip.borderRightWidth + ")");
            return;
        }
        const r = th.getBoundingClientRect();
        const ox = r.left + th.clientLeft + label.offsetLeft;
        const oy = r.top + th.clientTop + label.offsetTop + label.offsetHeight;
        const m = new DOMMatrix(getComputedStyle(label).transform);
        const w = label.offsetWidth, h = label.offsetHeight;
        // A point on the right-hand line: the strip's bottom-right corner.
        const y0 = r.top + th.clientTop + th.clientHeight - parseFloat(strip.bottom);
        const x0 = r.right - 1;
        const across = (r.width) * sin;
        [[0, 0], [w, 0], [0, -h], [w, -h]].forEach((pt) => {
            const p = m.transformPoint(new DOMPoint(pt[0], pt[1]));
            const d = (ox + p.x - x0) * -sin + (oy + p.y - y0) * -cos;
            if (d < -1 || d > across + 1) { out.offending.push(name + " " + d.toFixed(1) + "/" + across.toFixed(1)); }
        });
    });
    return out;
}"""

JS_STICKY_CHECK = """(root) => {
    const wrap = document.querySelector(root + " .ea-table-wrap");
    if (wrap.scrollHeight <= wrap.clientHeight) { return null; }
    wrap.scrollTop = 200;
    const head = document.querySelector(root + " table.ea-table thead").getBoundingClientRect();
    return head.top - wrap.getBoundingClientRect().top;
}"""


def _assert_names_rise_at_an_angle(page):
    """Names rise to the right at 40 degrees (a computed matrix angle of -40), the header row is
    tall enough for the longest one, no name covers a tick box, each column stays one box wide,
    every name lies between its column's two slanted grid lines (item 140) and the header row stays at the top of the grid when it scrolls."""
    found = page.evaluate(JS_ANGLE_CHECK, ROOT)
    assert abs(found["angle"] + 40) <= 1, found
    assert found["outside"] == [], "names cut off above the header: %s" % found
    assert found["covers"] == [], "names reach down over a tick box: %s" % found
    assert found["wide"] == [], "columns wider than one box: %s" % found
    inside = page.evaluate(JS_WITHIN_LINES, ROOT)
    assert inside["strips"] == [], "no slanted grid line behind these names: %s" % inside
    assert inside["offending"] == [], "names written outside their grid lines: %s" % inside
    offset = page.evaluate(JS_STICKY_CHECK, ROOT)
    if offset is not None:
        assert abs(offset) <= 1, "header row left the top of the grid: %s" % offset


def test_column_names_rise_at_an_angle(sandbox, open_view, user, shot):
    """Role names across the top of the Roles tab, one with a long name."""
    sandbox.create_role(label="easyadmin_angled_long_name")
    page = open_view(APP, VIEW, ready=READY)
    shot(page, "users-angled-column-names")
    _assert_names_rise_at_an_angle(page)


# ------------------------------------------- the x on a staged setting (item 137)

def _discard(page, user, field):
    return _cell(_input(page, user, field)).locator(".ea-discard-one")


def _is_focused(locator):
    return locator.evaluate("n => n === document.activeElement")


def test_each_staged_user_setting_has_its_own_discard_button(splunk, users_page, user, shot):
    """A changed settings field has an x that puts back its loaded value and nothing else."""
    page = users_page
    _open_tab(page, "Settings")
    assert page.locator(ROOT + " .ea-discard-one").count() == 0
    realname_before = _input(page, user, "realname").input_value()
    default_app_before = _input(page, user, "defaultApp").input_value()
    _input(page, user, "realname").fill("Test Person")
    _input(page, user, "realname").blur()
    _input(page, user, "tz").fill("Australia/Sydney")
    _input(page, user, "tz").blur()
    _input(page, user, "defaultApp").select_option("search")
    for field in ("realname", "tz", "defaultApp"):
        assert _discard(page, user, field).count() == 1, field
    assert _discard(page, user, "email").count() == 0
    assert _discard(page, user, "realname").get_attribute("aria-label") == (
        "Discard the unsaved change to Full name for " + user)
    shot(page, "user_management-setting-discard")

    _discard(page, user, "realname").click()
    assert _input(page, user, "realname").input_value() == realname_before
    assert "ea-changed" not in _classes(_cell(_input(page, user, "realname")))
    assert _discard(page, user, "realname").count() == 0
    assert _is_focused(_input(page, user, "realname"))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 2 change(s)"

    _discard(page, user, "defaultApp").click()
    assert _input(page, user, "defaultApp").input_value() == default_app_before
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"

    assert _save(page) == "Apply 1 change(s) to 1 user(s)?"
    content = _content(splunk, user)
    assert content["tz"] == "Australia/Sydney"
    assert content.get("realname") in (None, realname_before)
    # splunkd reports the effective default app, so only check that "search" was not written.
    assert content.get("defaultApp") != "search"


def test_typing_more_then_discarding_a_user_setting_drops_it(users_page, user):
    """Clicking the x while still typing blurs the input first; the click must still land."""
    page = users_page
    _open_tab(page, "Settings")
    before = _input(page, user, "email").input_value()
    _input(page, user, "email").fill("one@example.com")
    _input(page, user, "email").blur()
    assert _discard(page, user, "email").count() == 1

    _input(page, user, "email").fill("two@example.com")   # no blur: still editing
    _discard(page, user, "email").click()
    assert _input(page, user, "email").input_value() == before
    assert _discard(page, user, "email").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


# Item 166: with easyadmin_common.js missing nothing reloads the page into the saved theme,
# so ?theme= decides what Splunk draws and both palettes are checked in a real browser.
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_shared_script_that_does_not_load_is_reported_not_left_loading(
        open_view, page, shot, alert_follows_theme, theme):
    """Item 155: the page needs easyadmin_common.js. If it does not arrive, the panel says so
    and what to do, instead of "Loading users..." for ever."""
    page.route("**/easyadmin_common.js*", lambda route: route.abort())
    page = open_view(APP, VIEW, theme=theme, ready=ROOT + " .ea-message.ea-error")
    shot(page, "user_management-shared-script-missing-%s" % theme)
    alert = page.locator(ROOT + ' .ea-message.ea-error[role="alert"]')
    assert alert.count() == 1
    text = alert.inner_text()
    assert '"easyadmin_common"' in text
    assert "Reload the page" in text
    # Item 166: the alert is in the palette of the theme Splunk drew (dark under dark).
    assert alert_follows_theme(page, ROOT, ROOT + " .ea-message.ea-error") == theme
    assert "Loading users" not in page.locator(ROOT).inner_text()


# ------------------------------------------------- the 16 MB cap on one save (item 153)
#
# The server refuses a body over 16 MB (see the live test). The page refuses first, at the click
# on Save. Reaching 16 MB through the page would take a pasted multi-MB value, so these tests open
# the page with ?ea_max_request_bytes=<n>, a hook that can only lower the cap. One staged role
# change is about 70 bytes of JSON, so a cap of 30 bytes is always exceeded by a staged change.

MESSAGES = ROOT + " .ea-messages"


def _open_capped(web, page, cap):
    web.open(page, "/app/%s/%s?ea_max_request_bytes=%s" % (APP, VIEW, cap), READY)
    return page


def _click_save_recording_dialogs(page):
    dialogs = []

    def refuse(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()
    page.on("dialog", refuse)
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_timeout(300)
    if page.locator(ROOT + " .ea-review").count():
        dialogs.append(_review_text(page))
        page.locator(ROOT + " .ea-review-keep").click()
    page.remove_listener("dialog", refuse)
    return dialogs


def test_a_save_over_the_cap_is_refused_before_it_is_sent_and_keeps_every_edit(
        splunk, sandbox, web, page, user, role, shot):
    _open_capped(web, page, 30)
    box = _box(page, user, role)
    box.check()
    dialogs = _click_save_recording_dialogs(page)
    assert dialogs == []  # nothing was asked: the page refused before the review opened
    message = page.locator(ROOT + " .ea-message.ea-error")
    assert message.get_attribute("role") == "alert"
    text = message.inner_text()
    assert text.startswith("Nothing was saved. This save is ")
    assert text.endswith(" bytes, and one save can send at most 30 bytes. Save the changes in smaller batches.")
    shot(page, "user_management-over-cap")
    # Every staged change is still staged and counted.
    assert "ea-changed" in _classes(_cell(box))
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    assert _roles(splunk, user) == {"user"}
    # Unticking the cell ends the refusal: it described a set that no longer exists.
    box.uncheck()
    assert page.locator(ROOT + " .ea-message.ea-error").count() == 0


def test_a_setting_over_the_cap_stays_typed_and_the_x_clears_the_refusal(web, page, user, role):
    _open_capped(web, page, 300)
    _open_tab(page, "Settings")
    long_value = "A" * 400
    _input(page, user, "realname").fill(long_value)
    _input(page, user, "realname").blur()
    assert _click_save_recording_dialogs(page) == []
    assert "at most 300 bytes" in page.locator(ROOT + " .ea-message.ea-error").inner_text()
    assert _input(page, user, "realname").input_value() == long_value
    assert page.locator(ROOT + " .ea-save").inner_text().strip() == "Save 1 change(s)"
    page.locator('%s .ea-discard-one[data-user="%s"]' % (ROOT, user)).click()
    assert page.locator(ROOT + " .ea-message.ea-error").count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


def _limit_in_force(page):
    """The cap the page enforces, read from the loaded shared module: a save of a few bytes
    cannot tell a raised cap from 16 MB, this can."""
    return page.evaluate("require('easyadmin_common').requestLimit()")


def test_the_test_hook_lowers_the_cap_the_page_enforces(web, page):
    _open_capped(web, page, 30)
    assert _limit_in_force(page) == 30


@pytest.mark.parametrize("cap", ["99999999999", "16777217", "0", "-5", "abc", ""])
def test_the_test_hook_cannot_raise_the_cap_or_turn_it_off(sandbox, web, page, user, role, cap):
    _open_capped(web, page, cap)
    assert _limit_in_force(page) == 16 * 1024 * 1024
    _box(page, user, role).check()
    assert _save(page, accept=False) == "Apply 1 change(s) to 1 user(s)?"  # it fits: the review is opened
    assert page.locator(ROOT + " .ea-message.ea-error").count() == 0


def test_a_bulk_box_an_action_box_and_discard_each_end_the_refusal(web, page, user, role):
    """Every control that changes what is staged clears a refusal that described the old set."""
    error = page.locator(ROOT + " .ea-message.ea-error")
    _open_capped(web, page, 30)
    _box(page, user, role).check()
    assert _click_save_recording_dialogs(page) == []
    assert error.count() == 1
    _row_box(page, user).click()
    assert error.count() == 0
    assert _click_save_recording_dialogs(page) == []
    assert error.count() == 1
    _open_tab(page, "Settings")
    assert error.count() == 1  # a tab change alone does not change what is staged
    _action(page, user, "force_password_change").check()
    assert error.count() == 0
    assert _click_save_recording_dialogs(page) == []
    assert error.count() == 1
    page.locator(ROOT + " .ea-discard").click()
    assert error.count() == 0
    assert page.locator(ROOT + " .ea-save").is_disabled()


# ------------------- a value over the 1023 characters Splunk stores, refused as it is typed (item 163)

def _limit_note(count):
    return "Too long to save: {:,} characters. Splunk stores at most 1,023.".format(count)


def _note(page, user, field):
    return _cell(_input(page, user, field)).locator(".ea-setting-problem")


def _marked(page, user, field):
    return _input(page, user, field).get_attribute("aria-invalid") == "true"


def _save_label(page):
    return page.locator(ROOT + " .ea-save").inner_text().strip()


# The note's colour in each palette (--ea-danger in easyadmin_users.css).
DANGER = {"light": "rgb(176, 40, 27)", "dark": "rgb(255, 138, 128)"}


def _draw_palette(page, theme):
    """Draw the page's own content in ``theme`` by setting the class the page sets itself.

    ?theme= alone does not do it: the page follows the signed-in user's saved theme, so on a box
    whose user prefers dark a "light" screenshot came out dark. Splunk's chrome around the panel
    keeps its theme; any render() puts the page's own theme back."""
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])


def _colour(locator):
    return locator.evaluate("node => getComputedStyle(node).color")


def test_a_setting_over_1023_characters_is_marked_as_typed_and_not_staged(
        web, open_view, page, user, shot):
    page = open_view(APP, VIEW, theme="light", ready=READY)
    _open_tab(page, "Settings")
    field = _input(page, user, "realname")
    field.fill("A" * 5000)                       # no blur: the mark comes while typing
    assert _marked(page, user, "realname")
    assert _note(page, user, "realname").inner_text() == _limit_note(5000)
    assert _note(page, user, "realname").get_attribute("role") == "alert"
    assert field.get_attribute("aria-describedby") == _note(page, user, "realname").get_attribute("id")
    field.blur()
    assert _save_label(page) == "Save changes"
    assert page.locator(ROOT + " .ea-save").is_disabled()
    assert "ea-changed" not in _classes(_cell(field))
    assert field.input_value() == "A" * 5000
    _draw_palette(page, "light")
    assert _colour(_note(page, user, "realname")) == DANGER["light"]
    shot(page, "user_management-setting-too-long-light")
    # A redraw (tab switch) keeps what was typed and the mark.
    _open_tab(page, "Roles")
    _open_tab(page, "Settings")
    assert _input(page, user, "realname").input_value() == "A" * 5000
    assert _note(page, user, "realname").inner_text() == _limit_note(5000)
    # So does Reload, which draws the grid again from the server.
    page.locator(ROOT + " .ea-toolbar button:text-is('Reload')").click()
    page.wait_for_selector(READY)
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    assert _input(page, user, "realname").input_value() == "A" * 5000
    assert _note(page, user, "realname").inner_text() == _limit_note(5000)
    # The same in the dark theme.
    page = open_view(APP, VIEW, theme="dark", ready=READY)
    _open_tab(page, "Settings")
    _input(page, user, "email").fill("B" * 1100)
    assert _note(page, user, "email").inner_text() == _limit_note(1100)
    _draw_palette(page, "dark")
    assert _colour(_note(page, user, "email")) == DANGER["dark"]
    shot(page, "user_management-setting-too-long-dark")


def test_1023_characters_are_accepted_and_counted_as_characters(users_page, user):
    page = users_page
    _open_tab(page, "Settings")
    field = _input(page, user, "realname")
    field.fill("A" * 1024)
    assert _note(page, user, "realname").inner_text() == _limit_note(1024)
    field.fill("A" * 1023)
    field.blur()
    assert not _marked(page, user, "realname")
    assert _save_label(page) == "Save 1 change(s)"
    # 1023 emoji are 2046 UTF-16 units but 1023 characters, as Splunk counts them.
    field.fill("\U0001f600" * 1023)
    field.blur()
    assert not _marked(page, user, "realname") and _note(page, user, "realname").count() == 0
    assert _save_label(page) == "Save 1 change(s)"
    field.fill("\U0001f600" * 1024)
    assert _note(page, user, "realname").inner_text() == _limit_note(1024)
    # Spaces around the text do not count: the page saves it trimmed.
    field.fill("  " + "A" * 1023 + "  ")
    assert not _marked(page, user, "realname")


def test_the_x_and_a_shorter_value_each_end_the_refusal(users_page, user):
    page = users_page
    _open_tab(page, "Settings")
    field = _input(page, user, "realname")
    before = field.input_value()
    field.fill("Bob")
    field.blur()
    assert _save_label(page) == "Save 1 change(s)"
    field.fill("A" * 5000)
    field.blur()
    # The staged "Bob" is gone with the text that replaced it; the x stays to put the value back.
    assert _save_label(page) == "Save changes"
    assert _discard(page, user, "realname").count() == 1
    _discard(page, user, "realname").click()
    assert field.input_value() == before
    assert not _marked(page, user, "realname") and _note(page, user, "realname").count() == 0
    assert _is_focused(field)
    assert _discard(page, user, "realname").count() == 0
    # Not only the screen: a redraw must not bring the refused text back.
    _open_tab(page, "Roles")
    _open_tab(page, "Settings")
    assert _input(page, user, "realname").input_value() == before
    assert not _marked(page, user, "realname")

    field = _input(page, user, "realname")
    field.fill("A" * 5000)
    field.blur()
    field.fill("Bob")
    field.blur()
    assert not _marked(page, user, "realname")
    assert _save_label(page) == "Save 1 change(s)"

    field.fill("A" * 5000)
    field.blur()
    assert page.locator(ROOT + " .ea-discard").is_enabled()   # only a refused field exists
    page.locator(ROOT + " .ea-discard").click()
    assert not _marked(page, user, "realname")
    assert _input(page, user, "realname").input_value() == before


def test_saving_other_changes_says_the_long_value_is_left_out(splunk, users_page, user, role):
    page = users_page
    _box(page, user, role).check()
    _open_tab(page, "Settings")
    before = _content(splunk, user).get("realname")
    _input(page, user, "realname").fill("A" * 5000)
    _input(page, user, "realname").blur()
    message = _save(page)
    assert message.startswith("Apply 1 change(s) to 1 user(s)?")
    assert message.endswith("1 setting cannot be saved as typed and is not included: %s / Full name." % user)
    assert role in _roles(splunk, user)
    assert _content(splunk, user).get("realname") == before
    assert _input(page, user, "realname").input_value() == "A" * 5000
    assert _marked(page, user, "realname")
    assert _note(page, user, "realname").inner_text() == _limit_note(5000)


# ------------------------------------------------- effective access (item 184)
#
# Clicking a user's name opens a read-only panel with what the user ends up with through all
# their roles. The merge itself is held to its Python twin by the unit tests and its rules to
# Splunk's behaviour by the live tests; these show what a browser draws and does with it.

PANEL = ROOT + " .ea-panel"
# A filter splunkd accepts that holds markup: it must reach the page as text.
MARKUP_FILTER = 'source="<b>x</b>"'


def _name_button(page, user):
    return page.locator('%s button.ea-user-open[data-user="%s"]' % (ROOT, user))


def _panel_text(page):
    return page.locator(PANEL).inner_text()


def _panel_item(page, text):
    """The list item of the panel that names ``text`` (exact name element, never a substring)."""
    return page.locator(PANEL + ' .ea-access-item:has(.ea-access-name:text-is("%s"))' % text)


def _focused_id(page):
    return page.evaluate("document.activeElement && document.activeElement.id")


@pytest.fixture
def access_roles(sandbox):
    """Two roles with different indexes, capabilities and filters, the second with markup in it."""
    first = sandbox.create_role(label="easyadmin_uia", capabilities=["search"],
                                srchIndexesAllowed="_internal", srchFilter="sourcetype=splunkd",
                                srchJobsQuota=2, defaultApp="search")
    second = sandbox.create_role(label="easyadmin_uia", capabilities=["search", "list_inputs"],
                                 srchIndexesAllowed="_audit", srchFilter=MARKUP_FILTER,
                                 srchJobsQuota=5)
    name, _password = sandbox.create_user(roles=[first], label="easyadmin_uia")
    return {"first": first, "second": second, "user": name}


@pytest.fixture
def access_page(open_view, access_roles):
    return open_view(APP, VIEW, ready=READY)


def test_a_name_opens_the_panel_with_each_value_and_the_role_it_comes_from(
        access_page, access_roles, page_log, shot):
    page = access_page
    user, first = access_roles["user"], access_roles["first"]
    assert page.locator(PANEL).count() == 0
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    shot(page, "user_management-access")
    assert page.locator(PANEL + " .ea-panel-title").inner_text() == "Effective access of " + user
    headings = [h.strip() for h in page.locator(PANEL + " h3").all_inner_texts()]
    assert headings[:3] == ["Roles", "Searchable indexes", "Default indexes"]
    assert "Search filter" in headings and "Limits" in headings and "Default app" in headings
    assert any(h.startswith("Capabilities (") for h in headings)
    assert _focused_id(page) == "ea-panel-title"
    assert first in _panel_item(page, first).inner_text()
    assert 'from "%s"' % first in _panel_item(page, "_internal").inner_text()
    assert 'from "%s"' % first in _panel_item(page, "search").inner_text()
    assert page.locator(PANEL + " .ea-filter-text").all_inner_texts() == ["sourcetype=splunkd"]
    text = _panel_text(page)
    assert "Includes unsaved role changes" not in text and "(unsaved)" not in text
    assert '2, from "%s"' % first in text                          # the user job limit, from its role
    assert 'search, from "%s"' % first in text                     # the default app
    assert page_log(page).page_errors == []


def test_the_panel_quotes_each_role_it_names_as_a_source(open_view, sandbox, shot, page_log):
    # One role imports another; both disallow _audit, which a third role allows (splunkd kept no
    # allowed entry on a role that also disallows it). The imported role has no job limit.
    base = sandbox.create_role(label="easyadmin_uiq", srchIndexesDisallowed="_audit", srchJobsQuota=0)
    top = sandbox.create_role(label="easyadmin_uiq", imported_roles=base,
                              srchIndexesDisallowed="_audit", defaultApp="search")
    allow = sandbox.create_role(label="easyadmin_uiq", srchIndexesAllowed="_audit")
    user, _password = sandbox.create_user(roles=[top, allow], label="easyadmin_uiq")
    page = open_view(APP, VIEW, ready=READY)
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    shot(page, "user_management-access-sources")
    expect(_panel_item(page, base).first).to_contain_text('through "%s"' % top)
    audit = _panel_item(page, "_audit").first              # Searchable indexes
    expect(audit).to_contain_text('from "%s"' % allow)
    expect(audit).to_contain_text("not searchable: disallowed by " +
                                  ", ".join('"%s"' % name for name in sorted([base, top])))
    denied = _panel_item(page, "_audit").last             # Not searchable: each disallowing role
    expect(denied).to_contain_text('"%s" (through "%s")' % (base, top))
    panel = page.locator(PANEL)
    expect(panel).to_contain_text('No limit (0 on "%s")' % base)
    expect(panel).to_contain_text('search, from "%s"' % top)
    assert page_log(page).page_errors == []


def test_the_panel_opens_from_the_keyboard_and_gives_focus_back(access_page, access_roles):
    page = access_page
    user = access_roles["user"]
    _name_button(page, user).focus()
    page.keyboard.press("Enter")
    page.locator(PANEL).wait_for()
    assert _focused_id(page) == "ea-panel-title"
    page.keyboard.press("Escape")
    page.locator(PANEL).wait_for(state="detached")
    assert page.evaluate("document.activeElement.getAttribute('data-user')") == user
    assert "ea-panel-open" not in (page.locator(ROOT).get_attribute("class") or "")
    # Close does the same.
    _name_button(page, user).click()
    page.locator(PANEL + " .ea-panel-close").click()
    page.locator(PANEL).wait_for(state="detached")
    assert page.evaluate("document.activeElement.getAttribute('data-user')") == user


def test_a_staged_tick_shows_in_the_panel_before_it_is_saved(
        access_page, access_roles, splunk, shot):
    page = access_page
    user, first, second = access_roles["user"], access_roles["first"], access_roles["second"]
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    assert _panel_item(page, "_audit").count() == 0

    _box(page, user, second).check()
    note = page.locator(PANEL + " .ea-unsaved-note")
    assert note.inner_text() == 'Includes unsaved role changes: adds "%s".' % second
    shot(page, "user_management-access-unsaved")
    assert "(unsaved)" in _panel_item(page, "_audit").inner_text()
    assert "(unsaved)" in _panel_item(page, "list_inputs").inner_text()
    # The higher job limit now comes from the added role, and the panel says what it was.
    text = _panel_text(page)
    assert '5, from "%s"' % second in text and 'was 2, from "%s"' % first in text
    # Markup in a filter is text.
    assert MARKUP_FILTER in page.locator(PANEL + " .ea-filter-text").all_inner_texts()
    assert page.locator(PANEL + " b").count() == 0
    assert _roles(splunk, user) == {first}                      # nothing was saved

    _box(page, user, second).uncheck()
    assert page.locator(PANEL + " .ea-unsaved-note").count() == 0
    assert _panel_item(page, "_audit").count() == 0
    assert "(unsaved)" not in _panel_text(page)

    # Removing the role the user holds shows what goes, struck through and in words.
    _box(page, user, "user").check()
    _box(page, user, first).uncheck()
    assert page.locator(PANEL + " .ea-unsaved-note").inner_text() == \
        'Includes unsaved role changes: adds "user"; removes "%s".' % first
    removed = _panel_item(page, "_internal")
    assert "removed by an unsaved change" in removed.inner_text()
    assert "ea-blocked" in _classes(removed)


def test_a_column_box_updates_the_open_panel_and_discard_returns_it_to_the_saved_state(
        access_page, access_roles):
    page = access_page
    user, second = access_roles["user"], access_roles["second"]
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    page.locator('%s .ea-select-column[aria-label="Tick or untick %s for every user shown"]'
                 % (ROOT, second)).check()
    assert second in page.locator(PANEL + " .ea-unsaved-note").inner_text()
    page.locator(ROOT + " .ea-discard").click()
    page.locator(PANEL).wait_for()
    assert page.locator(PANEL + " .ea-unsaved-note").count() == 0
    assert _panel_item(page, "_audit").count() == 0
    # A reload keeps the panel too, on the saved state.
    page.locator(ROOT + " button:text-is('Reload')").click()
    page.wait_for_selector(READY)
    page.locator(PANEL).wait_for()
    assert page.locator(PANEL + " .ea-panel-title").inner_text() == "Effective access of " + user


def test_the_panel_does_not_cover_the_toolbar_and_matches_the_page_background(
        access_page, access_roles):
    page = access_page
    page.set_viewport_size({"width": 1280, "height": 800})
    _name_button(page, access_roles["user"]).click()
    page.locator(PANEL).wait_for()
    panel = page.locator(PANEL).bounding_box()
    for label in ("Reload", "Export CSV"):
        box = page.locator("%s .ea-toolbar button:text-is('%s')" % (ROOT, label)).bounding_box()
        assert box["x"] + box["width"] <= panel["x"], "%s is under the panel" % label
    save = page.locator(ROOT + " .ea-save").bounding_box()
    assert save["x"] + save["width"] <= panel["x"]
    colours = page.evaluate("""() => [
        getComputedStyle(document.querySelector('%s')).backgroundColor,
        getComputedStyle(document.querySelector('%s')).backgroundColor]""" % (PANEL, ROOT))
    assert colours[0] == colours[1] and colours[0] != "rgba(0, 0, 0, 0)"


def test_a_user_who_is_gone_after_a_reload_closes_the_panel_and_says_so(
        access_page, access_roles, splunk, sandbox):
    page = access_page
    user = access_roles["user"]
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    splunk.request("DELETE", "/services/authentication/users/%s" % user)
    # Already gone: the sandbox's own cleanup would be refused (splunkd answers 400, not 404).
    sandbox.created.remove(("user", user))
    page.locator(ROOT + " button:text-is('Reload')").click()
    page.locator(PANEL).wait_for(state="detached")
    assert (user + " is no longer listed, so their access panel was closed.") in \
        page.locator(ROOT + " .ea-messages").inner_text()


def _panel_app_line(page):
    """The Default app line of the panel: the paragraph right after the Default app heading."""
    return page.locator(PANEL + " h3:text-is('Default app') + p")


def test_a_staged_default_app_shows_in_the_panel_before_it_is_saved(
        access_page, access_roles, splunk, shot, page_log):
    page = access_page
    user, first = access_roles["user"], access_roles["first"]
    _name_button(page, user).click()
    page.locator(PANEL).wait_for()
    saved = 'search, from "%s"' % first
    assert _panel_app_line(page).inner_text() == saved
    before = _content(splunk, user).get("defaultAppIsUserOverride")

    # The panel stays open across the tab switch and follows the app picked on Settings.
    _open_tab(page, "Settings")
    page.locator(PANEL).wait_for()
    _input(page, user, "defaultApp").focus()     # select_option does not focus it
    _input(page, user, "defaultApp").select_option("launcher")
    staged = "launcher, set on the user (overrides the roles) (unsaved; was %s)" % saved
    assert _panel_app_line(page).inner_text() == staged
    assert page.locator(PANEL + " .ea-unsaved-note").inner_text() == \
        'Includes an unsaved default app change: sets it to "launcher".'
    assert "(unsaved)" not in _panel_text(page)       # no role section is marked
    # The redraw leaves the keyboard where it was: on the select.
    assert page.evaluate("document.activeElement && document.activeElement.getAttribute('data-field')") \
        == "defaultApp"
    shot(page, "user_management-access-app-unsaved")
    assert _content(splunk, user).get("defaultAppIsUserOverride") == before     # nothing was saved

    _discard(page, user, "defaultApp").click()
    assert _panel_app_line(page).inner_text() == saved
    assert page.locator(PANEL + " .ea-unsaved-note").count() == 0

    _input(page, user, "defaultApp").select_option("launcher")
    assert _panel_app_line(page).inner_text() == staged
    page.locator(ROOT + " .ea-discard").click()
    page.locator(PANEL).wait_for()
    assert _panel_app_line(page).inner_text() == saved
    assert page.locator(PANEL + " .ea-unsaved-note").count() == 0
    assert page_log(page).page_errors == []


def test_the_settings_tab_opens_the_panel_too(access_page, access_roles):
    page = access_page
    _open_tab(page, "Settings")
    _name_button(page, access_roles["user"]).click()
    page.locator(PANEL).wait_for()
    assert access_roles["first"] in _panel_text(page)
    _open_help(page)
    assert "Click a user's name" in page.locator(ROOT + " .ea-legend").inner_text()


# ------------------------------------------- the legend: sample cells and "How this page works" (item 176)

def test_the_help_is_closed_at_first_opens_from_the_keyboard_and_survives_a_redraw(users_page):
    page = users_page
    help_ = page.locator(ROOT + " details.ea-help")
    assert help_.count() == 1 and help_.get_attribute("open") is None
    labels = page.locator(ROOT + " .ea-key .ea-key-label").all_inner_texts()
    assert labels[:3] == ["Ticked: held directly", "Shaded: inherited", "Outlined: unsaved"]
    assert "Click a user's name" not in page.locator(ROOT + " .ea-legend").inner_text()
    page.locator(ROOT + " .ea-help summary").focus()
    page.keyboard.press("Enter")
    page.locator(ROOT + " details.ea-help[open]").wait_for()
    _open_tab(page, "Settings")
    assert page.locator(ROOT + " details.ea-help[open]").count() == 1
    assert page.locator(ROOT + " .ea-key .ea-key-label").all_inner_texts()[0] == "Outlined: unsaved"
    page.reload()
    page.wait_for_selector(READY)
    assert page.locator(ROOT + " details.ea-help").get_attribute("open") is None


def test_a_sample_checkbox_cannot_stage_a_change(users_page):
    page = users_page
    before = page.locator(ROOT + " .ea-save").inner_text()
    sample = page.locator(ROOT + " .ea-key-sample input[type=checkbox]").first
    was = sample.is_checked()
    sample.click(force=True, no_wait_after=True)
    assert sample.is_checked() == was
    assert page.locator(ROOT + " .ea-save").inner_text() == before


def test_the_open_help_keeps_clear_of_the_access_panel(access_page, access_roles):
    page = access_page
    _name_button(page, access_roles["user"]).click()
    page.locator(PANEL).wait_for()
    page.locator(ROOT + " .ea-help summary").click()
    # The legend's box spans the page and reserves the panel's width as padding: what it holds
    # (the key and the opened wording) must end where the panel starts.
    panel = page.locator(PANEL).bounding_box()
    for inner in (" .ea-key", " .ea-help p"):
        box = page.locator(ROOT + inner).bounding_box()
        assert box["x"] + box["width"] <= panel["x"] + 1, (inner, box, panel)


# ------------------------------------------------------------- last sign-in (item 183)

DAYS = ROOT + " .ea-inactive-days"


def _settle_days(page, days):
    """Type into the days box and wait for the redraw that names it."""
    page.locator(DAYS).fill(days)
    page.wait_for_selector('%s .ea-table-wrap[data-inactive="%s"]' % (ROOT, days if days.isdigit() else ""))


def _two_users(sandbox):
    """One user who signed in just now (a REST sign-in sets the time) and one who never has."""
    seen, password = sandbox.create_user(roles=["user"], label="easyadmin_uls")
    never, _p = sandbox.create_user(roles=["user"], label="easyadmin_uln")
    sandbox.client.as_user(seen, password)
    return seen, never


def _login_cell(page, user):
    row = page.locator('%s tr:has(th.ea-user .ea-user-name:text-is("%s"))' % (ROOT, user))
    # full name, email, time zone, default app, then Last sign-in (the tick cell is not a setting cell)
    return row.locator("td.ea-setting-cell").nth(4)


def test_the_settings_tab_shows_the_browsers_date_of_the_last_sign_in_and_never(sandbox, open_view, shot):
    seen, never = _two_users(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    expected = page.evaluate(
        "() => { const d = new Date(); const p = n => (n < 10 ? '0' : '') + n;"
        " return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()); }")
    shown = _login_cell(page, seen).locator("time.ea-last-login")
    # A test that runs across midnight could see the next day's date; allow for it.
    assert shown.inner_text().strip() in (expected, page.evaluate(
        "() => { const d = new Date(Date.now() + 120000); const p = n => (n < 10 ? '0' : '') + n;"
        " return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()); }"))
    assert shown.get_attribute("title").endswith("less than a day ago")
    assert _login_cell(page, never).inner_text().strip() == "never"
    shot(page, "user_management-last-sign-in")


def test_not_signed_in_for_days_keeps_users_who_never_signed_in_and_drops_recent_ones(sandbox, open_view, shot):
    seen, never = _two_users(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, "splktest")  # only this suite's throwaway users
    assert _name_cell(page, seen).count() == 1 and _name_cell(page, never).count() == 1
    _settle_days(page, "1")
    assert _name_cell(page, seen).count() == 0
    assert _name_cell(page, never).count() == 1
    shot(page, "user_management-not-signed-in-for")
    _open_tab(page, "Roles")  # the filter works on both tabs and is kept
    assert page.locator(DAYS).input_value() == "1"
    assert _name_cell(page, seen).count() == 0 and _name_cell(page, never).count() == 1
    _open_tab(page, "Settings")
    page.locator(DAYS).fill("")
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-inactive=""]')
    assert _name_cell(page, seen).count() == 1 and _name_cell(page, never).count() == 1


def test_a_days_value_that_is_not_a_number_is_not_applied_and_says_why(sandbox, open_view, shot):
    seen, never = _two_users(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, "splktest")
    page.locator(DAYS).fill("abc")
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-inactive=""]')
    assert page.locator(DAYS).get_attribute("aria-invalid") == "true"
    assert page.locator(ROOT + " .ea-inactive-note").inner_text() == \
        "Not applied: enter a whole number of days from 1 to 36,500, such as 90."
    assert _name_cell(page, seen).count() == 1 and _name_cell(page, never).count() == 1
    shot(page, "user_management-not-signed-in-for-invalid")
    page.locator(DAYS).fill("30")
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-inactive="30"]')
    assert page.locator(DAYS).get_attribute("aria-invalid") is None
    assert page.locator(ROOT + " .ea-inactive-note").inner_text() == ""


def test_the_role_default_choice_names_the_apps_the_roles_give(open_view, sandbox, splunk):
    """Item 231: a user with an app of their own sees what their roles give, not that own app; one
    without sees Splunk's report (the roles' own value). The role's app is not the system default
    (launcher), so a label that fell back to it would fail."""
    role = sandbox.create_role(label="easyadmin_uid", imported_roles="user", defaultApp="search")
    own, _ = sandbox.create_user(roles=[role], label="easyadmin_uid")
    plain, _ = sandbox.create_user(roles=[role], label="easyadmin_uid")
    splunk.request("POST", "/services/authentication/users/%s" % own, {"defaultApp": "easyadmin"})
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    first = lambda user: _input(page, user, "defaultApp").locator("option").first   # noqa: E731
    expect(first(own)).to_have_text("(role default: search)")
    expect(first(plain)).to_have_text("(role default: search)")
    assert _input(page, own, "defaultApp").input_value() == "easyadmin"


NOT_KNOWN_LINE = "Not known: your account cannot see all that decides it"

# Whether a closed select is wide enough to show its first choice whole: it is compared with a copy
# that holds that choice alone and takes its natural width.
_SHOWS_FIRST_CHOICE_JS = """(select) => {
    const probe = select.cloneNode(false);
    probe.appendChild(select.options[0].cloneNode(true));
    probe.style.cssText = 'width: auto; min-width: 0; flex: none';
    select.parentNode.appendChild(probe);
    const needed = probe.getBoundingClientRect().width;
    probe.remove();
    return {shown: select.getBoundingClientRect().width, needed: needed};
}"""


def _open_as(sandbox, web, account, password, viewer):
    """User management signed in as a throwaway account whose role is ``viewer``."""
    # The app is visible to admin and sc_admin only; open it to this role.
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer])
    try:
        page = web.new_user_page(account, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway account failed: %s" % exc)
    return page


def test_an_account_that_cannot_tell_a_users_default_app_is_shown_none(sandbox, splunk, web, shot):
    """Item 380. The signed-in account is not listed one of the user's roles. With admin_all_objects
    Splunk reports the user's own app as their default, which is not what the roles give. Neither the
    list nor the panel may name an app as the roles'. Nothing is saved."""
    hidden = sandbox.create_role(label="easyadmin_uinh", imported_roles="user", defaultApp="search")
    name, _ = sandbox.create_user(roles=[hidden, "user"], label="easyadmin_uin")
    splunk.request("POST", "/services/authentication/users/%s" % name, {"defaultApp": "easyadmin"})
    viewer = sandbox.create_role(label="easyadmin_uinv", imported_roles="user",
                                 capabilities=["edit_user", "admin_all_objects"])
    account, password = sandbox.create_user(roles=[viewer], label="easyadmin_uinv")
    write_user_prefs(sandbox.client, account, {"theme": "light"})
    # The premise, read as that account: the role is not listed, and this is what Splunk reports.
    entry = "/services/authentication/users/%s" % name
    client = splunk.as_user(account, password)
    listed = client.request("GET", "/services/authorization/roles", {"count": "0"})["entry"]
    assert hidden not in [r["name"] for r in listed]
    assert client.request("GET", entry)["entry"][0]["content"].get("defaultApp") == "easyadmin"
    page = _open_as(sandbox, web, account, password, viewer)
    _open_tab(page, "Settings")
    _filter_users(page, name)
    chooser = _input(page, name, "defaultApp")
    expect(chooser.locator("option").first).to_have_text("(role default: not known)")
    expect(chooser).to_have_value("easyadmin")
    line = page.locator(PANEL + " p.ea-access-item")
    chooser.select_option("")
    widths = chooser.evaluate(_SHOWS_FIRST_CHOICE_JS)
    assert widths["shown"] >= widths["needed"], "the closed list cuts its own words off: %s" % widths
    # Before the panel opens over the list, so the closed list's own words can be looked at.
    shot(page, "user_management-default-app-not-known-list-light", full_page=False)
    _name_button(page, name).click()
    expect(line).to_have_text(NOT_KNOWN_LINE + " (unsaved; was easyadmin, set on the user (overrides the roles))")
    line.scroll_into_view_if_needed()
    shot(page, "user_management-default-app-not-known-light", full_page=False)


# What stands in a settings cell Splunk gave the account no value for (not the Last sign-in cell).
NOT_REPORTED = '.ea-setting-cell span.ea-none[title^="Splunk does not report this user\'s"]'


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_time_zone_and_default_app_the_account_is_not_told_read_not_reported(
        sandbox, splunk, web, shot, theme):
    """Item 441. The user has both set; an account with edit_user alone is told neither. Their cells
    say so and hold nothing to change, and the rest of the row can still be saved."""
    name, _ = sandbox.create_user(roles=["user"], label="easyadmin_uinr")
    entry = "/services/authentication/users/%s" % name
    splunk.request("POST", entry, {"tz": "Australia/Sydney", "defaultApp": "easyadmin"})
    viewer = sandbox.create_role(label="easyadmin_uinv", imported_roles="user", capabilities=["edit_user"])
    account, password = sandbox.create_user(roles=[viewer], label="easyadmin_uinv")
    write_user_prefs(sandbox.client, account, {"theme": theme})
    seen = splunk.as_user(account, password).request("GET", entry)["entry"][0]["content"]
    assert "tz" not in seen and "defaultApp" not in seen
    page = _open_as(sandbox, web, account, password, viewer)
    assert ("ea-dark" in _classes(page.locator(ROOT))) == (theme == "dark")
    _open_tab(page, "Settings")
    # Both sandbox users: the account's own row is reported, the other is not.
    _filter_users(page, "splktest_easyadminui")
    row = page.locator(ROOT + " tr").filter(has=page.locator('th.ea-user .ea-user-name:text-is("%s")' % name))
    cells = row.locator(NOT_REPORTED)
    expect(cells).to_have_text(["not reported", "not reported"])
    expect(cells.first).to_have_attribute(
        "title", "Splunk does not report this user's time zone to your account. It cannot be changed "
                 "here: that needs the admin_all_objects capability too.")
    for field in ("tz", "defaultApp"):
        expect(_input(page, name, field)).to_have_count(0)
        expect(_input(page, account, field)).to_have_count(1)
    shot(page, "user_management-settings-not-reported-" + theme)
    assert_accessible(page, APP, VIEW, "not-reported-" + theme)

    realname = _input(page, name, "realname")
    realname.fill("Not Reported")
    realname.press("Tab")
    _save(page)
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_contain_text("Updated 1 user(s).")
    content = splunk.request("GET", entry)["entry"][0]["content"]
    assert (content["realname"], content["tz"], content["defaultApp"]) == (
        "Not Reported", "Australia/Sydney", "easyadmin")

    _name_button(page, name).click()
    line = page.locator(PANEL + " p.ea-access-item")
    expect(line).to_have_text(NOT_KNOWN_LINE)
    line.scroll_into_view_if_needed()
    shot(page, "user_management-default-app-not-known-" + theme, full_page=False)


# ------------------------------------------------- copy a staged setting to selected users (item 284)
#
# Only sandbox users are ever ticked in a test that saves: the header box would reach the owner's
# own accounts.

def _tick(page, user):
    return page.locator('%s input.ea-select-user[data-user="%s"]' % (ROOT, user))


def _copy_button(page, user, field):
    return page.locator('%s .ea-copy-selected[data-user="%s"][data-field="%s"]' % (ROOT, user, field))


def _type_and_leave(page, user, field, value):
    _input(page, user, field).fill(value)
    _input(page, user, field).blur()


def _two_to_copy(sandbox, label):
    """A source and two targets whose names share a prefix, to filter the table to them."""
    return [sandbox.create_user(roles=["user"], label=label)[0] for _ in range(3)]


def test_a_time_zone_is_copied_to_selected_users_and_saved(sandbox, open_view, splunk, shot):
    source, first, second = _two_to_copy(sandbox, "easyadmin_uui_cp")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    _type_and_leave(page, source, "tz", "Europe/London")
    button = _copy_button(page, source, "tz")
    expect(button).to_be_hidden()                      # nobody else is ticked yet
    _tick(page, first).check()
    _tick(page, second).check()
    expect(button).to_have_text("Copy to 2 selected")
    expect(button).to_have_attribute(
        "aria-label", "Copy to 2 selected: Time zone Europe/London to 2 selected users")
    button.click()
    expect(_input(page, first, "tz")).to_have_value("Europe/London")
    expect(_input(page, second, "tz")).to_have_value("Europe/London")
    expect(page.locator(ROOT + " .ea-message.ea-info")).to_contain_text(
        "Copied Time zone Europe/London to 2 selected users.")
    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 3 change(s)")
    expect(button).to_be_focused()
    shot(page, "user_management-copied")
    assert _save(page) == "Apply 3 change(s) to 3 user(s)?"
    for name in (source, first, second):
        assert _content(splunk, name)["tz"] == "Europe/London", name
    # Still ticked after the save.
    expect(_tick(page, first)).to_be_checked()


def test_copy_pressed_straight_after_typing_copies_the_new_value(sandbox, open_view):
    """A real click: the change that typing ends with must not move the button from under the pointer
    (the copy message above the table goes away with it)."""
    source, first, second = _two_to_copy(sandbox, "easyadmin_uui_cq")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    _type_and_leave(page, source, "tz", "Europe/London")
    _tick(page, first).check()
    _tick(page, second).check()
    button = _copy_button(page, source, "tz")
    button.click()
    message = page.locator(ROOT + " .ea-message.ea-info")
    expect(message).to_contain_text("Copied Time zone Europe/London")
    _input(page, source, "tz").fill("Asia/Tokyo")      # not left: the click is what ends the typing
    button.click()
    expect(message).to_contain_text("Copied Time zone Asia/Tokyo to 2 selected users.")
    expect(_input(page, first, "tz")).to_have_value("Asia/Tokyo")
    expect(_input(page, second, "tz")).to_have_value("Asia/Tokyo")
    expect(button).to_be_focused()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_tick_boxes_and_copy_button_are_readable_in_both_themes(sandbox, web, shot, theme):
    """The page follows the signed-in user's saved theme, so a throwaway admin holds each one; the
    axe scan of the UX audit is run while the button and then the message show. Nothing is saved."""
    source, first, second = _two_to_copy(sandbox, "easyadmin_uui_ct")
    sandbox.client.request("POST", "/services/authentication/users/%s" % source, {"email": "saved@example.com"})
    assert _content(sandbox.client, source)["email"] == "saved@example.com"
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_uui_theme")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    expect(page.locator(ROOT)).to_have_class(re.compile(r"\bea-dark\b") if theme == "dark"
                                             else re.compile(r"^(?!.*\bea-dark\b)"))
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    # A saved value's button, shown while its field has focus (item 409).
    _tick(page, first).check()
    _tick(page, second).check()
    _input(page, source, "email").focus()
    saved = _copy_button(page, source, "email")
    expect(saved).to_have_text("Copy to 2 selected")
    assert saved.bounding_box()["height"] >= 24
    shot(page, "user_management-copy-saved-" + theme)
    assert_accessible(page, APP, VIEW, "copy-saved-" + theme)
    _type_and_leave(page, source, "realname", "A full name long enough to be cut in the button's name " * 2)
    _type_and_leave(page, source, "tz", "Europe/London")
    button = _copy_button(page, source, "tz")
    expect(button).to_have_text("Copy to 2 selected")   # still ticked
    assert button.bounding_box()["height"] >= 24
    button.focus()
    shot(page, "user_management-copy-button-" + theme)
    assert_accessible(page, APP, VIEW, "copy-button-" + theme)
    button.click()
    expect(page.locator(ROOT + " .ea-message.ea-info")).to_contain_text("Copied Time zone")
    shot(page, "user_management-copy-message-" + theme)
    assert_accessible(page, APP, VIEW, "copy-message-" + theme)


def test_a_scan_waits_for_the_save_buttons_fade(sandbox, open_view):
    """An edit enables the Save button, which Splunk fades in over 0.2 s, and axe reads the colours of
    that moment: a scan made at once failed on contrast (#478). Here the fade takes 3 s, so it cannot
    have finished by itself when the scan is asked for. Nothing is saved."""
    name, _ = sandbox.create_user(roles=["user"], label="easyadmin_uui_fade")
    page = open_view(APP, VIEW, theme="dark", ready=READY)
    expect(page.locator(ROOT)).to_have_class(re.compile(r"\bea-dark\b"))
    _open_tab(page, "Settings")
    _filter_users(page, name)
    page.add_style_tag(content=ROOT + " .ea-save { transition-duration: 3s !important; }")
    save = page.locator(ROOT + " .ea-save")
    expect(save).to_be_disabled()
    _type_and_leave(page, name, "realname", "Staged, never saved")
    expect(save).to_be_enabled()
    assert save.evaluate("el => el.getAnimations().length") > 0, "the premise: the button is still fading"
    assert_accessible(page, APP, VIEW, "save-faded-in")


def test_a_read_only_users_tick_box_is_disabled_with_the_reason(page, web, user, shot):
    """No LDAP or SAML on the dev target, so the model is stubbed (render-only, nothing is saved)."""
    reason = "Signed in through SAML: roles come from its group mappings, so change them there."

    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["users"]:
            if row["name"] == user:
                row.update({"type": "SAML", "editable": False, "reason": reason})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    _open_tab(page, "Settings")
    box = _tick(page, user)
    expect(box).to_be_disabled()
    expect(box).to_have_attribute("title", reason)
    expect(box.locator("xpath=ancestor::td[1]")).to_have_attribute("title", reason)
    _filter_users(page, user)
    header = page.locator(ROOT + " input.ea-select-all")
    expect(header).to_be_disabled()
    expect(header).to_have_attribute("title", "No user shown can be changed by your account")
    shot(page, "user_management-read-only-tick")


def test_the_tick_and_user_columns_stay_put_when_settings_scroll_sideways(users_page, user, shot):
    page = users_page
    page.set_viewport_size({"width": 1000, "height": 800})
    _open_tab(page, "Settings")
    shot(page, "user_management-settings-narrow")
    wrap = page.locator(ROOT + " .ea-table-wrap")
    row = '%s tr:has(th.ea-user .ea-user-name:text-is("%s"))' % (ROOT, user)
    tick, name = page.locator(row + " td.ea-select-cell"), page.locator(row + " th.ea-user")
    tick.scroll_into_view_if_needed()
    before = [tick.bounding_box(), name.bounding_box()]
    assert abs(before[1]["x"] - (before[0]["x"] + before[0]["width"])) <= 1, "no gap or overlap"
    wrap.evaluate("el => { el.scrollLeft = 300; }")
    expect(wrap).to_have_js_property("scrollLeft", 300)
    after = [tick.bounding_box(), name.bounding_box()]
    assert [round(b["x"]) for b in after] == [round(b["x"]) for b in before]
    assert abs(after[1]["x"] - (after[0]["x"] + after[0]["width"])) <= 1
    head = page.locator(ROOT + " thead th.ea-select-head").bounding_box()
    assert round(head["x"]) == round(after[0]["x"])
    shot(page, "user_management-settings-scrolled")


def test_the_tick_column_does_not_narrow_the_user_column_at_1280_wide(users_page, user, shot):
    page = users_page
    page.set_viewport_size({"width": 1280, "height": 800})
    _open_tab(page, "Settings")
    shot(page, "user_management-settings-1280")
    head = page.locator(ROOT + " thead th.ea-name-head")
    with_ticks = head.bounding_box()["width"]
    # The same table with the tick column taken out, which is how it was drawn before it had one.
    page.evaluate("""root => {
        document.querySelectorAll(root + ' .ea-select-cell, ' + root + ' .ea-select-head').forEach(c => c.remove());
    }""", ROOT)
    without = page.locator(ROOT + " thead th.ea-name-head").bounding_box()["width"]
    assert with_ticks >= without - 1, "%s with the tick column, %s without" % (with_ticks, without)


def test_a_badly_formed_time_zone_has_no_copy_button_and_a_corrected_one_is_copied(sandbox, open_view,
                                                                                    splunk):
    """What the README says: a refused value cannot be copied; then an emptied Full name is copied too."""
    source, first, second = _two_to_copy(sandbox, "easyadmin_uui_cr")
    for name in (source, first, second):
        splunk.request("POST", "/services/authentication/users/%s" % name, {"realname": "Before"})
        assert _content(splunk, name)["realname"] == "Before"
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    _tick(page, first).check()
    _tick(page, second).check()
    _type_and_leave(page, source, "tz", "Not/AZone")
    expect(_note(page, source, "tz")).to_have_text(TZ_NOTE)
    expect(_copy_button(page, source, "tz")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-save")).to_be_disabled()
    _type_and_leave(page, source, "tz", "Asia/Tokyo")
    expect(_note(page, source, "tz")).to_have_count(0)
    _copy_button(page, source, "tz").click()
    _type_and_leave(page, source, "realname", "")
    _copy_button(page, source, "realname").click()
    expect(page.locator(ROOT + " .ea-message.ea-info")).to_contain_text(
        "Copied Full name (empty) to 2 selected users.")
    _save(page)
    for name in (source, first, second):
        content = _content(splunk, name)
        assert (content.get("tz"), content.get("realname") or "") == ("Asia/Tokyo", ""), name


TZ_NOTE = "Not a time zone name. Enter one such as Europe/London, capitals included."
EMAIL_NOTE = "Not an email address. Enter one such as name@example.com."


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_badly_formed_time_zone_or_email_is_marked_as_the_field_is_left(sandbox, web, shot, theme):
    """Item 357, in both themes: a session of its own user with that theme, with the axe scan of the
    UX audit while the notes show (the audit itself cannot type). Nothing is saved."""
    source, other, _unused = _two_to_copy(sandbox, "easyadmin_uui_fm")
    name, password = sandbox.create_user(roles=["admin"], label="easyadmin_uui_theme")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    expect(page.locator(ROOT)).to_have_class(re.compile(r"\bea-dark\b") if theme == "dark"
                                             else re.compile(r"^(?!.*\bea-dark\b)"))
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    _tick(page, other).check()
    for field, value, words in (("tz", "Europe/Lundon", TZ_NOTE), ("email", "name.example.com", EMAIL_NOTE)):
        box, note = _input(page, source, field), _note(page, source, field)
        box.fill(value)
        expect(note).to_have_count(0)                     # not judged while it is first typed
        box.press("Tab")
        expect(note).to_have_text(words)
        expect(note).to_have_attribute("role", "alert")
        expect(box).to_have_attribute("aria-invalid", "true")
        expect(box).to_have_attribute("aria-describedby", note.get_attribute("id"))
        expect(_copy_button(page, source, field)).to_have_count(0)
        assert _colour(note) == DANGER[theme]
    expect(page.locator(ROOT + " .ea-save")).to_be_disabled()
    shot(page, "user_management-setting-bad-format-" + theme)
    assert_accessible(page, APP, VIEW, "bad-format-" + theme)
    # More wrong typing writes nothing to the note: it is an alert, and each write announces it again.
    box, note = _input(page, source, "tz"), _note(page, source, "tz")
    note.evaluate("""node => {
        window.eaNoteWrites = 0;
        new MutationObserver(list => { window.eaNoteWrites += list.length; })
            .observe(node, {childList: true, characterData: true, subtree: true});
    }""")
    box.press_sequentially("xy")
    expect(box).to_have_attribute("aria-invalid", "true")
    assert page.evaluate("window.eaNoteWrites") == 0
    # Right again: the mark goes while typing, and leaving stages the value and brings the button.
    email, email_note = _input(page, source, "email"), _note(page, source, "email")
    email.fill("name@example.com")
    expect(email_note).to_have_count(0)
    expect(email).not_to_have_attribute("aria-invalid", "true")
    email.blur()
    expect(_copy_button(page, source, "email")).to_have_text("Copy to 1 selected")
    message = _save(page, accept=False)
    assert message.endswith("1 setting cannot be saved as typed and is not included: %s / Time zone." % source)


def _open_with_short_rows(page, web, user):
    """The Settings tab showing three users with short names, so what a value brings makes its row
    visibly taller (a long name makes it tall enough already). The model is stubbed; nothing is saved."""
    def handle(route):
        response = route.fetch()
        document = response.json()
        source = [row for row in document["users"] if row["name"] == user][0]
        document["users"].extend(dict(source, name=name) for name in ("zz_a", "zz_b", "zz_c"))
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    _open_tab(page, "Settings")
    _filter_users(page, "zz_")


def _row_height(page, user):
    return _tick(page, user).locator("xpath=ancestor::tr[1]").bounding_box()["height"]


def test_a_click_on_a_row_below_right_after_a_bad_value_is_not_lost(page, web, user):
    """A real click: the note that leaving the field brings makes its row taller."""
    _open_with_short_rows(page, web, user)
    height = _row_height(page, "zz_a")
    _input(page, "zz_a", "tz").fill("Europe/Lundon")   # not left: the click is what ends the typing
    _tick(page, "zz_b").click()
    expect(_tick(page, "zz_b")).to_be_checked()
    expect(_note(page, "zz_a", "tz")).to_have_text(TZ_NOTE)
    assert _row_height(page, "zz_a") > height, "the premise"


def test_a_click_on_a_row_below_right_after_typing_is_not_lost(page, web, user):
    """A real click: the copy button that the typed value brings makes its row taller, which must not
    move the box under the pointer."""
    _open_with_short_rows(page, web, user)
    _tick(page, "zz_c").check()
    height = _row_height(page, "zz_a")
    _input(page, "zz_a", "tz").fill("Europe/London")   # not left: the click is what ends the typing
    _tick(page, "zz_b").click()
    expect(_tick(page, "zz_b")).to_be_checked()
    expect(_copy_button(page, "zz_a", "tz")).to_have_text("Copy to 2 selected")
    assert _row_height(page, "zz_a") > height, "the premise"
    # A tab pressed straight after typing opens too, though its strip is drawn anew with the new count.
    _input(page, "zz_a", "email").fill("a@example.com")
    page.locator(ROOT + ' .ea-tab').first.click()
    expect(page.locator(ROOT + " .ea-tab").first).to_have_attribute("aria-selected", "true")
    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 2 change(s)")


UNCHECKED_ROLES = ("Saved, but Splunk could not be asked for the user's roles to check them "
                   "(splunkd returned HTTP 503). Reload to see what Splunk holds.")


def test_a_save_that_could_not_be_checked_is_shown_saved_with_its_note(splunk, users_page, user, role, shot):
    """A read back cannot be made to fail on a real Splunk, so the save is made for real and only
    the note is put into its answer; the unit tests hold what the handler does when it fails."""
    page = users_page
    _box(page, user, role).check()

    def handle(route):
        if route.request.method != "POST":
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        document["results"][0]["message"] = UNCHECKED_ROLES
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/users?**", handle)

    page.locator(ROOT + " .ea-save").click()
    page.locator(ROOT + " .ea-review-apply").click()
    lines = page.locator(ROOT + " .ea-messages .ea-message.ea-info div")
    said = ["Updated 1 user(s).", "%s: %s" % (user, UNCHECKED_ROLES)]
    expect(lines).to_have_text(said)
    expect(page.locator(ROOT + " .ea-message.ea-info", has_text="Working...")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-message.ea-error")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-save")).to_be_disabled()   # nothing is left staged
    assert role in _roles(splunk, user)
    for theme in ("light", "dark"):
        page.locator(ROOT).evaluate("(root, dark) => root.classList.toggle('ea-dark', dark)", theme == "dark")
        shot(page, "user_management-unchecked-save-%s" % theme)

    # A row box with nothing of its own to say leaves the note where it is.
    _row_box(page, user).click()
    expect(page.locator(ROOT + " .ea-save")).to_be_enabled()
    expect(lines).to_have_text(said)


# ------------------------------------------------- a saved value, from the focused field (item 409)

def _three_in_london(sandbox, label):
    """Three users whose time zone is saved, read back before any page opens."""
    names = [sandbox.create_user(roles=["user"], label=label, tz="Europe/London")[0] for _ in range(3)]
    for name in names:
        assert _content(sandbox.client, name)["tz"] == "Europe/London", name
    return names


def test_a_saved_time_zone_is_copied_from_the_keyboard_and_saved(sandbox, open_view, splunk, shot):
    source = sandbox.create_user(roles=["user"], label="easyadmin_uui_sv", tz="Europe/London")[0]
    first, second = [sandbox.create_user(roles=["user"], label="easyadmin_uui_sv")[0] for _ in range(2)]
    assert _content(splunk, source)["tz"] == "Europe/London"
    assert not _content(splunk, first).get("tz")
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    _tick(page, first).check()
    _tick(page, second).check()
    button = _copy_button(page, source, "tz")
    expect(button).to_have_count(0)
    _input(page, source, "tz").focus()
    expect(button).to_have_text("Copy to 2 selected")
    page.keyboard.press("Tab")
    expect(button).to_be_focused()
    page.keyboard.press("Enter")
    expect(_input(page, first, "tz")).to_have_value("Europe/London")
    expect(_input(page, second, "tz")).to_have_value("Europe/London")
    expect(page.locator(ROOT + " .ea-save")).to_have_text("Save 2 change(s)")
    expect(button).to_be_focused()
    shot(page, "user_management-copied-saved")
    assert _save(page) == "Apply 2 change(s) to 2 user(s)?"
    for name in (source, first, second):
        assert _content(splunk, name)["tz"] == "Europe/London", name


def test_clicks_below_a_saved_values_button_land_where_they_are_aimed(sandbox, open_view):
    """The button goes as focus moves to a lower row, whose field must not slide under the pointer."""
    source = _three_in_london(sandbox, "easyadmin_uui_dc")[0]
    page = open_view(APP, VIEW, ready=READY)
    _open_tab(page, "Settings")
    _filter_users(page, _prefix(source))
    top, below, third = [n.strip() for n in page.locator(ROOT + " tbody .ea-user-name").all_inner_texts()]
    _tick(page, third).check()
    button = _copy_button(page, top, "tz")
    row = _tick(page, top).locator("xpath=ancestor::tr[1]")
    _input(page, top, "tz").click()
    expect(button).to_have_text("Copy to 1 selected")
    held = row.bounding_box()["height"]

    lower = _input(page, below, "tz")
    box = lower.bounding_box()
    page.mouse.move(box["x"] + 20, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.up()
    page.wait_for_timeout(200)      # a person's double-click: the page has time to redraw between
    page.mouse.down(click_count=2)
    page.mouse.up(click_count=2)
    expect(lower).to_be_focused()
    assert abs(lower.bounding_box()["y"] - box["y"]) <= 1, "the field moved under the pointer"
    assert lower.evaluate("e => e.selectionEnd - e.selectionStart") > 0, "the double-click selects text"
    expect(button).to_be_hidden()
    assert row.bounding_box()["height"] == held, "the place is kept"
    expect(page.locator(ROOT + " .ea-save")).to_be_disabled()
    page.mouse.move(2, 2)
    expect(button).to_have_count(0)
    assert row.bounding_box()["height"] < held, "the premise: the button made its row taller"

    _input(page, top, "tz").click()
    expect(button).to_be_visible()
    _tick(page, below).click()
    expect(_tick(page, below)).to_be_checked()
