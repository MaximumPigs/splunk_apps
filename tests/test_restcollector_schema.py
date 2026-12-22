"""The collector settings schema: the one definition the input, the endpoint and the form share.

The browser form checks what is typed with ``checkValue`` in restcollector_collector_form.js, the
server with ``restcollector_schema.check_value``. These tests hold the two together value by value
(a corpus through both), hold the schema to the parsers (what the typed check refuses, the parsers
refuse; what the parsers accept, the typed check accepts), and hold every other copy of a setting
(the input's scheme, inputs.conf, the spec) to the schema.
"""

import json
import os
import re

import pytest

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_schema as schema
import restcollector_validation as validation

from test_restcollector_page_scripts import APP_DIR, REPO_ROOT, STATIC_DIR, node, run_node  # noqa: F401

SCHEMA_PATH = os.path.join(STATIC_DIR, "restcollector_collector_schema.json")
FORM_JS = os.path.join(STATIC_DIR, "restcollector_collector_form.js")
RUNNER = os.path.join(REPO_ROOT, "tests", "js", "restcollector_schema_runner.js")
BEFORE = os.path.join(REPO_ROOT, "tests", "data", "restcollector_scheme_before.json")


def raw_schema():
    with open(SCHEMA_PATH, encoding="utf-8") as handle:
        return json.load(handle)


# ---------------------------------------------------------------- the file

def test_every_setting_has_a_section_label_help_kind_and_rule():
    data = raw_schema()
    sections = {s["id"] for s in data["sections"]}
    assert [s["id"] for s in data["sections"]] == [
        "general", "authentication", "discover", "collect", "pagination", "results", "retries", "state", "advanced"]
    # The settings are written in blocks in that same order: the first problem a save finds, the keys of
    # "Configure as JSON" and the server's first refusal all follow the settings, not the sections.
    blocks = [item["section"] for i, item in enumerate(data["settings"])
              if i == 0 or data["settings"][i - 1]["section"] != item["section"]]
    assert blocks == [s["id"] for s in data["sections"]]
    for item in data["settings"]:
        assert item["section"] in sections, item["name"]
        assert item["kind"] in schema.KINDS, item["name"]
        assert item["label"].strip() and item["help"].strip(), item["name"]
        if item["kind"] in ("choice", "whole", "decimal", "flag", "url", "account", "index", "json"):
            assert item.get("rule"), item["name"]
        if item["kind"] == "choice":
            assert item["choices"], item["name"]
            if "default" in item:
                assert item["default"] in item["choices"], item["name"]


def test_every_condition_names_a_setting_and_a_value_it_can_have():
    data = raw_schema()
    by_name = {i["name"]: i for i in data["settings"]}
    for item in data["settings"]:
        for key in ("when", "required_when"):
            for other, allowed in (item.get(key) or {}).items():
                assert other in by_name, (item["name"], other)
                control = by_name[other]
                options = control["choices"] if control["kind"] == "choice" else ["true", "false"]
                assert control["kind"] in ("choice", "flag"), (item["name"], other)
                for value in allowed:
                    assert value in options, (item["name"], other, value)


def test_every_pattern_compiles_and_uses_only_what_python_and_javascript_read_alike():
    banned = ("\\Z", "\\A", "(?<", "(?P", "(?i", "\\p{", "\\w", "\\d", "\\s", "*+", "++", "?+")
    for item in raw_schema()["settings"] + [raw_schema()["name"]]:
        pattern = item.get("pattern")
        if not pattern:
            continue
        re.compile(pattern)
        assert not any(b in pattern for b in banned), (item.get("name"), pattern)


def test_a_missing_or_damaged_file_is_named_in_the_error(tmp_path):
    missing = str(tmp_path / "gone.json")
    with pytest.raises(schema.SchemaError) as error:
        schema.load(missing)
    assert schema.SCHEMA_FILE in str(error.value) and "reinstall" in str(error.value)
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    with pytest.raises(schema.SchemaError):
        schema.load(str(broken))
    shapeless = tmp_path / "shapeless.json"
    shapeless.write_text('{"settings": [{"name": "a"}], "sections": [], "name": {}}')
    with pytest.raises(schema.SchemaError):
        schema.load(str(shapeless))


# ------------------------------------------------- the other copies of a setting

def test_the_schema_names_are_the_scheme_the_clone_keys_and_the_spec():
    import restcollector as inp
    import restcollector_collectorscore as cs
    names = schema.names()
    scheme = [a.name for a in inp.RestCollector().get_scheme().arguments]
    assert scheme == [n for n in names if n not in schema.COMMON_SETTINGS]
    assert list(cs.CLONE_KEYS) == scheme + list(schema.COMMON_SETTINGS)
    spec = open(os.path.join(APP_DIR, "README", "inputs.conf.spec"), encoding="utf-8").read()
    declared = set(re.findall(r"^([a-z_]+) =", spec, re.M))
    assert set(scheme) == declared - set(schema.COMMON_SETTINGS) - {"interval", "index", "sourcetype", "host", "source"} \
        or set(scheme) <= declared


def test_the_scheme_says_what_it_said_before_the_tables_moved_into_the_schema():
    import restcollector as inp
    before = json.load(open(BEFORE, encoding="utf-8"))
    now = {a.name: [a.name, a.title, a.description, a.required_on_create] for a in inp.RestCollector().get_scheme().arguments}
    assert sorted(now) == sorted(row[0] for row in before)
    for row in before:
        assert now[row[0]] == row, row[0]


def test_inputs_conf_defaults_are_the_schemas():
    text = open(os.path.join(APP_DIR, "default", "inputs.conf"), encoding="utf-8").read()
    stanza = text.split("[restcollector]", 1)[1]
    values = dict(re.findall(r"^([a-z_]+) = (.*)$", stanza, re.M))
    for name, value in values.items():
        if name in ("python.version", "python.required", "account"):
            continue
        assert schema.default(name) == value, name


def test_each_discover_pagination_copy_is_its_originals_twin():
    for name in [n for n in schema.names() if n.startswith("discover_") and n[9:] in schema.names()]:
        original, copy = schema.setting(name[9:]), schema.setting(name)
        for key in ("kind", "min", "max", "digits", "choices", "max_length", "pattern", "default", "rule", "case"):
            assert original.get(key) == copy.get(key), (name, key)


def test_the_parsers_read_their_limits_from_the_schema():
    import restcollector_discovercore as discover
    import restcollector_paginationcore as paging
    import restcollector_retrycore as retry
    assert core.METHODS == schema.choices("collect_method") and core.VERBS == schema.choices("collect_verb")
    assert (core.MIN_TIMEOUT, core.MAX_TIMEOUT) == schema.bounds("request_timeout")
    assert paging.PAGINATION_TYPES == schema.choices("pagination_type")
    assert paging.MAX_RECORD_LIMIT == schema.bounds("record_limit")[1]
    assert retry.RETRY_TYPES == schema.choices("retry_type")
    assert retry.MAX_LIMIT == schema.bounds("retry_limit")[1]
    assert discover.FORMATS == schema.choices("discover_response_format")


# ------------------------------------------------------------ the corpus

def corpus_for(item):
    values = ["", " ", "\t", "x", "0", "1", "2", "-1", "10", "50", "300", "301", "1000", "1001", "100000", "100001",
              "999999999", "1.5", "2.000", "10.0", "10.001", "11", "1e3", "٣", "9" * 20,
              "true", "TRUE", "False", "yes", "No", "t", "OFF", "1", "maybe", "get", "GET", "Post", "other",
              "post_with_body", "\u00a0get\u00a0", "\x1cget", "\x85get", "\ufeffget", "\u2028", "\u2029", "\u3000",
              "\ud800", "a\ud800", "a\x00b", "a\nb", "a\x7fb", "a\x85b", "a b", "a=b", "a&b", "a.b", "a..b", ".a", "a.",
              "😀", "é", "https://x.example/p", "HTTPS://X.EXAMPLE", "http://x.example", "ftp://x", "https:/x",
              " https://x.example ", "https://x.example/${earliest}", "[]", "{}", "[1]", "null", "NaN", "[NaN]",
              '[{"name":"a","value":"b"}]', '[{"name":"a","value":1}]', '[{"name":"","value":"b"}]',
              '[{"name":"a"}]', '[{"name":"a","value":"b","x":1}]', '[{"name":"a\\nb","value":"c"}]',
              '[{"name":" a ","value":" b "}]', '["a",1,{"id":1}]', '[true]', '[""]',
              "429,503", "429, 503", "200", "99", "600", "429,", ",", "429,429", ",".join(["429"] * 51),
              "a,b", "a, ,b", "a,*b", ",".join("n%d" % i for i in range(101)),
              "latestTime=_time", "next", "Retry-After", "restcollector", "main", "Main", "_internal", "-x", "a" * 80,
              "a" * 81, "my_index-2", "prod-api", "A" * 64, "A" * 65]
    if item["kind"] != "json":
        # Python 3.11 and later refuse an integer of more than 4300 digits and 3.9 does not, so the
        # answer for JSON is not one value everywhere; the browser takes it and the server decides.
        values.append("9" * 4301)
    if item.get("name_pattern"):
        # The name rule of a pairs setting (event_fields): the edges of the pattern, the characters
        # the strip removes or the pattern refuses, and the 128-character limit.
        for name in ("_time", "1a", "a-b", "a b", "a\u00a0", "\u00a0a", " a ", "é", "a" * 128, "a" * 129,
                     "a_1", "x_", "_x", "\ud800", "a\ud800", "A\u0661"):
            values.append(json.dumps([{"name": name, "value": "v"}]))
        values.append(json.dumps([{"name": "ok", "value": "v"}, {"name": "_bad", "value": "v"}]))
    limit = item.get("max_length")
    if limit:
        values += ["a" * limit, "a" * (limit + 1), "😀" * limit, "😀" * (limit + 1)]
    for key in ("min", "max"):
        if key in item:
            for delta in (-1, 0, 1):
                values.append(str(int(item[key]) + delta) if item["kind"] == "whole" else str(item[key] + delta))
    for word in item.get("choices", []):
        values += [word, word.upper(), " %s " % word, word + "x"]
    return values


def run_runner(node_path, tmp_path, cases):
    cases_path = tmp_path / "cases.json"
    out_path = tmp_path / "out.json"
    cases_path.write_text(json.dumps(cases))
    done = run_node(node_path, [RUNNER, SCHEMA_PATH, str(cases_path), FORM_JS, str(out_path)])
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(out_path.read_text())


CONTEXTS = [
    {}, {"collect_method": "other"}, {"collect_method": "OTHER", "collect_verb": "PUT"},
    {"discover_type": "http_request"}, {"discover_type": "http_request", "discover_method": "other"},
    {"discover_type": "item_list"}, {"discover_type": "json_response"},
    {"pagination_type": "response_body"}, {"pagination_type": "response_header"},
    {"discover_type": "http_request", "discover_pagination_type": "response_body"},
    {"discover_type": "http_request", "discover_pagination_type": "page_size"},
]


def test_the_browser_and_the_server_agree_on_every_value_of_every_setting(node, tmp_path):
    """One definition, proved: the same corpus through ``checkValue`` (the shipped form script, in
    Node) and ``check_value`` (Python) gives the same message, or none, for every value."""
    cases, expected = [], []
    for item in schema.load()["settings"]:
        for text in corpus_for(item):
            for context in CONTEXTS:
                cases.append({"name": item["name"], "text": text, "values": context})
                expected.append(schema.check_value(item["name"], text, context))
    got = run_runner(node, tmp_path, cases)
    wrong = [(cases[i]["name"], cases[i]["text"][:40], cases[i]["values"], expected[i], got[i]["problem"])
             for i in range(len(cases)) if got[i]["problem"] != expected[i]]
    assert not wrong, "%d of %d differ, first: %r" % (len(wrong), len(cases), wrong[:5])


def test_the_browser_and_the_server_agree_on_which_settings_apply(node, tmp_path):
    values_list = []
    for context in CONTEXTS:
        values_list.append(context)
        for state in ("true", "FALSE", "", "maybe"):
            values_list.append(dict(context, state_tracking=state, retry_type="Static"))
        values_list.append(dict(context, retry_type="disabled", collect_method=" GET "))
        values_list.append(dict(context, retry_type="backoff", pagination_type="OFFSET_LIMIT"))
    cases = [{"shown": True, "values": v} for v in values_list]
    got = run_runner(node, tmp_path, cases)
    for values, answer in zip(values_list, got):
        assert answer["shown"] == schema.shown(values), values


# ------------------------------------------- the schema held against the parsers

BASE = {"collect_url": "https://api.example.com/items"}


def context_for(item):
    """Values that make ``item`` apply."""
    values = dict(BASE)
    for other, allowed in (item.get("when") or {}).items():
        values[other] = allowed[0]
    return values


def parsers_refuse(values):
    try:
        validation.check_collector(values, lambda name: None, typed=False)
    except core.SettingError:
        return True
    return False


def test_what_the_typed_check_refuses_the_parsers_refuse_and_what_they_accept_it_accepts():
    """The browser never turns away a value the input would take (it would make a working collector
    uneditable), and never lets through one of the settings the parsers name without the server
    saying so. The common settings (index, source type, host, source) have no parser: the schema
    is their only rule."""
    checked = 0
    for item in schema.load()["settings"]:
        name = item["name"]
        if name in schema.COMMON_SETTINGS or item["kind"] == "account":
            continue
        for text in corpus_for(item):
            values = context_for(item)
            if schema.required(item, values) and name not in values:
                # A required setting is also given a value elsewhere; this one is the value under test.
                pass
            values[name] = text
            typed = schema.check_value(name, text, values)
            full = parsers_refuse(values)
            if typed:
                assert full, "typed check refuses %s=%r (%s) but the parsers accept it" % (name, text[:40], typed)
            checked += 1
    assert checked > 3000


def test_the_check_of_a_whole_collector_refuses_a_bad_common_setting():
    base = dict(BASE)
    for name, text in (("index", "Bad Index"), ("sourcetype", "a\x00b"), ("host", "h" * 256), ("source", "a\nb"),
                       ("index", "x" * 81)):
        with pytest.raises(core.SettingError) as error:
            validation.check_collector(dict(base, **{name: text}), lambda n: None)
        assert error.value.setting == name
    validation.check_collector(dict(base, index="main", sourcetype="my:type", host="h1", source="s"), lambda n: None)


def test_a_setting_of_a_type_that_is_not_chosen_is_not_checked():
    values = dict(BASE, pagination_type="none", page_limit="not a number", record_limit="-3",
                  collect_method="get", collect_verb="NOPE", retry_type="disabled", retry_multiplier="x")
    assert schema.first_problem(values) is None
    values["pagination_type"] = "offset_limit"
    assert schema.first_problem(values)[0] == "page_limit"


def test_the_first_problem_is_the_first_in_the_forms_order():
    values = dict(BASE, request_timeout="0", interval="x")
    assert schema.first_problem(values)[0] == "interval"


def test_a_setting_splunkd_sends_without_a_value_is_blank_not_refused():
    # Validation by splunkd hands a setting with no value over as None; the form's blank is "".
    values = {name: None for name in schema.names()}
    values["collect_url"] = "https://a.example.invalid/x"
    assert schema.first_problem(values) is None
    validation.check_collector(values, lambda name: None)
    assert schema.first_problem(dict(values, collect_url=None))[0] == "collect_url"


def test_a_new_collectors_name_rule():
    for good in ("a", "A", "0", "a" * 100, "a.b-c_d", "9x"):
        assert schema.check_name(good) == "", good
    for bad in ("", "-a", ".a", "_a", "a" * 101, "a b", "a/b", "é", "a\n", "a:b"):
        assert schema.check_name(bad), bad
    assert schema.check_name(None) and schema.check_name(5)


def test_check_value_names_a_non_text_value():
    assert schema.check_value("collect_url", None) == "must be text"
    assert schema.check_value("collect_url", 5) == "must be text"
    assert schema.check_value("collect_params", ["a"]) == "must be text"


def test_a_lone_surrogate_in_every_text_setting_never_crashes():
    for item in schema.load()["settings"]:
        for text in ("\ud800", "\udfff" * 3, "a\ud800b"):
            assert isinstance(schema.check_value(item["name"], text, {}), str)
