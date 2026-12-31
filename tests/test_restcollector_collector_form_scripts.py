"""The collector form of the Inputs page (restcollector_collector_form.js and the routing in
restcollector_inputs.js), run in a JavaScript engine against the shared harness.

What a person does is driven step by step: open Add, Edit or Clone from an address, type, choose a
type, save, cancel. The rules the form checks are held against the server's in
test_restcollector_schema.py; here is the behaviour around them.
"""

import json
import os

import pytest

from test_restcollector_page_scripts import (  # noqa: F401
    ACCOUNTS, COLLECTORS, PROXY, READ_ONLY_INPUTS, STATIC_DIR, accounts_answer, collector, collectors_answer, error,
    failures, node, posts, probe, run_page, texts)

SCHEMA_URL = "/en-US/static/app/restcollector/restcollector_collector_schema.json"
SCHEMA = json.load(open(os.path.join(STATIC_DIR, "restcollector_collector_schema.json"), encoding="utf-8"))
NAMES = [i["name"] for i in SCHEMA["settings"]]
URL = "https://api.example.com/items"


def stored(**values):
    """Every setting as text, as the endpoint gives it for Edit and Clone."""
    settings = {name: "" for name in NAMES}
    settings.update({"collect_url": URL, "interval": "300", "index": "main", "sourcetype": "restcollector"})
    settings.update(values)
    return settings


def one(name="alpha-orders", **values):
    row = collector(name, True, "api.example.com", 300, "main", "shop")
    row["settings"] = stored(**values)
    return row


def answers(name="alpha-orders", can_edit=True, indexes=("main", "events", "_internal"), settings=None, **more):
    got = {
        COLLECTORS: {"json": collectors_answer(can_edit=can_edit)},
        SCHEMA_URL: {"json": SCHEMA},
        ACCOUNTS: {"json": accounts_answer()},
        COLLECTORS + "?form=1": {"json": {"can_edit": can_edit, "indexes": list(indexes)}},
        COLLECTORS + "?name=" + name: {"json": {"can_edit": can_edit, "indexes": list(indexes),
                                                  "collector": one(name, **(settings or {}))}},
    }
    got.update(more)
    return got


def form(node, tmp_path, hash="#add", steps=None, answers_=None, **overrides):
    return run_page(node, tmp_path, "inputs", answers_ or answers(), steps=steps or [], hash=hash, **overrides)


FIELDS = [".rc-section", ".rc-field", ".rc-form-title", ".rc-form-error", ".rc-save", ".rc-cancel"]


def is_hidden(entry):
    return "rc-hidden" in entry["attrs"].get("class", "").split()


def shown(page):
    return [p["attrs"]["data-field"] for p in probe(page, ".rc-field") if not is_hidden(p)]


def test_add_opens_the_form_in_place_of_the_list_from_the_address(node, tmp_path):
    page = form(node, tmp_path, "#add", probe=FIELDS + [".rc-list", "legend"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-title") == ["Add a collector"]
    assert texts(page, "legend") == [s["label"] for s in SCHEMA["sections"]] + ["Test run"]
    assert is_hidden(probe(page, ".rc-list")[0])
    assert page["active"]["classes"] == ["rc-form-title"]


def values(page, selector):
    return [p["value"] for p in probe(page, selector)]


GENERAL = ["name", "interval"]
COLLECT = ["collect_url", "collect_method", "collect_params", "collect_headers", "data_field"]
RETRIES = ["retry_type", "retry_interval_ms", "retry_limit", "retry_multiplier", "retry_max_interval_ms", "retry_codes",
           "honor_retry_after", "retry_after_header", "retry_connection_timeout", "retry_connection_reset"]
RESULTS = ["index", "sourcetype", "host", "source", "capture_response_headers", "event_fields"]
PLAIN = GENERAL + COLLECT + ["discover_type", "pagination_type", "account"] + RETRIES + ["state_tracking"] + RESULTS + \
    ["safe_headers", "request_timeout"]


def in_form_order(names):
    order = ["name"] + NAMES
    return sorted(names, key=order.index)


def test_a_new_collector_shows_the_settings_every_collector_has_and_nothing_of_a_type_not_chosen(node, tmp_path):
    page = form(node, tmp_path, probe=[".rc-field"])
    assert page["errors"] == [], failures(page)
    assert in_form_order(shown(page)) == in_form_order(PLAIN)
    assert [n for n in [p["attrs"]["data-field"] for p in probe(page, ".rc-field")]] == in_form_order(
        ["name"] + NAMES)


def choose(selector, value):
    return {"fill": selector, "value": value, "change": True}


@pytest.mark.parametrize("method,extra", [("other", ["collect_verb", "collect_body"]),
                                          ("post_with_body", ["collect_body"]), ("post", []), ("get", [])])
def test_the_method_decides_whether_the_verb_and_the_body_are_shown(node, tmp_path, method, extra):
    page = form(node, tmp_path, steps=[choose("#rc-f-collect_method", method)], probe=[".rc-field"])
    assert page["errors"] == [], failures(page)
    assert in_form_order(shown(page)) == in_form_order(PLAIN + extra)


PAGING = {
    "none": [],
    "response_body": ["response_attribute", "next_parameter", "page_limit", "last_page_expression", "stop_on_empty_results"],
    "response_header": ["response_attribute", "next_parameter", "page_limit", "stop_on_empty_results"],
    "rfc5988": ["next_relation", "current_relation", "page_limit", "stop_on_empty_results"],
    "offset_limit": ["page_limit", "stop_on_empty_results", "zero_based_index", "record_limit", "total_record_field",
                     "offset_field", "limit_field", "starting_offset"],
    "page_size": ["page_limit", "stop_on_empty_results", "zero_based_index", "record_limit", "total_record_field",
                  "page_field", "size_field", "starting_page", "total_page_field"],
}


@pytest.mark.parametrize("kind", sorted(PAGING))
def test_each_pagination_type_shows_only_its_own_settings(node, tmp_path, kind):
    page = form(node, tmp_path, steps=[choose("#rc-f-pagination_type", kind)], probe=[".rc-field"])
    assert page["errors"] == [], failures(page)
    assert in_form_order(shown(page)) == in_form_order(PLAIN + PAGING[kind])


def test_discover_http_request_shows_its_request_and_its_own_pagination_block(node, tmp_path):
    page = form(node, tmp_path, steps=[choose("#rc-f-discover_type", "http_request")], probe=[".rc-field"])
    assert page["errors"] == [], failures(page)
    extra = ["discover_data_field", "discover_item_field", "discover_url", "discover_method", "discover_params",
             "discover_headers", "discover_response_format", "remove_discover_fields", "discover_pagination_type"]
    assert in_form_order(shown(page)) == in_form_order(PLAIN + extra)
    page = form(node, tmp_path, steps=[choose("#rc-f-discover_type", "http_request"),
                                       choose("#rc-f-discover_pagination_type", "offset_limit")], probe=[".rc-field"])
    assert "discover_record_limit" in shown(page) and "record_limit" not in shown(page)
    page = form(node, tmp_path, steps=[choose("#rc-f-discover_type", "item_list")], probe=[".rc-field"])
    assert in_form_order(shown(page)) == in_form_order(PLAIN + ["discover_items", "remove_discover_fields"])


def test_retries_state_and_the_advanced_section_follow_their_switches(node, tmp_path):
    page = form(node, tmp_path, steps=[choose("#rc-f-retry_type", "disabled")], probe=[".rc-field"])
    assert [n for n in shown(page) if n.startswith(("retry", "honor"))] == ["retry_type"]
    page = form(node, tmp_path, steps=[choose("#rc-f-retry_type", "static")], probe=[".rc-field"])
    assert "retry_multiplier" not in shown(page) and "retry_limit" in shown(page)
    page = form(node, tmp_path, steps=[{"check": "#rc-f-state_tracking"}], probe=[".rc-field"])
    assert "state_update_expression" in shown(page) and "state_merge_expression" in shown(page)


def test_switching_a_type_away_and_back_restores_what_was_typed(node, tmp_path):
    page = form(node, tmp_path, steps=[
        choose("#rc-f-pagination_type", "offset_limit"), {"fill": "#rc-f-record_limit", "value": "77"},
        choose("#rc-f-pagination_type", "none"), choose("#rc-f-pagination_type", "offset_limit")],
        probe=["#rc-f-record_limit", ".rc-field"])
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-record_limit") == ["77"] and "record_limit" in shown(page)


def test_every_setting_has_a_label_its_setting_name_help_and_a_place_for_a_problem(node, tmp_path):
    page = form(node, tmp_path, probe=["label", ".rc-help", ".rc-field-error", ".rc-setting-name", ".rc-input", ".rc-checkbox"])
    assert page["errors"] == [], failures(page)
    labels = {p["attrs"]["for"] for p in probe(page, "label")}
    assert labels == {"rc-f-" + n for n in ["name"] + NAMES} | {"rc-json-text", "rc-test-earliest", "rc-test-latest", "rc-test-hide"}
    # Each control is joined to its help and its problem, so a screen reader reads them with it.
    described = {p["attrs"]["id"]: p["attrs"]["aria-describedby"] for p in probe(page, ".rc-input") + probe(page, ".rc-checkbox")}
    assert described["rc-f-collect_url"] == "rc-f-collect_url-help rc-f-collect_url-error"
    ids = {p["attrs"].get("id") for p in probe(page, ".rc-help")}
    assert {"rc-f-%s-help" % n for n in ["name"] + NAMES} <= ids
    assert len(probe(page, ".rc-field-error")) == len(NAMES) + 1
    assert texts(page, ".rc-setting-name")[:2] == ["interval", "account"]


def test_there_is_no_secret_field_on_the_form(node, tmp_path):
    page = form(node, tmp_path, probe=['input[type="password"]', ".rc-secret-input"])
    assert probe(page, 'input[type="password"]') == [] and probe(page, ".rc-secret-input") == []


def fill(selector, value):
    return {"fill": selector, "value": value}


def saved(name="brand-new", **extra):
    row = collector(name, True, "api.example.com", 300, "", "")
    row.update(extra)
    return {COLLECTORS: {"status": 201, "json": {"collector": row}}}


def sent(page):
    return [json.loads(r["data"]) for r in posts(page)]


def test_a_value_is_checked_as_it_is_typed_with_the_servers_words(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-request_timeout", "0")],
                probe=["#rc-f-request_timeout-error", "#rc-f-request_timeout", "#rc-f-interval-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-request_timeout-error") == [
        "request_timeout: must be a whole number of seconds from 1 to 300"]
    assert probe(page, "#rc-f-request_timeout")[0]["attrs"]["aria-invalid"] == "true"
    # A field the person has not reached says nothing.
    assert texts(page, "#rc-f-interval-error") == [""]
    page = form(node, tmp_path, steps=[fill("#rc-f-request_timeout", "0"), fill("#rc-f-request_timeout", "30")],
                probe=["#rc-f-request_timeout-error", "#rc-f-request_timeout"])
    assert texts(page, "#rc-f-request_timeout-error") == [""]
    assert probe(page, "#rc-f-request_timeout")[0]["attrs"]["aria-invalid"] == "false"


def test_save_with_a_problem_sends_nothing_marks_every_field_and_focuses_the_first(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-request_timeout", "999"), {"click": ".rc-save"}],
                probe=[".rc-form-error", "#rc-f-name-error", "#rc-f-collect_url-error", "#rc-f-request_timeout-error"])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert texts(page, ".rc-form-error") == ["The collector was not saved: 3 fields need attention. Each is marked below."]
    assert texts(page, "#rc-f-name-error") == ["name: is required"]
    assert texts(page, "#rc-f-collect_url-error") == ["collect_url: is required: the https:// URL to call"]
    assert page["active"]["attrs"]["id"] == "rc-f-name"


def test_the_name_rule_and_a_name_that_exists_in_any_case(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "-bad")], probe=["#rc-f-name-error"])
    assert texts(page, "#rc-f-name-error") == [
        "name: must be 1 to 100 letters, digits, _, . or -, starting with a letter or digit"]
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "ALPHA-orders")], probe=["#rc-f-name-error"])
    assert texts(page, "#rc-f-name-error") == ['A collector named "ALPHA-orders" already exists.']


def test_create_sends_the_shown_settings_and_returns_to_the_list_with_the_new_row(node, tmp_path):
    page = form(node, tmp_path, steps=[
        fill("#rc-f-name", "brand-new"), fill("#rc-f-collect_url", URL), choose("#rc-f-pagination_type", "offset_limit"),
        fill("#rc-f-record_limit", "25"), choose("#rc-f-pagination_type", "none"), {"click": ".rc-save"}],
        post_answers=saved(), probe=["tbody tr", ".rc-status", ".rc-form", ".rc-list", ".rc-count"])
    assert page["errors"] == [], failures(page)
    body, = sent(page)
    assert body["action"] == "create" and body["name"] == "brand-new"
    assert body["settings"]["collect_url"] == URL and body["settings"]["pagination_type"] == "none"
    # What belongs to a type that is not chosen is not sent, whatever was typed before.
    assert "record_limit" not in body["settings"] and "offset_field" not in body["settings"]
    assert set(body["settings"]) == set(PLAIN) - {"name"}
    assert [p["attrs"]["data-name"] for p in probe(page, "tbody tr")] == [
        "alpha-orders", "beta-users", "brand-new", "gamma-events"]
    assert probe(page, ".rc-form") == [] and not is_hidden(probe(page, ".rc-list")[0])
    assert texts(page, ".rc-status") == ['Created "brand-new".'] and texts(page, ".rc-count") == ["4 of 4 collectors"]
    assert page["active"]["attrs"].get("data-fid") == "add"


def test_a_template_the_server_refuses_is_shown_above_save_and_beside_the_url_and_nothing_is_lost(node, tmp_path):
    text = "collect_url: position 29: ${nope} is not a name this setting can use"
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL + "/${nope}"),
                                      {"click": ".rc-save"}],
                post_answers={COLLECTORS: error(text, 400)},
                probe=[".rc-form-buttons .rc-save-error", ".rc-form-error", "#rc-f-collect_url-error",
                       "#rc-f-collect_url", ".rc-save", ".rc-form"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-buttons .rc-save-error") == [text] and texts(page, "#rc-f-collect_url-error") == [text]
    # Said once, where Save was pressed, and announced there; the top of a long form is out of sight.
    assert texts(page, ".rc-form-error") == [""]
    assert probe(page, ".rc-form-buttons .rc-save-error")[0]["attrs"]["role"] == "alert"
    assert "rc-save-error" in page["active"]["classes"]
    assert values(page, "#rc-f-collect_url") == [URL + "/${nope}"] and len(probe(page, ".rc-form")) == 1
    assert probe(page, ".rc-save")[0]["disabled"] is False


def test_a_refusal_by_splunkd_is_shown_above_save_with_its_reason_and_the_form_stays(node, tmp_path):
    text = "Splunk refused the collector: In handler 'restcollector': index does not exist"
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL), {"click": ".rc-save"}],
                post_answers={COLLECTORS: error(text, 400)},
                probe=[".rc-form-buttons .rc-save-error", ".rc-form-error", ".rc-field-error"])
    assert texts(page, ".rc-form-buttons .rc-save-error") == [text] and texts(page, ".rc-form-error") == [""]
    assert [t for t in texts(page, ".rc-field-error") if t] == []


def test_saving_says_so_while_it_waits_and_cannot_be_clicked_twice(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL),
                                      {"click": ".rc-save", "drain": False}, {"click": ".rc-save", "drain": False}],
                post_answers=saved("n"), probe=[".rc-status"])
    assert len(posts(page)) == 1


def test_edit_shows_the_name_read_only_and_sends_an_update_with_every_shown_setting(node, tmp_path):
    page = form(node, tmp_path, "#edit=alpha-orders",
                steps=[fill("#rc-f-interval", "900"), {"click": ".rc-save"}],
                post_answers={COLLECTORS: {"json": {"collector": collector("alpha-orders", interval=900)}}},
                probe=[".rc-form-title", "#rc-f-name", "#rc-f-name-help", "#rc-f-interval", ".rc-schedule", ".rc-status"])
    assert page["errors"] == [], failures(page)
    body, = sent(page)
    assert body["action"] == "update" and body["name"] == "alpha-orders"
    assert body["settings"]["interval"] == "900" and body["settings"]["collect_url"] == URL
    assert set(body["settings"]) == set(PLAIN) - {"name"}
    assert texts(page, ".rc-status") == ['Saved "alpha-orders".']
    assert texts(page, ".rc-schedule")[0] == "Every 15 minutes"


def test_edit_opens_with_what_the_collector_holds_and_the_name_cannot_be_changed(node, tmp_path):
    got = answers(settings={"collect_method": "post_with_body", "collect_body": "{}", "pagination_type": "page_size",
                            "size_field": "n", "account": "shop", "interval": "600"})
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got,
                probe=[".rc-form-title", "#rc-f-name", "#rc-f-name-help", "#rc-f-interval", "#rc-f-collect_method",
                       "#rc-f-collect_body", "#rc-f-size_field", "#rc-f-account", ".rc-hint", ".rc-field"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-title") == ['Edit the collector "alpha-orders"']
    assert values(page, "#rc-f-name") == ["alpha-orders"] and probe(page, "#rc-f-name")[0]["attrs"]["readonly"] == "readonly"
    assert texts(page, "#rc-f-name-help") == ["A collector's name cannot be changed. Clone it to make a copy with another name."]
    assert values(page, "#rc-f-interval") == ["600"] and texts(page, ".rc-hint") == ["Every 10 minutes"]
    assert values(page, "#rc-f-collect_method") == ["post_with_body"] and values(page, "#rc-f-collect_body") == ["{}"]
    assert values(page, "#rc-f-size_field") == ["n"] and "size_field" in shown(page)
    assert values(page, "#rc-f-account") == ["shop"]


def test_clone_opens_filled_with_a_blank_name_and_creates_a_new_collector(node, tmp_path):
    got = answers(settings={"interval": "600", "collect_method": "post"})
    page = form(node, tmp_path, "#clone=alpha-orders", answers_=got, steps=[fill("#rc-f-name", "copy-of-it"),
                                                                              {"click": ".rc-save"}],
                post_answers=saved("copy-of-it"),
                probe=["tbody tr"])
    assert page["errors"] == [], failures(page)
    body, = sent(page)
    assert body["action"] == "create" and body["name"] == "copy-of-it"
    assert body["settings"]["interval"] == "600" and body["settings"]["collect_method"] == "post"
    assert len(probe(page, "tbody tr")) == 4


def test_clone_title_and_a_blank_name(node, tmp_path):
    page = form(node, tmp_path, "#clone=alpha-orders", probe=[".rc-form-title", "#rc-f-name"])
    assert texts(page, ".rc-form-title") == ['Clone the collector "alpha-orders"']
    assert values(page, "#rc-f-name") == [""]


def test_a_name_with_odd_characters_round_trips_through_the_address(node, tmp_path):
    name = "a b/c?d#e"
    got = answers(name=name)
    got[COLLECTORS] = {"json": {"can_edit": True, "collectors": [collector(name)]}}
    got[COLLECTORS + "?name=" + "a%20b%2Fc%3Fd%23e"] = got.pop(COLLECTORS + "?name=" + name)
    page = form(node, tmp_path, "#edit=a%20b%2Fc%3Fd%23e", answers_=got, probe=[".rc-form-title", ".rc-field"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-title") == ['Edit the collector "a b/c?d#e"']
    page = form(node, tmp_path, "#edit=%E0%A4%A", answers_=answers(), probe=[".rc-form-title", "tbody tr"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-form-title") == [] and len(probe(page, "tbody tr")) == 3


def test_cancel_with_nothing_typed_returns_to_the_list_without_asking(node, tmp_path):
    page = form(node, tmp_path, steps=[{"click": ".rc-cancel"}], probe=[".rc-form", "tbody tr", ".rc-list"])
    assert page["errors"] == [], failures(page)
    assert page["confirms"] == [] and probe(page, ".rc-form") == []
    assert len(probe(page, "tbody tr")) == 3 and not is_hidden(probe(page, ".rc-list")[0])
    assert page["active"]["attrs"].get("data-fid") == "add"


def test_cancel_with_typing_asks_and_a_no_keeps_the_form_and_what_was_typed(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "half"), {"click": ".rc-cancel"}], confirm_result=False,
                probe=[".rc-form", "#rc-f-name"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]
    assert len(probe(page, ".rc-form")) == 1 and values(page, "#rc-f-name") == ["half"]
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "half"), {"click": ".rc-cancel"}],
                probe=[".rc-form", "tbody tr"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]
    assert probe(page, ".rc-form") == [] and len(probe(page, "tbody tr")) == 3 and posts(page) == []


def test_typing_and_putting_it_back_is_not_a_change(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "x"), fill("#rc-f-name", ""), {"click": ".rc-cancel"}],
                probe=[".rc-form"])
    assert page["confirms"] == [] and probe(page, ".rc-form") == []


def test_leaving_for_another_address_with_typing_asks_first(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "half"), {"hash": "#edit=beta-users"}], confirm_result=False,
                probe=[".rc-form-title", "#rc-f-name"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]
    assert texts(page, ".rc-form-title") == ["Add a collector"] and values(page, "#rc-f-name") == ["half"]
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "half"), {"hash": ""}], probe=[".rc-form", "tbody tr"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]
    assert probe(page, ".rc-form") == [] and len(probe(page, "tbody tr")) == 3


def test_the_links_on_the_list_open_the_form(node, tmp_path):
    page = run_page(node, tmp_path, "inputs", answers(), steps=[{"click": ".rc-add"}], probe=[".rc-form-title"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-title") == ["Add a collector"]
    page = run_page(node, tmp_path, "inputs", answers(), steps=[{"click": '[data-name="alpha-orders"] .rc-edit'}],
                    probe=[".rc-form-title"])
    assert texts(page, ".rc-form-title") == ['Edit the collector "alpha-orders"']
    page = run_page(node, tmp_path, "inputs", answers(), steps=[{"click": '[data-name="alpha-orders"] .rc-clone'}],
                    probe=[".rc-form-title"])
    assert texts(page, ".rc-form-title") == ['Clone the collector "alpha-orders"']
    assert [r["url"] for r in page["requests"] if "name=" in r["url"]] == [COLLECTORS + "?name=alpha-orders"]


def test_a_reader_opening_an_edit_address_sees_the_public_values_and_no_form(node, tmp_path):
    got = answers(can_edit=False)
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got,
                probe=[".rc-form-title", ".rc-note", "dt", "dd", ".rc-save", ".rc-field", "#rc-f-collect_url"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-note")[-1] == READ_ONLY_INPUTS
    assert texts(page, "dt") == ["Name", "Host", "Schedule", "Index", "Source type", "Account"]
    assert texts(page, "dd") == ["alpha-orders", "api.example.com", "Every 5 minutes", "main", "restcollector", "shop"]
    assert probe(page, ".rc-save") == [] and probe(page, ".rc-field") == []
    assert "api.example.com/items" not in page["root_text"]
    assert not [r for r in page["requests"] if "?name=" in r["url"] or "?form" in r["url"]]
    for address in ("#add", "#clone=alpha-orders"):
        page = form(node, tmp_path, address, answers_=got, probe=[".rc-form", "tbody tr"])
        assert probe(page, ".rc-form") == [] and len(probe(page, "tbody tr")) == 3


def test_the_form_that_cannot_be_loaded_says_so_and_the_list_still_works(node, tmp_path):
    got = answers()
    got[SCHEMA_URL] = {"status": 404, "json": {}}
    page = form(node, tmp_path, "#add", answers_=got, probe=[".rc-retry", "tbody tr", ".rc-alert-text", ".rc-form"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-alert-text") == [
        "The collector form could not be loaded: its settings file did not load. Reload the page; if this keeps "
        "happening, reinstall the REST API Collector app."]
    assert len(probe(page, ".rc-retry")) == 1 and probe(page, ".rc-form") == [] and len(probe(page, "tbody tr")) == 3
    got[SCHEMA_URL] = {"json": {"settings": "no"}}
    page = form(node, tmp_path, "#add", answers_=got, probe=[".rc-alert-text", ".rc-form"])
    assert "settings file did not load" in page["root_text"] and probe(page, ".rc-form") == []


def test_a_collector_that_is_gone_is_said_so_and_the_list_returns(node, tmp_path):
    got = answers()
    got[COLLECTORS + "?name=alpha-orders"] = error('No collector named "alpha-orders". It may have been deleted: refresh the list.', 404)
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, probe=[".rc-alert-text", ".rc-form", "tbody tr"])
    assert texts(page, ".rc-alert-text") == ['No collector named "alpha-orders". It may have been deleted: refresh the list.']
    assert probe(page, ".rc-form") == [] and len(probe(page, "tbody tr")) == 3


def test_the_account_is_chosen_by_name_with_its_type_a_link_to_add_one_and_a_reload(node, tmp_path):
    page = form(node, tmp_path, probe=["#rc-f-account option", ".rc-add-account", ".rc-reload-accounts"])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-account option") == ["None: no authentication", "shop (Basic)", "feed (Sign-in)", "open (None)"]
    link = probe(page, ".rc-add-account")[0]["attrs"]
    assert link["href"] == "/en-US/app/restcollector/configuration#accounts"
    assert link["target"] == "_blank" and "noopener" in link["rel"]
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=answers(settings={"account": "gone"}),
                probe=["#rc-f-account option", "#rc-f-account"])
    assert texts(page, "#rc-f-account option")[-1] == "gone (not found)" and values(page, "#rc-f-account") == ["gone"]


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_add_an_account_opens_in_the_users_theme_and_keeps_its_fragment(node, tmp_path, theme):
    # The form draws the link after the page has put the theme on the links it found (#393).
    page = form(node, tmp_path, prefs={"theme": "default_system_theme"}, system_dark=theme == "dark",
                background="rgb(0, 0, 0)" if theme == "dark" else "rgb(255, 255, 255)",
                steps=[{"hover": ".rc-add-account"}], probe=[".rc-add-account"])
    assert page["errors"] == [], failures(page)
    assert probe(page, ".rc-add-account")[0]["attrs"]["href"] == (
        "/en-US/app/restcollector/configuration?theme=%s#accounts" % theme)


def test_reload_refreshes_the_accounts_and_keeps_what_was_typed(node, tmp_path):
    more = accounts_answer()
    more["accounts"] = more["accounts"] + [dict(more["accounts"][0], name="new-one")]
    got = answers()
    got[ACCOUNTS] = [{"json": accounts_answer()}, {"json": more}]
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "typed"), {"click": ".rc-reload-accounts"}], answers_=got,
                probe=["#rc-f-account option", "#rc-f-name", ".rc-status"])
    assert page["errors"] == [], failures(page)
    assert "new-one (Basic)" in texts(page, "#rc-f-account option") and values(page, "#rc-f-name") == ["typed"]
    assert texts(page, ".rc-status") == ["The list of accounts was reloaded."]


def test_the_index_is_suggested_and_an_unknown_one_only_warns(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-index", "nowhere")], probe=["#rc-f-index", "datalist option", ".rc-field-warn"])
    assert page["errors"] == [], failures(page)
    assert [p["attrs"]["value"] for p in probe(page, "datalist option")] == ["main", "events", "_internal"]
    assert probe(page, "#rc-f-index")[0]["attrs"]["list"] == "rc-f-index-list"
    assert texts(page, ".rc-field-warn") == [
        "No index of this name is visible to you; events sent to an index that does not exist are dropped."]
    page = form(node, tmp_path, steps=[fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL), fill("#rc-f-index", "nowhere"),
                                      {"click": ".rc-save"}], post_answers=saved("n"), probe=[".rc-field-warn"])
    assert len(posts(page)) == 1
    page = form(node, tmp_path, steps=[fill("#rc-f-index", "main")], probe=[".rc-field-warn"])
    assert texts(page, ".rc-field-warn") == [""]


def test_the_interval_says_what_it_means_as_it_is_typed(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-interval", "90")], probe=[".rc-hint"])
    assert texts(page, ".rc-hint") == ["Every 90 seconds"]
    page = form(node, tmp_path, probe=[".rc-hint"])
    assert texts(page, ".rc-hint") == ["Every 5 minutes"]


def test_a_markup_value_is_shown_as_text(node, tmp_path):
    got = answers(settings={"collect_url": "<img src=x onerror=boom()>", "host": "<b>x</b>"})
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, probe=["img", "b", "#rc-f-collect_url"])
    assert page["errors"] == [], failures(page)
    assert probe(page, "img") == [] and probe(page, "b") == []
    assert values(page, "#rc-f-collect_url") == ["<img src=x onerror=boom()>"]


def test_a_reload_of_the_address_reopens_the_same_form(node, tmp_path):
    first = form(node, tmp_path, "#edit=alpha-orders", probe=[".rc-form-title", "#rc-f-collect_url"])
    again = form(node, tmp_path, "#edit=alpha-orders", probe=[".rc-form-title", "#rc-f-collect_url"])
    assert texts(first, ".rc-form-title") == texts(again, ".rc-form-title") == ['Edit the collector "alpha-orders"']


def test_the_setting_name_paints_its_own_background_so_it_reads_in_both_themes():
    # Splunk's own stylesheet gives every <code> a light background; with the dark palette's muted
    # text on it the setting names fell to a 2:1 contrast. The rule sets both from the palette.
    import re
    css = open(os.path.join(STATIC_DIR, "restcollector.css"), encoding="utf-8").read()
    rule = re.search(r"#restcollector-inputs \.rc-setting-name \{([^}]*)\}", css).group(1)
    assert re.search(r"(^|\s)color:\s*var\(--rc-", rule), rule
    assert re.search(r"(^|\s)background(-color)?:\s*var\(--rc-", rule), rule


# ---------------------------------------------------------------- sections that open and close

SECTION_PROBES = [".rc-section-toggle", ".rc-section-body"]


def toggle(section):
    return {"click": '[data-fid="section:%s"]' % section}


def expanded(page):
    """{section: is it open}, holding each header's button to the body it says it controls."""
    buttons, bodies = probe(page, ".rc-section-toggle"), probe(page, ".rc-section-body")
    assert [b["attrs"]["aria-controls"] for b in buttons] == [b["attrs"]["id"] for b in bodies]
    found = {}
    for button, body in zip(buttons, bodies):
        is_open = button["attrs"]["aria-expanded"] == "true"
        assert is_open == ("hidden" not in body["attrs"]), button["attrs"]["data-fid"]
        found[button["attrs"]["data-fid"].split(":")[1]] = is_open
    return found


def closed(page):
    return sorted(section for section, is_open in expanded(page).items() if not is_open)


@pytest.mark.parametrize("address", ["#add", "#edit=alpha-orders", "#clone=alpha-orders"])
def test_every_section_header_is_a_button_and_starts_open(node, tmp_path, address):
    page = form(node, tmp_path, address, probe=SECTION_PROBES + [
        "legend .rc-section-toggle", ".rc-section-body .rc-section-help", ".rc-section-help"])
    assert page["errors"] == [], failures(page)
    ids = [s["id"] for s in SCHEMA["sections"]]
    assert list(expanded(page)) == ids and closed(page) == []
    buttons = probe(page, "legend .rc-section-toggle")
    assert [b["text"] for b in buttons] == [s["label"] for s in SCHEMA["sections"]]
    assert {b["attrs"]["type"] for b in buttons} == {"button"}
    # The one-line help stays outside what closes, and is read with the button.
    assert probe(page, ".rc-section-body .rc-section-help") == []
    helps = {p["attrs"].get("id"): p["text"] for p in probe(page, ".rc-section-help")}
    assert [helps[b["attrs"]["aria-describedby"]] for b in buttons] == [s["help"] for s in SCHEMA["sections"]]


def test_a_header_closes_its_section_and_opens_it_again_changing_no_value(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-request_timeout", "77"), toggle("advanced")],
                probe=SECTION_PROBES + ["#rc-f-request_timeout"])
    assert page["errors"] == [], failures(page)
    assert closed(page) == ["advanced"] and values(page, "#rc-f-request_timeout") == ["77"]
    assert page["active"]["attrs"].get("data-fid") != "add"
    page = form(node, tmp_path, steps=[toggle("advanced"), toggle("advanced"), {"click": ".rc-cancel"}],
                probe=[".rc-form"])
    # Opening and closing is not a change: Cancel asks nothing.
    assert page["confirms"] == [] and probe(page, ".rc-form") == []


def test_save_sends_the_same_with_sections_closed_as_with_them_open(node, tmp_path):
    typed = [fill("#rc-f-name", "brand-new"), fill("#rc-f-collect_url", URL), fill("#rc-f-request_timeout", "45")]
    open_page = form(node, tmp_path, steps=typed + [{"click": ".rc-save"}], post_answers=saved())
    shut = [toggle(s["id"]) for s in SCHEMA["sections"]]
    page = form(node, tmp_path, steps=typed + shut + [{"click": ".rc-save"}], post_answers=saved())
    assert page["errors"] == [], failures(page)
    assert sent(page) == sent(open_page) and len(sent(page)) == 1


def test_save_opens_the_closed_section_that_holds_a_problem_and_leaves_the_others_closed(node, tmp_path):
    page = form(node, tmp_path, steps=[
        fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL), fill("#rc-f-request_timeout", "999"),
        toggle("advanced"), toggle("results"), {"click": ".rc-save"}], probe=SECTION_PROBES)
    assert page["errors"] == [], failures(page)
    assert posts(page) == [] and closed(page) == ["results"]
    assert page["active"]["attrs"]["id"] == "rc-f-request_timeout"


def test_save_opens_general_for_a_missing_name(node, tmp_path):
    page = form(node, tmp_path, steps=[fill("#rc-f-collect_url", URL), toggle("general"), {"click": ".rc-save"}],
                probe=SECTION_PROBES)
    assert page["errors"] == [], failures(page)
    assert expanded(page)["general"] is True and page["active"]["attrs"]["id"] == "rc-f-name"


def test_the_first_problem_on_screen_has_focus_the_account_before_the_url(node, tmp_path):
    got = answers(settings={"account": "not a name", "collect_url": "http://api.example.com"})
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got,
                steps=[toggle("authentication"), toggle("collect"), {"click": ".rc-save"}],
                probe=SECTION_PROBES + ["#rc-f-account-error", "#rc-f-collect_url-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-account-error")[0] and texts(page, "#rc-f-collect_url-error")[0]
    assert closed(page) == [] and page["active"]["attrs"]["id"] == "rc-f-account"


def test_test_run_opens_the_closed_section_that_holds_a_problem(node, tmp_path):
    page = form(node, tmp_path, steps=[
        fill("#rc-f-collect_url", URL), fill("#rc-f-request_timeout", "999"), toggle("advanced"), toggle("state"),
        {"click": ".rc-test"}], probe=SECTION_PROBES)
    assert page["errors"] == [], failures(page)
    assert posts(page) == [] and closed(page) == ["state"]
    assert page["active"]["attrs"]["id"] == "rc-f-request_timeout"


@pytest.mark.parametrize("button,endpoint,result", [
    (".rc-save", COLLECTORS, ".rc-save-error"), (".rc-test", PROXY + "testrun", ".rc-test-error")])
def test_a_refusal_of_the_server_that_names_a_setting_opens_its_section(node, tmp_path, button, endpoint, result):
    text = "collect_url: position 29: ${nope} is not a name this setting can use"
    page = form(node, tmp_path, steps=[
        fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL + "/${nope}"), toggle("collect"), toggle("results"),
        {"click": button}], post_answers={endpoint: error(text, 400)},
        probe=SECTION_PROBES + ["#rc-f-collect_url-error", result])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-collect_url-error") == [text]
    assert closed(page) == ["results"]


def test_a_bad_value_brought_back_from_the_json_opens_its_section(node, tmp_path):
    bad = json.dumps({"name": "n", "settings": {"collect_url": URL, "request_timeout": "0"}})
    page = form(node, tmp_path, steps=[
        toggle("advanced"), toggle("results"), {"click": "#rc-view-json"}, fill("#rc-json-text", bad),
        {"click": "#rc-view-form"}], probe=SECTION_PROBES + ["#rc-f-request_timeout-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-request_timeout-error")[0] and closed(page) == ["results"]


def test_typing_elsewhere_never_reopens_a_section_that_was_closed(node, tmp_path):
    page = form(node, tmp_path, steps=[
        fill("#rc-f-request_timeout", "999"), toggle("advanced"), fill("#rc-f-interval", "60"),
        choose("#rc-f-pagination_type", "offset_limit")], probe=SECTION_PROBES + ["#rc-f-request_timeout-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, "#rc-f-request_timeout-error")[0] and closed(page) == ["advanced"]


def test_closed_stays_closed_through_the_json_view_and_is_forgotten_with_the_form(node, tmp_path):
    steps = [toggle("retries"), {"click": "#rc-view-json"}, {"click": "#rc-view-form"}]
    page = form(node, tmp_path, steps=steps, probe=SECTION_PROBES)
    assert page["errors"] == [], failures(page)
    assert closed(page) == ["retries"]
    page = form(node, tmp_path, steps=steps + [{"click": ".rc-cancel"}, {"click": ".rc-add"}], probe=SECTION_PROBES)
    assert page["errors"] == [], failures(page)
    assert len(expanded(page)) == len(SCHEMA["sections"]) and closed(page) == []


# ---------------------------------------------------------------- a list with no default (the verbs)

# The settings that show each verb list, the words of its empty choice, and the steps that show it.
VERBS = {
    "collect_verb": ("Choose a verb", {"collect_method": "other"}),
    "discover_verb": ("Choose a discover verb",
                      {"discover_type": "http_request", "discover_url": URL, "discover_method": "other"}),
}
VERB_WORDS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def show_verb(name):
    """The steps a person takes on a new collector until the verb list is on the screen."""
    steps = [fill("#rc-f-name", "brand-new"), fill("#rc-f-collect_url", URL)]
    for setting, word in VERBS[name][1].items():
        steps.append(choose("#rc-f-" + setting, word) if setting != "discover_url" else fill("#rc-f-" + setting, word))
    return steps


def verb_probes(name):
    return ["#rc-f-" + name, "#rc-f-%s option" % name, "#rc-f-%s-error" % name]


def options(page, name):
    return [(p["attrs"]["value"], p["text"]) for p in probe(page, "#rc-f-%s option" % name)]


@pytest.mark.parametrize("name", sorted(VERBS))
def test_a_verb_list_with_nothing_chosen_shows_an_empty_choice_and_no_verb(node, tmp_path, name):
    page = form(node, tmp_path, steps=show_verb(name), probe=verb_probes(name))
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-" + name) == [""]
    assert options(page, name) == [("", VERBS[name][0])] + [(word, word) for word in VERB_WORDS]


@pytest.mark.parametrize("button", [".rc-save", ".rc-test"])
@pytest.mark.parametrize("name", sorted(VERBS))
def test_save_and_test_ask_for_the_verb_while_the_list_still_shows_that_none_is_chosen(node, tmp_path, name, button):
    page = form(node, tmp_path, steps=show_verb(name) + [{"click": button}], probe=verb_probes(name))
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert texts(page, "#rc-f-%s-error" % name) == [
        "%s: is required when %s is other; use one of %s" % (name, name.replace("verb", "method"), ", ".join(VERB_WORDS))]
    assert page["active"]["attrs"]["id"] == "rc-f-" + name
    assert values(page, "#rc-f-" + name) == [""]


@pytest.mark.parametrize("name", sorted(VERBS))
def test_get_chosen_first_time_clears_the_message_and_is_saved(node, tmp_path, name):
    steps = show_verb(name) + [{"click": ".rc-save"}, choose("#rc-f-" + name, "GET")]
    page = form(node, tmp_path, steps=steps, probe=verb_probes(name))
    assert texts(page, "#rc-f-%s-error" % name) == [""]
    page = form(node, tmp_path, steps=steps + [{"click": ".rc-save"}], post_answers=saved())
    assert page["errors"] == [], failures(page)
    body, = sent(page)
    assert body["settings"][name] == "GET"


REFUSALS = {".rc-save": (".rc-form-error", "The collector was not saved: "), ".rc-test": (".rc-test-error", "The test did not run: ")}


@pytest.mark.parametrize("button", sorted(REFUSALS))
@pytest.mark.parametrize("mend", [("#rc-f-collect_verb", "GET"), ("#rc-f-collect_method", "get")])
def test_the_refusal_that_points_at_marked_fields_goes_with_the_last_mark(node, tmp_path, button, mend):
    where, lead = REFUSALS[button]
    # The name is not asked for by a test, so its own mark does not keep a test's refusal on the page.
    steps = show_verb("collect_verb") + [fill("#rc-f-request_timeout", "999"), {"click": button}]
    page = form(node, tmp_path, steps=steps + [choose(*mend)], probe=[where])
    assert texts(page, where) == [lead + "2 fields need attention. Each is marked below."]
    page = form(node, tmp_path, steps=steps + [choose(*mend), fill("#rc-f-request_timeout", "30")],
                probe=[where, "#rc-f-collect_verb-error", "#rc-f-request_timeout-error"])
    assert page["errors"] == [], failures(page)
    assert texts(page, where) == [""]
    assert texts(page, "#rc-f-collect_verb-error") == [""] and texts(page, "#rc-f-request_timeout-error") == [""]


def test_a_name_with_a_problem_does_not_keep_a_tests_refusal_but_keeps_a_saves(node, tmp_path):
    steps = [fill("#rc-f-name", "-bad"), choose("#rc-f-collect_method", "other"), fill("#rc-f-collect_url", URL)]
    mend = choose("#rc-f-collect_verb", "GET")
    page = form(node, tmp_path, steps=steps + [{"click": ".rc-test"}, mend], probe=[".rc-test-error", "#rc-f-name-error"])
    assert texts(page, ".rc-test-error") == [""] and texts(page, "#rc-f-name-error")[0]
    page = form(node, tmp_path, steps=steps + [{"click": ".rc-save"}, mend], probe=[".rc-form-error"])
    assert texts(page, ".rc-form-error")[0].startswith("The collector was not saved: ")


@pytest.mark.parametrize("name", sorted(VERBS))
def test_a_verb_can_be_put_back_to_none_and_that_is_not_a_change(node, tmp_path, name):
    got = answers(settings=VERBS[name][1])
    steps = [choose("#rc-f-" + name, "GET"), choose("#rc-f-" + name, "")]
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=steps, probe=verb_probes(name))
    assert page["errors"] == [], failures(page)
    # The empty choice stays in the list once a verb was picked, and picking it again says what is missing.
    assert options(page, name)[0] == ("", VERBS[name][0])
    assert texts(page, "#rc-f-%s-error" % name)[0].startswith(name + ": is required when ")
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=steps + [{"click": ".rc-cancel"}],
                probe=[".rc-form"])
    assert page["confirms"] == [] and probe(page, ".rc-form") == []


@pytest.mark.parametrize("stored_verb,shown_verb", [("PUT", "PUT"), ("get", "GET"), ("PURGE", "PURGE"), ("", ""),
                                                    ("  ", "")])
@pytest.mark.parametrize("name", sorted(VERBS))
def test_edit_shows_the_stored_verb_and_a_stored_blank_as_none_chosen(node, tmp_path, name, stored_verb, shown_verb):
    got = answers(settings=dict(VERBS[name][1], **{name: stored_verb}))
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, probe=verb_probes(name))
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-" + name) == [shown_verb]
    assert options(page, name)[0] == ("", VERBS[name][0])


WITH_A_DEFAULT = [item["name"] for item in SCHEMA["settings"] if item["kind"] == "choice" and "default" in item]


def test_a_list_that_has_a_default_offers_no_empty_choice(node, tmp_path):
    page = form(node, tmp_path, probe=["#rc-f-%s option" % name for name in WITH_A_DEFAULT])
    assert page["errors"] == [], failures(page)
    assert len(WITH_A_DEFAULT) == 7
    for name in WITH_A_DEFAULT:
        item = next(i for i in SCHEMA["settings"] if i["name"] == name)
        assert options(page, name) == [(word, word) for word in item["choices"]]
