"""UI tests for the collector form of restcollector's Inputs page, in a real browser.

The node harness tests (tests/test_restcollector_collector_form_scripts.py) prove the form's logic
against made-up answers, and tests/test_restcollector_schema.py that the browser and the server
check a value alike. These prove what only a browser against a real splunkd shows: Splunk Web serves
the schema file the form is drawn from, a collector made or changed in the form is what splunkd then
holds, a refusal of the server lands beside its field, and the form is usable with the keyboard.

Every collector the form makes is tracked before the save is clicked (``splktest_`` names), so a
failure part-way still removes it.
"""

import json
import os
import time

import pytest
from playwright.sync_api import expect

import restcollector_sa_testkeys as sa_keys
from splk import ui as splk_ui
from splk import ux
from splk.sandbox import modinput_name, new_name, write_user_prefs

from restcollector_ui_helpers import APP, SCHEME, is_disabled

VIEW = "inputs"
ROOT = "#restcollector-inputs"
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
URL = "https://splktest.invalid/v1/items"
READ_ONLY = ("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with "
             "the admin_all_objects capability, can add, change or delete collectors. Saved state is shown only to those roles, as it can hold an API cursor or token.")


def _row(page, stanza):
    return page.locator('%s tr[data-name="%s"]' % (ROOT, stanza))


def _field(page, name):
    return page.locator("#rc-f-" + name)


def _section(page, section):
    """A section's heading button."""
    return page.locator('%s [data-fid="section:%s"]' % (ROOT, section))


def _new_name(sandbox):
    name = new_name("rcform")
    sandbox.track("modinput", modinput_name(SCHEME, name))
    return name


def test_the_form_opens_from_add_with_every_section_and_serves_its_schema(open_view, shot, page_log):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text("Add a collector")
    expect(page.locator(ROOT + " legend")).to_have_text(
        ["General", "Authentication", "Discover", "Collect", "Pagination", "Results", "Retries", "State", "Advanced",
         "Test run"])
    # Each of the nine headings is a button, open to begin with; Test run is not one.
    expect(page.locator(ROOT + " legend button[aria-expanded='true']")).to_have_count(9)
    expect(page.locator(ROOT + " legend button")).to_have_count(9)
    expect(page.locator(ROOT + " .rc-list")).to_be_hidden()
    expect(_field(page, "collect_url")).to_be_visible()
    # Only the settings of the chosen types: no offset or verb on a fresh form.
    expect(_field(page, "record_limit")).to_be_hidden()
    expect(_field(page, "collect_verb")).to_be_hidden()
    expect(page.locator(ROOT + ' input[type="password"]')).to_have_count(0)
    shot(page, "collector-form")
    assert page_log(page).page_errors == []


def test_a_section_closes_and_opens_from_the_keyboard_and_a_refused_save_opens_it(open_view, shot, page_log):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    advanced = _section(page, "advanced")
    fieldset = page.locator(ROOT + ' fieldset[data-section="advanced"]')
    timeout = _field(page, "request_timeout")
    expect(advanced).to_have_attribute("aria-expanded", "true")
    advanced.focus()
    page.keyboard.press("Enter")
    expect(advanced).to_have_attribute("aria-expanded", "false")
    expect(advanced).to_be_focused()
    expect(timeout).to_be_hidden()
    # The heading and its one line of help stay, so a closed section still says what it holds.
    expect(fieldset.locator(".rc-section-help")).to_be_visible()
    expect(advanced).to_have_text("Advanced")
    page.keyboard.press("Space")
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(timeout).to_be_visible()
    expect(advanced).to_be_focused()

    _field(page, "name").fill("half")
    _field(page, "collect_url").fill(URL)
    timeout.fill("999")
    advanced.click()
    _section(page, "results").click()
    expect(timeout).to_be_hidden()
    # Typing elsewhere leaves it closed, although it holds a problem.
    _field(page, "interval").fill("60")
    expect(advanced).to_have_attribute("aria-expanded", "false")
    fieldset.scroll_into_view_if_needed()
    shot(page, "collector-form-section-closed")
    page.locator(ROOT + " .rc-save").click()
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(timeout).to_be_visible()
    expect(timeout).to_be_focused()
    expect(page.locator("#rc-f-request_timeout-error")).to_have_text(
        "request_timeout: must be a whole number of seconds from 1 to 300")
    expect(_section(page, "results")).to_have_attribute("aria-expanded", "false")
    shot(page, "collector-form-section-reopened")
    assert page_log(page).page_errors == []


def test_a_closed_section_opens_for_test_run_the_server_and_the_json(open_view, sandbox, inputs):
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL + "/${nope}")
    collect, advanced = _section(page, "collect"), _section(page, "advanced")

    # Test run finds a problem itself, before anything is sent.
    _field(page, "request_timeout").fill("999")
    advanced.click()
    page.locator(ROOT + " .rc-test").click()
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(_field(page, "request_timeout")).to_be_focused()
    _field(page, "request_timeout").fill("30")

    # A refusal only the server can make: of the test, then of the save.
    for button, message in ((".rc-test", ".rc-test-error"), (".rc-save", ".rc-save-error")):
        collect.click()
        expect(_field(page, "collect_url")).to_be_hidden()
        page.locator(ROOT + " " + button).click()
        expect(page.locator(ROOT + " " + message)).to_contain_text("collect_url: position")
        expect(collect).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#rc-f-collect_url-error")).to_contain_text("collect_url: position")

    # A bad value written in the JSON opens its section when the form is chosen again.
    advanced.click()
    page.locator("#rc-view-json").click()
    document = json.loads(page.locator("#rc-json-text").input_value())
    document["settings"]["request_timeout"] = "0"
    page.locator("#rc-json-text").fill(json.dumps(document))
    page.locator("#rc-view-form").click()
    expect(advanced).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#rc-f-request_timeout-error")).to_contain_text("request_timeout: must be")
    assert inputs(name) is None


def test_create_with_a_wrong_value_fixed_as_typed_then_saved(open_view, sandbox, inputs, target, shot):
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    _field(page, "pagination_type").select_option("offset_limit")
    _field(page, "record_limit").fill("0")
    expect(page.locator("#rc-f-record_limit-error")).to_have_text(
        "record_limit: must be a whole number from 1 to 100000")
    shot(page, "collector-form-paged")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-form-error")).to_contain_text("The collector was not saved: one field needs attention.")
    expect(_field(page, "record_limit")).to_be_focused()
    _field(page, "record_limit").fill("25")
    _field(page, "index").fill(target.test_index)
    _field(page, "interval").fill("7200")
    page.locator(ROOT + " .rc-save").click()
    expect(_row(page, name)).to_have_count(1)
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created "%s".' % name)
    held = inputs(name)
    assert held is not None and not is_disabled(held)
    assert held["collect_url"] == URL and held["pagination_type"] == "offset_limit"
    assert held["record_limit"] == "25" and held["interval"] == "7200" and held["index"] == target.test_index


def test_edit_keeps_the_name_and_blanks_what_a_type_no_longer_uses(collector, open_view, inputs):
    made = collector(pagination_type="offset_limit", record_limit="25", offset_field="off")
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-edit").click()
    expect(_field(page, "name")).to_have_value(made.stanza)
    expect(_field(page, "name")).to_have_attribute("readonly", "readonly")
    expect(_field(page, "record_limit")).to_have_value("25")
    expect(_field(page, "collect_url")).to_have_value("https://splktest.invalid/v1/items?apikey=%s" % made.marker)
    _field(page, "interval").fill("900")
    _field(page, "pagination_type").select_option("none")
    expect(_field(page, "record_limit")).to_be_hidden()
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Saved "%s".' % made.stanza)
    expect(_row(page, made.stanza).locator(".rc-schedule")).to_have_text("Every 15 minutes")
    held = inputs(made.stanza)
    assert held["interval"] == "900" and held["pagination_type"] == "none"
    assert held["record_limit"] in ("", None) and held["offset_field"] in ("", None)
    assert not is_disabled(held)


def test_clone_opens_filled_with_a_blank_name_and_leaves_the_source_alone(collector, open_view, sandbox, inputs):
    made = collector(interval="1800")
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    _row(page, made.stanza).locator(".rc-clone").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text('Clone the collector "%s"' % made.stanza)
    expect(_field(page, "name")).to_have_value("")
    expect(_field(page, "interval")).to_have_value("1800")
    _field(page, "name").fill(name)
    page.locator(ROOT + " .rc-save").click()
    expect(_row(page, name)).to_have_count(1)
    copy, source = inputs(name), inputs(made.stanza)
    assert copy["collect_url"] == source["collect_url"] and copy["interval"] == "1800"
    assert not is_disabled(copy) and not is_disabled(source)


def test_a_template_the_server_refuses_lands_beside_the_url_and_keeps_what_was_typed(open_view, sandbox, inputs, shot):
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL + "/${nope}")
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-collect_url-error")).to_contain_text("collect_url: position")
    expect(page.locator(ROOT + " .rc-form-buttons .rc-save-error")).to_contain_text("collect_url: position")
    expect(_field(page, "collect_url")).to_have_value(URL + "/${nope}")
    expect(_field(page, "collect_url")).to_have_attribute("aria-invalid", "true")
    shot(page, "collector-form-refused")
    assert inputs(name) is None


def test_a_template_that_reads_a_google_key_is_refused_beside_the_parameters(
        open_view, sandbox, inputs, accounts, shot):
    account = accounts.create(authentication="google_service_account",
                              scopes="https://www.googleapis.com/auth/admin.directory.user.readonly",
                              service_account_key=sa_keys.key_file_json(2048))
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    _field(page, "account").select_option(account)
    typed = '[{"name":"k","value":"${secret:service_account_key}"}]'
    _field(page, "collect_params").fill(typed)
    page.locator(ROOT + " .rc-save").click()
    refused = ("collect_params: the secret service_account_key of a Google service account signs the "
               "token request only; it cannot be used in a template")
    expect(page.locator("#rc-f-collect_params-error")).to_contain_text(refused)
    expect(page.locator(ROOT + " .rc-form-buttons .rc-save-error")).to_contain_text(refused)
    expect(_field(page, "collect_params")).to_have_value(typed)
    expect(_field(page, "collect_params")).to_have_attribute("aria-invalid", "true")
    shot(page, "collector-form-google-key-refused")
    assert inputs(name) is None


def test_the_headers_a_test_shows_sit_in_advanced_and_say_their_rule_beside_the_field(open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    advanced = page.locator(ROOT + ' fieldset[data-section="advanced"]')
    field = advanced.locator('[data-field="safe_headers"]')
    expect(field.locator("label")).to_contain_text("Headers shown in full")
    expect(field.locator(".rc-setting-name")).to_have_text("safe_headers")
    expect(field.locator(".rc-help")).to_contain_text("every other value is hidden")
    _field(page, "safe_headers").fill("X Trace")
    expect(page.locator("#rc-f-safe_headers-error")).to_have_text(
        "safe_headers: must be header names separated by commas, for example X-Request-Id, Retry-After")
    expect(_field(page, "safe_headers")).to_have_attribute("aria-invalid", "true")
    _field(page, "safe_headers").scroll_into_view_if_needed()
    shot(page, "collector-form-safe-headers")
    _field(page, "safe_headers").fill("X-Request-Id, Retry-After")
    expect(page.locator("#rc-f-safe_headers-error")).to_have_text("")


def test_the_help_says_a_key_with_a_dot_in_its_name_can_be_typed(open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "pagination_type").select_option("response_body")
    help_of = '%s [data-field="%s"] .rc-help'
    expect(page.locator(help_of % (ROOT, "data_field"))).to_contain_text(
        "a key with a dot in its name can be typed as it is")
    expect(page.locator(help_of % (ROOT, "response_attribute"))).to_contain_text(
        "(for example meta.paging.next, or @odata.nextLink)")
    _field(page, "response_attribute").fill("@odata.nextLink")
    expect(page.locator("#rc-f-response_attribute-error")).to_have_text("")
    _field(page, "response_attribute").scroll_into_view_if_needed()
    shot(page, "collector-form-dotted-key")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_verb_not_yet_chosen_shows_as_none_and_get_is_picked_first_time(
        web, sandbox, inputs, target, shot, page_log, theme):
    """A real list: picking the word it already shows fires nothing, so it must not show one that is not held.

    The page follows the signed-in user's saved theme, so a throwaway admin holds each one."""
    name = _new_name(sandbox)
    user, password = sandbox.create_user(roles=["admin"], label="rcui_verb_theme")
    write_user_prefs(sandbox.client, user, {"theme": theme})
    try:
        page = web.new_user_page(user, password)
        web.open_view(page, APP, VIEW, ready_selector=READY)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    assert ("rc-dark" in (page.locator(ROOT).get_attribute("class") or "").split()) == (theme == "dark")
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    _field(page, "index").fill(target.test_index)
    _field(page, "interval").fill("3600")

    # The discover request has a list of its own; it is looked at and put away again.
    _field(page, "discover_type").select_option("http_request")
    _field(page, "discover_method").select_option("other")
    expect(_field(page, "discover_verb")).to_have_value("")
    expect(_field(page, "discover_verb").locator("option:checked")).to_have_text("Choose a discover verb")
    _field(page, "discover_type").select_option("none")

    verb = _field(page, "collect_verb")
    _field(page, "collect_method").select_option("other")
    expect(verb).to_have_value("")
    expect(verb.locator("option:checked")).to_have_text("Choose a verb")
    verb.scroll_into_view_if_needed()
    shot(page, "collector-form-verb-unchosen-%s" % theme)

    page.locator(ROOT + " .rc-save").click()
    refused = page.locator("#rc-f-collect_verb-error")
    expect(refused).to_contain_text("collect_verb: is required when collect_method is other")
    expect(verb).to_be_focused()
    expect(verb).to_have_attribute("aria-invalid", "true")
    expect(verb.locator("option:checked")).to_have_text("Choose a verb")
    shot(page, "collector-form-verb-refused-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "collector-form-verb-refused-%s" % theme)
    assert inputs(name) is None

    verb.select_option("GET")
    expect(refused).to_have_text("")
    # The sentence above the form points at marked fields: it goes with the last of them.
    expect(page.locator(ROOT + " .rc-form-error")).to_have_text("")
    page.locator(ROOT + " .rc-save").click()
    expect(_row(page, name)).to_have_count(1)
    assert inputs(name)["collect_verb"] == "GET"
    assert page_log(page).page_errors == []


def test_cancel_asks_only_when_something_was_typed(open_view):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator(ROOT + " .rc-cancel").click()
    expect(page.locator(ROOT + " .rc-form")).to_have_count(0)
    expect(page.locator(ROOT + " .rc-add")).to_be_focused()
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill("half")
    asked = []
    page.once("dialog", lambda dialog: (asked.append(dialog.message), dialog.dismiss()))
    page.locator(ROOT + " .rc-cancel").click()
    assert asked == ["Discard what you typed? The collector has not been saved."]
    expect(_field(page, "name")).to_have_value("half")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .rc-cancel").click()
    expect(page.locator(ROOT + " .rc-form")).to_have_count(0)


def test_a_new_account_is_chosen_by_name_and_an_unknown_index_only_warns(open_view, accounts):
    name = accounts.create(authentication="basic", username="u", password="Pw-ui-form-8841-qZ")
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    option = _field(page, "account").locator('option[value="%s"]' % name)
    expect(option).to_have_text("%s (Basic)" % name)
    expect(page.locator(ROOT + " .rc-add-account")).to_have_attribute("target", "_blank")
    _field(page, "index").fill("splktest_no_such_index")
    expect(page.locator(ROOT + " .rc-field-warn")).to_contain_text("No index of this name is visible to you")
    assert "Pw-ui-form-8841-qZ" not in page.content()


def test_the_form_can_be_completed_with_the_keyboard_alone(open_view, sandbox, inputs):
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").focus()
    page.keyboard.press("Enter")
    expect(page.locator(ROOT + " .rc-form-title")).to_be_focused()
    # The two views are one tab stop (the selected tab), then the form's first field.
    page.keyboard.press("Tab")
    expect(page.locator("#rc-view-form")).to_be_focused()
    page.keyboard.press("Tab")
    expect(_section(page, "general")).to_be_focused()
    page.keyboard.press("Tab")
    expect(_field(page, "name")).to_be_focused()
    page.keyboard.type(name)
    visited = []
    for _ in range(100):
        page.keyboard.press("Tab")
        visited.append(page.evaluate("document.activeElement && (document.activeElement.id || document.activeElement.getAttribute('data-fid') || '')"))
        if visited[-1] == "save":
            break
    assert visited[-1] == "save", visited
    # The order follows the sections of the form, and each control is one a person can name.
    assert visited.index("rc-f-interval") < visited.index("section:authentication") < visited.index("rc-f-account") \
        < visited.index("rc-f-discover_type") < visited.index("rc-f-collect_url") \
        < visited.index("rc-f-pagination_type") < visited.index("rc-f-index") < visited.index("rc-f-retry_type") \
        < visited.index("rc-f-request_timeout") < visited.index("save")
    _field(page, "collect_url").fill(URL)
    page.locator(ROOT + " .rc-save").focus()
    page.keyboard.press("Enter")
    expect(_row(page, name)).to_have_count(1)
    assert inputs(name)["collect_url"] == URL


def test_a_user_who_may_not_change_collectors_sees_values_only(collector, reader_page, web):
    made = collector()
    page = reader_page("rcui_form_ro")
    web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    page.goto(page.url.split("#")[0] + "#edit=%s" % made.stanza)
    expect(page.locator(ROOT + " .rc-collector-readonly")).to_have_count(1)
    # The list (and its own copy of the note) is hidden while the collector is shown, so the note is read in the view.
    expect(page.locator(ROOT + " .rc-list")).to_be_hidden()
    expect(page.locator(ROOT + " .rc-collector-readonly .rc-note")).to_have_text(READ_ONLY)
    expect(page.locator(ROOT + " .rc-collector-readonly dd").first).to_have_text(made.stanza)
    expect(page.locator(ROOT + " .rc-save")).to_have_count(0)
    expect(page.locator(ROOT + " .rc-field")).to_have_count(0)
    assert made.marker not in page.content()


def test_a_missing_schema_file_says_so_and_the_list_still_works(open_view, collector):
    made = collector()
    page = open_view(APP, VIEW, ready=READY)
    page.route("**/restcollector_collector_schema.json*", lambda route: route.fulfill(status=404, body="nope"))
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-alert-text")).to_contain_text("settings file did not load")
    expect(page.locator(ROOT + " .rc-retry")).to_be_visible()
    expect(_row(page, made.stanza)).to_have_count(1)


def test_the_first_collector_steps_of_the_readme_index_records(open_view, sandbox, target, shot):
    """README "Your first collector", step by step with the labels the page shows: Add collector,
    Name, Interval in seconds, URL, Records field blank, Index, Save, then the row and the events."""
    base = os.environ.get("RESTCOLLECTOR_MOCK_URL", "").strip().rstrip("/")
    if not base.startswith("https://"):
        pytest.fail("RESTCOLLECTOR_MOCK_URL is not set (or not https://): this test follows the README's "
                    "first collector against the mock API. This is a failure, not a skip.")
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text("Add a collector")
    for label, field in (("Name", "name"), ("Interval in seconds", "interval"), ("URL", "collect_url"),
                         ("Records field", "data_field"), ("Index", "index")):
        expect(page.locator("%s label[for='rc-f-%s']" % (ROOT, field))).to_contain_text(label)
    _field(page, "name").fill(name)
    _field(page, "interval").fill("3600")
    _field(page, "collect_url").fill("%s/records?total=3&wrap=none" % base)
    _field(page, "index").fill(target.test_index)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator(ROOT + " .rc-status")).to_have_text('Created "%s".' % name)
    expect(_row(page, name)).to_have_count(1)
    shot(page, "first-collector-saved")
    spl = 'search index=%s source="restcollector://%s" | stats count' % (target.test_index, name)
    deadline = time.time() + 240
    count = "0"
    while time.time() < deadline:
        rows = sandbox.client.oneshot(spl, earliest="-1h", latest="+1d")
        count = rows[0]["count"] if rows else "0"
        if count == "3":
            break
        time.sleep(5)
    assert count == "3", "the first collector of the README indexed %s events, not 3" % count
    # The last-run record is written after the events, so look again for a little while.
    deadline = time.time() + 60
    while True:
        page.reload()
        page.wait_for_selector(READY)
        result = _row(page, name).locator(".rc-result").inner_text()
        if result == "3 records" or time.time() > deadline:
            break
        time.sleep(3)
    assert result == "3 records"


def test_a_body_token_account_with_get_is_refused_beside_the_method_and_saves_with_a_body(
        open_view, sandbox, inputs, accounts, shot):
    account = accounts.create(authentication="token", token_location="body", api_token="ui-form-token-4471")
    name = _new_name(sandbox)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    _field(page, "name").fill(name)
    _field(page, "collect_url").fill(URL)
    _field(page, "account").select_option(account)
    page.locator(ROOT + " .rc-save").click()
    expect(page.locator("#rc-f-collect_method-error")).to_contain_text("is get, which sends no body")
    shot(page, "collector-form-token-in-body")
    assert inputs(name) is None
    _field(page, "collect_method").select_option("post_with_body")
    _field(page, "collect_body").fill('{"api_token": "${token|json}"}')
    page.locator(ROOT + " .rc-save").click()
    expect(_row(page, name)).to_have_count(1)
    assert inputs(name)["account"] == account
    assert "ui-form-token-4471" not in page.content()
