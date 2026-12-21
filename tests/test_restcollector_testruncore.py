"""Unit tests of the test run's rules: what a request may say, and what an answer may show.

These test new code, so none of them failed first against an older version; the leak sweep in
test_restcollector_testrun.py was run against a redactor that does nothing to see it bite.
"""
import base64
import json
import time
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


@pytest.mark.parametrize("text", ['"token":"' * 200000, "<token>" * 200000, "token='" * 200000,
                                  "a:" * 500000, "token" + " " * 1000000 + "x", "token: x, " * 200000])
def test_masking_hostile_text_takes_linear_time(text):
    started = time.monotonic()
    tc.mask_text(text, NONE, "text/plain")
    assert time.monotonic() - started < 10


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
                              "records", "records_total"]
    assert result["cut_short"] == []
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
        ("c1", {"collect_url": "x"}, 1, 20)
    assert tc.parse_request(body(name="c1")) == ("c1", None, None, None)
    assert tc.parse_request(body(settings={})) == (None, {}, None, None)


@pytest.mark.parametrize("raw,status", [
    ("", 400), (None, 400), ("[]", 400), ("{", 400), ("{}", 400), (body(name=None), 400),
    (body(name=""), 400), (body(name="a\nb"), 400), (body(name="c", settings=[]), 400),
    (body(name="c", settings="x"), 400), (body(name="c", extra=1), 400),
    (body(name="c", earliest=-1), 400), (body(name="c", earliest=True), 400),
    (b"x" * (collectorscore.MAX_SAVE_BYTES + 1), 413),
])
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

    def __call__(self, name, values, earliest, latest):
        self.calls.append((name, values, earliest, latest))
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
