"""UI tests for the Test action of restcollector's collector form, in a real browser against a real splunkd
and the owner's mock API.

The node harness tests (tests/test_restcollector_test_panel_scripts.py) prove the section's logic and wording
against the endpoint's own answers. These prove what only a browser shows: the page reaches the real endpoint
through Splunk Web's proxy, the real requests go out and come back, nothing is indexed or created, a user who
may not change collectors has no Test, the keyboard works, and the open result is readable in both themes (the
axe scan of the UX audit is run on it, since ``ux.toml`` states can only click and select).

Everything made is a ``splktest_`` object. The only request that leaves Splunk is to the mock API.
"""

import json
import os
import secrets

import pytest
from playwright.sync_api import expect

from splk import ui as splk_ui
from splk import ux
from splk.sandbox import modinput_name, new_name, write_user_prefs

from restcollector_ui_helpers import APP, SCHEME, input_content

VIEW = "inputs"
ROOT = "#restcollector-inputs"
READY = "%s table, %s .rc-empty" % (ROOT, ROOT)
SECTION = ROOT + " .rc-test-section"
BANNER = "Test run: nothing was indexed."


@pytest.fixture
def mock():
    base = os.environ.get("RESTCOLLECTOR_MOCK_URL", "").strip().rstrip("/")
    if not base.startswith("https://"):
        pytest.fail("RESTCOLLECTOR_MOCK_URL is not set (or not https://): the Test action is run against the mock "
                    "API. This is a failure, not a skip.")
    return base


def add_paged_collector(page, mock, marker):
    """Add: a URL of the mock's records, 30 a page of 70, followed by next_url (a test stops at 2 pages)."""
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text("Add a collector")
    page.locator("#rc-f-collect_url").fill("%s/records?total=70&limit=30&m=%s" % (mock, marker))
    follow_next_url(page)


def follow_next_url(page):
    """In the open form: the records under ``items``, the next page from ``next_url``."""
    page.locator("#rc-f-data_field").fill("items")
    page.locator("#rc-f-pagination_type").select_option("response_body")
    page.locator("#rc-f-response_attribute").fill("next_url")


def run_test(page):
    page.locator(SECTION + " .rc-test").click()
    expect(page.locator(SECTION + " .rc-test-banner")).to_have_text(BANNER)


def test_a_test_of_an_unsaved_collector_shows_its_requests_and_records_and_makes_and_indexes_nothing(
        open_view, mock, sandbox, target, shot, page_log):
    marker = "mk" + secrets.token_hex(6)
    name = new_name("rctest")
    sandbox.track("modinput", modinput_name(SCHEME, name))  # in case a bug saved it
    page = open_view(APP, VIEW, ready=READY)
    rows_before = page.locator(ROOT + " tbody tr").count()
    add_paged_collector(page, mock, marker)
    page.locator("#rc-f-name").fill(name)
    run_test(page)
    shot(page, "test-run-paged")
    expect(page.locator(SECTION + " .rc-test-cuts li")).to_have_text(
        ["Stopped after 2 pages of collect_url: the run would ask for page 3."])
    expect(page.locator(SECTION + " .rc-test-cut-title")).to_have_text("The test was cut short:")
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text("Test finished: 2 requests, 60 records.")
    expect(page.locator(SECTION + " .rc-exchange")).to_have_count(2)
    expect(page.locator(SECTION + " .rc-test-heading").nth(1)).to_have_text("Records that would be indexed: 20 of 60 shown")
    expect(page.locator(SECTION + " .rc-test-record")).to_have_count(20)
    expect(page.locator(SECTION + " .rc-exchange-summary").first).to_contain_text("GET %s/records?total=70" % mock)
    expect(page.locator(SECTION + " .rc-exchange[open]")).to_have_count(1)  # the first; both succeeded
    expect(page.locator(SECTION + " .rc-test-range")).to_contain_text("Range: ")
    # Focus moved to the results, and the status says the outcome.
    expect(page.locator(SECTION + " .rc-test-title")).to_be_focused()
    expect(page.locator(ROOT + " .rc-status")).to_have_text("Test finished: 2 requests, 60 records.")
    # The form stays open, with what was typed.
    expect(page.locator("#rc-f-collect_url")).to_have_value("%s/records?total=70&limit=30&m=%s" % (mock, marker))
    expect(page.locator(ROOT + " .rc-collector-form")).to_be_visible()
    # Nothing was created or indexed.
    assert input_content(sandbox.client, modinput_name(SCHEME, name)) is None
    rows = sandbox.client.oneshot('search index=%s "%s" | stats count' % (target.test_index, marker),
                                  earliest="-1h", latest="+1d")
    assert (int(rows[0]["count"]) if rows else 0) == 0
    page.once("dialog", lambda dialog: dialog.accept())  # what was typed is not saved: Cancel asks first
    page.locator(ROOT + " .rc-cancel").click()
    assert page_log(page).page_errors == []
    expect(page.locator(ROOT + " tbody tr")).to_have_count(rows_before)


def nothing_there(item=""):
    return ("Paging stopped after page 1 of collect_url%s: the first response had nothing at response_attribute. "
            "This may be the only page; if the API has more, check response_attribute." % item)


def test_a_mistyped_next_page_attribute_is_said_under_notes_and_not_as_a_cut(open_view, mock, shot):
    page = open_view(APP, VIEW, ready=READY)
    add_paged_collector(page, mock, "mk" + secrets.token_hex(4))
    page.locator("#rc-f-response_attribute").fill("next_ur")
    run_test(page)
    expect(page.locator(SECTION + " .rc-test-notes li")).to_have_text([nothing_there(), "20 of 30 records are shown."])
    expect(page.locator(SECTION + " .rc-test-cut")).to_have_count(0)
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text("Test finished: 1 request, 30 records.")
    shot(page, "test-run-nothing-at-attribute")


def against_least(items=""):
    return ("State key low%s: the records are not in the order least needs: the largest value first, over all pages. "
            "In another order, a run that fails part-way or stops at a page limit can make the next run skip records "
            "or collect some again. Ask the API for that order, for example with a sort parameter." % items)


def keep_the_epochs(page):
    """In the open form: saved state that keeps the records' ``epoch`` by ``greatest`` and by ``least``. The mock
    lists the oldest first, so only the ``least`` key is against its order."""
    page.locator("#rc-f-data_field").fill("items")
    page.locator("#rc-f-state_tracking").check()
    page.locator("#rc-f-state_update_expression").fill("high=epoch,low=epoch")
    page.locator("#rc-f-state_merge_expression").fill("high=greatest,low=least")


def test_records_against_a_keys_order_are_said_under_notes_and_not_as_a_cut(open_view, mock, shot):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text("Add a collector")
    page.locator("#rc-f-collect_url").fill("%s/records?total=5&m=mk%s" % (mock, secrets.token_hex(4)))
    keep_the_epochs(page)
    run_test(page)
    expect(page.locator(SECTION + " .rc-test-notes li")).to_have_text([against_least()])
    expect(page.locator(SECTION + " .rc-test-cut")).to_have_count(0)
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text("Test finished: 1 request, 5 records.")
    shot(page, "test-run-against-order")


def test_a_failing_collector_shows_each_retry_what_failed_and_how_to_fix_it(collector, sandbox, open_view, mock, shot):
    made = collector(collect_url="%s/status/503" % mock, retry_type="static", retry_codes="503", retry_limit="1",
                     retry_interval_ms="100")
    sandbox.disable_modinput(SCHEME, made.stanza)
    page = open_view(APP, VIEW, ready=READY)
    page.evaluate("window.location.hash = '#edit=%s'" % made.stanza)
    expect(page.locator(ROOT + " .rc-form-title")).to_have_text('Edit the collector "%s"' % made.stanza)
    run_test(page)
    shot(page, "test-run-failed")
    expect(page.locator(SECTION + " .rc-retry-mark")).to_have_text("Retry #1")
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_contain_text("The test failed: ")
    expect(page.locator(SECTION + " .rc-test-outcome")).to_have_class("rc-test-outcome rc-test-failed")
    # The page's alert, not its status line (drawn as a success), says a test failed.
    expect(page.locator(ROOT + " .rc-alert.rc-on .rc-alert-text")).to_contain_text("The test failed: ")
    expect(page.locator(ROOT + " .rc-status")).to_have_text("")
    expect(page.locator(SECTION + " .rc-test-fix")).to_have_text(
        "How to fix: The API is busy or failing: test again later, or set retries in the Retries section.")
    # Both requests failed, so both are open.
    expect(page.locator(SECTION + " .rc-exchange[open]")).to_have_count(2)
    expect(page.locator(SECTION + " .rc-exchange-status").first).to_contain_text("Status 503")
    expect(page.locator(SECTION + " .rc-test-heading").nth(1)).to_have_text("No records.")


def test_an_api_slower_than_the_test_is_cut_at_25_seconds_and_splunk_web_passes_on_why(open_view, mock, shot,
                                                                                       page_log):
    """Each page takes the mock 15 s and ``request_timeout`` allows 300: page 1 answers and page 2 gets only
    the time left, 5 s short of what it needs (one request as long as the limit would pass or be cut by
    chance). The page must show the test's own answer, not an error of Splunk Web, which gives up on a call
    to splunkd after about 30 s."""
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-collect_url").fill("%s/delay/15?total=10&limit=3" % mock)
    follow_next_url(page)
    page.locator("#rc-f-request_timeout").fill("300")
    page.locator(SECTION + " .rc-test").click()
    expect(page.locator(SECTION + " .rc-test-banner")).to_have_text(BANNER, timeout=40000)
    shot(page, "test-run-time-limit")
    expect(page.locator(SECTION + " .rc-test-cut-title")).to_have_text("The test was cut short:")
    expect(page.locator(SECTION + " .rc-test-cuts li")).to_have_text(["The test stopped at its 25-second limit."])
    failure = "The test failed: page 2: the server did not answer before the test's 25-second limit"
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text(failure)
    expect(page.locator(SECTION + " .rc-test-fix")).to_have_text(
        "How to fix: The API did not finish within the test's 25 seconds. Test a shorter range with Earliest "
        "and Latest, or check that the API answers quickly.")
    expect(page.locator(ROOT + " .rc-alert.rc-on .rc-alert-text")).to_have_text(failure)
    # Page 1 answered and is kept; page 2 is the request the limit ended.
    expect(page.locator(SECTION + " .rc-exchange")).to_have_count(2)
    expect(page.locator(SECTION + " .rc-test-heading").nth(1)).to_have_text("Records that would be indexed: 3 of 3 shown")
    expect(page.locator(SECTION + " .rc-test-error")).to_have_text("")
    expect(page.locator(SECTION + " .rc-test")).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .rc-cancel").click()
    assert page_log(page).page_errors == []


def test_a_form_with_a_problem_is_not_tested_and_says_where_the_problem_is(open_view, shot):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-collect_url").fill("https://splktest.invalid/x")
    page.locator("#rc-f-request_timeout").fill("999")
    requests = []
    page.on("request", lambda r: requests.append(r.url) if "restcollector/testrun" in r.url else None)
    page.locator(SECTION + " .rc-test").click()
    expect(page.locator(SECTION + " .rc-test-error")).to_have_text(
        "The test did not run: one field needs attention. Each is marked below.")
    expect(page.locator("#rc-f-request_timeout")).to_be_focused()
    shot(page, "test-run-refused")
    page.fill("#rc-test-earliest", "yesterday")
    page.locator("#rc-f-request_timeout").fill("30")
    page.locator(SECTION + " .rc-test").click()
    expect(page.locator(SECTION + " .rc-test-field-error").first).to_contain_text("relative time such as -1h")
    expect(page.locator("#rc-test-earliest")).to_be_focused()
    assert requests == []


def test_a_user_who_may_not_change_collectors_has_no_test_action(collector, reader_page, web):
    made = collector()
    page = reader_page()
    try:
        web.open_view(page, APP, VIEW, ready_selector=ROOT + " .rc-note.rc-on")
    except splk_ui.UiError as exc:
        pytest.fail("Read-only session failed: %s" % exc)
    page.evaluate("window.location.hash = '#edit=%s'" % made.stanza)
    expect(page.locator(ROOT + " .rc-collector-readonly")).to_have_count(1)
    expect(page.locator(ROOT + " .rc-test")).to_have_count(0)
    expect(page.locator(ROOT + " .rc-test-section")).to_have_count(0)


def test_the_keyboard_runs_a_test_and_opens_a_request(open_view, mock):
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-collect_url").fill("%s/records?total=3&wrap=none" % mock)
    page.locator("#rc-test-latest").focus()
    # "Hide every value" stands between the times and the button, and Tab leaves it as it was.
    page.keyboard.press("Tab")
    expect(page.locator("#rc-test-hide")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(SECTION + " .rc-test")).to_be_focused()
    expect(page.locator("#rc-test-hide")).not_to_be_checked()
    page.keyboard.press("Enter")
    expect(page.locator(SECTION + " .rc-test-title")).to_be_focused()
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text("Test finished: 1 request, 3 records.")
    # A request's summary opens and closes with the keyboard (the first is open already).
    summary = page.locator(SECTION + " .rc-exchange-summary").first
    summary.focus()
    page.keyboard.press("Enter")
    expect(page.locator(SECTION + " .rc-exchange[open]")).to_have_count(0)
    page.keyboard.press("Enter")
    expect(page.locator(SECTION + " .rc-exchange[open]")).to_have_count(1)


def test_hide_every_value_is_ticked_by_keyboard_and_the_result_shows_names_and_no_value(open_view, mock, shot,
                                                                                        page_log):
    marker = "mk" + secrets.token_hex(6)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-collect_url").fill("%s/records?total=3&m=%s" % (mock, marker))
    page.locator("#rc-f-data_field").fill("items")
    box = page.locator("#rc-test-hide")
    expect(box).not_to_be_checked()
    page.locator("#rc-test-latest").focus()
    page.keyboard.press("Tab")
    expect(box).to_be_focused()
    page.keyboard.press("Space")
    expect(box).to_be_checked()
    run_test(page)
    shot(page, "test-run-hidden")
    expect(page.locator(SECTION + " .rc-test-hidden")).to_have_text(
        "Values are hidden in this result: ******** stands in for a value, and is not what was sent or received.")
    expect(page.locator(SECTION + " .rc-exchange-url")).to_have_text(
        "GET %s/records?total=********&m=********" % mock)
    expect(page.locator(SECTION + " .rc-test-record")).to_have_count(3)
    record = page.locator(SECTION + " .rc-test-record .rc-test-text").first
    expect(record).to_contain_text('"********"')
    drawn = json.loads(record.text_content())
    assert drawn and set(drawn.values()) == {"********"}, drawn
    expect(page.locator(SECTION + " .rc-test-results")).not_to_contain_text(marker)
    # Unticking does not redraw: the result is marked as out of date and still says its values are hidden.
    box.click()
    expect(box).not_to_be_checked()
    expect(page.locator(SECTION + " .rc-test-stale")).to_have_text(
        "The settings have changed since this test. Test again to see their effect.")
    expect(page.locator(SECTION + " .rc-test-hidden")).to_have_count(1)
    run_test(page)
    expect(page.locator(SECTION + " .rc-test-hidden")).to_have_count(0)
    expect(page.locator(SECTION + " .rc-exchange-url")).to_contain_text(marker)
    assert page_log(page).page_errors == []
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .rc-cancel").click()


def test_a_private_key_is_not_shown_in_a_test_result(open_view, mock, shot):
    marker = "mk" + secrets.token_hex(6)
    page = open_view(APP, VIEW, ready=READY)
    page.locator(ROOT + " .rc-add").click()
    page.locator("#rc-f-collect_url").fill("%s/echo?private_key=%s" % (mock, marker))
    page.locator("#rc-f-collect_method").select_option("post_with_body")
    page.locator("#rc-f-data_field").fill("body")
    page.locator("#rc-f-collect_body").fill(json.dumps({"privateKey": marker, "region": "eu"}))
    run_test(page)
    shot(page, "test-run-private-key")
    expect(page.locator(SECTION + " .rc-exchange-summary").first).to_contain_text(
        "POST %s/echo?private_key=********" % mock)
    record = page.locator(SECTION + " .rc-test-record")
    expect(record).to_contain_text("********")
    expect(record).to_contain_text("eu")
    expect(page.locator(SECTION)).not_to_contain_text(marker)
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(ROOT + " .rc-cancel").click()


def test_an_answer_that_was_cut_off_says_to_check_the_api_not_the_urls_host(open_view, mock, shot):
    """The mock cannot close a connection part way, so the test endpoint's reply is scripted here, in the
    words a test run of a cut-off answer gives (tests/test_restcollector_testrun.py)."""
    closed = "the connection was closed before the response was complete"
    sent = {"method": "GET", "url": mock + "/records", "headers": [], "body": None, "truncated": []}
    reply = {"ok": False, "message": closed, "range": {"earliest": 1700000000, "latest": 1700000060},
             "exchanges": [{"stage": "collect", "setting": "collect_url", "item": None, "page": 1, "retry": 0,
                            "request": sent, "response": None, "error": closed}],
             "records": [], "records_total": 0, "notes": [], "cut_short": [], "messages": []}
    page = open_view(APP, VIEW, ready=READY)
    page.route("**/services/restcollector/testrun*",
               lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(reply)))
    add_paged_collector(page, mock, "mk" + secrets.token_hex(4))
    run_test(page)
    shot(page, "test-run-cut-off")
    expect(page.locator(SECTION + " .rc-test-outcome-text")).to_have_text("The test failed: " + closed)
    expect(page.locator(SECTION + " .rc-test-fix")).to_have_text(
        "How to fix: The connection closed before the whole answer arrived. Test again; if it keeps happening, "
        "check the API, and any proxy or load balancer between it and Splunk.")
    expect(page.locator(SECTION + " .rc-exchange-error")).to_have_text(closed)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_test_section_is_readable_in_both_themes(sandbox, web, mock, shot, theme):
    """The page follows the signed-in user's saved theme, so a throwaway admin holds each one."""
    name, password = sandbox.create_user(roles=["admin"], label="rcui_test_theme")
    write_user_prefs(sandbox.client, name, {"theme": theme})
    try:
        page = web.new_user_page(name, password)
        web.open_view(page, APP, VIEW, ready_selector=READY, settle_ms=1000)
    except splk_ui.UiError as exc:
        pytest.fail("Session as the throwaway admin failed: %s" % exc)
    add_paged_collector(page, mock, "mk" + secrets.token_hex(4))
    run_test(page)
    classes = (page.locator(ROOT).get_attribute("class") or "").split()
    assert ("rc-dark" in classes) == (theme == "dark"), classes
    shot(page, "test-run-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "test-run-%s" % theme)
    # Long notes, one for each discovered item and one for a state key, wrap inside their section on a narrow window.
    size = page.viewport_size
    page.set_viewport_size({"width": 1024, "height": 900})
    page.locator("#rc-f-response_attribute").fill("next_ur")
    page.locator("#rc-f-discover_type").select_option("item_list")
    page.locator("#rc-f-discover_items").fill('["alpha", "bravo"]')
    keep_the_epochs(page)
    run_test(page)
    notes = page.locator(SECTION + " .rc-test-notes li")
    expect(notes.filter(has_text="Paging stopped")).to_have_text(
        [nothing_there(" for item 1 of 2 (id alpha)"), nothing_there(" for item 2 of 2 (id bravo)")])
    expect(notes.filter(has_text="State key")).to_have_text([against_least(" (2 discovered items)")])
    assert notes.evaluate_all("items => items.every(li => li.scrollWidth <= li.clientWidth)")
    notes.first.scroll_into_view_if_needed()
    shot(page, "test-run-nothing-at-attribute-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "test-run-nothing-at-attribute-%s" % theme)
    page.locator("#rc-f-discover_type").select_option("none")
    page.locator("#rc-f-response_attribute").fill("next_url")
    page.locator("#rc-f-state_tracking").uncheck()
    page.set_viewport_size(size)
    # With values hidden: the box, its help and the line above the result read in this theme too.
    page.locator("#rc-test-hide").check()
    run_test(page)
    expect(page.locator(SECTION + " .rc-test-hidden")).to_have_count(1)
    shot(page, "test-run-hidden-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "test-run-hidden-%s" % theme)
    page.locator("#rc-test-hide").uncheck()
    expect(page.locator(SECTION + " .rc-test-stale")).not_to_have_text("")
    run_test(page)
    # Text blocks take their colours from the palette, not Splunk's own for the tag.
    colours = page.locator(SECTION + " .rc-test-text").first.evaluate(
        "e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color]")
    assert colours[0] != colours[1]
    if theme == "dark":
        assert colours[0] != "rgb(255, 255, 255)", colours
    # A failed run, with its fix line, reads in this theme too.
    page.locator("#rc-f-collect_url").fill("%s/status/503" % mock)
    page.locator("#rc-f-pagination_type").select_option("none")
    page.locator("#rc-f-retry_type").select_option("disabled")  # the default retries would take longer than the check waits
    page.locator(SECTION + " .rc-test").click()
    expect(page.locator(SECTION + " .rc-test-fix")).to_contain_text("How to fix:")
    shot(page, "test-run-failed-%s" % theme)
    ux.assert_accessible(page, APP, VIEW, "test-run-failed-%s" % theme)
