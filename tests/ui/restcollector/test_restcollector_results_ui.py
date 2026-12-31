"""UI tests of the Results settings capture_response_headers and event_fields on the collector form.

The browser checks the name rule as you type with the schema file's rule, the server checks the
templates and says so beside the field, and what is saved is what the JSON view shows.
"""

import json
import re

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk.sandbox import modinput_name, new_name, write_user_prefs

from restcollector_ui_helpers import APP, SCHEME

VIEW = "inputs"
ROOT = "#restcollector-inputs"
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
URL = "https://splktest.invalid/v1/items"
NAME_RULE = ("event_fields: entry 1: the name must be 1 to 128 letters, digits or _, starting with a letter")


def _field(page, name):
    return page.locator("#rc-f-" + name)


def _new_name(sandbox):
    name = new_name("rcres")
    sandbox.track("modinput", modinput_name(SCHEME, name))
    return name


def _add(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    return page


def _add_in_theme(sandbox, web, theme):
    """The Add form as a throwaway admin whose saved theme is ``theme``: the page follows the saved one."""
    user, password = sandbox.create_user(roles=["admin"], label="rcui_results_theme")
    write_user_prefs(sandbox.client, user, {"theme": theme})
    try:
        page = web.new_user_page(user, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    page.locator(ROOT + " .rc-add").click()
    return page


def test_the_results_section_has_both_settings_off_and_blank(open_view, shot, page_log):
    page = _add(open_view)
    results = page.locator(ROOT + ' fieldset[data-section="results"]')
    flag = results.locator('[data-field="capture_response_headers"]')
    expect(flag.locator("label")).to_contain_text("Add response headers")
    expect(flag.locator(".rc-setting-name")).to_have_text("capture_response_headers")
    expect(flag.locator(".rc-help")).to_contain_text("every other value is indexed as ********")
    expect(_field(page, "capture_response_headers")).not_to_be_checked()
    fields = results.locator('[data-field="event_fields"]')
    expect(fields.locator("label")).to_contain_text("Event fields")
    expect(fields.locator(".rc-setting-name")).to_have_text("event_fields")
    expect(fields.locator(".rc-help")).to_contain_text("secrets cannot be used")
    expect(_field(page, "event_fields")).to_have_value("")
    fields.scroll_into_view_if_needed()
    shot(page, "collector-form-results")
    assert page_log(page).page_errors == []


def test_a_name_that_breaks_the_rule_is_said_as_you_type_and_clears_when_fixed(open_view):
    page = _add(open_view)
    _field(page, "event_fields").fill('[{"name":"_time","value":"x"}]')
    expect(page.locator("#rc-f-event_fields-error")).to_have_text(NAME_RULE)
    expect(_field(page, "event_fields")).to_have_attribute("aria-invalid", "true")
    _field(page, "event_fields").fill('[{"name":"region","value":"x"}]')
    expect(page.locator("#rc-f-event_fields-error")).to_have_text("")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_secret_in_a_value_is_refused_by_the_server_beside_the_field_and_the_text_is_kept(
        sandbox, web, inputs, shot, theme):
    name = _new_name(sandbox)
    page = _add_in_theme(sandbox, web, theme)
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    typed = '[{"name":"region","value":"${secret:k}"}]'
    _field(page, "event_fields").fill(typed)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-event_fields-error")).to_contain_text("event_fields: entry 1 (region): the value")
    expect(page.locator("#rc-f-event_fields-error")).not_to_contain_text("secret:k")
    expect(_field(page, "event_fields")).to_have_value(typed)
    expect(_field(page, "event_fields")).to_have_attribute("aria-invalid", "true")
    _field(page, "event_fields").scroll_into_view_if_needed()
    shot(page, "collector-form-results-refused-%s" % theme)
    assert inputs(name) is None


def test_both_settings_are_saved_kept_on_edit_and_shown_in_the_json_view(open_view, sandbox, inputs, target):
    name = _new_name(sandbox)
    page = _add(open_view)
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    _field(page, "index").fill(target.test_index)
    _field(page, "capture_response_headers").check()
    entries = [{"name": "region", "value": "${response.headers.x-region}"}]
    _field(page, "event_fields").fill(json.dumps(entries))
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created "%s".' % name)
    held = inputs(name)
    assert held["capture_response_headers"] == "true" and json.loads(held["event_fields"]) == entries
    page.locator('%s tr[data-name="%s"] .rc-edit' % (ROOT, name)).click()
    expect(_field(page, "capture_response_headers")).to_be_checked()
    assert json.loads(_field(page, "event_fields").input_value()) == entries
    page.locator("#rc-view-json").click()
    text = page.locator("#rc-json-text")
    expect(text).to_have_value(re.compile(r'"capture_response_headers":\s*"true"'))
    document = json.loads(text.input_value())
    assert document["settings"]["event_fields"] == entries
