"""Unit tests of restcollector_paginationcore: settings, and what follows each page.

New behaviour, so there is no earlier version of the code to fail against.
"""
import json
import time
import urllib.parse

import pytest

import restcollector_core as core
import restcollector_paginationcore as pg

FIRST = "https://api.example.test/v1/records?total=12"
HOST_SECRET = "api.example.test"


def parse(**raw):
    return pg.parse_pagination(raw)


def refused(**raw):
    with pytest.raises(core.SettingError) as info:
        parse(**raw)
    return info.value


def pager(first_url=FIRST, pairs=(), **raw):
    return pg.Pager(parse(**raw), first_url, pairs)


def body(**fields):
    return fields


# ------------------------------------------------------------- settings

def test_the_default_is_no_pagination():
    for raw in ({}, {"pagination_type": ""}, {"pagination_type": "  NONE "}):
        assert pg.parse_pagination(raw).type == "none"


def test_defaults_per_type():
    p = parse(pagination_type="offset_limit")
    assert (p.offset_field, p.limit_field, p.starting_offset, p.record_limit, p.page_limit) == (
        "offset", "limit", 1, 50, 50)
    assert p.stop_on_empty is True
    p = parse(pagination_type="page_size", zero_based_index="Yes")
    assert (p.page_field, p.size_field, p.starting_page, p.zero_based_index) == ("page", "size", 0, True)
    assert parse(pagination_type="rfc5988").next_relation == "next"


def test_an_explicit_start_wins_over_the_zero_based_default():
    assert parse(pagination_type="offset_limit", zero_based_index="true",
                 starting_offset="7").starting_offset == 7
    assert parse(pagination_type="page_size", starting_page="0").starting_page == 0


@pytest.mark.parametrize("raw,setting", [
    ({"pagination_type": "sideways"}, "pagination_type"),
    ({"pagination_type": "response_body"}, "response_attribute"),
    ({"pagination_type": "response_header"}, "response_attribute"),
    ({"pagination_type": "response_body", "response_attribute": "a..b"}, "response_attribute"),
    ({"pagination_type": "response_body", "response_attribute": "a\nb"}, "response_attribute"),
    ({"pagination_type": "response_header", "response_attribute": "not a header"}, "response_attribute"),
    ({"pagination_type": "response_header", "response_attribute": "a.b:c"}, "response_attribute"),
    ({"pagination_type": "rfc5988", "page_limit": "1001"}, "page_limit"),
    ({"pagination_type": "rfc5988", "page_limit": "-1"}, "page_limit"),
    ({"pagination_type": "rfc5988", "page_limit": "5.5"}, "page_limit"),
    ({"pagination_type": "rfc5988", "page_limit": "many"}, "page_limit"),
    ({"pagination_type": "rfc5988", "next_relation": "ne xt"}, "next_relation"),
    ({"pagination_type": "rfc5988", "current_relation": "<x>"}, "current_relation"),
    ({"pagination_type": "offset_limit", "record_limit": "0"}, "record_limit"),
    ({"pagination_type": "offset_limit", "record_limit": "100001"}, "record_limit"),
    ({"pagination_type": "offset_limit", "starting_offset": "-1"}, "starting_offset"),
    ({"pagination_type": "offset_limit", "starting_offset": str(10 ** 12 + 1)}, "starting_offset"),
    ({"pagination_type": "page_size", "starting_page": "x"}, "starting_page"),
    ({"pagination_type": "offset_limit", "offset_field": "x" * 257}, "offset_field"),
    ({"pagination_type": "offset_limit", "limit_field": "a\x07b"}, "limit_field"),
    ({"pagination_type": "offset_limit", "offset_field": "n", "limit_field": "n"}, "limit_field"),
    ({"pagination_type": "page_size", "page_field": "n", "size_field": "n"}, "size_field"),
    ({"pagination_type": "page_size", "zero_based_index": "maybe"}, "zero_based_index"),
    ({"pagination_type": "rfc5988", "stop_on_empty_results": "2"}, "stop_on_empty_results"),
    ({"pagination_type": "page_size", "total_page_field": "a..b"}, "total_page_field"),
    ({"pagination_type": "offset_limit", "total_record_field": "a\x00"}, "total_record_field"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur=sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur&sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\x07sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\x85sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\x7fsor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\u00a0sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\u2028sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\tsor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "cur\ud800sor"}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "x" * 257}, "next_parameter"),
    ({"pagination_type": "response_header", "response_attribute": "X-Next", "next_parameter": "cur sor"}, "next_parameter"),
    ({"pagination_type": "response_header", "response_attribute": "X-Next", "next_parameter": "x" * 257}, "next_parameter"),
    ({"pagination_type": "response_body", "response_attribute": "n", "last_page_expression": "bare"},
     "last_page_expression"),
    ({"pagination_type": "response_body", "response_attribute": "n", "last_page_expression": "secret:x == 1"},
     "last_page_expression"),
    ({"pagination_type": "response_body", "response_attribute": "n", "last_page_expression": "a == 1" + " and b == 2" * 400},
     "last_page_expression"),
])
def test_a_bad_setting_is_refused_naming_it_and_never_its_value(raw, setting):
    error = refused(**raw)
    assert error.setting == setting
    for value in raw.values():
        if len(value) > 3 and value.isprintable() and value != raw["pagination_type"]:
            assert value.strip() not in str(error)


def test_a_condition_that_does_not_parse_gives_a_position():
    error = refused(pagination_type="response_body", response_attribute="n",
                    last_page_expression="more = false")
    assert "position" in str(error) and "more = false" not in str(error)


@pytest.mark.parametrize("word,expected", [
    ("1", True), ("TRUE", True), ("Yes", True), ("t", True), ("on", True),
    ("0", False), ("False", False), ("NO", False), ("f", False), ("Off", False)])
def test_flags_accept_the_documented_words_in_any_case(word, expected):
    assert parse(pagination_type="page_size", zero_based_index=word).zero_based_index is expected


def test_settings_of_another_type_are_ignored():
    p = parse(pagination_type="rfc5988", record_limit="0", response_attribute="a..b",
              offset_field="x" * 999, page_limit="3")
    assert p.type == "rfc5988" and p.page_limit == 3
    assert pg.parse_pagination({"pagination_type": "none", "page_limit": "oops"}).type == "none"


def test_a_long_condition_parses_quickly():
    text = " and ".join("a%d == %d" % (i, i) for i in range(300))
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    try:
        parse(pagination_type="response_body", response_attribute="n", last_page_expression=text[:4096])
    except core.SettingError:
        pass
    assert time.process_time() - started < 2


# ----------------------------------------------------------------- links

def test_parse_links_reads_relations_quotes_and_commas():
    header = ('<https://a.test/x?a=1,2>; rel="self", <https://a.test/y>; title="a, b; c"; '
              'rel="Next Last", junk, <no-close; rel=next, <https://a.test/z>')
    assert pg.parse_links(header) == [
        ("https://a.test/x?a=1,2", {"self"}),
        ("https://a.test/y", {"next", "last"}),
    ]


def test_parse_links_takes_the_first_rel_and_a_bare_token():
    assert pg.parse_links("</a>; rel=next; rel=prev") == [("/a", {"next"})]


def test_a_huge_link_header_is_refused_and_a_big_one_is_fast():
    with pytest.raises(core.ResponseError):
        pg.parse_links("<https://a.test/>; rel=next" + " " * (64 * 1024))
    big = ", ".join('<https://a.test/%d>; rel="x"' % i for i in range(1500))
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    assert len(pg.parse_links(big)) == 1500
    assert time.process_time() - started < 1


def test_header_names_match_without_regard_to_case_and_repeats_join():
    headers = [("x-next", "a"), ("X-NEXT", "b"), ("Other", "c")]
    assert pg.header_value(headers, "X-Next") == "a, b"
    assert pg.header_value(headers, "missing") is None


# ------------------------------------------------- response_body / header

def body_pager(**raw):
    raw.setdefault("response_attribute", "meta.paging.next")
    return pager(pagination_type="response_body", **raw)


def test_a_cursor_is_sent_as_a_parameter_named_after_the_last_part():
    step = body_pager().advance(FIRST, {"items": [1], "meta": {"paging": {"next": "abc"}}}, [], 1)
    assert step == pg.PageRequest(None, [("next", "abc")])


def test_a_whole_number_cursor_is_text():
    step = body_pager().advance(FIRST, {"meta": {"paging": {"next": 40}}}, [], 5)
    assert step.params == [("next", "40")]


@pytest.mark.parametrize("data", [
    {"meta": {"paging": {"next": None}}}, {"meta": {"paging": {"next": ""}}}, {"meta": {}}, {},
    [1, 2], None, "text"])
def test_a_missing_null_or_empty_attribute_is_the_last_page(data):
    step = body_pager().advance(FIRST, data, [], 1)
    assert isinstance(step, pg.Stop) and not step.warning


@pytest.mark.parametrize("value", [True, 1.5, {"a": 1}, [1]])
def test_a_value_that_is_not_text_or_a_whole_number_fails_the_run(value):
    with pytest.raises(pg.PageRefused) as info:
        body_pager().advance(FIRST, {"meta": {"paging": {"next": value}}}, [], 1)
    assert "not text or a whole number" in str(info.value)


def test_a_cursor_over_8192_characters_fails_the_run():
    with pytest.raises(pg.PageRefused):
        body_pager().advance(FIRST, {"meta": {"paging": {"next": "x" * 8193}}}, [], 1)
    assert body_pager().advance(FIRST, {"meta": {"paging": {"next": "x" * 8192}}}, [], 1).params


@pytest.mark.parametrize("value", ["a\ud800b", "/v1/records?cursor=\udfff"])
def test_a_next_page_value_with_a_lone_surrogate_fails_the_run_with_a_clear_reason(value):
    """json.loads turns "\\ud800" into a lone surrogate, which cannot be sent as UTF-8."""
    for p, data, headers in ((body_pager(), {"meta": {"paging": {"next": value}}}, []),
                             (pager(pagination_type="response_header", response_attribute="X-N"),
                              {}, [("X-N", value)])):
        with pytest.raises(pg.PageRefused) as info:
            p.advance(FIRST, data, headers, 1)
        assert "unpaired surrogate" in str(info.value) and value not in str(info.value)


def test_last_page_expression_is_evaluated_against_the_body():
    p = body_pager(last_page_expression="more == false", response_attribute="next")
    assert isinstance(p.advance(FIRST, {"more": False, "next": "9"}, [], 1), pg.Stop)
    assert isinstance(p.advance(FIRST, {"more": True, "next": "9"}, [], 1), pg.PageRequest)
    # A body that is not an object makes every name null.
    q = body_pager(last_page_expression="more == null", response_attribute="next")
    assert isinstance(q.advance(FIRST, [1], [], 1), pg.Stop)


def test_next_parameter_names_the_cursor_parameter_for_a_body_attribute():
    step = body_pager(response_attribute="next", next_parameter="cursor").advance(
        FIRST, {"next": "5"}, [], 1)
    assert step == pg.PageRequest(None, [("cursor", "5")])
    nested = body_pager(next_parameter=" page[cursor] ").advance(
        FIRST, {"meta": {"paging": {"next": "5"}}}, [], 1)
    assert nested.params == [("page[cursor]", "5")]


def test_next_parameter_names_the_cursor_parameter_for_a_header():
    p = pager(pagination_type="response_header", response_attribute="X-Next-Cursor",
              next_parameter="cursor")
    assert p.advance(FIRST, {}, [("x-next-cursor", "c1")], 1).params == [("cursor", "c1")]


def test_without_next_parameter_the_name_is_still_the_last_part():
    """Guards the default: passes before the setting existed and after."""
    assert body_pager(next_parameter="  ").advance(
        FIRST, {"meta": {"paging": {"next": "abc"}}}, [], 1).params == [("next", "abc")]
    p = pager(pagination_type="response_header", response_attribute="X-Next-Cursor")
    assert p.advance(FIRST, {}, [("X-Next-Cursor", "c1")], 1).params == [("X-Next-Cursor", "c1")]


@pytest.mark.parametrize("value", ["/v1/records?cursor=5", "?cursor=5",
                                   "https://api.example.test/v1/records?cursor=5"])
def test_a_url_value_is_followed_whatever_next_parameter_says(value):
    step = body_pager(response_attribute="next", next_parameter="cursor").advance(
        FIRST, {"next": value}, [], 1)
    assert step.params == [] and step.url.startswith("https://api.example.test/v1/records")
    header = pager(pagination_type="response_header", response_attribute="X-Next-Url",
                   next_parameter="cursor").advance(FIRST, {}, [("X-Next-Url", value)], 1)
    assert header.params == [] and header.url.startswith("https://api.example.test/v1/records")


def test_a_url_value_is_still_checked_whatever_next_parameter_says():
    p = body_pager(response_attribute="next", next_parameter="cursor")
    with pytest.raises(pg.PageRefused):
        p.advance(FIRST, {"next": "https://other.example.test/x"}, [], 1)


def test_the_first_requests_own_value_under_next_parameter_counts():
    p = pager(first_url=FIRST + "&cursor=0", pairs=[("cursor", "0")],
              pagination_type="response_body", response_attribute="next",
              next_parameter="cursor")
    step = p.advance(FIRST, {"next": "0"}, [], 1)
    assert isinstance(step, pg.Stop) and step.warning and "repeated" in step.reason
    # The guard is keyed on the renamed parameter: a value sent as `next` is not a repeat.
    q = pager(first_url=FIRST + "&next=0", pairs=[("next", "0")],
              pagination_type="response_body", response_attribute="next",
              next_parameter="cursor")
    assert isinstance(q.advance(FIRST, {"next": "0"}, [], 1), pg.PageRequest)


def test_a_repeat_under_next_parameter_stops_a_to_b_to_a():
    p = body_pager(response_attribute="next", next_parameter="cursor")
    def page(value):
        return p.advance(FIRST, {"next": value}, [], 1)
    assert isinstance(page("A"), pg.PageRequest)
    assert isinstance(page("B"), pg.PageRequest)
    step = page("A")
    assert isinstance(step, pg.Stop) and step.warning and "repeated" in step.reason


@pytest.mark.parametrize("name", ["c", "x" * 256, "curseur_\u00e9", "page[cursor]", "next.cursor"])
def test_next_parameter_accepts_ordinary_names_at_the_edges(name):
    assert parse(pagination_type="response_body", response_attribute="n",
                 next_parameter=name).next_parameter == name


@pytest.mark.parametrize("kind", ["none", "rfc5988", "offset_limit", "page_size"])
def test_next_parameter_is_ignored_for_a_type_that_does_not_use_it(kind):
    p = parse(pagination_type=kind, next_parameter="a b=c")
    assert p.type == kind and p.next_parameter == ""


def test_the_discover_copy_is_read_on_its_own():
    raw = {"discover_pagination_type": "response_body", "discover_response_attribute": "next",
           "next_parameter": "cursor"}
    assert pg.parse_pagination(raw, "discover_").next_parameter == ""
    raw["discover_next_parameter"] = "after"
    assert pg.parse_pagination(raw, "discover_").next_parameter == "after"
    raw["discover_next_parameter"] = "a=b"
    with pytest.raises(core.SettingError) as info:
        pg.parse_pagination(raw, "discover_")
    assert info.value.setting == "discover_next_parameter" and "a=b" not in str(info.value)


def test_a_url_attribute_is_followed_and_a_relative_one_resolved():
    p = pager(pagination_type="response_body", response_attribute="next_url")
    step = p.advance(FIRST, {"next_url": "/v1/records?cursor=5"}, [], 1)
    assert step == pg.PageRequest("https://api.example.test/v1/records?cursor=5", [])
    step = p.advance("https://api.example.test/v1/records?cursor=5",
                     {"next_url": "?cursor=10#frag"}, [], 1)
    assert step.url == "https://api.example.test/v1/records?cursor=10"
    step = p.advance("https://api.example.test/v1/records?cursor=10",
                     {"next_url": "https://API.example.test:443/other?x=1"}, [], 1)
    assert step.url == "https://API.example.test:443/other?x=1"


def test_the_header_type_reads_a_header_without_regard_to_case():
    p = pager(pagination_type="response_header", response_attribute="X-Next-Cursor")
    step = p.advance(FIRST, {"items": [1]}, [("x-next-cursor", "c1")], 1)
    assert step.params == [("X-Next-Cursor", "c1")]
    assert isinstance(p.advance(FIRST, {}, [("Other", "x")], 1), pg.Stop)
    assert isinstance(p.advance(FIRST, {}, [("x-next-cursor", "")], 1), pg.Stop)


@pytest.mark.parametrize("target,rule", [
    ("http://api.example.test/v1/records?cursor=1", "not an https:// URL"),
    ("https://other.example.test/v1/records", "host and port"),
    ("https://api.example.test:8443/v1/records", "host and port"),
    ("https://user:pw@api.example.test/v1/records", "valid https:// URL"),
    ("//other.example.test/x", "host and port"),
    ("ftp://api.example.test/x", "not an https:// URL"),
])
def test_a_next_url_that_is_not_https_on_the_same_host_and_port_is_refused(target, rule):
    p = pager(pagination_type="response_body", response_attribute="next_url")
    with pytest.raises(pg.PageRefused) as info:
        p.advance(FIRST, {"next_url": target}, [], 1)
    text = str(info.value)
    assert rule in text and "example.test" not in text and "pw" not in text


def test_a_repeated_cursor_stops_the_run_with_a_warning_including_a_to_b_to_a():
    p = body_pager()
    def page(value):
        return p.advance(FIRST, {"meta": {"paging": {"next": value}}}, [], 1)
    assert isinstance(page("A"), pg.PageRequest)
    assert isinstance(page("B"), pg.PageRequest)
    step = page("A")
    assert isinstance(step, pg.Stop) and step.warning and "repeated" in step.reason
    assert "A" not in step.reason.replace("repeated", "")


def test_the_first_requests_own_value_of_the_cursor_parameter_counts():
    p = pager(first_url=FIRST + "&next=zero", pairs=[("next", "zero")],
              pagination_type="response_body", response_attribute="meta.paging.next")
    step = p.advance(FIRST, {"meta": {"paging": {"next": "zero"}}}, [], 1)
    assert isinstance(step, pg.Stop) and step.warning


def test_a_repeated_next_url_stops_the_run():
    p = pager(pagination_type="response_body", response_attribute="u")
    assert isinstance(p.advance(FIRST, {"u": "/v1/records?c=1"}, [], 1), pg.PageRequest)
    assert isinstance(p.advance(FIRST, {"u": "/v1/records?c=2"}, [], 1), pg.PageRequest)
    assert p.advance(FIRST, {"u": "/v1/records?c=1"}, [], 1).warning
    # The first request's own URL counts too.
    assert p.advance(FIRST, {"u": "/v1/records?total=12"}, [], 1).warning


def test_stop_on_empty_results_stops_every_type_and_can_be_turned_off():
    p = body_pager()
    step = p.advance(FIRST, {"meta": {"paging": {"next": "A"}}}, [], 0)
    assert isinstance(step, pg.Stop) and not step.warning
    p = body_pager(stop_on_empty_results="false")
    assert isinstance(p.advance(FIRST, {"meta": {"paging": {"next": "A"}}}, [], 0), pg.PageRequest)


def test_page_limit_stops_with_a_warning_only_when_the_api_had_more():
    p = body_pager(page_limit="2")
    more = {"meta": {"paging": {"next": "A"}}}
    assert isinstance(p.advance(FIRST, more, [], 1), pg.PageRequest)
    step = p.advance(FIRST, {"meta": {"paging": {"next": "B"}}}, [], 1)
    assert step.warning and "2 pages (page_limit)" in step.reason and "more pages" in step.reason
    # The last page exactly at the limit is not a warning.
    q = body_pager(page_limit="1")
    assert not q.advance(FIRST, {}, [], 1).warning


def test_page_limit_zero_means_all_pages_up_to_the_ceiling():
    p = body_pager(page_limit="0")
    requested = 0
    while True:
        step = p.advance(FIRST, {"meta": {"paging": {"next": "c%d" % requested}}}, [], 1)
        if isinstance(step, pg.Stop):
            break
        requested += 1
    assert requested == pg.MAX_PAGES_PER_RUN - 1
    assert step.warning and "1000-page ceiling" in step.reason


# --------------------------------------------------------------- rfc5988

def link(*pairs):
    return [("Link", ", ".join('<%s>; rel="%s"' % pair for pair in pairs))]


def test_rfc5988_follows_the_next_relation_and_resolves_a_relative_link():
    p = pager(pagination_type="rfc5988")
    step = p.advance(FIRST, {}, link(("/v1/records?cursor=5", "next")), 1)
    assert step == pg.PageRequest("https://api.example.test/v1/records?cursor=5", [])


def test_rfc5988_no_next_link_or_no_header_is_the_last_page():
    p = pager(pagination_type="rfc5988")
    assert isinstance(p.advance(FIRST, {}, link(("/a", "prev")), 1), pg.Stop)
    assert isinstance(p.advance(FIRST, {}, [], 1), pg.Stop)


def test_rfc5988_uses_the_configured_relation_and_joins_repeated_headers():
    p = pager(pagination_type="rfc5988", next_relation="Forward")
    headers = [("link", '</a>; rel="prev"'), ("Link", '</b?x=1>; rel="forward"')]
    assert p.advance(FIRST, {}, headers, 1).url == "https://api.example.test/b?x=1"


def test_rfc5988_a_next_equal_to_the_current_relation_is_a_repeat():
    p = pager(pagination_type="rfc5988", current_relation="self")
    step = p.advance(FIRST, {}, link(("/v1/records?c=0", "self"), ("/v1/records?c=0", "next")), 1)
    assert isinstance(step, pg.Stop) and step.warning


def test_rfc5988_a_next_equal_to_the_current_url_is_a_repeat():
    p = pager(pagination_type="rfc5988")
    assert p.advance(FIRST, {}, link((FIRST, "next")), 1).warning


def test_rfc5988_refuses_plain_http_and_other_hosts():
    p = pager(pagination_type="rfc5988")
    with pytest.raises(pg.PageRefused):
        p.advance(FIRST, {}, link(("http://api.example.test/x", "next")), 1)
    with pytest.raises(pg.PageRefused):
        p.advance(FIRST, {}, link(("https://evil.example.test/x", "next")), 1)


def test_rfc5988_a_current_link_that_is_not_a_valid_url_does_not_crash_the_run():
    # A port that is not a number made urlsplit raise ValueError, which failed
    # the run as "an unexpected error". The current link only feeds the repeat
    # check, so a broken one matches nothing; a broken next link is refused.
    p = pager(pagination_type="rfc5988", current_relation="self")
    step = p.advance(FIRST, {}, link(("https://api.example.test:x/", "self"),
                                     ("/v1/records?c=1", "next")), 1)
    assert step == pg.PageRequest("https://api.example.test/v1/records?c=1", [])
    q = pager(pagination_type="rfc5988", current_relation="self")
    with pytest.raises(pg.PageRefused):
        q.advance(FIRST, {}, link(("/v1/records?c=0", "self"),
                                  ("https://api.example.test:x/", "next")), 1)


# ----------------------------------------------------- offset and page

def test_the_first_page_carries_the_paging_parameters():
    assert pg.first_page(parse(pagination_type="offset_limit")).params == [("offset", "1"), ("limit", "50")]
    assert pg.first_page(parse(pagination_type="offset_limit", zero_based_index="1", offset_field="o",
                               limit_field="n", record_limit="5")).params == [("o", "0"), ("n", "5")]
    assert pg.first_page(parse(pagination_type="page_size")).params == [("page", "1"), ("size", "50")]
    assert pg.first_page(parse(pagination_type="rfc5988")) is None
    assert pg.first_page(parse()) is None


def test_offset_limit_advances_by_the_record_limit_until_a_short_page():
    p = pager(pagination_type="offset_limit", record_limit="5", zero_based_index="true")
    assert p.advance(FIRST, {}, [], 5).params == [("offset", "5"), ("limit", "5")]
    assert p.advance(FIRST, {}, [], 5).params == [("offset", "10"), ("limit", "5")]
    step = p.advance(FIRST, {}, [], 2)
    assert isinstance(step, pg.Stop) and not step.warning


def test_offset_limit_stops_at_the_total_record_field():
    p = pager(pagination_type="offset_limit", record_limit="5", total_record_field="meta.total")
    data = {"meta": {"total": 10}}
    assert isinstance(p.advance(FIRST, data, [], 5), pg.PageRequest)   # offsets 1..5 done, 5 < 10
    assert isinstance(p.advance(FIRST, data, [], 5), pg.Stop)          # 10 covered
    q = pager(pagination_type="offset_limit", record_limit="5", total_record_field="total")
    assert isinstance(q.advance(FIRST, {"total": "oops"}, [], 5), pg.PageRequest)


@pytest.mark.parametrize("total", ["Infinity", "-Infinity", "NaN", "1e400"])
def test_a_total_that_is_not_a_finite_number_is_ignored(total):
    # json.loads accepts these; int() of them raised and failed the run.
    data = json.loads('{"total": %s, "pages": %s}' % (total, total))
    p = pager(pagination_type="offset_limit", record_limit="5", total_record_field="total")
    assert isinstance(p.advance(FIRST, data, [], 5), pg.PageRequest)
    q = pager(pagination_type="page_size", record_limit="5", total_page_field="pages")
    assert isinstance(q.advance(FIRST, data, [], 5), pg.PageRequest)


def test_page_size_advances_by_one_and_stops_at_total_pages_or_records():
    p = pager(pagination_type="page_size", record_limit="5", total_page_field="total_pages")
    data = {"total_pages": 3}
    assert p.advance(FIRST, data, [], 5).params == [("page", "2"), ("size", "5")]
    assert p.advance(FIRST, data, [], 5).params == [("page", "3"), ("size", "5")]
    assert isinstance(p.advance(FIRST, data, [], 5), pg.Stop)
    q = pager(pagination_type="page_size", record_limit="5", total_record_field="total",
              starting_page="0")
    assert q.advance(FIRST, {"total": 12}, [], 5).params[0] == ("page", "1")
    assert q.advance(FIRST, {"total": 12}, [], 5).params[0] == ("page", "2")
    assert isinstance(q.advance(FIRST, {"total": 12}, [], 5), pg.Stop)   # 3 pages x 5 >= 12


def test_offset_and_page_respect_page_limit_with_a_warning():
    p = pager(pagination_type="page_size", page_limit="2", record_limit="5")
    assert isinstance(p.advance(FIRST, {}, [], 5), pg.PageRequest)
    step = p.advance(FIRST, {}, [], 5)
    assert step.warning and "page_limit" in step.reason


def test_stop_on_empty_covers_offset_and_page_types():
    for kind in ("offset_limit", "page_size"):
        assert isinstance(pager(pagination_type=kind).advance(FIRST, {}, [], 0), pg.Stop)


def test_stop_reasons_never_hold_a_url_cursor_or_header():
    p = pager(pagination_type="response_body", response_attribute="u", page_limit="1")
    step = p.advance(FIRST, {"u": "https://api.example.test/secret-path?token=s3cr3t"}, [], 1)
    text = step.reason
    for secret in ("secret-path", "s3cr3t", "example.test", "token"):
        assert secret not in text


def test_the_repeat_guard_folds_equivalent_spellings_of_a_url():
    p = pager(pagination_type="response_body", response_attribute="u", first_url=FIRST)
    assert p.advance(FIRST, {"u": "https://API.example.test:443/v1/records?total=12#top"}, [], 1).warning


def test_a_cursor_that_starts_with_a_slash_or_question_mark_is_read_as_a_relative_url():
    # The documented rule: such a cursor cannot be used as a cursor.
    p = pager(pagination_type="response_body", response_attribute="next")
    step = p.advance(FIRST, {"next": "/abc=="}, [], 1)
    assert step == pg.PageRequest("https://api.example.test/abc==", [])


# ------------------------------------------------------ the paging time limit

class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.mark.parametrize("interval,seconds", [
    (1, 600), (199, 600), (200, 600), (201, 603), (300, 900), (1199, 3597), (1200, 3600),
    (1201, 3600), (31536000, 3600)])
def test_the_paging_time_limit_is_three_intervals_between_600_and_3600_seconds(interval, seconds):
    assert pg.paging_time_limit(interval) == seconds


def timed_pager(kind, seconds=600, clock=None, first_url=FIRST, **raw):
    clock = clock or Clock()
    limit = pg.TimeLimit(seconds, clock(), clock)
    return pg.Pager(parse(pagination_type=kind, **raw), first_url, (), time_limit=limit), clock


# One page of each kind that has a next page, to feed to ``advance``.
TIMED = [
    ("response_body", {"response_attribute": "n"}, {"n": "A"}, []),
    ("response_header", {"response_attribute": "X-N"}, {}, [("X-N", "A")]),
    ("rfc5988", {}, {}, [("Link", '</v1/records?page=2>; rel="next"')]),
    ("offset_limit", {"record_limit": "2"}, {}, []),
    ("page_size", {"record_limit": "2"}, {}, []),
]


@pytest.mark.parametrize("kind,raw,data,headers", TIMED)
def test_a_run_stops_with_a_warning_once_the_paging_time_limit_is_reached(kind, raw, data, headers):
    p, clock = timed_pager(kind, **raw)
    clock.now += 599.5
    assert isinstance(p.advance(FIRST, data, headers, 2), pg.PageRequest)
    clock.now += 0.5   # exactly 600 s into the run
    step = p.advance(FIRST, data, headers, 2)
    assert isinstance(step, pg.Stop) and step.warning
    assert step.reason == ("stopped after 2 pages, 600 s into the run (the 600-second paging limit "
                           "per run); the API had more pages, which this run did not collect")


def test_the_message_counts_pages_and_whole_seconds():
    p, clock = timed_pager("response_body", seconds=900, response_attribute="n")
    for number in range(3):
        assert isinstance(p.advance(FIRST, {"n": "c%d" % number}, [], 1), pg.PageRequest)
    clock.now += 1234.9
    step = p.advance(FIRST, {"n": "c9"}, [], 1)
    assert step.warning and step.reason.startswith(
        "stopped after 4 pages, 1234 s into the run (the 900-second paging limit per run);")


def test_the_last_page_after_the_limit_is_not_a_warning():
    p, clock = timed_pager("response_body", response_attribute="n")
    clock.now += 5000
    step = p.advance(FIRST, {"n": ""}, [], 1)
    assert step == pg.Stop("last page reached", False)


def test_page_limit_wins_when_both_limits_are_reached():
    p, clock = timed_pager("response_body", response_attribute="n", page_limit="1")
    clock.now += 5000
    step = p.advance(FIRST, {"n": "A"}, [], 1)
    assert step.warning and step.reason.startswith("stopped after 1 page (page_limit);")


def test_without_a_time_limit_the_clock_is_never_asked():
    p = pager(pagination_type="response_body", response_attribute="n")
    assert isinstance(p.advance(FIRST, {"n": "A"}, [], 1), pg.PageRequest)


def test_the_discover_copy_says_the_same_and_names_no_setting():
    clock = Clock()
    limit = pg.TimeLimit(600, clock(), clock)
    p = pg.Pager(parse(pagination_type="response_body", response_attribute="n"), FIRST, (),
                 url_setting="discover_url", prefix="discover_", time_limit=limit)
    clock.now += 601
    step = p.advance(FIRST, {"n": "A"}, [], 1)
    assert step.warning and "discover_" not in step.reason and "601 s into the run" in step.reason


def test_the_time_limit_message_holds_no_url_or_cursor():
    p, clock = timed_pager("response_body", response_attribute="u")
    clock.now += 700
    step = p.advance(FIRST, {"u": "https://api.example.test/secret-path?token=s3cr3t"}, [], 1)
    for secret in ("secret-path", "s3cr3t", "example.test", "token"):
        assert secret not in step.reason


# ----------------------------------------- a dotted key: a name that holds a dot

ODATA = "@odata.nextLink"


def test_a_dotted_key_holds_the_next_link():
    step = body_pager(response_attribute=ODATA).advance(
        FIRST, {ODATA: "https://%s/v1/records?$skiptoken=1" % HOST_SECRET}, [], 1)
    assert step == pg.PageRequest("https://%s/v1/records?$skiptoken=1" % HOST_SECRET, [])


@pytest.mark.parametrize("data, absent", [({}, True), ({ODATA: None}, False), ({ODATA: ""}, False),
                                          ([{ODATA: "/x"}], True), (None, True)])
def test_without_the_dotted_key_the_page_is_the_last(data, absent):
    assert body_pager(response_attribute=ODATA).advance(FIRST, data, [], 1) \
        == pg.Stop("last page reached", False, absent=absent)


@pytest.mark.parametrize("value", [True, ["x"], {"a": 1}, 1.5, "\ud800"])
def test_a_bad_value_under_a_dotted_key_fails_the_run(value):
    with pytest.raises(pg.PageRefused):
        body_pager(response_attribute=ODATA).advance(FIRST, {ODATA: value}, [], 1)


@pytest.mark.parametrize("target", ["https://elsewhere.example.test/next?k=sk-123",
                                    "http://%s/next?k=sk-123" % HOST_SECRET])
def test_a_next_link_under_a_dotted_key_is_checked_like_any_other(target):
    with pytest.raises(pg.PageRefused) as info:
        body_pager(response_attribute=ODATA).advance(FIRST, {ODATA: target}, [], 1)
    assert "next-page URL was refused" in str(info.value) and "sk-123" not in str(info.value)


def test_a_cursor_under_a_dotted_key_is_named_after_the_last_part_or_next_parameter():
    found = {"page.next": "c2"}
    assert body_pager(response_attribute="page.next").advance(FIRST, found, [], 1) \
        == pg.PageRequest(None, [("next", "c2")])
    assert body_pager(response_attribute="page.next", next_parameter="cursor").advance(FIRST, found, [], 1) \
        == pg.PageRequest(None, [("cursor", "c2")])
    assert body_pager(response_attribute=ODATA).advance(FIRST, {ODATA: "c2"}, [], 1) \
        == pg.PageRequest(None, [("nextLink", "c2")])


def test_a_dotted_key_holds_the_total_record_count():
    p = pager(pagination_type="offset_limit", record_limit="5", total_record_field="meta.@odata.count")
    assert p.advance(FIRST, {"meta": {"@odata.count": 5}}, [], 5) == pg.Stop("last page reached", False)


def test_a_dotted_key_holds_the_total_page_count():
    p = pager(pagination_type="page_size", record_limit="5", total_page_field="page.total")
    assert p.advance(FIRST, {"page.total": 1}, [], 5) == pg.Stop("last page reached", False)


# ------------------------------------------- what the Inputs page says of a stop

MORE = {"n": "c1"}


def stop_of(kind, data=None, headers=(), count=2, prefix="", seconds=None, **raw):
    """The Stop the first page gives, with ``page_limit`` 1 unless the caller says otherwise."""
    raw.setdefault("page_limit", "1")
    clock = Clock()
    limit = pg.TimeLimit(seconds, clock(), clock) if seconds else None
    p = pg.Pager(parse(pagination_type=kind, **raw), FIRST, (), prefix=prefix, time_limit=limit)
    if seconds:
        clock.now += seconds
    step = p.advance(FIRST, data or {}, list(headers), count)
    assert isinstance(step, pg.Stop) and step.warning, step
    return step


@pytest.mark.parametrize("kind,raw,data,headers", TIMED)
def test_a_stop_at_the_page_limit_names_the_setting(kind, raw, data, headers):
    step = stop_of(kind, data, headers, **raw)
    assert step.at == "page_limit"
    assert stop_of(kind, data, headers, prefix="discover_", **raw).at == "discover_page_limit"
    # A next-page value says there is more; a full page with no total may be the last one.
    assert step.certain is (kind not in ("offset_limit", "page_size"))


@pytest.mark.parametrize("kind,raw,data,headers", TIMED)
def test_a_stop_at_the_paging_time_limit_names_it_in_seconds(kind, raw, data, headers):
    step = stop_of(kind, data, headers, seconds=900, page_limit="0", **raw)
    assert step.at == "the 900-second paging limit per run"
    assert step.certain is (kind not in ("offset_limit", "page_size"))


@pytest.mark.parametrize("kind,raw,data,certain", [
    ("offset_limit", {"total_record_field": "total"}, {"total": 5}, True),
    ("offset_limit", {"total_record_field": "total"}, {}, False),
    ("offset_limit", {"total_record_field": "total"}, {"total": "many"}, False),
    ("offset_limit", {}, {"total": 5}, False),
    ("page_size", {"total_record_field": "total"}, {"total": 5}, True),
    ("page_size", {"total_page_field": "pages"}, {"pages": 3}, True),
    ("page_size", {"total_page_field": "pages"}, {}, False),
    ("page_size", {"total_page_field": "pages"}, {"pages": "x"}, False),
    ("page_size", {"total_record_field": "total", "total_page_field": "pages"}, {"total": 5}, True),
    ("page_size", {"total_record_field": "total", "total_page_field": "pages"}, {"pages": 3}, True),
])
def test_a_total_that_shows_more_records_makes_a_counted_stop_certain(kind, raw, data, certain):
    assert stop_of(kind, data, record_limit="2", **raw).certain is certain


def test_the_ceiling_is_named_when_page_limit_is_zero():
    p = body_pager(page_limit="0")
    for number in range(pg.MAX_PAGES_PER_RUN):
        step = p.advance(FIRST, {"meta": {"paging": {"next": "c%d" % number}}}, [], 1)
    assert (step.at, step.certain) == ("the 1000-page ceiling per run", True)


REPEATED = "a repeated next-page value"


def test_a_repeated_cursor_or_url_is_a_stop_that_may_be_the_last_page():
    for first, second in (("A", "A"), ("/v1/records?c=1", "/v1/records?c=1")):
        p = pager(pagination_type="response_body", response_attribute="n")
        assert isinstance(p.advance(FIRST, {"n": first}, [], 1), pg.PageRequest)
        step = p.advance(FIRST, {"n": second}, [], 1)
        assert (step.at, step.certain) == (REPEATED, False)


def test_a_next_link_equal_to_the_current_relation_may_be_the_last_page():
    p = pager(pagination_type="rfc5988", current_relation="self")
    step = p.advance(FIRST, {}, link(("/v1/records?c=0", "self"), ("/v1/records?c=0", "next")), 1)
    assert (step.at, step.certain) == (REPEATED, False)


@pytest.mark.parametrize("kind,raw,data,headers", [
    # A value already requested, named on the page that also reaches the limit: some APIs repeat
    # it on their last page, so the limit must not claim there was more.
    ("response_body", {"response_attribute": "n"}, {"n": "zero"}, []),
    ("response_body", {"response_attribute": "n"}, {"n": "/v1/records?total=12"}, []),
    ("response_header", {"response_attribute": "X-N"}, {}, [("X-N", "zero")]),
    ("rfc5988", {}, {}, [("Link", '</v1/records?total=12>; rel="next"')]),
    ("rfc5988", {"current_relation": "self"}, {},
     [("Link", '</c?x=9>; rel="self", </c?x=9>; rel="next"')]),
])
def test_a_repeat_at_the_page_limit_does_not_claim_there_was_more(kind, raw, data, headers):
    name = {"response_body": "n", "response_header": "X-N"}.get(kind)
    p = pg.Pager(parse(pagination_type=kind, page_limit="1", **raw), FIRST,
                 [(name, "zero")] if name else [])
    step = p.advance(FIRST, data, headers, 1)
    # The limit stays the cause, as in the log line.
    assert (step.at, step.certain, step.warning) == ("page_limit", False, True)


@pytest.mark.parametrize("value", ["http://api.example.test/v1/records?total=13",
                                   "https://elsewhere.test/x", "https://api.example.test:port/x",
                                   "https://[bad/x"])
def test_a_url_that_would_be_refused_still_stops_at_the_page_limit(value):
    # Nothing is requested at the limit, so a bad next URL does not fail the run there, as before.
    step = stop_of("response_body", {"n": value}, response_attribute="n")
    assert step.at == "page_limit" and step.certain


def limit_stop(at="page_limit", certain=True):
    return pg.Stop("r", True, at, certain)


CEILING = "the 1000-page ceiling per run"
TIME = "the 600-second paging limit per run"


@pytest.mark.parametrize("args,expected", [
    ({}, ""),
    ({"stops": [], "total": 3}, ""),
    ({"stops": [limit_stop()]}, "Incomplete: stopped at page_limit"),
    ({"stops": [limit_stop(CEILING)]}, "Incomplete: stopped at the 1000-page ceiling per run"),
    ({"stops": [limit_stop(TIME)]}, "Incomplete: stopped at the 600-second paging limit per run"),
    ({"stops": [limit_stop(REPEATED, False)]},
     "Possibly incomplete: stopped at a repeated next-page value"),
    ({"stops": [limit_stop(certain=False)]}, "Possibly incomplete: stopped at page_limit"),
    ({"discover": limit_stop("discover_page_limit")},
     "Incomplete: discover stopped at discover_page_limit"),
    ({"discover": limit_stop(REPEATED, False), "total": 2},
     "Possibly incomplete: discover stopped at a repeated next-page value"),
    ({"stops": [limit_stop()] * 3, "total": 12},
     "Incomplete: 3 of 12 discovered items stopped at page_limit"),
    ({"stops": [limit_stop()], "total": 1},
     "Incomplete: 1 of 1 discovered item stopped at page_limit"),
    ({"stops": [limit_stop(), limit_stop(TIME), limit_stop()], "total": 3},
     "Incomplete: 3 of 3 discovered items stopped at page_limit or the 600-second paging limit per run"),
    ({"stops": [limit_stop(TIME), limit_stop(), limit_stop(REPEATED, False)], "total": 4},
     "Incomplete: 3 of 4 discovered items stopped at the 600-second paging limit per run, "
     "page_limit or a repeated next-page value"),
    ({"stops": [limit_stop(REPEATED, False), limit_stop(certain=False)], "total": 2},
     "Possibly incomplete: 2 of 2 discovered items stopped at a repeated next-page value or "
     "page_limit"),
    ({"stops": [limit_stop(certain=False)], "total": 2, "discover": limit_stop("discover_page_limit")},
     "Incomplete: discover stopped at discover_page_limit; 1 of 2 discovered items stopped at "
     "page_limit"),
])
def test_what_the_inputs_page_says_of_a_run_that_stopped_early(args, expected):
    assert pg.incomplete_text(**args) == expected


# -- nothing at the next-page attribute on the first response (#521) -----------

def last_page(absent):
    return pg.Stop("last page reached", False, absent=absent)


@pytest.mark.parametrize("data", [
    {}, {"meta": {}}, {"meta": None}, {"meta": {"paging": {}}}, {"meta": {"paging": {"nxt": "c2"}}},
    {"meta": ["paging"]}, [{"meta": {"paging": {"next": "c2"}}}], "meta.paging.next", 7, None,
])
def test_a_first_body_with_nothing_at_the_attribute_says_it_was_absent(data):
    assert body_pager().advance(FIRST, data, [], 1) == last_page(True)


@pytest.mark.parametrize("value", [None, "", "  "])
def test_a_null_or_empty_value_in_the_body_is_not_absent(value):
    data = {"meta": {"paging": {"next": value}}}
    assert body_pager().advance(FIRST, data, [], 1) == last_page(False)


def header_pager():
    return pager(pagination_type="response_header", response_attribute="X-Next")


@pytest.mark.parametrize("headers, absent", [
    ([], True), ([("X-Nxt", "c2")], True), ([("X-Next", "")], False), ([("x-next", "  ")], False),
])
def test_a_first_answer_without_the_header_says_it_was_absent_and_an_empty_header_does_not(headers, absent):
    assert header_pager().advance(FIRST, {}, headers, 1) == last_page(absent)


def test_only_the_first_response_says_the_value_was_absent():
    walk = body_pager()
    walk.advance(FIRST, {"meta": {"paging": {"next": "c2"}}}, [], 1)
    assert walk.advance(FIRST, {}, [], 1) == last_page(False)
    walk = header_pager()
    walk.advance(FIRST, {}, [("X-Next", "c2")], 1)
    assert walk.advance(FIRST, {}, [], 1) == last_page(False)


def test_a_page_ended_by_the_expression_says_nothing_of_the_attribute():
    walk = body_pager(last_page_expression="more == false")
    assert walk.advance(FIRST, {"more": False}, [], 1) == last_page(False)
    assert body_pager(last_page_expression="more == false").advance(FIRST, {"more": True}, [], 1) == last_page(True)


@pytest.mark.parametrize("make", [body_pager, header_pager])
def test_an_empty_page_that_ends_paging_says_nothing_of_the_attribute(make):
    assert make().advance(FIRST, {}, [], 0) == last_page(False)


def test_an_empty_page_that_does_not_end_paging_says_the_value_was_absent():
    assert body_pager(stop_on_empty_results="false").advance(FIRST, {}, [], 0) == last_page(True)


def test_the_first_page_being_the_limit_too_still_says_the_value_was_absent():
    assert body_pager(page_limit="1").advance(FIRST, {}, [], 1) == last_page(True)
