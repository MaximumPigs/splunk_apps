"""Unit tests of the discover logic: settings, response formats, items and fields."""
import json

import pytest

import restcollector_core as core
import restcollector_discovercore as discover
import restcollector_paginationcore as paging
from restcollector_core import SettingError

BASE = {"collect_url": "https://api.example.test/v1/logs/${id|urlencode}"}
PLAIN = {"collect_url": "https://api.example.test/x"}


def parse(extra, base=None):
    raw = dict(BASE if base is None else base, **extra)
    settings = core.parse_settings(raw, item_fields=discover.discover_type(raw) != "none")
    return discover.parse_discover(raw, settings)


def refused(extra, base=None):
    with pytest.raises(SettingError) as info:
        parse(extra, base)
    return str(info.value)


# ------------------------------------------------------------------ types

def test_the_default_type_is_none_and_nothing_else_is_read():
    found = parse({"discover_items": "not json", "discover_url": "http://x"}, PLAIN)
    assert found.type == "none" and found.items is None and found.request is None


def test_an_unknown_type_is_refused_naming_the_setting():
    assert refused({"discover_type": "sideways"}).startswith("discover_type: must be one of")


def test_item_list_scalars_and_objects():
    found = parse({"discover_type": "item_list",
                   "discover_items": '["a", 2, 3.5, {"id": "x", "region": "eu"}]'})
    assert found.items == ["a", 2, 3.5, {"id": "x", "region": "eu"}]


def test_item_list_identical_items_are_kept_once():
    found = parse({"discover_type": "item_list", "discover_items": '["a", "b", "a", {"k":1,"j":2}, {"j":2,"k":1}]'}, PLAIN)
    assert found.items == ["a", "b", {"k": 1, "j": 2}]


def test_an_empty_item_list_is_allowed_and_a_missing_one_is_not():
    assert parse({"discover_type": "item_list", "discover_items": "[]"}).items == []
    assert refused({"discover_type": "item_list"}).startswith("discover_items: is required")


@pytest.mark.parametrize("text,words", [
    ("[oops", "JSON array"),
    ('{"a": 1}', "JSON array"),
    ('["a", true]', "entry 2"),
    ('["a", null]', "entry 2"),
    ('[["a"]]', "entry 1"),
    ('["a", ""]', "entry 2"),
    ('[NaN]', "JSON array"),
])
def test_item_list_refusals_name_the_entry_and_never_the_value(text, words):
    message = refused({"discover_type": "item_list", "discover_items": text})
    assert message.startswith("discover_items:") and words in message
    assert "oops" not in message


def test_item_list_cap_and_size_limits():
    ok = json.dumps(list(range(1000)))
    assert len(parse({"discover_type": "item_list", "discover_items": ok}).items) == 1000
    message = refused({"discover_type": "item_list", "discover_items": json.dumps(list(range(1001)))})
    assert "1001" in message and "1000" in message
    big = json.dumps(["x" * 70000])
    assert "65536" in refused({"discover_type": "item_list", "discover_items": big})
    huge = json.dumps(["x" * 60000] * 5)
    assert "262144" in refused({"discover_type": "item_list", "discover_items": huge})


def test_json_response_with_a_data_field_and_an_item_field():
    result = {"regions": [{"name": "eu", "log": {"file": "a.log"}}, {"name": "us", "log": {"file": "b.log"}}]}
    found = parse({"discover_type": "json_response", "discover_result": json.dumps(result),
                   "discover_data_field": "regions", "discover_item_field": "log.file"},
                  base={"collect_url": "https://api.example.test/${id}"})
    assert found.items == ["a.log", "b.log"]
    found = parse({"discover_type": "json_response", "discover_result": json.dumps(result),
                   "discover_data_field": "regions"}, base={"collect_url": "https://api.example.test/${name}"})
    assert [item["name"] for item in found.items] == ["eu", "us"]


def test_json_response_checks_everything_about_a_static_result_when_saved():
    base = {"collect_url": "https://api.example.test/${name}"}
    ok = {"discover_type": "json_response", "discover_result": '{"r":[{"name":"a"}]}',
          "discover_data_field": "r"}
    assert len(parse(ok, base).items) == 1
    assert refused(dict(ok, discover_result="{"), base).startswith("discover_result:")
    assert refused(dict(ok, discover_data_field="nope"), base).startswith("discover_data_field:")
    message = refused(dict(ok, discover_item_field="id"), base)
    assert message.startswith("discover_item_field:") and "record 1" in message
    message = refused(dict(ok, discover_result='{"r":[{"name":"a"},{"other":1}]}'), base)
    assert message.startswith("collect_url:") and "item 2" in message and "${name}" in message
    assert refused({"discover_type": "json_response"}, base).startswith("discover_result: is required")
    assert "262144" in refused(dict(ok, discover_result=json.dumps({"r": ["x"] * 70000})), base)


def test_a_collect_template_naming_a_field_the_item_lacks_is_refused_for_static_items():
    message = refused({"discover_type": "item_list", "discover_items": '[{"id":"a"},{"id":"b"}]'},
                      base={"collect_url": "https://api.example.test/${region}"})
    assert "collect_url" in message and "item 1" in message and "${region}" in message


def test_id_without_a_discover_type_is_refused_with_the_new_text():
    with pytest.raises(SettingError) as info:
        core.parse_settings(BASE)
    assert "uses ${id}, which needs discover_type (see the README's Discover)" in str(info.value)


def test_reserved_names_keep_their_built_in_meaning():
    ctx = discover.item_context({"earliest": "x", "id": "a", "region": "eu"})
    assert ctx["id"] == "a" and ctx["region"] == "eu"
    settings = core.parse_settings(
        {"collect_url": "https://a.example.test/${id}?e=${earliest}&l=${latest}"}, item_fields=True)
    request = core.build_request(settings, 10, 20, item=discover.item_context({"id": "a", "earliest": "BAD", "latest": "BAD"}))
    assert request.url == "https://a.example.test/a?e=10&l=20"
    # ${token}, ${state.x}, ${username} and ${password} are still refused as item fields.
    for root in ("token", "state.x", "username", "password"):
        with pytest.raises(SettingError):
            core.parse_settings({"collect_url": "https://a.example.test/?q=${%s}" % root}, item_fields=True)


# A lone surrogate, built at run time: pytest cannot rewrite an assert holding one.
LONE = "a" + chr(0xD800)


@pytest.mark.parametrize("raw", [
    {"collect_url": "https://a.example.test/${id|urlencode}"},
    {"collect_url": "https://a.example.test/x", "collect_method": "post_with_body",
     "collect_body": '{"id":"${id}"}'},
])
def test_an_item_with_a_lone_surrogate_is_refused_naming_the_setting(raw):
    """An API's "\\ud800" cannot be sent as UTF-8: the run says which setting and where,
    not "an unexpected error occurred (UnicodeEncodeError)"."""
    settings = core.parse_settings(raw, item_fields=True)
    with pytest.raises(SettingError) as info:
        core.build_request(settings, 10, 20, item=discover.item_context({"id": LONE}))
    assert "holds an unpaired surrogate" in core.describe_error(info.value)
    assert str(info.value).split(":")[0] in ("collect_url", "collect_body")


def test_an_item_with_a_lone_surrogate_is_sent_through_json():
    settings = core.parse_settings({"collect_url": "https://a.example.test/x",
                                    "collect_method": "post_with_body",
                                    "collect_body": '{"id":"${id|json}"}'}, item_fields=True)
    request = core.build_request(settings, 10, 20, item=discover.item_context({"id": LONE}))
    assert json.loads(request.body) == {"id": LONE}


def test_a_bare_secret_placeholder_is_refused_when_saved():
    with pytest.raises(SettingError) as info:
        core.parse_settings({"collect_url": "https://a.example.test/?q=${secret}"})
    assert "${secret:<name>}" in str(info.value)


# ---------------------------------------------------------- http_request

HTTP = {"discover_type": "http_request", "discover_url": "https://api.example.test/items"}


def test_http_request_needs_an_https_url():
    assert refused({"discover_type": "http_request"}).startswith("discover_url: is required")
    assert refused(dict(HTTP, discover_url="http://api.example.test/items")).startswith("discover_url:")


def test_http_request_builds_a_request_with_its_own_settings_and_names():
    found = parse(dict(HTTP, discover_method="post_with_body", discover_body='{"since":${earliest}}',
                       discover_params='[{"name":"a","value":"1"}]',
                       discover_headers='[{"name":"X-K","value":"v"}]',
                       discover_data_field="data.items", discover_response_format="json"))
    request = found.request
    assert request.prefix == "discover" and request.method == "post_with_body"
    built = core.build_request(request, 1, 2)
    assert built.method == "POST" and built.body == b'{"since":1}'
    assert built.url == "https://api.example.test/items?a=1"
    assert ("X-K", "v") in built.headers
    assert found.data_field == "data.items" and found.format == "json"


def test_http_request_errors_name_the_discover_setting():
    assert refused(dict(HTTP, discover_method="put")).startswith("discover_method:")
    assert refused(dict(HTTP, discover_method="other")).startswith("discover_verb:")
    assert refused(dict(HTTP, discover_params="[oops")).startswith("discover_params:")
    assert refused(dict(HTTP, discover_headers='[{"name":"Cookie","value":"a"}]')).startswith("discover_headers:")
    assert refused(dict(HTTP, discover_body="x" * 70000, discover_method="post_with_body")).startswith("discover_body:")
    assert refused(dict(HTTP, discover_data_field="a..b")).startswith("discover_data_field:")
    assert refused(dict(HTTP, discover_response_format="yaml")).startswith("discover_response_format:")
    message = refused(dict(HTTP, discover_url="https://api.example.test/${id}"))
    assert message.startswith("discover_url:") and "before any item is known" in message


def test_discover_requests_take_no_item_fields_but_may_use_the_range():
    found = parse(dict(HTTP, discover_url="https://api.example.test/items?since=${earliest}"))
    assert found.request is not None
    assert "${region}" not in str(found)
    assert refused(dict(HTTP, discover_headers='[{"name":"X-A","value":"${region}"}]')).startswith("discover_headers:")


def test_discover_has_its_own_pagination_that_names_its_own_settings():
    found = parse(dict(HTTP, discover_pagination_type="offset_limit", discover_record_limit="10",
                       discover_page_limit="3"))
    assert found.pagination.type == "offset_limit" and found.pagination.record_limit == 10
    assert found.pagination.page_limit == 3
    assert parse(HTTP).pagination.type == "none"
    assert refused(dict(HTTP, discover_pagination_type="offset_limit", discover_record_limit="0")
                   ).startswith("discover_record_limit:")
    assert refused(dict(HTTP, discover_pagination_type="response_body")).startswith("discover_response_attribute:")
    # The collect pagination is not the discover pagination.
    assert parse(dict(HTTP, pagination_type="offset_limit")).pagination.type == "none"


def test_pagination_prefix_names_the_prefixed_setting_in_errors():
    with pytest.raises(SettingError) as info:
        paging.parse_pagination({"discover_pagination_type": "page_size", "discover_page_limit": "x"}, "discover_")
    assert str(info.value).startswith("discover_page_limit:")


def test_the_off_host_next_page_refusal_names_discover_url():
    pagination = paging.parse_pagination({"pagination_type": "rfc5988"})
    pager = paging.Pager(pagination, "https://a.example.test/items", url_setting="discover_url")
    with pytest.raises(paging.PageRefused) as info:
        pager.advance("https://a.example.test/items", None,
                      [("Link", '<https://b.example.test/items?p=2>; rel="next"')], 1)
    assert "discover_url" in str(info.value) and "collect_url" not in str(info.value)


def test_build_request_names_the_discover_setting_when_a_render_fails():
    # Saving refuses it too (see test_the_discover_request_is_checked_when_saved in
    # test_restcollector_core); a request that skipped saving still fails at run time.
    found = parse(dict(HTTP))
    request = found.request._replace(params=[("a", "${'abc'|epoch}")])
    with pytest.raises(SettingError) as info:
        core.build_request(request, 1, 2)
    assert str(info.value).startswith("discover_params:")
    with pytest.raises(SettingError) as saved:
        parse(dict(HTTP, discover_params='[{"name":"a","value":"${\'abc\'|epoch}"}]'))
    assert str(saved.value).startswith("discover_params:")


def test_discover_headers_may_not_clash_with_the_authentication_header():
    import restcollector_auth_core as auth_core
    raw = dict(HTTP, collect_url="https://api.example.test/x",
               discover_headers='[{"name":"Authorization","value":"Basic ${secret:k}"}]')
    auth = auth_core.parse_account({"authentication": "basic", "username": "u"})
    settings = core.parse_settings(raw, authentication="basic", has_account=True)
    with pytest.raises(SettingError) as info:
        discover.parse_discover(raw, settings, auth)
    assert str(info.value).startswith("discover_headers:")


# --------------------------------------------------------------- formats

def test_json_format_is_strict():
    assert discover.parse_response(b'{"a":[1]}', "text/plain", "json") == {"a": [1]}
    with pytest.raises(core.ResponseError) as info:
        discover.parse_response(b"a\nb", "application/json", "json")
    assert "JSON" in str(info.value) and "a\nb" not in str(info.value)


def test_ndjson_is_one_json_value_per_line_and_a_bad_line_is_named():
    assert discover.parse_response(b'{"a":1}\n\n{"a":2}\n', "", "ndjson") == [{"a": 1}, {"a": 2}]
    with pytest.raises(core.ResponseError) as info:
        discover.parse_response(b'{"a":1}\nnot-json-secret\n', "", "ndjson")
    assert "line 2" in str(info.value) and "secret" not in str(info.value)


def test_text_is_one_trimmed_item_per_non_blank_line():
    assert discover.parse_response(b" a \r\n\r\nb\n", "text/plain", "text") == ["a", "b"]


def test_the_charset_comes_from_the_content_type_and_the_content_type_is_not_checked():
    body = '{"n": "caf\xe9"}'.encode("latin-1")
    assert discover.parse_response(body, "text/html; charset=ISO-8859-1", "json") == {"n": "caf\xe9"}
    with pytest.raises(core.ResponseError):
        discover.parse_response(body, "application/json", "json")


XML = (b'<?xml version="1.0"?><items xmlns="urn:x" kind="all">'
       b'<item id="1"><name>a</name><tag>t1</tag><tag>t2</tag></item>'
       b'<item id="2"><name>b</name><id>child</id></item></items>')


def test_xml_becomes_fields_by_the_documented_mapping():
    root = discover.parse_response(XML, "application/xml", "xml")
    assert root["kind"] == "all"
    first, second = root["item"]
    assert first == {"id": "1", "name": "a", "tag": ["t1", "t2"]}
    # A child element of the same name wins over the attribute.
    assert second == {"id": "child", "name": "b"}
    single = discover.parse_response(b"<r><i><a>1</a></i></r>", "", "xml")
    assert single == {"i": {"a": "1"}}
    assert discover.parse_response(b"<r><e/></r>", "", "xml") == {"e": ""}


@pytest.mark.parametrize("body", [
    b"not xml",
    b"<a><b></a>",
    b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>',
    b'<!DOCTYPE a SYSTEM "http://other.example.test/a.dtd"><a/>',
    b"<a>" + b"<b>" * 100 + b"</b>" * 100 + b"</a>",
])
def test_xml_that_is_malformed_has_a_doctype_or_is_too_deep_is_refused(body):
    with pytest.raises(core.ResponseError) as info:
        discover.parse_response(body, "application/xml", "xml")
    assert "XML" in str(info.value) and "example.test" not in str(info.value)


def test_a_json_body_does_not_pass_as_xml_and_the_reverse():
    with pytest.raises(core.ResponseError):
        discover.parse_response(b'{"a":1}', "application/xml", "xml")
    with pytest.raises(core.ResponseError):
        discover.parse_response(XML, "application/json", "json")


def test_data_field_is_blank_for_ndjson_and_text_and_an_item_field_is_blank_for_text():
    assert refused(dict(HTTP, discover_response_format="ndjson", discover_data_field="a")
                   ).startswith("discover_data_field:")
    assert refused(dict(HTTP, discover_response_format="text", discover_data_field="a")
                   ).startswith("discover_data_field:")
    assert refused(dict(HTTP, discover_response_format="text", discover_item_field="a")
                   ).startswith("discover_item_field:")
    assert parse(dict(HTTP, discover_response_format="ndjson", discover_item_field="a")).format == "ndjson"


def test_records_of_walks_the_data_field_and_gives_one_record_for_an_object():
    value = {"a": {"list": [1, 2], "one": {"x": 1}, "none": None}}
    assert discover.records_of(value, "a.list", "json") == [1, 2]
    assert discover.records_of(value, "a.one", "json") == [{"x": 1}]
    assert discover.records_of(value, "a.none", "json") == []
    assert discover.records_of([1, 2], "", "json") == [1, 2]
    with pytest.raises(core.ResponseError) as info:
        discover.records_of(value, "a.missing", "json")
    assert "discover_data_field" in str(info.value)
    assert discover.records_of(["l1", "l2"], "", "text") == ["l1", "l2"]


# ----------------------------------------------------------------- items

def test_items_from_records_scalar_object_and_item_field():
    items = discover.ItemSet("")
    items.add(["a", 3, True, {"id": "o", "r": 1}])
    assert items.items == ["a", 3, True, {"id": "o", "r": 1}] and items.skipped == 0
    items = discover.ItemSet("log.file")
    items.add([{"log": {"file": "x"}}, {"log": {"file": "y"}}, {"log": {}}, {"log": {"file": ""}},
               {"log": {"file": None}}, {"log": {"file": ["l"]}}, "scalar", {"log": {"file": "x"}}])
    assert items.items == ["x", "y"] and items.skipped == 5


def test_records_without_an_item_are_counted_and_duplicates_are_not():
    items = discover.ItemSet("")
    items.add([None, "", ["l"], "a", "a", "b"])
    assert items.items == ["a", "b"] and items.skipped == 3


def test_the_cap_is_1000_and_an_over_cap_discover_fails_with_the_count():
    items = discover.ItemSet("")
    items.add(list(range(1000)))
    items.check(more=False)
    items.add(["one more"])
    with pytest.raises(discover.DiscoverError) as info:
        items.check(more=False)
    assert "found 1001 items, more than the 1000 a run can collect" in str(info.value)
    assert "nothing was collected" in str(info.value)
    with pytest.raises(discover.DiscoverError) as info:
        items.check(more=True)
    assert "found at least 1001 items" in str(info.value)


def test_one_item_over_65536_characters_fails_discover_and_names_the_item_field():
    items = discover.ItemSet("")
    with pytest.raises(discover.DiscoverError) as info:
        items.add([{"blob": "x" * 70000}])
    assert "discover_item_field" in str(info.value) and "65536" in str(info.value)


def test_item_context_scalar_and_object():
    assert discover.item_context("a") == {"id": "a"}
    assert discover.item_context(5) == {"id": 5}
    assert discover.item_context({"region": "eu"}) == {"region": "eu"}


def test_missing_fields_are_found_by_root_name_and_null_is_present():
    assert discover.missing_fields("a", ["id"]) == []
    assert discover.missing_fields("a", ["id", "region"]) == ["region"]
    assert discover.missing_fields({"region": None}, ["region"]) == []
    assert discover.missing_fields({"region": "eu"}, ["id"]) == ["id"]


def test_template_uses_lists_item_roots_with_the_first_setting_that_uses_each():
    settings = core.parse_settings({
        "collect_url": "https://a.example.test/${id}?e=${earliest}",
        "collect_params": '[{"name":"r","value":"${region.name}"},{"name":"i","value":"${id}"}]',
        "collect_headers": '[{"name":"X-T","value":"${tenant}"}]',
        "collect_method": "post_with_body", "collect_body": "${shape}"}, item_fields=True)
    uses = discover.template_uses(settings)
    assert list(uses) == ["id", "region", "tenant", "shape"]
    assert uses["region"] == "collect_params" and uses["id"] == "collect_url"
    plain = core.parse_settings({"collect_url": "https://a.example.test/x", "collect_body": "${zzz}"},
                                item_fields=True)
    assert discover.template_uses(plain) == {}


# --------------------------------------------------------------- fields

def test_remove_discover_fields_wildcards_and_limits():
    patterns = discover.compile_removals("Log*, region ,*_id,a*b*c")
    assert discover.is_removed("LogFile", patterns) and discover.is_removed("Log", patterns)
    assert discover.is_removed("region", patterns) and discover.is_removed("tenant_id", patterns)
    assert discover.is_removed("aXbYc", patterns) and not discover.is_removed("logfile", patterns)
    assert not discover.is_removed("regions", patterns)
    assert discover.compile_removals("") == ()
    with pytest.raises(SettingError) as info:
        discover.compile_removals(",".join("n%d" % n for n in range(101)))
    assert "100" in str(info.value)
    for bad in ("a,,b", "x" * 257, "a\x01b"):
        with pytest.raises(SettingError):
            discover.compile_removals(bad)



@pytest.mark.parametrize("value", [5, 10 ** 400, float("nan"), ["Log*"], [None], {"a": None}],
                         ids=["int", "huge int", "nan", "list", "list of None", "object of None"])
def test_remove_discover_fields_that_is_not_text_is_refused_not_crashed_on(value):
    """A JSON body can carry any shape; like every other setting it is refused as
    "must be text", not an AttributeError on ``.strip()`` (found by the hostile sweep)."""
    with pytest.raises(SettingError) as info:
        discover.compile_removals(value)
    assert str(info.value) == "remove_discover_fields: must be text"
    assert refused({"remove_discover_fields": value}, PLAIN) == "remove_discover_fields: must be text"
    assert discover.compile_removals(None) == ()

def test_a_pathological_wildcard_pattern_is_matched_quickly():
    patterns = discover.compile_removals("*a" * 120 + "b")
    assert not discover.is_removed("a" * 5000, patterns)


def test_remove_discover_fields_is_a_setting_even_with_the_type_none():
    assert refused({"remove_discover_fields": "a,,b"}, PLAIN).startswith("remove_discover_fields:")
    found = parse({"remove_discover_fields": "Log*"}, PLAIN)
    assert found.removals == ("Log*",)


def test_extra_fields_leave_out_the_removed_ones_and_the_record_keeps_its_own_value():
    patterns = discover.compile_removals("Log*")
    extra = discover.extra_fields({"id": "item-1", "LogFile": "/l", "region": "eu"}, patterns)
    assert extra == {"id": "item-1", "region": "eu"}
    assert discover.extra_fields("scalar", patterns) == {}
    record = {"id": 7, "name": "n"}
    merged = discover.merge_fields(record, extra)
    assert merged == {"id": 7, "name": "n", "region": "eu"}
    assert record == {"id": 7, "name": "n"}
    assert discover.merge_fields([1, 2], extra) == [1, 2]
    assert discover.merge_fields("text", extra) == "text"


# ---------------------------------------------------------------- labels

def plain_label(item, number, total):
    """The label of a run with no secret to mask."""
    return discover.item_label(item, number, total, lambda text: text)


def test_the_item_label_is_the_id_made_printable_short_and_numbered():
    assert plain_label("a-1", 2, 3) == "item 2 of 3 (id a-1)"
    assert plain_label({"id": "o", "x": 1}, 1, 2) == "item 1 of 2 (id o)"
    assert plain_label({"x": 1}, 1, 2) == "item 1 of 2"
    assert plain_label({"id": ["l"]}, 1, 2) == "item 1 of 2"
    assert plain_label("a\nb\x00c\u00e9", 1, 1) == "item 1 of 1 (id a?b?c?)"
    label = plain_label("x" * 200, 1, 1)
    assert label == "item 1 of 1 (id %s)" % ("x" * 64)


@pytest.mark.parametrize("secret", ["Zq81-" + "k" * 100, "Zq81 \u00e9 w0rd"])
def test_the_item_label_is_masked_before_it_is_cut_or_made_printable(secret):
    # Cut or with its characters replaced first, the secret would no longer be found whole.
    label = discover.item_label(secret, 1, 1, lambda text: text.replace(secret, "********"))
    assert label == "item 1 of 1 (id ********)"


def test_the_text_of_an_element_with_attributes_or_children_is_not_kept():
    root = discover.parse_response(b'<r><a k="v">text</a><b>text<c>1</c></b></r>', "", "xml")
    assert root == {"a": {"k": "v"}, "b": {"c": "1"}}


def test_lines_are_split_at_line_breaks_only():
    # JSON may hold U+2028, U+0085 and a form feed unescaped inside a string;
    # str.splitlines would cut such an ndjson line in two and fail discover.
    body = '{"id":"a\u2028b"}\r\n{"id":"c\u0085d"}\r{"id":"e"}\n'.encode("utf-8")
    assert discover.parse_response(body, "", "ndjson") == [
        {"id": "a\u2028b"}, {"id": "c\u0085d"}, {"id": "e"}]
    assert discover.parse_response("a\u2028b\rc\x0cd\n".encode("utf-8"), "", "text") == [
        "a\u2028b", "c\x0cd"]


# ----------------------------------------- a dotted key: a name that holds a dot


def test_discover_reads_records_and_items_under_a_dotted_key():
    result = {"odata.value": [{"log.file": "a.log"}, {"log": {"file": "b.log"}}]}
    found = parse({"discover_type": "json_response", "discover_result": json.dumps(result),
                   "discover_data_field": "odata.value", "discover_item_field": "log.file"},
                  base={"collect_url": "https://api.example.test/${id}"})
    assert found.items == ["a.log", "b.log"]
