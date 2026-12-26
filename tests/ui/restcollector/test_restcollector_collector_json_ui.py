"""UI tests of the 'Configure as JSON' view of the collector form (restcollector's Inputs page), in a real
browser against a real splunkd.

The node harness tests (tests/test_restcollector_collector_json_scripts.py) prove the reading and writing of
the document on hostile input. These prove what only the browser and splunkd show: the JSON is built from
what the endpoint gives and holds no secret value (an account that holds secrets is named, never opened),
what is edited and saved in it is what splunkd then holds, and a refusal leaves the stanza alone.

Every collector the page makes is tracked before the save is clicked (``splktest_`` names).
"""

import json
import re

from playwright.sync_api import expect

from splk.sandbox import modinput_name, new_name

from restcollector_ui_helpers import APP, SCHEME

VIEW = "inputs"
ROOT = "#restcollector-inputs"
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
URL = "https://splktest.invalid/v1/items"
JSON_TEXT = "#rc-json-text"


def _row(page, stanza):
    return page.locator('%s tr[data-name="%s"]' % (ROOT, stanza))


def _new_name(sandbox):
    name = new_name("rcjson")
    sandbox.track("modinput", modinput_name(SCHEME, name))
    return name


def _open_json(page):
    page.locator("#rc-view-json").click()
    expect(page.locator(JSON_TEXT)).to_be_visible()
    expect(page.locator(JSON_TEXT)).to_have_value(re.compile(r'"settings"'))
    return json.loads(page.locator(JSON_TEXT).input_value())


def test_the_json_never_carries_a_secret_value_of_the_account_the_collector_names(
        collector, accounts, open_view, shot, page_log):
    password = "Pw-ui-json-5513-zT"
    apikey = "key-ui-json-7741-qW"
    account = accounts.create(authentication="basic", username="u", password=password, secrets={"apikey": apikey})
    headers = json.dumps([{"name": "X-Key", "value": "${secret:apikey}"}])
    made = collector(account=account, collect_headers=headers)
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-edit").click()
    document = _open_json(page)
    text = page.locator(JSON_TEXT).input_value()
    assert document["name"] == made.stanza
    assert document["settings"]["account"] == account
    assert document["settings"]["collect_headers"] == [{"name": "X-Key", "value": "${secret:apikey}"}]
    for value in (password, apikey):
        assert value not in text, "a secret value is in the JSON"
        assert value not in page.content(), "a secret value is on the page"
    # The account's own secrets are not even named as markers: they belong to the account form.
    assert "secrets" not in document and "password" not in text
    shot(page, "collector-json-edit")
    assert page_log(page).page_errors == []


def test_the_json_view_names_what_a_blank_choice_means(open_view, shot, page_log):
    """The form's lists show get, none, ...; the JSON shows "", so the words are named beside it."""
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    listed = page.locator("#rc-json-defaults li")
    expect(page.locator("#rc-json-defaults")).to_be_hidden()
    document = _open_json(page)
    assert document["settings"]["collect_method"] == "" and document["settings"]["retry_type"] == ""
    expect(page.locator("#rc-json-defaults-title")).to_be_visible()
    expect(listed).to_have_text([
        "discover_type: none", "discover_method: get", "discover_response_format: json",
        "discover_pagination_type: none", "collect_method: get", "pagination_type: none", "retry_type: backoff"])
    # Beside the text area, and not read out with it on every focus.
    described = page.locator(JSON_TEXT)
    expect(described).to_have_accessible_description(re.compile("a blank one uses its default"))
    expect(described).not_to_have_accessible_description(re.compile("backoff"))
    shot(page, "collector-json-defaults")
    # The words are the ones the form's lists show for the same blanks.
    page.locator("#rc-view-form").click()
    expect(page.locator("#rc-f-collect_method")).to_have_value("get")
    expect(page.locator("#rc-f-retry_type")).to_have_value("backoff")
    expect(page.locator("#rc-json-defaults")).to_be_hidden()
    assert page_log(page).page_errors == []


def _focus_outline(page, selector):
    """The outline the browser draws round ``selector`` while it has the keyboard focus."""
    control = page.locator(selector)
    control.focus()
    expect(control).to_be_focused()
    return control.evaluate("e => { const s = getComputedStyle(e);"
                            " return [s.outlineStyle, s.outlineWidth, s.outlineColor, s.outlineOffset]; }")


def test_a_text_area_shows_the_same_keyboard_focus_as_a_one_line_box(open_view, shot):
    """The parameters, the headers and the JSON are text areas: the focus is as visible on them as elsewhere."""
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expected = _focus_outline(page, "#rc-f-collect_url")
    assert expected[:2] == ["solid", "2px"], expected
    assert _focus_outline(page, "#rc-f-collect_headers") == expected
    _open_json(page)
    drawn = _focus_outline(page, JSON_TEXT)
    shot(page, "collector-json-focused")
    assert drawn == expected


def test_an_edit_made_in_the_json_is_saved_and_the_rest_of_the_collector_is_left_as_it_was(
        collector, open_view, inputs, shot):
    spaced = '[ {"name":"Accept",  "value":"application/json"} ]'
    made = collector(collect_headers=spaced, pagination_type="offset_limit", record_limit="25")
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-edit").click()
    document = _open_json(page)
    assert document["settings"]["record_limit"] == "25"
    document["settings"]["interval"] = "900"
    page.locator(JSON_TEXT).fill(json.dumps(document, indent=2))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved "%s".' % made.stanza)
    expect(_row(page, made.stanza).locator(".rc-schedule")).to_have_text("Every 15 minutes")
    held = inputs(made.stanza)
    assert held["interval"] == "900"
    assert held["collect_url"] == "https://splktest.invalid/v1/items?apikey=%s" % made.marker
    assert held["pagination_type"] == "offset_limit" and held["record_limit"] == "25"
    # A list nobody touched is stored as it was, not re-written.
    assert held["collect_headers"] == spaced
    # Open again: the form shows what was applied.
    _row(page, made.stanza).locator(".rc-edit").click()
    expect(page.locator("#rc-f-interval")).to_have_value("900")


def test_a_collector_is_created_from_the_json_and_what_is_edited_there_shows_in_the_form(
        open_view, sandbox, inputs, target):
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    document = _open_json(page)
    assert document["name"] == "" and document["settings"]["collect_url"] == ""
    document["name"] = name
    document["settings"].update({"collect_url": URL, "interval": "7200", "index": target.test_index,
                                 "pagination_type": "page_size", "size_field": "n"})
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator("#rc-view-form").click()
    expect(page.locator("#rc-f-name")).to_have_value(name)
    expect(page.locator("#rc-f-pagination_type")).to_have_value("page_size")
    expect(page.locator("#rc-f-size_field")).to_be_visible()
    expect(page.locator(ROOT + " .rc-hint")).to_have_text("Every 2 hours")
    page.locator("#rc-view-json").click()
    expect(page.locator(JSON_TEXT)).to_have_value(re.compile(re.escape(name)))
    page.locator(ROOT + " .rc-save").click()
    expect(_row(page, name)).to_have_count(1)
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created "%s".' % name)
    held = inputs(name)
    assert held["collect_url"] == URL and held["interval"] == "7200" and held["pagination_type"] == "page_size"
    assert held["size_field"] == "n" and held["index"] == target.test_index


def test_json_that_cannot_be_read_or_is_wrong_is_refused_beside_save_and_nothing_is_changed(
        collector, open_view, inputs, shot):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-edit").click()
    document = _open_json(page)
    page.locator(JSON_TEXT).fill('{"name": ')
    page.locator("#rc-view-form").click()
    error = page.locator("#rc-json-error")
    expect(error).to_contain_text("The form was not shown: the JSON needs attention.")
    expect(error).to_contain_text("The JSON could not be read:")
    expect(page.locator("#rc-view-json")).to_have_attribute("aria-selected", "true")
    expect(page.locator(JSON_TEXT)).to_have_attribute("aria-invalid", "true")
    expect(page.locator(JSON_TEXT)).to_have_value('{"name": ')
    shot(page, "collector-json-refused")
    document["settings"]["interval"] = 300
    document["settings"]["colour"] = "red"
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator(ROOT + " .rc-save").click()
    expect(error).to_contain_text("The collector was not saved: the JSON needs attention.")
    expect(error.locator("li")).to_have_text([
        'settings.interval: must be text: put the value in quotes, for example "300".',
        "settings.colour: is not a setting of a collector."])
    expect(page.locator(ROOT + " .rc-collector-form")).to_have_count(1)
    held = inputs(made.stanza)
    assert held["interval"] == "3600" and "colour" not in held


def test_a_value_the_form_would_refuse_is_marked_and_said_above_the_form_when_the_form_is_chosen(open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    document = _open_json(page)
    document["name"] = "splktest_rcjson_unsaved"
    document["settings"].update({"collect_url": URL, "interval": "0"})
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator("#rc-view-form").click()
    expect(page.locator("#rc-view-form")).to_have_attribute("aria-selected", "true")
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text(
        "The JSON is in the form but not saved: one field needs attention. Each is marked below.")
    expect(page.locator("#rc-f-interval")).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#rc-f-interval-error")).to_contain_text("interval: ")
    shot(page, "collector-json-to-form-marked")


def test_a_refused_tests_sentence_goes_once_the_field_is_put_right_in_the_json(open_view, shot, page_log):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-name").fill("splktest_rcjson_unsaved")
    page.locator("#rc-f-collect_url").fill(URL)
    page.locator("#rc-f-interval").fill("0")
    page.locator(ROOT + " .rc-test").click()
    said = page.locator(ROOT + " .rc-test-error")
    expect(said).to_have_text("The test did not run: one field needs attention. Each is marked below.")
    document = _open_json(page)
    document["settings"]["interval"] = "60"
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator("#rc-view-form").click()
    expect(page.locator("#rc-f-interval")).to_have_value("60")
    expect(page.locator("#rc-f-interval-error")).to_have_text("")
    expect(said).to_have_text("")
    page.locator(ROOT + " .rc-test").scroll_into_view_if_needed()
    shot(page, "collector-json-refused-test-mended")
    # The same for a test refused in the JSON view, whose sentence points at the list of problems there.
    _open_json(page)
    page.locator(JSON_TEXT).fill("{")
    page.locator(ROOT + " .rc-test").click()
    expect(said).to_have_text("The test did not run: the JSON needs attention.")
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator("#rc-view-form").click()
    expect(page.locator("#rc-view-form")).to_have_attribute("aria-selected", "true")
    expect(said).to_have_text("")
    assert page_log(page).page_errors == []


def test_the_server_checks_the_saved_json_again_and_its_refusal_lands_above_save(collector, open_view, inputs):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-edit").click()
    document = _open_json(page)
    document["settings"]["collect_url"] = URL + "/${nope}"
    page.locator(JSON_TEXT).fill(json.dumps(document))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-form-buttons .rc-save-error")).to_contain_text("collect_url: position")
    expect(page.locator(JSON_TEXT)).to_have_value(json.dumps(document))
    assert inputs(made.stanza)["collect_url"].startswith("https://splktest.invalid/v1/items?apikey=")


def test_the_two_views_are_tabs_that_move_with_the_arrow_keys(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-tab")).to_have_text(["Form", "Configure as JSON"])
    page.locator("#rc-view-form").focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#rc-view-json")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#rc-view-json")).to_be_focused()
    expect(page.locator(JSON_TEXT)).to_be_visible()
    expect(page.locator("#rc-f-collect_url")).to_be_hidden()
    page.keyboard.press("Home")
    expect(page.locator("#rc-view-form")).to_have_attribute("aria-selected", "true")
    expect(page.locator("#rc-f-collect_url")).to_be_visible()
    expect(page.locator(JSON_TEXT)).to_be_hidden()


def test_cancel_asks_first_when_the_json_was_edited(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _open_json(page)
    page.locator(JSON_TEXT).fill('{"name": "half"}')
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.locator(ROOT + " .rc-cancel").click()
    assert asked == ["Discard what you typed? The collector has not been saved."]
    expect(page.locator(JSON_TEXT)).to_have_value('{"name": "half"}')
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .rc-cancel").click()
    expect(page.locator(ROOT + " .rc-form")).to_have_count(0)


def test_a_user_who_may_not_change_collectors_has_no_json_view(collector, reader_page, web):
    made = collector()
    page = reader_page("rcui_json_ro")
    web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    page.goto(page.url.split("#")[0] + "#edit=%s" % made.stanza)
    expect(page.locator(ROOT + " .rc-collector-readonly")).to_have_count(1)
    expect(page.locator(ROOT + " .rc-tab")).to_have_count(0)
    expect(page.locator(JSON_TEXT)).to_have_count(0)
    assert made.marker not in page.content()
