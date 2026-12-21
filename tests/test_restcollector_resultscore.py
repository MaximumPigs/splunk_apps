"""Unit tests of capture_response_headers and event_fields (restcollector_resultscore).

New code: each test failed before the change because the module and the settings did not exist
(``ModuleNotFoundError`` for the module, ``unknown setting`` / no key in the event for the rest).
"""
import json

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_resultscore as res
import restcollector_testruncore as tc
from test_restcollector_input import NOW, Reply, Transport, env, log_text, run  # noqa: F401
from test_restcollector_testrun import go

MASK = auth_core.MASK
ONE = b'[{"id":1,"region":"eu"},{"id":2}]'
SECRET_HEADERS = {"Set-Cookie": "sid=S1", "Authorization": "Bearer S2", "X-Auth-Token": "S3",
                  "WWW-Authenticate": "Bearer realm=S4", "X-Api-Key": "S5-registered-secret",
                  "X-Trace": "t-S5-registered-secret-t", "Content-Type": "application/json"}


def fields(*pairs):
    return json.dumps([{"name": n, "value": v} for n, v in pairs])


def events(writer):
    return [json.loads(e.data) for e in writer.events]


# ------------------------------------------------------------ the settings

def test_blank_and_none_are_off_and_empty():
    for raw in ({}, {"event_fields": "", "capture_response_headers": ""},
                {"event_fields": None, "capture_response_headers": None, "safe_headers": None}):
        parsed = res.parse_results(raw)
        assert parsed.capture_headers is False and parsed.fields == []


def test_valid_settings_parse():
    parsed = res.parse_results({
        "capture_response_headers": "TRUE", "safe_headers": "X-Trace",
        "event_fields": fields(("region", "${record.a.b}"), ("code", "${response.status}"),
                               ("h", "${response.headers.x-request-id}"),
                               ("end", "${latest|iso8601}"),
                               ("c", "${if record.x == 1 then 'a' else 'b'}"))})
    assert parsed.capture_headers is True and parsed.allowed == {"x-trace"}
    assert [n for n, _ in parsed.fields] == ["region", "code", "h", "end", "c"]


@pytest.mark.parametrize("name", ["_time", "1a", "a b", "a-b", "", " ", "é", "a" * 129, "\ud800", "response_headers"])
def test_a_bad_name_is_refused_naming_the_setting_and_never_the_template(name):
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"event_fields": fields((name, "${secret:LEAKMARK}"))})
    assert caught.value.setting == "event_fields" and "entry 1" in str(caught.value)
    assert "LEAKMARK" not in str(caught.value)


@pytest.mark.parametrize("name", ["a", "a" * 128, "x_", "A1_b"])
def test_a_good_name_is_accepted(name):
    assert res.parse_results({"event_fields": fields((name, "v"))}).fields[0][0] == name


def test_the_name_rule_message_is_the_same_everywhere():
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"event_fields": fields(("_time", "x"))})
    assert str(caught.value).endswith("event_fields: entry 1: the name must be 1 to 128 letters, digits or _, "
                                      "starting with a letter") or "entry 1: the name must be 1 to 128" in str(caught.value)


def test_a_duplicate_name_is_refused():
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"event_fields": fields(("a", "1"), ("b", "2"), ("a", "3"))})
    assert "entry 3 (a)" in str(caught.value) and "twice" in str(caught.value)


@pytest.mark.parametrize("value", ["${secret:x}", "${token}", "${username}", "${password}", "${state.x}",
                                   "${item.x}", "${id}", "${nope}", "${record.a|nope}", "${'abc'|iso8601}",
                                   "${record.a|epoch}x${secret:LEAKMARK}"])
def test_a_template_that_cannot_be_used_is_refused_with_a_position_and_no_text(value):
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"event_fields": fields(("a", "ok"), ("region", value))})
    message = str(caught.value)
    assert caught.value.setting == "event_fields" and "entry 2 (region)" in message and "position" in message
    assert "LEAKMARK" not in message


def test_item_fields_need_a_discover_type():
    raw = {"event_fields": fields(("g", "${item.grp}"))}
    with pytest.raises(core.SettingError) as caught:
        res.parse_results(raw)
    assert "discover_type" in str(caught.value)
    assert res.parse_results(raw, item_fields=True).fields


@pytest.mark.parametrize("raw", [
    json.dumps([{"name": "a", "value": "v"}] * 1 + [{"name": "n%d" % i, "value": "v"} for i in range(50)]),
    fields(("a", "x" * 8193)), fields(("a", "x\ny")), fields(("a", "x\x00y")), fields(("a", "\ud800")),
    "{}", "not json", "[1]", '[{"name":"a"}]', '[{"name":"a","value":1}]', '[{"name":"a","value":null}]'])
def test_other_refusals(raw):
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"event_fields": raw})
    assert caught.value.setting == "event_fields"


def test_a_flag_that_is_not_a_flag_and_a_non_text_setting_are_refused():
    with pytest.raises(core.SettingError) as caught:
        res.parse_results({"capture_response_headers": "maybe"})
    assert caught.value.setting == "capture_response_headers"
    with pytest.raises(core.SettingError):
        res.parse_results({"event_fields": 5})


def test_the_header_rule_is_one_function_shared_with_the_test_run():
    assert tc.mask_headers is res.mask_headers and tc.redact_text is res.redact_text
    assert tc.ALLOWED_HEADERS is res.ALLOWED_HEADERS


# ------------------------------------------------------------ response_context

def test_headers_are_lower_case_shown_only_when_allowed_joined_when_repeated_and_capped():
    redactor = auth_core.Redactor(min_length=1)
    ctx = res.response_context(200, [("Content-Type", "a/b"), ("Set-Cookie", "x"), ("Set-Cookie", "y"),
                                     ("X-Seen", "1"), ("X-Seen", "2"), ("Accept", "p"), ("Accept", "q")],
                               frozenset(["x-seen"]), redactor)
    assert ctx == {"status": 200, "headers": {"content-type": "a/b", "set-cookie": MASK, "x-seen": "1, 2",
                                              "accept": "p, q"}}
    many = [("h%d" % i, "v") for i in range(80)]
    assert len(res.response_context(200, many, frozenset(), redactor)["headers"]) == res.MAX_HEADERS_SHOWN
    long = res.response_context(200, [("Accept", "a" * 5000), ("Accept", "b" * 5000)], frozenset(), redactor)
    assert len(long["headers"]["accept"]) == res.MAX_TEXT


@pytest.mark.parametrize("pairs", [[("\ud800", "\ud800")], [("é", "é")], [("Accept", "x" * 10_000_000)], (), None,
                                   [("Accept", None)], [("Accept", 5)]])
def test_odd_headers_never_raise_and_stay_encodable(pairs):
    ctx = res.response_context(None, pairs, frozenset(), auth_core.Redactor(min_length=1))
    json.dumps(ctx).encode("utf-8")
    assert len(json.dumps(ctx)) < 20_000


# ------------------------------------------------------------ a real run

def test_with_both_settings_off_events_are_what_they_were(env):
    _, writer = run(env, Transport(Reply(ONE)))
    assert [e.data for e in writer.events] == ['{"id":1,"region":"eu"}', '{"id":2}']


def test_capture_adds_the_headers_and_event_fields_add_text_values(env):
    transport = Transport(Reply(ONE, headers={"X-Request-Id": "r1", "Link": "<x>"}))
    ok, writer = run(env, transport, {
        "capture_response_headers": "true", "safe_headers": "x-request-id",
        "event_fields": fields(("code", "${response.status}"), ("rid", "${response.headers.x-request-id}"),
                               ("id2", "id-${record.id}"), ("end", "${latest|iso8601}"),
                               ("region", "fixed"))})
    assert ok
    first, second = events(writer)
    assert first["response_headers"]["content-type"] == "application/json"
    assert first["response_headers"]["x-request-id"] == "r1" and first["response_headers"]["link"] == MASK
    assert (first["code"], first["rid"], first["id2"]) == ("200", "r1", "id-1")
    assert first["end"] == "2023-11-14T22:13:20Z"
    # The configured field wins over the record's own key.
    assert first["region"] == "fixed" and second["region"] == "fixed" and second["id2"] == "id-2"


def test_a_secret_header_never_reaches_an_event_in_any_form(env):
    transport = Transport(Reply(ONE, headers=SECRET_HEADERS))
    secrets = {"password": "S5-registered-secret"}
    ok, writer = run(env, transport, {"authentication": "basic", "username": "alice",
                                      "capture_response_headers": "true", "safe_headers": "x-trace",
                                      "event_fields": fields(("h", "${response.headers.set-cookie}"))},
                     secrets=secrets)
    assert ok
    text = "\n".join(e.data for e in writer.events)
    for value in ("S1", "S2", "S3", "S4", "S5-registered-secret"):
        assert value not in text
    import urllib.parse
    assert urllib.parse.quote("S5-registered-secret") not in text
    shown = events(writer)[0]
    assert shown["response_headers"]["set-cookie"] == MASK and shown["h"] == MASK
    assert shown["response_headers"]["x-trace"] != "t-S5-registered-secret-t"
    assert shown["response_headers"]["content-type"] == "application/json"


def test_only_json_objects_get_the_fields_and_one_warning_says_so(env):
    transport = Transport(Reply(b'[{"id":1},2,"x",[3]]'))
    ok, writer = run(env, transport, {"capture_response_headers": "true",
                                      "event_fields": fields(("a", "1"))})
    assert ok
    data = [e.data for e in writer.events]
    assert json.loads(data[0])["a"] == "1" and data[1:] == ["2", '"x"', "[3]"]
    lines = [line for line in log_text(env).splitlines() if "are not JSON objects" in line]
    assert len(lines) == 1 and "3 record(s) are not JSON objects, so event_fields and response_headers " \
        "were not added to them" in lines[0] and "WARNING" in lines[0]


def test_a_non_json_body_is_indexed_as_it_was(env):
    _, writer = run(env, Transport(Reply(b"plain text", content_type="text/plain")),
                    {"capture_response_headers": "true"})
    assert [e.data for e in writer.events] == ["plain text"]
    # The README promises the same one WARNING for a response that is not JSON as for a scalar record.
    lines = [line for line in log_text(env).splitlines() if "are not JSON objects" in line]
    assert len(lines) == 1 and "1 record(s) are not JSON objects" in lines[0] and "WARNING" in lines[0]


def test_a_template_that_fails_on_one_event_leaves_that_field_out_and_warns_once(env):
    body = b'[{"id":1,"t":"bad"},{"id":2,"t":1700000000},{"id":3,"t":"worse"}]'
    ok, writer = run(env, Transport(Reply(body)), {
        "event_fields": fields(("when", "${record.t|iso8601}"), ("k", "${record.id}"))})
    assert ok and len(writer.events) == 3
    one, two, three = events(writer)
    assert "when" not in one and "when" not in three and two["when"] == "2023-11-14T22:13:20Z"
    assert [one["k"], two["k"], three["k"]] == ["1", "2", "3"]
    lines = [line for line in log_text(env).splitlines() if "was left out" in line]
    assert len(lines) == 1
    assert "collector my_collector: event_fields: when was left out of 2 event(s): position " in lines[0]
    assert lines[0].endswith("iso8601 needs a time in epoch seconds")
    assert "bad" not in lines[0] and "worse" not in lines[0]


def test_a_rendered_value_over_the_limit_is_left_out(env):
    big = json.dumps([{"v": "x" * 8193}, {"v": "y"}]).encode()
    _, writer = run(env, Transport(Reply(big)), {"event_fields": fields(("copy", "${record.v}"))})
    first, second = events(writer)
    assert "copy" not in first and second["copy"] == "y"
    # The limit is the rendered value, 8192 characters is kept.
    ok8192 = json.dumps([{"v": "x" * 8192}]).encode()
    _, writer = run(env, Transport(Reply(ok8192)), {"event_fields": fields(("copy", "${record.v}"))})
    assert len(events(writer)[0]["copy"]) == 8192


def test_a_lone_surrogate_in_a_record_leaves_the_field_out_and_the_event_is_written(env):
    body = b'[{"v":"\\ud800"}]'
    ok, writer = run(env, Transport(Reply(body)), {"event_fields": fields(("copy", "${record.v}"))})
    assert ok and len(writer.events) == 1
    writer.events[0].data.encode("utf-8")
    assert "copy" not in json.loads(writer.events[0].data)


def test_a_header_placeholder_reads_the_header_in_any_case(env):
    transport = Transport(Reply(ONE, headers={"X-Request-Id": "r1", "Set-Cookie": "sid=S1"}))
    ok, writer = run(env, transport, {
        "capture_response_headers": "true", "safe_headers": "X-Request-Id",
        "event_fields": fields(("a", "${response.headers.X-Request-Id}"),
                               ("b", "${response.headers.x-request-id}"),
                               ("c", "${response.headers.SET-COOKIE}"))})
    assert ok
    first = events(writer)[0]
    assert (first["a"], first["b"], first["c"]) == ("r1", "r1", MASK)
    # The captured object keeps its lower-case keys.
    assert set(first["response_headers"]) >= {"x-request-id", "set-cookie"}


def test_every_page_gets_its_own_headers(env):
    first = Reply(b'[{"id":1}]', headers={"X-Next": "2", "X-Page": "one"})
    second = Reply(b'[{"id":2}]', headers={"X-Page": "two"})
    ok, writer = run(env, Transport(first, second), {
        "pagination_type": "response_header", "response_attribute": "X-Next", "next_parameter": "p",
        "capture_response_headers": "true", "safe_headers": "x-page,x-next"})
    assert ok
    one, two = events(writer)
    assert (one["response_headers"]["x-page"], two["response_headers"]["x-page"]) == ("one", "two")


def test_item_fields_reach_event_fields_with_a_discover_type(env):
    ok, writer = run(env, Transport(Reply(b'[{"id":1}]'), Reply(b'[{"id":2}]')), {
        "discover_type": "item_list", "discover_items": '[{"grp":"a"},{"grp":"b"}]',
        "collect_url": "https://api.example.test/r?g=${grp}",
        "event_fields": fields(("rc_group", "${item.grp}"))})
    assert ok
    assert [e["rc_group"] for e in events(writer)] == ["a", "b"]


def test_a_bad_setting_fails_the_run_with_its_message_and_sends_nothing(env):
    transport = Transport()
    ok, writer = run(env, transport, {"event_fields": fields(("_time", "x"))})
    assert ok is False and transport.requests == [] and writer.events == []
    assert "event_fields: entry 1" in log_text(env)


def test_event_fields_do_not_mutate_the_discover_merge(env):
    # A discovered item's field does not beat the record's key, but a configured field does.
    ok, writer = run(env, Transport(Reply(b'[{"id":1,"grp":"rec"}]')), {
        "discover_type": "item_list", "discover_items": '[{"grp":"item","other":"o"}]',
        "event_fields": fields(("other", "set"))})
    assert ok
    assert events(writer) == [{"id": 1, "grp": "rec", "other": "set"}]


# ------------------------------------------------------------ the test run

def test_the_test_run_sample_shows_what_would_be_indexed_and_its_warnings(env):
    body = b'[{"id":1,"t":"bad"},3]'
    result = go(Transport(Reply(body, headers=SECRET_HEADERS)), {
        "capture_response_headers": "true", "event_fields": fields(("when", "${record.t|iso8601}"), ("k", "${record.id}"))},
        secrets={"password": "S5-registered-secret"})
    assert result["ok"] is True, result["message"]
    shown = json.loads(result["records"][0]["text"])
    assert shown["k"] == "1" and "when" not in shown
    assert shown["response_headers"]["content-type"] == "application/json"
    assert shown["response_headers"]["set-cookie"] == MASK
    assert result["records"][1]["text"] == "3"
    text = json.dumps(result)
    assert "S5-registered-secret" not in text
    assert any("event_fields: when was left out of 1 event(s)" in m for m in result["messages"])
    assert any("1 record(s) are not JSON objects" in m for m in result["messages"])


def test_the_test_run_refuses_a_bad_setting_like_a_save(env):
    transport = Transport()
    result = go(transport, {"event_fields": fields(("a", "${secret:x}"))})
    assert result["ok"] is False and "event_fields: entry 1 (a)" in result["message"] and transport.requests == []


def test_the_safe_headers_of_a_test_still_work(env):
    result = go(Transport(Reply(b"[]", headers={"X-Trace": "t1"})), {"safe_headers": "x-trace"})
    headers = {h["name"]: h["value"] for h in result["exchanges"][0]["response"]["headers"]}
    assert headers["X-Trace"] == "t1"
