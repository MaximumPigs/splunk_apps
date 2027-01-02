"""The Test run section of the collector form (restcollector_test_panel.js and its wiring in
restcollector_collector_form.js), run in a JavaScript engine against the shared harness.

The endpoint's answers are built by the endpoint's own code (``testruncore.public_result`` over
``Exchange`` objects and a ``Redactor``), so the page is read against what the server really says, not a
copy of it. How the section looks, and how it behaves against a real splunkd, stays with
``tests/ui/restcollector`` and ``tests/live/restcollector``.
"""

import json
import time

import pytest

import restcollector_statecore as sc
import restcollector_testruncore as tc
from test_restcollector_collector_form_scripts import (  # noqa: F401
    URL, answers, fill, form, one, shown)
from test_restcollector_collector_json_scripts import COLLECTORS, TOGGLE, doc, json_text, open_json, type_json
from test_restcollector_page_scripts import PROXY, error, failures, node, posts, probe, texts
from test_restcollector_testruncore import NONE, exchange, redactor

TESTRUN = PROXY + "testrun"
BANNER = "Test run: nothing was indexed."
STALE = "The settings have changed since this test. Test again to see their effect."
SELECTORS = [".rc-test", ".rc-test-section", ".rc-test-banner", ".rc-test-cut", ".rc-test-cuts li", ".rc-test-outcome",
             ".rc-test-outcome-text", ".rc-test-fix", ".rc-test-range", ".rc-test-stale", ".rc-test-error",
             ".rc-test-exchange", "details.rc-exchange", ".rc-exchange-summary", ".rc-exchange-body", ".rc-retry-mark",
             ".rc-test-records", ".rc-test-record", ".rc-test-text", ".rc-truncated", ".rc-test-notes li",
             ".rc-test-messages li", ".rc-test-title", ".rc-test-results", ".rc-status", ".rc-test-heading",
             "#rc-test-earliest", "#rc-test-latest", ".rc-test-hint", ".rc-test-field-error", "img", ".rc-form-error",
             ".rc-alert.rc-on", ".rc-alert-text",
             ".rc-test-headers li", ".rc-exchange-status", ".rc-exchange-error", ".rc-exchange-url", ".rc-save"]
TEST = {"click": ".rc-test"}


def answer(exchanges=None, records=(), total=None, notes=(), messages=(), ok=True, message=None, cut_short=(),
           earliest=1_700_000_000, latest=1_700_003_600, secret=None, allowed=frozenset()):
    exchanges = [exchange(status=200)] if exchanges is None else exchanges
    count = len(records) if total is None else total
    if message is None:
        message = "Test finished: %d request%s, %d record%s." % (len(exchanges), "" if len(exchanges) == 1 else "s",
                                                                  count, "" if count == 1 else "s")
    return tc.public_result(exchanges, list(records), count, list(notes), list(messages), ok, message, earliest, latest,
                            redactor(secret) if secret else NONE, allowed, cut_short=list(cut_short))


def served(payload=None, status=200, **more):
    return dict({"post_answers": {TESTRUN: {"status": status, "json": answer() if payload is None else payload}}}, **more)


def drive(node, tmp_path, steps=(), hash="#add", fill_url=True, got=None, answers_=None, probe=(), **overrides):
    """Open a form, give it a URL (an Add needs one), do `steps`, and read the page."""
    first = [fill("#rc-f-collect_url", URL)] if fill_url else []
    overrides.setdefault("post_answers", {TESTRUN: {"json": answer()}})
    return form(node, tmp_path, hash, steps=first + list(steps), answers_=answers_, probe=SELECTORS + list(probe),
                **overrides)


def body(page, index=0):
    return json.loads(posts(page)[index]["data"])


def sent_tests(page):
    return [json.loads(r["data"]) for r in posts(page) if r["url"].startswith(TESTRUN)]


# ---------------------------------------------------------------- where it is

@pytest.mark.parametrize("address", ["#add", "#edit=alpha-orders", "#clone=alpha-orders"])
def test_add_edit_and_clone_each_have_the_test_run_section_in_both_views(node, tmp_path, address):
    page = drive(node, tmp_path, [{"click": TOGGLE}], address, fill_url=False,
                   probe=["legend", ".rc-form", ".rc-view-panel", ".rc-test-host", "label"])
    assert page["errors"] == [], failures(page)
    assert len(probe(page, ".rc-test-section")) == 1 and texts(page, ".rc-test") == ["Test"]
    assert texts(page, "legend")[-1] == "Test run"
    # Under both views, not inside one of them: it is still there with the JSON shown.
    panels = probe(page, ".rc-view-panel")
    assert "hidden" in panels[0]["attrs"] and "hidden" not in panels[1]["attrs"]
    assert texts(page, "label")[-3:] == ["Earliest (optional)", "Latest (optional)", "Hide every value"]
    labels = {p["attrs"]["for"] for p in probe(page, "label")}
    assert {"rc-test-earliest", "rc-test-latest", "rc-test-hide"} <= labels
    # The results are empty until a test runs.
    assert "hidden" in probe(page, ".rc-test-results")[0]["attrs"] and texts(page, ".rc-test-banner") == []


def test_a_user_who_may_not_change_collectors_has_no_test_action(node, tmp_path):
    for address in ("#edit=alpha-orders", "#add", "#clone=alpha-orders"):
        page = drive(node, tmp_path, [], address, fill_url=False, answers_=answers(can_edit=False))
        assert page["errors"] == [], failures(page)
        assert probe(page, ".rc-test") == [] and probe(page, ".rc-test-section") == []
        assert probe(page, "#rc-test-earliest") == []
    assert sent_tests(page) == []


# ---------------------------------------------------------------- what is sent

def test_an_edit_sends_its_name_and_the_settings_as_save_would_and_an_add_or_clone_only_the_settings(node, tmp_path):
    page = drive(node, tmp_path, [TEST], "#edit=alpha-orders", fill_url=False)
    assert page["errors"] == [], failures(page)
    sent = sent_tests(page)
    assert len(sent) == 1 and sorted(sent[0]) == ["name", "settings"] and sent[0]["name"] == "alpha-orders"
    page = drive(node, tmp_path, [{"click": ".rc-save"}], "#edit=alpha-orders", fill_url=False,
                   post_answers={PROXY + "collectors": {"json": {"collector": None}}})
    saved = [json.loads(r["data"]) for r in posts(page)][0]
    assert sent[0]["settings"] == saved["settings"]
    for address in ("#add", "#clone=alpha-orders"):
        page = drive(node, tmp_path, [TEST], address, fill_url=address == "#add")
        sent = sent_tests(page)
        assert len(sent) == 1 and sorted(sent[0]) == ["settings"], address
        assert sent[0]["settings"]["collect_url"] == URL


def test_nothing_secret_is_sent_and_only_the_account_name_is(node, tmp_path):
    page = drive(node, tmp_path, [fill("#rc-f-account", "shop"), TEST])
    assert page["errors"] == [], failures(page)
    sent = sent_tests(page)[0]
    assert sent["settings"]["account"] == "shop"
    assert "password" not in json.dumps(sent).lower()
    assert [r["headers"].get("X-Splunk-Form-Key") for r in posts(page)] == ["form-key"]


def test_earliest_and_latest_are_sent_as_epoch_seconds_and_blank_ones_are_left_out(node, tmp_path):
    before = int(time.time())
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "-1h"), fill("#rc-test-latest", "now"), TEST])
    after = int(time.time())
    sent = sent_tests(page)[0]
    assert sorted(sent) == ["earliest", "latest", "settings"]
    assert isinstance(sent["earliest"], int) and isinstance(sent["latest"], int)
    assert sent["latest"] - sent["earliest"] == 3600 and before <= sent["latest"] <= after + 1
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "2026-12-01T09:00Z"), TEST])
    assert sorted(sent_tests(page)[0]) == ["earliest", "settings"] and sent_tests(page)[0]["earliest"] == 1796115600
    page = drive(node, tmp_path, [TEST])
    assert sorted(sent_tests(page)[0]) == ["settings"]


def test_a_hint_under_each_time_shows_what_it_means_as_it_is_typed(node, tmp_path):
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "1700000000"), fill("#rc-test-latest", "yesterday")])
    assert texts(page, ".rc-test-hint")[0].startswith("= 20") and len(texts(page, ".rc-test-hint")[0]) == len("= 2026-12-21 09:00:00")
    assert "relative time such as -1h" in texts(page, ".rc-test-hint")[1]
    assert sent_tests(page) == []


# ---------------------------------------------------------------- while it runs

def test_while_a_test_runs_the_button_is_off_a_second_press_sends_nothing_and_the_status_says_so(node, tmp_path):
    page = drive(node, tmp_path, [TEST, TEST, {"key": "Enter"}],
                   post_answers={TESTRUN: {"pending": True, "json": {}}}, probe=[".rc-test", ".rc-save"])
    assert page["errors"] == [], failures(page)
    assert len(sent_tests(page)) == 1
    assert probe(page, ".rc-test")[0]["disabled"] is True
    assert texts(page, ".rc-status") == ["Testing..."]
    assert probe(page, ".rc-save")[0]["disabled"] is False  # a test is not a save


def test_a_test_neither_saves_nor_changes_what_was_typed_and_does_not_make_the_form_dirty(node, tmp_path):
    page = drive(node, tmp_path, [TEST, {"click": ".rc-cancel"}], "#edit=alpha-orders", fill_url=False)
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == []  # nothing was typed, and testing is not typing
    assert [r["url"] for r in posts(page)] == [TESTRUN + "?output_mode=json"]
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "-1h"), TEST, {"click": ".rc-cancel"}], "#edit=alpha-orders",
                   fill_url=False)
    assert page["confirms"] == []  # Earliest is not a setting
    page = drive(node, tmp_path, [TEST], probe=["#rc-f-collect_url"])
    assert probe(page, "#rc-f-collect_url")[0]["value"] == URL
    page = drive(node, tmp_path, [TEST, {"click": ".rc-cancel"}])
    assert len(page["confirms"]) == 1  # what was typed before is still unsaved


# ---------------------------------------------------------------- what is shown

def three():
    return [
        exchange(setting="login_url", page=None, status=200, url="https://auth.example.test/login",
                 headers=[("Content-Type", "application/json")], body=b'{"user": "u"}'),
        exchange(status=503, page=1, retry=0, url="https://api.example.test/items?page=1",
                 headers=[("Accept", "a/b"), ("Authorization", "Bearer hunter22")], response_headers=[("Retry-After", "1")],
                 error="the server answered HTTP 503 to the collect_url request"),
        exchange(status=200, page=1, retry=1, url="https://api.example.test/items?page=1"),
    ]


def test_a_finished_test_shows_the_banner_the_outcome_the_range_and_every_request(node, tmp_path):
    shown_answer = answer(three(), records=['{"id": 1}', '{"id": 2}'], total=57,
                          notes=["20 of 57 records are shown."], messages=["a warning of the run"], secret="hunter22")
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": shown_answer}})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-banner") == [BANNER]
    assert texts(page, ".rc-test-outcome-text") == ["Test finished: 3 requests, 57 records."]
    assert texts(page, ".rc-test-fix") == []
    assert len(texts(page, ".rc-test-range")) == 1 and texts(page, ".rc-test-range")[0].startswith("Range: 20")
    assert " to 20" in texts(page, ".rc-test-range")[0]
    assert texts(page, ".rc-test-cut") == []
    assert texts(page, ".rc-exchange-summary") == [
        "Authentication: POST".replace("POST", "GET") + " https://auth.example.test/login - 200 in 7 ms",
        "Collect, page 1: GET https://api.example.test/items?page=1 - 503 in 7 ms",
        "Collect, page 1: Retry #1 GET https://api.example.test/items?page=1 - 200 in 7 ms"]
    assert texts(page, ".rc-retry-mark") == ["Retry #1"]
    assert texts(page, ".rc-test-heading") == ["Requests (3)", "Records that would be indexed: 2 of 57 shown", "Notes",
                                               "Warnings from the run"]
    assert texts(page, ".rc-test-text")[0] == '{"user": "u"}' and texts(page, ".rc-test-text")[-2:] == ['{"id": 1}', '{"id": 2}']
    assert texts(page, ".rc-test-notes li") == ["20 of 57 records are shown."]
    assert texts(page, ".rc-test-messages li") == ["a warning of the run"]
    # What the server hid stays hidden, and no secret is on the page.
    assert "hunter22" not in page["root_text"] and tc.MASK in page["root_text"]
    assert "Authorization: " + tc.MASK in texts(page, ".rc-exchange-body")[1]
    assert "Retry-After: " + tc.MASK in texts(page, ".rc-exchange-body")[1]
    assert texts(page, ".rc-exchange-error") == ["the server answered HTTP 503 to the collect_url request"]
    assert texts(page, ".rc-exchange-status") == ["Status 200, 7 ms", "Status 503, 7 ms", "Status 200, 7 ms"]
    assert page["active"]["classes"] == ["rc-test-title"]
    assert texts(page, ".rc-status") == ["Test finished: 3 requests, 57 records."]
    assert "hidden" not in probe(page, ".rc-test-results")[0]["attrs"]
    # The first request and the failing one are open; the others are closed.
    assert ["open" in p["attrs"] for p in probe(page, "details.rc-exchange")] == [True, True, False]


def test_a_request_with_no_body_or_no_answer_says_so(node, tmp_path):
    lost = exchange(status=None, error="the server did not answer in time (see request_timeout)", page=1)
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer([lost], ok=False, message="x")}})
    body_text = texts(page, ".rc-exchange-body")[0]
    assert "No body" in body_text and "No answer" in body_text and "No headers" in body_text
    assert "the server did not answer in time" in body_text
    assert texts(page, ".rc-exchange-summary") == ["Collect, page 1: GET https://h.example/x - no answer"]


def test_what_the_server_cut_is_marked_and_what_it_did_not_is_not(node, tmp_path):
    long = "https://h.example/" + "a" * 2000
    cut = exchange(url=long, body=b"b" * 3000, headers=[("Accept", "a")] * 60, status=200)
    plain = exchange(url="https://h.example/short", body=b"{}", status=200)
    page = drive(node, tmp_path, [{"click": ".rc-test"}], post_answers={TESTRUN: {"json": answer(
        [cut, plain], records=["r" * 5000, "short"])}})
    assert page["errors"] == [], failures(page)
    marks = [m.strip() for m in texts(page, ".rc-truncated")]
    assert marks.count("(truncated at 1,024 characters)") == 3  # the url, the body and the first record
    assert marks.count("(more headers not shown)") == 1
    # Each mark sits with what it marks: the second request has none.
    assert "truncated" not in texts(page, ".rc-exchange-body")[1] and "more headers" not in texts(page, ".rc-exchange-body")[1]
    assert len(texts(page, ".rc-test-record")) == 2 and "truncated" not in texts(page, ".rc-test-record")[1]


def test_markup_in_anything_the_api_sent_is_text_and_never_a_node(node, tmp_path):
    evil = '<img src=x onerror="alert(1)">'
    shown_answer = answer(
        [exchange(url="https://h.example/?q=" + evil, body=evil.encode(), headers=[("User-Agent", evil)], status=200,
                  response_headers=[("Content-Type", evil)], error=evil, item=evil)],
        records=[evil], notes=[evil], messages=[evil], message="Test finished: " + evil)
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": shown_answer}})
    assert page["errors"] == [], failures(page)
    assert probe(page, "img") == []
    assert texts(page, ".rc-test-text")[0] == evil and texts(page, ".rc-test-text")[-1] == evil
    assert texts(page, ".rc-test-notes li") == [evil] and texts(page, ".rc-test-messages li") == [evil]
    assert evil in texts(page, ".rc-test-outcome-text")[0] and evil in texts(page, ".rc-exchange-summary")[0]


def test_no_records_is_said_and_a_full_twenty_are_shown(node, tmp_path):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer([exchange(status=200)], records=[])}})
    assert "No records." in texts(page, ".rc-test-heading") and texts(page, ".rc-test-record") == []
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer(records=["{}"] * 50, total=50)}})
    assert "Records that would be indexed: 20 of 50 shown" in texts(page, ".rc-test-heading")
    assert len(texts(page, ".rc-test-record")) == 20


def test_a_run_a_cap_cut_short_says_so_in_a_second_banner_and_does_not_repeat_the_line_as_a_note(node, tmp_path):
    cap = "Stopped after 2 pages of collect_url: the run would ask for page 3."
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer(
        [exchange(status=200)], notes=[cap, "20 of 57 records are shown."], cut_short=[cap])}})
    assert texts(page, ".rc-test-banner") == [BANNER]
    assert texts(page, ".rc-test-cuts li") == [cap]
    assert texts(page, ".rc-test-cut")[0].startswith("The test was cut short:")
    assert probe(page, ".rc-test-cut")[0]["attrs"]["role"] == "note"
    assert texts(page, ".rc-test-notes li") == ["20 of 57 records are shown."]
    page = drive(node, tmp_path, [TEST])
    assert texts(page, ".rc-test-cut") == []  # a clean run has no second banner


def test_a_note_that_nothing_was_at_the_attribute_is_under_notes_with_no_cut_banner(node, tmp_path):
    note = ("Paging stopped after page 1 of collect_url: the first response had nothing at response_attribute. "
            "This may be the only page; if the API has more, check response_attribute.")
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer([exchange(status=200)],
                                                                                notes=[note])}})
    assert texts(page, ".rc-test-notes li") == [note]
    assert texts(page, ".rc-test-cut") == []
    assert "Notes" in texts(page, ".rc-test-heading")


@pytest.mark.parametrize("ok", [True, False])
def test_a_note_about_the_order_of_the_records_is_under_notes_with_no_cut_banner(node, tmp_path, ok):
    note = sc.order_note("newest", "greatest", {"number"})
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": answer(
        [exchange(status=200)], notes=[note], ok=ok, message="Test finished." if ok else "page 2: failed")}})
    assert texts(page, ".rc-test-notes li") == [note]
    assert texts(page, ".rc-test-cut") == []
    assert "Notes" in texts(page, ".rc-test-heading")


def test_a_failed_test_says_what_failed_and_how_to_fix_it_and_still_shows_what_was_collected(node, tmp_path):
    failed = answer(three()[:2], records=['{"id": 1}'], ok=False, message="the server answered HTTP 503 to the collect_url request")
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": failed}})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-outcome-text") == ["The test failed: the server answered HTTP 503 to the collect_url request"]
    assert texts(page, ".rc-test-fix") == [
        "How to fix: The API is busy or failing: test again later, or set retries in the Retries section."]
    assert texts(page, ".rc-test-banner") == [BANNER] and texts(page, ".rc-test-text")[-1] == '{"id": 1}'
    # Said in the page's alert: its status line is drawn as a success.
    assert texts(page, ".rc-alert-text") == ["The test failed: the server answered HTTP 503 to the collect_url request"]
    assert len(probe(page, ".rc-alert.rc-on")) == 1 and texts(page, ".rc-status") == [""]
    assert page["active"]["classes"] == ["rc-test-title"]


def test_an_answer_that_was_cut_off_points_at_the_connection_not_the_url(node, tmp_path):
    closed = "the connection was closed before the response was complete"
    failed = answer([exchange(status=None, error=closed)], ok=False, message=closed)
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": failed}})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-fix") == [
        "How to fix: The connection closed before the whole answer arrived. Test again; if it keeps happening, "
        "check the API, and any proxy or load balancer between it and Splunk."]


def test_a_new_test_clears_the_last_failure_and_closing_the_form_clears_what_a_test_said(node, tmp_path):
    failed = answer(ok=False, message="the server answered HTTP 503 to the collect_url request")
    page = drive(node, tmp_path, [TEST, TEST], post_answers={TESTRUN: [{"json": failed}, {"json": answer()}]})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-alert-text") == [""] and texts(page, ".rc-status") == ["Test finished: 1 request, 0 records."]
    page = drive(node, tmp_path, [TEST, {"click": ".rc-cancel"}], post_answers={TESTRUN: {"json": failed}},
                 confirm_result=True)
    assert texts(page, ".rc-alert-text") == [""] and texts(page, ".rc-status") == [""]
    page = drive(node, tmp_path, [TEST, {"click": ".rc-cancel"}], "#edit=alpha-orders", fill_url=False)
    assert texts(page, ".rc-status") == [""] and probe(page, ".rc-test-section") == []


def test_a_failed_sign_in_points_at_the_account(node, tmp_path):
    failed = answer([exchange(setting="login_url", page=None, status=401, error="the server answered HTTP 401")], ok=False,
                    message="the server answered HTTP 401 to the login_url request")
    page = drive(node, tmp_path, [fill("#rc-f-account", "shop"), TEST], post_answers={TESTRUN: {"json": failed}})
    assert texts(page, ".rc-test-fix") == ['How to fix: Check the account "shop" on the Configuration page: its credentials and sign-in URL.']


def test_a_change_after_a_result_says_the_result_is_out_of_date(node, tmp_path):
    page = drive(node, tmp_path, [TEST, fill("#rc-f-collect_url", URL + "2")])
    assert texts(page, ".rc-test-stale") == [STALE]
    page = drive(node, tmp_path, [TEST])
    assert texts(page, ".rc-test-stale") == [""]
    page = drive(node, tmp_path, [TEST, {"click": TOGGLE}, fill("#rc-json-text", "{}")])
    assert texts(page, ".rc-test-stale") == [STALE]
    # Edited while the test ran: the result that lands is already out of date.
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, fill("#rc-f-collect_url", URL + "2")])
    assert texts(page, ".rc-test-stale") == [STALE]


def test_a_second_test_replaces_the_first_result(node, tmp_path):
    page = drive(node, tmp_path, [TEST, fill("#rc-f-collect_url", URL + "2"), TEST])
    assert len(sent_tests(page)) == 2 and texts(page, ".rc-test-banner") == [BANNER]
    assert texts(page, ".rc-test-stale") == [""] and len(texts(page, ".rc-test-outcome-text")) == 1


# ---------------------------------------------------------------- refused before it is sent

def test_a_person_who_goes_on_editing_is_not_pulled_back_to_the_result(node, tmp_path):
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, {"focus": "#rc-f-collect_url", "drain": False}])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-banner") == [BANNER]            # the result is there
    assert page["active"]["attrs"]["id"] == "rc-f-collect_url"   # and focus stayed where the person went
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, {"focus": "#rc-test-latest", "drain": False}])
    assert page["active"]["classes"] == ["rc-test-title"]        # still in the section: the result takes it
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, {"focus": "#rc-f-collect_url", "drain": False}],
                 post_answers={TESTRUN: refusal("x", 503)})
    assert page["active"]["attrs"]["id"] == "rc-f-collect_url"
    page = drive(node, tmp_path, [{"focus": "#rc-f-collect_url"}, TEST, TEST])
    assert page["active"]["classes"] == ["rc-test-title"]        # focus moved before the test started does not count


def test_a_line_beside_the_button_says_a_test_is_running_and_goes_when_it_ends(node, tmp_path):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"pending": True, "json": {}}}, probe=[".rc-test-progress"])
    assert texts(page, ".rc-test-progress") == ["Testing... this can take up to 25 seconds."]
    assert probe(page, ".rc-test-progress")[0]["attrs"]["aria-hidden"] == "true"  # the status line says it aloud
    page = drive(node, tmp_path, [TEST], probe=[".rc-test-progress"])
    assert texts(page, ".rc-test-progress") == [""]


def test_the_out_of_date_note_is_read_out(node, tmp_path):
    page = drive(node, tmp_path, [TEST])
    assert probe(page, ".rc-test-stale")[0]["attrs"]["role"] == "status"


@pytest.mark.parametrize("payload", [{}, {"ok": True}, {"exchanges": "none"}])
def test_an_answer_without_a_list_of_requests_draws_nothing_and_is_said_in_words(node, tmp_path, payload):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": payload}})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-error")[0].startswith("The test endpoint answered something this page cannot read.")
    assert texts(page, ".rc-test-banner") == []


def test_an_answer_that_is_not_json_or_does_not_come_is_said_in_words(node, tmp_path):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"reject": {"status": 200, "text": "parsererror"}}},
                 probe=[".rc-test"])
    assert texts(page, ".rc-test-error")[0].startswith("The test endpoint answered something this page cannot read.")
    assert probe(page, ".rc-test")[0]["disabled"] is False
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"reject": {"status": 0, "text": "timeout"}}},
                 probe=[".rc-test"])
    assert texts(page, ".rc-test-error")[0].startswith("Splunk did not answer in time.")
    assert probe(page, ".rc-test")[0]["disabled"] is False


def test_an_earliest_in_the_future_or_a_latest_of_zero_alone_is_refused_at_the_field(node, tmp_path):
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "+1h"), TEST])
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-field-error")[0].startswith("Earliest must be in the past when Latest is blank.")
    page = drive(node, tmp_path, [fill("#rc-test-latest", "0"), TEST])
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-field-error")[1].startswith("Latest must be after 1970-01-01 when Earliest is blank.")
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "+1h"), fill("#rc-test-latest", "+2h"), TEST])
    assert len(sent_tests(page)) == 1  # both ends given: the endpoint accepts a range in the future


def test_a_failed_sign_in_names_the_account_the_json_says(node, tmp_path):
    failed = answer([exchange(setting="login_url", page=None, status=401, error="x")], ok=False, message="x")
    edited = json.dumps({"name": "", "settings": {"collect_url": URL, "account": "feed"}})
    page = drive(node, tmp_path, open_json(type_json(edited), TEST), fill_url=False,
                 post_answers={TESTRUN: {"json": failed}})
    assert texts(page, ".rc-test-fix") == ['How to fix: Check the account "feed" on the Configuration page: its credentials and sign-in URL.']


def test_a_form_with_problems_sends_nothing_marks_each_field_and_focuses_the_first(node, tmp_path):
    page = drive(node, tmp_path, [fill("#rc-f-request_timeout", "999"), fill("#rc-f-interval", "x"), TEST],
                   probe=["#rc-f-request_timeout-error", "#rc-f-interval-error"])
    assert page["errors"] == [], failures(page)
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-error") == ["The test did not run: 2 fields need attention. Each is marked below."]
    assert texts(page, "#rc-f-request_timeout-error")[0].startswith("request_timeout:")
    assert page["active"]["attrs"]["id"] == "rc-f-interval"  # the first in the form's order
    page = drive(node, tmp_path, [fill("#rc-f-request_timeout", "999"), TEST])
    assert texts(page, ".rc-test-error") == ["The test did not run: one field needs attention. Each is marked below."]
    assert page["active"]["attrs"]["id"] == "rc-f-request_timeout" and texts(page, ".rc-form-error") == [""]


def test_a_missing_url_stops_a_test_and_a_blank_name_does_not(node, tmp_path):
    page = drive(node, tmp_path, [TEST], fill_url=False)
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-error") == ["The test did not run: one field needs attention. Each is marked below."]
    assert page["active"]["attrs"]["id"] == "rc-f-collect_url"
    page = drive(node, tmp_path, [TEST], probe=["#rc-f-name-error"])
    assert len(sent_tests(page)) == 1 and texts(page, "#rc-f-name-error") == [""]


@pytest.mark.parametrize("text", ["yesterday", "2026-02-30", "-5x", "-99999y", "5000000000", "1e9"])
def test_an_earliest_that_cannot_be_read_stops_the_test_and_the_field_says_why(node, tmp_path, text):
    page = drive(node, tmp_path, [fill("#rc-test-earliest", text), TEST])
    assert page["errors"] == [], failures(page)
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-error") == ["The test did not run: Earliest needs attention."]
    assert texts(page, ".rc-test-field-error")[0] and page["active"]["attrs"]["id"] == "rc-test-earliest"
    assert probe(page, "#rc-test-earliest")[0]["attrs"]["aria-invalid"] == "true"
    # Mending it clears the mark.
    page = drive(node, tmp_path, [fill("#rc-test-earliest", text), TEST, fill("#rc-test-earliest", "-1h")])
    assert probe(page, "#rc-test-earliest")[0]["attrs"]["aria-invalid"] == "false"
    assert texts(page, ".rc-test-field-error")[0] == ""
    assert texts(page, ".rc-test-error") == [""]
    # With both wrong, the sentence stays until the second is mended too.
    both = [fill("#rc-test-earliest", text), fill("#rc-test-latest", "y"), TEST, fill("#rc-test-earliest", "-1h")]
    page = drive(node, tmp_path, both)
    assert texts(page, ".rc-test-error") == ["The test did not run: Earliest and Latest need attention."]
    page = drive(node, tmp_path, both + [fill("#rc-test-latest", "now")])
    assert texts(page, ".rc-test-error") == [""]


def test_mending_a_time_or_a_setting_leaves_the_failure_of_a_test_that_ran(node, tmp_path):
    for mend in (fill("#rc-test-earliest", "-1h"), fill("#rc-f-request_timeout", "31")):
        page = drive(node, tmp_path, [TEST, mend], post_answers={TESTRUN: error("The test could not start.", 500)})
        assert texts(page, ".rc-test-error")[0].startswith("The test could not start.")
    # Also when a refusal of the page's own came before it: what that one pointed at is not this one's.
    for field, mended in (("#rc-test-earliest", "-1h"), ("#rc-f-request_timeout", "31")):
        steps = [fill(field, "x"), TEST, fill(field, mended), TEST, fill(field, mended)]
        page = drive(node, tmp_path, steps, post_answers={TESTRUN: error("The test could not start.", 500)})
        assert len(sent_tests(page)) == 1
        assert texts(page, ".rc-test-error")[0].startswith("The test could not start.")


def test_an_earliest_not_before_latest_is_refused_and_both_bad_times_are_named(node, tmp_path):
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "now"), fill("#rc-test-latest", "-1h"), TEST])
    assert sent_tests(page) == [] and texts(page, ".rc-test-field-error")[0] == "Earliest must be before Latest."
    page = drive(node, tmp_path, [fill("#rc-test-earliest", "x"), fill("#rc-test-latest", "y"), TEST])
    assert texts(page, ".rc-test-error") == ["The test did not run: Earliest and Latest need attention."]
    assert page["active"]["attrs"]["id"] == "rc-test-earliest"
    page = drive(node, tmp_path, [fill("#rc-test-latest", "y"), TEST])
    assert texts(page, ".rc-test-error") == ["The test did not run: Latest needs attention."]
    assert page["active"]["attrs"]["id"] == "rc-test-latest"


# ---------------------------------------------------------------- the JSON view

def test_in_the_json_view_a_test_runs_what_the_json_says_without_leaving_the_view(node, tmp_path):
    edited = json.dumps({"name": "", "settings": {"collect_url": "https://json.example.test/x", "interval": "900"}})
    page = drive(node, tmp_path, open_json(type_json(edited), TEST), fill_url=False, probe=[".rc-tab", "#rc-json-text"])
    assert page["errors"] == [], failures(page)
    sent = sent_tests(page)
    assert len(sent) == 1 and sent[0]["settings"]["collect_url"] == "https://json.example.test/x"
    assert sent[0]["settings"]["interval"] == "900" and "name" not in sent[0]
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]
    assert probe(page, "#rc-json-text")[0]["value"] == edited  # not rewritten, not applied to the form
    assert texts(page, ".rc-test-banner") == [BANNER]
    assert [p["attrs"]["id"] for p in probe(page, "#rc-test-earliest")] == ["rc-test-earliest"] and len(probe(page, ".rc-test")) == 1


def test_in_the_json_view_text_that_is_not_valid_sends_nothing_and_lists_the_problems(node, tmp_path):
    page = drive(node, tmp_path, open_json(type_json("{not json"), TEST), fill_url=False,
                   probe=[".rc-json-problems li", ".rc-json-summary"])
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-error") == ["The test did not run: the JSON needs attention."]
    assert texts(page, ".rc-json-summary") == ["The test did not run: the JSON needs attention. Each problem is listed below."]
    assert len(probe(page, ".rc-json-problems li")) == 1
    bad = json.dumps({"name": "x", "settings": {"collect_url": "http://plain", "request_timeout": "999"}})
    page = drive(node, tmp_path, open_json(type_json(bad), TEST), fill_url=False, probe=[".rc-json-problems li"])
    assert sent_tests(page) == [] and len(probe(page, ".rc-json-problems li")) == 2


# A refused test, then what a person does next: the sentence beside Test stays only while what it points at does.
TO_FORM = {"click": "#rc-view-form"}
SAVE = {"click": ".rc-save"}
BAD, GOOD = (type_json(doc("n", {"interval": value})) for value in ("0", "60"))
MARKED = "The test did not run: one field needs attention. Each is marked below."
LISTED = "The test did not run: the JSON needs attention."
REFUSED_IN_FORM = [fill("#rc-f-name", "n"), fill("#rc-f-interval", "0"), TEST]
REFUSED_IN_JSON = [{"click": TOGGLE}, BAD, TEST]


@pytest.mark.parametrize("steps,said,marked", [
    (REFUSED_IN_FORM, MARKED, True),
    (REFUSED_IN_FORM + [{"click": TOGGLE}, GOOD, TO_FORM], "", False),
    (REFUSED_IN_FORM + [{"click": TOGGLE}, BAD, TO_FORM], MARKED, True),
    # Only the name is wrong now, and a test does not ask for it.
    (REFUSED_IN_FORM + [{"click": TOGGLE}, type_json(doc("-n", {"interval": "60"})), TO_FORM], "", False),
    (REFUSED_IN_FORM + [{"click": TOGGLE}, GOOD, SAVE], "", False),
    (REFUSED_IN_FORM + [{"click": TOGGLE}, BAD, SAVE], "", False),
    (REFUSED_IN_JSON, LISTED, False),
    (REFUSED_IN_JSON + [GOOD, TO_FORM], "", False),
    (REFUSED_IN_JSON + [GOOD, SAVE], "", False),
    (REFUSED_IN_JSON + [SAVE], "", False),
], ids=["form", "form-json-mended", "form-json-still-bad", "form-json-bad-name", "form-json-save", "form-json-save-bad",
        "json", "json-mended", "json-save", "json-save-bad"])
def test_a_refused_tests_sentence_goes_when_the_marks_or_the_list_it_points_at_go(node, tmp_path, steps, said, marked):
    page = drive(node, tmp_path, steps, post_answers={COLLECTORS: error("The server is busy.", 503)},
                 probe=["#rc-f-interval-error"])
    assert page["errors"] == [], failures(page)
    assert sent_tests(page) == []
    assert texts(page, ".rc-test-error") == [said]
    assert bool(texts(page, "#rc-f-interval-error")[0]) is marked


def test_in_the_json_view_a_name_problem_does_not_stop_a_test(node, tmp_path):
    odd = json.dumps({"name": "not a valid name!", "settings": {"collect_url": URL}})
    page = drive(node, tmp_path, open_json(type_json(odd), TEST), fill_url=False)
    assert len(sent_tests(page)) == 1
    clash = json.dumps({"name": "alpha-orders", "settings": {"collect_url": URL}})
    page = drive(node, tmp_path, open_json(type_json(clash), TEST), fill_url=False)
    assert len(sent_tests(page)) == 1


# ---------------------------------------------------------------- what the endpoint refuses

def refusal(text, status):
    return {"status": status, "json": {"messages": [{"type": "ERROR", "text": text}]}}


@pytest.mark.parametrize("message,still_closed", [
    # What a run can only find out once the templates are filled in: a 200 whose test failed on a setting.
    ("collect_url: must start with https:// (a plain http:// URL is refused)", ["results"]),
    # Nothing here is a setting's own problem, so what the person closed stays closed.
    ("the server answered HTTP 503", ["collect", "results"]),
    ("not_a_setting: x", ["collect", "results"])])
def test_a_finished_test_that_failed_on_a_setting_opens_its_closed_section(node, tmp_path, message, still_closed):
    closing = [{"click": '[data-fid="section:%s"]' % s} for s in ("collect", "results")]
    page = drive(node, tmp_path, closing + [TEST], probe=[".rc-section-toggle", ".rc-section-body"],
                 **served(answer(ok=False, message=message)))
    assert page["errors"] == [], failures(page)
    toggles = probe(page, ".rc-section-toggle")
    assert [t["attrs"]["data-fid"].split(":")[1] for t in toggles
            if t["attrs"]["aria-expanded"] == "false"] == still_closed
    hidden = [b["attrs"]["id"] for b in probe(page, ".rc-section-body") if "hidden" in b["attrs"]]
    assert hidden == ["rc-s-" + s for s in still_closed]
    # The result keeps the focus: the person reads what failed first.
    assert page["active"]["classes"] == ["rc-test-title"]


def test_a_400_that_names_a_setting_is_shown_beside_the_test_and_at_the_field_with_how_to_fix_it(node, tmp_path):
    text = "collect_url: must start with https:// (a plain http:// URL is refused)"
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: refusal(text, 400)}, probe=["#rc-f-collect_url-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-error")[0].startswith(text)
    assert texts(page, ".rc-test-fix") == ["How to fix: Correct collect_url in the Collect section, then test again."]
    assert texts(page, "#rc-f-collect_url-error") == [text]
    assert probe(page, ".rc-test")[0]["disabled"] is False and texts(page, ".rc-status") == [""]


@pytest.mark.parametrize("text,status", [(tc.FORBIDDEN, 403), (tc.NO_SESSION, 401),
                                         ("The collector could not be read (HTTP 500); check that Splunk is running and try again.", 503),
                                         ("No collector named x exists.", 404), ("More than one app holds it.", 409),
                                         ("The request is too large.", 413), ("earliest must be before latest.", 400)])
def test_each_refusal_of_the_endpoint_is_said_in_its_own_words_and_the_button_works_again(node, tmp_path, text, status):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: refusal(text, status)}, probe=[".rc-test"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-error")[0] == text
    assert probe(page, ".rc-test")[0]["disabled"] is False
    assert texts(page, ".rc-test-banner") == [] and probe(page, ".rc-test-error")[0]["attrs"]["role"] == "alert"


def test_a_failure_to_reach_splunk_or_a_session_that_ended_is_said(node, tmp_path):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"status": 401, "json": {}}})
    assert texts(page, ".rc-test-error") == ["Your Splunk session has ended. Reload the page and sign in again."]
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"status": 500, "json": {}}})
    assert texts(page, ".rc-test-error") == ["Request failed with HTTP 500."]
    page = drive(node, tmp_path, [TEST], post_answers={})  # the harness refuses it with status 500 and no body
    assert texts(page, ".rc-test-error")[0].startswith("Request failed")


@pytest.mark.parametrize("junk", [None, [], "text", 5, {}, {"exchanges": None}, {"exchanges": "x"}, {"ok": True}])
def test_an_answer_the_page_cannot_read_is_said_and_never_thrown(node, tmp_path, junk):
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": junk}}, probe=[".rc-test"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-error")[0].startswith("The test endpoint answered something this page cannot read.")
    assert probe(page, ".rc-test")[0]["disabled"] is False and texts(page, ".rc-test-banner") == []


def test_an_answer_with_odd_parts_is_drawn_without_an_error(node, tmp_path):
    odd = {"ok": False, "message": None, "exchanges": [None, 5, {"stage": "collect"}, {"request": {"headers": "x", "truncated": 5},
           "response": {"status": "200", "headers": [None, 1]}, "retry": "x", "page": "y"}],
           "records": [None, 5, {"text": 5}], "records_total": "n", "notes": [None, 1], "messages": "x",
           "cut_short": [3, None], "range": {"earliest": "x"}}
    page = drive(node, tmp_path, [TEST], post_answers={TESTRUN: {"json": odd}})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-banner") == [BANNER]


# ---------------------------------------------------------------- closing the form

def test_a_late_answer_after_the_form_was_closed_draws_nothing_and_throws_nothing(node, tmp_path):
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, {"click": ".rc-cancel", "drain": False}],
                   probe=[".rc-list"])
    assert page["errors"] == [], failures(page)
    assert len(sent_tests(page)) == 1
    assert probe(page, ".rc-test-section") == [] and probe(page, ".rc-test-results") == []
    assert texts(page, ".rc-test-banner") == [] and texts(page, ".rc-status") == [""]


def test_a_test_when_the_endpoint_answers_after_a_later_form_opened_does_not_draw_into_it(node, tmp_path):
    page = drive(node, tmp_path, [{"click": ".rc-test", "drain": False}, {"click": ".rc-cancel", "drain": False},
                                    {"hash": "#add"}])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-banner") == [] and len(probe(page, ".rc-test-section")) == 1


# ---------------------------------------------------------------- the keyboard

def test_the_test_is_a_button_with_labelled_fields_a_person_can_reach_by_keyboard(node, tmp_path):
    page = drive(node, tmp_path, [], probe=["button.rc-test", "input#rc-test-earliest", "input#rc-test-latest",
                                               "details", "summary"])
    for selector in ("#rc-test-earliest", "#rc-test-latest"):
        entry = probe(page, selector)[0]
        assert entry["attrs"]["type"] == "text" and "tabindex" not in entry["attrs"]
        assert entry["attrs"]["aria-describedby"] == " ".join(
            "%s-%s" % (selector[1:], part) for part in ("help", "hint", "error"))
    assert len(probe(page, "button.rc-test")) == 1 and probe(page, "button.rc-test")[0]["attrs"]["type"] == "button"
    page = drive(node, tmp_path, [TEST], probe=["details", "summary"])
    assert len(probe(page, "summary")) == 1  # a native summary: the browser makes it operable
    assert page["active"]["attrs"]["tabindex"] == "-1" and page["active"]["classes"] == ["rc-test-title"]


# ---------------------------------------------------------------- hide every value

TICK = {"check": "#rc-test-hide"}
UNTICK = {"uncheck": "#rc-test-hide"}
HIDE = ["#rc-test-hide", "#rc-test-hide-help", ".rc-test-hidden"]
VALUES_HIDDEN = ("Values are hidden in this result: ******** stands in for a value, and is not what was sent or "
                 "received.")


def hidden_answer(**more):
    """What the endpoint answers when it was asked to hide values."""
    return tc.public_result([exchange(status=200, url="https://api.example.test/items?q=zqSeen")],
                            ['{"a": "zqSeen"}'], 1, [], [], True, "Test finished: 1 request, 1 record.",
                            1_700_000_000, 1_700_003_600, NONE, frozenset(), url_settings={}, **more)


HIDDEN = {TESTRUN: {"json": hidden_answer()}}


def test_the_box_is_unticked_says_what_it_does_and_unticked_nothing_new_is_sent_or_said(node, tmp_path):
    page = drive(node, tmp_path, [TEST], probe=HIDE)
    assert page["errors"] == [], failures(page)
    box = probe(page, "#rc-test-hide")[0]
    assert box["attrs"]["type"] == "checkbox" and box["checked"] is False and "tabindex" not in box["attrs"]
    assert box["attrs"]["aria-describedby"] == "rc-test-hide-help"
    help_text = texts(page, "#rc-test-hide-help")[0]
    assert "******** for values" in help_text and "a secret an API uses as a name would show" in help_text
    assert "the parts of its path typed in a URL setting" in help_text
    for header in ("Accept", "Content-Length", "Content-Type", "Host", "User-Agent"):
        assert header in help_text
    assert "hide_values" not in sent_tests(page)[0] and texts(page, ".rc-test-hidden") == []


def test_a_ticked_box_asks_for_hidden_values_and_the_result_says_they_are_hidden(node, tmp_path):
    page = drive(node, tmp_path, [TICK, TEST], probe=HIDE, post_answers=HIDDEN)
    assert page["errors"] == [], failures(page)
    assert sent_tests(page)[0]["hide_values"] is True
    assert texts(page, ".rc-test-hidden") == [VALUES_HIDDEN] and texts(page, ".rc-test-banner") == [BANNER]
    assert texts(page, ".rc-test-text")[-1] == '{"a": "********"}'
    assert "zqSeen" not in json.dumps(texts(page, ".rc-test-results"))
    page = drive(node, tmp_path, [TICK, UNTICK, TEST], probe=HIDE)
    assert "hide_values" not in sent_tests(page)[0] and texts(page, ".rc-test-hidden") == []


def test_the_line_says_what_the_answer_did_and_not_what_the_box_says_now(node, tmp_path):
    page = drive(node, tmp_path, [TICK, TEST, UNTICK], probe=HIDE, post_answers=HIDDEN)
    assert texts(page, ".rc-test-hidden") == [VALUES_HIDDEN] and texts(page, ".rc-test-stale") == [STALE]
    page = drive(node, tmp_path, [TEST], probe=HIDE, post_answers=HIDDEN)
    assert texts(page, ".rc-test-hidden") == [VALUES_HIDDEN]


@pytest.mark.parametrize("steps", [[TEST, TICK], [TICK, TEST, UNTICK],
                                   [{"click": ".rc-test", "drain": False}, TICK]],
                         ids=["ticked after", "unticked after", "ticked while it ran"])
def test_changing_the_box_marks_the_result_out_of_date(node, tmp_path, steps):
    answers_to = HIDDEN if steps[0] == TICK else {TESTRUN: {"json": answer()}}
    page = drive(node, tmp_path, steps, post_answers=answers_to)
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-stale") == [STALE]


def test_the_box_before_a_test_says_nothing_and_is_no_unsaved_setting(node, tmp_path):
    page = drive(node, tmp_path, [TICK, {"click": ".rc-cancel"}], "#edit=alpha-orders", fill_url=False)
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == [] and texts(page, ".rc-test-stale") == []


def test_a_form_opened_again_has_the_box_unticked(node, tmp_path):
    page = drive(node, tmp_path, [TICK, {"click": ".rc-cancel"}, {"hash": "#add"}], fill_url=False, probe=HIDE)
    assert page["errors"] == [], failures(page)
    assert [p["checked"] for p in probe(page, "#rc-test-hide")] == [False]


@pytest.mark.parametrize("sent", [answer(records=['{"a": "zqSeen"}']),
                                  dict(answer(records=['{"a": "zqSeen"}']), values_hidden="true")],
                         ids=["not said", "not the word true"])
def test_an_answer_that_does_not_say_it_hid_the_values_asked_for_is_not_drawn(node, tmp_path, sent):
    page = drive(node, tmp_path, [TICK, TEST], post_answers={TESTRUN: {"json": sent}}, probe=HIDE + [".rc-test"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-error")[0].startswith("The test endpoint answered something this page cannot read.")
    assert texts(page, ".rc-test-banner") == [] and texts(page, ".rc-test-text") == []
    assert "zqSeen" not in json.dumps(texts(page, ".rc-test-results"))
    assert probe(page, ".rc-test")[0]["disabled"] is False
    # Nothing is announced as done, and focus is on the button to try again.
    assert texts(page, ".rc-status") == [""] and page["active"]["classes"][-1] == "rc-test"


def test_an_unconfirmed_answer_after_a_result_draws_nothing_of_it(node, tmp_path):
    first = answer(records=['{"a": "first"}'])
    page = drive(node, tmp_path, [TEST, TICK, TEST], probe=HIDE,
                 post_answers={TESTRUN: [{"json": first}, {"json": answer(records=['{"a": "zqSeen"}'])}]})
    assert page["errors"] == [], failures(page)
    assert "zqSeen" not in json.dumps(texts(page, ".rc-test-text"))
    assert texts(page, ".rc-test-error")[0].startswith("The test endpoint answered something this page cannot read.")


def test_after_a_hidden_test_an_unticked_one_is_drawn_as_usual(node, tmp_path):
    page = drive(node, tmp_path, [TICK, TEST, UNTICK, TEST], probe=HIDE,
                 post_answers={TESTRUN: [{"json": hidden_answer()}, {"json": answer(records=['{"a": "plain"}'])}]})
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-test-text")[-1] == '{"a": "plain"}' and texts(page, ".rc-test-hidden") == []
    assert texts(page, ".rc-test-error") == [""]
