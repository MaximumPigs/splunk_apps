"""Unit tests of the test run's rules: what a request may say, and what an answer may show.

These test new code, so none of them failed first against an older version; the leak sweep in
test_restcollector_testrun.py was run against a redactor that does nothing to see it bite.
"""
import base64
import itertools
import json
import time
import tracemalloc
import urllib.parse

import pytest

import restcollector_auth_core as auth_core
import restcollector_collectorscore as collectorscore
import restcollector_core as core
import restcollector_testruncore as tc
from restcollector_statecore import RequestError

MASK = tc.MASK


def redactor(*secrets):
    found = auth_core.Redactor(min_length=1)
    for secret in secrets:
        found.add(secret)
    return found


NONE = redactor()


# ------------------------------------------------------------- headers

def test_only_the_allow_list_shows_a_value_whatever_the_case():
    pairs = [("Accept", "a/b"), ("CONTENT-LENGTH", "12"), ("content-type", "text/x"),
             ("User-Agent", "ua"), ("Host", "h"), ("Authorization", "Bearer x"),
             ("X-Request-Id", "r1"), ("Cookie", "k=v")]
    shown, cut = tc.mask_headers(pairs, frozenset(), NONE)
    values = {h["name"]: h["value"] for h in shown}
    assert values == {"Accept": "a/b", "CONTENT-LENGTH": "12", "content-type": "text/x",
                      "User-Agent": "ua", "Host": "h", "Authorization": MASK,
                      "X-Request-Id": MASK, "Cookie": MASK}
    assert cut is False


def test_safe_headers_add_a_name_ignoring_case():
    shown, _ = tc.mask_headers([("X-Request-Id", "r1"), ("Cookie", "k")], core.parse_safe_headers("x-request-ID"),
                               NONE)
    assert [h["value"] for h in shown] == ["r1", MASK]


def test_a_secret_inside_an_allowed_header_is_still_hidden():
    shown, _ = tc.mask_headers([("User-Agent", "agent-hunter22-x")], frozenset(), redactor("hunter22"))
    assert shown == [{"name": "User-Agent", "value": "agent-" + MASK + "-x"}]


def test_safe_headers_cannot_unhide_a_header_that_holds_a_secret_value():
    shown, _ = tc.mask_headers([("X-Api-Key", "hunter22")], core.parse_safe_headers("X-Api-Key"),
                               redactor("hunter22"))
    assert shown == [{"name": "X-Api-Key", "value": MASK}]


def test_more_than_fifty_headers_show_fifty_and_say_so():
    pairs = [("X-%d" % n, "v") for n in range(60)]
    shown, cut = tc.mask_headers(pairs, frozenset(), NONE)
    assert len(shown) == tc.MAX_HEADERS_SHOWN and cut is True


def test_a_header_name_with_a_control_character_is_made_printable():
    shown, _ = tc.mask_headers([("X-\x00\n", "v")], frozenset(), NONE)
    assert shown[0]["name"] == "X-??"


@pytest.mark.parametrize("raw,expected", [
    (None, frozenset()), ("", frozenset()), ("  ", frozenset()),
    ("X-Trace", frozenset({"x-trace"})), ("X-Trace , Retry-After", frozenset({"x-trace", "retry-after"})),
])
def test_safe_headers_good(raw, expected):
    assert core.parse_safe_headers(raw) == expected


@pytest.mark.parametrize("raw", ["X-Trace,", ",X", "X Trace", "a,,b", "a:b", "\u00e9", "\ud800",
                                 ",".join("h%d" % n for n in range(51))])
def test_safe_headers_bad(raw):
    with pytest.raises(core.SettingError) as error:
        core.parse_safe_headers(raw)
    assert error.value.setting == "safe_headers"


# -------------------------------------------------------------- bodies

def test_json_fields_with_a_sensitive_name_are_hidden_at_any_depth_and_in_lists():
    body = json.dumps({"auth": {"Client_Secret": "s1"}, "items": [{"access_token": "t1"}],
                       "apiKey": "k1", "AUTHORIZATION": "a1", "passwd": "p1", "api-key": "k2",
                       "next_token": "n1", "name": "kept"})
    shown = json.loads(tc.mask_text(body, NONE))
    assert shown == {"auth": {"Client_Secret": MASK}, "items": [{"access_token": MASK}],
                     "apiKey": MASK, "AUTHORIZATION": MASK, "passwd": MASK, "api-key": MASK,
                     "next_token": MASK, "name": "kept"}


def test_a_sensitive_field_holding_an_object_is_hidden_whole():
    shown = json.loads(tc.mask_text('{"token": {"a": 1, "b": [2]}, "x": 1}', NONE))
    assert shown == {"token": MASK, "x": 1}


def test_a_form_body_hides_the_value_of_a_sensitive_name_and_keeps_the_rest_as_it_was():
    shown = tc.mask_text("username=u&password=p%26q&grant=a+b", NONE, "application/x-www-form-urlencoded")
    assert shown == "username=u&password=" + MASK + "&grant=a+b"
    # Without a content type, text that has the form of a form is read as one.
    assert tc.mask_text("client_secret=abc&x=1", NONE) == "client_secret=" + MASK + "&x=1"


def test_a_form_name_is_read_decoded():
    assert tc.mask_text("pass%77ord=1&a=2", NONE, "application/x-www-form-urlencoded") == \
        "pass%77ord=" + MASK + "&a=2"


def test_json_that_is_nearly_json_is_still_masked_by_name():
    shown = tc.mask_text('{"user": "u", "password": "p", }', NONE)
    assert "p" not in shown.replace("password", "").replace('"u"', "").replace("user", "")
    assert '"password": "%s"' % MASK in shown


@pytest.mark.parametrize("text, shown", [
    ("<login><user>u</user><password>p1</password></login>",
     "<login><user>u</user><password>%s</password></login>" % MASK),
    ('<s:Envelope><ns:Access_Token kind="x">t1</ns:Access_Token ></s:Envelope>',
     '<s:Envelope><ns:Access_Token kind="x">%s</ns:Access_Token ></s:Envelope>' % MASK),
    ("password: hunter 2\nuser: u", "password: %s\nuser: u" % MASK),
    ("Authorization: Bearer abc def", "Authorization: %s" % MASK),
    ("{'client_secret': 'c1', 'name': 'n'}", "{'client_secret': '%s', 'name': 'n'}" % MASK),
    ("user=bob token=abc ip=1", "user=bob token=%s ip=1" % MASK),
    ('<a apikey="k1">x</a>', '<a apikey="%s">x</a>' % MASK),
    ("time: 12:30, next_url: https://h/x", "time: 12:30, next_url: https://h/x"),
])
def test_plain_text_and_xml_hide_the_value_of_a_sensitive_name(text, shown):
    assert tc.mask_text(text, NONE, "text/plain") == shown


@pytest.mark.parametrize("separator", list(",;&}]<>"))
@pytest.mark.parametrize("written, shown", [
    # Where the value begins with one, the mask takes the space before it too.
    ("password: %sSEC1", "password:" + MASK),
    ("password=%sSEC1", "password=" + MASK),
    ("password: SEC1%sSEC2", "password: " + MASK),
    ("password=SEC1%sSEC2", "password=" + MASK),
    # With a space the text cannot be taken for a form, which the rows above can.
    ("got password=%sSEC1", "got password=" + MASK),
    ("got password=SEC1%sSEC2", "got password=" + MASK),
    ("user: bob\npassword: %sSEC1\nid: 5", "user: bob\npassword:" + MASK + "\nid: 5"),
    ("user=bob password=SEC1%sSEC2 id=5", "user=bob password=" + MASK + " id=5"),
])
def test_a_value_that_begins_with_or_holds_a_separator_is_hidden_whole(separator, written, shown):
    assert tc.mask_text(written % separator, NONE, "text/plain") == shown


@pytest.mark.parametrize("text, shown", [
    # The next field stays readable, however its name is written.
    ("{password: abc, user: x}", "{password: %s, user: x}"),
    ("password=abc;user=bob", "password=%s;user=bob"),
    ("password=abc&user=bob", "password=%s&user=bob"),
    ("token=a&amp;user=b", "token=%s&amp;user=b"),
    ("token=a&#38;user=b", "token=%s&#38;user=b"),
    ("token=a&#x26;user=b", "token=%s&#x26;user=b"),
    ('password: abc, "user": "x"', 'password: %s, "user": "x"'),
    ("password: abc, 'user': 'x'", "password: %s, 'user': 'x'"),
    ('{"password": abc, "user": "x"}', '{"password": %s, "user": "x"}'),
    ("password: , user: x", "password:%s, user: x"),
    ("got password=&user=bob", "got password=&user=bob"),
    # So do closing tags, line breaks of HTML and brackets opened before the name.
    ("<b>password: abc</b>", "<b>password: %s</b>"),
    ("<b>password: abc</b >", "<b>password: %s</b >"),
    ("password: abc<br>user: bob", "password: %s<br>user: bob"),
    ("password: abc<BR />user: bob", "password: %s<BR />user: bob"),
    ("[password: ab] logged in", "[password: %s] logged in"),
    ("{password: abc}", "{password: %s}"),
    ("{password: abc}.", "{password: %s}."),
    ("{x {password: abc}}, b", "{x {password: %s}}, b"),
    ("x {password=abc} y", "x {password=%s} y"),
    ("<r password=ab>x</r>", "<r password=%s>x</r>"),
    ("<p>password: ab</p>", "<p>password: %s</p>"),
    ("[{password: abc},{password: d&f}]", "[{password: %s},{password: %s}]"),
    ("<n><![CDATA[password: a]b]]></n>", "<n><![CDATA[password: %s]]></n>"),
    ("{password: a}b, user: x}", "{password: %s, user: x}"),
    # A bracket that none before the name opened is part of the value; so is one that was closed again.
    ("password: ab} cd", "password: %s"),
    ("password: ab] cd", "password: %s"),
    ("[1] password: ab] cd", "[1] password: %s"),
    ("<a> password=x>yz", "<a> password=%s"),
    ("if a < b password=x>yz", "if a < b password=%s"),
    ("<a <b> password=x>yz", "<a <b> password=%s"),
    # An opening tag may be part of a password, and so may a remark not be told from one.
    ("password: abc<b>def", "password: %s"),
    ("password: abc, see the guide", "password: %s"),
    ("password: abc; then more\nid: 5", "password: %s\nid: 5"),
    # A password that reads as another field cannot be told from two fields.
    ("password: ab&user=cd", "password: %s&user=cd"),
    ("password: ab,user: cd", "password: %s,user: cd"),
    # A quote that is never closed does not make a quoted value.
    ('got password="ab&cd', 'got password="%s'),
    ("got password='ab;cd", "got password='%s"),
    # A name is read in any case, and with a letter whose small form is an ASCII one (the Kelvin sign).
    ("X-API-Key: &ab", "X-API-Key:%s"),
    ("to\u212aen: ab&cd", "to\u212aen: %s"),
])
def test_a_separator_ends_a_value_only_before_what_is_clearly_something_else(text, shown):
    assert tc.mask_text(text, NONE, "text/plain") == shown.replace("%s", MASK)


def test_text_behind_the_last_sensitive_name_is_not_searched_for_pairs_again(monkeypatch):
    # That second search nearly doubled the time of some hostile texts. Counted, not timed: a host can be busy.
    searched = []

    class Counted:
        def __init__(self, pattern):
            self.pattern = pattern

        def search(self, text, at):
            searched.append(text[at:])
            return self.pattern.search(text, at)

        def match(self, text, at):
            return self.pattern.match(text, at)
    # No name here is written with a space, so the text is read once, by the patterns for one word.
    one_word = tc._FIRST_READING.one_word
    counted = {field: Counted(getattr(one_word, field)) for field in ("pair_or_none", "name")}
    monkeypatch.setattr(tc, "_FIRST_READING", tc._FIRST_READING._replace(one_word=one_word._replace(**counted)))
    assert tc.mask_text("id: 5\nname: x", NONE, "text/plain") == "id: 5\nname: x"
    assert searched == []
    shown = tc.mask_text("id: 5\ntoken: a&b\nname: x\nuser: y", NONE, "text/plain")
    assert shown == "id: 5\ntoken: %s\nname: x\nuser: y" % MASK
    assert searched and all("token" in text for text in searched)


@pytest.mark.parametrize("text, reads", [
    # Nothing in it could be the field a value stands in.
    ('"token":"' * 3, 0),
    # Nothing in the text is written otherwise for the second reading, so there is none.
    ('{"name":"password","value":"x', 2),
])
def test_a_text_is_not_read_for_json_pairs_more_often_than_it_needs(monkeypatch, text, reads):
    # Three readings doubled the time of some hostile texts. Counted, not timed, as above.
    read, real = [], tc._pair_object_spans

    def counted(given, cut=True):
        read.append(given)
        return real(given, cut)
    monkeypatch.setattr(tc, "_pair_object_spans", counted)
    tc.mask_text(text, NONE, "text/plain")
    assert len(read) == reads


@pytest.mark.parametrize("text, reads", [
    # Once, and once more for a name written with a space.
    ('<p name="password" value="x"/>', 1), ('<p name="API key" value="x"/>', 2),
    # Nearly JSON, and with an escape: then also as what it stands for.
    ('{<p name="password" value="x"/>', 1), ('<p name="password" value="x"/>\\d', 2),
])
def test_a_text_is_not_read_for_pairs_in_tags_more_often_than_it_needs(monkeypatch, text, reads):
    # Counted, not timed, as above. Only readings of the whole text: its strings are read as texts of their own.
    read, real = [], tc._tagged_spans

    def counted(given):
        read.append(given)
        return real(given)
    monkeypatch.setattr(tc, "_tagged_spans", counted)
    assert 'value="%s"/>' % MASK in tc.mask_text(text, NONE, "text/plain")
    assert len([given for given in read if len(given) >= len(text) - 1]) == reads


@pytest.mark.parametrize("name", ["password", "pass&#119;ord", "API key", "API&#32;key"])
@pytest.mark.parametrize("escape", ["", "\\n", "\\u0041"])
def test_a_pair_in_a_tag_of_one_json_string_alone_is_hidden_with_an_escape_in_it_or_without(name, escape):
    text = "\"<p name='%s' value='%s'/>%s\"" % (name, "Zq", escape)
    assert tc.mask_text(text, NONE) == text.replace("Zq", MASK)


def test_nearly_json_hides_a_list_of_tokens_whole():
    shown = tc.mask_text('{"tokens":["SEC1","SEC2"],"id":5}\n{"id":6}', NONE, "application/json")
    assert shown == '{"tokens":%s,"id":5}\n{"id":6}' % MASK


def test_a_declared_form_and_a_link_still_end_a_value_at_a_raw_separator():
    form = "application/x-www-form-urlencoded"
    assert tc.mask_text("a=1&password=Zq;xY&b=2", NONE, form) == "a=1&password=%s;xY&b=2" % MASK
    assert tc.mask_text("password=&xY", NONE, form) == "password=%s&xY" % MASK
    assert tc.mask_url("https://h.example/p?password=Zq;xY", NONE) == "https://h.example/p?password=%s;xY" % MASK
    assert tc.mask_text('{"next": "/i?password=Zq&xY"}', NONE, "application/json") == \
        '{"next": "/i?password=%s&xY"}' % MASK


@pytest.mark.parametrize("text", ['"token":"' * 200000, "<token>" * 200000, "token='" * 200000,
                                  "a:" * 500000, "token" + " " * 1000000 + "x", "token: x, " * 200000,
                                  # What may end a value, over and over behind one name.
                                  "password: " + ",a" * 500000, "password: " + "}a" * 500000,
                                  "password: " + "[}" * 500000, "{password: " + "}" * 1000000 + "x",
                                  "password: " + ",'\"" * 300000, "password: " + "</a" * 300000,
                                  "password: ,a" + " " * 1000000, "password: </a" + " " * 1000000,
                                  # And over and over behind many names.
                                  "{password=a}b " * 70000, "password=, " * 100000,
                                  # Text behind a value in quotes, and a tag of a ">" in an attribute.
                                  'password: "a"b ' * 27000, 'password => "a"b ' * 24000,
                                  '<r a=">" password="a">' * 18000], ids=range(19))
def test_masking_hostile_text_takes_linear_time(text):
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    tc.mask_text(text, NONE, "text/plain")
    assert time.process_time() - started < 10


def test_a_query_parameter_after_a_semicolon_is_masked_too():
    assert tc.mask_url("https://h.example/p?a=1;token=t1&b=2", NONE) == \
        "https://h.example/p?a=1;token=%s&b=2" % MASK


def test_text_that_is_not_structured_keeps_its_words_and_loses_its_secrets():
    assert tc.mask_text("hello hunter22 world", redactor("hunter22")) == "hello %s world" % MASK


def test_bytes_that_are_not_text_are_not_shown():
    assert tc.mask_body(b"\xff\xfe\x00", "", NONE) == "(3 bytes that are not text)"
    assert tc.mask_body(None, "", NONE) is None


def test_a_lone_surrogate_in_json_does_not_raise_and_cannot_break_the_answer():
    shown = tc.mask_text('{"a": "\\ud800", "token": "x"}', NONE)
    shown.encode("utf-8")
    assert json.loads(shown)["token"] == MASK


def test_nesting_too_deep_to_walk_is_hidden_not_shown():
    deep = '{"token": "leak", "a": ' + "[" * 100000 + "]" * 100000 + "}"
    assert tc.mask_text(deep, NONE) == tc.HIDDEN_DEPTH


def test_a_megabyte_body_is_handled():
    body = json.dumps({"items": ["x" * 100] * 10000, "secret": "s"})
    assert json.loads(tc.mask_text(body, NONE))["secret"] == MASK


# ----------------------------------------------- links held in values and bodies

@pytest.mark.parametrize("value, shown", [
    ("https://h/x?access_token=abc", "https://h/x?access_token=%s"),
    ("https://h/x?page=2&access_token=abc&sort=name", "https://h/x?page=2&access_token=%s&sort=name"),
    ("/items?page=2&access_token=abc", "/items?page=2&access_token=%s"),
    ("items?token=abc#top", "items?token=%s#top"),
    ("https://h/cb#access_token=abc&state=1", "https://h/cb#access_token=%s&state=1"),
    ("access_token=abc&page=2", "access_token=%s&page=2"),
    ("a.b[token]=abc", "a.b[token]=%s"),
    ("/p;jsessionid=1;token=abc", "/p;jsessionid=1;token=%s"),
    ("?Access-Token=abc", "?Access-Token=%s"),
    ("?access%5Ftoken=abc", "?access%5Ftoken=%s"),
    ("?access%255Ftoken=abc", "?access%255Ftoken=%s"),
    ("?api%255Fkey=abc", "?api%255Fkey=%s"),
    # A value is hidden whole, however it is made up; what follows it stays readable.
    ("?token=ab%26cd&page=2", "?token=%s&page=2"),
    ("?token=ab?cd&page=2", "?token=%s&page=2"),
    ("?token=ab/cd&page=2", "?token=%s&page=2"),
    ("?token=ab=cd&page=2", "?token=%s&page=2"),
    ("?token=ab,cd&page=2", "?token=%s&page=2"),
    ("?token=ab'cd&page=2", "?token=%s&page=2"),
    # An apostrophe ends a value only where it closes a quoted string.
    ("'/x?token=abc'", "'/x?token=%s'"),
    ("{'u': '/x?token=abc'}", "{'u': '/x?token=%s'}"),
    ("['/x?token=abc']", "['/x?token=%s']"),
    # A literal = after an encoded one (base64 padding) is part of the value, not the end of a name.
    ("?next=%3Ftoken%3DYWJj==", "?next=%3Ftoken%3D%s"),
    ("/x\\u003ftoken\\u003dYWJj==", "/x\\u003ftoken\\u003d%s"),
    # A harmless parameter whose value is itself a link does not swallow the one inside it.
    ("?url=https://h/y?token=abc", "?url=https://h/y?token=%s"),
    # Percent-encoded inside another parameter, once or twice.
    ("?next=https%3A%2F%2Fh%2Fx%3Faccess_token%3Dabc%26page%3D2",
     "?next=https%3A%2F%2Fh%2Fx%3Faccess_token%3D********%26page%3D2"),
    ("https%3a%2f%2fh%2fx%3ftoken%3dabc%23top", "https%3a%2f%2fh%2fx%3ftoken%3d********%23top"),
    ("?next=%253Ftoken%253Dab%252526cd%2526page%253D2", "?next=%253Ftoken%253D********%2526page%253D2"),
    ("?next=%3Ftoken%3Dab%2526cd%26page%3D2", "?next=%3Ftoken%3D********%26page%3D2"),
    ("?a=1%3Btoken%3Dabc%3Bb%3D2", "?a=1%3Btoken%3D********%3Bb%3D2"),
    # A link in a link in a parameter: a parameter of the one around it ends the value too.
    ("?next=%3Fu%3D%253Ftoken%253Dabc%26page%3D2", "?next=%3Fu%3D%253Ftoken%253D********%26page%3D2"),
    # A bracket that closes what the link stands in stays; one inside the value does not end it.
    ("[next](/x?token=abc) and (/x?token=a)b)", "[next](/x?token=%s) and (/x?token=%s)"),
])
def test_a_link_in_a_json_value_hides_the_value_of_a_sensitive_parameter(value, shown):
    shown = shown.replace("%s", MASK)
    body = json.dumps({"a": [{"next": value}], "n": 1, "none": None})
    assert json.loads(tc.mask_text(body, NONE)) == {"a": [{"next": shown}], "n": 1, "none": None}
    assert json.loads(tc.mask_text(json.dumps([[value]]), NONE)) == [[shown]]


@pytest.mark.parametrize("text, shown", [
    # XML and HTML: attributes in both quotes, &amp; between parameters, numeric references.
    ('<a href="https://h/x?page=1&amp;token=abc">n</a>', '<a href="https://h/x?page=1&amp;token=%s">n</a>'),
    ("<a href='/x?token=abc'>n</a>", "<a href='/x?token=%s'>n</a>"),
    ("<a href='/x?token=abc' rel='next'/>", "<a href='/x?token=%s' rel='next'/>"),
    ("<a href='/x?token=abc'/>", "<a href='/x?token=%s'/>"),
    ('<a href="/x?p=1&#38;token=abc">n</a>', '<a href="/x?p=1&#38;token=%s">n</a>'),
    ('<a href="/x?token=abc&amp;p=1">n</a>', '<a href="/x?token=%s&amp;p=1">n</a>'),
    ("<r>\n<next>https://h/x?token=abc,def</next>\n</r>", "<r>\n<next>https://h/x?token=%s</next>\n</r>"),
    # An escaper that writes = and / as character references: the value is still hidden whole.
    ('<a href="/x?token&#x3D;abc&amp;p&#x3D;1">n</a>', '<a href="/x?token&#x3D;%s&amp;p&#x3D;1">n</a>'),
    ('<a href="/x?token=ab&#x2F;cd&#43;e&#61;&amp;p=1">n</a>', '<a href="/x?token=%s&amp;p=1">n</a>'),
    ("<next><![CDATA[/x?p=1&token=abc]]></next> <id>5</id>",
     "<next><![CDATA[/x?p=1&token=%s]]></next> <id>5</id>"),
    # XML without a space has the look of a form: what follows the link is still shown.
    ("<r><next>/x?token=abc&amp;p=1</next><id>5</id></r>", "<r><next>/x?token=%s&amp;p=1</next><id>5</id></r>"),
    # Plain text: a harmless name in front of the link does not protect it.
    ("next_url: https://h/x?access_token=abc", "next_url: https://h/x?access_token=%s"),
    ("see /items?token=abc&page=2 now", "see /items?token=%s&page=2 now"),
    # JSON that is not quite JSON, and one object a line, with their escapes.
    ('{"next": "https:\\/\\/h\\/x?token=abc",}', '{"next": "https:\\/\\/h\\/x?token=%s",}'),
    ('{"next": "/x?p=1\\u0026token=abc\\u0026q=2",}', '{"next": "/x?p=1\\u0026token=%s\\u0026q=2",}'),
    ('{"next": "/x\\u003ftoken\\u003Dabc"}\n{"a": 1}', '{"next": "/x\\u003ftoken\\u003D%s"}\n{"a": 1}'),
    ('{\\"next\\": \\"https://h/x?token=abc\\"}', '{\\"next\\": \\"https://h/x?token=%s\\"}'),
    # A quoted value in a link keeps its opening quote.
    ("href: /x?token='abc' end", "href: /x?token='%s' end"),
])
def test_a_link_in_xml_or_plain_text_hides_the_value_of_a_sensitive_parameter(text, shown):
    assert tc.mask_text(text, NONE, "text/plain") == shown.replace("%s", MASK)


@pytest.mark.parametrize("text, shown", [
    # The = of the link gave this the look of a form, and the element that of a part of a name.
    ("<r><password>abc</password><next>/x?page=1</next></r>",
     "<r><password>%s</password><next>/x?page=1</next></r>"),
    ("token:YWJjZA==", "token:%s"),
    ("<r><token><![CDATA[abc]]></token></r>", "<r><token>%s</token></r>"),
    ("<token><![CDATA[a=b]]></token>", "<token>%s</token>"),
    # A name in angle brackets that nothing closes is no XML, and its value was hidden before.
    ("<token>=abc", "<token>=%s"),
    ("<api_token>=#abc&page=2", "<api_token>=%s&page=2"),
    # A line break before it does not make it XML.
    ("\n<token>=abc&page=2", "\n<token>=%s&page=2"),
    # A link in angle brackets keeps the one that closes it.
    ('</x?token=abc>;rel="next"', '</x?token=%s>;rel="next"'),
    ('<https://h/x?page=2&token=abc>;rel="next"', '<https://h/x?page=2&token=%s>;rel="next"'),
])
def test_a_text_that_only_looks_like_a_form_hides_its_sensitive_fields(text, shown):
    assert tc.mask_text(text, NONE) == shown.replace("%s", MASK)


@pytest.mark.parametrize("text, shown", [
    # Cut at its & as a form is, the end of the secret would show.
    ('password="SEC1&y=SEC2"', "password=%s"),
    ('password="SEC1&SEC2"', "password=%s"),
    ("<a>token='SEC1&y=SEC2'", "<a>token=%s"),
    ("p=1&password='SEC1;y=SEC2'&z=9", "p=1&password=%s&z=9"),
    ('password="SEC1\\"&y=SEC2"&z=9', "password=%s&z=9"),
    # Names that no key of loose text can have, also when nothing after the & looks like a field.
    ('p=1&a[token]="SEC1&y=SEC2"&z=9', "p=1&a[token]=%s&z=9"),
    ("p=1&pass%77ord='&SEC1&SEC2'&z=9", "p=1&pass%77ord=%s&z=9"),
    ('https://h/x?token="SEC1&y=SEC2"&z=9', "https://h/x?token=%s&z=9"),
    # After a colon, holding a field whose own value would take the closing quote.
    ('password:"a=1&y=SEC2&token=b"', "password:%s"),
    # The quoted value holds the only =, and what follows its closing quote is still hidden.
    ('token:"="SEC1', "token:%s"),
    ('token:"=">SEC1&z=9', "token:%s&z=9"),
    # A harmless quoted value does not take the sensitive field after it, nor a hidden one the next.
    ('note="a&token="SEC1&y=SEC2"&z=9', 'note="a&token=%s&z=9'),
    ('password="SEC1&token="SEC2"&z="9"', 'password=%s&z="9"'),
    # A field that starts inside a hidden value does not hide the harmless one after it.
    ("password=\"SEC1&token='SEC2\"&y='3'&z=9", "password=%s&y='3'&z=9"),
    # With a space it is no form: what follows the closing quote is still shown.
    ('password="SEC1 &SEC2",id=5', 'password="%s",id=5'),
    # A quote that nothing closes ends nothing: the fields are those of a form.
    ('token="SEC1&page=2', "token=%s&page=2"),
])
def test_a_quoted_secret_that_holds_separators_is_hidden_whole(text, shown):
    assert tc.mask_text(text, NONE) == shown.replace("%s", MASK)


@pytest.mark.parametrize("text, shown", [
    ('next_url: /x?token="SEC1&y=SEC2 c" end', 'next_url: /x?token="%s" end'),
    ('next_url: /x?token="/SEC1"&p=1', 'next_url: /x?token="%s"&p=1'),
    ('{"u": "/x?token=\\"SEC1\\"&p=1",}', '{"u": "/x?token=\\"%s\\"&p=1",}'),
    # The quote after an empty value closes the string the link stands in.
    ('<a href="/x?token=" id="a">n</a>', '<a href="/x?token=" id="a">n</a>'),
    ('<a href="/x?token="/><b id="a"/>', '<a href="/x?token="/><b id="a"/>'),
    ('{"u": "/x?token=", "v": "a",}', '{"u": "/x?token=", "v": "a",}'),
])
def test_a_link_whose_sensitive_value_is_in_double_quotes_hides_it(text, shown):
    shown = shown.replace("%s", MASK)
    assert tc.mask_text(text, NONE, "text/plain") == shown
    assert json.loads(tc.mask_text(json.dumps({"v": text}), NONE)) == {"v": shown}


@pytest.mark.parametrize("text, shown", [
    # Text straight behind the closing quote is part of the password: after "=" to the next space, after ":" to
    # the end of the line.
    ('got password="Zq81"xYv9 id=5', 'got password="%s id=5'),
    ("password: 'Zq81'xYv9", "password: '%s"),
    ('password: "Zq81"xYv9 id=5', 'password: "%s'),
    ('password: ""xYv9', 'password: "%s'),
    ('password="Zq81""xYv9" id=5', 'password="%s" id=5'),
    ('password="Zq81"xY"v9" id=5', 'password="%s" id=5'),
    ('password="Zq81",xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81";xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81"&xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81"}xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81"]xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81"<xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81">xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81".xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81":xYv9 id=5', 'password="%s id=5'),
    ('password="Zq81"\ud800xYv9 id=5', 'password="%s id=5'),
    ('password => "Zq81"xYv9 id=5', 'password =%s'),
    ('"password" => \'Zq81\'xYv9, "user" => "bob"', '"password" =%s, "user" => "bob"'),
    ('Error: password: "Zq81"xYv9', 'Error: password: "%s'),
    ('password: "Zq81"xYv9, user: x', 'password: "%s, user: x'),
    ('<b>password: "Zq81"xYv9</b>', '<b>password: "%s</b>'),
    ('GET /x?token="Zq81"xYv9&b=2 HTTP', 'GET /x?token="%s&b=2 HTTP'),
    ('GET /x?a=1&token="Zq81"xYv9#top HTTP', 'GET /x?a=1&token="%s#top HTTP'),
    ('{"password":"Zq81"xYv9","user":"bob"}', '{"password":"%s","user":"bob"}'),
    ('<r password="Zq81"xYv9 id="5"/>', '<r password="%s id="5"/>'),
    ('<r password="Zq81"x> ok', '<r password="%s> ok'),
    # A parameter of a link too, whatever stands there and in either quotes.
    ('GET /x?token="Zq81""xYv9"&b=2 HTTP', 'GET /x?token="%s"&b=2 HTTP'),
    ('GET /x?token="Zq81"xY"v9"&b=2 HTTP', 'GET /x?token="%s"&b=2 HTTP'),
    ('GET /x?token=""xYv9&b=2 HTTP', 'GET /x?token="%s&b=2 HTTP'),
    ('GET /x?token="Zq<81"xYv9&b=2 HTTP', 'GET /x?token="%s&b=2 HTTP'),
    ('GET /x?token="Zq81"&xYv9 HTTP', 'GET /x?token="%s HTTP'),
    ('GET /x?token="Zq81"x,y=v9&b=2 HTTP', 'GET /x?token="%s&b=2 HTTP'),
    ('GET /x?token="Zq81"x&#47;Yv9&b=2 HTTP', 'GET /x?token="%s&b=2 HTTP'),
    ("GET /x?token='Zq81'>xYv9&b=2 HTTP", "GET /x?token='%s&b=2 HTTP"),
    ("see https://h/x?token='Zq81';xYv9", "see https://h/x?token='%s"),
    ('<a href=/x?token="Zq81"xYv9>ok then</a>', '<a href=/x?token="%s>ok then</a>'),
    # The last quote is the end of another value here, and hidden with it.
    ('see ?token="Zq81"x/?token=\'c\'Yv9" ok', 'see ?token="%s ok'),
    # A tag that begins within the quotes is part of the password: its end is not that of a tag the name stands in.
    ('got token="<input value="">xYv9" ok', 'got token="%s" ok'),
    ('got password: "Zq81<b x="">xYv9', 'got password: "%s'),
    ("password='<b x=''>Zq81</b>' id=5", "password='%s</b>' id=5"),
    ('token="<br clear=""/>xYv9" ok', 'token="%s" ok'),
    ('got password="Zq81<b x=">xYv9 id=5', 'got password="%s id=5'),
    ("got password='Zq81<b x='/>xYv9 id=5", "got password='%s id=5"),
    ('GET /x?token="Zq81<b x=">xYv9 HTTP', 'GET /x?token="%s HTTP'),
    ('<i a="1"> got token="<input value="">xYv9" ok', '<i a="1"> got token="%s" ok'),
    ("<i a='1>2'> got password='Zq81<b x=''>xYv9 id=5", "<i a='1>2'> got password='%s id=5"),
])
def test_text_straight_behind_the_closing_quote_of_a_password_is_hidden_with_it(text, shown):
    shown = shown.replace("%s", MASK)
    assert tc.mask_text(text, NONE, "text/plain") == shown
    assert json.loads(tc.mask_text(json.dumps({"v": text}), NONE)) == {"v": shown}


@pytest.mark.parametrize("text, shown", [
    # What ends a value in quotes: it is clearly not the rest of the password, and stays readable.
    ('x password="ab" cd', 'x password="%s" cd'),
    ('x password="ab"\nuser: bob', 'x password="%s"\nuser: bob'),
    ('x password: "ab"\r\nnext', 'x password: "%s"\r\nnext'),
    ('x [{password="ab"}] ok', 'x [{password="%s"}] ok'),
    ('x password="ab", id=5', 'x password="%s", id=5'),
    ('x password="ab",id=5', 'x password="%s",id=5'),
    ('x password="ab";id=5', 'x password="%s";id=5'),
    ('x password="ab",\'cd\' id=5', 'x password="%s",\'cd\' id=5'),
    ('x password="ab"&"cd" id=5', 'x password="%s"&"cd" id=5'),
    ('x password="ab"& more', 'x password="%s"& more'),
    ('x password="ab"|user="x"', 'x password="%s"|user="x"'),
    ('x password="ab". Next', 'x password="%s". Next'),
    ('x password="ab": 5', 'x password="%s": 5'),
    ('x password="ab") ok', 'x password="%s") ok'),
    ('x password="ab"/ ok', 'x password="%s"/ ok'),
    ('x password="ab"user="x"', 'x password="%s"user="x"'),
    ('x {"password":"ab""user":"bob",}', 'x {"password":"%s""user":"bob",}'),
    ("x password='ab''user': 5", "x password='%s''user': 5"),
    ('x \'password="ab"\' was wrong', 'x \'password="%s"\' was wrong'),
    ('x {"password":"ab"}{"user":"bob"}', 'x {"password":"%s"}{"user":"bob"}'),
    ('<r password="ab"/> ok', '<r password="%s"/> ok'),
    ('<r password="ab">ok</r>', '<r password="%s">ok</r>'),
    ('<r a="1>2" password="ab"/>ok', '<r a="1>2" password="%s"/>ok'),
    ('<r a="1>2" password="ab">ok</r>', '<r a="1>2" password="%s">ok</r>'),
    ('<?x token="ab"?><b>ok</b>', '<?x token="%s"?><b>ok</b>'),
    ('<?x a="1>2" token="ab"?><b>ok</b>', '<?x a="1>2" token="%s"?><b>ok</b>'),
    ('x <![CDATA[password="ab"]]><b>ok</b>', 'x <![CDATA[password="%s"]]><b>ok</b>'),
    ('<p>password: "ab"<br>user: bob</p>', '<p>password: "%s"<br>user: bob</p>'),
    ('<p>password: "ab"</p>', '<p>password: "%s"</p>'),
    ('x xmlns:token="ab"cd', 'x xmlns:token="ab"cd'),
    ('x /y?token="ab"&b=2 HTTP', 'x /y?token="%s"&b=2 HTTP'),
    ('x /y?token="ab". Next', 'x /y?token="%s". Next'),
    ('x /y?token="ab"&amp;b=2 HTTP', 'x /y?token="%s"&amp;b=2 HTTP'),
    ('see https://h/y?token="" ok', 'see https://h/y?token="" ok'),
    ('see https://h/y?token=\\"ab\\"&b=2 ok', 'see https://h/y?token=\\"%s\\"&b=2 ok'),
    ('x /y?token="ab"#top HTTP', 'x /y?token="%s"#top HTTP'),
    ('<a href=\'/y?token="ab"\'>ok</a>', '<a href=\'/y?token="%s"\'>ok</a>'),
    ('<r a="1>2" b=\'/y?token="ab"\'>ok</r>', '<r a="1>2" b=\'/y?token="%s"\'>ok</r>'),
    ('<r a="1>2" b=\'password="ab"\'>ok</r>', '<r a="1>2" b=\'password="%s"\'>ok</r>'),
    # The quote closes the attribute the link stands in: the parameter is empty.
    ('<a href="/y?token=">ok</a><b id="c">ok</b>', '<a href="/y?token=">ok</a><b id="c">ok</b>'),
    ('<a href="/y?token="/>ok<b id="c">ok</b>', '<a href="/y?token="/>ok<b id="c">ok</b>'),
])
def test_what_clearly_follows_a_password_in_quotes_stays_readable(text, shown):
    assert tc.mask_text(text, NONE, "text/plain") == shown.replace("%s", MASK)


@pytest.mark.parametrize("text, shown", [
    ('<r a="1>2" password="ab">ok</r>', '<r a="1>2" password="%s">ok</r>'),
    ('<r a="1>2" b=\'password="ab"\'>ok</r>', '<r a="1>2" b=\'password="%s"\'>ok</r>'),
    # Two tags end at that ">": the one the name stands in counts, not only the one within the quotes.
    ('<r a="1>2" password="ab<b x=">ok</r>', '<r a="1>2" password="%s">ok</r>'),
])
def test_the_end_of_the_tag_a_password_stands_in_ends_it_in_a_json_string_too(text, shown):
    shown = shown.replace("%s", MASK)
    assert tc.mask_text(text, NONE, "text/plain") == shown
    assert json.loads(tc.mask_text(json.dumps({"v": text}), NONE)) == {"v": shown}


@pytest.mark.parametrize("around", [
    "got password=%s id=5", "a\npassword: %s\nid: 5", "password => %s id=5", '"password" => %s, "user" => "bob"',
    "Error: password: %s", '{"password":%s,"user":"x",}', "{'password': %s, 'user': 'x',}", "<b>password: %s</b>",
    "GET /x?a=1&token=%s&b=2 HTTP", "GET /x?token=%s HTTP", "see https://h/x?token=%s"])
def test_no_mark_behind_the_closing_quote_shows_the_rest_of_a_password(around):
    # Each mark in each place: a mark that ends a value in one of them only would show the rest of it there.
    for quote in "\"'":
        for behind in ["%s"] + [mark + "%s" for mark in ",;&}]<>.:"] + [quote + "%s" + quote, "xY" + quote + "%s" + quote]:
            text = around % (quote + "Zq81" + quote + behind % "xYv9")
            for shown in (tc.mask_text(text, NONE, "text/plain"), tc.mask_text(json.dumps({"v": text}), NONE)):
                assert "Zq81" not in shown and "xYv9" not in shown, (text, shown)


def test_a_password_in_quotes_behind_one_with_text_behind_it_is_hidden_too():
    # The search for names goes on behind the closing quote, not behind the text hidden with it.
    shown = tc.mask_text('x password=\'x\'password: "SEC1 SEC2"', NONE, "text/plain")
    assert "SEC" not in shown, shown


@pytest.mark.parametrize("text", ['see ?token="a"b/password="c"Zq81#xYv9 z', 'see ?token="a"b/password:"c"Zq81 xYv9'])
def test_a_password_behind_a_link_goes_on_past_where_the_link_ends(text):
    # Where the link's value ends is kept for the next link, and is no end for a pair of another kind.
    shown = tc.mask_text(text, NONE, "text/plain")
    assert "Zq81" not in shown and "xYv9" not in shown, shown


def test_a_link_within_the_quotes_of_an_earlier_one_that_ends_there_is_still_looked_at():
    # The first value ends at its closing quote, so nothing is hidden for the links within it.
    text = "&#47;&password='Zq81#token=\\\"&amp;&token=\\\"#<a href=\\\"&xYv9'#token=\\\"ab"
    shown = json.loads(tc.mask_text(json.dumps({"m": text}), NONE))["m"]
    assert "Zq81" not in shown and "xYv9" not in shown, shown


def test_a_link_within_what_is_hidden_behind_an_earlier_one_is_not_looked_at_again(monkeypatch):
    # Counted, not timed: hostile text of nothing but such links took longer for each of them.
    looked, real = [], tc._quoted_stop

    def counted(text, end, *rest, **more):
        if len(text) > 100:
            looked.append(end)
        return real(text, end, *rest, **more)
    monkeypatch.setattr(tc, "_quoted_stop", counted)
    assert tc.mask_text("see " + '?token="a"b' * 50, NONE, "text/plain") == 'see ?token="%s' % MASK
    assert len(looked) == 1, looked


def test_the_tags_of_a_text_are_looked_through_once_however_many_passwords_stand_in_them(monkeypatch):
    # Counted, not timed: once a password would be a time that grows with the square of the text.
    looked, real = [], tc._tag_areas

    def counted(text):
        looked.append(text)
        return real(text)
    monkeypatch.setattr(tc, "_tag_areas", counted)
    counts = []
    for tags in (2, 50):
        del looked[:]
        tc.mask_text('<r a=">" password="a">' * tags, NONE, "text/plain")
        counts.append(len(looked))
    assert counts[0] == counts[1] > 0, counts
    # And not once more for a value in quotes with no end of a tag behind it.
    counts = []
    for value in ('ab', '"ab"'):
        del looked[:]
        tc.mask_text("see password=%s ok" % value, NONE, "text/plain")
        counts.append(len(looked))
    assert counts[0] == counts[1], counts


@pytest.mark.parametrize("text, shown", [
    ('password: "a"b ' * 50, 'password: "%s'),
    ('see ' + '?token="a"b' * 50, 'see ?token="%s'),
    # A "#" ends the value of each: what lies behind it is still looked through once.
    ('see ' + '?token="a"b#' * 50, 'see ' + '?token="%s#' * 50),
])
def test_a_line_of_passwords_with_text_behind_them_is_looked_through_once(monkeypatch, text, shown):
    # Each of them ends at the end of the line: looking for it from each would read the line once a password.
    looked = []
    real = tc._value_stop

    def counted(text, start, *rest):
        # The line itself: what stands between two of its quotes is also read, as a short text of its own.
        if len(text) > 100:
            looked.append(start)
        return real(text, start, *rest)
    monkeypatch.setattr(tc, "_value_stop", counted)
    assert tc.mask_text(text, NONE, "text/plain") == shown.replace("%s", MASK)
    assert len(looked) == 1, looked


@pytest.mark.parametrize("text, shown", [
    # A "<" is the usual reason to write a CDATA section at all.
    ("<r><password><![CDATA[p<w1]]></password></r>", "<r><password>%s</password></r>"),
    ("<password><![CDATA[p</password>w1]]></password><id>5</id>", "<password>%s</password><id>5</id>"),
    # On its own line, as many writers put it.
    ("<r>\n <password>\n <![CDATA[pw1]]>\n </password>\n <id>5</id>\n</r>",
     "<r>\n <password>%s</password>\n <id>5</id>\n</r>"),
    # Several sections (how a "]]>" is written), with text before, between and after them.
    ("<password><![CDATA[pw]]]]><![CDATA[>w1]]></password>", "<password>%s</password>"),
    ("<password>pw<![CDATA[<w1]]>pw<![CDATA[w1]]>pw</password>", "<password>%s</password>"),
    ('<s:password a="1"><![CDATA[p<w1]]></s:password >', '<s:password a="1">%s</s:password >'),
    # One sensitive element after another, and one inside a section of an element that never closes.
    ("<token><![CDATA[p<w1]]></token><token><![CDATA[<pw1]]></token>", "<token>%s</token><token>%s</token>"),
    ("<token><![CDATA[<token>pw1</token> x]]><y>", "<token>%s"),
    ("<token><![CDATA[<x/><token><![CDATA[p<w1]]></token>", "<token>%s</token>"),
    # The value of a harmless element, and an empty one, stay as they are.
    ("<name><![CDATA[a<b]]></name><token></token>", "<name><![CDATA[a<b]]></name><token></token>"),
    # Only the element's own closing tag ends it: the second of these has none.
    ("<token>5<b/></token><token><![CDATA[6]]></b>", "<token>%s</token><token>%s"),
    # A section that is never closed hides to the end of the text, the closing tag it may hold
    # included: that tag is text of the section, and the answer may have been cut off.
    ("<password><![CDATA[pw1</password><id>5</id>", "<password>%s"),
    ("<password><![CDATA[pw1]]</password><name><![CDATA[x]]></name>", "<password>%s"),
    ("<password><![CDATA[p<w1</b></password><id>5</id>", "<password>%s"),
    ("<password><![CDATA[p<w1]]</password><name><![CDATA[x]]></name>", "<password>%s"),
    ("<password><![CDATA[pw]]]]><![CDATA[>w1</password><id>5</id>", "<password>%s"),
    ("<token><![CDATA[p<w1</token><id>5</id></token>", "<token>%s"),
    # Closed sections beside an element are no fault.
    ("<token><![CDATA[6]]><b/>7</token>", "<token>%s</token>"),
])
def test_a_sensitive_element_is_hidden_whole_however_its_cdata_is_written(text, shown):
    shown = shown.replace("%s", MASK)
    result = tc.public_result([], [text], 1, [], [], True, "ok", 1, 2, NONE, frozenset())
    assert result["records"][0]["text"] == shown
    exchange = tc.Exchange("collect_url", None, 1, 0, "POST", "https://h.example/x",
                           [("Content-Type", "text/xml")], text.encode())
    assert tc.public_exchange(exchange, frozenset(), NONE)["request"]["body"] == shown


def record_and_request_body(text):
    """``text`` as the two places that read XML elements show it: a sample record and a request body."""
    result = tc.public_result([], [text], 1, [], [], True, "ok", 1, 2, NONE, frozenset())
    exchange = tc.Exchange("collect_url", None, 1, 0, "POST", "https://h.example/x",
                           [("Content-Type", "text/xml")], text.encode())
    return [result["records"][0]["text"], tc.public_exchange(exchange, frozenset(), NONE)["request"]["body"]]


@pytest.mark.parametrize("text, shown", [
    # Other elements, their attributes and all: as a JSON field of such a name is hidden.
    ("<token><value>SEC1</value></token>", "<token>%s</token>"),
    ("<r><user>bob</user><token><value>SEC1</value></token><id>5</id></r>",
     "<r><user>bob</user><token>%s</token><id>5</id></r>"),
    ("<r>\n <password>\n  <a>SEC1</a>\n  <b>SEC2</b>\n </password>\n <id>5</id>\n</r>",
     "<r>\n <password>%s</password>\n <id>5</id>\n</r>"),
    ('<token><v k="SEC1">SEC2</v><w k="SEC3"/></token>', "<token>%s</token>"),
    ("<tokens><t>SEC1</t><t>SEC2</t></tokens><id>5</id>", "<tokens>%s</tokens><id>5</id>"),
    ("<secret><password>SEC1</password><user>SEC2</user></secret><id>5</id>", "<secret>%s</secret><id>5</id>"),
    ("<password>abc<id>5</id></password>", "<password>%s</password>"),
    ('<s:Token a="1"><s:v>SEC1</s:v></s:Token ><id>5</id>', '<s:Token a="1">%s</s:Token ><id>5</id>'),
    # An element of the same name inside it: hidden up to its own closing tag, not the first.
    ("<password>a<password>b</password>SEC1</password><id>5</id>", "<password>%s</password><id>5</id>"),
    ('<token><token a="x/>y">1</token>SEC1</token><id>5</id>', "<token>%s</token><id>5</id>"),
    ("<token><token/>SEC1</token><id>5</id>", "<token>%s</token><id>5</id>"),
    ('<token><token a="1>2" />SEC1</token><id>5</id>', "<token>%s</token><id>5</id>"),
    # One of another sensitive name that is never closed ends with the element it stands in.
    ("<token>a<password>SEC1</token><id>5</id>", "<token>%s</token><id>5</id>"),
    # A closing tag in a comment, a CDATA section or an instruction does not end the element.
    ("<password><!-- c -->SEC1</password><id>5</id>", "<password>%s</password><id>5</id>"),
    ("<token><!-- </token> -->SEC1</token><id>5</id>", "<token>%s</token><id>5</id>"),
    ("<token><v><![CDATA[a</token>SEC1]]></v></token><id>5</id>", "<token>%s</token><id>5</id>"),
    ("<token><?x </token> ?>SEC1</token><id>5</id>", "<token>%s</token><id>5</id>"),
    ("<token><!-- <token> --><v>SEC1</v></token><id>5</id>", "<token>%s</token><id>5</id>"),
    # An element inside a section of a harmless one is read as before, its children now hidden too.
    ("<r><![CDATA[<s><token><v>SEC1</v></token></s>]]><id>5</id></r>",
     "<r><![CDATA[<s><token>%s</token></s>]]><id>5</id></r>"),
    # HTML reads "<token />" as an opening tag: two such names whose closing tags cross become one mask.
    ("<token /><secret />SEC1</token>SEC2</secret><id>5</id>", "<token />%s</secret><id>5</id>"),
    # However long its opening tag is: the mask shortens this one, so that SEC1 would be in the part
    # of the text that is shown. And whatever letter its name begins with.
    ('<token password="' + "x" * 2100 + '"><v>SEC1</v></token><id>5</id>',
     '<token password="%s">%s</token><id>5</id>'),
    ("<\u8a8d\u8a3cToken><v>SEC1</v></\u8a8d\u8a3cToken><id>5</id>",
     "<\u8a8d\u8a3cToken>%s</\u8a8d\u8a3cToken><id>5</id>"),
    # HTML's "<token />" again: a closing tag in a comment is not its own, the one behind that is, and
    # so is one in the comment it stands in itself, or in a comment that is never closed.
    ("<token />SEC1<!-- </token> -->SEC2</token><id>5</id>", "<token />%s</token><id>5</id>"),
    ("<!-- a --><!-- <token />SEC1</token> --><id>5</id>", "<!-- a --><!-- <token />%s</token> --><id>5</id>"),
    ("<token />SEC1<!-- </token><id>5</id>", "<token />%s</token><id>5</id>"),
    ("<token />SEC1<!-- a --></token><id>5</id>", "<token />%s</token><id>5</id>"),
    # A comment in a section that is never closed is text of that section.
    ("<token /><![CDATA[SEC1<!--</token>--><id>5</id>", "<token />%s</token>--><id>5</id>"),
    # There the closing tag may be text too, so the last one ends the element.
    ("<token /><![CDATA[SEC1<!--</token>SEC2--></token><id>5</id>", "<token />%s</token><id>5</id>"),
    # In HTML embedded in a section, a comment or an instruction the closing tag is that of the empty
    # one there, whatever empty ones of its name stand before that part, or in an earlier one.
    ("<r><token /><id>5</id><html><![CDATA[<token />SEC1</token>]]></html></r>",
     "<r><token /><id>5</id><html><![CDATA[<token />%s</token>]]></html></r>"),
    ("<r><h><![CDATA[<token />a]]></h><h><![CDATA[<token />SEC2</token>]]></h></r>",
     "<r><h><![CDATA[<token />a]]></h><h><![CDATA[<token />%s</token>]]></h></r>"),
    ("<r><token /><id>5</id><!-- <token />SEC1</token> --><id>6</id></r>",
     "<r><token /><id>5</id><!-- <token />%s</token> --><id>6</id></r>"),
    ("<r><token /><id>5</id><?x <token />SEC1</token> ?><id>6</id></r>",
     "<r><token /><id>5</id><?x <token />%s</token> ?><id>6</id></r>"),
    # The same without the space before the slash.
    ("<token/>SEC1</token><id>5</id>", "<token/>%s</token><id>5</id>"),
    ("<r><token/><id>5</id><html><![CDATA[<s:token/>SEC1</s:token>]]></html></r>",
     "<r><token/><id>5</id><html><![CDATA[<s:token/>%s</s:token>]]></html></r>"),
    # The one before the part still waits for its own closing tag, and one closing tag ends all that
    # are open where it stands.
    ("<token />SEC1<!-- <token />SEC2</token> -->SEC3</token><id>5</id>", "<token />%s</token><id>5</id>"),
    ("<token />SEC1<token />SEC2</token><id>5</id></token>", "<token />%s</token><id>5</id></token>"),
    # An element that is never closed takes the first of them with it.
    ("<token />SEC1<token />SEC2<secret>SEC3</token>", "<token />%s"),
    # A quoted value that ends before an element does not stretch its mask back.
    ('password:"SEC0" and <token><v>SEC1</v></token>', 'password:"%s" and <token>%s</token>'),
    # A quote opened in one element and closed in the next: what stands between them stays.
    ('<token>password:"</token> keep <token>"SEC1</token>', "<token>%s</token> keep <token>%s</token>"),
])
def test_a_sensitive_element_is_hidden_with_all_it_holds(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


@pytest.mark.parametrize("value", [
    "SECRET", '"SECRET"', "'SECRET'", '"SECRET', "  SECRET  ", "\n SECRET\n",
    "a<SECRET", "a>SECRET", "a&b;SECRET", "a=SECRET", "a, SECRET",
    "%53ECRET%26SECRET", "&#83;ECRET&amp;SECRET", "U0VDUkVU==",
])
@pytest.mark.parametrize("where", [
    "%s", "<v>%s</v>", '<v k="%s"/>', "<v k='%s'>x</v>", "<![CDATA[%s]]>", "<!-- %s -->", "<?x %s ?>",
    "<v>password: %s</v>", "<v>user=%s</v>", "<v>/x?page=2&amp;sig=%s</v>", '<v>{"k": "%s"}</v>',
    "<v>k=%s&p=1</v>", "<password>%s</password>",
])
def test_a_secret_anywhere_inside_a_sensitive_element_is_hidden_however_it_is_written(where, value):
    inside = "<token>" + where.replace("%s", value)
    assert record_and_request_body("<id>5</id>%s</token><id>6</id>" % inside) == \
        ["<id>5</id><token>%s</token><id>6</id>" % MASK] * 2
    # The same, never closed.
    assert record_and_request_body("<id>5</id>" + inside) == ["<id>5</id><token>%s" % MASK] * 2


@pytest.mark.parametrize("text", [
    # An empty element holds nothing: what follows it reads as before, a later closing tag of the
    # same name included.
    "<token/><id>5</id><token></token><id>6</id>",
    "<token /><id>5</id><token></token>",
    '<token a="/>" /><id>5</id>',
    # Also when its closing tag stands in a comment, a CDATA section or an instruction further on.
    "<r><token /><id>5</id><!-- </token> --><id>6</id></r>",
    '<r><token a="1"/><id>5</id><n><![CDATA[</token>]]></n><id>6</id></r>',
    "<r><token /><id>5</id><?x </token> ?><!-- </token> --><id>6</id></r>",
    "<r><token /><!--</token>--><id>5</id></r>",
    "<r><token/><id>5</id><!-- </token> --><id>6</id></r>",
    # Nor does it make a form of the text, whose first field would be named "<token/>a".
    "<token/>a=5",
    "<r><token /><id>5</id><token /><id>6</id><!-- </token> --><id>7</id></r>",
    # Nothing stands between the two tags.
    "<token /></token><id>5</id>",
    # A harmless name, whatever it holds.
    "<name><value>abc</value><!-- </name> --></name>",
])
def test_an_element_that_holds_nothing_sensitive_is_shown_as_it_is(text):
    assert record_and_request_body(text) == [text] * 2


def test_an_empty_element_with_a_long_attribute_hides_nothing_after_it():
    text = '<token password="%s"/><id>5</id>'
    assert record_and_request_body(text % ("x" * 2100)) == [text % MASK] * 2


def test_a_closing_tag_that_ended_one_element_does_not_end_an_empty_one_before_it():
    text = "<token /><id>5</id><token>SEC1</token><id>6</id>"
    assert record_and_request_body(text) == ["<token /><id>5</id><token>%s</token><id>6</id>" % MASK] * 2


@pytest.mark.parametrize("head, shown", [
    # The value's closing quote stands in the element: hidden without it, the value would be shown
    # from its start to the element. It goes with the element, and no quote is added in its place.
    ('password:"', 'password:"%s</token>'),
    ('"password": "', '"password": "%s</token>'),
    ("'password'='", "'password'='%s</token>"),
    # A harmless name keeps its value: only the element is hidden.
    ('note:"', 'note:"SEC0>SEC1<token>%s</token>'),
])
def test_a_quoted_value_whose_end_stands_in_a_sensitive_element_is_hidden_with_it(head, shown):
    text = head + "SEC0>SEC1<token>SEC2<b/>" + head[-1] + "SEC3</token>"
    # A leading word keeps the text from being read as JSON.
    assert record_and_request_body("x " + text) == ["x " + shown.replace("%s", MASK)] * 2


@pytest.mark.parametrize("text, shown", [
    # An answer that was cut off: in the value, in the closing tag, in a CDATA section.
    ("<r><password>SEC1", "<r><password>%s"),
    ("<r><password>SEC1</passw", "<r><password>%s"),
    ("<r><password>SEC1</", "<r><password>%s"),
    ("<r><password>SEC1<", "<r><password>%s"),
    ("<r><password><![CDATA[SEC1", "<r><password>%s"),
    ("<password><![CDATA[SEC1]]", "<password>%s"),
    ("<r><password><![CDATA[SEC1]]>", "<r><password>%s"),
    ("<r><password><![CDATA[a<b]]>SEC1", "<r><password>%s"),
    ("<r><password><![CDATA[a]]><![CDATA[SEC1]]></passw", "<r><password>%s"),
    ("<r><password>SEC1<![CDA", "<r><password>%s"),
    # A ``>`` as the last character is part of the value, not the end of a tag.
    ("<r><password>SEC1>", "<r><password>%s"),
    # A value that starts with ``=`` makes a text without spaces look like a form.
    ("<r><password>=a;SEC1", "<r><password>%s"),
    ("<r><password>=a&SEC1=b", "<r><password>%s"),
    ("<r><token:Value>=a;SEC1", "<r><token:********>%s"),
    # A prefix, attributes, line breaks round the value, base64 padding.
    ('<s:Token a="1" b="x">SEC1', '<s:Token a="1" b="x">%s'),
    ("<r>\n <api_key >\n  SEC1\n", "<r>\n <api_key >%s"),
    ("<password>SEC1==", "<password>%s"),
    # A prefix that is itself a sensitive word reads as a pair first and takes the tag's name with it.
    ('<token:Password a="1,2">SEC1', '<token:********>%s'),
    ("<r><token:Value>SEC1</token:Val", "<r><token:********>%s"),
    # What stands before the open element stays readable.
    ("<r><user>bob</user><password>p1</password><token>SEC1", "<r><user>bob</user><password>%s</password><token>%s"),
    ("HTTP said <secret>SEC1 and more", "HTTP said <secret>%s"),
    ("<r><password />x<token>SEC1", "<r><password />x<token>%s"),
    # The open element stands in the quoted value of a pair, and takes its closing quote: the value
    # is hidden from its start, or SEC0 would show.
    ('password:"SEC0>SEC1<token>SEC2</pass"SEC3', 'password:"%s'),
    # Never closed, although other tags follow: it cannot be told from a cut-off answer.
    ("<password>abc<id>5", "<password>%s"),
    # Only a text read as a form, and the tag it begins with, has had a value after "=" hidden.
    ("<password>=SEC1 <b/>", "<password>%s"),
    ("a=1&x=<token>=SEC1<b/>", "a=1&x=<token>%s"),
    ("<password>SEC1=x&k=<b/>", "<password>%s"),
    ("<r><password>SEC1<id>5</id></r>", "<r><password>%s"),
    ("send <token> in the <b>header</b>", "send <token>%s"),
    ("<token>5<b/></b>", "<token>%s"),
    ("<token><v>SEC1</v></Token><id>5</id>", "<token>%s"),
    ("<password><![CDATA[a</password>SEC1", "<password>%s"),
    ("<password><!-- </password><id>5</id>", "<password>%s"),
    # Also when it is only named in a comment or a CDATA section: it is read as text there too.
    ("<r><!-- send <token> here --><id>5</id></r>", "<r><!-- send <token>%s"),
])
def test_a_sensitive_element_the_text_stops_in_is_hidden_to_the_end(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


@pytest.mark.parametrize("value", [
    "SECRET", '"SECRET"', "'SECRET'", '"SECRET', "  SECRET  ", "\n SECRET\n",
    # Holding what ends a value elsewhere: a tag's brackets, a form's separators, a pair's.
    "a<SECRET", "a>SECRET", "a&b;SECRET", "a=SECRET", "a, SECRET", "token: SECRET", "]] SECRET",
    # Encoded: percent, character references, base64 with its padding.
    "%53ECRET%26SECRET", "&#83;ECRET&amp;SECRET", "U0VDUkVU==",
])
@pytest.mark.parametrize("opening", ["<r><password>", "<r><password><![CDATA[", "<r><password><![CDATA[x]]>"])
def test_a_cut_off_element_is_hidden_however_its_value_is_written(opening, value):
    # What follows the opening tag is hidden whole, so no spelling of the value is left to look for.
    tag = "<r><password>"
    for text in (opening + value, opening + value + "</passw"):
        assert record_and_request_body(text) == [tag + MASK] * 2, text


@pytest.mark.parametrize("document", [
    "<r><user>bob</user><password>SECRETVALUE</password><id>5</id></r>",
    "<r>\n <password>\n  SECRETVALUE\n </password>\n <id>5</id>\n</r>",
    "<password>SECRETVALUE==</password>",
    '<s:Token a="1" b="x">SECRETVALUE</s:Token ><id>5</id>',
    "<r><password><![CDATA[SECRETVALUE]]></password><id>5</id></r>",
    "<r> <password>\n<![CDATA[SECRETVALUE]]>\n</password> <id>5</id></r>",
    "<password><![CDATA[a<bSECRET]]]]><![CDATA[>VALUE]]></password><id>5</id>",
    "<password>x<![CDATA[<SECRET]]>VALUE</password>",
    "<a><![CDATA[n]]></a><password>=SECRETVALUE</password>",
    "HTTP said <token>SECRETVALUE</token> and more",
    '<token:Password a="1,2">SECRETVALUE</token:Password>',
    "<r><token><value>SECRETVALUE</value></token><id>5</id></r>",
    "<password>a<password>b</password>SECRETVALUE</password><id>5</id>",
    "<password><!-- </password> -->SECRETVALUE</password>",
    "<token><v><![CDATA[a</token>SECRETVALUE]]></v></token>",
    "<tokens><t k='SECRETVALUE'/><t k='SECRETVALUE'/></tokens>",
])
def test_a_document_cut_at_any_point_shows_no_part_of_its_secret(document):
    parts = [word[i:i + 3] for word in ("SECRET", "VALUE") for i in range(len(word) - 2)]
    for cut in range(len(document) + 1):
        for shown in record_and_request_body(document[:cut]):
            assert not [part for part in parts if part in shown], (document[:cut], shown)


@pytest.mark.parametrize("text", [
    # Nothing stands after the tag, or the element holds nothing.
    "<password>", "<password>\n", "<token />\n", "<r><password />x", "<a><token />done</a>",
    # A harmless name.
    "<name>abc",
])
def test_text_with_nothing_cut_off_in_a_sensitive_element_is_shown_as_it_is(text):
    assert record_and_request_body(text) == [text] * 2


def test_an_empty_element_with_a_sensitive_prefix_gains_no_second_mask():
    assert record_and_request_body("<token:Value/>\n") == ["<token:%s>\n" % MASK] * 2


# ----------------------------------------------- XML carried inside a JSON string

def in_json(value, shown):
    """``(shape, text, expected)`` of a string in each place JSON text holds one: a field, a list, a field's
    name (all of a document, which is shown written again), and in text that is no document: several
    lines of them, a near miss and one string alone (shown as they were written, the masks apart)."""
    whole = [("field", lambda v: {"p": v, "id": 5}), ("nested", lambda v: {"a": [{"p": v}], "id": 5}),
             ("name", lambda v: {v: "kept", "id": 5})]
    written = [("lines", lambda v: json.dumps({"p": v}) + "\n" + json.dumps({"id": 5})),
               ("near", lambda v: json.dumps({"p": v, "id": 5})[:-1] + ",}"),
               ("alone", json.dumps)]
    def whole_shown(shape, build):
        document = build(shown)
        # A field whose own name holds such a word is hidden whole, as it always was.
        if shape == "name" and tc.sensitive(value):
            document[shown] = MASK
        return json.dumps(document, ensure_ascii=False)
    return ([(shape, json.dumps(build(value)), whole_shown(shape, build)) for shape, build in whole]
            + [(shape, build(value), build(shown)) for shape, build in written])


@pytest.mark.parametrize("value, shown", [
    ("<r><password>SEC1</password><id>5</id></r>", "<r><password>%s</password><id>5</id></r>"),
    # Cut off, in the value and in the closing tag: to the end of the string, the next field readable.
    ("<r><password>SEC1", "<r><password>%s"),
    ("<r><password>SEC1</passw", "<r><password>%s"),
    ("<a><s:Token><v>SEC1</v></s:Token><id>5</id></a>", "<a><s:Token>%s</s:Token><id>5</id></a>"),
    ("<password><![CDATA[a</password>SEC1]]></password><b>ok</b>", "<password>%s</password><b>ok</b>"),
    # An attribute: in either quotes, none, with a prefix, after one that holds ">", or never closed.
    ('<r password="SEC1" id="5"/>', '<r password="%s" id="5"/>'),
    ("<r password='SEC1 SEC2'/>", "<r password='%s'/>"),
    ("<r password=SEC1 id=5>", "<r password=%s id=5>"),
    ('<r ns:password="SEC1" id="5"/>', '<r ns:password="%s" id="5"/>'),
    ('<r note="a>b" password="SEC1"/>', '<r note="a>b" password="%s"/>'),
    ('<r note="a>b" password="SEC1 SEC2', '<r note="a>b" password="%s'),
    ('<r note="abc> <r password="SEC1 d">', '<r note="abc> <r password="%s">'),
    ('<r password="SEC1, SEC2', '<r password="%s'),
    ('<r password="a\\" SEC1"/>', '<r password="%s"/>'),
    ('<r password="" client-secret="SEC1 SEC2"/>', '<r password="%s" client-secret="%s"/>'),
    ('<?x password="SEC1 SEC2"?><b>ok</b>', '<?x password="%s"?><b>ok</b>'),
    ('<password secret="SEC1">SEC2</password>ok', '<password secret="%s">%s</password>ok'),
    ('<r password="SEC1<b>SEC2</b> SEC3"/>ok', '<r password="%s"/>ok'),
    # Written with escapes that the rules for text do not undo: a line break in the tag.
    ("<password\n>SEC1</password>ok", "<password\n>%s</password>ok"),
    ("<r\npassword\n=\n'SEC1 SEC2'>ok", "<r\npassword\n=\n'%s'>ok"),
    # A character written as two escapes before it: the mask still stands where the value did.
    ("\U0001f600 <r password='SEC1 SEC2'/> ok", "\U0001f600 <r password='%s'/> ok"),
    # The link's own rule is unchanged, and read from the same text as the attribute's.
    ('<https://h/x?page=1&token=SEC1&b=2>; rel="next"', '<https://h/x?page=1&token=%s&b=2>; rel="next"'),
    ("<r password='?token=a'SEC1>", "<r password='%s>"),
    # A quote that nothing closes in the tag: what follows it is read as the rest of the tag is.
    ('<r title="x password=SEC1', '<r title="x password=%s'),
])
def test_xml_in_a_json_string_hides_what_a_sensitive_element_or_attribute_holds(value, shown):
    for shape, text, expected in in_json(value, shown.replace("%s", MASK)):
        for found in record_and_request_body(text):
            # The rules for text read the same characters too, and may hide more of what is no document.
            if shape in ("field", "nested", "name"):
                assert found == expected, shape
            else:
                assert "SEC" not in found and MASK in found, (shape, found)
                # They hide all behind an element that is cut off, the next line or field too.
                assert shape == "alone" or '"id": 5' in found or found.endswith(MASK), (shape, found)


# How one secret, "ZQ9", may be written: plain, quoted either way, spaced, on its own line, beside what ends
# a value elsewhere, percent-encoded, as a character reference and in base64.
_WRITTEN = ["ZQ9", '"ZQ9"', "'ZQ9'", "  ZQ9  ", "\n ZQ9\n", "a<b>ZQ9", "a&b;c=d, ZQ9", "%5AQ9%26ZQ9",
            "&#90;Q9&amp;ZQ9", "WlE5WlE5=="]
# A link's value ends at a space or a "&" that is not encoded: what follows one is no part of it.
_IN_A_LINK = ["ZQ9", '"ZQ9"', "'ZQ9'", "%5AQ9%26ZQ9", "WlE5WlE5=="]
# Where it may stand in a string of a JSON document; "%s" is the secret. The never-closed ones are without
# their end.
_STANDS = [(where, value) for where in (
    "<token>%s</token>", "<token>%s", "<token><![CDATA[%s]]></token>", "<token><![CDATA[%s",
    "<v><token><w>%s</w></token></v>", '<token><v k="%s"/></token>', "<token>password: %s</token>",
    "<token>password=%s</token>", "<token>/x?page=2&amp;sig=%s</token>") for value in _WRITTEN]
_STANDS += [(where, value) for where in ('<v password="%s"/>', "<v password='%s'/>", '<v password="%s',
                                         "<v password='%s")
            for value in _WRITTEN if where[where.index("=") + 1] not in value]
_STANDS += [("<v password=%s>", value) for value in ("ZQ9", "a&b;c=d,ZQ9", "%5AQ9%26ZQ9", "&#90;Q9&amp;ZQ9",
                                                     "WlE5WlE5==")]
_STANDS += [(where, value) for where in ("/x?page=2&token=%s", '<a href="/x?token=%s">n</a>') for value in _IN_A_LINK]


@pytest.mark.parametrize("where, value", _STANDS)
def test_a_secret_in_xml_of_a_json_string_is_hidden_wherever_it_stands_and_however_it_is_written(where, value):
    for shape, text, _expected in in_json("<id>5</id>" + where.replace("%s", value), ""):
        for shown in record_and_request_body(text):
            assert "Q9" not in shown and "WlE5" not in shown and MASK in shown, (shape, shown)


def test_the_text_beside_xml_in_a_string_of_a_text_that_is_no_document_stays_readable():
    line = json.dumps({"p": "\U0001f600 <r password='SEC1 SEC2' id='7'/> ok \u003c"})
    shown = json.dumps({"p": "\U0001f600 <r password='%s' id='7'/> ok \u003c" % MASK})
    assert record_and_request_body(line + "\n" + line) == [shown + "\n" + shown] * 2
    # "<" written as an escape, and a string the text stops in (also in an escape).
    escaped = '{"p": "\\u003cpassword\\u003eSEC1\\u003c/password\\u003e ok"}\n{}'
    assert record_and_request_body(escaped) == \
        ['{"p": "\\u003cpassword\\u003e%s\\u003c/password\\u003e ok"}\n{}' % MASK] * 2
    for end in ("", "\\"):
        cut = '{}\n{"p": "<r\\npassword=\'SEC1 SEC2' + end
        assert record_and_request_body(cut) == ['{}\n{"p": "<r\\npassword=\'%s' % MASK] * 2


@pytest.mark.parametrize("text, shown", [
    # A template put XML into a string without escaping its quotes: the value stands between two strings.
    ('{"p": "<r password="a SEC1"/>", "id": 5}', '{"p": "<r password="%s"/>", "id": 5}'),
    ('{"p": "<r n="1" ns:password="a SEC1" x="2"/>", "id": 5}',
     '{"p": "<r n="1" ns:password="%s" x="2"/>", "id": 5}'),
    ("{'p': '<r password=\"a SEC1\"/>', 'id': 5}", "{'p': '<r password=\"%s\"/>', 'id': 5}"),
    # The same, and the text stops in the value.
    ('{"p": "<r password="a SEC1', '{"p": "<r password="%s'),
    # A quote too many before it: what is between two quotes is then not what a string holds.
    ('{"n": "a"b", "p": "<r password=\\"a SEC1\\"/>", "id": 5}',
     '{"n": "a"b", "p": "<r password=\\"%s\\"/>", "id": 5}'),
    ('{"n": "a"b", "p": "<password\\n>SEC1</password>ok", "id": 5}',
     '{"n": "a"b", "p": "<password\\n>%s</password>ok", "id": 5}'),
    # An escape JSON does not have, and one the text stops in: the rest of the string is read all the same.
    ('{"p": "C:\\dir <r\\npassword=\\"a SEC1\\"/> ok", "id": 5}',
     '{"p": "C:\\dir <r\\npassword=\\"%s\\"/> ok", "id": 5}'),
    ('{"p": "C:\\dir \\ud83d\\ude00 \\u003cpassword\\u003eSEC1\\u003c/password\\u003e ok", "id": 5}',
     '{"p": "C:\\dir \\ud83d\\ude00 \\u003cpassword\\u003e%s\\u003c/password\\u003e ok", "id": 5}'),
    # (The rule for pairs, which sees no XML, takes the opening quote with it, as it always did.)
    ('{"p": "<r password=\\"a SEC1\\u00', '{"p": "<r password=%s'),
])
def test_xml_in_nearly_valid_json_is_hidden_whatever_is_wrong_with_the_json(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


def test_a_link_in_a_string_of_a_text_that_is_no_document_is_hidden_as_one_of_a_document_is():
    line = json.dumps({"p": "a[token]=SEC1&page=2"})
    shown = json.dumps({"p": "a[token]=%s&page=2" % MASK})
    assert record_and_request_body(line + "\n" + line) == [shown + "\n" + shown] * 2


@pytest.mark.parametrize("value", [
    "<r id=\"5\" name='x'>ok</r>",
    # A namespace is no secret.
    '<r xmlns:token="urn:x"/>',
    "a < b and c > d",
    '<a href="/x?page=2" title="token">n</a>',
    # A word, not a name with a value.
    "the token has expired",
    '[1, "password"]',
])
def test_harmless_text_in_a_json_string_is_shown_as_it_was(value):
    for shape, text, expected in in_json(value, value):
        # One string alone is read by the rules for text as well, which read a "password:" pair.
        if shape != "alone":
            assert record_and_request_body(text) == [expected] * 2, shape


def test_a_tag_named_in_a_sentence_of_a_json_string_hides_the_rest_of_that_string():
    text = json.dumps({"help": "send <token> as a header", "id": 5})
    assert record_and_request_body(text) == [json.dumps({"help": "send <token>%s" % MASK, "id": 5})] * 2


@pytest.mark.parametrize("document", [
    "<r><user>bob</user><password>SECRETVALUE</password><id>5</id></r>",
    "<r>\n <password>\n  SECRETVALUE\n </password>\n</r>",
    '<s:Token a="1" b="x">SECRETVALUE</s:Token ><id>5</id>',
    "<r><password><![CDATA[SECRETVALUE]]></password></r>",
    "<password>a<password>b</password>SECRETVALUE</password>",
    '<r id="1" password="SECRETVALUE" n="2"/>',
    "<r note='a>b' ns:token = 'SECRETVALUE'>x</r>",
    '<r note="x" password="SECRET VALUE, a&amp;b">',
    "<r client-secret=SECRETVALUE/>",
])
def test_xml_in_a_json_string_cut_at_any_point_shows_no_part_of_its_secret(document):
    parts = [word[i:i + 3] for word in ("SECRET", "VALUE") for i in range(len(word) - 2)]
    for cut in range(len(document) + 1):
        for shape, text, _expected in in_json(document[:cut], ""):
            shown = tc.mask_text(text, NONE)
            assert not [part for part in parts if part in shown], (shape, document[:cut], shown)


# ----------------------------------------------- JSON and "name: value" pairs inside a JSON string

def _packed(value, times):
    """``value`` as JSON text in a string of JSON text, and so on, ``times`` strings deep."""
    for _ in range(times):
        value = json.dumps({"m": value})
    return value


# What a string of a JSON document may hold, and what of it is shown. "%s" is the mask.
_INSIDE = [
    # A field of a sensitive name, whatever its value is.
    ('{"password": "SEC1", "id": 7}', '{"password": "%s", "id": 7}'),
    ('{"password": 123456, "u": null}', '{"password": %s, "u": null}'),
    ('{"password": null, "note": ""}', '{"password": %s, "note": ""}'),
    ('{"api_key": ["SEC1", "SEC2"], "u": "bob"}', '{"api_key": %s, "u": "bob"}'),
    ('{"tokens": {"x": "SEC1"}, "user": "bob"}', '{"tokens": %s, "user": "bob"}'),
    ('{"a": {"tokens": [{"x": "SEC1"}]}, "user": "bob"}', '{"a": {"tokens": %s}, "user": "bob"}'),
    (json.dumps({"password": "SEC1", "n": 1}, indent=2), json.dumps({"password": "%s", "n": 1}, indent=2)),
    # A name written with escapes, and a value that holds quotes, brackets and separators.
    ('{"pass\\u0077ord": "SEC1", "u": "bob"}', '{"pass\\u0077ord": "%s", "u": "bob"}'),
    ('{"client\\"secret": "SEC1"}', '{"client\\"secret": "%s"}'),
    ('{"password": "SEC1 \\"SEC2\\" y, z}]&; SEC3", "n": 1}', '{"password": "%s", "n": 1}'),
    # Two and three strings deep.
    (json.dumps({"m": '{"password": "SEC1", "u": "bob"}'}), json.dumps({"m": '{"password": "%s", "u": "bob"}'})),
    (_packed('[{"api_key": ["SEC1", "SEC2"], "u": "bob"}]', 2), _packed('[{"api_key": %s, "u": "bob"}]', 2)),
    # A pair alone, after words, after another name and on the second line.
    ("password: SEC1", "password: %s"),
    ("login failed: password: SEC1", "login failed: password: %s"),
    ("2026-12-28 12:30:01 ERROR: login failed for bob password=SEC1 id=5",
     "2026-12-28 12:30:01 ERROR: login failed for bob password=%s id=5"),
    ("Error: password: SEC1", "Error: password: %s"),
    ("user: bob\npassword: SEC1\nid: 5", "user: bob\npassword: %s\nid: 5"),
    ("Server=h;Password=SEC&SEC2;Database=d", "Server=h;Password=%s;Database=d"),
    ("password: SEC1\nuser: bob", "password: %s\nuser: bob"),
    # A link keeps its own rule: the parameters beside a sensitive one stay readable.
    ("/x?page=2&token=SEC1&b=2", "/x?page=2&token=%s&b=2"),
    ("(see /x?token=SEC1) ok", "(see /x?token=%s) ok"),
    # Words around the JSON.
    ('got {"password": "SEC1", "id": 7} from bob', 'got {"password": "%s", "id": 7} from bob'),
    # What these hid before, in XML in a string: the value after a name, also in another's value.
    ("if a <b then password: SEC1", "if a <b then password: %s"),
    ("password: SEC1 and more", "password: %s"),
    # (The comma is part of the value, as in plain text: what follows it names no field.)
    ('<r title="set password=SEC1, then go" id="5"/>', '<r title="set password=%s then go" id="5"/>'),
    ('<v note="password: SEC1"/>', '<v note="password: %s"/>'),
    # Brackets in the strings of a list or an object, and lists inside lists, do not end the value early or late.
    ('{"api_key": ["a]", "SEC2"], "u": "bob"}', '{"api_key": %s, "u": "bob"}'),
    ('{"api_key": ["[a", "SEC2"], "u": "bob"}', '{"api_key": %s, "u": "bob"}'),
    ('{"tokens": {"a": "}", "b": "SEC2"}, "u": "bob"}', '{"tokens": %s, "u": "bob"}'),
    ('{"tokens": {"a": "{", "b": "SEC2"}, "u": "bob"}', '{"tokens": %s, "u": "bob"}'),
    ('{"api_key": [["SEC1"], "SEC2"], "u": "bob"}', '{"api_key": %s, "u": "bob"}'),
    # A pair at the very start of a string that ends like the start of a link's query.
    ("password = SEC1 why?", "password = %s why?"),
    # A bare query string in inner JSON whose name is percent-encoded: no word is written out.
    ('{"u": "pass%77ord=SEC1&b=2"}', '{"u": "pass%77ord=%s&b=2"}'),
    # An empty value in quotes after another name is masked, as one at the start of a line is.
    ('Error: password: ""', 'Error: password: "%s"'),
    # An object as Python and JavaScript write it, and fields as Ruby, Perl and PHP print them.
    ("{'token': {'a': 'SEC1', 'b': 'SEC2'}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'tokens': {'a': \"it's SEC1\", 'b': '}SEC2'}, 'u': 'bob'}", "{'tokens': %s, 'u': 'bob'}"),
    ('{token: {"a": "SEC1", "b": "SEC2"}, u: "bob"}', '{token: %s, u: "bob"}'),
    ('got token = {"a": "SEC1", "b": "SEC2"} from bob', "got token = %s from bob"),
    ('{"password"=>"SEC1 SEC2", "u"=>"bob"}', '{"password"=%s, "u"=>"bob"}'),
    ("{'token' => {'a' => 'SEC1', 'b' => 'SEC2'}, 'u' => 'bob'}", "{'token' =%s, 'u' => 'bob'}"),
    ("password => SEC1 SEC2\nu => bob", "password =%s\nu => bob"),
    # Strings with the prefix Python prints, whose first and last characters decide where they begin and end.
    ("{'token': {'a': b'SEC1}', 'b': b'SEC2'}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': {'a': u'}SEC1', 'b': u'SEC2'}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': [rb'SEC1]', Br'SEC2'], 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': {'a': b'YWJj='}, 'u': 'bob', 'id': 5, 'password': 'SEC1'}",
     "{'token': %s, 'u': 'bob', 'id': 5, 'password': '%s'}"),
    ("{'token': b'SEC1}, SEC2', 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': u\"it's SEC1, x: SEC2\", 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    # A tuple, and an object as Python prints it.
    ("{'token': ('SEC1', {'a': 'SEC2', 'b': 'SEC3'}), 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': (Tok(a='SEC1', b='SEC2'), 5), 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("Session(token=app.Token(5, b='SEC2)', c='SEC3'), u='bob')", "Session(token=%s, u='bob')"),
    # And as Java prints one.
    ("Session[token=Token[id=5, key=SEC1], u=bob]", "Session[token=%s, u=bob]"),
    ("Session{token=Token{id=5, key='SEC1'}, u='bob'}", "Session{token=%s, u='bob'}"),
    ("Session(token=App$Tok(id={a=SEC1, b=SEC2}), u=bob)", "Session(token=%s, u=bob)"),
    # A remark in brackets behind a value and a space is no part of an object.
    ("login failed: token=SEC1 (code=401, retry=3) for bob", "login failed: token=%s (code=401, retry=3) for bob"),
    ("token=SEC1 [code=401, retry=3] for bob", "token=%s [code=401, retry=3] for bob"),
    ("token=SEC1 (code=401\nu: bob", "token=%s (code=401\nu: bob"),
    ("password: SEC1 (u=bob, code=401)\nid: 5", "password: %s, code=401)\nid: 5"),
    ("password: SEC1 (u=bob\nid: 5\nu: x", "password: %s\nid: 5\nu: x"),
    # What PHP prints: print_r, var_dump and var_export, whose strings may hold the brackets that end a list.
    ("Array\n(\n    [password] => SEC1, x=SEC2\n    [u] => bob\n)\n", "Array\n(\n    [password] => %s\n    [u] => bob\n)\n"),
    ("Array\n(\n    [token] => Array\n        (\n            [a] => SEC1)\n            [b] => SEC2\n        )\n\n"
     "    [u] => bob\n)\n", "Array\n(\n    [token] => %s\n\n    [u] => bob\n)\n"),
    ("App\\User Object\n(\n    [token] => App\\Tok Object\n        (\n            [a:protected] => SEC1\n        )\n\n"
     "    [id:App\\Tok:private] => 5\n)\n",
     "App\\User Object\n(\n    [token] => %s\n\n    [id:App\\Tok:private] => 5\n)\n"),
    ('array(2) {\n  ["password"]=>\n  string(12) "SEC1", x="SEC2"\n  ["u"]=>\n  string(3) "bob"\n}\n',
     'array(2) {\n  ["password"]=>\n  %s\n  ["u"]=>\n  string(3) "bob"\n}\n'),
    ('array(2) {\n  ["token"]=>\n  array(2) {\n    ["a"]=>\n    string(5) "SEC1}"\n    ["b"]=>\n    int(5)\n  }\n'
     '  ["u"]=>\n  string(3) "bob"\n}\n', 'array(2) {\n  ["token"]=>\n  %s\n  ["u"]=>\n  string(3) "bob"\n}\n'),
    # The same when the field is a reference.
    ('array(2) {\n  ["password"]=>\n  &string(12) "SEC1", x="SEC2"\n  ["u"]=>\n  &string(3) "bob"\n}\n',
     'array(2) {\n  ["password"]=>\n  %s\n  ["u"]=>\n  &string(3) "bob"\n}\n'),
    ('array(2) {\n  ["password"]=>\n  &string(9) "SEC1\nSEC2"\n  ["u"]=>\n  int(5)\n}\n',
     'array(2) {\n  ["password"]=>\n  %s\n  ["u"]=>\n  int(5)\n}\n'),
    ('array(2) {\n  ["token"]=>\n  &array(1) {\n    ["a"]=>\n    string(4) "SEC1"\n  }\n  ["u"]=>\n  int(5)\n}\n',
     'array(2) {\n  ["token"]=>\n  %s\n  ["u"]=>\n  int(5)\n}\n'),
    ('array(2) {\n  ["token"]=>\n  &object(App\\Tok)#3 (1) {\n    ["a":protected]=>\n    &string(4) "SEC1"\n  }\n'
     '  ["u"]=>\n  int(5)\n}\n', 'array(2) {\n  ["token"]=>\n  %s\n  ["u"]=>\n  int(5)\n}\n'),
    ("array (\n  'token' => \n  array (\n    'a' => 'SEC1',\n    'b' => 'SEC2',\n  ),\n  'u' => 'bob',\n)",
     "array (\n  'token' =%s,\n  'u' => 'bob',\n)"),
    ("$x = array('token' => array('a' => 'SEC1', 'b' => 'SEC2'), 'u' => 'bob');", "$x = array('token' =%s, 'u' => 'bob');"),
    # Its lists may have a space before the bracket, and no "=>" in them.
    ("$token = array ('SEC1', 'SEC2'); $u = 5", "$token = %s; $u = 5"),
]


@pytest.mark.parametrize("value, shown", _INSIDE)
def test_a_sensitive_field_or_pair_inside_a_json_string_is_hidden(value, shown):
    for shape, text, expected in in_json(value, shown.replace("%s", MASK)):
        for found in record_and_request_body(text):
            assert "SEC" not in found and MASK in found, (shape, found)
            # A document is shown written again, so what is beside the secret is as it was. In text that
            # is no document the rules for its loose pairs see the same characters and may hide more.
            if shape in ("field", "nested", "name"):
                assert found == expected, shape


@pytest.mark.parametrize("value", [
    '{"next_page": 5, "title": "a <b> c"}',
    '{"user": "bob", "note": "ok", "tags": ["a", "b"]}',
    '{"a": "{\\"b\\": 1}", "c": "x=y; d: e"}',
    '<r xmlns:token="urn:x"/>',
    "[1, 2, \"password\"]",
    "the token has expired",
])
def test_harmless_json_and_pairs_in_a_json_string_are_shown_as_they_were(value):
    for shape, text, expected in in_json(value, value):
        assert record_and_request_body(text) == [expected] * 2, shape


def test_a_name_and_colon_at_the_end_of_a_string_of_json_in_a_string_are_no_pair_with_what_follows():
    for document in ('["enter password:", "bob"]', '{"hint": "enter password:", "user": "bob"}'):
        text = json.dumps({"p": document, "id": 5})
        assert record_and_request_body(text) == [text] * 2


# JSON and lines of text a server may wrap in a string, broken in each way the reader can meet.
_BROKEN = [
    '{"user": "bob", "password": "SECRETVALUE", "id": 5}',
    '{"password": {"a": "SECRET", "b": ["VALUE"]}}',
    json.dumps({"user": "bob", "password": "SECRETVALUE"}, indent=2),
    json.dumps({"m": json.dumps({"token": "SECRETVALUE", "n": 1})}),
    '{"password": "SECRETVALUE",}',
    '{"a": "C:\\d", "password": "SECRETVALUE"}',
    '{"a": "say "hi" now", "password": "SECRETVALUE"}',
    'a " quote {"password": "SECRETVALUE"}',
    '{"a": 1}{"password": "SECRETVALUE"}',
    '{password: SECRETVALUE, user: bob}',
    "{'token': 'SECRETVALUE', 'u': 'bob'}",
    "login failed: password: SECRETVALUE",
    "{'token': {'a': 'SECRET', 'b': 'VALUE'}, 'u': 'bob'}",
    '{token: {"a": "SECRET", "b": ["VALUE"]}, u: "bob"}',
    '{"password"=>"SECRET VALUE", "u"=>"bob"}',
    "{'token' => {'a' => 'SECRET', 'b' => 'VALUE'}}",
    'response was {"password": "SECRETVALUE"} at 12:00',
    "{'token': {'a': b'SECRET}', 'b': u'VALUE'}, 'u': 'bob'}",
    "{'token': 'SECRET} VALUE', 'u': 'bob'}",
    "{'token': Tok(a='SECRET', b=('VALUE',)), 'u': 'bob'}",
    "Array\n(\n    [token] => Array\n        (\n            [a] => SECRET\n            [b] => VALUE\n        )\n\n)\n",
    'array(1) {\n  ["token"]=>\n  string(15) "SECRET", x="VALUE"\n}\n',
]


@pytest.mark.parametrize("document", _BROKEN)
def test_json_or_a_pair_in_a_json_string_cut_at_any_point_shows_no_part_of_its_secret(document):
    parts = [word[i:i + 3] for word in ("SECRET", "VALUE") for i in range(len(word) - 2)]
    for cut in range(len(document) + 1):
        for shape, text, _expected in in_json(document[:cut], ""):
            shown = tc.mask_text(text, NONE)
            assert not [part for part in parts if part in shown], (shape, document[:cut], shown)


@pytest.mark.parametrize("times", [1, 2, 7, 8, 12, 20])
def test_json_packed_in_strings_is_read_to_eight_deep_and_hidden_whole_below_that(times):
    inner = '{"password": "SECRETVALUE", "done": "100% of it", "user": "bob"}'
    # The outer document is the first of the strings.
    text = json.dumps({"p": _packed(inner, times - 1), "id": 5})
    # Not the record as the answer shows it: that is cut to MAX_TEXT, before the end of the longer ones.
    shown = tc.mask_text(text, NONE)
    assert "SECRET" not in shown and '"id": 5' in shown, shown
    # Up to eight strings deep the field beside it stays readable; below that the string is hidden whole.
    assert ("bob" in shown) == ("100% of it" in shown) == (times <= tc.MAX_STRINGS_DEEP), shown


@pytest.mark.parametrize("value, shown", [
    # Only "name=" after "?", "&" or "#" is the parameter of a link; "name:" there is a pair like any other.
    ("note: R&password: SEC1", "note: R&password: %s"),
    ("Error: #token: SEC1", "Error: #token: %s"),
])
def test_a_pair_after_the_mark_of_a_link_parameter_is_hidden_when_it_is_no_parameter(value, shown):
    assert tc.mask_text(json.dumps({"p": value}), NONE) == json.dumps({"p": shown % MASK})
    assert tc.mask_text(value, NONE, "text/plain") == shown % MASK


@pytest.mark.parametrize("text, shown", [
    ("{'token': {'a': 'SEC1', 'b': 'SEC2'}}", "{'token': %s}"),
    ('{"token"=>{"a"=>"SEC1", "b"=>"SEC2"}, "u"=>"bob"}', '{"token"=%s, "u"=>"bob"}'),
    # The quote of a value in quotes ends it on a later line, and none hides all that follows.
    ("'password' => 'SEC1\nSEC2', 'u' => 'bob'", "'password' =%s, 'u' => 'bob'"),
    ("'password' => 'SEC1\\\nSEC2', 'u' => 'bob'", "'password' =%s, 'u' => 'bob'"),
    ("'password' => 'SEC1\nSEC2", "'password' =%s"),
    # The apostrophe of a word opens no string.
    ("{token: {a: it's SEC1, b: SEC2}, u: bob}", "{token: %s, u: bob}"),
    # A quote of the other kind in a string opens none, and one behind the letter of a Python string does.
    ("{'token': {'a': 'SEC1 \" '}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{'token': {'a': b\"}SEC1\", 'b': 'SEC2'}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    # Only "=>" is an arrow: the next line after ":" and ">" is another field.
    ("password: >\nuser: bob\na => b", "password:%s\nuser: bob\na => b"),
    # A sensitive name in the value of another one.
    ("Authorization: token = {'a': 'SEC1', 'b': 'SEC2'}", "Authorization: %s"),
    # The apostrophe of a word ends no string either.
    ("{'token': {'a': 'it's }', 'b': 'SEC2'}, 'u': 'bob'}", "{'token': %s, 'u': 'bob'}"),
    ("{\"token\": {a: 'tis, b: {c: don't}, d: SEC1}, u: bob}", '{"token": %s'),
    # One in quotes that is never closed: all behind it is hidden when the name is in quotes, else its line.
    ("{'token': 'SEC1} SEC2, x: SEC3", "{'token': '%s"),
    ("token: 'tis\nuser: bob", "token: '%s\nuser: bob"),
    # A bracket in a password begins no object.
    ("password: SEC1(c\nuser: bob", "password: %s\nuser: bob"),
    ("password: SEC1[c\nuser: bob", "password: %s\nuser: bob"),
    ("password: SEC1{c, d\nuser: bob", "password: %s\nuser: bob"),
    # What looks like the prefix of a string, or like an object, does not end the value early.
    ("token => u'SEC1'SEC2: 'SEC3\nuser: bob", "token =%s\nuser: bob"),
    ("token => array (SEC1) SEC2\nuser: bob", "token =%s\nuser: bob"),
    # A name inside an object that is not well formed is still read.
    ("'token': (\"token\":[)SEC1\n', 'SEC2", "'token': %s"),
    ("got token=Tok(a='SEC1', b='SEC2') from bob", "got token=%s from bob"),
    # Only behind "=>" does a value go on to the end of its line.
    ("got token=Tok('SEC1') from bob", "got token=%s from bob"),
    ("got token=b'SEC1' from bob", "got token=%s from bob"),
    ('{"password"=>"SEC1"}', '{"password"=%s}'),
    # The quote that ends a string can begin the next name.
    ("'token': b'a=\"'token': {SEC1, x: SEC2", "'token': %s"),
    # A list PHP printed behind a colon. A line of a value that only begins like its last one does not end it, and one
    # set in too far to look for is hidden with all that follows.
    ("token: Array\n(\n    [a] => SEC1\n    [b] => SEC2\n)\nuser: bob", "token: %s\nuser: bob"),
    ("[token] => Array\n(\n    [a] => SEC1\n)SEC2\n)\n[user] => bob", "[token] => %s\n[user] => bob"),
    ("[token] => Array\n%s(\n%s)\n[user] => SEC1" % (" " * 401, " " * 401), "[token] => %s"),
    # PHP: no value, a value of several lines, an object cut off, and one whose bracket is on the line of its name.
    ("[password] => \n[user] => bob", "[password] => \n[user] => bob"),
    ("[password:protected] => SEC1\n[user] => bob", "[password:%s] => %s\n[user] => bob"),
    ('["token"]=>\n  string(9) "SEC1\nSEC2"\n["user"]=>\n  string(3) "bob"',
     '["token"]=>\n  %s\n["user"]=>\n  string(3) "bob"'),
    ("[token] => Array\n(\n    [a] => SEC1\n    [b] => SEC2\n", "[token] => %s"),
    ("[token] => Array ( [a] => SEC1 ) SEC2\n[user] => bob", "[token] => %s\n[user] => bob"),
    ("[token] => Array\r\n(\r\n    [a] => SEC1\r\n)\r\n[user] => bob", "[token] => %s\r\n[user] => bob"),
    # A text without a space, which is read as a form.
    ('payload={"token":{"a":"SEC1","b":"SEC2"}}', 'payload={"token":%s}'),
    # What follows a harmless name is shown, and so is the rest of a link.
    ("{'user': {'a': 'x', 'b': 'y'}, 'u' => 'bob'}", "{'user': {'a': 'x', 'b': 'y'}, 'u' => 'bob'}"),
    ("the token has {expired}, u => bob", "the token has {expired}, u => bob"),
    ("see /x?token={SEC1&page=2 and more", "see /x?token=%s&page=2 and more"),
    ("see R&token: {'a': 'SEC1', 'b': 'SEC2'} and more", "see R&token: %s and more"),
])
def test_an_object_of_another_language_is_hidden_whole_in_plain_text(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


@pytest.mark.parametrize("text", ['{"password":}', '{"password":\n, "id": 5}\n{}', '{"id": 5, "password":'])
def test_a_field_without_a_value_gets_no_mask(text):
    # A mask there would say that a secret was sent.
    assert record_and_request_body(text) == [text] * 2


def test_the_text_behind_a_hidden_value_is_still_read():
    # The stretch up to the next quote starts inside the hidden 12 and goes on behind it.
    text = '{"a" "password": 12\n/x?\\u0074oken=SEC1", "id": 5}'
    assert tc.mask_text(text, NONE) == '{"a" "password": %s\n/x?\\u0074oken=%s", "id": 5}' % (MASK, MASK)


def test_a_quoted_value_and_the_next_field_after_a_pair_are_shown_as_they_were():
    # A harmless value in quotes may hold a quote; a pair's unquoted value ends where the next field is named.
    text = json.dumps({"note": 'it\'s 5" {"password": "SEC1"}', "id": 5})
    assert record_and_request_body(text) == \
        [json.dumps({"note": 'it\'s 5" {"password": "%s"}' % MASK, "id": 5})] * 2
    shown = tc.mask_text('{"a": 1}\n{"b": "password: abc, \\"user\\": \\"x\\""}', NONE)
    assert shown == '{"a": 1}\n{"b": "password: %s, \\"user\\": \\"x\\""}' % MASK
    # Also where the pair has no value: the comma is no part of one.
    shown = tc.mask_text('{"p": "password: , \\"user\\": \\"x\\""}\n{}', NONE)
    assert shown == '{"p": "password: %s, \\"user\\": \\"x\\""}\n{}' % MASK
    shown = tc.mask_text('password: abc, "user": "x"', NONE, "text/plain")
    assert shown == 'password: %s, "user": "x"' % MASK


@pytest.mark.parametrize("text, shown", [
    # A name after another name on the same line.
    ("Error: password: abc", "Error: password: %s"),
    ("2026-12-28 ERROR: login failed for bob password=abc", "2026-12-28 ERROR: login failed for bob password=%s"),
    # A sensitive field nested in another, in several lines of JSON and in nearly valid JSON.
    ('{"a": 1}\n{"b":{"password":"abc"}}', '{"a": 1}\n{"b":{"password":"%s"}}'),
    ('{"a":{"password": "abc"}, "b": 2,}', '{"a":{"password": "%s"}, "b": 2,}'),
    # An attribute of a sensitive name with a namespace prefix, and one the text stops in, in plain XML.
    ('<wsse:User wsse:Password="S x"/>', '<wsse:User wsse:Password="%s"/>'),
    ('<r password="a SECRET', '<r password="%s'),
    # An answer that starts partway, after the quote that opened a name.
    ('password": "abc", "id": 5}', 'password": "%s", "id": 5}'),
    ('<wsse:User wsse:Password="a SECRET', '<wsse:User wsse:Password="%s'),
    # A name written with a JSON escape, in a text without a quote.
    ("see /x?\\u0074oken=abc and more", "see /x?\\u0074oken=%s and more"),
    # An empty value in quotes is masked like any other, so that nothing tells it was empty.
    ('id="password":""', 'id="password":"%s"'),
    ('<wsse:User xmlns:token="urn:x" wsse:Password="S x"/>',
     '<wsse:User xmlns:token="urn:x" wsse:Password="%s"/>'),
])
def test_a_name_after_another_or_with_a_prefix_is_hidden_in_plain_text(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


def test_the_pairs_of_a_record_that_is_one_json_string_end_at_its_line_breaks():
    # Its line breaks are escapes: read as raw text, a value would run on to the next fields.
    text = json.dumps("user: bob\npassword: abc\nid: 5")
    assert tc.mask_text(text, NONE) == json.dumps("user: bob\npassword: %s\nid: 5" % MASK)
    text = json.dumps("password => abc\nid: 5")
    assert tc.mask_text(text, NONE) == json.dumps("password =%s\nid: 5" % MASK)


def _hostile_bodies(text):
    """``text`` as it is, and as a string of JSON that is no document (a second object follows). The second
    reading also hands the string to the rules that read a value or a field's name of a valid document, but
    passes over one without their marks: only such a text is sent in a valid document too."""
    bodies = [text, json.dumps({"v": text}) + "\n{}"]
    written = json.dumps(text)[1:-1]
    # The two questions _json_string_spans asks before it reads a string.
    marked = tc._JSON_HOLDS.search(written)  # pylint: disable=protected-access
    named = tc._NAMES.get().word.search(written)  # pylint: disable=protected-access
    if not (marked and (named or "\\" in written or "%" in written or "{" in written)):
        bodies.append(json.dumps({"v": text}))
    return bodies


@pytest.mark.parametrize("text", [
    '{"a":' * 20000, '{"token":{' * 20000, '{"token":[' * 20000 + '"', '"token":"x",' * 16000,
    "a: b: token: x " * 12000, "a:'token:" * 20000, '\\"' * 30000, '\\\\"' * 20000, '"\\' * 30000,
    ("\\" * 255 + '"') * 800, '["' + "\\u005c" * 20000 + 'u0022"]',
    json.dumps(json.dumps(json.dumps('"token":"x",' * 2000))), _packed('{"password":"S"}', 10),
    '"token":' + "{" * 100000 + "}" * 100000, 'token: {' * 20000, '"token"' + " " * 200000,
    ('"token"' + " " * 50) * 4000, '[[["token":' * 16000, '"token":{"a":[}' * 12000, '"token":"' * 20000,
    '"token":"\\' * 8000, '{"s":"\\"' * 8000, "token: 'a\" " * 8000,
    "token => " * 12000, "token=>'" * 14000, "'token': {'" * 12000, "token: {} " * 12000, "&token={" * 14000,
    "'token': {'a': 'b'}, " * 6000, "token: {'a " * 12000, "token: [" + "' " * 60000,
    "token: b' " * 12000, "token: Foo(a=" * 10000, "token: (" + "(" * 60000 + ")" * 60000,
    "token: Foo(" * 8000 + ")" * 8000, "[token] => Array\n(\n" * 8000, "[token] => Array\n(\n" + "\n)x" * 40000,
    "[token] => Array\n" + " " * 390 + "(\n" + ("\n" + " " * 389 + ")") * 2000,
    '["token"]=>\n string(9) "' + '"   ' * 40000, "'token': {a: 'tis, " * 8000, "[token]" + " " * 120000,
    "token=Tok[a=" * 10000, "token=" + "Tok{a=" * 16000 + "}" * 16000, '["token"]=>\n  &array(1) {\n' * 6000,
    "token: array" + " " * 120000,
], ids=range(45))
def test_masking_hostile_json_in_a_string_takes_linear_time(text):
    # CPU time, not the clock: a busy host makes a test wait for a core.
    for body in _hostile_bodies(text):
        started = time.process_time()
        tc.mask_text(body, NONE)
        assert time.process_time() - started < 2


# ------------------------------------------- a name and a value in two places: name and value pairs


@pytest.mark.parametrize("text, shown", [
    ('{"properties":[{"name":"password","value":"SEKRIT"}]}',
     '{"properties": [{"name": "password", "value": "%s"}]}'),
    ('<r><property name="password" value="SEKRIT"/></r>', '<r><property name="password" value="%s"/></r>'),
    ('<r><entry key="api_key">SEKRIT</entry></r>', '<r><entry key="api_key">%s</entry></r>'),
])
def test_the_value_that_goes_with_a_sensitive_name_is_hidden(text, shown):
    assert record_and_request_body(text) == [shown % MASK] * 2


def _in_an_object(name, value, swapped):
    fields = [("name", name), ("value", value)]
    return json.dumps(dict(fields[::-1] if swapped else fields, id=5))


def _in_a_tag(name, value, swapped):
    attributes = ['name="%s"' % name, "value='%s'" % value]
    return "<r><p %s unit=\"ms\"/><b>ok</b></r>" % " ".join(attributes[::-1] if swapped else attributes)


def _in_a_named_element(name, value, swapped):
    attributes = ['key="%s"' % name, 'type="string"']
    return "<r><e %s>%s</e><b>ok</b></r>" % (" ".join(attributes[::-1] if swapped else attributes), value)


def _in_two_elements(name, value, swapped):
    elements = ["<name>%s</name>" % name, "<a:Value>%s</a:Value>" % value]
    return "<r><p>%s<type>string</type></p><b>ok</b></r>" % "".join(elements[::-1] if swapped else elements)


def _references(text):
    return "".join("&#%d;" % ord(c) for c in text)


_AWKWARD = 'SEC1 "SEC2" [SEC3} <SEC4>, SEC5'
_PAIR_VALUES = {
    _in_an_object: ["SEC1", _AWKWARD, 8675309, None, ["SEC1", "SEC2"], {"a": "SEC1", "value": "SEC2"}],
    # A "<" is no part of an attribute of XML: more than the value is hidden then.
    _in_a_tag: ["SEC1", 'SEC1 "SEC2" [SEC3} SEC4>, SEC5', _references("SEC1")],
    _in_a_named_element: ["SEC1", "<![CDATA[SEC1 <SEC2>]]>", "<![CDATA[a</e>SEC1]]>", "<a>SEC1</a><b>SEC2</b>",
                          _references("SEC1")],
    _in_two_elements: ["SEC1", "<![CDATA[SEC1 <SEC2>]]>", "<string>SEC1</string>", _references("SEC1")],
}


@pytest.mark.parametrize("swapped", [False, True], ids=["name first", "value first"])
@pytest.mark.parametrize("build, value", [(build, value) for build, values in _PAIR_VALUES.items()
                                          for value in values],
                         ids=["%s %d" % (build.__name__[4:], n) for build, values in _PAIR_VALUES.items()
                              for n in range(len(values))])
def test_each_shape_of_pair_is_hidden_wherever_it_stands(build, value, swapped):
    text, shown = build("password", value, swapped), build("password", MASK, swapped)
    # Every part of each value holds one of these.
    parts = ("SEC", "8675309", "&#83;")
    assert any(part in text for part in parts) or value is None
    assert record_and_request_body(text) == [shown] * 2
    # In a string the pair is hidden where it stands, so a number or a list leaves no quotes around the mask.
    written = shown.replace('"%s"' % MASK, MASK) if build is _in_an_object and not isinstance(value, str) else shown
    for shape, carried, expected in in_json(text, written):
        for found in record_and_request_body(carried):
            assert not [part for part in parts if part in found] and MASK in found, (shape, found)
            if shape in ("field", "nested", "name"):
                assert found == expected, shape


@pytest.mark.parametrize("text", [
    '{"name":"password","value":"SEC1",}',
    '{"value":["SEC1",{"a":"SEC2"}],"name":"password",}',
    '{"name":"password","value":"SEC1"SEC2"SEC3","b":1,}',
    '{"a":"5" tall","name":"password","value":"SEC1","id":5}',
    '{"note":"he said "hi", then","name":"password","value":"SEC1"}',
    '5" {"name":"password","value":"SEC1"} x',
    '{"name":"password","note":"}","value":"SEC1"',
    '{"name":"password","value":"SEC1, cut',
    '{"name":"password","value":"SEC1"}\n{"name":"region","value":"eu"}',
    '{"name":"p\\u0061ssword","value":"SEC1",}',
    "{\"name\":\"password\",\"value\":'SEC1 SEC2',}",
    # A quote that is never closed does not take the name behind it with it.
    "{\"value\":'SEC1 SEC2, \"name\":\"password\"}",
    "got \"value\":'SEC1\\', \"name\":\"password\"",
    'response was {"name": "password", "value": "SEC1"} at 12:00',
    '{"name":"password","value":SEC1,}',
    # A comma or a quote is missing between the two fields.
    '{"name":"password" "value":"SEC1"}',
    '{"value":"SEC1"\n "name":"password"}',
    '{"name":"password; "value":"SEC1"}',
    '{"value":"SEC1, "name":"password"}',
    # The name in no double quotes, as a template without them writes it.
    '{"name":password,"value":"SEC1"}',
    '{"value":"SEC1","name":DB password}',
    "{\"name\":'password',\"value\":\"SEC1\",}",
    # A value in no quotes holds a space, a comma or a bracket, or stands before a field with no comma.
    '{"name":"password","value":SEC1 SEC2}',
    '{"name":"password","value":SEC1,SEC2}SEC3,"id":5,}',
    '{"value":SEC1 SEC2 "name":"password"}',
    # The name of the value field spelled with an escape.
    '{"name":"password","\\u0076alue":"SEC1",}',
    '{"name":"password","c\\ontent":"SEC1",}',
])
def test_a_pair_in_nearly_valid_json_is_hidden(text):
    for found in record_and_request_body(text):
        assert "SEC" not in found and MASK in found, found
    for shape, carried, _expected in in_json(text, ""):
        for found in record_and_request_body(carried):
            assert "SEC" not in found and MASK in found, (shape, found)


@pytest.mark.parametrize("text, shown", [
    ('{name: "password", value: "SEC1"}', '{name: "password", value: "%s"}'),
    ("{'name': 'password', 'value': 'SEC1'}", "{'name': 'password', 'value': '%s'}"),
    ("{'value': 'SEC1', 'name': 'password'}", "{'value': '%s', 'name': 'password'}"),
    ("{value: 'SEC1', name: 'password'}", "{value: '%s', name: 'password'}"),
    ("{name: password, value: SEC1 SEC2, id: 5}", "{name: password, value: %s, id: 5}"),
    # A quote is missing from the name of a field, on either side, or the two differ.
    ('{name": "password", "value": "SEC1"}', '{name": "password", "value": "%s"}'),
    ('{"name: "password", "value": "SEC1"}', '{"name: "password", "value": "%s"}'),
    ('{"name": "password", value": "SEC1"}', '{"name": "password", value": "%s"}'),
    ('{"name": "password", "value: "SEC1"}', '{"name": "password", "value: "%s"}'),
    ('{"value: "SEC1", "name": "password"}', '{"value: "%s", "name": "password"}'),
    ("{'name: 'password', value': 'SEC1'}", "{'name: 'password', value': '%s'}"),
    ("{'name\": 'password', \"value': 'SEC1'}", "{'name\": 'password', \"value': '%s'}"),
    ('{"parameter name: "password", "new value: "SEC1"}', '{"parameter name: "password", "new value: "%s"}'),
    # Such a name of another field does not begin a string that takes the pair, or a bracket, with it.
    ('{"note: 5, name: "password", value: "SEC1"}', '{"note: 5, name: "password", value: "%s"}'),
    ("{name: 'password', \"n: [{\"z\": 1}], value: 'SEC1'}", "{name: 'password', \"n: [{\"z\": 1}], value: '%s'}"),
    # One that holds a ":" of its own is whole.
    ('{"a:{b": 1, name: "password", value: "SEC1"}', '{"a:{b": 1, name: "password", value: "%s"}'),
    ("{'http://h/x': 1, 'name': 'password', 'value': 'SEC1'}", "{'http://h/x': 1, 'name': 'password', 'value': '%s'}"),
    # Brackets, quotes and commas in strings are text.
    ("{'name': 'password', 'note': '{', 'value': 'SEC1'}", "{'name': 'password', 'note': '{', 'value': '%s'}"),
    ("{'note': \"it's {\", 'name': 'password', 'value': \"SEC1's, SEC2\"}",
     "{'note': \"it's {\", 'name': 'password', 'value': \"%s\"}"),
    ("{'name': 'password', 'value': 'SEC1 \"SEC2\" [SEC3} <SEC4>, SEC5'}", "{'name': 'password', 'value': '%s'}"),
    (r"{'name': 'password', 'value': 'SEC1\', SEC2'}", "{'name': 'password', 'value': '%s'}"),
    ("{note: it's, name: 'password', value: 'SEC1'}", "{note: it's, name: 'password', value: '%s'}"),
    # As Python prints bytes, and any value that is no string.
    ("{'name': b'password', 'value': b'SEC1, a: SEC2'}", "{'name': b'password', 'value': b'%s'}"),
    ("{'name': 'password', 'value': ['SEC1', {'a': ('SEC2', 5)}]}", "{'name': 'password', 'value': %s}"),
    ("{'name': 'password', 'value': 8675309, 'id': 5}", "{'name': 'password', 'value': %s, 'id': 5}"),
    # A comma is missing too.
    ("{name: 'password' value: 'SEC1'}", "{name: 'password' value: '%s'}"),
    ('{value: "SEC1"\n name: "password"}', '{value: "%s"\n name: "password"}'),
    ("{'name': 'password' 'value': 'SEC1'}", "{'name': 'password' 'value': '%s'}"),
    # Outside an object, or in a string in single quotes.
    ("got 'name': 'password', 'value': 'SEC1'", "got 'name': 'password', 'value': '%s'"),
    ("{'p': '{name: \"password\", value: \"SEC1\"}'}", "{'p': '{name: \"password\", value: \"%s\"}'}"),
    (r"{'p': '{\'name\': \'password\', \'value\': \'SEC1\'}'}", r"{'p': '{\'name\': \'password\', \'value\': \'%s\'}'}"),
    # Only the pair with such a name.
    ("[{'name': 'region', 'value': 'eu'}, {'name': 'password', 'value': 'SEC1'}]",
     "[{'name': 'region', 'value': 'eu'}, {'name': 'password', 'value': '%s'}]"),
])
def test_a_pair_whose_field_names_are_not_in_double_quotes_is_hidden(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2
    for shape, carried, _expected in in_json(text, ""):
        for found in record_and_request_body(carried):
            assert not [part for part in ("SEC", "8675309") if part in found] and MASK in found, (shape, found)


def test_strings_in_single_quotes_nested_deeper_than_are_read_are_hidden_whole():
    def nested(depth):
        text = "{name: password, value: SEC1}"
        for _level in range(depth):
            text = "{p: '%s'}" % text.replace("\\", "\\\\").replace("'", "\\'")
        return tc.mask_text(text, NONE)
    assert "name: password, value: " + MASK in nested(tc.MAX_STRINGS_DEEP)
    deeper = nested(tc.MAX_STRINGS_DEEP + 1)
    assert "SEC1" not in deeper and "name: password" not in deeper and MASK in deeper


_CUT_PAIRS = [
    '{"name": "password", "value": "SECRETVALUE", "id": 5}',
    '{"value": "SECRETVALUE", "name": "password"}',
    # Neither an id nor a label says which setting this is: the name may still be to come.
    '{"value": "SECRETVALUE", "id": "a1", "label": "b", "name": "password"}',
    '{"value": {"a": "SECRET", "b": ["VALUE"]}, "type": "map", "key": "api_key"}',
    '{"settings": [{"value": "SECRETVALUE", "name": "password"}]}',
    '<r><p name="password" value="SECRETVALUE"/></r>',
    "<r><p value='SECRETVALUE' id='7' name='password'/></r>",
    '<r><entry key="api_key">SECRETVALUE</entry></r>',
    "<r><p><name>password</name><value>SECRETVALUE</value></p></r>",
    "<r><p><value>SECRETVALUE</value><id>7</id><name>password</name></p></r>",
    "<r><p><value><![CDATA[SECRETVALUE]]></value><name><![CDATA[password]]></name></p></r>",
    '<r><e key="password"><![CDATA[a</e>SECRETVALUE]]></e></r>',
    '<r><param name="password"><value>SECRETVALUE</value></param></r>',
    # Field names in single quotes or none; a bracket in a string that is cut off closes nothing.
    "{'name': 'password', 'value': 'SECRETVALUE', 'id': 5}",
    "{'value': 'SECRETVALUE', 'name': 'password'}",
    '{value: "SECRETVALUE", id: 7, name: "password"}',
    "[{'value': ['SECRET}]VALUE', {'a': 'SECRET}}VALUE'}], 'name': 'password'}]",
    "{value: 'SECRET}VALUE', name: 'password'}",
]


@pytest.mark.parametrize("document", _CUT_PAIRS)
def test_a_pair_cut_at_any_point_shows_no_part_of_its_secret(document):
    parts = [word[i:i + 3] for word in ("SECRET", "VALUE") for i in range(len(word) - 2)]
    for cut in range(len(document) + 1):
        texts = [("plain", document[:cut])] + [(shape, text) for shape, text, _ in in_json(document[:cut], "")]
        for shape, text in texts:
            shown = tc.mask_text(text, NONE)
            assert not [part for part in parts if part in shown], (shape, document[:cut], shown)


@pytest.mark.parametrize("text, shown", [
    ('<e a="x>y" key="password">SEC1</e><b>ok</b>', '<e a="x>y" key="password">%s</e><b>ok</b>'),
    ('<e a="x>y" key="password" value="SEC1"/><b>ok</b>', '<e a="x>y" key="password" value="%s"/><b>ok</b>'),
    ('<meta name="csrf-token" content="SEC1"><p>hello</p>', '<meta name="csrf-token" content="%s"><p>hello</p>'),
    # An element HTML never closes holds nothing but the text behind it.
    ('<form><input name="password" value="SEC1"><b>ok</b></form>',
     '<form><input name="password" value="%s"><b>ok</b></form>'),
    ('<param name="password">SEC1<b>ok</b>', '<param name="password">%s<b>ok</b>'),
    ('<b>ok</b><input name="password">SEC1', '<b>ok</b><input name="password">%s'),
    # In XML the same names are elements like any other, and are closed.
    ('<r><param name="password"><value>SEC1</value></param><b>ok</b></r>',
     '<r><param name="password">%s</param><b>ok</b></r>'),
    ("<r><param><name>password</name><value>SEC1</value></param><param><name>region</name><value>eu</value></param></r>",
     "<r><param><name>password</name><value>%s</value></param><param><name>region</name><value>eu</value></param></r>"),
    ('<saml:Attribute Name="password"><saml:AttributeValue>SEC1</saml:AttributeValue></saml:Attribute>',
     '<saml:Attribute Name="password">%s</saml:Attribute>'),
    ('<x><![CDATA[<entry key="api_key">SEC1</entry>]]></x>', '<x><![CDATA[<entry key="api_key">%s</entry>]]></x>'),
    ('<x><!-- <entry key="api_key">SEC1</entry> --></x>', '<x><!-- <entry key="api_key">%s</entry> --></x>'),
    ('<e key="password">' + "\n" * 300 + "SEC1</e>ok", '<e key="password">%s</e>ok'),
    ('<e key="pass&#119;ord">SEC1</e>ok', '<e key="pass&#119;ord">%s</e>ok'),
    ("<e value=SEC1 name=password><b>ok</b></e>", "<e value=%s name=password>%s</e>"),
    # A comment in the element that holds the name.
    ("<p><name><!-- n -->password</name><value>SEC1</value></p>",
     "<p><name><!-- n -->password</name><value>%s</value></p>"),
])
def test_pairs_in_tags_that_are_harder_to_read_are_hidden(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


@pytest.mark.parametrize("text", [
    '{"name": "region", "value": "eu"}',
    '{"hostname": "token-1", "value": 5}',
    '{"username": "secretary", "value": 5}',
    '{"name": "password policy", "description": "twelve characters"}',
    '{"value": 5, "unit": "ms"}',
    '{"name": "password", "items": [{"value": "kept"}]}',
    '<r><div id="token-list"><b>ok</b></div></r>',
    '<r><e key="password"/>after</r>',
    '<r><e key="password"></e>after</r>',
    '<r xmlns:key="http://example.test/tokens" xmlns:name="urn:secret"><b>ok</b></r>',
    "<r><p><name>region</name><value>eu</value></p></r>",
    "<r><name>token</name> and <b>kept</b></r>",
    '<r><p name="region" value="eu"/></r>',
    '{name: "region", value: "eu"}',
    "{'name': 'region', 'value': 'eu', 'b': b'x'}",
    "{'hostname': 'token-1', 'value': 5}",
    "{'value': 5, 'unit': 'ms'}",
    "{'items': [{'name': 'password'}, {'value': 'kept'}]}",
    # What a string or a list holds is no field's name, and without quotes only an object has fields.
    "{note: 'x, value: 5, name: password policy'}",
    "{'a': ['name: password', 'value: kept']}",
    "- name: password policy\n  value: kept",
    "name: password policy, value: kept",
    "{a: 1} name: password policy, value: kept",
    # What stands between two strings is not the end of a text.
    '{"a": {value: 5, other: "x"}}',
    # Text in an attribute is no attribute, and an element that holds another element gives no name.
    "<r><p title=\"name='password'\" value=\"eu\"/></r>",
    "<r><name><b>password</b></name><value>eu</value></r>",
    "{note: 'name: token', value: 5}",
    "['a', 'name: token', 'value: 5']",
    # A quote that is never closed takes no value before it, and one that a string in double quotes parts is closed.
    "{value: 5, note: 'tis}",
    "{value: ['a token \"x\"'], unit: 5}",
    # A value before a string is not cut off there.
    "{value: 5, other: 'tokens'}",
])
def test_pairs_and_fields_that_name_no_secret_are_shown_as_they_were(text):
    assert record_and_request_body(text) == [text] * 2
    for shape, carried, expected in in_json(text, text):
        if shape != "name":
            assert record_and_request_body(carried) == [expected] * 2, shape


@pytest.mark.parametrize("text, shown", [
    ('[{"name": "region", "value": "eu"}, {"name": "password", "value": "SEC1"}]',
     '[{"name": "region", "value": "eu"}, {"name": "password", "value": "%s"}]'),
    ('{"name": "password", "id": 5, "description": "kept", "default": "SEC1"}',
     '{"name": "password", "id": 5, "description": "kept", "default": "%s"}'),
    ('{"name": "region", "value": "eu", "item": {"key": "secret", "value": "SEC1"}}',
     '{"name": "region", "value": "eu", "item": {"key": "secret", "value": "%s"}}'),
    ('{"name": "password", "value": {"name": "region", "value": "SEC1"}, "note": "kept"}',
     '{"name": "password", "value": "%s", "note": "kept"}'),
    # A name or a value written as a link or with a space is read all the same.
    ('{"Key": "DB PASSWORD", "Value": "SEC1"}', '{"Key": "DB PASSWORD", "Value": "%s"}'),
])
def test_only_the_value_beside_a_sensitive_name_is_hidden(text, shown):
    assert record_and_request_body(text) == [shown % MASK] * 2
    for shape, carried, expected in in_json(text, shown % MASK):
        if shape in ("field", "nested"):
            # In a string a hidden object leaves no quotes around the mask, as a document written again does.
            unquoted = [found.replace('\\"%s\\"' % MASK, MASK) for found in [expected] + record_and_request_body(carried)]
            assert unquoted == [unquoted[0]] * 3, shape


@pytest.mark.parametrize("text, shown", [
    # A value in single quotes ends at its own closing quote, a double quote in it or not.
    ('{"name":"password","value":\'SEC1\',"b":"kept",}', '{"name":"password","value":\'%s\',"b":"kept",}'),
    ('{"name":"password","value":\'SEC1", SEC2\',}', '{"name":"password","value":\'%s\',}'),
    # A harmless name read after the sensitive one does not take it back.
    ('{"name":"password","key":"region","value":"SEC1",}', '{"name":"password","key":"region","value":"%s",}'),
    ('<p name="password" key="region" value="SEC1"/>', '<p name="password" key="region" value="%s"/>'),
    ("<p><name>password</name><key>region</key><value>SEC1</value></p>",
     "<p><name>password</name><key>region</key><value>%s</value></p>"),
    # An id read behind a name does not take back that the element is named.
    ('<e key="password" id="token-field">SEC1</e>', '<e key="password" id="token-field">%s</e>'),
    # An element that names itself says nothing about what stands beside it.
    ('<p><e key="password">token</e><value>eu</value></p>', '<p><e key="password">%s</e><value>eu</value></p>'),
    # An empty name element gives no name: the one of a cut-off value may still follow.
    ("<p><value>SEC1</value><name></name>", "<p><value>%s</value><name></name>"),
    # A tag that another begins in, or a "/" before that one, ends at neither.
    ("<r><p <name>password</name><value>SEC1</value></r>", "<r><p <name>password</name><value>%s</value></r>"),
    ('<e key="password" x=/<b>SEC1</b></e>', '<e key="password" x=/%s</e>'),
    # One JSON string alone is read as what it holds, not as the text it is written as too.
    (json.dumps('<p name="password" value="SEC1"/>'), json.dumps('<p name="password" value="%s"/>')),
    # Behind an element HTML never closes, the text of one with a harmless name stays.
    ('<r><input name="region">eu<b>ok</b></r>', '<r><input name="region">eu<b>ok</b></r>'),
    # A quote that nothing closes: the attributes behind it are read as the rest of the tag is.
    ("<r title=\"x name='password' value='SEC1'>", "<r title=\"x name='password' value='%s'>"),
    # What is missing between two fields takes neither the name nor another field with it.
    ('{"value":"SEC1" "name":"password" "id":5}', '{"value":"%s" "name":"password" "id":5}'),
    ('{"name":"password" "value":"SEC1","b":"kept"}', '{"name":"password" "value":"%s","b":"kept"}'),
    ('{"name":password,"value":SEC1 SEC2,"b":"kept"}', '{"name":password,"value":%s,"b":"kept"}'),
    ('{"name":region,"value":"eu"}', '{"name":region,"value":"eu"}'),
    # A field that names no setting may hold such a word.
    ('{"note":password,"value":"eu",}', '{"note":password,"value":"eu",}'),
    # A quote in the value begins another field only when a field's name and a ":" follow it.
    ('{"name":"password","value":"SEC1"SEC2":5,}', '{"name":"password","value":"%s":5,}'),
    ('{"name":"password","value":"SEC1"SEC2value","b":5,}', '{"name":"password","value":"%s","b":5,}'),
    ('{"name":"password","value":"SEC1value":5,}', '{"name":"password","value":"%s":5,}'),
    # In single quotes what seems a field of its own is hidden as well, as it is in double quotes.
    ('{"name":"password","value":\'SEC1\'SEC2value\':5,}', '{"name":"password","value":\'%s\':%s}'),
    # Only a string says which setting this is not: the name is still to come.
    ('{"value":"SEC1","key":5,', '{"value":"%s","key":5,'),
    # HTML allows a "<" in quotes, and the name may stand behind it.
    ('<input value="SEC1<SEC2" name="password"><b>ok</b>', '<input value="%s" name="password"><b>ok</b>'),
    ('<r><e a="x<y" key="password">SEC1</e><b>ok</b></r>', '<r><e a="x%s</e><b>ok</b></r>'),
    ('<input value="SEC1>SEC2<SEC3" name="password"><b>ok</b>', '<input value="%s" name="password"><b>ok</b>'),
    ('<r><e a="x<y" key="region">eu</e><b>ok</b></r>', '<r><e a="x<y" key="region">eu</e><b>ok</b></r>'),
    # A quote never closed that seems to end in a later tag does not take back that the element is named.
    ('<r><e key="password" a="x>SEC1</e><e b="/></r>', '<r><e key="password" a="x>%s</e><e b="/></r>'),
    ('<r><e a="x<y" key="password"/><b>ok</b></r>', '<r><e a="x<y" key="password"/><b>ok</b></r>'),
    ('<input value="a<b" name="region"><b>ok</b>', '<input value="a<b" name="region"><b>ok</b>'),
    # An empty value hides nothing, and no other attribute than a name field says which setting a tag is.
    ('{"name":"password","value":"",}', '{"name":"password","value":"",}'),
    ('<r><p type="password" title="the token" value="eu"/></r>', '<r><p type="password" title="the token" value="eu"/></r>'),
    # Cut off in a quote that is never closed: the text is read as cut off in it, too, with no bracket behind it.
    ('{"value":\'SEC1, "name":"region"', '{"value":\'%s'),
])
def test_a_pair_hides_its_value_and_no_more(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


def test_a_text_longer_than_any_name_does_not_name_the_value_beside_it():
    text = "<r><name>" + "a token " * 200 + "</name><value>eu</value></r>"
    assert tc.mask_text(text, NONE) == text


def test_each_name_of_a_name_field_and_of_a_value_field_is_read():
    words = ("parameter", "param", "property", "prop", "attribute", "attr", "setting", "option", "config",
             "header", "field", "variable", "var", "env", "item", "tag", "entry", "cookie")
    names = ["name", "key", "id", "label", "k", "@name"]
    for word in words:
        names += [word, word.title() + "Key", word + "_name", word.upper() + "-KEY", word + ".Name"]
    values = ["value", "values", "Value", "newValue", "string_value", "PARAMETER-VALUES", "val", "v", "content",
              "default", "@value", "#text"]
    pairs = [(name, "value") for name in names] + [("k", value) for value in values]
    for name, value in pairs:
        assert "SEC1" not in tc.mask_text(json.dumps({name: "password", value: "SEC1"}), NONE), (name, value)
        near = json.dumps({name: "password", value: "SEC1"})[:-1] + ",}"
        assert "SEC1" not in tc.mask_text(near, NONE), (name, value)
        if name[0] == "@" or value[0] in "@#":
            continue
        for text in ('<p %s="password" %s="SEC1"/>' % (name, value),
                     "<p><%s>password</%s><%s>SEC1</%s></p>" % (name, name, value, value)):
            assert "SEC1" not in tc.mask_text(text, NONE), text


_HOSTILE_PAIRS = [
    '{"name":"password","value":"x"},' * 4000, '{"name":"password","value":' * 4000,
    '{"name":"password","value":' * 4000 + "}" * 4000, '"value":"' * 12000, '"value"' + " " * 100000,
    '"' + (" " * 40 + '"') * 4000, '{"value":[' * 10000, '<e name="password" value="x"/>' * 4000,
    '<e name="password">' * 6000, '<e name="password">' * 5000 + "</e>" * 5000, "<name>password</name><value>x</value>" * 3000,
    "<e " + 'name="password" value="x" ' * 4000 + ">", '<e name="password" value="' * 4000,
    # Sections that are never closed, before a long tail: the end of each is looked for once.
    "<v>" + "<![CDATA[" * 20000 + "]" * 500000, '<input name="password">' * 6000,
    ("<name>" + "a&amp;" * 250 + "</name>") * 40,
    # Single quotes that nothing closes, and very many that are: the last is looked for once.
    "\"value\":'" * 12000, "\"value\":'a'," * 12000,
    # Very many elements of HTML's names that the text closes: which it closes is looked up once.
    "<v>" + "<br></br>" * 6000,
    # Values in no quotes, each running to the end of the text, and fields with no comma between them.
    # Field names in no double quotes: strings, names and quotes that nothing closes, and strings in strings.
    "{'name': 'password', 'value': 'x'}," * 3000, "{name: " * 8000, ",\"a:" * 15000, "{'value': '" * 6000,
    "{'p': '{" * 7000, "{value: ['" * 6000, "{name:'a' " * 6000,
    '"value": a ' * 12000, '"name":password ' * 8000, '"value":"a" ' * 12000, '<e a="<" ' * 12000,
]


@pytest.mark.parametrize("text", _HOSTILE_PAIRS, ids=range(len(_HOSTILE_PAIRS)))
def test_masking_hostile_pairs_takes_linear_time(text):
    # CPU time, not the clock: a busy host makes a test wait for a core.
    for body in (text, json.dumps({"v": text}) + "\n{}"):
        started = time.process_time()
        tc.mask_text(body, NONE)
        assert time.process_time() - started < 2


def test_very_many_open_tags_brackets_and_attributes_of_pairs_take_little_memory():
    # A record kept for each element or bracket that is open was nearly 200 bytes for every one.
    for text, limit in (("<r " + 'name="password" value="x" ' * 10000 + ">", 5), ("<a>" * 30000 + "<v>x</v>", 3),
                        ('"value": 1, ' + "[" * 100000, 3)):
        tracemalloc.start()
        try:
            tc.mask_text(text, NONE)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < limit * 1000000, (text[:24], peak)


def test_a_discovered_item_that_is_a_link_is_hidden_in_labels_and_messages():
    label = "item 1 of 2 (id /x?page=2&access_token=abc)"
    exchange = tc.Exchange("collect_url", label, 1, 0, "GET", "https://h.example/x", [], None)
    exchange.error = label + ": failed"
    answer = tc.public_result([exchange], [], 0, [label], [label + ": failed: HTTP 500"], False, label,
                              1, 2, NONE, frozenset(), cut_short=[label])
    hidden = "item 1 of 2 (id /x?page=2&access_token=%s)" % MASK
    assert (answer["exchanges"][0]["item"], answer["exchanges"][0]["error"]) == (hidden, hidden + ": failed")
    assert (answer["notes"], answer["cut_short"], answer["message"]) == ([hidden], [hidden], hidden)
    assert answer["messages"] == [hidden + ": failed: HTTP 500"]


def test_a_link_in_a_form_value_is_hidden_raw_and_percent_encoded():
    form = "application/x-www-form-urlencoded"
    assert tc.mask_text("next=https://h/x?access_token=abc&page=2", NONE, form) == \
        "next=https://h/x?access_token=%s&page=2" % MASK
    assert tc.mask_text("next=https%3A%2F%2Fh%2Fx%3Faccess_token%3Dabc%26p%3D1&q=2", NONE, form) == \
        "next=https%%3A%%2F%%2Fh%%2Fx%%3Faccess_token%%3D%s%%26p%%3D1&q=2" % MASK


def test_a_link_inside_a_url_is_hidden_in_a_parameter_and_a_fragment():
    assert tc.mask_url("https://h.example/p?next=https%3A%2F%2Fh%2Fx%3Ftoken%3Dabc&page=2", NONE) == \
        "https://h.example/p?next=https%%3A%%2F%%2Fh%%2Fx%%3Ftoken%%3D%s&page=2" % MASK
    assert tc.mask_url("https://h.example/p?page=2#access_token=abc", NONE) == \
        "https://h.example/p?page=2#access_token=%s" % MASK
    assert tc.mask_url("https://h.example/p#access_token=abc", NONE) == \
        "https://h.example/p#access_token=%s" % MASK


def test_an_account_secret_in_a_link_is_hidden_whole_although_it_holds_separators():
    for secret in ("p@ss w/ord&1", "one two", "a;b", "a#b", 'a"b', "a<b"):
        body = json.dumps({"next": "/x?token=" + secret + "&p=1"})
        shown = json.loads(tc.mask_text(body, redactor(secret)))["next"]
        assert shown == "/x?token=%s&p=1" % MASK, (secret, shown)
        keys = json.loads(tc.mask_text(json.dumps({"/x?token=" + secret: 1}), redactor(secret)))
        assert list(keys) == ["/x?token=" + MASK], (secret, keys)


def test_a_link_used_as_a_field_name_is_hidden_and_two_that_become_equal_both_show():
    body = json.dumps({"/x?token=abc": 1, "/x?token=def": 2, "/x?token=jkl": 3,
                       "/y": {"/y?token=ghi": 4}, "plain": 5})
    shown = json.loads(tc.mask_text(body, NONE))
    # Each name holds "token", so its value is hidden as before; the three fields are all there.
    assert shown == {"/x?token=" + MASK: MASK, "/x?token=%s (2)" % MASK: MASK,
                     "/x?token=%s (3)" % MASK: MASK, "/y": {"/y?token=" + MASK: MASK}, "plain": 5}
    # A name already there is not overwritten either.
    body = json.dumps({"/x?token=%s (2)" % MASK: 0, "/x?token=a": 1, "/x?token=b": 2})
    assert len(json.loads(tc.mask_text(body, NONE))) == 3


def test_a_field_with_a_sensitive_name_holding_a_link_is_still_hidden_whole():
    assert json.loads(tc.mask_text('{"token_url": "/x?page=1"}', NONE)) == {"token_url": MASK}


@pytest.mark.parametrize("text", [
    "see https://h/token/x?page=2&sort=name",
    "AT&T; a?b=c",
    "see https://h/x?token=&page=2",
    "empty: ?token=",
    "<a href='/x?token='>n</a>",
    "{'u': '/x?token=', 'a': 1}",
    "a;token='********' c",
    "tokens of the day: 12",
])
def test_a_text_with_no_sensitive_link_value_is_shown_as_before(text):
    assert tc.mask_text(text, NONE, "text/plain") == text
    body = json.dumps({"v": text, "n": 5, "z": None})
    assert json.loads(tc.mask_text(body, NONE)) == {"v": text, "n": 5, "z": None}


def test_a_value_that_is_no_bare_query_is_not_read_as_one():
    body = json.dumps({"v": "https://h/token/a=b"})
    assert json.loads(tc.mask_text(body, NONE)) == {"v": "https://h/token/a=b"}


def test_the_links_of_loose_text_are_read_after_its_pairs():
    # Masked first, the link would take the backslash of \' and leave a quote that ends the pair.
    assert tc.mask_text("password='p ?token=abc\\' tail'", NONE, "text/plain") == "password='%s'" % MASK


def test_a_quoted_value_after_a_separator_keeps_both_quotes():
    assert tc.mask_text("a;token='a b' c", NONE, "text/plain") == "a;token='%s' c" % MASK


def test_half_a_surrogate_pair_in_a_link_does_not_break_the_answer():
    for body in ('{"next": "/x?token=\\ud800a", "p": "/x?to\\ud800ken=b&token\\ud800=c"}',
                 '{"/x?token=\\ud800": 1, "/x?token\\ud800=a": 2}'):
        shown = tc.mask_text(body, NONE)
        shown.encode("utf-8")
        assert "\\ud800" not in shown and MASK in shown
    tc.mask_url("https://h.example/?token=\ud800&\udfff=1", NONE).encode("utf-8")


@pytest.mark.parametrize("text", [
    "?" * 200000,
    "?" + "a" * 200000,
    "?token%3D" * 40000,
    "?token%3Dx%26" * 10000,
    "&token=a " * 20000,
    "%" + "25" * 100000,
    "?token%" + "25" * 50000 + "3D" + "%26" * 50000,
    "?token=" + "'" * 200000,
    "?token='" * 40000,
    "?" + "%5F" * 60000 + "=1",
    "?token=" + "%2526" * 40000,
    "?token=" + "&#47;" * 40000,
    "?token=" + ")" * 200000,
    # Not fewer: at 12,000 repeats, a masking that looks again from each mark for the end of a section
    # that has none stays under the limit.
    "<token><![CDATA[" * 40000,
    # Closed sections and no closing tag: after one tag, one tag each, one tag inside each section,
    # and many tags inside the first; then a closing tag that never ends, for many tags.
    "<token>" + "<![CDATA[x]]>" * 16000,
    "<token><![CDATA[x]]>" * 10000,
    "<![CDATA[<token><![CDATA[x]]>" * 8000,
    "<token><![CDATA[" * 6000 + "]]>" + "<![CDATA[x]]>" * 8000,
    "<token><![CDATA[" * 6000 + "]]></token" + " " * 100000,
    # Sections that are never closed: each at a closing tag of its own, and of many names at once.
    "<token><![CDATA[a<b</token>" * 8000,
    "".join("<token%d><![CDATA[" % n for n in range(8000)) + "</token0>" * 8000,
    # Quoted values: closed, closed for harmless names, never closed, escaped, and in links.
    'token="a&b"&' * 10000,
    '&a="b' * 40000,
    "&token='" + 'a="b&c=' * 20000,
    'token="' + '\\"&' * 30000,
    'a:"' + "&token:'" * 10000,
    '?token="a' * 20000 + '\\"',
    '?token=\\"a' * 10000,
    # Elements the text stops in: many open before a long tail, in plain text and in a closing tag
    # that never ends; and many inside one long run of sections that a tag follows.
    "<token>a<" * 12000 + " " * 100000,
    "<token><![CDATA[" * 6000 + "]]>" + "<![CDATA[x]]>" * 8000 + "<b/>",
    "<token>a</token" * 14000,
    # The search for an element's own closing tag: many of one name inside each other, closed or one
    # short; comments never closed; many empty names and a closing tag for one; and an element after
    # which the pairs are looked at again.
    "<token>" * 12000 + "</token>" * 12000,
    "<token>" * 12000 + "</token>" * 11999,
    "<token><!--" * 16000,
    "".join("<token%d/>" % n for n in range(12000)) + "</token0>" * 12000,
    "<token/><token>a</token>" * 8000 + "</token>" * 8000,
    "<token>a</token>" * 8000 + "token='a",
    'password:"a' + "<token>b</token>" * 12000 + '"',
    "<token>" + "<token " + '""' * 80000 + ">",
    "<token />" + "a" * 100000 + "<token />" * 10000,
    # A prefix that is a sensitive word makes no element by its name, so only the search for what
    # the text stops in reads these: many before a long tail, and many inside one run of sections.
    "<token:Value>a<" * 6000 + " " * 50000,
    "<token:Value><![CDATA[" * 6000 + "]]>" + "<![CDATA[x]]>" * 8000 + "<b/>",
    # Empty elements whose closing tag stands in one of many comments, closed or not, and long tags.
    "<token />" + "<!-- </token> -->" * 12000,
    "<token />" + "<!-- </token>" * 16000,
    "".join("<token%d />" % n for n in range(8000)) + "".join("<!-- </token%d> -->" % n for n in range(8000)),
    "<token " + "a" * 200000,
    ("<token " + "a='1' " * 1500) * 10 + ">",
    # Many empty elements of one name before many comments that each hold one with a closing tag; and
    # before one that is never closed and many closing tags.
    "<token />" * 6000 + "<!-- <token />a</token> -->" * 4000,
    "<token />" * 12000 + "<secret>" + "</token>" * 12000,
    # The same before a comment that is never closed and many closing tags.
    "<token />" * 12000 + "<!--" + "a</token>" * 12000,
    # Tags and their attributes: quotes of each kind opened in one tag and closed in another or not at
    # all, escaped quotes, tags inside a value, and many strings' worth of escaped quotes.
    "<r a='<r b=\"" * 6000,
    '<r " b="' * 6000,
    '<r password="' + '\\"' * 40000,
    "<r password=\"<r b='" * 4000,
    "<r " + "\"'" * 40000,
    "<r " + 'password="x" ' * 10000,
    '<\\"' * 15000,
], ids=range(57))
def test_masking_links_in_hostile_text_takes_linear_time(text):
    # CPU time, not the clock: on a host busy with other runs the wait for a core took one of these
    # past its limit. A scan that is not linear spends CPU, so it is still caught.
    # The texts are short on purpose, every unit run pays for them: keep a new one to about a second.
    # A URL is not tried beside the form: mask_url reads it with the function that reads a form.
    for body, content_type in [(body, "") for body in _hostile_bodies(text)] + [(text, _FORM_TYPE)]:
        started = time.process_time()
        tc.mask_text(body, NONE, content_type)
        assert time.process_time() - started < 2


def test_a_long_run_with_no_equals_sign_takes_little_memory():
    # A response may be 16 MiB and is masked before it is cut: state kept for every character of
    # a would-be parameter name was 65 bytes each.
    deep = "25" * 500000
    for text in ("?" + "a" * 1000000, "%" + deep, "?a%" + deep, "?token%" + deep + "3Dabc",
                 "?token=%" + deep):
        tracemalloc.start()
        try:
            tc.mask_url(text, NONE)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 20 * 1000000, (text[:12], peak)
    name = "a" * 195 + "token"
    assert tc.mask_url("https://h.example/p#%s=abc" % name, NONE) == "https://h.example/p#%s=%s" % (name, MASK)


def test_the_attributes_and_strings_of_a_long_text_take_little_memory():
    # Many attributes in one tag, and a string that is nearly all escapes, which is read for the XML in
    # it: state kept for each escape was over 100 bytes a character.
    for text in (json.dumps({"p": "<r " + 'password="x" ' * 50000 + ">"}),
                 json.dumps("<b>" + "\\" * 200000),
                 json.dumps('<r password="x"/>' + '"' * 200000)):
        tracemalloc.start()
        try:
            tc.mask_text(text, NONE)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 20 * 1000000, (text[:24], peak)


def test_very_many_field_names_that_become_equal_take_linear_time():
    body = json.dumps({"?token=%d" % n: n for n in range(60000)})
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    shown = json.loads(tc.mask_text(body, NONE))
    assert time.process_time() - started < 10
    assert len(shown) == 60000 and "?token=%s (60000)" % MASK in shown


def test_a_link_cut_by_the_length_limit_shows_no_part_of_its_token():
    token = "Zq9xW7vK5mJ3hN1b"
    for offset in range(tc.MAX_TEXT - len(token) - 30, tc.MAX_TEXT + 2):
        record = json.dumps({"p": "a" * offset, "next": "/x?access_token=" + token})
        shown = tc.public_result([], [record], 1, [], [], True, "ok", 1, 2, NONE, frozenset())
        text = shown["records"][0]["text"]
        assert token[:3] not in text, (offset, text[-60:])


# ------------------------------------------------- JSON percent-encoded in a parameter

_FORM_TYPE = "application/x-www-form-urlencoded"


def _quoted(text):
    return urllib.parse.quote(text, safe="")


def _plain(text):
    """``text`` with every level of percent-encoding taken off: what a reader could make of it."""
    for _round in range(25):
        text = urllib.parse.unquote_plus(text)
    return text


_ENCODINGS = {
    "quote": _quoted,
    "quote_plus": urllib.parse.quote_plus,
    "lower case, every byte": lambda text: "".join("%%%02x" % byte for byte in text.encode("utf-8")),
    "as encodeURI": lambda text: urllib.parse.quote(text, safe=";,/?:@&=+$-_.!~*'()#"),
    "quotes only": lambda text: text.replace("%", "%25").replace('"', "%22").replace(" ", "%20"),
    "twice": lambda text: _quoted(_quoted(text)),
    # In part: a server decodes the parameter first, so it reads the same JSON in each of these.
    "all but the quotes": lambda text: urllib.parse.quote(text, safe="\"'"),
    "all but the quotes and brackets": lambda text: urllib.parse.quote_plus(text, safe="\"'{}[]"),
    "colons only": lambda text: text.replace("%", "%25").replace(":", "%3A").replace(" ", "+"),
}
_PARAMETER_PLACES = {
    "declared form": lambda value: tc.mask_text("a=1&p=%s&b=2" % value, NONE, _FORM_TYPE),
    "guessed form": lambda value: tc.mask_text("a=1&p=%s&b=2" % value, NONE),
    "query": lambda value: tc.mask_url("https://h/x?a=1&p=%s&b=2" % value, NONE),
    "fragment": lambda value: tc.mask_url("https://h/x#p=%s&b=2" % value, NONE),
    "path": lambda value: tc.mask_url("https://h/x/%s/y" % value, NONE),
    "link in a JSON string": lambda value: tc.mask_text(json.dumps({"n": "/x?a=1&p=%s&b=2" % value}), NONE),
    "nearly valid JSON": lambda value: tc.mask_text(json.dumps({"n": "/x?a=1&p=%s&b=2" % value}) + ",", NONE),
    "XML attribute": lambda value: tc.mask_text('<r><a href="/x?p=%s&amp;b=2"/><b>eu</b></r>' % value, NONE),
    "braces and no quote": lambda value: tc.mask_text("{p=%s}" % value, NONE),
    "plain text": lambda value: tc.mask_text("see /x?p=%s&b=2 for it" % value, NONE),
    "message": lambda value: tc.public_result(
        [], [], 0, [], ["item 1 (id /x?p=%s&b=2): failed" % value], False, "", None, None, NONE,
        frozenset())["messages"][0],
}
# Each holds SECRET, or the number 123456, as the value of a sensitive field.
_SECRET_DOCUMENTS = [
    '{"password":"SECRET","id":5}', '{"password":123456}', '{"tokens":["SECRET",{"a":"SECRET"}],"id":5}',
    '{"token":{"a":"SECRET"},"id":5}', '{"name":"password","value":"SECRET"}',
    '{"value":"SECRET","name":"api_key"}', '{"p":"{\\"password\\":\\"SECRET\\"}"}',
    '[{"a":1},{"password":"SECRET \u00e9"}]', '{"password":"a&b=SECRET"}', '{"password":"a+b%20 \\" SECRET"}',
    "{'password': 'SECRET'}", '{password: SECRET, id: 5}', '{"password":"SECRET', '{"password":"\u00e9&SECRET',
    '"password":"SECRET"}', '{"next":"/x?token=SECRET&page=2"}', '{"x":"<token>SECRET</token>"}',
    '["token=SECRET"]', '{"pass\\u0077ord":"SECRET"}', '{"a":1}}, "password":"SECRET"}',
    '{"note":"login: password: SECRET"}',
]


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
@pytest.mark.parametrize("document", _SECRET_DOCUMENTS, ids=range(len(_SECRET_DOCUMENTS)))
def test_a_secret_in_percent_encoded_json_is_hidden_wherever_the_parameter_stands(document, encoding):
    secret = "123456" if "123456" in document else "SECRET"
    value = _ENCODINGS[encoding](document)
    assert secret in _plain(value)
    shown = {place: show(value) for place, show in _PARAMETER_PLACES.items()}
    # A message is read for JSON only where a quote behind a bracket says it is JSON: the app's own name ${token}.
    if (document.startswith("{password") and value.startswith("{")) or (
            document.startswith('"') and value.startswith('"')):
        del shown["message"]
    assert {place: text for place, text in shown.items() if secret in _plain(text) or MASK not in text} == {}


@pytest.mark.parametrize("document, shown", [
    ('{"user":"bob","password":"abc","id":5}', ('{"user":"bob","password":"', '","id":5}')),
    ('{"password": "a b"}', ('{"password": "', '"}')),
    ('{"token":{"a":"x"},"id":5}', ('{"token":', ',"id":5}')),
    ('[{"api_key":[1,2]},"eu"]', ('[{"api_key":', '},"eu"]')),
    ('{"name":"password","value":"abc","id":5}', ('{"name":"password","value":"', '","id":5}')),
    ('{"password":"a&b=c","id":5}', ('{"password":"', '","id":5}')),
    ('{"password":"caf\u00e9","city":"Z\u00fcrich"}', ('{"password":"', '","city":"Z\u00fcrich"}')),
], ids=range(7))
def test_only_the_secret_inside_encoded_json_is_replaced_and_the_rest_stays_as_sent(document, shown):
    for encode in (_quoted, urllib.parse.quote_plus):
        value, hidden = encode(document), MASK.join(encode(part) for part in shown)
        assert tc.mask_text("a=1&p=%s&b=2" % value, NONE, _FORM_TYPE) == "a=1&p=%s&b=2" % hidden
        assert tc.mask_url("https://h/x?a=1&p=%s&b=2" % value, NONE) == "https://h/x?a=1&p=%s&b=2" % hidden
        assert tc.mask_text('{"next": "/x?p=%s&b=2"}' % value, NONE) == '{"next": "/x?p=%s&b=2"}' % hidden


@pytest.mark.parametrize("times", [1, 2, 7, 8, 9, 20])
def test_json_encoded_over_and_over_is_read_to_a_limit_and_hidden_whole_below_it(times):
    value = '{"password":"SECRET","u":"bob"}'
    for _ in range(times):
        value = _quoted(value)
    shown = tc.mask_url("https://h/x?p=%s&b=2" % value, NONE)
    assert shown.startswith("https://h/x?p=") and shown.endswith("&b=2")
    assert "SECRET" not in _plain(shown) and MASK in shown
    assert ("bob" in _plain(shown)) == (times <= tc.MAX_STRINGS_DEEP)
    # A JSON string around it counts as one of the eight.
    shown = json.loads(tc.mask_text(json.dumps({"n": "/x?p=%s&b=2" % value}), NONE))["n"]
    assert "SECRET" not in _plain(shown) and shown.endswith("&b=2")
    assert ("bob" in _plain(shown)) == (times <= tc.MAX_STRINGS_DEEP - 1)


@pytest.mark.parametrize("document", [
    '{"user":"bob","password":"ZQXJ ZQXJ","id":5}', '{"token":["ZQXJ",{"a":"ZQXJ&ZQXJ"}]}',
    '{"value":"ZQXJ","name":"secret"}',
], ids=range(3))
def test_encoded_json_cut_off_anywhere_shows_no_part_of_its_secret(document):
    value = _quoted(document)
    after = "&q=" + _quoted('{"u":"bob"}')
    shown = []
    for end in range(len(value) + 1):
        for cut in (value[:end], value[:end] + after):
            for place in ("declared form", "guessed form", "query", "link in a JSON string", "message"):
                text = _PARAMETER_PLACES[place](cut)
                if "Z" in _plain(text) or "XJ" in _plain(text):
                    shown.append((place, cut, text))
    assert shown == []


@pytest.mark.parametrize("text", [
    "https://h/x?filter={\"password\":\"%s\",\"u\":\"bob\"}&page=2",
    "https://h/x?filter={\"password\":\"%s\"}",
    "https://h/x?a=1&filter=[{\"token\":\"%s\"}]&page=2",
], ids=range(3))
@pytest.mark.parametrize("secret", ["abc", "a&bc", "a;b&c=1", "a#b"])
def test_json_written_without_encoding_in_a_query_or_a_form_is_hidden(text, secret):
    assert tc.mask_url(text % secret, NONE) == text % MASK
    form = text.partition("?")[2]
    assert tc.mask_text(form % secret, NONE, _FORM_TYPE) == form % MASK


def test_json_in_a_url_ends_where_its_path_query_or_fragment_does():
    url = 'https://h/x/{"token":"%s"}?f={"token":"%s"}#[{"token":"%s"}]'
    assert tc.mask_url(url % ("a", "b", "c"), NONE) == url % (MASK, MASK, MASK)


@pytest.mark.parametrize("times", [1, 2, 9])
def test_encoded_json_in_a_path_or_a_query_leaves_what_follows_it_in_the_url_readable(times):
    value, before, behind = '[{"password":"SECRET"}]', '[{"password":"', '"}]'
    for _ in range(times):
        value, before, behind = _quoted(value), _quoted(before), _quoted(behind)
    hidden = MASK if times > tc.MAX_STRINGS_DEEP else before + MASK + behind
    for url in ("https://h/x/%s?page=2&b=3#top", "https://h/x?p=%s#a=1", "/x?p=%s#a=1"):
        sent, shown = url.replace("%s", value), url.replace("%s", hidden)
        if times <= tc.MAX_STRINGS_DEEP or "?p=" in url:
            assert tc.mask_url(sent, NONE) == shown
            assert tc.mask_text(json.dumps({"n": sent}), NONE) == json.dumps({"n": shown})
        else:
            assert tc.mask_url(sent, NONE).endswith(MASK + "?page=2&b=3#top")


def test_a_question_or_a_hash_mark_in_a_string_of_encoded_json_does_not_end_it():
    for mark in "?#":
        value = '%7B%22value%22:%22a' + mark + 'b%22,%22unit%22:%22ms%22%7D'
        assert tc.mask_text("p=" + value, NONE, _FORM_TYPE) == "p=" + value
        secret = "%7B%22password%22:%22a]" + mark + "ZQXJ%22%7D"
        assert tc.mask_text("p=" + secret, NONE, _FORM_TYPE) == "p=%7B%22password%22:%22" + MASK + "%22%7D"


@pytest.mark.parametrize("url", [
    # A URL with no "?": its last character separates nothing, so the object is not read as one cut off.
    'https://h/x/{"value":"abc"}',
    'https://h/x/[{"value":"abc"}]',
], ids=range(2))
def test_json_at_the_end_of_a_url_with_no_query_is_not_read_as_cut_off(url):
    assert tc.mask_url(url, NONE) == url


def test_json_with_an_unencoded_ampersand_is_read_to_the_end_of_its_parameter_and_no_further():
    for text in ('f={"a":"x&y"}&q=password: abc', "f=\"a\":'x&y'&q=password: abc"):
        assert tc.mask_text(text, NONE, _FORM_TYPE) == text


def test_json_cut_off_at_the_quote_that_opens_a_value_does_not_break_the_answer():
    assert tc.mask_text('p={"value":\'', NONE, _FORM_TYPE) == 'p={"value":\'' + MASK


@pytest.mark.parametrize("value", [
    _quoted("password: abc"), _quoted("<token>abc</token>"), _quoted('{"user":"bob","n":[1,2]}'),
    _quoted('"exact phrase"'), "%5B%5D=password%3A+abc", "x&f%5Bid%5D=5&g%5B%22k%22%5D=password%3A+b",
    "%7Bid%7D", "100%", "%7", "%ZZ%22", "%FF%22%C3", _quoted(_quoted('{"user":"bob"}')),
], ids=range(12))
def test_an_encoded_value_that_holds_no_secret_is_shown_as_sent(value):
    for text, content_type in (("a=1&p=%s&b=2" % value, _FORM_TYPE), ("a=1&p=%s&b=2" % value, ""),
                               ('{"n": "/x?p=%s&b=2"}' % value, ""), ("see /x?p=%s&b=2 for it" % value, "")):
        assert tc.mask_text(text, NONE, content_type) == text
    url = "https://h/x?a=1&p=%s&b=2#p=%s" % (value, value)
    assert tc.mask_url(url, NONE) == url


@pytest.mark.parametrize("value", [
    # A letter outside ASCII holds a byte that is white space on its own (%A0, %85): the value goes on.
    _quoted('{"note":"token=\u00e0ZQXJ"}'), _quoted('{"note":"token=\u00c5ZQXJ"}'),
    # Escapes that are none, and bytes that are no text.
    "%7B%22password%22%3A%22ZQXJ%ZZ%7%22%7D%", "%7B%22password%22%3A%22%FF%FEZQXJ%C3%22%7D",
    # A backslash that another reading takes for the start of an escape.
    "\\%22password%22%3A%22ZQXJ%22", "\\%7B%22password%22%3A%22ZQXJ%22%7D",
])
def test_encoded_json_that_is_hard_to_read_shows_no_part_of_its_secret(value):
    for text in ("p=" + value, 'say "p=%s' % value, "see /x?p=%s" % value, '{"a": "b", /x?p=%s' % value):
        for content_type in ("", _FORM_TYPE):
            shown = tc.mask_text(text, NONE, content_type)
            assert "ZQ" not in _plain(shown) and MASK in shown, (text, content_type)


@pytest.mark.parametrize("left", [" ", "\"", "<", ">", "{", "["], ids=range(6))
def test_a_parameter_is_read_whole_where_something_in_it_was_left_unencoded(left):
    value = "%%7B%%22password%%22%%3A%%22%s%%22%%7D"
    for text in ("a=1&p=%s&b=2", "a=1&p=%s"):
        sent, hidden = text % (value % ("ab" + left + "ZQXJ")), text % (value % MASK)
        assert tc.mask_text(sent, NONE, _FORM_TYPE) == hidden
        assert tc.mask_url("https://h/x?" + sent, NONE) == "https://h/x?" + hidden
        # The path and the fragment, which end at the "?" and begin at the "#", are read whole as well.
        assert tc.mask_url("https://h/x#" + sent, NONE) == "https://h/x#" + hidden
        assert tc.mask_url("https://h/%s?a=1" % sent, NONE) == "https://h/%s?a=1" % hidden


def test_a_text_that_looks_like_a_form_hides_a_secret_behind_a_tag_mark_left_unencoded():
    for left in "<>":
        shown = tc.mask_text("a=1&p=%7B%22password%22%3A%22ab" + left + "ZQXJ%22%7D&b=2", NONE)
        assert "ZQ" not in shown and shown.startswith("a=1&p=%7B%22password%22%3A%22" + MASK), shown


def test_in_other_text_than_a_form_or_a_url_a_space_ends_a_parameter_as_the_readme_says():
    text = "see /x?p=%7B%22password%22%3A%22ab cd%22%7D"
    assert tc.mask_text(text, NONE) == text.replace("ab", MASK)


@pytest.mark.parametrize("value, shown", [
    # The secret holds an "&" that was not encoded, its name was cut off, and the brackets of the next parameter
    # close the object.
    ('%7B%22value%22:%22ab&ZQXJ&q=%7B%22u%22%3A%22bob%22%7D', '%7B%22value%22:%22' + MASK + '%22u%22%3A%22bob%22%7D'),
    ('%7B%22value%22:%5B%22ab&c%22,%22ZQXJ%22&q=%7B%22u%22%3A%22bob%22%7D', '%7B%22value%22:' + MASK),
    ("%7B'value':'ab&ZQXJ,%20ZQXJ&q=%7B%22u%22%3A%22bob%22%7D", "%7B'value':'" + MASK),
    # Nothing cut off: only the value goes, whole.
    ('%7B%22value%22:%22a&b%22,%22name%22:%22password%22%7D',
     '%7B%22value%22:%22' + MASK + '%22,%22name%22:%22password%22%7D'),
    ('%7B%22name%22:%22password%22,%22value%22:%22a&b%22,%22id%22:5%7D',
     '%7B%22name%22:%22password%22,%22value%22:%22' + MASK + '%22,%22id%22:5%7D'),
    # A field with no bracket before it.
    ('%22password%22:%22ab&ZQXJ%22,%22id%22:5', '%22password%22:%22' + MASK + '%22,%22id%22:5'),
    ("%22token%22:'ab&ZQXJ'", "%22token%22:" + MASK),
    ('%22password%22:%5B%22a&b%22,%22ZQXJ%22%5D,%22id%22:5', '%22password%22:' + MASK + ',%22id%22:5'),
    ('%22password%22:123&b=2', '%22password%22:' + MASK + '&b=2'),
    # Behind another value, hidden for its own name, and one in no quotes with a bracket in it.
    ('%5B%7B%22name%22:%22password%22,%22value%22:%22x%22%7D,%7B%22value%22:%22ab&ZQXJ&q=%7B%22u%22%3A%22bob%22%7D',
     '%5B%7B%22name%22:%22password%22,%22value%22:%22' + MASK + '%22%7D,%7B%22value%22:%22' + MASK
     + '%22u%22%3A%22bob%22%7D'),
    ('%7B%22value%22:ab&c%7DZQXJ', '%7B%22value%22:' + MASK),
    # A field with no bracket before it whose name holds a colon, an escape or very many characters.
    ('%22wsse:Password%22:%22ab&ZQXJ%22,%22id%22:5', '%22wsse:Password%22:%22' + MASK + '%22,%22id%22:5'),
    ('%22wsse%3APassword%22%3A%22ab]?ZQXJ%22', '%22wsse%3APassword%22%3A%22' + MASK + '%22'),
    ('%22wsse%3APassword%22%3A%22ab%7D#ZQXJ%22', '%22wsse%3APassword%22%3A%22' + MASK + '%22'),
    ('%22pass%5Cu0077ord%22:%22ab&ZQXJ%22', '%22pass%5Cu0077ord%22:%22' + MASK + '%22'),
    ('%22password' + 'x' * 300 + '%22:%22ab]?ZQXJ%22', '%22password' + 'x' * 300 + '%22:%22' + MASK + '%22'),
    # One behind other fields, with a "&" in one of them too, or behind an object.
    ('%22id%22:5,%22password%22:%22ab&ZQXJ%22', '%22id%22:5,%22password%22:%22' + MASK + '%22'),
    ('%22u%22:%22x&y%22,%22password%22:%22ab&ZQXJ%22,%22id%22:5',
     '%22u%22:%22x&y%22,%22password%22:%22' + MASK + '%22,%22id%22:5'),
    ('%7B%22a%22:1%7D,%22password%22:%22ab}#ZQXJ%22', '%7B%22a%22:1%7D,%22password%22:%22' + MASK + '%22'),
    # In single quotes, closed and not.
    ("%22password%22:'ab]?Z,%20ZQXJ',%22id%22:5", '%22password%22:' + MASK + "',%22id%22:5"),
    ("%22password%22:'ab&ZQXJ", '%22password%22:' + MASK),
    # Quotes left as they are, and a space, a colon, a comma, a bracket, a backslash or a letter beside them encoded.
    ('{"password":+"ab&ZQXJ"}', '{"password":' + MASK + '}'),
    ('{"password":%20"ab&ZQXJ","id":5}', '{"password":' + MASK + ',"id":5}'),
    ('"password":"a%5C"&ZQXJ","id":5', '"password":"' + MASK + '","id":5'),
    ('{"password"%3A"ab&ZQXJ"}', '{"password"%3A"' + MASK + '"}'),
    ('"password"+:"ab&ZQXJ","id":5', '"password"+:"' + MASK + '","id":5'),
    ('{"id":5%2C"password"%20:"ab&ZQXJ"}', '{"id":5%2C"password"%20:"' + MASK + '"}'),
    ('{"pass%77ord":"ab&ZQXJ"}', '{"pass%77ord":"' + MASK + '"}'),
    ('%7B"password"%3A"ab&ZQXJ"%7D', '%7B"password"%3A"' + MASK + '"%7D'),
    ('{"token":%5B"ab&c",+"ZQXJ"%5D}', '{"token":' + MASK + '}'),
    ('{"value"%3A"ab&ZQXJ","name"%3A"password"}', '{"value"%3A"' + MASK + '","name"%3A"password"}'),
    ('{"password%22:%20"a}#ZQXJ"}', '{"password%22:%20"' + MASK + '"}'),
    # The quotes encoded once, the colon twice.
    ('%22password%22%253A%22ab&ZQXJ%22', '%22password%22%253A%22' + MASK + '%22'),
], ids=range(33))
def test_a_value_with_an_unencoded_ampersand_is_hidden_to_its_end(value, shown):
    for text, content_type in (("p=" + value, _FORM_TYPE), ("p=" + value, ""), ('{"n": "/x?p=%s"}' % value, "")):
        assert tc.mask_text(text, NONE, content_type) == text.replace(value, shown)
    assert tc.mask_url("https://h/x?p=" + value, NONE) == "https://h/x?p=" + shown


@pytest.mark.parametrize("space", ["%20", "+", "%0A", "%09"])
def test_a_field_with_no_bracket_and_an_encoded_space_before_its_value_is_hidden_to_its_end(space):
    value, shown = '"password":' + space + '"ab&ZQXJ"', '"password":' + MASK + '"'
    assert tc.mask_text("a=1&p=%s&b=2" % value, NONE, _FORM_TYPE) == "a=1&p=%s&b=2" % shown
    assert tc.mask_url("https://h/x?a=1&p=%s&b=2" % value, NONE) == "https://h/x?a=1&p=%s&b=2" % shown
    for text in ("a=1&p=" + value, json.dumps({"n": "/x?p=" + value}), '{"n": "/x?p=%s"}' % value):
        assert "ZQ" not in tc.mask_text(text, NONE)


@pytest.mark.parametrize("text", [
    'q="exact phrase"+token%3A+x', 'a["b"]=1&n=password%3A+abc', "{id}=5&n=password%3A+abc",
    'f={"u"%3A"bob"%2C"n"%3A[1%2C2]}&n=password%3A+abc', "q=it's+50%25+\"off\"+token%3A+x",
], ids=range(5))
def test_a_text_encoded_in_part_that_holds_no_secret_in_json_is_shown_as_sent(text):
    assert tc.mask_text(text, NONE, _FORM_TYPE) == text
    assert tc.mask_url("https://h/x?" + text, NONE) == "https://h/x?" + text
    held = json.dumps({"n": "/x?" + text})
    assert tc.mask_text(held, NONE) == held
    assert tc._line("id /x?" + text, NONE) == "id /x?" + text  # pylint: disable=protected-access


def test_half_a_surrogate_pair_beside_encoded_json_does_not_break_the_answer():
    shown = tc.mask_url("https://h/x?p=\ud800%7B%22password%22%3A%22ZQXJ\udfff%22%7D", NONE)
    shown.encode("utf-8")
    assert "ZQXJ" not in shown and MASK in shown


def test_encoded_json_is_hidden_in_a_label_an_error_a_note_and_a_message():
    label = "item 1 of 2 (id /x?f=%s)" % _quoted('{"password":"SECRET"}')
    hidden = "item 1 of 2 (id /x?f=%s%s%s)" % (_quoted('{"password":"'), MASK, _quoted('"}'))
    exchange = tc.Exchange("collect_url", label, 1, 0, "GET", "https://h.example/x", [], None)
    exchange.error = label + ": failed"
    answer = tc.public_result([exchange], [], 0, [label], [label + ": failed: HTTP 500"], False, label,
                              1, 2, NONE, frozenset(), cut_short=[label])
    assert (answer["exchanges"][0]["item"], answer["exchanges"][0]["error"]) == (hidden, hidden + ": failed")
    assert (answer["notes"], answer["cut_short"], answer["message"]) == ([hidden], [hidden], hidden)
    assert answer["messages"] == [hidden + ": failed: HTTP 500"]


def test_a_message_hides_json_written_out_and_keeps_a_placeholder():
    message = 'item 1 (id {"password":"SECRET","u":"bob"}): failed: HTTP 500'
    assert tc._line(message, NONE) == message.replace("SECRET", MASK)  # pylint: disable=protected-access
    for message in ("The value of ${token} is empty: set it", "${secret:key} [x] token: must be {a}",
                    'Send {"user": "..."} as the body'):
        assert tc._line(message, NONE) == message  # pylint: disable=protected-access


def _nested(levels, payload, written="{%s&}"):
    """Encoded JSON inside encoded JSON, each with something in it (``written``) that was not encoded."""
    document = '{"a":1}' * payload
    for _ in range(levels):
        document = written % _quoted(document)
    return document


@pytest.mark.parametrize("text", [
    "%7B" * 20000, "%7B%22password%22%3A" * 5000, "%" + "25" * 100000 + "7B",
    "p=%7B%22token%22%3A%22x%22%7D&" * 3000,
    # Very many JSON texts that are never closed, one behind each "&".
    "{&" * 20000 + "%22",
    # Each level is read up to its "&" and as far as its brackets say: twice as much work a level, if both
    # read what is encoded in it.
    _nested(8, 700),
    # Each value goes on behind its "&", in a list that is never closed.
    '{"value":[&}&' * 5000 + "%22", '"token":[&' * 8000 + "%22",
    "%7B%22a%22%3A%22%5C" * 5000, "a b%22" * 20000,
    # Every quote may begin a name; every value holds an "&".
    '\\"' * 20000, '"a":"b&c",' * 4000,
    # Encoded in part, one value behind the other, and never closed.
    '"a"%3A"b&c",' * 3000, '{"a"%3A[&' * 4000,
    # A quote left as it is before each level: twice the work a level, if what is encoded were read both ways.
    _nested(8, 5000, "'%s"),
], ids=range(15))
def test_masking_hostile_encoded_json_takes_linear_time(text):
    for mask in (lambda: tc.mask_url("https://h.example/p?q=" + text, NONE),
                 lambda: tc.mask_text("q=" + text, NONE, _FORM_TYPE),
                 lambda: tc.mask_text(json.dumps({"v": text}), NONE)):
        started = time.process_time()
        mask()
        assert time.process_time() - started < 5


def test_a_text_encoded_over_and_over_takes_little_memory():
    # One copy of the text is held for each level it is read at.
    for text, limit in (("%" + "25" * 500000 + "7B", 25), ("%7B" * 300000, 20)):
        tracemalloc.start()
        try:
            tc.mask_url("https://h.example/?q=" + text, NONE)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < limit * 1000000, (text[:12], peak)


def test_a_shown_response_header_keeps_the_rule_for_headers():
    # The owner's decision: the rule for headers is shared with what a real run indexes.
    link = '<https://h/x?page=2&access_token=abc>; rel="next"'
    shown, _ = tc.mask_headers([("Link", link)], core.parse_safe_headers("Link"), NONE)
    assert shown == [{"name": "Link", "value": link}]


def test_a_header_name_holding_a_secret_is_masked_before_it_is_cut():
    # A name is shown whole up to 100 characters: cut first, a longer secret would show its start.
    secret = "Zq81-" + "k" * 120
    shown, _ = tc.mask_headers([("X-" + secret, "v")], frozenset(), redactor(secret))
    assert shown == [{"name": "X-" + MASK, "value": MASK}]


# --------------------------------------------------------- secret values

SECRETS = ['p@ss w/ord&1', 'quo"te\\back', 'caf\u00e9-\u2603', "x"]


@pytest.mark.parametrize("secret", SECRETS)
def test_every_form_a_secret_takes_is_replaced(secret):
    found = redactor(secret)
    forms = {secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret),
             json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}
    for form in forms:
        for text in ("a=%s&b=1" % form, '{"v": "%s"}' % form, "plain %s end" % form):
            shown = tc.mask_text(text, found)
            assert secret not in shown or secret == "x"
            assert form not in shown or form == "x"
        url = tc.mask_url("https://h.example/p/%s?k=%s" % (form, form), found)
        assert form not in url or form == "x"


def test_a_one_character_secret_is_masked_in_a_test():
    assert "x" not in tc.redact_text("axb", redactor("x")).replace(MASK, "")


def test_the_basic_credential_is_masked_once_registered():
    credential = base64.b64encode(b"user:hunter22").decode()
    assert tc.redact_text("Basic " + credential, redactor(credential)) == "Basic " + MASK


def test_the_secret_is_replaced_before_the_text_is_cut_so_no_piece_of_it_is_shown():
    secret = "S3cr3t-value-ABCDEFGH"
    found = redactor(secret)
    for offset in range(tc.MAX_TEXT - len(secret) - 2, tc.MAX_TEXT + 2):
        text = "a" * offset + secret + "tail"
        shown, _ = tc.truncate(tc.mask_text(text, found))
        for size in range(4, len(secret) + 1):
            for start in range(0, len(secret) - size + 1):
                assert secret[start:start + size] not in shown, (offset, size)


def test_a_url_is_masked_by_secret_and_by_the_name_of_a_query_parameter():
    url = tc.mask_url("https://h.example/p?api_key=abc&page=2&Access-Token=zz&q=hunter22#f",
                      redactor("hunter22"))
    assert url == "https://h.example/p?api_key=%s&page=2&Access-Token=%s&q=%s#f" % (MASK, MASK, MASK)


def test_truncate_marks_a_cut():
    assert tc.truncate("a" * 1024) == ("a" * 1024, False)
    assert tc.truncate("a" * 1025) == ("a" * 1024, True)


# ------------------------------------------------------------- the answer

def exchange(**kw):
    found = tc.Exchange(kw.get("setting", "collect_url"), kw.get("item"), kw.get("page", 1),
                        kw.get("retry", 0), "GET", kw.get("url", "https://h.example/x"),
                        kw.get("headers", []), kw.get("body"))
    found.status = kw.get("status")
    found.elapsed_ms = 7
    found.response_headers = kw.get("response_headers", [])
    found.error = kw.get("error")
    return found


def test_the_stage_follows_the_setting():
    assert [tc.stage_of(s) for s in ("login_url", "token_uri", "refresh_url", "discover_url", "collect_url")] == \
        ["authentication"] * 3 + ["discover", "collect"]


def test_a_long_request_is_cut_and_says_which_part():
    long_exchange = exchange(url="https://h.example/" + "a" * 2000, body=b"b" * 2000,
                             headers=[("Accept", "c" * 2000)])
    shown = tc.public_exchange(long_exchange, frozenset(), NONE)
    assert len(shown["request"]["url"]) == 1024 and len(shown["request"]["body"]) == 1024
    assert len(shown["request"]["headers"][0]["value"]) == 1024
    assert shown["request"]["truncated"] == ["url", "body", "headers"]


def test_an_answer_with_a_status_has_its_headers_and_an_error_text_is_kept():
    shown = tc.public_exchange(exchange(status=503, error="the server answered HTTP 503",
                                        response_headers=[("Retry-After", "5"), ("Content-Type", "x/y")]),
                               frozenset(), NONE)
    assert shown["response"]["status"] == 503 and shown["response"]["elapsed_ms"] == 7
    assert shown["response"]["headers"] == [{"name": "Retry-After", "value": MASK},
                                            {"name": "Content-Type", "value": "x/y"}]
    assert shown["error"] == "the server answered HTTP 503"
    assert tc.public_exchange(exchange(error="x"), frozenset(), NONE)["response"] is None


def test_the_answer_has_exactly_these_keys():
    result = tc.public_result([exchange()], ['{"a": 1}'], 1, [], [], True, "ok", 1, 2, NONE, frozenset())
    assert sorted(result) == ["cut_short", "exchanges", "message", "messages", "notes", "ok", "range",
                              "records", "records_total", "values_hidden"]
    assert result["cut_short"] == [] and result["values_hidden"] is False
    assert sorted(result["exchanges"][0]) == ["error", "item", "page", "request", "response", "retry",
                                              "setting", "stage"]
    assert sorted(result["exchanges"][0]["request"]) == ["body", "headers", "method", "truncated", "url"]
    assert result["range"] == {"earliest": 1, "latest": 2}
    assert result["records"] == [{"text": '{"a": 1}', "truncated": False}]


def test_the_answer_is_bounded():
    many = [exchange() for _ in range(tc.MAX_EXCHANGES + 5)]
    result = tc.public_result(many, ["{}"] * 50, 50, [], ["m"] * 50, False, "failed", None, None, NONE,
                              frozenset())
    assert len(result["exchanges"]) == tc.MAX_EXCHANGES
    assert len(result["records"]) == tc.MAX_RECORDS
    assert len(result["messages"]) == tc.MAX_MESSAGES
    assert any("5 more requests" in note for note in result["notes"])
    assert result["range"] is None


def test_no_secret_form_is_anywhere_in_an_answer_built_from_hostile_parts():
    secret = "hunter22-\u2603-\"q\""
    found = redactor(secret)
    quoted = urllib.parse.quote(secret, safe="")
    result = tc.public_result(
        [exchange(url="https://h.example/%s?k=%s" % (quoted, quoted), item="item %s" % secret,
                  headers=[("User-Agent", secret), ("X-Key", secret)], body=json.dumps({"v": secret}).encode(),
                  status=200, response_headers=[("Content-Type", secret), ("Set-Cookie", secret)],
                  error=secret)],
        [json.dumps({"echo": secret})], 1, ["note " + secret], ["message " + secret], False,
        "failed " + secret, 1, 2, found, frozenset())
    for dump in (json.dumps(result), json.dumps(result, ensure_ascii=False)):
        for form in (secret, quoted, urllib.parse.quote_plus(secret), json.dumps(secret)[1:-1],
                     json.dumps(secret, ensure_ascii=False)[1:-1]):
            assert form not in dump


# ------------------------------------------------------------- the request

def body(**data):
    return json.dumps(data)


def test_a_good_request_is_read():
    assert tc.parse_request(body(name="c1", settings={"collect_url": "x"}, earliest=1, latest="20")) == \
        ("c1", {"collect_url": "x"}, 1, 20, False)
    assert tc.parse_request(body(name="c1")) == ("c1", None, None, None, False)
    assert tc.parse_request(body(settings={})) == (None, {}, None, None, False)
    for asked in (True, False):
        assert tc.parse_request(body(name="c1", hide_values=asked)) == ("c1", None, None, None, asked)


@pytest.mark.parametrize("raw,status", [
    ("", 400), (None, 400), ("[]", 400), ("{", 400), ("{}", 400), (body(name=None), 400),
    (body(name=""), 400), (body(name="a\nb"), 400), (body(name="c", settings=[]), 400),
    (body(name="c", settings="x"), 400), (body(name="c", extra=1), 400),
    (body(name="c", earliest=-1), 400), (body(name="c", earliest=True), 400),
    (b"x" * (collectorscore.MAX_SAVE_BYTES + 1), 413),
], ids=range(14))
def test_a_bad_request_is_refused_with_its_status(raw, status):
    with pytest.raises(RequestError) as error:
        tc.parse_request(raw)
    assert error.value.status == status


@pytest.mark.parametrize("value", [True, False, 1.5, float("nan"), "1e3", -1, "-1", 10 ** 30,
                                   tc.MAX_EPOCH + 1, "", " 5", "5 ", "\u0663", "1" * 11, [], {}, None,
                                   float("inf")])
def test_a_time_that_is_not_a_whole_epoch_second_is_refused_by_name(value):
    with pytest.raises(RequestError) as error:
        tc.parse_time(value, "earliest")
    assert error.value.status == 400 and error.value.message.startswith("earliest")


@pytest.mark.parametrize("value,expected", [(0, 0), ("0", 0), (5, 5), ("0000000007", 7),
                                            (tc.MAX_EPOCH, tc.MAX_EPOCH)])
def test_a_time_that_is_read(value, expected):
    assert tc.parse_time(value, "latest") == expected


def test_the_range_has_four_branches_and_refuses_nonsense():
    assert tc.test_range(100, 200, 50, 1000, 60) == (100, 200)
    assert tc.test_range(100, None, 50, 1000, 60) == (100, 1000)
    assert tc.test_range(None, 200, 50, 1000, 60) == (140, 200)
    assert tc.test_range(None, None, 900, 1000, 60) == (900, 1000)
    assert tc.test_range(None, None, None, 1000, 60) == (940, 1000)
    assert tc.test_range(None, 30, None, 1000, 60) == (0, 30)
    for args in ((200, 200, None, 1000, 60), (300, 200, None, 1000, 60), (1000, None, None, 1000, 60),
                 (None, 0, None, 1000, 60)):
        with pytest.raises(RequestError):
            tc.test_range(*args)


# ---------------------------------------------------------- the endpoint

class Gateway:
    """The collectors gateway of the endpoint, scripted."""

    def __init__(self, roles=("admin",), entry=None, error=None, caller_error=None, accounts=None):
        self.roles = list(roles)
        self.entry = entry
        self.error = error
        self.caller_error = caller_error
        self.reads = []
        self.accounts = accounts or {}

    def caller(self):
        if self.caller_error:
            raise self.caller_error
        return {"roles": self.roles, "capabilities": []}

    def read(self, name):
        self.reads.append(name)
        if self.error:
            raise self.error
        return self.entry

    def account_reader(self):
        return lambda name: self.accounts.get(name)


def entry(**content):
    settings = {"collect_url": "https://api.example.com/items", "interval": "60"}
    settings.update(content)
    return {"name": "c1", "app": "restcollector", "disabled": False, "content": settings}


class Run:
    def __init__(self):
        self.calls = []

    def __call__(self, name, values, earliest, latest, hide_values):
        self.calls.append((name, values, earliest, latest))
        self.hide_values = hide_values
        return {"ok": True, "exchanges": [1, 2], "records_total": 1}


def handle(method="POST", payload=None, gateway=None, run=None):
    audit = []
    run = run or Run()
    status, answer = tc.handle_request(method, json.dumps(payload) if payload is not None else None,
                                       gateway or Gateway(entry=entry()), run, user="alice", log=audit.append)
    return status, answer, run, audit


def test_a_caller_who_may_not_change_collectors_is_refused_before_anything_else_happens():
    gateway = Gateway(roles=("user",), entry=entry())
    status, answer, run, audit = handle(payload={"name": "c1"}, gateway=gateway)
    assert status == 403 and answer["messages"][0]["text"] == tc.FORBIDDEN
    assert run.calls == [] and gateway.reads == []
    assert audit == ["testrun endpoint: alice was refused a test: the caller holds neither admin nor sc_admin"]


def test_a_caller_who_cannot_be_looked_up_gets_a_503_and_no_run():
    gateway = Gateway(caller_error=collectorscore.CollectorStoreError(0))
    status, _, run, _ = handle(payload={"name": "c1"}, gateway=gateway)
    assert status == 503 and run.calls == []


def test_only_post_is_answered():
    for method in ("GET", "PUT", "DELETE", None):
        status, _, run, _ = handle(method=method)
        assert status == 405 and run.calls == []


def test_a_saved_collector_is_tested_with_its_stored_settings():
    status, answer, run, audit = handle(payload={"name": "c1", "earliest": 5})
    assert status == 200 and answer["ok"] is True
    name, values, earliest, latest = run.calls[0]
    assert (name, earliest, latest) == ("c1", 5, None)
    assert values["collect_url"] == "https://api.example.com/items" and values["interval"] == "60"
    assert audit == ["testrun endpoint: alice tested c1: ok, 2 requests, 1 record"]


def test_unsaved_settings_are_tested_without_a_name():
    status, _, run, audit = handle(payload={"settings": {"collect_url": "https://api.example.com/x"}})
    assert status == 200 and run.calls[0][0] is None
    assert "an unsaved collector" in audit[0]


def test_settings_given_with_a_name_win_over_the_stored_ones():
    status, _, run, _ = handle(payload={"name": "c1", "settings": {"collect_url": "https://other.example.com/y"}})
    assert status == 200 and run.calls[0][0] == "c1"
    assert run.calls[0][1]["collect_url"] == "https://other.example.com/y"


def test_an_unknown_collector_is_a_404_and_an_ambiguous_one_a_409():
    status, answer, run, _ = handle(payload={"name": "nope"}, gateway=Gateway(entry=None))
    assert status == 404 and "nope" in answer["messages"][0]["text"] and run.calls == []
    ambiguous = collectorscore.CollectorStoreError(409)
    ambiguous.ambiguous = True
    status, _, run, _ = handle(payload={"name": "c1"}, gateway=Gateway(error=ambiguous))
    assert status == 409 and run.calls == []


def test_splunkd_refusing_a_read_is_a_403_and_failing_it_a_503():
    status, answer, _, _ = handle(payload={"name": "c1"}, gateway=Gateway(error=collectorscore.CollectorStoreError(403)))
    assert status == 403 and answer["messages"][0]["text"] == tc.FORBIDDEN
    status, answer, _, audit = handle(payload={"name": "c1"}, gateway=Gateway(error=collectorscore.CollectorStoreError(500)))
    assert status == 503 and "HTTP 500" in answer["messages"][0]["text"]
    assert audit == ["testrun endpoint: alice failed: splunkd answered HTTP 500"]


@pytest.mark.parametrize("url", ["http://api.example.com/x", "ftp://x/y", "https://", ""])
def test_a_url_a_real_run_would_refuse_is_a_400_naming_the_setting_and_nothing_runs(url):
    status, answer, run, _ = handle(payload={"settings": {"collect_url": url}})
    assert status == 400 and "collect_url" in answer["messages"][0]["text"] and run.calls == []
    assert "api.example.com" not in answer["messages"][0]["text"]


def test_an_unknown_or_non_text_setting_is_a_400():
    for settings in ({"nope": "x"}, {"collect_url": 5}, {"collect_url": "https://a.example.com/\x00"}):
        status, _, run, _ = handle(payload={"settings": settings})
        assert status == 400 and run.calls == []


def test_a_bad_safe_headers_is_refused_like_a_save_would():
    status, answer, run, _ = handle(payload={"settings": {"collect_url": "https://a.example.com/x",
                                                          "safe_headers": "X Trace"}})
    assert status == 400 and "safe_headers" in answer["messages"][0]["text"] and run.calls == []


def test_an_audit_line_never_holds_a_setting_value():
    _, _, _, audit = handle(payload={"settings": {"collect_url": "https://api.example.com/x?k=hunter22"}})
    assert all("hunter22" not in line and "api.example.com" not in line for line in audit)


def test_a_secret_in_a_cut_short_line_is_hidden_like_one_in_a_note():
    found = redactor("hunter22")
    result = tc.public_result([], [], 0, ["note hunter22"], [], False, "failed", 1, 2, found, frozenset(),
                              cut_short=["Stopped after 2 pages of hunter22", "x" * 5000])
    assert result["cut_short"][0] == "Stopped after 2 pages of " + tc.MASK
    assert len(result["cut_short"][1]) == tc.MAX_TEXT
    assert "hunter22" not in json.dumps(result)


# ------------------------------------------------- a test with every value hidden

FORM = "application/x-www-form-urlencoded"


@pytest.mark.parametrize("value", [None, 0, 1, "true", "false", "", [], {}, 1.5], ids=repr)
def test_hide_values_that_is_not_true_or_false_is_refused_by_name_and_nothing_is_run(value):
    status, answer, run, _ = handle(payload={"name": "c1", "hide_values": value})
    assert status == 400 and answer["messages"][0]["text"] == "hide_values must be true or false."
    assert run.calls == []


@pytest.mark.parametrize("asked", [True, False])
def test_the_endpoint_hands_hide_values_to_the_run(asked):
    status, _, run, _ = handle(payload={"name": "c1", "hide_values": asked})
    assert status == 200 and run.hide_values is asked


def test_an_unknown_key_is_refused_with_the_list_of_the_keys_that_are_read():
    with pytest.raises(RequestError) as error:
        tc.parse_request(body(name="c1", hide=True))
    assert error.value.message == "hide is not accepted: send only name, settings, earliest, latest and hide_values."


@pytest.mark.parametrize("text,content_type,shown", [
    ('{"a": "x", "n": 5, "f": -1.5e3, "t": true, "z": null, "e": "", "l": ["y", 6, [], {}]}', "",
     '{"a": "M", "n": "M", "f": "M", "t": "M", "z": "M", "e": "M", "l": ["M", "M", [], {}]}'),
    ('[{"name": "password", "value": "x"}, "y"]', "text/plain", '[{"name": "M", "value": "M"}, "M"]'),
    ('{"xml": "<a>x</a>", "json": "{\\"k\\": 1}"}', "", '{"xml": "M", "json": "M"}'),
    ('{"n": %s}' % ("9" * 5000), "", '{"n": "M"}'),
    ('{"a": NaN, "b": Infinity}', "", '{"a": "M", "b": "M"}'),
    ('{"a": 1, "a": 2}', "", '{"a": "M"}'),
    ('{"\ud800": "\ud800"}', "", '{"\ufffd": "M"}'),
    # One value alone, and every text that is not whole JSON, is one mask: no format is guessed at.
    ('"abc"', "", "M"), ("5", "", "M"), ("true", "", "M"), ("null", "", "M"), ("9" * 5000, "", "M"),
    ("<r><token>x</token></r>", "text/xml", "M"), ("plain words", "", "M"), ('[{"a": "x"', "", "M"),
    ('{"a": "x"}{"b": "y"}', "", "M"), ("a=1&b=2", "", "M"), ("a=1", "text/plain; x=" + FORM, "M"),
    ("   ", "", "M"), ("[" * 100000, "", "M"), ("[" * 100000 + "]" * 100000, "", "M"),
    ("", "", ""), ("", FORM, ""),
    # A form sent as one keeps its names.
    ("a=1&b=two+words&f%5Bx%5D=3", FORM, "a=M&b=M&f%5Bx%5D=M"),
    ("a=1&b=", FORM.upper() + "; charset=utf-8", "a=M&b=M"),
    # No "=", a name of nothing, a padded base64 value and a name that is itself a text are hidden whole.
    ("=c&d&YWJj==&&a=1", FORM, "M&M&M&&a=M"),
    ("%7B%22p%22%3A%22zz%22%7D=1", FORM, "M"), ("h%253A%252F%253Ft%253Dabc=1", FORM, "M"),
    ("a%26b=1", FORM, "M"),
    # JSON or XML that only says it is a form is none.
    ('{"password": "ab=cd&ef=gh"', FORM, "M"), ("<a b=1>x</a>", FORM, "M"), ("note: abc=1", FORM, "M"),
], ids=range(32))
def test_hide_text_keeps_only_the_names_of_whole_json_and_of_a_form(text, content_type, shown):
    assert tc.hide_text(text, NONE, content_type) == shown.replace("M", tc.MASK)


@pytest.mark.parametrize("secret,text,content_type,shown", [
    # A stored secret used as a name is still replaced.
    ("tok-abc", '{"tok-abc": 1, "s": {"tok-abc": 2}}', "", '{"M": "M", "s": {"M": "M"}}'),
    ("tok-abc", "tok-abc=1&x-tok-abc=2", FORM, "M=M&x-M=M"),
    # Replaced before the text is split, so no part of the secret is left standing as a name.
    ("ab&cd=ef", "pass=ab&cd=ef&g=1", FORM, "pass=M&g=M"),
    ('x","q":"y', '{"p":"x","q":"y","n":12}', "", '{"p": "M", "n": "M"}'),
    # A secret that is a number, or part of one, leaves the record its names.
    ("1234", '{"pin": 1234, "s": "1234", "o": [1234.5]}', "", '{"pin": "M", "s": "M", "o": ["M"]}'),
    ("23", '{"n": 1234, "k": "a23b"}', "", '{"n": "M", "k": "M"}'),
    # Where what is left is no JSON any more, it is one mask.
    ("ue", '{"a": true}', "", "M"),
], ids=range(7))
def test_hide_text_replaces_stored_secrets_in_the_names_that_stay(secret, text, content_type, shown):
    assert tc.hide_text(text, redactor(secret), content_type) == shown.replace("M", tc.MASK)


def test_a_record_the_run_has_already_redacted_keeps_its_names():
    # The run replaces a stored secret in a record before the test sees it.
    assert tc.hide_text('{"pin": ********, "s": "********", "q": "a\\"b"}', NONE) == \
        '{"pin": "********", "s": "********", "q": "********"}'
    assert tc.hide_text('"%s' % ('\\"' * 200000), NONE) == tc.MASK


def test_a_mask_outside_a_string_is_told_from_one_inside_it_after_escapes():
    # The first string ends after an escaped backslash, the second holds an escaped quote before its mask.
    text = '{"a": "x\\\\", "b": ********, "c": "y\\"********", "d": [********, 5]}'
    assert json.loads(tc.hide_text(text, NONE)) == {"a": tc.MASK, "b": tc.MASK, "c": tc.MASK, "d": [tc.MASK] * 2}
    # Only a mask is read as a number: an escape outside a string leaves broken JSON, and so one mask.
    assert tc.hide_text('{"pin": ********, "a": \\"}', NONE) == tc.MASK


@pytest.mark.parametrize("read", [tc.hide_text, tc.mask_text], ids=["values hidden", "the usual rules"])
@pytest.mark.parametrize("text", ['{"pin": ********, "blob": "%s"}', 'blob="%s" and more'], ids=["a mask", "no JSON"])
def test_a_long_string_is_read_without_many_times_its_memory(read, text):
    text = text % ("x" * 1000000)
    tracemalloc.start()
    try:
        read(text, NONE)
        assert tracemalloc.get_traced_memory()[1] < 20 * len(text)
    finally:
        tracemalloc.stop()


def test_hide_text_of_a_large_text_that_is_not_json_takes_linear_time():
    # The second never ends its string and stops at a lone backslash, so nothing closes what a quote opened.
    for text in (('"' + '\\"' * 100000 + "\n") * 8 + "********" * 100000,
                 '********"' + '\\"' * 100000 + "\\"):
        began = time.process_time()
        assert tc.hide_text(text, NONE) == tc.MASK
        assert time.process_time() - began < 5


@pytest.mark.parametrize("template,literals", [
    ("https://h.x:8443/v1/${item.a|default('u/w')}/x-${item.a}/$${b}/orders/?q=/zz/", ["$${b}", "orders", "v1"]),
    ("https://h.x/a/${id}b/c#/d", ["a", "c"]), ("https://h.x", []), ("https://h.x?a=/b/", []), ("", []), (None, []),
])
def test_literal_segments_are_those_no_placeholder_has_a_part_in(template, literals):
    assert sorted(tc.literal_segments(template)) == [part.replace("$$", "$") for part in literals]


@pytest.mark.parametrize("url,shown", [
    ("https://h.x:8443/v1/q/orders/?a=1&b&c==#frag", "https://h.x:8443/v1/M/orders/?a=M&M&M#M"),
    ("https://h.x/", "https://h.x/"), ("https://h.x", "https://h.x"), ("https://h.x?a=b", "https://h.x?a=M"),
    ("https://h.x/orders;t=1/%761/v1?", "https://h.x/M/M/v1?"), ("https://h.x//v1#", "https://h.x//v1#"),
    ('https://h.x/a?u=https://z/?t=1&k={"a":"x&y=2"}', "https://h.x/M?u=M&k=M&y=M"),
    # Anything that is no absolute URL shows nothing at all.
    ("/v1/orders?a=1", "M"), ("v1", "M"), ("", "M"),
])
def test_hide_url_keeps_the_address_the_typed_segments_and_the_names(url, shown):
    literals = tc.literal_segments("https://h.x:8443/v1/${id}/orders")
    assert tc.hide_url(url, literals, NONE) == shown.replace("M", tc.MASK)


def test_hide_url_replaces_a_stored_secret_in_a_name_and_a_typed_segment():
    literals = frozenset(["tok-abc", "v1"])
    assert tc.hide_url("https://h.x/v1/tok-abc?tok-abc=1", literals, redactor("tok-abc")) == \
        "https://h.x/v1/********?********=********"


SEEN = "zqMarker7"


def seen_everywhere():
    """One exchange and one record that hold ``SEEN`` in every place an API or a setting's value can reach."""
    sent = exchange(
        url="https://h.example/v1/%s?k=%s&%s#%s" % (SEEN, SEEN, SEEN, SEEN), status=200,
        headers=[("Content-Type", "application/json"), ("X-Safe", SEEN), ("X-Other", SEEN), ("Link", SEEN)],
        response_headers=[("Set-Cookie", SEEN), ("Link", "<https://h.example/%s>" % SEEN), ("X-Safe", SEEN)],
        body=json.dumps({"q": SEEN}).encode())
    return [sent, exchange(body=("<a>%s</a>" % SEEN).encode()), exchange(body=SEEN.encode())]


def test_no_value_is_anywhere_in_an_answer_that_hides_values_and_each_place_shows_it_otherwise():
    records = [json.dumps({"a": SEEN}), "<a>%s</a>" % SEEN, SEEN, json.dumps(SEEN)]
    arguments = (seen_everywhere(), records, 4, [], [], True, "ok", 1, 2, NONE, frozenset(["x-safe"]))
    off = tc.public_result(*arguments)
    hidden = tc.public_result(*arguments, url_settings={"collect_url": "https://h.example/v1/${id}"})
    assert off["values_hidden"] is False and hidden["values_hidden"] is True
    for place in (lambda a: a["exchanges"][0]["request"]["url"], lambda a: a["exchanges"][0]["request"]["headers"],
                  lambda a: a["exchanges"][0]["request"]["body"], lambda a: a["exchanges"][0]["response"]["headers"],
                  lambda a: a["exchanges"][1]["request"]["body"], lambda a: a["exchanges"][2]["request"]["body"],
                  lambda a: a["records"][0], lambda a: a["records"][1], lambda a: a["records"][2],
                  lambda a: a["records"][3]):
        assert SEEN in json.dumps(place(off))
        assert SEEN not in json.dumps(place(hidden))
    # The one name in the query that has no "=" is a value too.
    assert SEEN not in json.dumps(hidden)
    assert hidden["exchanges"][0]["request"]["url"] == "https://h.example/v1/********?k=********&********#********"


def test_only_the_five_headers_that_are_always_shown_keep_their_value():
    pairs = [("Accept", "a/b"), ("Content-Length", "12"), ("Content-Type", "text/x"), ("Host", "h"),
             ("User-Agent", "ua"), ("X-Safe", "safe"), ("Authorization", "Bearer x")]
    result = tc.public_result([exchange(headers=pairs, response_headers=pairs, status=200)], [], 0, [], [], True,
                              "ok", 1, 2, NONE, frozenset(["x-safe", "authorization"]), url_settings={})
    for part in ("request", "response"):
        assert [h["value"] for h in result["exchanges"][0][part]["headers"]] == \
            ["a/b", "12", "text/x", "h", "ua", tc.MASK, tc.MASK]


def test_the_typed_url_of_each_request_is_the_setting_it_was_made_from():
    urls = {"collect_url": "https://h.x/collect/${id}", "login_url": "https://h.x/sign-in"}
    made = [exchange(setting=setting, url="https://h.x/collect/sign-in") for setting in
            ("collect_url", "login_url", "token_uri")]
    result = tc.public_result(made, [], 0, [], [], True, "ok", 1, 2, NONE, frozenset(), url_settings=urls)
    assert [e["request"]["url"] for e in result["exchanges"]] == [
        "https://h.x/collect/********", "https://h.x/********/sign-in", "https://h.x/********/********"]


# A value no name says anything about, written in each way (``zqSec7`` or its base64 is what must not show).
WRITTEN = {
    "plain": "zqSec7zq", "quoted": '"zqSec7zq"', "quoted single": "'zqSec7zq'", "on its own line": " \n zqSec7zq \n",
    "holding delimiters": "a&zqSec7zq;b,c d", "holding an equals sign": "a=zqSec7zq",
    "percent-encoded": "%22zqSec7zq%20x%22", "as a character reference": "&#x3C;zqSec7zq&#62;",
    "base64 padded once": "enFTZWM3enE=", "base64 padded twice": "enFTZWM3enF6cQ==", "never closed": '"zqSec7zq',
}
# Where it stands: ``@`` is the value.
STANDS = {
    "a JSON value": '{"a": "@"}', "a JSON list": '["@"]', "JSON one inside the other": '{"a": {"b": ["@"]}}',
    "JSON cut off": '{"a": "@', "one JSON value alone": '"@"', "the text alone": "@", "a form value": "k=@",
    "one part of a form": "k=1&@", "XML text": "<a>@</a>", "XML attribute": '<a b="@"/>', "CDATA": "<![CDATA[@]]>",
    "key: value": "key: @", "key=value": "key=@", "inside a link": '{"u": "https://h.x/p?k=@#@"}',
}


@pytest.mark.parametrize("written", list(WRITTEN.values()), ids=list(WRITTEN))
@pytest.mark.parametrize("stands", list(STANDS.values()), ids=list(STANDS))
def test_no_unknown_secret_shows_wherever_it_stands_and_however_it_is_written_when_values_are_hidden(stands, written):
    text = stands.replace("@", written)
    for content_type in ("", "application/json", "text/xml", FORM):
        shown = tc.hide_text(text, NONE, content_type)
        assert "zqSec7" not in shown and "enFTZWM3" not in shown, (content_type, text, shown)


@pytest.mark.parametrize("written", list(WRITTEN.values()), ids=list(WRITTEN))
def test_no_unknown_secret_shows_wherever_it_stands_in_a_url_when_values_are_hidden(written):
    value = written.replace("\n", "%0A").replace(" ", "%20")
    for stands in ("/v1/@", "/v1/@/x", "/v1?k=@", "/v1?@", "/v1?k=1&@", "/v1#@", "/v1?u=https://h.y/?t=@", "/@?k=v"):
        url = "https://h.x" + stands.replace("@", value)
        shown = tc.hide_url(url, frozenset(["v1"]), NONE)
        assert "zqSec7" not in shown and "enFTZWM3" not in shown, (url, shown)


@pytest.mark.parametrize("part,shown", [
    ("enFTZWM3enE=", "M"), ("eyJvZmZzZXQiOjF9YWI=", "M"), ("ab-d_fGh+/4=", "M"),
    # An empty parameter keeps its name: too short, no multiple of four, a character base64 does not have,
    # a last character one "=" cannot follow, or no digit.
    ("YWJjZDE=", "YWJjZDE=M"), ("pageTokenOf1=", "pageTokenOf1=M"), ("page.Token4=", "page.Token4=M"),
    ("pageToken01=", "pageToken01=M"), ("startCursor=", "startCursor=M"), ("pageTokenIs=", "pageTokenIs=M"),
])
def test_a_parameter_that_reads_as_padded_base64_is_hidden_whole_when_values_are_hidden(part, shown):
    assert tc.hide_url("https://h.x/?" + part, frozenset(), NONE) == "https://h.x/?" + shown.replace("M", tc.MASK)


# ------------------------------------------- a listed name written with a space: "API key"


@pytest.mark.parametrize("text, shown", [
    ('{"API key":"abc"}', '{"API key": "M"}'),
    ('{"API\\u0020key":"abc"}', '{"API key": "M"}'),
    ('{"api\\tkey":{"a":"abc"}}', '{"api\\tkey": "M"}'),
    # Not quite valid JSON.
    ('{"API key":"abc",}', '{"API key":"M}'),
    ('{"p":"{\\"API key\\":\\"abc\\"}"}', '{"p": "{\\"API key\\":\\"M\\"}"}'),
    ('{"note":"Error: API key: abc"}', '{"note": "Error: API key: M"}'),
    ('{"name":"API key","value":"abc"}', '{"name": "API key", "value": "M"}'),
    ('{"name": API key, "value": abc}', '{"name": API key, "value": M}'),
    ("{'API key': 'abc', 'id': 5}", "{'API key': 'M', 'id': 5}"),
    ('<property name="API key" value="abc"/>', '<property name="API key" value="M"/>'),
    ('<r><e key="API key">abc</e></r>', '<r><e key="API key">M</e></r>'),
    ("<p><name>API key</name><value>abc</value></p>", "<p><name>API key</name><value>M</value></p>"),
    ("API key: abc def\nid: 5", "API key: M\nid: 5"),
    ("API key=abc user=bob", "API key=M user=bob"),
    ("Api Key : abc", "Api Key : M"),
    ('api key="a b" x', 'api key="M" x'),
    ("RapidAPI key: abc", "RapidAPI key: M"),
    ("X-API key: abc", "X-API key: M"),
    ("password: abc, API key: def", "password: M"),
    ("API key: abc, user: bob", "API key: M, user: bob"),
    ("{API key=abc, user=bob}", "{API key=M, user=bob}"),
    ("[API key] => abc", "[API key] => M"),
    ('"API key" => "abc"', '"API key" =M'),
    # Several spaces or tabs count as one "_".
    ("API  \tkey=abc", "API  \tkey=M"),
    ("API    key: abc", "API    key: M"),
    ("API\t\tkey: abc", "API\t\tkey: M"),
    ('{"API \\t key":"abc"}', '{"API \\t key": "M"}'),
    # In a tag, the value of "key" behind the name "api" (decided: it can be a real key).
    ('<api key="region"/>rest', '<api key="M"/>rest'),
])
def test_a_listed_name_written_with_a_space_is_read_as_written_with_an_underscore(text, shown):
    assert record_and_request_body(text) == [shown.replace("M", MASK)] * 2


@pytest.mark.parametrize("text", [
    # A line break between the two words does not count.
    "API\nkey: abc", "API key:\nabc", '{"API\\nkey": "abc"}',
    "API - key: abc", "API key abc", "Your API key was rejected (code=401)", "The API, key features: many",
    # Only the space inside the listed name is read in a name in no quotes.
    "API key id: abc",
    # Not on the list.
    "Access key: abc", '{"Access key": "abc"}',
])
def test_a_sentence_and_a_name_that_is_not_listed_stay_readable(text):
    assert record_and_request_body(text) == [text] * 2


@pytest.mark.parametrize("text, shown", [
    ("API+key=abc&page=2", "API+key=M&page=2"),
    ("a=1&API%20key=abc&page=2", "a=1&API%20key=M&page=2"),
    ("API%09key=abc&p=2", "API%09key=M&p=2"),
    ("API key=abc&p=2", "API key=M&p=2"),
    ("a=1;API+key=abc;p=2", "a=1;API+key=M;p=2"),
    ("p=%7B%22API+key%22%3A%22abc%22%7D&q=1", "p=%7B%22API+key%22%3A%22M%22%7D&q=1"),
])
def test_a_form_field_named_with_a_space_is_hidden(text, shown):
    # Declared a form, and a sample record, which has no content type.
    assert [tc.mask_text(text, NONE, FORM), tc.mask_text(text, NONE)] == [shown.replace("M", MASK)] * 2


def test_a_quoted_value_with_an_ampersand_of_a_form_field_named_with_a_space_is_hidden_whole():
    assert tc.mask_text('API+key="a&b"&p=2', NONE) == "API+key=%s&p=2" % MASK


@pytest.mark.parametrize("url, shown", [
    ("?API+key=abc&page=2", "?API+key=M&page=2"),
    ("?page=2&API%20key=abc#API%20key=def", "?page=2&API%20key=M#API%20key=M"),
    ("#API+key=abc", "#API+key=M"),
    ("?API%2520key=abc", "?API%2520key=M"),
    ("?API%09key=abc", "?API%09key=M"),
    ("?n=https%3A%2F%2Fh%2F%3FAPI%2520key%3Dabc%26p%3D2", "?n=https%3A%2F%2Fh%2F%3FAPI%2520key%3DM%26p%3D2"),
    ("?f=%7B%22API%20key%22%3A%22abc%22%7D", "?f=%7B%22API%20key%22%3A%22M%22%7D"),
])
def test_a_url_parameter_named_with_a_space_is_hidden(url, shown):
    assert tc.mask_url("https://h.example/x" + url, NONE) == "https://h.example/x" + shown.replace("M", MASK)


@pytest.mark.parametrize("link, shown", [
    ("/x?API+key=abc&page=2", "/x?API+key=M&page=2"),
    ("/x?API%20key=abc&page=2", "/x?API%20key=M&page=2"),
    ("/x#API%20key=abc", "/x#API%20key=M"),
    # A link in a sentence or a string can hold the space as it is.
    ("/x?API key=abc&page=2", "/x?API key=M&page=2"),
])
def test_a_link_parameter_named_with_a_space_is_hidden_in_records_messages_and_json(link, shown):
    shown = shown.replace("M", MASK)
    answer = tc.public_result([], ['{"url": "%s"}' % link], 1, ["see " + link], ["see " + link], True, "ok", 1, 2,
                              NONE, frozenset())
    assert answer["records"][0]["text"] == '{"url": "%s"}' % shown
    assert answer["notes"] == answer["messages"] == ["see " + shown]


# The value a name with a space newly hides can take in the start of another sensitive pair, whose end the rules that
# come after would then show: ``api key =`` takes ``S1'token`` here. So such a text is read with one word as well.
_TAKES_IN = "api key = S1'token = Zq2'"
_TAKES_IN_A_LINK = 'API+key=?token="x&Zq1"'


@pytest.mark.parametrize("shown_by, text", [
    (lambda text: tc.mask_text(text, NONE), _TAKES_IN),
    (lambda text: tc.mask_text(text, NONE), 'user&API+key=password: ")Zq1'),
    (lambda text: tc.mask_text(text, NONE), 'Tok(X-API  key=token: "b"Zq3"")'),
    # A string of a JSON document, a text that is nearly JSON, a form, a URL and a message.
    (lambda text: tc.mask_text(json.dumps({"note": text}), NONE), _TAKES_IN),
    (lambda text: tc.mask_text("{" + text, NONE), _TAKES_IN),
    (lambda text: tc.mask_text(text, NONE, FORM), _TAKES_IN_A_LINK),
    (lambda text: tc.mask_url("https://h.example/x?" + text, NONE), _TAKES_IN_A_LINK),
    (lambda text: tc._line(text, NONE), _TAKES_IN_A_LINK),  # pylint: disable=protected-access
], ids=["text", "text, a form field", "text, a call", "JSON string", "nearly JSON", "form", "URL", "message"])
def test_what_is_hidden_with_the_name_read_as_one_word_stays_hidden(shown_by, text):
    assert "Zq" not in shown_by(text)


@pytest.mark.parametrize("written", [
    " ", "\t", "+", "%20", "%09", "%2520", "%2B", "\\t", "\\u0020", "\\ ", "%5Ct", "%5Cu0020", "&#32;", "&#x20;",
    "&#9;", "&Tab;",
])
def test_a_text_is_read_a_second_time_wherever_a_space_of_a_listed_name_may_be_written(written):
    # pylint: disable=protected-access
    assert tc._FIRST_READING.spaced_name.search("x API%skey=abc" % written)
    assert tc._FULL_READING.spaced_name.search("x private%skey=abc" % written)


@pytest.mark.parametrize("text", ["apikey=abc", "api_key=abc", "api-key=abc", "API keys", "an api, a key", "api key"])
def test_the_second_reading_is_for_a_space_between_the_two_words_of_a_listed_name(text):
    # pylint: disable=protected-access
    assert bool(tc._FIRST_READING.spaced_name.search(text)) is (" " in text and "," not in text)


@pytest.mark.parametrize("text", ['API key: "a"b ' * 8000, '"API key":"' * 9000], ids=["glued", "quoted"])
def test_masking_hostile_text_full_of_names_with_a_space_takes_linear_time(text):
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    tc.mask_text(text, NONE, "text/plain")
    assert time.process_time() - started < 4


# ------------------------------------------- private keys: private_key, privatekey, "private key"


@pytest.mark.parametrize("name", ["private_key", "privateKey", "private-key", "privatekey", "PRIVATE_KEY",
                                  "PrivateKey", "private_key_id", "private_keys", "rsaPrivateKeyPem"])
@pytest.mark.parametrize("text", [
    '{"%s": "SEKRIT", "u": "bob"}',
    '{"%s":"SEKRIT",}',
    '{"note": "Error: %s: SEKRIT"}',
    "%s=SEKRIT&page=2",
    "%s: SEKRIT",
    '<r><%s>SEKRIT</%s></r>',
    '<r %s="SEKRIT"/>',
    '{"name": "%s", "value": "SEKRIT"}',
    '{"url": "/x?%s=SEKRIT"}',
])
def test_a_private_key_field_is_hidden(name, text):
    given = text.replace("%s", name)
    for shown in record_and_request_body(given):
        assert "SEKRIT" not in shown and MASK in shown


# Each is a way the two words or what joins them can be written; the value shows when such a text is not read with
# the names added to the list.
@pytest.mark.parametrize("shown_by, text", [
    ("text", "private key: SEKRIT"),
    ("text", "Private  Key=SEKRIT"),
    ("text", '{"private\\u005fkey":"SEKRIT",}'),
    ("text", '{"private\\u0020key":"SEKRIT",}'),
    ("text", '<p name="private&#95;key" value="SEKRIT"/>'),
    ("text", '<p name="private&#x5F;key" value="SEKRIT"/>'),
    ("text", '<p name="private&#32;key" value="SEKRIT"/>'),
    ("text", '<p name="private&lowbar;key" value="SEKRIT"/>'),
    ("text", '<p name="private&UnderBar;key" value="SEKRIT"/>'),
    # Markdown writes a backslash before a "_" or a "-"; the one of an escape JSON does not know is dropped.
    ("text", "private\\_key: SEKRIT"),
    ("text", "private\\-key: SEKRIT"),
    ("text", "private\\key: SEKRIT"),
    ("text", '{"private\\_key":"SEKRIT",}'),
    ("text", '{"note": "private\\\\_key: SEKRIT"}'),
    ("text", '<p name="private\\&#95;key" value="SEKRIT"/>'),
    # A tab as a string writes it, and more plain spaces than any count in the pattern.
    ("text", "private\\tkey: SEKRIT"),
    ("text", "private \\t key=SEKRIT"),
    ("text", '{"private\\tkey":"SEKRIT",}'),
    ("text", '{"private%5Ctkey":"SEKRIT",}'),
    ("text", '{"note": "private\\tkey: SEKRIT"}'),
    pytest.param("text", "private" + " " * 6000 + "key: SEKRIT", id="text-thousands of spaces"),
    ("url", '{"private%5Ctkey":"SEKRIT",}'),
    ("url", '{"private%5C_key":"SEKRIT"}'),
    ("url", '{"private%5C%5Fkey":"SEKRIT"}'),
    ("url", "private+key=SEKRIT"),
    ("url", "private%20key=SEKRIT"),
    ("url", "private%5Fkey=SEKRIT"),
    ("url", "private%255Fkey=SEKRIT"),
    ("url", "private%2Dkey=SEKRIT"),
    ("url", "a=1&private%5fkey=SEKRIT"),
    ("form", "private%5Fkey=SEKRIT&p=2"),
    # A listed name's value that takes in the private key's name: its own value is still found.
    ("text", "api key = S1'private_key = SEKRIT'"),
])
def test_a_private_key_name_written_in_an_encoded_form_is_hidden(shown_by, text):
    if shown_by == "url":
        shown = tc.mask_url("https://h.example/x?" + text, NONE)
    else:
        shown = tc.mask_text(text, NONE, FORM if shown_by == "form" else "")
    assert "SEKRIT" not in shown and MASK in shown


@pytest.mark.parametrize("text", [
    "a private network: yes", "the repository is private: true", '{"private": false, "keys_url": "x"}',
    "private_ip: 10.0.0.1", "Access key: abc", "access_key=abc", "privately keyed: abc",
])
def test_what_only_looks_like_a_private_key_name_stays_readable(text):
    for shown in record_and_request_body(text):
        assert MASK not in shown


# A value a private key's name newly hides can take in the start of another sensitive pair, whose end the rules that
# come after would then show: ``private_key =`` takes ``S1'token`` here. So such a text is read without the name too.
_KEY_TAKES_IN = "private_key = S1'token = Zq2'"
_KEY_TAKES_IN_A_LINK = 'private_key=?token="x&Zq1"'


@pytest.mark.parametrize("shown_by, text", [
    (lambda text: tc.mask_text(text, NONE), _KEY_TAKES_IN),
    (lambda text: tc.mask_text(text, NONE), "private key = S1'token = Zq2'"),
    (lambda text: tc.mask_text(text, NONE), "privateKey = S1'password = Zq2'"),
    (lambda text: tc.mask_text(text, NONE), "private_key = S1'API key = Zq2'"),
    (lambda text: tc.mask_text(text, NONE), "private key = S1'api key = Zq2'"),
    (lambda text: tc.mask_text(text, NONE), 'user&private_key=password: ")Zq1'),
    (lambda text: tc.mask_text(text, NONE), 'Tok(X-private_key=token: "b"Zq3"")'),
    (lambda text: tc.mask_text(json.dumps({"note": text}), NONE), _KEY_TAKES_IN),
    (lambda text: tc.mask_text("{" + text, NONE), _KEY_TAKES_IN),
    (lambda text: tc.mask_text(text, NONE, FORM), _KEY_TAKES_IN_A_LINK),
    (lambda text: tc.mask_url("https://h.example/x?" + text, NONE), _KEY_TAKES_IN_A_LINK),
    (lambda text: tc._line(text, NONE), _KEY_TAKES_IN_A_LINK),  # pylint: disable=protected-access
    # Read with the name as one word, though another name of the text has a space or is no listed one.
    (lambda text: tc.mask_text(text, NONE, "text/plain"), "private\\_key: Zq1, private_ key: b"),
    (lambda text: tc.mask_text(text, NONE, "text/plain"), "private\\_key: Zq1, private__key: b"),
    (lambda text: tc.mask_text(text, NONE, "text/plain"), "private\\-key: Zq1, private - key b"),
], ids=["text", "spaced", "another word", "takes api key", "spaced both", "a form field",
        "a call", "JSON string", "nearly JSON", "form", "URL", "message", "a backslash, and a space",
        "a backslash, and two marks", "a backslash before a dash"])
def test_what_is_hidden_without_the_private_key_names_stays_hidden(shown_by, text):
    assert "Zq" not in shown_by(text)


@pytest.mark.parametrize("text", [
    'private_key: "a"b ' * 6000, 'private key: "a"b ' * 6000, '"private_key":"' * 6000, "private_key=?a&" * 6000,
], ids=["glued", "spaced", "quoted", "links"])
def test_masking_hostile_text_full_of_private_key_names_takes_linear_time(text):
    # CPU time, not the clock: a busy host makes a test wait for a core.
    started = time.process_time()
    tc.mask_text(text, NONE, "text/plain")
    assert time.process_time() - started < 4


@pytest.mark.parametrize("text", [
    ("private" + "\\" * 300) * 3000, ("private" + "_ " * 300) * 2000, ("private" + "&#95;" * 300) * 600,
    ("private" + "\\t" * 300) * 1500, ("private" + " " * 300) * 2000, ("private" + "\\ " * 300) * 1500,
], ids=["backslashes", "separators", "references", "written tabs", "spaces", "backslashes and spaces"])
def test_looking_for_a_private_key_name_in_hostile_text_takes_linear_time(text):
    started = time.process_time()
    assert not tc._ADDED_NAME.search(text)  # pylint: disable=protected-access
    assert time.process_time() - started < 1


def test_every_way_a_space_in_a_private_key_name_is_read_is_also_looked_for():
    # _ADDED_NAME decides whether a text is read with the added names at all: a way it misses leaves the value shown.
    # pylint: disable=protected-access
    written = ["_", "-", " ", "\t", "+", "%20", "%09", "%2B", "%2520", "\\", "%5C", "%255C", "\\t", "%5Ct", "%255Ct",
               "\\u0020", "\\u0009", "\\u002b", "%5Cu0020", "\\\\t", "&#32;", "&#9;", "&#043;", "&#x20;", "&#x9", "&#X2b;",
               "&Tab;", "&plus;", "&Tab", "t"]
    names = ["private%skey" % "".join(joined) for count in (1, 2, 3)
             for joined in itertools.product(written, repeat=count)]
    read = [name for name in names if tc._FULL_READING.spaced_name.search(name)]
    assert len(read) > 1000
    assert [name for name in read if not tc._ADDED_NAME.search(name)] == []


@pytest.mark.parametrize("text, readings", [
    ("user: abc", ["first"]),
    ("API key: abc", ["first", "first spaced"]),
    ("private_key: abc", ["first", "all"]),
    ("private&#95;key: abc", ["first", "all"]),
    ("private%5Fkey: abc", ["first", "all"]),
    ("private\\u002dkey: abc", ["first", "all"]),
    ("private\\_key: abc", ["first", "all"]),
    ("private\\key: abc", ["first", "all"]),
    ("private\\ key: abc", ["first", "all spaced"]),
    ("private\\tkey: abc", ["first", "all spaced"]),
    ("private%5Ctkey: abc", ["first", "all spaced"]),
    ("privatetkey: abc", ["first"]),
    ("private key: abc", ["first", "all spaced"]),
    ("private%20key: abc", ["first", "all spaced"]),
    ("private key: abc, privateKey: abc", ["first", "all", "all spaced"]),
    ("API key: abc, privatekey: abc", ["first", "first spaced", "all", "all spaced"]),
])
def test_a_text_is_read_only_in_the_ways_its_names_are_written(text, readings):
    # Each reading costs as much as the first: one that can find nothing new makes a long answer that much slower.
    # pylint: disable=protected-access
    read = []

    def spans_of(given):
        names = tc._NAMES.get()
        read.append(("all" if "private_key" in names.parts else "first") + (" spaced" if names.spaced else ""))
        return [(0, 1)] if given == text else []
    assert tc._read_each_way(text, spans_of) == [(0, 1)]
    assert read == readings


@pytest.mark.parametrize("text, others", [
    ("private_key: abc", []), ("a\\_b: abc", []), ("private\\key: abc", []), ("\\_token: abc", []),
    ("private\\_key: abc", ["private_key: abc"]), ("client\\\\_secret\\-id: abc", ["client_secret-id: abc"]),
])
def test_a_text_is_read_without_markdowns_backslashes_only_where_that_can_find_a_name(text, others):
    # pylint: disable=protected-access
    read = []

    def spans_of(given):
        read.append(given)
        # The value, and in the text as it stands its first character.
        return [(given.index("abc"), len(given))] if given != text else [(0, 1)]
    value = (text.index("abc"), len(text))
    assert tc._read_text(text, spans_of) == [(0, 1)] + ([value] if others else [])
    assert list(dict.fromkeys(read)) == [text] + others


@pytest.mark.parametrize("text, shown", [
    ("private\\_key=abc id=5", "private\\_key=%s id=5"),
    ('see \\_this\\_, private\\_key: "abc" and id', 'see \\_this\\_, private\\_key: "%s" and id'),
    ('{"note": "x private\\\\_key: abc", "id": 5}', '{"note": "x private\\\\_key: %s", "id": 5}'),
    ('{"note": "private\\\\_key=abc",}', '{"note": "private\\\\_key=%s",}'),
    ("access\\_token\\_id: abc", "access\\_token\\_id: %s"),
    ("a\\_b: abc", "a\\_b: abc"),
])
def test_only_the_value_behind_a_name_written_as_markdown_does_is_hidden(text, shown):
    assert record_and_request_body(text) == [shown.replace("%s", MASK)] * 2


def test_a_name_added_to_the_list_is_read_beside_the_names_it_began_with():
    # A name added later is left out of _FIRST_PARTS and found by _ADDED_NAME, or what its value takes in is shown.
    # pylint: disable=protected-access
    assert tc._FIRST_PARTS == ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization")
    added = set(tc.SENSITIVE_PARTS) - set(tc._FIRST_PARTS)
    assert added and all(tc._ADDED_NAME.search(name) and tc._ADDED_AS_ONE_WORD.search(name) for name in added)


# ------------------------------------------- a private key block, whatever name it stands under (#499)

_FORM_TYPE = "application/x-www-form-urlencoded"
_KEY_MARK = "SEKRIT"
_B = "-----BEGIN PRIVATE KEY-----"
_E = "-----END PRIVATE KEY-----"


def _key_block(label="PRIVATE KEY", end=True, dashes="-----", gap=""):
    """A made-up block, put together here so that no file holds one for secret scanning to flag."""
    lines = ["%s%sBEGIN %s%s%s" % (dashes, gap, label, gap, dashes), _KEY_MARK + "a+/", _KEY_MARK + "b=="]
    if end:
        lines.append("%s%sEND %s%s%s" % (dashes, gap, label, gap, dashes))
    return "\n".join(lines)


def _lines_in_json(key, **more):
    return json.dumps(dict({"lines": key.split("\n"), "id": "keepme"}, **more))


# Where a block can stand: the text that carries it and the content type it is sent with.
_KEY_CARRIERS = {
    "bare": (lambda key: key, ""),
    "in a sentence": (lambda key: "see " + key + " thanks", ""),
    "behind a name": (lambda key: "pem=" + key, ""),
    "private_key=": (lambda key: "private_key=" + key + "\nid=5", ""),
    "private_key:": (lambda key: "private_key: " + key + "\nid: 5", ""),
    "json": (lambda key: json.dumps({"pem": key, "id": "keepme"}), ""),
    "nearly json": (lambda key: json.dumps({"pem": key, "id": "keepme"})[:-1] + ",}", ""),
    "json documents": (lambda key: json.dumps({"pem": key, "id": "keepme"}) * 2, ""),
    "json in json": (lambda key: json.dumps({"p": json.dumps({"pem": key, "id": "keepme"})}), ""),
    "json in nearly json": (lambda key: json.dumps({"p": json.dumps({"pem": key, "id": "keepme"})})[:-1] + ",}", ""),
    "one json string": (json.dumps, ""),
    "name and value": (lambda key: json.dumps({"name": "x", "value": key, "id": "keepme"}), ""),
    "xml": (lambda key: "<r><pem>%s</pem><id>keepme</id></r>" % key, ""),
    "cdata": (lambda key: "<r><pem><![CDATA[%s]]></pem><id>keepme</id></r>" % key, ""),
    "xml with returns": (lambda key: "<r><pem>%s</pem><id>keepme</id></r>" % key.replace("\n", "&#13;\n"), ""),
    "xml in json": (lambda key: json.dumps({"p": "<r><pem>%s</pem><id>keepme</id></r>" % key}), ""),
    "form": (lambda key: urllib.parse.urlencode({"pem": key, "id": "keepme"}), _FORM_TYPE),
    "form %20": (lambda key: "pem=" + urllib.parse.quote(key, safe="") + "&id=keepme", _FORM_TYPE),
    "form %2D": (lambda key: "pem=" + urllib.parse.quote(key, safe="").replace("-", "%2D") + "&id=keepme",
                 _FORM_TYPE),
    "form unsaid": (lambda key: urllib.parse.urlencode({"pem": key, "id": "keepme"}), ""),
    "form in form": (lambda key: urllib.parse.urlencode({"n": urllib.parse.urlencode({"pem": key}), "id": "keepme"}),
                     _FORM_TYPE),
    "json in form": (lambda key: urllib.parse.urlencode({"p": json.dumps({"pem": key}), "id": "keepme"}), _FORM_TYPE),
    "unencoded in form": (lambda key: "pem=" + key + "&id=keepme", _FORM_TYPE),
    "yaml": (lambda key: "key: |\n  " + key.replace("\n", "\n  ") + "\nid: 5", ""),
    "python": (lambda key: repr({"pem": key, "id": 5}), ""),
    "crlf": (lambda key: json.dumps({"pem": key.replace("\n", "\r\n"), "id": "keepme"}), ""),
    "list of lines": (_lines_in_json, ""),
    "xml line by line": (lambda key: "<r>" + "".join("<l>%s</l>" % line for line in key.split("\n")) + "</r>", ""),
    "xml attribute": (lambda key: '<r pem="%s" id="keepme"/>' % key, ""),
    "in double quotes": (lambda key: 'pem="%s"\nid=keepme' % key, ""),
    "in single quotes": (lambda key: "pem='%s'" % key, ""),
    "in a link": (lambda key: json.dumps({"next": "https://h.example/x?pem=" + urllib.parse.quote(key, safe=""),
                                          "id": "keepme"}), ""),
    "character references": (lambda key: "<r><pem>%s</pem><id>keepme</id></r>"
                             % key.replace("-", "&#45;").replace(" ", "&#x20;"), ""),
}
_KEY_LABELS = ("PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY", "ENCRYPTED PRIVATE KEY", "OPENSSH PRIVATE KEY",
               "PGP PRIVATE KEY BLOCK")


def _shown_both_ways(text, content_type):
    """``text`` as a sample record and as a request body of ``content_type`` show it."""
    result = tc.public_result([], [text], 1, [], [], True, "ok", 1, 2, NONE, frozenset())
    exchange = tc.Exchange("collect_url", None, 1, 0, "POST", "https://h.example/x",
                           [("Content-Type", content_type)] if content_type else [], text.encode())
    return [result["records"][0]["text"], tc.public_exchange(exchange, frozenset(), NONE)["request"]["body"]]


@pytest.mark.parametrize("end", [True, False], ids=["whole", "cut off"])
@pytest.mark.parametrize("label", _KEY_LABELS)
@pytest.mark.parametrize("carrier", sorted(_KEY_CARRIERS))
def test_no_line_of_a_private_key_is_shown_wherever_the_block_stands(carrier, label, end):
    make, content_type = _KEY_CARRIERS[carrier]
    text = make(_key_block(label, end))
    for shown in _shown_both_ways(text, content_type):
        assert _KEY_MARK not in shown and "BEGIN" not in shown and "END " not in shown, shown
        assert MASK in shown, shown
        if "keepme" in text:
            assert "keepme" in shown, shown


@pytest.mark.parametrize("carrier", sorted(_KEY_CARRIERS))
def test_a_text_cut_at_any_point_shows_no_line_of_a_private_key(carrier):
    make, content_type = _KEY_CARRIERS[carrier]
    for end in (True, False):
        text = make(_key_block(end=end))
        for cut in range(1, len(text) + 1):
            shown = tc.mask_text(text[:cut], NONE, content_type)
            assert _KEY_MARK[:3] not in shown and _KEY_MARK[2:] not in shown, (text[:cut], shown)


@pytest.mark.parametrize("dashes, gap", [("----", " ")], ids=["ssh.com"])
@pytest.mark.parametrize("carrier", ["bare", "json", "xml", "form"])
def test_a_block_written_with_four_dashes_and_a_space_is_hidden(carrier, dashes, gap):
    make, content_type = _KEY_CARRIERS[carrier]
    for end in (True, False):
        block = _key_block("SSH2 ENCRYPTED PRIVATE KEY", end, dashes, gap)
        shown = tc.mask_text(make(block), NONE, content_type)
        assert _KEY_MARK not in shown and "BEGIN" not in shown and MASK in shown, shown


@pytest.mark.parametrize("text, content_type, shown", [
    ("{key}", "", "%s"),
    ("see {key} thanks", "", "see %s thanks"),
    ("pem={key}\nid=5", "", "pem=%s\nid=5"),
])
def test_a_private_key_block_is_one_mask_and_the_text_around_it_stays(text, content_type, shown):
    for label in _KEY_LABELS:
        assert tc.mask_text(text.replace("{key}", _key_block(label)), NONE, content_type) == shown % MASK


@pytest.mark.parametrize("text, shown", [
    (json.dumps({"pem": _key_block(), "id": 5}), '{"pem": "%s", "id": 5}'),
    (json.dumps({"note": "a " + _key_block() + " b", "id": 5}), '{"note": "a %s b", "id": 5}'),
    ("<r><pem>" + _key_block() + "</pem><id>5</id></r>", "<r><pem>%s</pem><id>5</id></r>"),
])
def test_a_whole_block_in_a_document_leaves_the_rest_as_it_was(text, shown):
    assert record_and_request_body(text) == [shown % MASK] * 2


@pytest.mark.parametrize("text", ["{key}", "see {key}\nid=5", 'he said "x" and <b>y</b> & {key}'])
def test_a_block_with_no_end_line_in_plain_text_is_hidden_to_the_end(text):
    given = text.replace("{key}", _key_block(end=False))
    assert tc.mask_text(given, NONE) == given[:given.index("-----BEGIN")] + MASK


@pytest.mark.parametrize("behind", ['"', "<", "&", "</b>", "]]>", '\\"', "a & b", '" , "x": "', "</pem>"])
@pytest.mark.parametrize("head", ["", "see ", "a=1 ", "<b>bold</b> then ", 'say "hi" then '])
def test_a_mark_that_ends_no_value_does_not_end_a_block_in_plain_text(behind, head):
    for begin in ("-----BEGIN PRIVATE KEY-----\n",
                  "-----BEGIN PGP PRIVATE KEY BLOCK-----\nComment: %s\n\n" % behind):
        text = head + begin + "lQOsBG %s %sa\n%sb==" % (behind, _KEY_MARK, _KEY_MARK)
        shown = tc.mask_text(text, NONE)
        assert _KEY_MARK not in shown and shown.endswith(MASK), (text, shown)


def _with_headers(comment, label="PGP PRIVATE KEY BLOCK", end=False, newline="\n", **marks):
    """A block with header lines before its key, as PGP (then an empty line) and ssh.com (none) write them."""
    lines = _key_block(label, end, **marks).split("\n")
    return newline.join(lines[:1] + ["Version: 1", "Comment: " + comment] + [""] * ("PGP" in label) + lines[1:])


@pytest.mark.parametrize("comment", ['"2048-bit rsa, bob@h"', "Bob & Alice", "R&D", "https://k.example/?a=1&b=2",
                                     '""x""', '"a \\\nb" & "c"'])
@pytest.mark.parametrize("carrier", sorted(_KEY_CARRIERS))
def test_a_mark_in_a_header_line_of_a_cut_off_block_does_not_end_it(carrier, comment):
    make, content_type = _KEY_CARRIERS[carrier]
    for newline in ("\n", "\r\n"):
        for block in (_with_headers(comment, newline=newline),
                      _with_headers(comment, "SSH2 ENCRYPTED PRIVATE KEY", newline=newline, dashes="----", gap=" ")):
            text = make(block)
            for shown in _shown_both_ways(text, content_type):
                assert _KEY_MARK not in shown and MASK in shown, (text, shown)
                assert "keepme" in shown or "keepme" not in text, (text, shown)


@pytest.mark.parametrize("text, content_type, shown", [
    ("private_key=" + _with_headers("Bob & Alice"), "", "private_key=%s"),
    ("pem=" + _with_headers("Bob & Alice") + "&id=5", _FORM_TYPE, "pem=%s&id=5"),
    ('id,key\n1,"' + _with_headers('""mine""') + '",x', "", 'id,key\n1,"%s",x'),
    # Cut off in the header line itself.
    ("pem=-----BEGIN PGP PRIVATE KEY BLOCK-----\nComment: Bob & Alice", "", "pem=%s"),
    # With white space in it the text may be no form: "&" ends the value only before the next name.
    ("pem=" + _key_block(end=False) + "\nthis & that", "", "pem=%s"),
    ("pem=" + _key_block(end=False) + "&id=5", "", "pem=%s&id=5"),
    # Without any it is one: a parameter with no value is the next one too.
    (urllib.parse.urlencode({"pem": _key_block(end=False)}) + "&all&id=5", _FORM_TYPE, "pem=%s&all&id=5"),
    # A mark straight behind the BEGIN line, whatever follows it: the key may be sent line by line behind it.
    ("pem=" + _B + "\n&raw&line2=SEKRIT", "", "pem=%s"),
    ("pem=" + _B + "\n&raw&line2=SEKRIT", _FORM_TYPE, "pem=%s"),
    ("pem=" + _B + "\r\n&&l=SEKRIT", _FORM_TYPE, "pem=%s"),
    ("pem=" + _B + " & &l=SEKRIT", "", "pem=%s"),
    ('["pem=' + _B + '\n&", "SEKRIT",]', "", '["pem=%s'),
    ("<p>pem=" + _B + "\n&</p><p>SEKRIT</p>", "", "<p>pem=%s"),
    # Another BEGIN line behind a mark that may be text of the first block: read by itself, its block has no end.
    ("pem=" + _B + "\nMIIE\n&" + _B + "\n&line2=SEKRIT", "", "pem=%s"),
    ("pem=" + _B + "\nMIIE\n&" + _B + "\n&line2=SEKRIT", _FORM_TYPE, "pem=%s"),
    ("pem=" + _B + "\nComment: &" + _B + "\n&line2=SEKRIT", "", "pem=%s"),
    ('pem="' + _B + '\nComment: "' + _B + '\n", SEKRIT', "", 'pem="%s'),
    ("<p>" + _B + "\nComment: </p><p>" + _B + "\n</p><p>SEKRIT</p>", "", "<p>%s"),
    # A quote inside the first block is not taken for the one that opens the value of the last.
    ("pem=" + _B + "\n&K:&b=+\":\"" + _B + _B + "<p>" + _E + _B + 'K", SEKRIT', "", "pem=%s"),
    # A value that holds two BEGIN lines and no such mark ends where it did.
    ('{"pem": "' + _B + "MIIE" + _B + 'MIIE", "id": 5,}', "", '{"pem": "%s", "id": 5,}'),
    # A line that only looks like the header of a block, behind the key, is no reason to read on.
    (json.dumps({"pem": _key_block(end=False), "b": "x\ny: z"})[:-1] + ",}", "", '{"pem": "%s", "b": "x\\ny: z",}'),
])
def test_where_a_cut_off_block_with_marks_in_it_ends(text, content_type, shown):
    assert tc.mask_text(text, NONE, content_type) == shown % MASK


def test_a_name_further_back_in_a_sentence_gives_a_cut_off_block_no_end():
    assert tc.mask_text("a=1 then " + _key_block(end=False) + "&id=5", NONE) == "a=1 then " + MASK


@pytest.mark.parametrize("comment", ["mine", '\\"mine\\"'])
def test_a_value_cut_off_in_a_header_line_of_a_block_ends_at_its_own_quote(comment):
    text = '{"k": "-----BEGIN PGP PRIVATE KEY BLOCK-----\\nComment: %s", "id": 5,}' % comment
    assert tc.mask_text(text, NONE) == '{"k": "%s", "id": 5,}' % MASK


def test_a_whole_block_sent_in_pieces_is_hidden_to_its_end_line():
    first, second = _key_block().replace("\n", "\\n").split("a+/")
    assert tc.mask_text('["%sa+/", "%s", 5,]' % (first, second), NONE) == '["%s", 5,]' % MASK


def test_a_whole_block_sent_in_pieces_with_another_behind_it_is_hidden_to_its_own_end_line():
    whole = _key_block().replace("\n", "\\n")
    first, second = whole.split("a+/")
    text = '["%sa+/", "%s", "%s", 5,]' % (first, second, whole)
    assert tc.mask_text(text, NONE) == '["%s", "%s", 5,]' % (MASK, MASK)


@pytest.mark.parametrize("text, content_type, shown", [
    (json.dumps({"pem": _key_block(end=False), "id": 5}), "", '{"pem": "%s", "id": 5}'),
    (json.dumps({"pem": _key_block(end=False), "id": 5})[:-1] + ",}", "", '{"pem": "%s", "id": 5,}'),
    ("<r><pem>%s</pem><id>5</id></r>" % _key_block(end=False), "", "<r><pem>%s</pem><id>5</id></r>"),
    ("<r><pem><![CDATA[%s]]></pem><id>5</id></r>" % _key_block(end=False), "",
     "<r><pem><![CDATA[%s]]></pem><id>5</id></r>"),
    (urllib.parse.urlencode({"pem": _key_block(end=False), "id": 5}), _FORM_TYPE, "pem=%s&id=5"),
    ("pem=" + urllib.parse.quote(_key_block(end=False), safe="") + "&id=5", "", "pem=%s&id=5"),
])
def test_a_block_with_no_end_line_hides_only_the_rest_of_its_value(text, content_type, shown):
    assert tc.mask_text(text, NONE, content_type) == shown % MASK


@pytest.mark.parametrize("items, shown", [
    (_key_block().split("\n"), [MASK] * 4),
    (_key_block(end=False).split("\n"), [MASK] * 3),
    (["a"] + _key_block().split("\n") + ["b"], ["a"] + [MASK] * 4 + ["b"]),
    # Lines with their line breaks kept, as a reader of a file line by line gives them.
    ([line + "\n" for line in _key_block(end=False).split("\n")], [MASK] * 3),
    ([line + "\\n" for line in _key_block(end=False).split("\n")], [MASK] * 3),
    # The block that ends an item is not the first to stand in the list with no END line.
    (["note " + _key_block(end=False)] + _key_block(end=False).split("\n"), ["note " + MASK] + [MASK] * 3),
    # Of two BEGIN lines with no END, the first decides: what stands between them is the first one's key.
    ((_key_block(end=False).split("\n")) * 2, [MASK] * 6),
    # With the END line, the lines behind the first of two BEGIN lines are all hidden.
    (_key_block(end=False).split("\n") + _key_block().split("\n"), [MASK] * 7),
    # An END line with no BEGIN is no block.
    (["-----END PRIVATE KEY-----", "b"], ["-----END PRIVATE KEY-----", "b"]),
    # A BEGIN line does not close the one before it.
    (["a " + _key_block(end=False), "b", "c " + _key_block(end=False)], ["a " + MASK, "b", "c " + MASK]),
    # A list that holds something else ends the lines.
    (_key_block(end=False).split("\n") + [1, "b"], [MASK] * 3 + [1, "b"]),
    # A block that ends where it began hides no item behind it.
    ([_key_block(), "b"], [MASK, "b"]),
    # A key cut off in the middle of a value says nothing of the items behind it.
    (["note " + _key_block(end=False), "b"], ["note " + MASK, "b"]),
])
def test_a_private_key_sent_as_a_list_of_its_lines_shows_none_of_them(items, shown):
    assert json.loads(tc.mask_text(json.dumps({"lines": items, "id": 5}), NONE)) == {"lines": shown, "id": 5}


@pytest.mark.parametrize("text", [
    "private_key=" + _key_block(), "private_key: " + _key_block(),
    "private_key=" + _key_block(end=False), "private_key: " + _key_block(end=False),
])
def test_no_line_of_a_key_behind_its_name_in_plain_text_is_shown(text):
    shown = tc.mask_text(text, NONE)
    assert _KEY_MARK not in shown and "KEY" not in shown, shown


@pytest.mark.parametrize("text, shown", [
    (_key_block() + "\nuser bob\n" + _key_block("RSA PRIVATE KEY"), "{m}\nuser bob\n{m}"),
    (json.dumps({"a": _key_block(end=False), "b": _key_block(), "c": "x"}), '{{"a": "{m}", "b": "{m}", "c": "x"}}'),
    (json.dumps({"a": _key_block(end=False), "b": _key_block(), "c": "x"})[:-1] + ",}",
     '{{"a": "{m}", "b": "{m}", "c": "x",}}'),
    ("a=" + _with_headers("Bob & Alice") + "&b=" + _with_headers("R & D") + "&c=" + _key_block() + "&d=x",
     "a={m}&b={m}&c={m}&d=x"),
    # The mark the first block may go on past opens the value of the second, so the third has no end.
    ("pem=" + _B + 'K\n&,"&b=' + _B + 'K"' + _B + "K&c=SEKRIT", 'pem={m}&b={m}"{m}'),
])
def test_two_blocks_are_two_masks_and_a_cut_one_does_not_take_the_next(text, shown):
    assert tc.mask_text(text, NONE) == shown.format(m=MASK)


@pytest.mark.parametrize("head, behind, tail", [
    # A closing tag of another name, or of a longer one, ends no element.
    ("<k>", "</b> %s" % _KEY_MARK, "</k>"),
    ("<k>", "</kk> %s" % _KEY_MARK, "</k>"),
    ("<k>", "", "</k >"),
    ("<k>", "", "</k"),
])
def test_only_the_closing_tag_of_the_element_ends_a_block_in_it(head, behind, tail):
    text = head + _key_block(end=False) + behind + tail
    assert tc.mask_text(text, NONE) == head + MASK + tail


@pytest.mark.parametrize("head", ["<k/> ", "<k ", "<k a='1'/>"])
def test_a_tag_that_opens_no_element_before_a_block_gives_it_no_end(head):
    assert tc.mask_text(head + _key_block(end=False) + "</k> keep", NONE) == head + MASK


def test_an_ampersand_ends_no_block_behind_a_value_with_no_name():
    assert tc.mask_text("a=1&" + _key_block(end=False) + "&more", NONE) == "a=1&" + MASK


def test_an_escaped_quote_inside_a_cut_off_block_does_not_end_it():
    begin = "-----BEGIN PGP PRIVATE KEY BLOCK-----"
    text = '{"k": "%s\\nComment: \\"mine\\"\\n%s", "id": 5,}' % (begin, _KEY_MARK)
    assert tc.mask_text(text, NONE) == '{"k": "%s", "id": 5,}' % MASK


def test_the_end_line_ends_a_block_whatever_marks_stand_in_it():
    text = '{"k": "%s", "id": 5,}' % _key_block("PGP PRIVATE KEY BLOCK").replace("\n", '\\nComment: "mine"\\n', 1)
    assert tc.mask_text(text.replace("\n", "\\n"), NONE) == '{"k": "%s", "id": 5,}' % MASK


def test_a_whole_block_ends_at_its_end_line_with_another_block_behind_it():
    first = _key_block("PGP PRIVATE KEY BLOCK").replace("\n", '\\nComment: "mine"\\n', 1).replace("\n", "\\n")
    text = '{"k": "%s", "l": "%s", "id": 5,}' % (first, _key_block().replace("\n", "\\n"))
    assert tc.mask_text(text, NONE) == '{"k": "%s", "l": "%s", "id": 5,}' % (MASK, MASK)


def test_an_end_line_alone_in_a_list_leaves_the_list_read_as_json():
    # Written out anew, as a document that was read is: the rules for text keep its spacing.
    assert tc.mask_text('["-----END PRIVATE KEY-----","b"]', NONE) == '["-----END PRIVATE KEY-----", "b"]'


# These show what they did before: none of them failed first.
def _not_secret(label):
    return "-----BEGIN %s-----\nMIIBkTCB\n-----END %s-----" % (label, label)


@pytest.mark.parametrize("label", ["CERTIFICATE", "PUBLIC KEY", "RSA PUBLIC KEY", "PGP PUBLIC KEY BLOCK",
                                   "CERTIFICATE REQUEST"])
def test_certificates_and_public_keys_stay_readable(label):
    block = _not_secret(label)
    for text in (block, json.dumps({"c": block, "note": "PRIVATE KEY"}), "<c>%s</c>" % block,
                 "c=" + urllib.parse.quote(block, safe="")):
        assert tc.mask_text(text, NONE) == text


def test_a_certificate_behind_a_private_key_is_shown():
    block = _not_secret("CERTIFICATE")
    assert tc.mask_text(_key_block() + "\n" + block, NONE) == MASK + "\n" + block
    assert json.loads(tc.mask_text(json.dumps({"a": _key_block() + "\n" + block, "b": block}), NONE)) == \
        {"a": MASK + "\n" + block, "b": block}


def test_the_words_private_key_alone_hide_nothing():
    for text in ("no PRIVATE KEY here", "BEGIN PRIVATE KEY", "--BEGIN PRIVATE KEY--", "-----END PRIVATE KEY----- x"):
        assert tc.mask_text(text, NONE) == text


def test_urls_headers_messages_and_hidden_values_show_what_they_did():
    block = _key_block().replace("\n", "%0A").replace(" ", "+")
    url = "https://h.example/p?pem=" + block
    assert tc.mask_url(url, NONE) == url
    assert tc.hide_text(_key_block(), NONE, "text/plain") == MASK
    assert tc.hide_url(url, frozenset(), NONE) == "https://h.example/%s?pem=%s" % (MASK, MASK)
    exchange = tc.Exchange("collect_url", None, 1, 0, "GET", url, [("Accept", _key_block(end=False))], None)
    shown = tc.public_exchange(exchange, frozenset(("accept",)), NONE)["request"]
    assert shown["url"] == url and shown["headers"] == [{"name": "Accept", "value": _key_block(end=False)}]
    result = tc.public_result([], [], 0, [_key_block()], [], False, _key_block(), 1, 2, NONE, frozenset())
    assert _KEY_MARK in result["message"] and _KEY_MARK in result["notes"][0]


@pytest.mark.parametrize("text", [
    _B * 12000, (_B + "\n") * 12000, ('"' + _B + '",') * 9000, ("a=" + _B + "&") * 9000, (_B + _B + _E) * 4000,
    _E * 14000, ("<a>" + _B) * 9000, "-" * 300000 + "PRIVATE", "\\" * 300000 + "PRIVATE",
    "-----BEGIN " + "AAAA " * 60000 + "PRIVATE", "%25" * 100000 + "PRIVATE", _B + '"' * 300000,
    _B + "\\" * 300000, _B + "&" * 300000, _B + '"' + " " * 300000, _B + "</" * 150000,
    _B + "\n" + "A: b\n" * 60000, _B + "\n" + "A: b\\\n" * 50000, ('a="' + _B + '\\nC: x",') * 7000,
    "a=" + _B + "x" * 150000 + " " + "&" * 150000, ("a=" + _B + "x&") * 9000, ("a=" + _B + " x& ") * 9000,
    "a=" + _B + "\n" + ("A: &" + _B + "\n") * 8000, ("a=" + _B + "\nA: &\nx&b=1 ") * 7000,
], ids=range(24))
def test_masking_hostile_private_key_blocks_takes_linear_time(text):
    # The scanner alone: the rules around it have their own hostile texts. CPU time, not the clock.
    started = time.process_time()
    tc._key_block_spans(text)  # pylint: disable=protected-access
    assert time.process_time() - started < 1
