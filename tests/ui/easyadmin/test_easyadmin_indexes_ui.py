"""UI tests for easyadmin's index management page, in a real browser.

The live tests prove the endpoint and its writes; these prove what only a browser shows: the table
renders, internal indexes are hidden until asked for, staged changes are marked and counted, a bad
value is told why and blocks Save, the review warns about lowering a limit, and a save lands in
splunkd.

The one index these tests change is ``splk_test`` (the sandbox does not track indexes), and only
by RAISING a limit; a finaliser puts the six settings back and reads them to prove it. The row is
found by its name cell with ``:text-is()``, never by a substring of the row.
"""

import csv
import json
import re
import urllib.parse

import pytest

from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import new_name
from easyadmin_ui_scan import assert_accessible

APP = "easyadmin"
VIEW = "index_management"
ROOT = "#easyadmin-indexes"
READY = ROOT + " table.ea-table"
INDEX = "splk_test"
FIELDS = ("frozenTimePeriodInSecs", "maxTotalDataSizeMB", "homePath.maxDataSizeMB",
          "coldPath.maxDataSizeMB", "maxDataSize", "maxHotBuckets")


def _input(page, field, index=INDEX):
    return page.locator('%s .ea-setting-input[data-index="%s"][data-field="%s"]' % (ROOT, index, field))


def _name_cell(page, index):
    return page.locator('%s th.ea-user .ea-user-name:text-is("%s")' % (ROOT, index))


def _cell(locator):
    return locator.locator("xpath=ancestor::td[1]")


def _classes(locator):
    return (locator.get_attribute("class") or "").split()


def _stage(page, field, value, index=INDEX):
    box = _input(page, field, index)
    box.fill(value)
    box.blur()


def _save_button(page):
    return page.locator(ROOT + " .ea-save")


def _values(client):
    path = "/services/data/indexes/%s" % urllib.parse.quote(INDEX, safe="")
    content = client.request("GET", path)["entry"][0]["content"]
    return {field: str(content[field]) for field in FIELDS}


@pytest.fixture
def splunk(sandbox):
    return sandbox.client


@pytest.fixture
def restored(splunk):
    """splk_test's six settings now; put back after the test and proven read back."""
    path = "/services/data/indexes/%s" % urllib.parse.quote(INDEX, safe="")
    entry = splunk.request("GET", path)["entry"][0]
    app = entry["acl"]["app"]
    original = _values(splunk)
    yield original
    splunk.request("POST", "/servicesNS/nobody/%s/data/indexes/%s" % (urllib.parse.quote(app, safe=""), INDEX), original)
    assert _values(splunk) == original, "splk_test was not put back"


@pytest.fixture
def index_page(open_view, restored):
    return open_view(APP, VIEW, ready=READY)


def test_the_page_loads_with_no_errors_and_the_documented_columns(index_page, page_log, shot):
    page = index_page
    shot(page, "index_management")
    assert _name_cell(page, INDEX).count() == 1
    heads = [t.strip().split("\n")[0] for t in page.locator(ROOT + " thead th").all_inner_texts()]
    # The editable settings first, after the name, so they are on screen when the page opens.
    # The tick column (item 280) has no heading text.
    assert heads == ["", "Index", "Retention (seconds)", "Max total size (MB)", "Max home size (MB)",
                     "Max cold size (MB)", "Max bucket size", "Max hot buckets", "Type", "App",
                     "Size (MB)", "Events", "Earliest event", "Latest event", "Home path", "Cold path"]
    assert page_log(page).page_errors == []


def test_the_pointer_row_shows_in_the_light_theme(index_page, shot):
    """Item 258: in the light theme a cell of the row under the pointer is painted #e9edf1, as on Role
    and User management, not the near-white #f7f9fa that hardly differs from the page (contrast 1.06)."""
    page = index_page
    page.evaluate("root => root.classList.remove('ea-dark')", page.locator(ROOT).element_handle())
    name = _name_cell(page, INDEX)
    cell = name.locator("xpath=ancestor::tr[1]/td[last()]")
    page.mouse.move(0, 0)
    resting = cell.evaluate("el => getComputedStyle(el).backgroundColor")
    name.hover()
    hovered = cell.evaluate("el => getComputedStyle(el).backgroundColor")
    assert hovered == "rgb(233, 237, 241)" and hovered != resting
    shot(page, "index_management-row-hover-light")


def test_internal_indexes_are_hidden_until_the_box_is_unticked(index_page):
    page = index_page
    assert _name_cell(page, "_internal").count() == 0
    assert "internal indexes are hidden" in page.locator(ROOT + " .ea-hidden-note").inner_text()
    page.locator(ROOT + " .ea-hide-internal").uncheck()
    assert _name_cell(page, "_internal").count() == 1
    assert page.locator(ROOT + " .ea-hidden-note").inner_text() == ""


def test_read_only_indexes_are_hidden_until_the_box_is_unticked(page, web, shot):
    """Item 279. The model is stubbed (render-only, nothing is saved): the test index is reported as
    one the account may not write, which is what the page tags read-only."""
    reason = "Your account may not write this index."

    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["indexes"]:
            if row["name"] == INDEX:
                row.update({"editable": False, "reason": reason})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/indexes?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    box = page.locator(ROOT + " label.ea-check:has(input.ea-hide-read-only)")
    assert box.inner_text().strip() == "Hide read-only indexes"
    assert page.locator(ROOT + " input.ea-hide-read-only").is_checked() is False
    assert _name_cell(page, INDEX).count() == 1
    page.locator(ROOT + " input.ea-hide-read-only").check()
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-hide="internal,readonly"]')
    assert _name_cell(page, INDEX).count() == 0
    note = page.locator(ROOT + " .ea-hidden-note").inner_text()
    assert 'read-only index is hidden. Untick "Hide read-only indexes" to show it.' in note \
        or 'read-only indexes are hidden. Untick "Hide read-only indexes" to show them.' in note
    shot(page, "index_management-hide-read-only")
    page.locator(ROOT + " input.ea-hide-read-only").uncheck()
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-hide="internal"]')
    assert _name_cell(page, INDEX).count() == 1
    assert "read-only" not in page.locator(ROOT + " .ea-hidden-note").inner_text()


def test_disabled_indexes_are_hidden_when_the_box_is_ticked(page, web, shot):
    """Item 281. The model is stubbed (render-only, nothing is saved): the test index is reported as
    disabled, so no index has to be disabled for the test."""
    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["indexes"]:
            if row["name"] == INDEX:
                row["disabled"] = True
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/indexes?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    label = page.locator(ROOT + " label.ea-check:has(input.ea-hide-disabled)")
    expect(label).to_have_text("Hide disabled indexes")
    box = page.locator(ROOT + " input.ea-hide-disabled")
    expect(box).not_to_be_checked()
    expect(_name_cell(page, INDEX)).to_have_count(1)
    box.check()
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-hide="internal,disabled"]')
    expect(_name_cell(page, INDEX)).to_have_count(0)
    note = page.locator(ROOT + " .ea-hidden-note")
    expect(note).to_contain_text(re.compile(
        'disabled (index is|indexes are) hidden\\. Untick "Hide disabled indexes" to show (it|them)\\.'))
    expect(page.locator(ROOT + " .ea-export")).to_have_text("Export filtered CSV")
    shot(page, "index_management-hide-disabled")
    box.uncheck()
    page.wait_for_selector(ROOT + ' .ea-table-wrap[data-hide="internal"]')
    expect(_name_cell(page, INDEX)).to_have_count(1)
    expect(note).not_to_contain_text("disabled")


def test_the_filter_narrows_the_rows_and_a_quoted_name_is_exact(index_page):
    page = index_page
    page.locator(ROOT + " .ea-filter").fill("splk_te")
    page.wait_for_selector('%s .ea-table-wrap[data-filter="splk_te"]' % ROOT)
    assert _name_cell(page, INDEX).count() == 1
    assert page.locator(ROOT + " tbody tr").count() == len(
        [n for n in page.locator(ROOT + " th.ea-user .ea-user-name").all_inner_texts() if "splk_te" in n])
    page.locator(ROOT + " .ea-filter").fill("nosuchindexanywhere")
    page.wait_for_selector('%s .ea-table-wrap[data-filter="nosuchindexanywhere"]' % ROOT)
    assert "No indexes match these filters" in page.locator(ROOT + " .ea-empty").inner_text()
    page.locator(ROOT + " .ea-filter").fill('"%s"' % INDEX)
    page.wait_for_selector('%s .ea-table-wrap[data-filter=\'"%s"\']' % (ROOT, INDEX))
    assert page.locator(ROOT + " tbody tr").count() == 1


def test_typing_stages_a_change_counts_it_and_the_x_discards_it(index_page, restored):
    page = index_page
    assert _save_button(page).is_disabled()
    _stage(page, "maxHotBuckets", "9" if restored["maxHotBuckets"] != "9" else "10")
    assert "ea-changed" in _classes(_cell(_input(page, "maxHotBuckets")))
    assert _save_button(page).inner_text().strip() == "Save 1 change(s)"
    page.locator('%s .ea-discard-one[data-index="%s"][data-field="maxHotBuckets"]' % (ROOT, INDEX)).click()
    assert _input(page, "maxHotBuckets").input_value() == restored["maxHotBuckets"]
    assert "ea-changed" not in _classes(_cell(_input(page, "maxHotBuckets")))
    assert _save_button(page).is_disabled()


def test_typing_the_loaded_value_back_unstages_it(index_page, restored):
    page = index_page
    _stage(page, "maxHotBuckets", "11")
    _stage(page, "maxHotBuckets", restored["maxHotBuckets"])
    assert _save_button(page).is_disabled()


def test_discard_changes_drops_everything_staged(index_page, restored):
    page = index_page
    _stage(page, "maxHotBuckets", "11")
    _stage(page, "maxDataSize", "auto_high_volume" if restored["maxDataSize"] != "auto_high_volume" else "auto")
    assert _save_button(page).inner_text().strip() == "Save 2 change(s)"
    page.locator(ROOT + " .ea-discard").click()
    assert _save_button(page).is_disabled()
    assert _input(page, "maxHotBuckets").input_value() == restored["maxHotBuckets"]


@pytest.mark.parametrize("value, reason", [
    ("abc", "Not a valid value."),
    ("-4", "Cannot be negative."),
    ("0", "Must be at least 1."),
])
def test_a_bad_value_says_why_and_blocks_save(index_page, value, reason):
    page = index_page
    _stage(page, "maxHotBuckets", value)
    box = _input(page, "maxHotBuckets")
    assert box.get_attribute("aria-invalid") == "true"
    note = _cell(box).locator(".ea-setting-problem")
    assert note.inner_text().startswith(reason)
    assert _save_button(page).is_disabled()
    # Fixing it clears the note and the block.
    _stage(page, "maxHotBuckets", "11")
    assert _cell(box).locator(".ea-setting-problem").count() == 0
    assert box.get_attribute("aria-invalid") is None
    assert not _save_button(page).is_disabled()


def test_retention_says_about_how_many_days(index_page):
    page = index_page
    _stage(page, "frozenTimePeriodInSecs", "864000")
    assert _cell(_input(page, "frozenTimePeriodInSecs")).locator(".ea-setting-help").inner_text() == "about 10 days"


def test_the_review_warns_when_a_limit_is_lowered_and_applies_nothing(index_page, restored, splunk, shot):
    page = index_page
    # Staged only: the review is closed with Keep editing, so no limit is ever lowered on the target.
    _stage(page, "frozenTimePeriodInSecs", "100")
    _save_button(page).click()
    page.wait_for_selector(ROOT + " .ea-review")
    shot(page, "index_management-review")
    line = page.locator(ROOT + " .ea-review-line")
    assert line.count() == 1
    text = line.inner_text()
    assert "Retention (seconds)" in text and restored["frozenTimePeriodInSecs"] in text and "100" in text
    assert "Lower than now: Splunk may freeze older data at its next check" in text
    page.locator(ROOT + " .ea-review-keep").click()
    page.locator(ROOT + " .ea-review").wait_for(state="detached")
    assert _values(splunk) == restored


def test_a_raised_value_is_saved_and_the_reloaded_page_shows_it(index_page, restored, splunk, shot):
    page = index_page
    wanted = str(int(restored["maxTotalDataSizeMB"]) + 1000)
    _stage(page, "maxTotalDataSizeMB", wanted)
    _save_button(page).click()
    page.wait_for_selector(ROOT + " .ea-review")
    assert "Lower than now" not in page.locator(ROOT + " .ea-review").inner_text()
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    page.locator(ROOT + " .ea-message.ea-info", has_text="Working...").wait_for(state="detached")
    page.wait_for_selector(READY)
    shot(page, "index_management-saved")
    assert page.locator(ROOT + " .ea-message.ea-success").inner_text().strip() == "Updated 1 index(es)."
    assert _values(splunk)["maxTotalDataSizeMB"] == wanted
    assert _input(page, "maxTotalDataSizeMB").input_value() == wanted
    assert _save_button(page).is_disabled()


def test_export_downloads_one_row_per_shown_index(index_page, restored):
    page = index_page
    with page.expect_download() as info:
        page.locator(ROOT + " button.ea-export").click()
    download = info.value
    assert re.match(r"^easyadmin-indexes-\d{4}-\d{2}-\d{2}\.csv$", download.suggested_filename)
    with open(download.path(), encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][:8] == ["index", "app", "type", "disabled", "size_mb", "events", "earliest", "latest"]
    assert rows[0][8:14] == list(FIELDS)
    mine = [r for r in rows[1:] if r[0] == INDEX]
    assert len(mine) == 1
    assert [mine[0][8 + i] for i in range(6)] == [restored[f] for f in FIELDS]
    assert not any(r[0].startswith("_") for r in rows[1:]), "internal indexes are hidden, so not exported"
    assert "Exported easyadmin-indexes-" in page.locator(ROOT + " .ea-message.ea-info").inner_text()


def test_a_user_without_indexes_edit_sees_the_page_read_only(sandbox, web, shot, restored):
    viewer_role = sandbox.create_role(label="easyadmin_ixui_ro", imported_roles="user")
    name, password = sandbox.create_user(roles=[viewer_role], label="easyadmin_ixui_ro")
    # The app is visible to admin and sc_admin only; open it to this role.
    current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
    readers = list((current.get("perms") or {}).get("read") or [])
    sandbox.set_app_permissions(APP, read=readers + [viewer_role])
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    shot(page, "index_management-read-only")
    info = page.locator(ROOT + " .ea-message.ea-info").inner_text()
    assert "You can see indexes but not change them: your roles do not have the indexes_edit capability." in info
    assert page.locator(ROOT + " .ea-save").count() == 0
    # Every row is read-only without indexes_edit, so the box would only empty the page.
    assert page.locator(ROOT + " .ea-hide-read-only").count() == 0
    assert _input(page, "maxHotBuckets").is_disabled()
    # Copying needs indexes_edit, so there is no column of tick boxes to explain.
    assert page.locator(ROOT + " .ea-select-row").count() == 0
    assert page.locator(ROOT + " .ea-select-all").count() == 0


# ------------------------------------------- copy a staged value to selected indexes (item 280)

def _tick(page, index):
    return page.locator('%s input.ea-select-row[data-index="%s"]' % (ROOT, index))


def _copy_button(page, index, field):
    return page.locator('%s .ea-copy-selected[data-index="%s"][data-field="%s"]' % (ROOT, index, field))


def _theme(page, theme):
    page.evaluate("([root, dark]) => root.classList.toggle('ea-dark', dark)",
                  [page.locator(ROOT).element_handle(), theme == "dark"])


def test_a_staged_value_is_copied_to_a_selected_index_and_both_are_saved(index_page, restored, index_sandbox,
                                                                         splunk, shot):
    page = index_page
    clone = new_name("eaixcp")
    index_sandbox.track(clone)
    page.locator('%s .ea-clone[data-index="%s"]' % (ROOT, INDEX)).click()
    page.locator(ROOT + " .ea-new-index-name").fill(clone)
    page.locator(ROOT + " .ea-new-index-stage").click()
    # Raised, never lowered: the target index is a real one.
    wanted = str(int(restored["maxTotalDataSizeMB"]) + 1000)
    _stage(page, "maxTotalDataSizeMB", wanted)
    button = _copy_button(page, INDEX, "maxTotalDataSizeMB")
    expect(button).to_be_hidden()                       # nothing else is selected yet
    _tick(page, clone).check()
    expect(button).to_have_text("Copy to 1 selected")
    expect(button).to_have_attribute("aria-label", "Copy to 1 selected: Max total size (MB) %s to 1 selected index" % wanted)
    for theme in ("light", "dark"):
        _theme(page, theme)
        colour = button.evaluate("el => getComputedStyle(el).color")
        assert colour == ("rgb(26, 28, 32)" if theme == "light" else "rgb(230, 233, 237)")
        shot(page, "index_management-copy-button-" + theme)
    button.click()
    expect(_input(page, "maxTotalDataSizeMB", clone)).to_have_value(wanted)
    expect(page.locator(ROOT + " .ea-message.ea-info")).to_contain_text(
        "Copied Max total size (MB) %s to 1 selected index." % wanted)
    expect(_save_button(page)).to_have_text("Save 2 change(s)")
    expect(button).to_be_focused()
    for theme in ("light", "dark"):
        _theme(page, theme)
        shot(page, "index_management-copied-" + theme)
    _save_button(page).click()
    page.wait_for_selector(ROOT + " .ea-review")
    lines = page.locator(ROOT + " .ea-review-line")
    expect(lines).to_have_count(2)
    shot(page, "index_management-copy-review")
    page.locator(ROOT + " .ea-review-apply").click()
    page.wait_for_selector(ROOT + " .ea-message.ea-success, " + ROOT + " .ea-message.ea-error")
    expect(page.locator(ROOT + " .ea-message.ea-info", has_text="Working...")).to_have_count(0)
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_text("Created 1 index(es). Updated 1 index(es).")
    assert _values(splunk)["maxTotalDataSizeMB"] == wanted
    path = "/services/data/indexes/%s" % urllib.parse.quote(clone, safe="")
    assert str(splunk.request("GET", path)["entry"][0]["content"]["maxTotalDataSizeMB"]) == wanted
    # The ticked clone is a saved row now and is still ticked.
    expect(_tick(page, clone)).to_be_checked()


def test_the_tick_box_of_a_read_only_index_is_disabled_and_says_why(page, web, shot):
    reason = "Your account may not write this index."

    def handle(route):
        response = route.fetch()
        document = response.json()
        for row in document["indexes"]:
            if row["name"] == INDEX:
                row.update({"editable": False, "reason": reason})
        route.fulfill(response=response, body=json.dumps(document),
                      headers=dict(response.headers, **{"content-type": "application/json"}))
    page.route("**/services/easyadmin/indexes?**", handle)
    try:
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail(str(exc))
    expect(_tick(page, INDEX)).to_be_disabled()
    expect(_tick(page, INDEX)).to_have_attribute("title", reason)
    expect(_tick(page, INDEX).locator("xpath=ancestor::td[1]")).to_have_attribute("title", reason)
    select_all = page.locator(ROOT + " input.ea-select-all")
    # Every other row can be ticked, so the header box is usable and half-ticks for a part.
    if page.locator(ROOT + " input.ea-select-row:enabled").count():
        page.locator(ROOT + " input.ea-select-row:enabled").first.check()
        expect(select_all).to_have_js_property("indeterminate", True)
    shot(page, "index_management-read-only-tick")


def test_the_tick_and_name_columns_stay_put_when_the_table_scrolls_sideways(index_page, shot):
    page = index_page
    wrap = page.locator(ROOT + " .ea-table-wrap")
    row = '%s tr:has(th.ea-user .ea-user-name:text-is("%s"))' % (ROOT, INDEX)
    tick, name = page.locator(row + " td.ea-select-cell"), page.locator(row + " th.ea-user")
    before = [tick.bounding_box(), name.bounding_box()]
    assert abs(before[1]["x"] - (before[0]["x"] + before[0]["width"])) <= 1, "no gap or overlap"
    wrap.evaluate("el => { el.scrollLeft = 600; }")
    expect(wrap).to_have_js_property("scrollLeft", 600)
    after = [tick.bounding_box(), name.bounding_box()]
    assert [round(b["x"]) for b in after] == [round(b["x"]) for b in before]
    assert abs(after[1]["x"] - (after[0]["x"] + after[0]["width"])) <= 1
    head = page.locator(ROOT + " thead th.ea-select-head").bounding_box()
    assert round(head["x"]) == round(after[0]["x"])
    shot(page, "index_management-scrolled-sideways")


def test_index_copy_pressed_straight_after_typing_copies_the_new_value(index_page):
    """A real click while the last copy's message shows: it must not move the button from under the
    pointer (item 284). A staged clone is the target; nothing is saved."""
    page = index_page
    clone = new_name("eaixcq")
    page.locator('%s .ea-clone[data-index="%s"]' % (ROOT, INDEX)).click()
    page.locator(ROOT + " .ea-new-index-name").fill(clone)
    page.locator(ROOT + " .ea-new-index-stage").click()
    _stage(page, "maxHotBuckets", "7")
    _tick(page, clone).check()
    button = _copy_button(page, INDEX, "maxHotBuckets")
    button.click()
    message = page.locator(ROOT + " .ea-message.ea-info")
    expect(message).to_contain_text("Copied Max hot buckets 7 to 1 selected index.")
    _input(page, "maxHotBuckets").fill("9")          # not left: the click is what ends the typing
    button.click()
    expect(message).to_contain_text("Copied Max hot buckets 9 to 1 selected index.")
    expect(_input(page, "maxHotBuckets", clone)).to_have_value("9")


# ------------------------------------------------- a saved value, from the focused field (item 409)

def _three_indexes(sandbox, label):
    """Three throwaway indexes with a saved bucket count; returns the prefix they share. Only these
    are ticked or saved to."""
    names = [sandbox.create_index("search", label=label, maxHotBuckets="5") for _ in range(3)]
    for name in names:
        path = "/services/data/indexes/%s" % urllib.parse.quote(name, safe="")
        assert str(sandbox.client.request("GET", path)["entry"][0]["content"]["maxHotBuckets"]) == "5", name
    return names[0].rsplit("_", 1)[0] + "_"


def _rows_of(page, prefix):
    page.locator(ROOT + " .ea-filter").fill(prefix)
    page.wait_for_selector('%s .ea-table-wrap[data-filter="%s"]' % (ROOT, prefix))
    names = [n.strip() for n in page.locator(ROOT + " tbody th.ea-user .ea-user-name").all_inner_texts()]
    assert len(names) == 3 and all(name.startswith(prefix) for name in names), names
    return names


def test_a_saved_bucket_count_is_copied_from_the_keyboard_and_saved(sandbox, open_view, shot):
    source = sandbox.create_index("search", label="eaixsv", maxHotBuckets="5")
    targets = [sandbox.create_index("search", label="eaixsv", maxHotBuckets="3") for _ in range(2)]
    page = open_view(APP, VIEW, ready=READY)
    prefix = source.rsplit("_", 1)[0] + "_"
    _rows_of(page, prefix)      # waits: the filtered redraw, a moment later, would take the focus
    for name in targets:
        _tick(page, name).check()
    button = _copy_button(page, source, "maxHotBuckets")
    expect(button).to_have_count(0)
    _input(page, "maxHotBuckets", source).focus()
    expect(button).to_have_text("Copy to 2 selected")
    for theme in ("light", "dark"):
        _theme(page, theme)
        colour = button.evaluate("el => getComputedStyle(el).color")
        assert colour == ("rgb(26, 28, 32)" if theme == "light" else "rgb(230, 233, 237)")
        assert button.bounding_box()["height"] >= 24
        shot(page, "index_management-copy-saved-" + theme)
        assert_accessible(page, APP, VIEW, "copy-saved-" + theme)
    page.keyboard.press("Tab")
    expect(button).to_be_focused()
    page.keyboard.press("Enter")
    for name in targets:
        expect(_input(page, "maxHotBuckets", name)).to_have_value("5")
    expect(_save_button(page)).to_have_text("Save 2 change(s)")
    expect(button).to_be_focused()
    _save_button(page).click()
    page.wait_for_selector(ROOT + " .ea-review")
    page.locator(ROOT + " .ea-review-apply").click()
    expect(page.locator(ROOT + " .ea-message.ea-success")).to_have_text("Updated 2 index(es).")
    for name in [source] + targets:
        path = "/services/data/indexes/%s" % urllib.parse.quote(name, safe="")
        assert str(sandbox.client.request("GET", path)["entry"][0]["content"]["maxHotBuckets"]) == "5", name


def test_clicks_below_a_saved_values_button_land_where_they_are_aimed(sandbox, open_view):
    """The button goes as focus moves to a lower row, whose field must not slide under the pointer.
    Retention has a note under its field, so there the button makes the row taller than the index
    name beside it already does."""
    prefix = _three_indexes(sandbox, "eaixdc")
    page = open_view(APP, VIEW, ready=READY)
    top, below, third = _rows_of(page, prefix)
    _tick(page, third).check()
    button = _copy_button(page, top, "frozenTimePeriodInSecs")
    row = _tick(page, top).locator("xpath=ancestor::tr[1]")
    _input(page, "frozenTimePeriodInSecs", top).click()
    expect(button).to_have_text("Copy to 1 selected")
    held = row.bounding_box()["height"]

    lower = _input(page, "frozenTimePeriodInSecs", below)
    lower.scroll_into_view_if_needed()
    box = lower.bounding_box()
    page.mouse.move(box["x"] + 8, box["y"] + box["height"] / 2)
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
    expect(_save_button(page)).to_be_disabled()
    page.mouse.move(2, 2)
    expect(button).to_have_count(0)
    assert row.bounding_box()["height"] < held, "the premise: the button made its row taller"

    _input(page, "frozenTimePeriodInSecs", top).click()
    expect(button).to_be_visible()
    _tick(page, below).click()
    expect(_tick(page, below)).to_be_checked()
