"""Unit tests of the restcollector template and condition language."""
import base64
import json
import os
import re
import time

import pytest

import restcollector_template_core as t

# 2025-12-15T10:00:00Z
EARLIEST = 1765792800
LATEST = 1765793100
CONTEXT = {
    "earliest": EARLIEST, "latest": LATEST,
    "state": {"position": None, "cursor": "abc", "count": 5, "flag": False, "not": 1,
              "text": "false", "more": "false"},
    "data": {"items": [{"id": 7, "name": "a b"}, {"id": 8}], "ok": True, "n": 5, "f": 5.0},
    "morePages": False,
    "moreAvailable": "false",
}


def render(text, context=None):
    return t.parse_template(text).render(CONTEXT if context is None else context)


def refused(text):
    with pytest.raises(t.TemplateError) as info:
        t.parse_template(text)
    return info.value


def test_literal_text_is_unchanged():
    for text in ("", "plain", "a=1&b=2", "https://h/a$b", "price=$5", "$", "$$", "{x}", "{0.__class__} %(x)s",
                 "trailing $"):
        assert render(text) == text
    assert not t.parse_template("plain").has_placeholders


def test_a_doubled_dollar_before_a_brace_is_a_literal_placeholder_start():
    assert render("$${earliest}") == "${earliest}"
    assert render("a $${ b") == "a ${ b"
    assert render("$${earliest} ${earliest}") == "${earliest} %d" % EARLIEST


def test_placeholders_and_whitespace():
    assert render("${earliest}") == str(EARLIEST)
    assert render("${ earliest }") == str(EARLIEST)
    assert render("a=${earliest}&b=${latest}&c=${earliest}") == "a=%d&b=%d&c=%d" % (EARLIEST, LATEST, EARLIEST)
    assert t.parse_template("x${earliest}").has_placeholders


def test_render_of_each_json_type():
    assert render("${state.cursor}") == "abc"
    assert render("${state.count}") == "5"
    assert render("${data.f}") == "5.0"
    assert render("${data.ok}") == "true"
    assert render("${state.flag}") == "false"
    assert render("${state.position}") == ""
    assert render("${data.items.0}") == '{"id":7,"name":"a b"}'
    assert render("${data.items}") == '[{"id":7,"name":"a b"},{"id":8}]'


def test_dotted_paths_with_list_indices_and_missing_parts():
    assert render("${data.items.0.id}") == "7"
    assert render("${data.items.1.id}") == "8"
    assert render("${data.items.1.name}") == ""
    assert render("${data.items.2.id}") == ""
    assert render("${data.items.x}") == ""
    assert render("${data.items.00}") == '{"id":7,"name":"a b"}'
    assert render("${data.n.x}") == ""
    assert render("${nothing.at.all}") == ""
    assert render("${earliest.x}") == ""
    assert t.lookup({"a": [1]}, ("a", "-1")) is None


@pytest.mark.parametrize("text,expected", [
    ("${earliest|epoch}", str(EARLIEST)),
    ("${earliest|epoch_ms}", str(EARLIEST * 1000)),
    ("${earliest|iso8601}", "2025-12-15T10:00:00Z"),
    ("${earliest|strftime('%Y-%m-%d')}", "2025-12-15"),
    ("${earliest|strftime(\"%d/%m/%y %H:%M:%S\")}", "15/12/25 10:00:00"),
    ("${earliest|strftime('%j %I %p %z %Z %%')}", "349 10 AM +0000 UTC %"),
    ("${earliest|strftime('%A %a %B %b')}", "Monday Mon December Dec"),
    ("${earliest|strftime('%f')}", "000000"),
    ("${'1765792800'|iso8601}", "2025-12-15T10:00:00Z"),
    ("${'0'|iso8601}", "1970-01-01T00:00:00Z"),
    ("${'253402300799'|iso8601}", "9999-12-31T23:59:59Z"),
    ("${'a b&c/d'|urlencode}", "a%20b%26c%2Fd"),
    ("${'café'|urlencode}", "caf%C3%A9"),
    ("${'user:pw'|base64}", "dXNlcjpwdw=="),
    ("${'café'|base64}", "Y2Fmw6k="),
    ("${state.position|default('0')}", "0"),
    ("${state.cursor|default('0')}", "abc"),
    ("${state.count|default('0')}", "5"),
    ("${'a b'|urlencode|base64}", "YSUyMGI="),
    ("${earliest|epoch|iso8601}", "2025-12-15T10:00:00Z"),
    ("${state.position|default('a b')|urlencode}", "a%20b"),
])
def test_each_filter(text, expected):
    assert render(text) == expected


@pytest.mark.parametrize("text", [
    "${state.position|iso8601}", "${'abc'|epoch}", "${true|epoch_ms}", "${-1|iso8601}",
    "${'253402300800'|iso8601}", "${'1.5'|epoch}", "${data.items|epoch}", "${''|strftime('%Y')}",
    "${'+5'|epoch}", "${'٥'|epoch}",
])
def test_a_time_filter_on_something_that_is_not_a_time_fails_at_render_with_a_position(text):
    template = t.parse_template(text)
    with pytest.raises(t.TemplateError) as info:
        template.render(CONTEXT)
    assert "needs a time in epoch seconds" in info.value.reason
    assert info.value.position > 2


def test_a_float_time_is_accepted_and_nan_is_not():
    context = {"x": 1765792800.5, "bad": float("nan"), "inf": float("inf")}
    assert render("${x|iso8601}", context) == "2025-12-15T10:00:00Z"
    assert render("${x|epoch_ms}", context) == "1765792800500"
    # 1.001 * 1000 is 1000.9999... in binary; truncating it lost a millisecond.
    assert render("${x|epoch_ms}", {"x": 1.001}) == "1001"
    assert render("${x|epoch_ms}", {"x": 1765792800.123}) == "1765792800123"
    for name in ("bad", "inf"):
        with pytest.raises(t.TemplateError):
            render("${%s|epoch}" % name, context)


@pytest.mark.parametrize("text,expected", [
    ("${if earliest < 1 then 'a'}", ""),
    ("${if earliest > 1 then 'a'}", "a"),
    ("${if earliest < 1 then 'a' else 'b'}", "b"),
    ("${if earliest > 1 then 'a' else 'b'}", "a"),
    ("${if state.position == null then earliest|iso8601}", "2025-12-15T10:00:00Z"),
    ("${if state.position != null then state.position}", ""),
    ("${if state.cursor != null then state.cursor}", "abc"),
    ("${if earliest < 0 then 'x' else ''|default('fallback')}", "fallback"),
    ("${if earliest > 0 then 'x'|urlencode else 'y'}", "x"),
    ("${if (earliest > 0) then 'p'}", "p"),
    ("${if not earliest > 0 then 'p' else 'q'}", "q"),
    ("${if earliest > 0 and latest > 0 then 'both'}", "both"),
    ("${if earliest < 0 or latest > 0 then 'either'}", "either"),
    ("${if earliest < 0 and latest > 0 or earliest > 0 then 'prec'}", "prec"),
    ("${if earliest < 0 and (latest > 0 or earliest > 0) then 'p'  else 'q'}", "q"),
    ("${if not (earliest < 0) and not (latest < 0) then 'n'}", "n"),
    ("${if not not earliest > 0 then 'nn'}", "nn"),
    ("${if morePages === false then 'last'}", "last"),
    ("${if moreAvailable=='false' then 'last'}", "last"),
    ("${if state.not == 1 then 'kw'}", "kw"),
    ("${if 'a}b' == 'a}b' then 'brace}'}", "brace}"),
])
def test_conditional_values(text, expected):
    assert render(text) == expected


def test_the_issue_since_and_stream_position_example():
    first = {"earliest": EARLIEST, "state": {}}
    later = {"earliest": EARLIEST, "state": {"position": "p-42"}}
    since = "${if state.position == null then earliest|iso8601}"
    stream = "${if state.position != null then state.position}"
    assert (render(since, first), render(stream, first)) == ("2025-12-15T10:00:00Z", "")
    assert (render(since, later), render(stream, later)) == ("", "p-42")


def cond(text, context=None):
    return t.parse_condition(text).evaluate(CONTEXT if context is None else context)


@pytest.mark.parametrize("text,expected", [
    ("morePages === false", True),
    ("morePages == false", True),
    ("morePages !== false", False),
    ("morePages != false", False),
    ("moreAvailable=='false'", True),
    ("moreAvailable === 'false'", True),
    ("moreAvailable == false", True),
    ("morePages == 'false'", True),
    ("morePages == 'true'", False),
    ("data.n == '5'", True),
    ("data.n == 5", True),
    ("data.n == 5.0", True),
    ("data.f == 5", True),
    ("data.f == '5'", False),
    ("data.f == '5.0'", True),
    ("data.n != '5'", False),
    ("data.ok == true", True),
    ("data.ok == 1", False),
    ("data.ok == 'true'", True),
    ("data.n == true", False),
    ("state.position == null", True),
    ("state.missing == null", True),
    ("state.position != null", False),
    ("state.position == 'null'", False),
    ("state.position == ''", False),
    ("state.cursor == null", False),
    ("data.items.0.id == 7", True),
    ("data.items.0 == data.items.0", True),
    ("data.items.0 == data.items.1", False),
    ("data.items == 'x'", False),
    ("data.n < 6", True),
    ("data.n <= 5", True),
    ("data.n > 5", False),
    ("data.n >= 5", True),
    ("data.n < data.f", False),
    ("'a' < 'b'", True),
    ("'b' <= 'a'", False),
    ("'b' > 'a'", True),
    ("'a' >= 'a'", True),
    ("1 < 'b'", False),
    ("1 > 'b'", False),
    ("'1' < 2", False),
    ("true < 2", False),
    ("null < 2", False),
    ("state.position < 1", False),
    ("-1 < 0", True),
    ("-1.5 < -1", True),
    ("true == true and false == false", True),
    ("false == true or true == true", True),
    ("not false == true", True),
    ("not (1 == 1 and 2 == 2)", False),
    ("(1 == 2 or 2 == 2) and 3 == 3", True),
    ("1 == 2 or 2 == 2 and 3 == 4", False),
    ("'a\\'b' == \"a'b\"", True),
    ("'a\\\\b' == 'a\\\\b'", True),
    ("  morePages   ==   false  ", True),
])
def test_conditions(text, expected):
    assert cond(text) is expected


def test_conditions_report_their_roots():
    parsed = t.parse_condition("state.a == 1 and (earliest < latest or id != null)")
    assert parsed.roots == {"state", "earliest", "latest", "id"}
    assert parsed.root_uses[0] == ("state", 1)


def test_placeholders_report_their_roots_with_positions():
    parsed = t.parse_template("a=${earliest|iso8601}&b=${if state.x == 1 then token}")
    assert parsed.roots == {"earliest", "state", "token"}
    assert parsed.root_uses == [("earliest", 5), ("state", 30), ("token", 48)]
    assert t.parse_template("${secret:my.key|base64}").root_uses == [("secret", 3)]


def test_paths_with_a_field_after_the_root_are_reported():
    parsed = t.parse_template("${earliest}${latest.x}${if state.a.0 == earliest then id}")
    assert parsed.field_uses == [("latest", 14), ("state", 28)]
    assert t.parse_condition("earliest.y == 1 or x == 2").field_uses == [("earliest", 1)]
    assert t.parse_template("plain").field_uses == []


def test_a_secret_is_resolved_by_the_context_and_never_in_a_condition():
    context = {"secret": lambda name: "S-" + name}
    assert render("${secret:k1|base64}", context) == "Uy1rMQ=="
    with pytest.raises(t.TemplateError):
        render("${secret:k1}", {})
    assert refused("${if secret:k == 'x' then 1}").reason == "a secret cannot be used in a condition"
    assert refused("${if 1 == secret:k then 1}").reason == "a secret cannot be used in a condition"
    with pytest.raises(t.TemplateError):
        t.parse_condition("secret:k == 'x'")
    assert "name is 1 to 128" in refused("${secret:}").reason
    assert "name is 1 to 128" in refused("${secret:" + "a" * 129 + "}").reason
    assert render("${secret:" + "a" * 128 + "}", {"secret": lambda n: "ok"}) == "ok"


class Told:
    """A secret resolver that records each encoding the template reports."""

    def __init__(self):
        self.told = []

    def __call__(self, name):
        return "S-" + name

    def encoded(self, text):
        self.told.append(text)


def b64(text):
    return base64.b64encode(text.encode()).decode()


def told(text, **more):
    resolver = Told()
    out = render(text, dict({"secret": resolver, "token": "tok/1", "password": "pw 1",
                             "username": "alice"}, **more))
    return out, resolver.told


def test_each_encoding_applied_to_a_secret_is_told_to_the_resolver():
    one = b64("S-k")
    assert told("${secret:k|base64}") == (one, [one])
    assert told("${secret:k|base64|base64}") == (b64(one), [one, b64(one)])
    out, got = told("${secret:k|urlencode|json|base64}")
    assert out == b64("S-k") and got == ["S-k", "S-k", b64("S-k")]
    assert told("${secret:k|json|base64|urlencode}")[1] == ["S-k", b64("S-k"), b64("S-k")]


def test_a_token_and_a_password_alone_are_secrets_too():
    assert told("${token|base64}") == (b64("tok/1"), [b64("tok/1")])
    assert told("${password|urlencode|base64}")[1] == ["pw%201", b64("pw%201")]


def test_what_is_not_a_secret_is_not_told():
    for text in ("${state.x|base64}", "${username|base64}", "${'lit'|base64}", "${token.x|base64}",
                 "${earliest|base64}"):
        assert told(text, state={"x": "v"}, earliest=5)[1] == [], text


def test_the_chain_stops_at_a_filter_that_makes_other_text():
    one = b64("S-k")
    assert told('${secret:k|base64|default("x")}')[1] == [one]
    # default leaves a secret that is not empty as it is, so what follows it is still the secret's.
    assert told('${secret:k|default("x")|base64}')[1] == [one]
    blank = Told()
    blank.__class__ = type("Blank", (Told,), {"__call__": lambda self, name: ""})
    assert render('${secret:k|default("x")|base64}', {"secret": blank}) == b64("x") and blank.told == []
    with pytest.raises(t.TemplateError):
        told("${secret:k|epoch}")
    # A secret that is a time: what a time filter makes from it, and any encoding after, is not told.
    timed = Told()
    timed.__class__ = type("Timed", (Told,), {"__call__": lambda self, name: "1700000000"})
    assert render("${secret:k|urlencode|iso8601|base64}", {"secret": timed}) == b64("2023-11-14T22:13:20Z")
    assert timed.told == ["1700000000"]


def test_a_resolver_without_the_hook_renders_as_before():
    assert render("${secret:k|base64|base64}", {"secret": lambda name: "S-" + name}) == b64(b64("S-k"))
    assert render("${token|base64}", {"token": "t1"}) == b64("t1")


# ------------------------------------------------------------ parse errors

@pytest.mark.parametrize("text,position,reason", [
    ("${", 1, "the placeholder is not closed; end it with }"),
    ("abc ${earliest", 5, "the placeholder is not closed; end it with }"),
    ("abc ${earliest|iso8601", 5, "the placeholder is not closed; end it with }"),
    ("${}", 3, "expected a value here"),
    ("${ }", 4, "expected a value here"),
    ("${earliest|}", 12, "unknown filter; the filters are urlencode, base64, json, epoch, epoch_ms, "
                         "iso8601, strftime and default"),
    ("${earliest|nope}", 12, "unknown filter; the filters are urlencode, base64, json, epoch, epoch_ms, "
                             "iso8601, strftime and default"),
    ("${earliest|epoch(1)}", 17, "epoch takes no argument"),
    ("${earliest|strftime}", 20, 'strftime needs a quoted argument, for example strftime("...")'),
    ("${earliest|default}", 19, 'default needs a quoted argument, for example default("...")'),
    ("${earliest|default(5)}", 20, "the argument must be quoted text"),
    ("${earliest|default('a'}", 23, "expected ) after the argument"),
    ("${'abc}", 3, "the quoted text is not closed"),
    ("${'a\\qb'}", 5, "a backslash must be followed by \\, ' or \""),
    ("${'a\\", 5, "a backslash must be followed by \\, ' or \""),
    ("${'a\nb'}", 5, "quoted text must not hold a line break or control character"),
    ("${'a\x00b'}", 5, "quoted text must not hold a line break or control character"),
    ("${earliest.__class__}", 12, "a name must not start with __"),
    ("${__import__}", 3, "a name must not start with __"),
    ("${a.b.__dict__}", 7, "a name must not start with __"),
    ("${earliest.}", 12, "expected a name after the dot"),
    ("${earliest..x}", 12, "expected a name after the dot"),
    ("${if}", 5, "expected a value here"),
    ("${not}", 3, "this word is reserved and cannot be a name"),
    ("${then}", 3, "this word is reserved and cannot be a name"),
    ("${if x == 1 then}", 17, "expected a value here"),
    ("${if x == 1 'a'}", 13, "expected then after the condition"),
    ("${if x then 'a'}", 6, "expected a comparison such as x == null"),
    ("${if x = 1 then 'a'}", 8, "use == to compare"),
    ("${if x == then 'a'}", 11, "this word is reserved and cannot be a name"),
    ("${if (x == 1 then 'a'}", 14, "expected ) to close the bracket"),
    ("${if x == 1 and then 'a'}", 17, "this word is reserved and cannot be a name"),
    ("${if x == 1 then 'a' else}", 26, "expected a value here"),
    ("${if x == 1 then 'a' else 'b' else 'c'}", 31, "expected } to end the placeholder"),
    ("${if x == 1 then if y == 2 then 'a'}", 18, "this word is reserved and cannot be a name"),
    ("${earliest 5}", 12, "expected } to end the placeholder"),
    ("${earliest|iso8601 x}", 20, "expected } to end the placeholder"),
    ("${1.}", 4, "expected } to end the placeholder"),
    ("${-}", 3, "not a valid number"),
    ("${-x}", 3, "not a valid number"),
    ("${\u00e9}", 3, "expected a value here"),
    ("${earliesté}", 11, "expected } to end the placeholder"),
    ("${earliest\n}", 11, "expected } to end the placeholder"),
    ("${earliest\x00}", 11, "expected } to end the placeholder"),
    ("${a $ b}", 5, "expected } to end the placeholder"),
    ("${${earliest}}", 3, "expected a value here"),
    ("${'a' + 'b'}", 7, "expected } to end the placeholder"),
    ("${earliest|strftime('%s')}", 22, None),
    ("${earliest|strftime('%Y %c')}", 25, None),
    ("${earliest|strftime('%-d')}", 22, None),
    ("${earliest|strftime('%e')}", 22, None),
    ("${earliest|strftime('%n')}", 22, None),
    ("${earliest|strftime('%')}", 22, None),
    ("${earliest|strftime('abc%')}", 25, None),
    ("${earliest|strftime('%%%s')}", 24, None),
    ])
def test_parse_errors_have_a_position_and_a_fixed_reason(text, position, reason):
    error = refused(text)
    assert error.position == position
    if reason is not None:
        assert error.reason == reason
    else:
        assert error.reason.startswith("this time directive is not supported")
    assert str(error) == "position %d: %s" % (position, error.reason)


def test_conditions_that_do_not_parse_are_refused():
    for text, position in (("", 1), ("   ", 4), ("x", 1), ("x ==", 5), ("x == 1 y", 8), ("x = 1", 3),
                           ("x == 1 and", 11), ("(x == 1", 8), ("x == 1)", 7), ("not", 4),
                           ("x ! 1", 1), ("x === ", 7)):
        with pytest.raises(t.TemplateError) as info:
            t.parse_condition(text)
        assert info.value.position == position, text


def test_nothing_in_an_error_repeats_the_text():
    marker = "marker7c1e"
    for text in ("${earliest|%s}" % marker, "${earliest.%s.__x}" % marker,
                 "${'%s}" % marker, "${if %s then 1}" % marker, "${%s = 1}" % marker,
                 "${earliest|default(%s)}" % marker, "${'%s'|iso8601}" % marker):
        try:
            render(text)
        except t.TemplateError as error:
            assert marker not in str(error)
        else:
            raise AssertionError(text)


def test_a_single_equals_is_refused_in_a_condition_only_where_a_comparison_is_expected():
    assert refused("${if state.x = 1 then 'a'}").reason == "use == to compare"
    assert refused("${if state.x == 1 and state.y = 2 then 'a'}").reason == "use == to compare"


# ------------------------------------------------------------------ bounds

def timed(function):
    """Run ``function`` within 1 s of CPU time and return the TemplateError it raised, or None."""
    # CPU time, not the clock: a busy host makes a test wait for a core.
    began = time.process_time()
    try:
        function()
    except t.TemplateError as error:
        result = error
    else:
        result = None
    assert time.process_time() - began < 1
    return result


def test_deep_nesting_is_refused_not_a_recursion_error():
    for text in ("${if " + "(" * 10000 + "x == 1" + ")" * 10000 + " then 1}",
                 "${if " + "not " * 10000 + "x == 1 then 1}",
                 "(" * 10000, "not " * 10000 + "x == 1"):
        error = timed(lambda: t.parse_template(text) if text.startswith("${")
                      else t.parse_condition(text))
        assert error is not None


def test_thirty_two_levels_are_allowed_and_thirty_three_are_not():
    def nested(levels):
        return "${if " + "(" * levels + "1 == 1" + ")" * levels + " then 'y'}"
    assert render(nested(32)) == "y"
    assert "nested more than 32 levels" in timed(lambda: t.parse_template(nested(33))).reason
    assert "nested more than 32 levels" in timed(
        lambda: t.parse_template("${if " + "not " * 33 + "1 == 1 then 'y'}")).reason


def test_a_placeholder_is_at_most_4096_characters():
    ok = "${if " + " or ".join(["1 == 2"] * 60) + " then 'y'}"
    assert len(ok) < 4096
    assert render(ok) == ""
    long_placeholder = "${'" + "a" * 4096 + "'}"
    error = timed(lambda: t.parse_template(long_placeholder))
    assert error.position == 1 and "longer than 4096" in error.reason
    exact = "${'" + "a" * (4096 - 5) + "'}"
    assert len(exact) == 4096
    assert render(exact) == "a" * 4091
    assert timed(lambda: t.parse_template("${earliest" + " " * 5000 + "}")) is not None
    assert timed(lambda: t.parse_condition("1 == 1" + " " * 5000)) is not None


def test_a_placeholder_holds_at_most_256_nodes():
    # Each comparison is three nodes: itself and two operands.
    def many(count):
        return "${if " + " and ".join(["1 == 1"] * count) + " then 'y'}"
    assert render(many(60)) == "y"
    assert "too many parts" in timed(lambda: t.parse_template(many(90))).reason
    assert "too many parts" in timed(lambda: t.parse_template("${earliest" + "|urlencode" * 300 + "}")).reason
    assert render("${earliest" + "|urlencode" * 100 + "}") == str(EARLIEST)


def test_a_text_holds_at_most_256_placeholders():
    assert render("${earliest}" * 256) == str(EARLIEST) * 256
    error = timed(lambda: t.parse_template("${earliest}" * 257))
    assert error.position == 256 * 11 + 1 and "more than 256 placeholders" in error.reason


def test_a_hostile_condition_is_bounded():
    assert timed(lambda: t.parse_condition("1 == 1 and " * 100000 + "1 == 1")) is not None
    assert timed(lambda: t.parse_condition("x" * 100000)) is not None


def test_an_unclosed_string_at_the_end_of_a_long_text_is_refused_quickly():
    error = timed(lambda: t.parse_template("${'" + "a" * 8192))
    assert error is not None and "longer than 4096" in error.reason
    error = timed(lambda: t.parse_template("${'" + "a" * 3000))
    assert error.reason == "the quoted text is not closed"


def test_numbers_are_bounded():
    assert refused("${" + "9" * 33 + "}").reason == "the number is longer than 32 characters"
    assert render("${" + "9" * 32 + "}") == "9" * 32
    assert render("${-12.50}") == "-12.5"
    assert render("${007}") == "7"


@pytest.mark.parametrize("text", [
    "${'{0.__class__}'}", "${'%(x)s'}", "${'%s %d'}", "${'{earliest}'}", "${'${earliest}'}",
])
def test_format_string_tricks_are_text(text):
    expected = text[3:-2]
    assert render(text) == expected


def test_a_format_string_in_the_context_is_never_formatted():
    context = {"x": "{0.__class__} %(x)s %s ${earliest} {x.__init__}"}
    assert render("${x}", context) == context["x"]
    assert render("${x|urlencode|base64}", context)
    assert render("a${x}b", context) == "a" + context["x"] + "b"


def test_paths_never_reach_python_attributes():
    class Hostile:
        def __getattr__(self, name):
            raise AssertionError("an attribute was read: " + name)

        def __getitem__(self, key):
            raise AssertionError("an item was read")

    context = {"obj": Hostile(), "d": {"a": 1}, "s": "text", "n": 5, "l": [1, 2]}
    for text in ("${obj.x}", "${obj.0}", "${s.upper}", "${s.0}", "${n.real}", "${l.append}", "${d.keys}",
                 "${l.-1}", "${d.a.real}", "${l.0.real}"):
        assert render(text, context) == ""
    assert render("${l.0}", context) == "1"


def test_a_bool_is_not_a_number_anywhere():
    context = {"yes": True, "one": 1, "zero": 0, "no": False}
    assert not t.equal(True, 1) and not t.equal(1, True) and not t.equal(False, 0)
    assert not cond("yes == one", context) and not cond("no == zero", context)
    assert cond("yes != one", context)
    assert not cond("yes > no", context) and not cond("yes >= 0", context)
    assert not t.equal({"a": True}, {"a": 1})
    assert t.equal({"a": [1, 2], "b": None}, {"b": None, "a": [1, 2]})
    assert not t.equal([1], {"a": 1})


# ----------------------------------------------------------- source rules

def test_the_module_never_hands_text_to_the_interpreter():
    source = open(t.__file__, encoding="utf-8").read()
    # Docstrings and comments may name what is avoided; code may not use it.
    code = re.sub(r'"""[\s\S]*?"""', "", source)
    code = "\n".join(line.split("#", 1)[0] for line in code.splitlines())
    for forbidden in (r"\beval\(", r"\bexec\(", r"(?<!re\.)\bcompile\(", r"literal_eval", r"getattr",
                      r"setattr", r"__import__", r"\.format\(", r"\bimport ast\b", r"\bglobals\(",
                      r"\blocals\(", r"\bvars\(", r"\bopen\(", r"\bos\b", r"\bsubprocess\b"):
        assert not re.search(forbidden, code), forbidden


def test_the_module_imports_only_the_standard_library_and_no_splunklib():
    source = open(t.__file__, encoding="utf-8").read()
    imports = set(re.findall(r"^(?:import|from) (\w+)", source, re.M))
    assert imports <= {"base64", "datetime", "json", "math", "re", "urllib"}
    assert os.path.basename(t.__file__) == "restcollector_template_core.py"


def test_a_chain_of_growing_filters_is_bounded():
    # Each base64 is a third longer than its input: 200 of them on one
    # character would need about 10^25 characters and exhausted memory.
    template = t.parse_template("${'x'" + "|base64" * 200 + "}")
    error = timed(lambda: template.render(CONTEXT))
    assert error is not None and "longer than 65536 characters after this filter" in error.reason
    assert error.position > 5
    big = t.parse_template("${data.big|urlencode}")
    error = timed(lambda: big.render({"data": {"big": "\u00e9" * 20000}}))
    assert error is not None and "after this filter" in error.reason
    assert len(render("${'x'" + "|base64" * 30 + "}")) < 65536


# ------------------------------------------------------------ the json filter

@pytest.mark.parametrize("value,escaped", [
    ('a"b', 'a\\"b'),
    ("a\\b", "a\\\\b"),
    ('"\\', '\\"\\\\'),
    ("line\nbreak\ttab\rcr", "line\\nbreak\\ttab\\rcr"),
    ("\x00\x1f\x08\x0c", "\\u0000\\u001f\\b\\f"),
    ("caf\u00e9 \u2028 \U0001f600", "caf\u00e9 \u2028 \U0001f600"),
    ("\ud800", "\\ud800"),
    ("a/b</script>", "a/b</script>"),
    ("", ""),
])
def test_json_escapes_a_value_for_the_inside_of_a_json_string(value, escaped):
    text = render("${data.v|json}", {"data": {"v": value}})
    assert text == escaped
    # The point of the filter: what it makes is always valid JSON that reads back as the value.
    body = render('{"p":"${data.v|json}"}', {"data": {"v": value}})
    assert json.loads(body.encode("utf-8"))["p"] == value


def test_the_issue_example_is_valid_json_now():
    assert render('{"p":"${password|json}"}', {"password": 'a"b'}) == '{"p":"a\\"b"}'


@pytest.mark.parametrize("value,expected", [
    (None, ""), (True, "true"), (5, "5"), (1.5, "1.5"),
    ({"a": "x\"y"}, '{\\"a\\":\\"x\\\\\\"y\\"}'),
])
def test_json_escapes_the_text_a_placeholder_would_give(value, expected):
    assert render("${data.v|json}", {"data": {"v": value}}) == expected


def test_json_chains_with_other_filters_and_a_secret():
    assert render("${data.v|default('x\"y')|json}", {"data": {"v": ""}}) == 'x\\"y'
    assert render("${data.v|json|base64}", {"data": {"v": 'a"'}}) == base64.b64encode(b'a\\"').decode()
    context = {"secret": lambda name: 'p"w\\' if name == "k" else None}
    assert render('{"k":"${secret:k|json}"}', context) == '{"k":"p\\"w\\\\"}'


def test_json_takes_no_argument():
    error = timed(lambda: t.parse_template("${data.v|json('x')}"))
    assert error is not None and error.reason == "json takes no argument"


def test_json_output_is_bounded_like_every_filter():
    # One control character becomes six, so a value under the limit can pass it.
    big = t.parse_template("${data.big|json}")
    error = timed(lambda: big.render({"data": {"big": "\x01" * 20000}}))
    assert error is not None and "longer than 65536 characters after this filter" in error.reason


UNPAIRED = "the value is not valid text (it holds an unpaired surrogate) and cannot be sent"


@pytest.mark.parametrize("text,position", [
    ("ab${data.v}", 5),
    ("${ data.v }", 4),
    ("${data.v|urlencode}", 10),
    ("${data.v|default('x')|base64}", 23),
    ("${data.o}", 3),
])
def test_a_lone_surrogate_from_a_response_is_refused_by_position(text, position):
    # JSON can spell "\ud800"; UTF-8 cannot carry it, and unchecked it failed
    # the request with "an unexpected error occurred (UnicodeEncodeError)".
    error = timed(lambda: t.parse_template(text).render({"data": {"v": "a\ud800", "o": {"k": "\udfff"}}}))
    assert error is not None and (error.position, error.reason) == (position, UNPAIRED)
    assert "ud800" not in str(error)


def test_json_spells_out_a_lone_surrogate_so_it_can_be_sent():
    text = render('{"v":"${data.v|json}"}', {"data": {"v": "a\ud800"}})
    assert text.encode("utf-8") == b'{"v":"a\\ud800"}'
    assert render("${data.v|json|urlencode}", {"data": {"v": "\ud800"}}) == "%5Cud800"


@pytest.mark.parametrize("text", ["${secret}", "${secret.x}", "a ${secret|urlencode} b"])
def test_a_secret_without_a_name_is_refused_when_parsed(text):
    with pytest.raises(t.TemplateError) as info:
        t.parse_template(text)
    assert "${secret:<name>}" in info.value.reason


@pytest.mark.parametrize("text, expected", [
    ("secret == 'a'", True), ("secret.done == true", False), ("secret == null", False),
])
def test_secret_is_an_ordinary_body_field_in_a_standalone_condition(text, expected):
    # last_page_expression is evaluated on the response body, where a field
    # called secret is just a field: refusing it broke a saved collector.
    body = {"secret": "a", "more": True}
    assert t.parse_condition(text).evaluate(body) is expected


def test_a_secret_without_a_name_is_refused_in_a_template_condition():
    with pytest.raises(t.TemplateError) as info:
        t.parse_template("${if secret == 'a' then 'x'}")
    assert "${secret:<name>}" in info.value.reason


# ----------------------------------------- a dotted key: a name that holds a dot


@pytest.mark.parametrize("value, path, wanted", [
    ({"@odata.nextLink": "u"}, "@odata.nextLink", "u"),
    ({"meta": {"@odata.count": 3}}, "meta.@odata.count", 3),
    ({"r.s": [{"x.y": 1}]}, "r.s.0.x.y", 1),
    ([{"a.b": 1}], "0.a.b", 1),
    ({"a.b.c": 1}, "a.b.c", 1),
    # A choice that leads nowhere is left and the next one tried.
    ({"a.b": {}, "a": {"b.c": 1}}, "a.b.c", 1),
    # The longest name first.
    ({"a.b": {"c": 1}, "a": {"b.c": 2}}, "a.b.c", 1),
    ({"@odata": None, "@odata.nextLink": "u"}, "@odata.nextLink", "u"),
    ({"a.b": None}, "a.b", None),
    # Read level by level, a value is used even when a key with the whole name is there too.
    ({"a": {"b": 1}, "a.b": 2}, "a.b", 1),
    ({"a": {"b": None}, "a.b": 2}, "a.b", None),
    ({"a": [5], "a.0": 6}, "a.0", 5),
])
def test_read_path_finds_a_value_level_by_level_and_then_under_a_dotted_key(value, path, wanted):
    assert t.read_path(value, path) == wanted
    assert t.lookup_path(value, path) == wanted


@pytest.mark.parametrize("value, path", [
    ([1, 2], "a.b"), ("a.b", "a.b"), (5, "a.b"), (None, "a.b"), (None, "a"),
    ({"a.b": 1}, "a.c"), ({"a.b": 1}, "a"), ({"a.b": 1}, "a.b.c"),
    # A position is one part: no joined name picks a list element.
    ([1, 2], "0.1"), ({"a": ["x", "y"]}, "a.1.0"), ({"a": [1]}, "a.5.b"),
    ({"a": [1]}, "a." + "9" * 4000), ({"a": [1]}, "a.-1"), ({"a": [1]}, "a.\u0661"),
    ({}, "a\ud800.b"),
])
def test_read_path_says_when_a_dotted_key_and_the_levels_give_nothing(value, path):
    assert t.read_path(value, path) is t.MISSING
    assert t.lookup_path(value, path) is None


class _Counted(dict):
    """A dict that counts the keys a read asks it for."""

    asked = []

    def get(self, key, default=None):
        _Counted.asked.append(key)
        return dict.get(self, key, default)


def _every_split(count):
    """A tree where every way of joining ``count`` parts into names leads somewhere, and only the
    way that keeps the parts apart, except for the last two, reaches a value: a full search."""
    parts = ["p%d" % n for n in range(count)]

    def build(start, apart):
        node = _Counted()
        for size in range(1, count - start):
            node[".".join(parts[start:start + size])] = build(start + size, apart and size == 1)
        if apart and start == count - 2:
            node[".".join(parts[start:])] = "found"
        return node

    return build(0, True), ".".join(parts)


def test_read_path_asks_for_at_most_1024_dotted_key_candidates():
    assert t.MAX_PATH_TRIES == 1024
    tree, path = _every_split(10)  # 1023 names in all: the whole search fits
    _Counted.asked = []
    assert t.read_path(tree, path) == "found"
    assert 900 < len(_Counted.asked) <= t.MAX_PATH_TRIES
    tree, path = _every_split(11)  # 2047: cut off before the value is reached
    _Counted.asked = []
    assert t.read_path(tree, path) is t.MISSING
    assert len(_Counted.asked) == t.MAX_PATH_TRIES


def test_a_dotted_key_found_early_is_found_whatever_the_size_of_the_tree():
    tree, path = _every_split(11)
    tree[path] = "whole"
    assert t.read_path(tree, path) == "whole"


def test_templates_and_conditions_do_not_see_a_dotted_key():
    assert t.lookup({"a.b": 1}, ("a", "b")) is None
    assert render("x=${data.a.b}", {"data": {"a.b": 1}}) == "x="
    assert t.parse_condition("a.b == null").evaluate({"a.b": 1}) is True
