"""UI tests for New index and Clone on the index management page (item 200), in a real browser.

Every index is a ``splktest_`` name, tracked by the ``index_sandbox`` fixture before the page saves
it (tests/easyadmin_index_sandbox.py): it deletes what a test created, pass or fail, in the app that
defines it, and asserts it is gone. The only
other index these tests touch is ``splk_test``, cloned from and never written. After a save the test
reads splunkd itself, not only the page. Nothing here creates an index called ``default``.
"""

import urllib.parse

import pytest

from splk import ui as splk_ui
from splk.sandbox import new_name

from test_easyadmin_indexes_ui import APP, FIELDS, INDEX, READY, ROOT, VIEW, _input, _name_cell, _save_button

OPEN = ROOT + " .ea-new-index-open"
FORM = ROOT + " .ea-new-index"
NAME = FORM + " input.ea-new-index-name"
STAGE = FORM + " .ea-new-index-stage"
CANCEL = FORM + " .ea-new-index-cancel"
NOTE = FORM + " .ea-new-index-note"
TYPE = FORM + " select.ea-new-index-type"
APP_SELECT = FORM + " select.ea-new-index-app"

# --ea-changed in each palette (easyadmin_indexes.css): the amber every unsaved change uses.
CHANGED = {"light": "rgb(184, 110, 0)", "dark": "rgb(240, 160, 48)"}
DANGER = {"light": "rgb(176, 40, 27)", "dark": "rgb(255, 138, 128)"}


def _quote(name):
    return urllib.parse.quote(name, safe="")


@pytest.fixture
def splunk(sandbox):
    return sandbox.client


@pytest.fixture
def create_page(open_view):
    return open_view(APP, VIEW, ready=READY)


def _entry(splunk, name):
    return splunk.request("GET", "/servicesNS/-/-/data/indexes/%s" % _quote(name))["entry"][0]


def _new_row(page, name):
    return page.locator('%s th.ea-row-new:has(.ea-user-name:text-is("%s"))' % (ROOT, name))


def _stage(page, name):
    page.locator(OPEN).click()
    page.locator(NAME).fill(name)
    page.locator(STAGE).click()


def _apply(page):
    """Save, read the review, Apply, and wait until the reloaded table is shown."""
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_selector(ROOT + " .ea-review")
    summary = page.locator(ROOT + " .ea-review-summary").inner_text()
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    return summary


def test_new_index_stages_a_badged_row_first_and_save_creates_it(create_page, index_sandbox, splunk, shot):
    page = create_page
    name = new_name("eaixui")
    index_sandbox.track(name)
    page.locator(OPEN).click()
    assert page.locator(STAGE).is_disabled()                  # nothing typed: disabled, no error yet
    assert page.locator(NOTE).count() == 0
    assert "ea-new-index-name" in page.evaluate("() => document.activeElement.className")
    shot(page, "index_management-new-index-form")
    page.locator(NAME).fill(name)
    assert page.locator(STAGE).is_enabled()
    page.locator(APP_SELECT).select_option("easyadmin")
    page.locator(STAGE).click()

    assert page.locator(FORM).count() == 0
    row = _new_row(page, name)
    assert row.count() == 1
    first = page.locator(ROOT + " tbody tr th .ea-user-name").first
    assert first.inner_text() == name                        # at the top of the table
    from playwright.sync_api import expect
    expect(row.locator(".ea-badge-new")).to_have_text("new")
    assert 'Staged a new index "%s". Save to create it.' % name in page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert _save_button(page).inner_text().strip() == "Save 1 change(s)"
    assert "ea-save" in page.evaluate("() => document.activeElement.className")
    field = _input(page, "maxHotBuckets", name)
    assert field.get_attribute("placeholder") == "Splunk default" and field.input_value() == ""
    field.fill("6")
    field.blur()
    shot(page, "index_management-staged-index")

    summary = _apply(page)
    assert summary == "Create 1 new index(es)?"
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Created 1 index(es)."
    assert _new_row(page, name).count() == 0                  # an ordinary saved row now
    assert _name_cell(page, name).count() == 1
    assert _input(page, "maxHotBuckets", name).input_value() == "6"
    entry = _entry(splunk, name)
    assert entry["acl"]["app"] == "easyadmin" and entry["content"]["datatype"] == "event"
    assert str(entry["content"]["maxHotBuckets"]) == "6"


def test_a_metrics_index_is_created_as_metrics(create_page, index_sandbox, splunk):
    page = create_page
    name = new_name("eaixuim")
    index_sandbox.track(name)
    page.locator(OPEN).click()
    page.locator(NAME).fill(name)
    page.locator(TYPE).select_option("metric")
    page.locator(STAGE).click()
    _apply(page)
    assert _entry(splunk, name)["content"]["datatype"] == "metric"
    row = page.locator('%s tbody tr:has(th .ea-user-name:text-is("%s"))' % (ROOT, name))
    assert "Metrics" in row.inner_text()


@pytest.mark.parametrize("typed, sentence", [
    ("Main", "Use lower case: Splunk refuses capitals in index names."),
    ("_x", 'Start with a lower-case letter or a digit: names starting with "_" or "-" are Splunk\'s own.'),
    ("x.y", 'Use lower-case letters, digits, "_" and "-" only.'),
    ("default", '"default" is reserved by Splunk and cannot name an index.'),
    ("kvstore", '"kvstore" is reserved by Splunk and cannot name an index.'),
    (INDEX, 'An index named "%s" already exists.' % INDEX),
    ("defaultdb", 'Splunk would keep this index in the folder $SPLUNK_DB/defaultdb, which index "main" already uses.'),
    ("a" * 101, "An index name can be at most 100 characters."),
])
def test_a_bad_name_says_why_as_it_is_typed_and_cannot_be_staged(create_page, typed, sentence):
    page = create_page
    page.locator(OPEN).click()
    page.locator(NAME).fill(typed)
    note = page.locator(NOTE)
    assert note.inner_text() == sentence
    assert note.get_attribute("role") == "alert"
    assert page.locator(NAME).get_attribute("aria-invalid") == "true"
    assert page.locator(NAME).get_attribute("aria-describedby") == note.get_attribute("id")
    assert page.locator(STAGE).is_disabled() and page.locator(STAGE).get_attribute("title") == sentence
    page.locator(NAME).press("Enter")                         # Enter cannot stage it either
    assert page.locator(ROOT + " .ea-badge-new").count() == 0
    page.locator(NAME).fill("splktest_fine")                  # fixing it clears the note
    assert page.locator(NOTE).count() == 0
    assert page.locator(NAME).get_attribute("aria-invalid") is None
    assert page.locator(STAGE).is_enabled()


def test_a_name_staged_twice_is_refused_in_words(create_page):
    page = create_page
    _stage(page, "splktest_twice")
    page.locator(OPEN).click()
    page.locator(NAME).fill("splktest_twice")
    assert page.locator(NOTE).inner_text() == 'A new index named "splktest_twice" is already staged.'


def test_clone_copies_the_type_and_settings_and_saves_a_new_index(create_page, index_sandbox, splunk, shot):
    page = create_page
    source = _entry(splunk, INDEX)["content"]
    page.locator('%s .ea-clone[data-index="%s"]' % (ROOT, INDEX)).click()
    assert page.locator(FORM + " .ea-new-index-title").inner_text() == "Clone " + INDEX
    assert page.locator(NAME).input_value() == INDEX + "_copy"
    assert page.locator(FORM + " .ea-new-index-fixed").inner_text() == "Events, as " + INDEX
    assert page.locator(TYPE).count() == 0                    # the type is the source's, not a choice
    shot(page, "index_management-clone-form")
    name = new_name("eaixuic")
    index_sandbox.track(name)
    page.locator(NAME).fill(name)
    page.locator(STAGE).click()
    expect_row = _new_row(page, name)
    assert expect_row.count() == 1
    from playwright.sync_api import expect
    expect(expect_row.locator(".ea-badge-new")).to_have_text("new, copy of " + INDEX)
    for field in FIELDS:
        assert _input(page, field, name).input_value() == str(source[field])
    box = _input(page, "maxHotBuckets", name)
    box.fill("9" if str(source["maxHotBuckets"]) != "9" else "10")
    box.blur()
    wanted = box.input_value()
    _apply(page)
    clone = _entry(splunk, name)["content"]
    assert clone["datatype"] == source["datatype"]
    assert str(clone["maxHotBuckets"]) == wanted
    for field in FIELDS:
        if field != "maxHotBuckets":
            assert str(clone[field]) == str(source[field]), field
    assert _input(page, "maxHotBuckets", name).input_value() == wanted


def test_a_clone_of_an_index_in_an_app_that_cannot_be_offered_says_why(create_page):
    page = create_page
    page.locator(ROOT + " .ea-hide-internal").uncheck()
    page.locator('%s .ea-clone[data-index="_internal"]' % ROOT).click()
    help_text = page.locator(FORM + " .ea-new-index-help").inner_text()
    assert 'is defined in the app "system", which is not an app you can create indexes in' in help_text
    assert page.locator(APP_SELECT).input_value() == "search"


def test_the_row_x_and_the_review_x_discard_a_new_index(create_page, shot):
    page = create_page
    _stage(page, "splktest_gone_a")
    _stage(page, "splktest_gone_b")
    assert _new_row(page, "splktest_gone_a").count() == 1 and _new_row(page, "splktest_gone_b").count() == 1
    page.locator('%s .ea-discard-new[data-index="splktest_gone_a"]' % ROOT).click()
    assert _new_row(page, "splktest_gone_a").count() == 0
    assert 'Discarded the new index "splktest_gone_a".' in page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert _save_button(page).inner_text().strip() == "Save 1 change(s)"
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_selector(ROOT + " .ea-review")
    shot(page, "index_management-review-new-index")
    line = page.locator(ROOT + " .ea-review-line")
    assert line.count() == 1
    assert "Create index" in line.inner_text() and "Events index in app search" in line.inner_text()
    page.locator(ROOT + " .ea-review-discard").click()
    assert _new_row(page, "splktest_gone_b").count() == 0
    assert page.locator(ROOT + " .ea-review").count() == 0
    assert _save_button(page).is_disabled()


def test_cancel_and_escape_close_the_form_and_give_focus_back(create_page):
    page = create_page
    page.locator(OPEN).click()
    page.locator(NAME).fill("splktest_never")
    page.locator(CANCEL).click()
    assert page.locator(FORM).count() == 0 and page.locator(ROOT + " .ea-badge-new").count() == 0
    assert "ea-new-index-open" in page.evaluate("() => document.activeElement.className")
    page.locator('%s .ea-clone[data-index="%s"]' % (ROOT, INDEX)).click()
    page.locator(NAME).press("Escape")
    assert page.locator(FORM).count() == 0
    assert page.evaluate("() => document.activeElement.getAttribute('aria-label')") == "Clone " + INDEX
    assert _save_button(page).is_disabled()


def test_discard_changes_drops_a_staged_index(create_page):
    page = create_page
    _stage(page, "splktest_dropme")
    page.locator(ROOT + " .ea-discard").click()
    assert page.locator(ROOT + " .ea-badge-new").count() == 0 and _save_button(page).is_disabled()


def test_leaving_with_only_a_staged_index_asks_first(create_page):
    page = create_page
    _stage(page, "splktest_leaving")
    seen = []

    def answer(dialog):
        seen.append(dialog.type)
        dialog.accept()
    page.on("dialog", answer)
    page.close(run_before_unload=True)
    page.wait_for_event("close")
    assert seen == ["beforeunload"]


def test_a_name_made_elsewhere_after_staging_is_refused_for_that_index_and_the_other_is_created(create_page, index_sandbox, splunk):
    page = create_page
    taken = new_name("eaixuit")
    other = new_name("eaixuio")
    index_sandbox.track(taken)
    index_sandbox.track(other)
    _stage(page, taken)
    _stage(page, other)
    splunk.request("POST", "/servicesNS/nobody/search/data/indexes", {"name": taken})
    page.locator(ROOT + " .ea-save").click()
    page.wait_for_selector(ROOT + " .ea-review")
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-error")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    message = page.locator(ROOT + " .ea-message.ea-error").inner_text()
    assert "Created 1 index(es). 1 could not be saved" in message
    assert '%s: Not created: An index named "%s" already exists.' % (taken, taken) in message
    # The refused name exists in Splunk now, so its staged row is dropped, and the page says so.
    assert 'Splunk now has an index named "%s"' % taken in message
    assert _new_row(page, taken).count() == 0 and _new_row(page, other).count() == 0
    assert _name_cell(page, other).count() == 1
    assert _entry(splunk, other)["acl"]["app"] == "search"


def test_the_filter_hides_a_staged_row_and_says_so_but_hide_internal_does_not(create_page):
    page = create_page
    page.locator(ROOT + " .ea-filter").fill(INDEX)
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, INDEX))
    _stage(page, "splktest_filtered")
    assert _new_row(page, "splktest_filtered").count() == 0
    assert 'The filter "%s" hides it. Clear the filter to see it.' % INDEX in \
        page.locator(ROOT + " .ea-message.ea-info").inner_text()
    page.locator(ROOT + " .ea-filter").fill("")
    page.wait_for_selector('%s .ea-table-wrap[data-filter=""]' % ROOT)
    assert _new_row(page, "splktest_filtered").count() == 1
    assert page.locator(ROOT + " .ea-hide-internal").is_checked()


def test_export_leaves_a_staged_index_out_and_says_so(create_page):
    page = create_page
    _stage(page, "splktest_exported")
    with page.expect_download() as info:
        page.locator(ROOT + " button.ea-export").click()
    with open(info.value.path(), encoding="utf-8-sig") as handle:
        assert "splktest_exported" not in handle.read()
    assert "1 staged new index(es) were left out" in page.locator(ROOT + " .ea-message.ea-info").inner_text()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_staged_index_is_outlined_and_badged_in_both_themes(create_page, theme, shot):
    page = create_page
    name = "splktest_theme_" + theme
    _stage(page, name)
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])
    header = _new_row(page, name)
    style = header.evaluate("el => { const s = getComputedStyle(el); return {style: s.outlineStyle, colour: s.outlineColor}; }")
    assert style == {"style": "dashed", "colour": CHANGED[theme]}
    assert header.locator(".ea-badge-new").inner_text() == "new"   # the mark is text, not colour alone
    shot(page, "index_management-staged-index-" + theme)
    page.locator(OPEN).click()
    page.locator(NAME).fill("Bad")
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])
    colour = page.locator(NOTE).evaluate("node => getComputedStyle(node).color")
    assert colour == DANGER[theme]
    shot(page, "index_management-form-error-" + theme)


def test_a_read_only_user_has_neither_new_index_nor_clone(web, sandbox):
    viewer_role = sandbox.create_role(label="easyadmin_ixcui_ro", imported_roles="user")
    name, password = sandbox.create_user(roles=[viewer_role], label="easyadmin_ixcui_ro")
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer_role])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    assert page.locator(OPEN).count() == 0
    assert page.locator(ROOT + " .ea-clone").count() == 0
