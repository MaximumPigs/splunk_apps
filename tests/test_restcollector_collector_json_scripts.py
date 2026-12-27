"""The 'Configure as JSON' view of the collector form (restcollector_collector_form.js), run in a JavaScript
engine: the pure reading and writing of the document (toDocument, readDocument, utf8Bytes) on hostile and
ordinary input, held against the server's own rules, and the view itself driven step by step on the Inputs
page: switching, editing, saving, cancelling and the keyboard.
"""

import configparser
import json
import os
import sys

import pytest

from test_restcollector_collector_form_scripts import (  # noqa: F401
    COLLECTORS, NAMES, SCHEMA, SCHEMA_URL, URL, answers, choose, fill, form, in_form_order, is_hidden, one, saved,
    sent, shown, stored, values)
from test_restcollector_page_scripts import (  # noqa: F401
    REPO_ROOT, STATIC_DIR, error, failures, node, posts, probe, run_node, texts)

BIN = os.path.join(REPO_ROOT, "apps", "restcollector", "bin")
sys.path.insert(0, BIN)
sys.path.insert(0, os.path.join(os.path.dirname(BIN), "lib"))

import restcollector_collectorscore as cs  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_discovercore as discovercore  # noqa: E402
import restcollector_paginationcore as paginationcore  # noqa: E402
import restcollector_resultscore as resultscore  # noqa: E402
import restcollector_retrycore as retrycore  # noqa: E402
import restcollector_statecore as statecore  # noqa: E402

RUNNER = os.path.join(REPO_ROOT, "tests", "js", "restcollector_schema_runner.js")
SCHEMA_PATH = os.path.join(STATIC_DIR, "restcollector_collector_schema.json")
FORM_JS = os.path.join(STATIC_DIR, "restcollector_collector_form.js")
MAX = 4 * 1024 * 1024
EXISTING = ["alpha-orders", "beta-users", "gamma-events"]
ADD = {"mode": "add", "fixedName": "", "existing": EXISTING}
EDIT = {"mode": "edit", "fixedName": "alpha-orders", "existing": EXISTING}
SHAPE = 'The JSON must be an object with "name" and "settings".'
TOGGLE = "#rc-view-json"


def run(node_path, tmp_path, cases):
    cases_path = tmp_path / "cases.json"
    out_path = tmp_path / "out.json"
    cases_path.write_text(json.dumps(cases))
    done = run_node(node_path, [RUNNER, SCHEMA_PATH, str(cases_path), FORM_JS, str(out_path)], timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(out_path.read_text())


def read(node_path, tmp_path, text, options=ADD):
    return run(node_path, tmp_path, [{"read": text, "options": options}])[0]


def doc(name="x", settings=None, **top):
    out = {"name": name, "settings": dict({"collect_url": URL}, **(settings or {}))}
    out.update(top)
    return json.dumps(out)


def lines(result):
    return [p["text"] for p in result["problems"]]


# ---------------------------------------------------------------- writing the document

def test_the_document_has_the_name_and_every_setting_that_applies_in_the_forms_order(node, tmp_path):
    got = run(node, tmp_path, [{"doc": True, "name": "alpha", "values": stored()}])[0]["doc"]
    assert list(got) == ["name", "settings"] and got["name"] == "alpha"
    assert list(got["settings"]) == [n for n in NAMES if n in cs.schema.shown(stored())]
    assert got["settings"]["collect_url"] == URL and got["settings"]["interval"] == "300"
    # A type that is not chosen has no settings in it.
    assert "record_limit" not in got["settings"] and "discover_url" not in got["settings"]


def test_lists_are_native_json_and_anything_else_stays_the_text_it_is(node, tmp_path):
    pairs = json.dumps([{"name": "Accept", "value": "application/json"}])
    cases = [{"doc": True, "name": "a", "values": stored(collect_headers=pairs)},
             {"doc": True, "name": "a", "values": stored(collect_headers="not json")},
             {"doc": True, "name": "a", "values": stored(collect_headers='"abc"')},
             {"doc": True, "name": "a", "values": stored(collect_headers="7")},
             {"doc": True, "name": "a", "values": stored(discover_type="item_list", discover_items='[{"id": 1}]')},
             {"doc": True, "name": "a", "values": stored(collect_headers="[" * 70 + "]" * 70)},
             {"doc": True, "name": "a", "values": stored(collect_headers="[" * 64 + "]" * 64)}]
    got = run(node, tmp_path, cases)
    assert got[0]["doc"]["settings"]["collect_headers"] == [{"name": "Accept", "value": "application/json"}]
    assert got[1]["doc"]["settings"]["collect_headers"] == "not json"
    assert got[2]["doc"]["settings"]["collect_headers"] == '"abc"'
    assert got[3]["doc"]["settings"]["collect_headers"] == "7"
    assert got[4]["doc"]["settings"]["discover_items"] == [{"id": 1}]
    # Nested deeper than 64 levels it stays the text it is (a line per level would be written otherwise).
    assert got[5]["doc"]["settings"]["collect_headers"] == "[" * 70 + "]" * 70
    assert got[6]["doc"]["settings"]["collect_headers"] != "[" * 64 + "]" * 64


def test_a_discover_result_is_native_json_when_it_is_an_array_or_object_and_its_text_otherwise(node, tmp_path):
    # discover_result holds any JSON value, not only a list: an object or array is shown as one, a scalar as its text.
    result = stored(discover_type="json_response")
    cases = [{"doc": True, "name": "a", "values": dict(result, discover_result='{"items": [1, 2]}')},
             {"doc": True, "name": "a", "values": dict(result, discover_result='"x"')},
             {"doc": True, "name": "a", "values": dict(result, discover_result="42")},
             {"read": doc("n", {"discover_type": "json_response", "discover_result": {"items": [1, 2]}}), "options": ADD},
             {"read": doc("n", {"discover_type": "json_response", "discover_result": "42"}), "options": ADD},
             {"read": doc("n", {"discover_type": "json_response", "discover_result": 42}), "options": ADD}]
    got = run(node, tmp_path, cases)
    assert got[0]["doc"]["settings"]["discover_result"] == {"items": [1, 2]}
    assert got[1]["doc"]["settings"]["discover_result"] == '"x"' and got[2]["doc"]["settings"]["discover_result"] == "42"
    assert got[3]["problems"] == [] and json.loads(got[3]["values"]["discover_result"]) == {"items": [1, 2]}
    assert got[4]["problems"] == [] and got[4]["values"]["discover_result"] == "42"
    assert lines(got[5]) == ["settings.discover_result: must be text or a JSON array or object."]


def test_an_account_and_a_secret_template_are_shown_as_typed_and_nothing_is_added(node, tmp_path):
    values_ = stored(account="shop", collect_headers=json.dumps([{"name": "X-Key", "value": "${secret:apikey}"}]))
    got = run(node, tmp_path, [{"doc": True, "name": "a", "values": values_}])[0]["doc"]
    assert got["settings"]["account"] == "shop"
    assert got["settings"]["collect_headers"][0]["value"] == "${secret:apikey}"
    assert "password" not in json.dumps(got) and "secret" not in {k for k in got["settings"]}


# ---------------------------------------------------------------- reading it

def test_a_valid_document_gives_every_setting_as_text_and_a_blank_for_what_it_leaves_out(node, tmp_path):
    got = read(node, tmp_path, doc("new-one", {"interval": "600", "collect_method": "post"}))
    assert got["problems"] == [] and got["name"] == "new-one"
    assert set(got["values"]) == set(NAMES)
    assert got["values"]["interval"] == "600" and got["values"]["collect_method"] == "post"
    assert got["values"]["host"] == "" and got["values"]["collect_url"] == URL


@pytest.mark.parametrize("text", ["", "{", '{"name": }', '{"name": "a",}', "nope", "{'a': 1}", '{"name": "a"} x'])
def test_text_that_is_not_json_is_refused_with_the_parsers_words_and_nothing_else(node, tmp_path, text):
    got = read(node, tmp_path, text)
    assert len(got["problems"]) == 1 and got["problems"][0]["text"].startswith("The JSON could not be read: ")
    assert got["problems"][0]["value"] is False


@pytest.mark.parametrize("text", ["[]", '"x"', "5", "null", "true", "[1, 2]"])
def test_a_top_level_that_is_not_an_object_is_refused(node, tmp_path, text):
    assert lines(read(node, tmp_path, text)) == [SHAPE]


def test_the_top_level_holds_only_a_name_and_settings(node, tmp_path):
    assert lines(read(node, tmp_path, doc(extra="x"))) == ['extra: is not accepted: the JSON holds only "name" and "settings".']
    assert lines(read(node, tmp_path, '{"name": "a"}')) == ["settings: must be an object of setting names and values."]
    for bad in ("[]", '"x"', "null", "5"):
        assert lines(read(node, tmp_path, '{"name": "a", "settings": %s}' % bad)) == [
            "settings: must be an object of setting names and values."]


def test_an_unknown_setting_is_refused_naming_it_and_never_dropped(node, tmp_path):
    got = read(node, tmp_path, doc(settings={"colect_url": "x"}))
    assert lines(got) == ["settings.colect_url: is not a setting of a collector."]
    got = read(node, tmp_path, doc(settings={"__proto__": "x", "constructor": "y", "toString": "z"}))
    assert lines(got) == ["settings.__proto__: is not a setting of a collector.",
                          "settings.constructor: is not a setting of a collector.",
                          "settings.toString: is not a setting of a collector."]


def test_a_key_in_a_message_is_cut_and_has_no_control_characters(node, tmp_path):
    keys = ["k" * 300, "a\nb", "a\u2028b", "a\x00b", "a\ud800b", "<img src=x>"]
    text = json.dumps({"name": "a", "settings": {k: "1" for k in keys}}, ensure_ascii=True)
    got = lines(read(node, tmp_path, text))
    assert got[0] == "settings." + "k" * 64 + "...: is not a setting of a collector."
    assert got[1] == "settings.a?b: is not a setting of a collector."
    assert got[2] == "settings.a?b: is not a setting of a collector."
    assert got[3] == "settings.a?b: is not a setting of a collector."
    assert got[4] == "settings.a?b: is not a setting of a collector."
    assert got[5] == "settings.<img src=x>: is not a setting of a collector."
    assert not any(ch in "".join(got) for ch in "\n\x00\u2028\ud800")


@pytest.mark.parametrize("value", [300, 1.5, True, None, [], {}, [1]])
def test_a_setting_that_is_not_text_is_refused_with_what_to_do(node, tmp_path, value):
    got = read(node, tmp_path, doc(settings={"interval": value}))
    assert lines(got) == ['settings.interval: must be text: put the value in quotes, for example "300".']


@pytest.mark.parametrize("name", ["collect_params", "collect_headers"])
@pytest.mark.parametrize("value", [5, True, None])
def test_a_list_setting_given_as_a_number_a_flag_or_null_is_refused(node, tmp_path, name, value):
    got = read(node, tmp_path, doc(settings={name: value}))
    assert lines(got) == ["settings.%s: must be text or a JSON array or object." % name]


def test_a_list_setting_given_as_a_native_array_is_text_and_is_checked_like_the_form_checks_it(node, tmp_path):
    pairs = [{"name": "Accept", "value": "x"}]
    got = read(node, tmp_path, doc(settings={"collect_headers": pairs}))
    assert got["problems"] == [] and json.loads(got["values"]["collect_headers"]) == pairs
    got = read(node, tmp_path, doc(settings={"collect_headers": [{"name": "A", "value": 5}]}))
    assert lines(got) == ['settings.collect_headers: entry 1: "name" and "value" must both be text (put numbers in quotes)']
    assert got["problems"][0]["value"] is True and got["problems"][0]["key"] == "collect_headers"
    got = read(node, tmp_path, doc(settings={"collect_headers": {"a": 1}}))
    assert lines(got) == ['settings.collect_headers: must be a JSON array of {"name": "...", "value": "..."} objects']


def test_a_text_form_of_a_list_is_still_accepted(node, tmp_path):
    text = json.dumps([{"name": "Accept", "value": "x"}])
    got = read(node, tmp_path, doc(settings={"collect_headers": text}))
    assert got["problems"] == [] and got["values"]["collect_headers"] == text


def test_a_value_the_server_cannot_store_is_refused_with_the_servers_words(node, tmp_path):
    words = "holds a character that cannot be stored (a NUL or an unpaired surrogate); remove it."
    for bad in ("a\u0000b", "a\ud800b", "\udc00"):
        got = read(node, tmp_path, '{"name": "a", "settings": {"collect_url": "%s", "host": %s}}' % (URL, json.dumps(bad)))
        assert lines(got) == ["settings.host: " + words], bad
    got = read(node, tmp_path, '{"name": "a\\u0000", "settings": {"collect_url": "%s"}}' % URL)
    assert "name: " + words in lines(got)
    # A pair of surrogates is one character and is stored.
    got = read(node, tmp_path, doc(settings={"host": "a\U0001F600b"}))
    assert got["problems"] == []


@pytest.mark.parametrize("depth", [65, 1000, 500000])
def test_a_nested_value_too_deep_is_a_problem_and_never_a_crash(node, tmp_path, depth):
    deep = "[" * depth + "]" * depth
    text = '{"name": "a", "settings": {"collect_url": "%s", "collect_headers": %s}}' % (URL, deep)
    got = read(node, tmp_path, text)
    assert lines(got) == ["settings.collect_headers: is nested too deeply (at most 64 levels)."]
    # Within the limit it is read, and the form's own rule judges it.
    text = '{"name": "a", "settings": {"collect_url": "%s", "collect_headers": %s}}' % (URL, "[" * 60 + "]" * 60)
    assert lines(read(node, tmp_path, text))[0].startswith("settings.collect_headers: entry 1: must be a JSON array")


def test_what_the_chosen_types_do_not_use_is_refused_naming_the_type_setting_it_needs(node, tmp_path):
    got = read(node, tmp_path, doc(settings={"record_limit": "25"}))
    assert lines(got) == ["settings.record_limit: is not used with these settings; it applies when pagination_type is "
                          "offset_limit or page_size. Remove it, or change pagination_type."]
    assert got["values"]["record_limit"] == ""
    got = read(node, tmp_path, doc(settings={"pagination_type": "offset_limit", "record_limit": "25"}))
    assert got["problems"] == [] and got["values"]["record_limit"] == "25"
    got = read(node, tmp_path, doc(settings={"collect_verb": "PUT"}))
    assert lines(got) == ["settings.collect_verb: is not used with these settings; it applies when collect_method is "
                          "other. Remove it, or change collect_method."]
    # A blank one carries nothing and is accepted.
    assert read(node, tmp_path, doc(settings={"record_limit": "", "collect_verb": " "}))["problems"] == []


def test_a_value_is_checked_with_the_forms_rules_and_its_path_is_named(node, tmp_path):
    for value, expected in [("0", "settings.interval: " + cs.schema.check_value("interval", "0", {})),
                            ("9999999999999", "settings.interval: " + cs.schema.check_value("interval", "9999999999999", {}))]:
        got = read(node, tmp_path, doc(settings={"interval": value}))
        assert lines(got) == [expected]
        assert got["problems"][0]["value"] is True and got["problems"][0]["key"] == "interval"
    got = read(node, tmp_path, '{"name": "a", "settings": {}}')
    assert lines(got) == ["settings.collect_url: " + cs.schema.check_value("collect_url", "", {})]


def test_the_name_of_a_new_collector_is_needed_valid_and_not_in_use(node, tmp_path):
    assert lines(read(node, tmp_path, '{"settings": {"collect_url": "%s"}}' % URL)) == ["name: is required"]
    assert lines(read(node, tmp_path, doc(""))) == ["name: is required"]
    assert lines(read(node, tmp_path, doc("-bad")))[0].startswith("name: must be 1 to 100 letters")
    assert lines(read(node, tmp_path, doc("ALPHA-orders"))) == ['A collector named "ALPHA-orders" already exists.']
    for odd in ("a\u00a0b", "a\u2028b", "a b", "a" * 101):
        assert lines(read(node, tmp_path, doc(odd)))[0].startswith("name: must be 1 to 100 letters"), odd
    assert lines(read(node, tmp_path, doc(5))) == ["name: must be text"]
    assert read(node, tmp_path, doc("n" * 100))["problems"] == []


def test_the_name_of_an_edit_is_fixed_and_may_be_left_out(node, tmp_path):
    ok = read(node, tmp_path, doc("alpha-orders"), EDIT)
    assert ok["problems"] == [] and ok["name"] == "alpha-orders"
    left_out = read(node, tmp_path, '{"settings": {"collect_url": "%s"}}' % URL, EDIT)
    assert left_out["problems"] == [] and left_out["name"] == "alpha-orders"
    other = read(node, tmp_path, doc("beta-users"), EDIT)
    assert lines(other) == ["name: A collector's name cannot be changed. Clone it to make a copy with another name."]


def test_a_repeated_key_counts_as_its_last_value(node, tmp_path):
    text = '{"name": "a", "settings": {"collect_url": "https://x.example.com/a", "collect_url": "%s"}}' % URL
    got = read(node, tmp_path, text)
    assert got["problems"] == [] and got["values"]["collect_url"] == URL


def test_a_list_that_is_unchanged_keeps_its_stored_text_byte_for_byte(node, tmp_path):
    spaced = '[ {"name":"Accept",  "value":"x"} ]'
    loaded = stored(collect_headers=spaced)
    built = run(node, tmp_path, [{"doc": True, "name": "alpha-orders", "values": loaded}])[0]["doc"]
    text = json.dumps(built, indent=2)
    got = read(node, tmp_path, text, dict(EDIT, loaded=loaded))
    assert got["problems"] == [] and got["values"]["collect_headers"] == spaced
    # A changed one is written compactly; with nothing loaded the same list is the compact text.
    built["settings"]["collect_headers"].append({"name": "B", "value": "y"})
    got = read(node, tmp_path, json.dumps(built), dict(EDIT, loaded=loaded))
    assert got["values"]["collect_headers"] == '[{"name":"Accept","value":"x"},{"name":"B","value":"y"}]'


def test_the_size_is_counted_in_utf8_bytes_and_checked_before_anything_is_parsed(node, tmp_path):
    got = run(node, tmp_path, [{"bytes": "a"}, {"bytes": "\u00e9"}, {"bytes": "\u20ac"}, {"bytes": "\U0001F600"},
                               {"bytes": "\ud800"}, {"bytes": "\ud800x"}, {"bytes": ""}])
    assert [g["bytes"] for g in got] == [1, 2, 3, 4, 3, 4, 0]
    at_limit = " " * (MAX - 2) + "{}"
    over = " " * (MAX - 1) + "{}"
    wide = " " * (MAX - 3) + "\u00e9"           # MAX - 1 bytes
    wide_over = " " * (MAX - 2) + "\u00e9"      # MAX bytes: still allowed
    wide_over2 = " " * (MAX - 1) + "\u00e9"     # MAX + 1 bytes
    got = run(node, tmp_path, [{"read": t, "options": ADD} for t in (at_limit, over, wide, wide_over, wide_over2)])
    assert lines(got[0]) == [SHAPE] or "name" in " ".join(lines(got[0]))
    assert lines(got[1]) == ["The JSON is 4,194,305 bytes; at most 4,194,304 are accepted. Shorten its values."]
    assert not lines(got[2])[0].startswith("The JSON is ")
    assert not lines(got[3])[0].startswith("The JSON is ")
    assert lines(got[4]) == ["The JSON is 4,194,305 bytes; at most 4,194,304 are accepted. Shorten its values."]
    # A multi-byte text that is under the limit in characters and over it in bytes.
    got = run(node, tmp_path, [{"read": "\u20ac" * (MAX // 3 + 1), "options": ADD}])[0]
    assert lines(got)[0].startswith("The JSON is 4,194,306 bytes")


# ---------------------------------------------------------------- held against the server

CORPUS = [
    doc("n"),
    doc("n", {"interval": "60", "collect_method": "post_with_body", "collect_body": "{}"}),
    doc("n", {"pagination_type": "offset_limit", "record_limit": "10", "offset_field": "o", "limit_field": "l"}),
    doc("n", {"collect_headers": [{"name": "A", "value": "b"}], "collect_params": [{"name": "q", "value": "1"}]}),
    doc("n", {"discover_type": "item_list", "discover_items": [{"id": 1}]}),
    doc("n", {"state_tracking": "true"}),
    doc("n", {"account": "shop", "host": "h", "source": "s", "index": "main"}),
    doc("n", {"retry_type": "static", "retry_limit": "2", "retry_codes": "429,503"}),
]


def test_a_document_the_browser_accepts_is_a_save_the_server_accepts_with_the_same_keys(node, tmp_path):
    got = run(node, tmp_path, [{"read": t, "options": ADD} for t in CORPUS])
    for text, result in zip(CORPUS, got):
        assert result["problems"] == [], (text, lines(result))
        sent_ = {name: result["values"][name] for name in cs.schema.shown(result["values"])}
        kept = cs.check_settings(sent_, True)
        assert set(kept) <= set(sent_)
        # Create keeps the non-blank ones; what the document gave is what the server would keep.
        assert kept == {k: v for k, v in sent_.items() if v.strip() != ""}


@pytest.mark.parametrize("value", [300, True, None, [], {}])
def test_what_the_browser_refuses_as_not_text_the_server_refuses_too(node, value):
    with pytest.raises(cs.RequestError) as caught:
        cs.check_settings({"interval": value}, True)
    assert str(caught.value) == "interval: must be text" or "must be text" in str(caught.value)


def test_what_the_browser_refuses_as_unknown_or_unstorable_the_server_refuses_too():
    for settings in ({"colect_url": "x"}, {"host": "a\u0000b"}, {"host": "a\ud800b"}):
        with pytest.raises(cs.RequestError):
            cs.check_settings(settings, True)


# ---------------------------------------------------------------- the view

def json_text(page):
    return json.loads(values(page, "#rc-json-text")[0])


def type_json(text):
    return {"fill": "#rc-json-text", "value": text}


def open_json(*steps):
    return [{"click": TOGGLE}] + list(steps)


def test_there_are_two_tabs_and_the_form_is_the_one_shown_first(node, tmp_path):
    page = form(node, tmp_path, probe=[".rc-tab", ".rc-tablist", ".rc-view-panel", "#rc-json-text", ".rc-section"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-tab") == ["Form", "Configure as JSON"]
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["true", "false"]
    assert [p["attrs"]["aria-controls"] for p in probe(page, ".rc-tab")] == ["rc-viewpanel-form", "rc-viewpanel-json"]
    assert [p["attrs"]["tabindex"] for p in probe(page, ".rc-tab")] == ["0", "-1"]
    assert probe(page, ".rc-tablist")[0]["attrs"]["role"] == "tablist"
    panels = probe(page, ".rc-view-panel")
    assert [p["attrs"]["role"] for p in panels] == ["tabpanel", "tabpanel"]
    assert "hidden" not in panels[0]["attrs"] and "hidden" in panels[1]["attrs"]


def test_the_json_view_holds_the_name_and_the_shown_settings_pretty_printed(node, tmp_path):
    page = form(node, tmp_path, steps=open_json(), probe=["#rc-json-text", ".rc-view-panel", ".rc-tab", "label"])
    assert page["errors"] == [], failures(page)
    text = values(page, "#rc-json-text")[0]
    got = json.loads(text)
    assert text == json.dumps(got, indent=2, ensure_ascii=False)
    assert got["name"] == "" and list(got["settings"]) == [n for n in NAMES if n in cs.schema.shown({})]
    assert got["settings"]["interval"] == "" and got["settings"]["collect_url"] == ""
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]
    panels = probe(page, ".rc-view-panel")
    assert "hidden" in panels[0]["attrs"] and "hidden" not in panels[1]["attrs"]
    area = probe(page, "#rc-json-text")[0]["attrs"]
    assert area["aria-describedby"] == "rc-json-help rc-json-error" and area["spellcheck"] == "false"
    assert "Collector as JSON" in texts(page, "label")
    assert "no secret appears here" in page["root_text"]


# What the JSON view says a blank means, in the form's order. The verbs are chosen from a list too, but have no
# default (a blank one is refused when the method is other), so they are not here.
BLANK_MEANS = ["discover_type: none", "discover_method: get", "discover_response_format: json",
               "discover_pagination_type: none", "collect_method: get", "pagination_type: none",
               "retry_type: backoff"]
DEFAULTS = "#rc-json-defaults li"


def test_the_json_view_lists_what_a_blank_means_for_each_setting_chosen_from_a_list(node, tmp_path):
    page = form(node, tmp_path, steps=open_json(),
                probe=[DEFAULTS, "#rc-json-defaults ul", "#rc-json-defaults-title", "#rc-json-text"])
    assert page["errors"] == [], failures(page)
    assert texts(page, DEFAULTS) == BLANK_MEANS
    assert texts(page, "#rc-json-defaults-title") == ["What a blank means for these settings:"]
    assert probe(page, "#rc-json-defaults ul")[0]["attrs"]["aria-labelledby"] == "rc-json-defaults-title"
    assert "a blank one uses its default where it has one" in page["root_text"]
    # Beside the text area, not part of its description: it is not read out on every focus.
    assert probe(page, "#rc-json-text")[0]["attrs"]["aria-describedby"] == "rc-json-help rc-json-error"
    # The JSON itself still shows the blank.
    assert json_text(page)["settings"]["collect_method"] == ""


def test_the_list_of_defaults_is_the_whole_one_whatever_types_are_chosen(node, tmp_path):
    # The JSON can be edited to another type while the list is on the screen.
    got = answers(settings={"discover_type": "http_request", "discover_url": URL, "collect_method": "post",
                            "pagination_type": "offset_limit", "retry_type": "disabled"})
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=open_json(), probe=[DEFAULTS])
    assert page["errors"] == [], failures(page)
    assert texts(page, DEFAULTS) == BLANK_MEANS


def test_the_list_of_defaults_comes_from_the_settings_file_the_form_loaded(node, tmp_path):
    changed = json.loads(json.dumps(SCHEMA))
    by_name = {item["name"]: item for item in changed["settings"]}
    by_name["retry_type"]["default"] = "static"
    del by_name["collect_method"]["default"]
    by_name["collect_verb"]["default"] = "PUT"
    page = form(node, tmp_path, answers_=answers(**{SCHEMA_URL: {"json": changed}}), steps=open_json(),
                probe=[DEFAULTS])
    assert page["errors"] == [], failures(page)
    assert texts(page, DEFAULTS) == [
        "discover_type: none", "discover_method: get", "discover_response_format: json",
        "discover_pagination_type: none", "collect_verb: PUT", "pagination_type: none", "retry_type: static"]


WITH_DEFAULT = [item for item in SCHEMA["settings"] if "default" in item]


@pytest.mark.parametrize("item", WITH_DEFAULT, ids=[item["name"] for item in WITH_DEFAULT])
def test_the_input_reads_a_blank_setting_as_the_default_the_page_names(item):
    """The JSON view says a blank one uses its default: held for every setting that has one (the
    source type, which only splunkd reads, by the test below)."""
    base = {"collect_url": URL, "discover_url": URL, "discover_items": '["a"]', "discover_result": "[1]",
            "response_attribute": "next", "discover_response_attribute": "next"}
    base.update({other: allowed[0] for other, allowed in item.get("when", {}).items()})

    def read_by_the_input(text):
        raw = dict(base, **{item["name"]: text})
        settings = core.parse_settings(raw)
        return (settings, paginationcore.parse_pagination(raw), retrycore.parse_retry(raw),
                statecore.parse_state(raw),
                resultscore.parse_results(raw), discovercore.parse_discover(raw, settings))

    blank, spelled = read_by_the_input(""), read_by_the_input(item["default"])
    assert repr(blank) == repr(spelled)


@pytest.mark.parametrize("name", ["interval", "sourcetype"])
def test_a_blank_that_splunkd_itself_reads_becomes_the_default_the_page_names(name):
    """splunkd reads these two, and no parser of the input sees the source type: a new collector leaves
    a blank one out and inherits the app's own stanza, an edit saves the default in its place."""
    default = {item["name"]: item["default"] for item in WITH_DEFAULT}[name]
    settings = {"collect_url": URL, name: ""}
    assert name not in cs.check_settings(settings, True)
    shipped = configparser.ConfigParser(interpolation=None)
    shipped.read(os.path.join(os.path.dirname(BIN), "default", "inputs.conf"), encoding="utf-8")
    assert shipped["restcollector"][name] == default
    assert cs.check_settings(settings, False)[name] == default


def test_edit_shows_what_is_stored_and_never_a_secret_value(node, tmp_path):
    got = answers(settings={"account": "shop", "collect_method": "post_with_body", "collect_body": "{}",
                            "collect_headers": json.dumps([{"name": "X-Key", "value": "${secret:apikey}"}])})
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=open_json(), probe=["#rc-json-text"])
    assert page["errors"] == [], failures(page)
    settings = json_text(page)["settings"]
    assert json_text(page)["name"] == "alpha-orders" and settings["account"] == "shop"
    assert settings["collect_headers"] == [{"name": "X-Key", "value": "${secret:apikey}"}]
    assert settings["collect_body"] == "{}" and settings["collect_url"] == URL


def test_an_edit_in_the_json_shows_in_the_form_and_the_form_is_written_back_to_the_json(node, tmp_path):
    edited = json.dumps({"name": "n", "settings": {
        "collect_url": URL, "interval": "900", "collect_method": "post", "pagination_type": "offset_limit",
        "record_limit": "25", "state_tracking": "true", "account": "shop", "index": "events"}})
    page = form(node, tmp_path, steps=open_json(type_json(edited), {"click": "#rc-view-form"}),
                probe=["#rc-f-name", "#rc-f-interval", "#rc-f-collect_method", "#rc-f-record_limit", "#rc-f-state_tracking",
                       "#rc-f-account", "#rc-f-index", ".rc-hint", ".rc-field", ".rc-tab", ".rc-view-panel"])
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-name") == ["n"] and values(page, "#rc-f-interval") == ["900"]
    assert values(page, "#rc-f-collect_method") == ["post"] and values(page, "#rc-f-record_limit") == ["25"]
    assert probe(page, "#rc-f-state_tracking")[0]["checked"] is True
    assert values(page, "#rc-f-account") == ["shop"] and values(page, "#rc-f-index") == ["events"]
    assert texts(page, ".rc-hint") == ["Every 15 minutes"]
    assert "record_limit" in shown(page) and "state_update_expression" in shown(page)
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["true", "false"]
    # And back: the JSON is rebuilt from the form.
    page = form(node, tmp_path, steps=open_json(type_json(edited), {"click": "#rc-view-form"}, fill("#rc-f-interval", "60"),
                                                {"click": TOGGLE}), probe=["#rc-json-text"])
    again = json_text(page)
    assert again["name"] == "n" and again["settings"]["interval"] == "60" and again["settings"]["record_limit"] == "25"


def test_a_choice_and_a_flag_the_json_sets_are_shown_by_their_controls(node, tmp_path):
    edited = doc("n", {"retry_type": "static", "honor_retry_after": "false", "collect_method": "other", "collect_verb": "PURGE"})
    page = form(node, tmp_path, steps=open_json(type_json(edited), {"click": "#rc-view-form"}),
                probe=["#rc-f-retry_type", "#rc-f-honor_retry_after", "#rc-f-collect_verb", "#rc-f-collect_method"])
    assert values(page, "#rc-f-retry_type") == ["static"] and values(page, "#rc-f-collect_verb") == ["PURGE"]
    assert probe(page, "#rc-f-honor_retry_after")[0]["checked"] is False
    # A word the schema does not list is kept as an option rather than lost.
    page = form(node, tmp_path, steps=open_json(type_json(doc("n", {"retry_type": "weird"})), {"click": "#rc-view-form"}),
                probe=["#rc-f-retry_type", "#rc-f-retry_type option"])
    assert values(page, "#rc-f-retry_type") == ["weird"] and "weird" in texts(page, "#rc-f-retry_type option")


def test_switching_and_switching_back_without_an_edit_changes_nothing_and_loses_nothing(node, tmp_path):
    page = form(node, tmp_path, steps=[
        choose("#rc-f-pagination_type", "offset_limit"), fill("#rc-f-record_limit", "77"),
        choose("#rc-f-pagination_type", "none"), {"click": TOGGLE}, {"click": "#rc-view-form"},
        choose("#rc-f-pagination_type", "offset_limit")], probe=["#rc-f-record_limit"])
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-record_limit") == ["77"]
    page = form(node, tmp_path, steps=[{"click": TOGGLE}, {"click": "#rc-view-form"}, {"click": ".rc-cancel"}],
                probe=[".rc-form"])
    assert page["confirms"] == [] and probe(page, ".rc-form") == []


def test_json_that_does_not_parse_refuses_the_switch_keeps_the_text_and_says_why(node, tmp_path):
    page = form(node, tmp_path, steps=open_json(type_json('{"name": '), {"click": "#rc-view-form"}),
                probe=["#rc-json-error", "#rc-json-text", ".rc-tab", ".rc-view-panel"])
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-json-text") == ['{"name": ']
    message = texts(page, "#rc-json-error")[0]
    assert message.startswith("The form was not shown: the JSON needs attention. Fix the JSON to go back to the form.")
    assert "The JSON could not be read: " in message
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]
    assert probe(page, "#rc-json-text")[0]["attrs"]["aria-invalid"] == "true"
    assert probe(page, "#rc-json-error")[0]["attrs"]["role"] == "alert"
    assert page["active"]["attrs"]["id"] == "rc-json-error"
    assert "hidden" in probe(page, ".rc-view-panel")[0]["attrs"]


def test_save_in_the_json_with_a_problem_sends_nothing_and_lists_each_problem(node, tmp_path):
    bad = doc("n", {"interval": 5, "colour": "red", "record_limit": "1", "request_timeout": "0"})
    page = form(node, tmp_path, steps=open_json(type_json(bad), {"click": ".rc-save"}),
                probe=["#rc-json-error", "#rc-json-error li", "#rc-json-text", ".rc-save"])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert texts(page, "#rc-json-error li") == [
        'settings.interval: must be text: put the value in quotes, for example "300".',
        "settings.colour: is not a setting of a collector.",
        "settings.record_limit: is not used with these settings; it applies when pagination_type is offset_limit or page_size. "
        "Remove it, or change pagination_type.",
        "settings.request_timeout: must be a whole number of seconds from 1 to 300"]
    assert texts(page, "#rc-json-error")[0].startswith(
        "The collector was not saved: the JSON needs attention. Each problem is listed below.")
    assert page["active"]["attrs"]["id"] == "rc-json-error" and probe(page, ".rc-save")[0]["disabled"] is False
    assert values(page, "#rc-json-text") == [bad]


def test_at_most_twenty_problems_are_listed_and_the_rest_counted(node, tmp_path):
    many = json.dumps({"name": "n", "settings": dict({"bad%d" % i: "x" for i in range(25)}, collect_url=URL)})
    page = form(node, tmp_path, steps=open_json(type_json(many), {"click": ".rc-save"}), probe=["#rc-json-error li"])
    items = texts(page, "#rc-json-error li")
    assert len(items) == 21 and items[-1] == "and 5 more" and "bad19" in items[19] and "bad20" not in " ".join(items)


def test_a_document_too_big_is_refused_in_one_sentence_before_it_is_parsed(node, tmp_path):
    big = " " * (MAX + 1)
    page = form(node, tmp_path, steps=open_json(type_json(big), {"click": ".rc-save"}), probe=["#rc-json-error li", "#rc-json-error"])
    assert page["errors"] == [], failures(page)
    assert posts(page) == []
    assert "The JSON is 4,194,305 bytes; at most 4,194,304 are accepted. Shorten its values." in texts(page, "#rc-json-error")[0]
    assert "could not be read" not in texts(page, "#rc-json-error")[0]


def test_save_in_the_json_sends_what_the_form_would_send_for_the_same_values(node, tmp_path):
    text = doc("brand-new", {"interval": "600", "pagination_type": "offset_limit", "record_limit": "25",
                             "collect_headers": [{"name": "A", "value": "b"}]})
    page = form(node, tmp_path, steps=open_json(type_json(text), {"click": ".rc-save"}), post_answers=saved(),
                probe=[".rc-status", ".rc-form"])
    assert page["errors"] == [], failures(page)
    from_json, = sent(page)
    page = form(node, tmp_path, steps=[
        fill("#rc-f-name", "brand-new"), fill("#rc-f-collect_url", URL), fill("#rc-f-interval", "600"),
        choose("#rc-f-pagination_type", "offset_limit"), fill("#rc-f-record_limit", "25"),
        fill("#rc-f-collect_headers", '[{"name":"A","value":"b"}]'), {"click": ".rc-save"}], post_answers=saved())
    from_form, = sent(page)
    assert from_json == from_form
    assert from_json["action"] == "create" and set(from_json["settings"]) == set(cs.schema.shown(from_json["settings"]))


def test_save_in_the_json_of_an_edit_keeps_an_untouched_list_byte_for_byte(node, tmp_path):
    spaced = '[ {"name":"Accept",  "value":"x"} ]'
    got = answers(settings={"collect_headers": spaced})
    text_page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=open_json(), probe=["#rc-json-text"])
    built = json_text(text_page)
    built["settings"]["interval"] = "900"
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=got, steps=open_json(
        type_json(json.dumps(built)), {"click": ".rc-save"}),
        post_answers={COLLECTORS: {"json": {"collector": {"name": "alpha-orders"}}}}, probe=[".rc-status"])
    body, = sent(page)
    assert body["action"] == "update" and body["name"] == "alpha-orders"
    assert body["settings"]["interval"] == "900" and body["settings"]["collect_headers"] == spaced


def test_a_refusal_by_the_server_is_shown_above_save_and_the_json_is_kept(node, tmp_path):
    text = "collect_url: position 29: ${nope} is not a name this setting can use"
    typed = doc("n", {"collect_url": URL + "/${nope}"})
    page = form(node, tmp_path, steps=open_json(type_json(typed), {"click": ".rc-save"}),
                post_answers={COLLECTORS: error(text, 400)},
                probe=[".rc-form-buttons .rc-save-error", "#rc-json-text", ".rc-tab", ".rc-save"])
    assert page["errors"] == [], failures(page)
    assert texts(page, ".rc-form-buttons .rc-save-error") == [text]
    assert values(page, "#rc-json-text") == [typed]
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]
    assert probe(page, ".rc-save")[0]["disabled"] is False


def test_json_put_back_after_a_refused_save_is_what_the_next_save_and_the_form_hold(node, tmp_path):
    # The refused save had already put the edit into the form; the text first shown is then a change like any other.
    first = values(form(node, tmp_path, "#edit=alpha-orders", steps=open_json(), probe=["#rc-json-text"]), "#rc-json-text")[0]
    edited = json.loads(first)
    was = edited["settings"]["interval"]
    edited["settings"]["interval"] = "900"
    steps = open_json(type_json(json.dumps(edited)), {"click": ".rc-save"}, type_json(first))
    busy = {COLLECTORS: error("The server is busy.", 503)}
    page = form(node, tmp_path, "#edit=alpha-orders", steps=steps + [{"click": ".rc-save"}], post_answers=busy)
    assert page["errors"] == [], failures(page)
    assert was != "900" and [body["settings"]["interval"] for body in sent(page)] == ["900", was]
    page = form(node, tmp_path, "#edit=alpha-orders", steps=steps + [{"click": "#rc-view-form"}], post_answers=busy,
                probe=["#rc-f-interval"])
    assert values(page, "#rc-f-interval") == [was]


@pytest.mark.parametrize("meanwhile", [[], [{"click": ".rc-save"}]], ids=["looked", "refused-save"])
def test_json_that_was_not_edited_keeps_what_was_typed_for_a_type_not_chosen_now(node, tmp_path, meanwhile):
    # The JSON does not list it, so reading the unedited text back into the form would blank it.
    steps = [fill("#rc-f-name", "n"), fill("#rc-f-collect_url", URL), choose("#rc-f-pagination_type", "page_size"),
             fill("#rc-f-size_field", "per_page"), choose("#rc-f-pagination_type", "none")]
    page = form(node, tmp_path, steps=steps + open_json(*meanwhile, {"click": "#rc-view-form"}),
                post_answers={COLLECTORS: error("The server is busy.", 503)}, probe=["#rc-f-size_field"])
    assert page["errors"] == [], failures(page)
    assert len(sent(page)) == len(meanwhile) and values(page, "#rc-f-size_field") == ["per_page"]


def test_cancel_still_asks_after_a_refused_save_of_json_whose_text_alone_was_edited(node, tmp_path):
    first = values(form(node, tmp_path, "#edit=alpha-orders", steps=open_json(), probe=["#rc-json-text"]), "#rc-json-text")[0]
    page = form(node, tmp_path, "#edit=alpha-orders", confirm_result=False, probe=[".rc-form"],
                steps=open_json(type_json(json.dumps(json.loads(first))), {"click": ".rc-save"}, {"click": ".rc-cancel"}),
                post_answers={COLLECTORS: error("The server is busy.", 503)})
    assert len(page["confirms"]) == 1 and len(probe(page, ".rc-form")) == 1


def test_a_value_problem_in_a_json_that_reads_is_marked_at_its_field_in_the_form(node, tmp_path):
    page = form(node, tmp_path, steps=open_json(type_json(doc("n", {"interval": "0"})), {"click": "#rc-view-form"}),
                probe=["#rc-f-interval-error", "#rc-f-interval", "#rc-json-error", ".rc-form-error"])
    assert texts(page, "#rc-f-interval-error") == ["interval: " + cs.schema.check_value("interval", "0", {})]
    assert probe(page, "#rc-f-interval")[0]["attrs"]["aria-invalid"] == "true"
    # Said above the form as well, where the person who chose the tab is looking (the field can be far below).
    assert texts(page, ".rc-form-error") == [
        "The JSON is in the form but not saved: one field needs attention. Each is marked below."]
    assert probe(page, ".rc-form-error")[0]["attrs"]["role"] == "alert"
    page = form(node, tmp_path, steps=open_json(type_json(doc("n", {"interval": "0", "request_timeout": "0"})),
                                                {"click": "#rc-view-form"}), probe=[".rc-form-error"])
    assert texts(page, ".rc-form-error") == [
        "The JSON is in the form but not saved: 2 fields need attention. Each is marked below."]
    # Mended in the form, with nothing left marked, it goes.
    page = form(node, tmp_path, steps=open_json(type_json(doc("n", {"interval": "0"})), {"click": "#rc-view-form"},
                                                fill("#rc-f-interval", "60")), probe=[".rc-form-error"])
    assert texts(page, ".rc-form-error") == [""]
    # A JSON that is fine says nothing, and a fixed one clears what was said.
    page = form(node, tmp_path, steps=open_json(type_json(doc("n", {"interval": "0"})), {"click": "#rc-view-form"},
                                                {"click": TOGGLE}, type_json(doc("n", {"interval": "60"})),
                                                {"click": "#rc-view-form"}), probe=[".rc-form-error", "#rc-f-interval-error"])
    assert texts(page, ".rc-form-error") == [""] and texts(page, "#rc-f-interval-error") == [""]


def test_cancel_asks_when_the_json_was_edited_even_if_it_was_never_read(node, tmp_path):
    page = form(node, tmp_path, steps=open_json(type_json('{"name": "half"}'), {"click": ".rc-cancel"}),
                confirm_result=False, probe=[".rc-form", "#rc-json-text"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]
    assert len(probe(page, ".rc-form")) == 1 and values(page, "#rc-json-text") == ['{"name": "half"}']
    page = form(node, tmp_path, steps=open_json({"click": ".rc-cancel"}), probe=[".rc-form"])
    assert page["confirms"] == [] and probe(page, ".rc-form") == []
    page = form(node, tmp_path, steps=open_json(type_json("{"), {"hash": "#edit=beta-users"}), confirm_result=False,
                probe=[".rc-form-title"])
    assert page["confirms"] == ["Discard what you typed? The collector has not been saved."]


def test_the_tabs_move_with_the_arrow_keys_home_and_end(node, tmp_path):
    page = form(node, tmp_path, steps=[{"focus": "#rc-view-form"}, {"key": "ArrowRight"}],
                probe=[".rc-tab", "#rc-json-text"])
    assert page["errors"] == [], failures(page)
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]
    assert page["active"]["attrs"]["id"] == "rc-view-json" and values(page, "#rc-json-text")[0] != ""
    page = form(node, tmp_path, steps=[{"focus": "#rc-view-form"}, {"key": "End"}, {"key": "Home"}], probe=[".rc-tab"])
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["true", "false"]
    assert page["active"]["attrs"]["id"] == "rc-view-form"
    page = form(node, tmp_path, steps=[{"focus": "#rc-view-form"}, {"key": "End"}, {"key": "ArrowLeft"}], probe=[".rc-tab"])
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["true", "false"]
    page = form(node, tmp_path, steps=open_json(type_json("{"), {"focus": "#rc-view-json"}, {"key": "ArrowLeft"}),
                probe=[".rc-tab"])
    assert [p["attrs"]["aria-selected"] for p in probe(page, ".rc-tab")] == ["false", "true"]


def test_a_markup_key_or_value_in_the_json_is_shown_as_text(node, tmp_path):
    text = doc("n", {"<img src=x onerror=boom()>": "<b>x</b>"})
    page = form(node, tmp_path, steps=open_json(type_json(text), {"click": ".rc-save"}),
                probe=["img", "b", "#rc-json-error li"])
    assert page["errors"] == [], failures(page)
    assert probe(page, "img") == [] and probe(page, "b") == []
    assert texts(page, "#rc-json-error li") == ["settings.<img src=x onerror=boom()>: is not a setting of a collector."]


def test_a_reader_has_no_json_view(node, tmp_path):
    page = form(node, tmp_path, "#edit=alpha-orders", answers_=answers(can_edit=False), probe=[".rc-tab", "#rc-json-text"])
    assert probe(page, ".rc-tab") == [] and probe(page, "#rc-json-text") == []
    assert "api.example.com/items" not in page["root_text"]


def test_json_that_leaves_out_the_verb_comes_back_to_the_form_with_none_chosen_and_says_so(node, tmp_path):
    text = doc("n", {"collect_method": "other"})
    page = form(node, tmp_path, steps=open_json(type_json(text), {"click": "#rc-view-form"}),
                probe=["#rc-f-collect_verb", "#rc-f-collect_verb option", "#rc-f-collect_verb-error"])
    assert page["errors"] == [], failures(page)
    assert values(page, "#rc-f-collect_verb") == [""]
    assert texts(page, "#rc-f-collect_verb option")[0] == "Choose a verb"
    assert texts(page, "#rc-f-collect_verb-error")[0].startswith("collect_verb: is required when collect_method is other")
