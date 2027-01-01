"""Unit tests of restcollector_core: settings, requests, records, errors."""
import http.client
import json
import socket
import ssl
import urllib.error
import urllib.parse

import pytest

import restcollector_core as core

URL = "https://api.example.test/v1/records"
SECRET_HOST = "secret-host.example.test"


def settings(**raw):
    raw.setdefault("collect_url", URL)
    return core.parse_settings(raw)


def refused(**raw):
    with pytest.raises(core.SettingError) as info:
        settings(**raw)
    return info.value


# ------------------------------------------------------------- https URL

@pytest.mark.parametrize("url", [
    "http://api.example.test/", "ftp://api.example.test/", "file:///etc/passwd",
    "//api.example.test/", "api.example.test/x", "javascript:alert(1)",
])
def test_non_https_urls_are_refused(url):
    error = refused(collect_url=url)
    assert error.setting == "collect_url"
    assert "https://" in str(error)


def test_https_is_case_insensitive():
    assert settings(collect_url="HTTPS://api.example.test/x").collect_url.startswith("HTTPS://")


@pytest.mark.parametrize("url", [
    "https://", "https:///path", "https://user:pw@api.example.test/", "https://user@api.example.test/",
    "https://api.example.test/x#frag", "https://api.example.test/a b", "https://api.example.test/a\nb",
    "https://api.example.test/\x00", "https://api.example.test/café", "https://api.example.test\\x",
    "https://api.example.test:notaport/", "https://[::1/", "https://api.example.test/" + "a" * 9000,
])
def test_malformed_urls_are_refused(url):
    assert refused(collect_url=url).setting == "collect_url"


def test_missing_url_is_required():
    for blank in (None, "", "   "):
        assert "required" in str(refused(collect_url=blank))


def test_url_messages_never_repeat_the_url():
    for url in ("http://%s/path?token=abc123" % SECRET_HOST,
                "https://user:pw@%s/x?token=abc123" % SECRET_HOST,
                "https://%s/x?token=abc123#f" % SECRET_HOST):
        text = str(refused(collect_url=url))
        assert SECRET_HOST not in text and "abc123" not in text and "pw" not in text.split(":", 1)[1]


def test_template_cannot_make_the_url_plain_http():
    # The scheme is checked before and after substitution; a template in the
    # scheme position is refused when the stanza is saved.
    assert refused(collect_url="${latest}://api.example.test/").setting == "collect_url"
    ok = settings(collect_url="https://api.example.test/${latest}/x")
    assert core.build_request(ok, 1, 2).url == "https://api.example.test/2/x"


# --------------------------------------------------------------- settings

def test_defaults():
    s = settings()
    assert (s.method, s.verb, s.body, s.params, s.headers) == ("get", "", "", [], [])
    assert (s.timeout, s.data_field, s.interval) == (30, "", 300)


@pytest.mark.parametrize("method", ["get", "post", "post_with_body", "GET", " Post "])
def test_methods_accepted(method):
    assert settings(collect_method=method).method == method.strip().lower()


def test_unknown_method_names_the_allowed_values():
    error = refused(collect_method="put")
    assert error.setting == "collect_method"
    assert "post_with_body" in str(error)


def test_other_requires_an_allowed_verb():
    assert refused(collect_method="other").setting == "collect_verb"
    assert refused(collect_method="other", collect_verb="TRACE").setting == "collect_verb"
    assert refused(collect_method="other", collect_verb="CONNECT").setting == "collect_verb"
    assert settings(collect_method="other", collect_verb="patch").verb == "PATCH"


def test_a_stale_verb_is_ignored_when_the_method_is_not_other():
    assert settings(collect_method="get", collect_verb="TRACE").verb == ""


@pytest.mark.parametrize("value,expected", [("1", 1), ("30", 30), ("300", 300), (None, 30), ("", 30), (" 45 ", 45)])
def test_request_timeout_accepted(value, expected):
    assert settings(request_timeout=value).timeout == expected


@pytest.mark.parametrize("value", ["0", "301", "abc", "1.5", "-1", "1e3", "99999999", "٣"])
def test_request_timeout_refused_with_the_range(value):
    error = refused(request_timeout=value)
    assert error.setting == "request_timeout"
    assert "1 to 300" in str(error)
    assert len(value) < 3 or value not in str(error)


@pytest.mark.parametrize("value", ["*/5 * * * *", "0", "-1", "1.5", "abc", "99999999999"])
def test_interval_must_be_whole_seconds_not_cron(value):
    error = refused(interval=value)
    assert error.setting == "interval"
    assert "cron" in str(error)


def test_interval_accepted():
    assert settings(interval="3600").interval == 3600


def test_body_limits():
    assert settings(collect_body="x" * 65536).body
    assert refused(collect_body="x" * 65537).setting == "collect_body"
    assert refused(collect_body="a\x00b").setting == "collect_body"
    assert settings(collect_body='{"a":\n1}').body


def test_data_field_validation():
    assert settings(data_field="data.items.0").data_field == "data.items.0"
    for bad in ("a..b", ".a", "a.", "a\nb", "x" * 1025):
        assert refused(data_field=bad).setting == "data_field"


# ------------------------------------------------------ params and headers

def pairs(*items):
    return json.dumps([{"name": n, "value": v} for n, v in items])


def test_params_keep_order_and_repeated_names():
    s = settings(collect_params=pairs(("a", "1"), ("b", "2"), ("a", "3")))
    assert s.params == [("a", "1"), ("b", "2"), ("a", "3")]


@pytest.mark.parametrize("text", [
    "not json", "{}", '"x"', "[1]", '[{"name": "a"}]', '[{"value": "a"}]',
    '[{"name": "a", "value": "b", "extra": "c"}]', '[{"name": "a", "value": 1}]',
    '[{"name": 1, "value": "a"}]', '[{"name": "", "value": "a"}]',
    '[{"name": "a", "value": "x\\ny"}]', '[{"name": "a\\rb", "value": "x"}]',
    '[{"name": "a", "value": "x\\u0000"}]', "[" * 100000,
])
def test_malformed_pairs_are_refused_naming_the_setting(text):
    for setting in ("collect_params", "collect_headers"):
        error = refused(**{setting: text})
        assert error.setting == setting


def test_pair_counts_and_lengths():
    assert len(settings(collect_params=pairs(*[("n%d" % i, "v") for i in range(100)])).params) == 100
    assert refused(collect_params=pairs(*[("n%d" % i, "v") for i in range(101)])).setting == "collect_params"
    assert len(settings(collect_headers=pairs(*[("X-%d" % i, "v") for i in range(50)])).headers) == 50
    assert refused(collect_headers=pairs(*[("X-%d" % i, "v") for i in range(51)])).setting == "collect_headers"
    assert refused(collect_params=pairs(("n" * 257, "v"))).setting == "collect_params"
    assert refused(collect_params=pairs(("n", "v" * 8193))).setting == "collect_params"


@pytest.mark.parametrize("name", [
    "Authorization", "authorization", "AUTHORIZATION", "Proxy-Authorization", "Cookie",
    "Host", "Content-Length", "Transfer-Encoding", "Connection",
])
def test_refused_headers_case_insensitive(name):
    error = refused(collect_headers=pairs((name, "x")))
    assert error.setting == "collect_headers"
    assert "x" not in str(error).split("entry 1:", 1)[1].split("(")[0]


@pytest.mark.parametrize("name", ["Bad Name", "Bad:Name", "badé", "a(b)", "x/y"])
def test_header_names_must_be_tokens(name):
    assert "not a valid header name" in str(refused(collect_headers=pairs((name, "v"))))


def test_header_values_ascii_and_unique_names():
    assert refused(collect_headers=pairs(("X-A", "café"))).setting == "collect_headers"
    assert "twice" in str(refused(collect_headers=pairs(("X-A", "1"), ("x-a", "2"))))
    assert settings(collect_headers=pairs(("X-A", " 1 "))).headers == [("X-A", "1")]


def test_pair_messages_never_hold_the_values():
    error = str(refused(collect_headers=pairs(("Authorization", "Bearer sk-live-12345"))))
    assert "sk-live-12345" not in error


# ------------------------------------------------------------- time range

def test_first_run_covers_one_interval():
    assert core.time_range(None, 1000, 300) == (700, 1000)


def test_next_run_starts_where_the_last_ended():
    assert core.time_range(900, 1000, 300) == (900, 1000)


@pytest.mark.parametrize("previous", [2000, -5, "900", 900.5, True, [], {}])
def test_unusable_saved_value_is_a_first_run(previous):
    assert core.time_range(previous, 1000, 300) == (700, 1000)
    assert not core.usable_previous(previous, 1000)


# ---------------------------------------------------------------- request

def build(method="get", **raw):
    return core.build_request(settings(collect_method=method, **raw), 100, 160)


def header(request, name):
    return dict((k.lower(), v) for k, v in request.headers).get(name.lower())


def test_get_sends_params_in_the_query_and_no_body():
    r = build(collect_params=pairs(("since", "${earliest}"), ("until", "${latest}")))
    assert (r.method, r.body) == ("GET", None)
    assert r.url == URL + "?since=100&until=160"


def test_post_form_encodes_params_in_the_body():
    r = build("post", collect_params=pairs(("a", "x y"), ("b", "&=")))
    assert r.method == "POST"
    assert r.url == URL
    assert r.body == b"a=x+y&b=%26%3D"
    assert header(r, "content-type") == "application/x-www-form-urlencoded"


def test_post_with_body_sends_the_body_and_params_in_the_query():
    r = build("post_with_body", collect_body='{"from": ${earliest}}', collect_params=pairs(("p", "1")))
    assert r.method == "POST"
    assert r.url == URL + "?p=1"
    assert r.body == b'{"from": 100}'
    assert header(r, "content-type") == "application/json"


def test_plain_text_body_and_an_explicit_content_type():
    assert header(build("post_with_body", collect_body="hello"), "content-type") == "text/plain; charset=utf-8"
    r = build("post_with_body", collect_body="a=1", collect_headers=pairs(("content-type", "text/x")))
    assert [v for k, v in r.headers if k.lower() == "content-type"] == ["text/x"]


def test_post_with_an_empty_body_still_posts():
    r = build("post_with_body")
    assert (r.method, r.body) == ("POST", b"")


def test_other_uses_the_verb_and_sends_a_body_only_when_set():
    r = build("other", collect_verb="put", collect_body="x")
    assert (r.method, r.body) == ("PUT", b"x")
    r = build("other", collect_verb="delete")
    assert (r.method, r.body) == ("DELETE", None)


def test_body_is_not_sent_by_get():
    assert build("get", collect_body="ignored").body is None


def test_url_value_wins_over_a_parameter_of_the_same_name():
    r = core.build_request(
        settings(collect_url=URL + "?group=url&x=1", collect_params=pairs(("group", "param"), ("y", "2"), ("group", "again"))),
        1, 2)
    query = urllib.parse.parse_qsl(urllib.parse.urlsplit(r.url).query)
    assert query == [("group", "url"), ("x", "1"), ("y", "2")]


def test_url_value_wins_for_the_post_body_too():
    r = core.build_request(
        settings(collect_url=URL + "?group=url", collect_method="post",
                 collect_params=pairs(("group", "param"), ("y", "2"))), 1, 2)
    assert r.body == b"y=2"
    assert r.url.endswith("?group=url")


def test_precedence_applies_after_substitution():
    r = core.build_request(
        settings(collect_url=URL + "?since=7", collect_params=pairs(("since", "${earliest}"))), 1, 2)
    assert r.url.endswith("?since=7")


def test_substitution_in_headers_and_url():
    r = core.build_request(settings(collect_url=URL + "?t=${latest}",
                                    collect_headers=pairs(("X-From", "${earliest}"))), 5, 9)
    assert r.url.endswith("?t=9")
    assert header(r, "x-from") == "5"


def test_default_headers_are_added_unless_the_admin_sets_them():
    r = build()
    assert header(r, "user-agent").startswith("restcollector/")
    assert "json" in header(r, "accept")
    r = build(collect_headers=pairs(("user-agent", "mine"), ("ACCEPT", "text/plain")))
    assert [v for k, v in r.headers if k.lower() == "user-agent"] == ["mine"]
    assert [v for k, v in r.headers if k.lower() == "accept"] == ["text/plain"]


def test_a_substituted_url_is_checked_again():
    s = core.Settings("http://api.example.test/", "get", "", "", [], [], 30, "", 300)
    with pytest.raises(core.SettingError):
        core.build_request(s, 1, 2)


def test_nothing_outside_a_placeholder_is_evaluated():
    r = build("post_with_body", collect_body="{0.__class__} %(x)s {earliest} $5 $x")
    assert r.body == b"{0.__class__} %(x)s {earliest} $5 $x"


def test_a_dunder_name_in_a_placeholder_is_refused_at_save():
    error = refused(collect_method="post_with_body", collect_body="${earliest.__class__}")
    assert (error.setting, str(error)) == (
        "collect_body", "collect_body: position 12: a name must not start with __")


# ----------------------------------------------------------------- records

def records(body, field="", content_type="application/json"):
    if not isinstance(body, bytes):
        body = json.dumps(body).encode("utf-8")
    return core.extract_records(body, content_type, field)


def test_a_bare_array_is_one_event_per_element():
    assert records([{"id": 1}, {"id": 2}]) == ['{"id":1}', '{"id":2}']


def test_a_single_object_or_scalar_is_one_event():
    assert records({"id": 1, "a": [1, 2]}) == ['{"id":1,"a":[1,2]}']
    assert records(5) == ["5"]
    assert records("text") == ['"text"']


def test_an_empty_array_is_no_events():
    assert records([]) == []
    assert records({"items": []}, "items") == []


def test_data_field_dotted_path_and_index():
    body = {"data": {"items": [{"id": 1}, {"id": 2}]}, "meta": {"n": 2}}
    assert records(body, "data.items") == ['{"id":1}', '{"id":2}']
    assert records(body, "data.items.1") == ['{"id":2}']
    assert records(body, "meta") == ['{"n":2}']


def test_null_at_the_path_is_no_events():
    assert records({"items": None}, "items") == []


@pytest.mark.parametrize("field", ["missing", "data.nope", "data.items.9", "data.items.x", "meta.n.deeper"])
def test_a_missing_path_names_data_field(field):
    body = {"data": {"items": [1]}, "meta": {"n": 2}}
    with pytest.raises(core.ResponseError) as info:
        records(body, field)
    assert "data_field" in str(info.value)
    assert field not in str(info.value)


def test_non_json_is_one_raw_event_even_with_data_field():
    assert records(b"item-1\nitem-2\nitem-3\n", "items", "text/plain") == ["item-1\nitem-2\nitem-3"]


def test_empty_or_blank_body_is_no_events():
    assert records(b"") == []
    assert records(b"  \n ") == []


def test_unicode_is_kept_not_escaped():
    assert records([{"name": "café ☃"}]) == ['{"name":"café ☃"}']


def test_invalid_utf8_is_an_error_without_the_bytes():
    with pytest.raises(core.ResponseError) as info:
        core.extract_records(b'{"a": "\xff\xfe"}', "application/json", "")
    assert "not valid" in str(info.value)


def test_charset_from_content_type_and_bom():
    body = '[{"n": "café"}]'.encode("latin-1")
    assert records(body, "", "application/json; charset=ISO-8859-1") == ['{"n":"café"}']
    assert records(b"\xef\xbb\xbf[1]") == ["1"]
    with pytest.raises(core.ResponseError):
        records(b"[1]", "", "text/plain; charset=nonsense-9")


def test_characters_xml_cannot_carry_are_replaced():
    assert records(b"a\x01b\x0bc\td\n", "", "text/plain") == ["a�b�c\td"]
    out = records(b'["\\ud800x"]')
    assert out == ['"�x"']
    out[0].encode("utf-8")  # must be encodable


def test_deeply_nested_json_does_not_crash():
    assert records(("[" * 100000).encode()) == ["[" * 100000]


# ------------------------------------------------------------------- state

def test_state_round_trip_and_garbage():
    assert core.decode_state(core.encode_state(1700000000)) == 1700000000
    for bad in ("", "nope", "[]", "{}", '{"latest": "5"}', '{"latest": true}', '{"latest": 1.5}', None):
        assert core.decode_state(bad) is None


def test_checkpoint_name_is_a_hash_not_the_stanza():
    name = core.checkpoint_name("restcollector://../../etc/passwd")
    assert name.endswith(".json") and "/" not in name and ".." not in name


def test_display_name():
    assert core.display_name("restcollector://my collector") == "my collector"
    assert core.display_name("restcollector://a\nbé") == "a?b?"
    assert len(core.display_name("restcollector://" + "x" * 500)) == 100


# ------------------------------------------------------------ error text

ERRORS = [
    core.SettingError("request_timeout", "must be a whole number"),
    core.ResponseError("data_field was not found"),
    core.HTTPStatusError(500),
    core.ResponseTooLarge(),
    core.ResponseTooSlow(600),
    urllib.error.URLError(core.ResponseTooSlow(600)),
    core.RedirectRefused(),
    urllib.error.HTTPError("https://%s/x?t=1" % SECRET_HOST, 404, "Not Found", {}, None),
    urllib.error.HTTPError("https://%s/x?t=1" % SECRET_HOST, 302, "Found", {}, None),
    urllib.error.URLError(ssl.SSLCertVerificationError("certificate verify failed for %s" % SECRET_HOST)),
    urllib.error.URLError(socket.gaierror(-2, "Name or service not known: %s" % SECRET_HOST)),
    urllib.error.URLError(ConnectionRefusedError("refused %s" % SECRET_HOST)),
    urllib.error.URLError("reason %s" % SECRET_HOST),
    ssl.SSLError("bad %s" % SECRET_HOST),
    socket.timeout("timed out %s" % SECRET_HOST),
    TimeoutError("timed out %s" % SECRET_HOST),
    ConnectionResetError("reset %s" % SECRET_HOST),
    http.client.IncompleteRead(b"x"),
    http.client.RemoteDisconnected("gone %s" % SECRET_HOST),
    http.client.BadStatusLine("junk %s" % SECRET_HOST),
    OSError("oops %s" % SECRET_HOST),
    RuntimeError("boom %s?token=abc123" % SECRET_HOST),
]


@pytest.mark.parametrize("error", ERRORS, ids=lambda e: type(e).__name__)
def test_error_text_never_holds_the_exception_text(error):
    text = core.describe_error(error)
    assert text
    assert SECRET_HOST not in text and "abc123" not in text and "token" not in text


def test_a_3xx_that_is_not_a_redirect_is_described_by_its_status():
    error = urllib.error.HTTPError("https://%s/x" % SECRET_HOST, 304, "Not Modified", {}, None)
    assert core.describe_error(error) == "the server answered HTTP 304"
    error = urllib.error.HTTPError("https://%s/x" % SECRET_HOST, 307, "Temporary", {}, None)
    assert "redirect was not followed" in core.describe_error(error)


def test_records_are_serialised_one_at_a_time(monkeypatch):
    """A 16 MiB body of tiny records is millions of records: serialising all of
    them before the first is written doubles the peak memory."""
    calls = []
    real = core.json.dumps
    monkeypatch.setattr(core.json, "dumps", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    records = core.iter_records(b"[1,2,3]", "application/json", "")
    assert calls == []
    assert next(records) == "1" and len(calls) == 1
    assert list(records) == ["2", "3"]


def test_a_missing_data_field_raises_before_any_record_is_produced():
    with pytest.raises(core.ResponseError):
        core.iter_records(b'{"a": [1]}', "application/json", "b")


def test_error_text_says_what_to_check():
    assert "HTTP 500" in core.describe_error(core.HTTPStatusError(500))


def test_describe_error_names_the_request_by_its_setting_and_says_what_retrying_did():
    error = core.HTTPStatusError(503)
    assert core.describe_error(error) == "the server answered HTTP 503"
    error.setting = "discover_url"
    assert core.describe_error(error) == "the server answered HTTP 503 to the discover_url request"
    error.retry_note = "gave up after 5 retries"
    assert core.describe_error(error) == (
        "the server answered HTTP 503 to the discover_url request; gave up after 5 retries")
    assert core.retry_suffix(error) == "; gave up after 5 retries"
    assert core.retry_suffix(core.HTTPStatusError(500)) == ""
    timeout = TimeoutError("t")
    timeout.retry_note = "gave up after 1 retry"
    assert core.describe_error(timeout) == (
        "the server did not answer in time (see request_timeout); gave up after 1 retry")
    assert "16 MiB" in core.describe_error(core.ResponseTooLarge())
    # A request that used up its whole limit: request_timeout could not have helped, so it is not named.
    slow = core.ResponseTooSlow(600)
    slow.retry_note = "gave up after 1 retry"
    assert core.describe_error(slow) == (
        "the server did not send its whole response within 600 seconds, the limit for one request "
        "and its redirects; gave up after 1 retry")
    assert core.describe_error(urllib.error.URLError(core.ResponseTooSlow(25))).startswith(
        "the server did not send its whole response within 25 seconds")
    assert "certificate" in core.describe_error(ssl.SSLCertVerificationError("x"))
    assert "request_timeout" in core.describe_error(socket.timeout("x"))
    assert "resolved" in core.describe_error(socket.gaierror(-2, "x"))
    assert "not followed" in core.describe_error(core.RedirectRefused())
    assert core.describe_error(core.SettingError("collect_url", "must start with https://")).startswith("collect_url:")


# ------------------------------------------------- review findings (security)

@pytest.mark.parametrize("url", ["https://a..b/x", "https://" + "a" * 70 + ".example.test/", "https://.example.test/"])
def test_a_host_that_cannot_be_sent_is_refused_at_save(url):
    error = refused(collect_url=url)
    assert error.setting == "collect_url" and "host" in str(error)


@pytest.mark.parametrize("url", ["https://a\x24\x24{b}/x", "https://a{b}.example.test/", "https://a$b/",
                                 "https://a%41.example.test/", "https://a!b/", "https://[::1x]/"])
def test_a_host_with_characters_no_host_name_has_is_refused_at_save(url):
    # urlsplit takes anything before / ? or # as the host, so these passed and
    # only failed at run time as a name that does not resolve. (Python 3.11+
    # refuses a bad [IPv6] itself, as "not a valid URL"; 3.9 does not.)
    error = refused(collect_url=url)
    assert error.setting == "collect_url", url
    assert "host" in str(error) or "not a valid URL" in str(error), url


@pytest.mark.parametrize("url", ["https://api.example.test/", "https://API.Example.test:8443/x",
                                 "https://my_host.example.test/", "https://10.0.0.1/", "https://[::1]/",
                                 "https://[2001:db8::1]:8443/x"])
def test_ordinary_host_names_and_addresses_are_accepted(url):
    assert settings(collect_url=url).collect_url == url


def test_a_non_ascii_digit_in_data_field_is_not_an_index():
    with pytest.raises(core.ResponseError) as info:
        records([1, 2, 3], "²")
    assert "data_field" in str(info.value)


# ------------------------------------------------- templates in settings

def test_an_unknown_placeholder_is_refused_naming_the_setting_and_position():
    error = refused(collect_url=URL + "?a=${nope}")
    assert error.setting == "collect_url"
    assert str(error) == ("collect_url: position %d: unknown placeholder; " % (len(URL) + 6) +
                          "the placeholders are earliest, latest")
    assert "nope" not in str(error)
    with pytest.raises(core.SettingError) as info:
        core.parse_settings({"collect_url": URL + "?a=${nope}"}, has_account=True,
                            authentication="login")
    assert str(info.value).endswith("the placeholders are earliest, latest, secret, token")


def test_a_bad_template_names_the_entry_and_the_part():
    error = refused(collect_params=pairs(("a", "1"), ("b", "${earliest|nope}")))
    assert error.setting == "collect_params"
    assert str(error).startswith("collect_params: entry 2: the value: position 12: unknown filter;")
    error = refused(collect_params=pairs(("${nope}", "1")))
    assert str(error).startswith("collect_params: entry 1: the name: position 3: unknown placeholder")
    error = refused(collect_headers=pairs(("X-A", "${earliest|}")))
    assert str(error).startswith("collect_headers: entry 1: the value: position 12:")


@pytest.mark.parametrize("root,needs", [
    ("state.cursor", "state_tracking = true"),
])
@pytest.mark.parametrize("where", ["url", "param_name", "param_value", "header", "body"])
def test_a_placeholder_that_needs_a_setting_is_refused_saying_which(root, needs, where):
    text = "${%s}" % root
    raw = {
        "url": {"collect_url": URL + "?a=" + text},
        "param_name": {"collect_params": pairs((text, "1"))},
        "param_value": {"collect_params": pairs(("a", text))},
        "header": {"collect_headers": pairs(("X-A", text))},
        "body": {"collect_method": "post_with_body", "collect_body": text},
    }[where]
    error = refused(**raw)
    assert needs in str(error)
    assert "position" in str(error)


@pytest.mark.parametrize("where", ["collect_url", "collect_params", "collect_headers", "collect_body"])
def test_id_without_a_discover_type_is_refused_naming_discover_type(where):
    text = "${id}"
    raw = {"collect_url": URL + ("?a=" + text if where == "collect_url" else ""),
           "collect_params": pairs(("a", text)), "collect_headers": pairs(("X-A", text)),
           "collect_method": "post_with_body", "collect_body": text}
    keep = {"collect_url": raw["collect_url"], where: raw[where]}
    if where == "collect_body":
        keep["collect_method"] = "post_with_body"
    error = refused(**keep)
    assert str(error).startswith(where + ":")
    assert "uses ${id}, which needs discover_type (see the README's Discover)" in str(error)
    assert "position" in str(error)


def test_messages_never_repeat_the_template_text():
    marker = "marker-9f3a"
    for raw in ({"collect_url": URL + "?a=${%s}" % marker},
                {"collect_params": pairs(("a", "${earliest|%s}" % marker))},
                {"collect_headers": pairs(("X-A", "${%s.__x}" % marker))},
                {"collect_method": "post_with_body", "collect_body": "${earliest|strftime('%%Q-%s')}" % marker}):
        assert marker not in str(refused(**raw))


def test_the_url_scheme_and_host_cannot_come_from_a_placeholder():
    for url in ("${latest}://api.example.test/", "https://${latest}/x", "https://${latest}.example.test/",
                "http${latest}://api.example.test/"):
        assert refused(collect_url=url).setting == "collect_url"
    assert settings(collect_url="https://api.example.test/${latest|urlencode}").collect_url


def test_no_part_of_the_url_host_or_port_can_come_from_a_placeholder():
    # Once ${id} or ${state.x} exist their values come from an API response:
    # https://a${id} would let that response choose the host.
    for url in ("https://a${latest}/x", "https://api.example.test${latest}/x",
                "https://api.example.test${latest}", "https://api.example.test:${latest}/x",
                "https://api.example.test:44${latest}/x", "https://${'a'}.example.test/x"):
        error = refused(collect_url=url)
        assert error.setting == "collect_url", url
        assert "before the first placeholder" in str(error), url
    for url in ("https://api.example.test/${latest}", "https://api.example.test?a=${latest}",
                "https://api.example.test:8443/v1/${latest}", "HTTPS://API.example.test/${latest}"):
        assert settings(collect_url=url).collect_url == url


def test_a_url_whose_host_changes_when_rendered_is_not_sent():
    # build_request re-checks the host itself, so Settings made in code
    # (not through parse_settings) cannot send a request elsewhere either.
    s = settings()._replace(collect_url="https://a${latest}/x")
    with pytest.raises(core.SettingError) as info:
        core.build_request(s, 1, 2)
    assert info.value.setting == "collect_url" and "host name or port changed" in str(info.value)
    s = settings()._replace(collect_url="https://api.example.test/${latest}")
    assert core.build_request(s, 1, 2).url == "https://api.example.test/2"


def test_a_url_template_is_checked_with_its_placeholders_filled():
    assert refused(collect_url="https://api.example.test/a b/${latest}").setting == "collect_url"
    assert refused(collect_url="https://api.example.test/${latest}#x").setting == "collect_url"
    assert refused(collect_url="https://api.example.test/${if latest > 1 then 'x'}" + "a" * 8200
                   ).setting == "collect_url"


def test_formatted_times_in_params_headers_url_and_body():
    s = settings(
        collect_url=URL + "?q=${'a b&c'|urlencode}",
        collect_method="post_with_body",
        collect_body='{"from": "${earliest|iso8601}", "to": ${latest|epoch_ms}}',
        collect_params=pairs(("day", '${earliest|strftime("%Y-%m-%d")}'), ("s", "${latest|epoch}")),
        collect_headers=pairs(("X-Auth", "${'user:pw'|base64}"), ("X-Since", "${earliest|iso8601}")))
    r = core.build_request(s, 1765792800, 1765793100)
    assert r.url == URL + "?q=a%20b%26c&day=2025-12-15&s=1765793100"
    assert r.body == b'{"from": "2025-12-15T10:00:00Z", "to": 1765793100000}'
    assert header(r, "x-auth") == "dXNlcjpwdw=="
    assert header(r, "x-since") == "2025-12-15T10:00:00Z"


def test_a_placeholder_that_renders_empty_drops_its_parameter_or_header():
    s = settings(
        collect_params=pairs(("keep", "${earliest}"), ("gone", "${if earliest < 0 then 'x'}"),
                             ("flag", ""), ("${if earliest < 0 then 'n'}", "v"),
                             ("fallback", "${if earliest < 0 then 'x' else ''|default('d')}")),
        collect_headers=pairs(("X-Gone", "${if earliest < 0 then 'x'}"), ("X-Flag", ""),
                              ("X-Keep", "${latest}")))
    r = core.build_request(s, 100, 160)
    assert r.url == URL + "?keep=100&flag=&fallback=d"
    assert header(r, "x-gone") is None
    assert header(r, "x-flag") == ""
    assert header(r, "x-keep") == "160"


def test_conditional_parameters_are_mutually_exclusive():
    s = settings(collect_params=pairs(
        ("since", "${if earliest > 50 then earliest|iso8601}"),
        ("window", "${if earliest <= 50 then latest}")))
    assert core.build_request(s, 100, 160).url.endswith("?since=1970-01-01T00%3A01%3A40Z")
    assert core.build_request(s, 10, 160).url.endswith("?window=160")


def test_a_literal_placeholder_is_written_with_a_doubled_dollar():
    s = settings(collect_params=pairs(("a", "$${earliest}"), ("b", "price=$5"), ("c", "$$x")),
                 collect_url="https://api.example.test/a$b")
    r = core.build_request(s, 1, 2)
    assert r.url == "https://api.example.test/a$b?a=%24%7Bearliest%7D&b=price%3D%245&c=%24%24x"


def test_a_url_parameter_with_the_same_name_still_wins():
    s = settings(collect_url=URL + "?t=1", collect_params=pairs(("t", "${latest}"), ("u", "${latest}")))
    assert core.build_request(s, 1, 2).url == URL + "?t=1&u=2"


def _hand_built(**changes):
    """A Settings that skipped parse_settings, as one saved by an older version
    (or a future check that misses something) would arrive at run time."""
    fields = dict(collect_url=URL, method="get", verb="", body="", params=[], headers=[],
                  timeout=30, data_field="", interval=3600, authentication="none")
    fields.update(changes)
    return core.Settings(**fields)


def test_a_time_filter_on_something_that_is_not_a_time_fails_the_run():
    s = _hand_built(params=[("a", "${'abc'|iso8601}")])
    with pytest.raises(core.SettingError) as info:
        core.build_request(s, 1, 2)
    assert str(info.value) == ("collect_params: entry 1: the value: position 9: "
                               "iso8601 needs a time in epoch seconds")
    assert "abc" not in str(info.value)
    assert core.describe_error(info.value) == str(info.value)


# ------------------------------------------- checked with sample values on save

def test_a_time_filter_on_something_that_is_not_a_time_is_refused_when_saved():
    error = refused(collect_params=pairs(("a", "${'abc'|iso8601}")))
    assert error.setting == "collect_params"
    assert str(error) == ("collect_params: entry 1: the value: position 9: "
                          "iso8601 needs a time in epoch seconds")
    assert "abc" not in str(error)


@pytest.mark.parametrize("raw,setting", [
    ({"collect_url": "https://api.example.test/x?a=${'abc'|epoch}"}, "collect_url"),
    ({"collect_headers": pairs(("X-A", "${'abc'|epoch_ms}"))}, "collect_headers"),
    ({"collect_method": "post_with_body", "collect_body": '{"a": "${\'abc\'|iso8601}"}'}, "collect_body"),
    ({"collect_method": "other", "collect_verb": "PUT", "collect_body": "${'abc'|iso8601}"}, "collect_body"),
    ({"collect_params": pairs(("${'abc'|iso8601}", "1"))}, "collect_params"),
])
def test_every_setting_that_is_rendered_is_checked_when_saved(raw, setting):
    assert refused(**raw).setting == setting


@pytest.mark.parametrize("url", [
    "https://api.example.test/${'a b'}",  # a space in the path
    "https://api.example.test/x${'#top'}",  # a fragment
    "https://api.example.test/x${'ca\u00e9'}",  # non-ASCII
])
def test_a_placeholder_that_puts_a_character_a_url_cannot_hold_in_it_is_refused_when_saved(url):
    error = refused(collect_url=url)
    assert error.setting == "collect_url"
    for leaked in ("a b", "top"):
        assert leaked not in str(error)


def test_values_known_only_at_run_time_never_make_the_check_refuse():
    """secret, token and discovered fields are sampled as "1", which every filter
    and position accepts: only a template that fails whatever they are is refused."""
    s = core.parse_settings(dict(
        collect_url="https://api.example.test/${secret:key|urlencode}/x",
        collect_params=pairs(("since", "${earliest|iso8601}"), ("s", "${secret:key|base64}"),
                             ("t", "${'1'|iso8601}")),
        collect_headers=pairs(("Authorization", "Bearer ${secret:key}")),
        state_tracking="1"), has_account=True)
    assert s.collect_url.startswith("https://api.example.test/")
    settings(collect_url=URL, collect_params=pairs(("w", "${state.since|iso8601}"),
                                                    ("d", "${if state.more == true then 'x'}")),
             state_tracking="1")


def test_item_fields_are_sampled_whether_used_whole_or_by_field():
    raw = {"collect_url": "https://api.example.test/${id}/x",
           "collect_params": pairs(("a", "${id|iso8601}"), ("b", "${item.created|iso8601}"),
                                   ("c", "${other}"))}
    assert core.parse_settings(raw, item_fields=True).item_fields


def test_a_deep_item_field_path_is_not_refused_on_a_sample_it_cannot_follow():
    """The sample has one level; a path two levels deep would render empty, and an
    empty value in a time filter is not what the real item will hold."""
    raw = {"collect_url": URL, "collect_params": pairs(("a", "${item.meta.created|iso8601}"))}
    assert core.parse_settings(raw, item_fields=True).params


def test_a_name_used_whole_and_by_field_in_one_text_is_not_refused():
    """${id} whole and ${id.x} in the same text: a scalar id serves the first and
    leaves the second empty, so the sample (one shape per name) cannot judge it."""
    raw = {"collect_url": URL, "collect_params": pairs(("a", "${id|iso8601}${id.x}"))}
    assert core.parse_settings(raw, item_fields=True).params


def test_the_discover_request_is_checked_when_saved():
    raw = {"discover_url": "https://api.example.test/${'a b'}", "discover_type": "http_request"}
    with pytest.raises(core.SettingError) as info:
        core.parse_settings(raw, prefix="discover")
    assert info.value.setting == "discover_url"


def test_a_failing_template_is_refused_before_any_run_with_the_positioned_message():
    """The same text the run would have logged, now at save time."""
    with pytest.raises(core.SettingError) as info:
        core.build_request(_hand_built(collect_url="https://api.example.test/${'a b'}"), 1, 2)
    run_time = str(info.value)
    assert str(refused(collect_url="https://api.example.test/${'a b'}")) == run_time


def test_a_rendered_header_value_with_a_line_break_is_refused(monkeypatch):
    s = settings(collect_headers=pairs(("X-A", "${earliest}")))
    # Nothing available now can hold one; a later root (an id or a saved
    # value from a response) can, so the check is exercised by forcing it.
    import restcollector_template_core as t
    monkeypatch.setattr(t._Value, "render", lambda self, ctx: "a\r\nX-Evil: 1")
    with pytest.raises(core.SettingError) as info:
        core.build_request(s, 1, 2)
    assert str(info.value) == ("collect_headers: entry 1: the value after replacement holds a "
                               "character a header cannot carry")
    assert "Evil" not in str(info.value)


def test_rendered_lengths_are_limited(monkeypatch):
    import restcollector_template_core as t
    big = "x" * 70000
    # Saved first: with the render patched, saving itself would refuse them.
    saved = [settings(**raw) for raw in (
        {"collect_headers": pairs(("X-A", "${earliest}"))},
        {"collect_params": pairs(("a", "${earliest}"))},
        {"collect_method": "post_with_body", "collect_body": "${earliest}"})]
    monkeypatch.setattr(t._Value, "render", lambda self, ctx: big)
    for s in saved:
        with pytest.raises(core.SettingError):
            core.build_request(s, 1, 2)


def test_a_hostile_body_of_dollars_and_braces_is_handled_quickly():
    import time
    for text in ("$" * 60000, "${" * 30000, "$${" * 20000, "{$" * 30000):
        # CPU time, not the clock: a busy host makes a test wait for a core.
        began = time.process_time()
        try:
            settings(collect_method="post_with_body", collect_body=text)
        except core.SettingError:
            pass
        assert time.process_time() - began < 1


@pytest.mark.parametrize("raw", [
    {"collect_url": URL + "?a=${earliest.ms}"},
    {"collect_params": pairs(("a", "${latest.0|epoch_ms}"))},
    {"collect_params": pairs(("${earliest.x}", "1"))},
    {"collect_headers": pairs(("X-A", "${if earliest.x == 1 then 'y'}"))},
    {"collect_method": "post_with_body", "collect_body": "${earliest.value}"},
])
def test_a_field_after_earliest_or_latest_is_refused_not_sent_empty(raw):
    error = refused(**raw)
    assert "position" in str(error)
    assert str(error).endswith("earliest and latest are numbers and have no fields; "
                               "remove the part after the dot")


# ------------------------------------------------------------ paging requests

class Page:
    def __init__(self, url=None, params=()):
        self.url, self.params = url, list(params)


def test_paging_parameters_replace_the_urls_and_collect_params_same_named_values_for_get():
    params = json.dumps([{"name": "page", "value": "9"}, {"name": "q", "value": "x y"}])
    request = core.build_request(
        settings(collect_url=URL + "?page=7&keep=a%20b&size=1", collect_params=params), 100, 160,
        Page(params=[("page", "2"), ("size", "5")]))
    query = urllib.parse.urlsplit(request.url).query
    assert query == "keep=a%20b&q=x+y&page=2&size=5"


def test_paging_parameters_go_in_the_form_body_for_post():
    params = json.dumps([{"name": "page", "value": "9"}, {"name": "q", "value": "x"}])
    request = core.build_request(settings(collect_method="post", collect_params=params), 100, 160,
                                 Page(params=[("page", "2")]))
    assert request.url == URL
    assert request.body == b"q=x&page=2"


def test_a_cursor_value_is_url_encoded_never_spliced_into_the_url():
    request = core.build_request(settings(), 100, 160, Page(params=[("next", "a&b=c#d /e")]))
    assert request.url == URL + "?next=a%26b%3Dc%23d+%2Fe"


def test_a_followed_url_is_used_as_given_and_keeps_method_headers_and_body():
    s = settings(collect_method="post_with_body", collect_body='{"a":1}', collect_params=json.dumps(
        [{"name": "since", "value": "${earliest}"}]),
        collect_headers=json.dumps([{"name": "X-Key", "value": "k"}]))
    request = core.build_request(s, 100, 160, Page(url="https://api.example.test/v1/records?c=5"))
    assert request.url == "https://api.example.test/v1/records?c=5"
    assert request.method == "POST" and request.body == b'{"a":1}'
    assert ("X-Key", "k") in request.headers


def test_a_followed_url_must_still_be_https():
    with pytest.raises(core.SettingError):
        core.build_request(settings(), 100, 160, Page(url="http://api.example.test/x"))


def test_no_page_changes_nothing():
    assert core.build_request(settings(), 100, 160, None) == core.build_request(settings(), 100, 160)


def test_parse_body_once_serves_the_records_and_the_pager():
    parsed = core.parse_body(b'{"items":[1,2],"next":"x"}', "application/json")
    assert parsed.is_json and parsed.data["next"] == "x"
    assert list(core.iter_records_from(parsed, "items")) == ["1", "2"]
    raw = core.parse_body(b" plain text ", "text/plain")
    assert not raw.is_json and list(core.iter_records_from(raw, "items")) == ["plain text"]


# ---------------------------------------------------------------- authentication roots

def test_token_is_accepted_only_with_a_login_account_and_secret_with_any_account():
    login = {"collect_url": URL + "?a=${token}",
             "collect_params": pairs(("t", "${token}")), "collect_method": "post_with_body",
             "collect_body": "${token}"}
    assert core.parse_settings(login, authentication="login", has_account=True).authentication == "login"
    for kind in ("none", "basic"):
        with pytest.raises(core.SettingError) as info:
            core.parse_settings(login, authentication=kind, has_account=True)
        assert "authentication = login" in str(info.value)
    with pytest.raises(core.SettingError) as info:
        core.parse_settings(login)  # no account at all
    assert "needs an account" in str(info.value)
    secret = {"collect_url": URL + "?a=${secret:k.v}", "collect_body": "${secret:k}"}
    for kind in ("none", "basic", "login"):
        assert core.parse_settings(secret, authentication=kind, has_account=True).has_account
    with pytest.raises(core.SettingError) as info:
        core.parse_settings(secret)
    assert str(info.value).startswith("collect_url: position") and "needs an account" in str(info.value)
    assert core.parse_settings({"collect_url": URL}).authentication == "none"


def test_a_collectors_own_authentication_settings_are_not_read():
    """The removed per-collector settings sit in an old stanza without effect."""
    settings = core.parse_settings({"collect_url": URL, "authentication": "login", "username": "u",
                                    "login_url": "https://x.example.test/l"})
    assert settings.authentication == "none" and not settings.has_account


@pytest.mark.parametrize("value", ["orders_api", "A", "a" * 64, "0a-b_c"])
def test_an_account_name_is_accepted(value):
    assert core.parse_account_setting({"account": " %s " % value}) == value


@pytest.mark.parametrize("value", ["a" * 65, "_a", "-a", "a b", "a/b", "..", "a.b", "é", "a\nb", "default",
                                   "DEFAULT", "a\ud800", "a\x00", 5, ["a"]])
def test_an_account_name_is_refused_naming_the_setting_not_the_value(value):
    with pytest.raises(core.SettingError) as info:
        core.parse_account_setting({"account": value})
    assert info.value.setting == "account"
    assert not any(c in str(info.value) for c in ("\ud800", "\x00"))


def test_a_blank_account_means_no_authentication():
    assert core.parse_account_setting({}) == "" and core.parse_account_setting({"account": "  "}) == ""


def test_build_request_renders_token_and_secret_from_the_extra_context():
    settings = core.parse_settings({
        "collect_url": URL + "?a=${token}",
        "collect_headers": pairs(("X-Key", "${secret:k}"))}, authentication="login", has_account=True)
    prepared = core.build_request(settings, 1, 2,
                                  extra_context={"token": "T-1", "secret": lambda name: "S-" + name})
    assert prepared.url.endswith("?a=T-1") and ("X-Key", "S-k") in prepared.headers


def test_a_secret_without_a_resolver_is_refused_at_run_time():
    settings = core.parse_settings({"collect_url": URL + "?a=${secret:k}"}, has_account=True)
    with pytest.raises(core.SettingError) as info:
        core.build_request(settings, 1, 2)
    assert "a secret cannot be read here" in str(info.value)


# ------------------------------------------------------------ run marker (#223)

def test_a_run_marker_round_trips_and_is_running_only_inside_its_window():
    text = core.encode_running(1000, 1700, 42)
    assert core.decode_running(text, 1000) is True
    assert core.decode_running(text, 1699.9) is True
    assert core.decode_running(text, 1700) is False       # the time limit has passed
    assert core.decode_running(text, 940) is True          # a clock a minute behind
    assert core.decode_running(text, 939) is False         # a marker from the future is not trusted
    assert core.decode_running(text, 1100, alive=lambda pid: pid == 42) is True
    assert core.decode_running(text, 1100, alive=lambda pid: False) is False
    assert core.decode_running(text, 1100, alive=lambda pid: None) is True   # cannot be told


def test_a_renewed_marker_is_running_though_its_run_began_more_than_the_ceiling_ago():
    # A run that outlasts its first until moves until on and leaves started where it was.
    text = core.encode_running(1000, 6000, 1)
    assert 6000 - 1000 > core.MAX_RUNNING_SPAN
    assert core.decode_running(text, 5000) is True
    assert core.decode_running(text, 5999) is True
    assert core.decode_running(text, 6000) is False


def test_a_marker_that_says_more_than_the_ceiling_ahead_of_the_read_is_not_running():
    text = core.encode_running(1000, 6000, 1)
    assert core.decode_running(text, 1100) is False     # until 4900 s after now
    edge = 6000 - core.MAX_RUNNING_SPAN
    assert core.decode_running(text, edge) is True
    assert core.decode_running(text, edge - 1) is False


def test_the_longest_renewal_is_inside_the_ceiling():
    # A renewal says at most three waits of the largest request_timeout and one response ahead.
    assert 3 * core.MAX_TIMEOUT + 600 <= core.MAX_RUNNING_SPAN


def test_a_marker_that_ends_before_it_began_is_not_running():
    assert core.decode_running(core.encode_running(1000, 900, 1), 950) is False
    assert core.decode_running(core.encode_running(1000, 900, 1), 899) is False


def test_a_marker_is_named_by_a_hash_beside_the_checkpoint_and_the_last_run_record():
    name = core.running_name("restcollector://a/b")
    assert name.endswith(core.RUNNING_SUFFIX) and "/" not in name
    assert name != core.status_name("restcollector://a/b")
    assert core.running_name("restcollector://a/b") != core.running_name("restcollector://a")
    assert name.split(".")[0] == core.checkpoint_name("restcollector://a/b").split(".")[0]


@pytest.mark.parametrize("text", [
    "", "null", "[]", "5", "{}", "not json", '{"started": 1}', "x" * 300,
    '{"started": true, "until": 5, "pid": 1}', '{"started": 1000, "until": 1500, "pid": true}',
    '{"started": "1000", "until": 1500, "pid": 1}', '{"started": 1000, "until": 1500, "pid": 0}',
    '{"started": 1000, "until": 1500, "pid": -1}', '{"started": 1000, "until": 1500, "pid": 1.5}',
    '{"started": 1000, "until": 1500, "pid": 4294967296}',
    '{"started": 1000, "until": 1e400, "pid": 1}', '{"started": 1000, "until": NaN, "pid": 1}',
    '{"started": 1000, "until": Infinity, "pid": 1}',
    '{"started": 1000, "until": 10000000000000, "pid": 1}',      # far in the future
    '{"started": 1000, "until": 9999999, "pid": 1}',             # a span far over the ceiling
    '{"started": -5, "until": 1500, "pid": 1}', '{"started": 0, "until": 1500, "pid": 1}',
    '{"started": 1600, "until": 1500, "pid": 1}', '{"started": 1e30, "until": 1e30, "pid": 1}',
    '{"started": ' + "9" * 5000 + ', "until": 1500, "pid": 1}',
])
def test_a_marker_that_is_not_three_sane_numbers_is_not_running(text):
    assert core.decode_running(text, 1100, alive=lambda pid: True) is False


@pytest.mark.parametrize("now", [None, True, "1100", float("nan"), [1], {}])
def test_a_clock_that_is_not_a_number_is_not_running(now):
    assert core.decode_running(core.encode_running(1000, 1500, 1), now) is False


@pytest.mark.parametrize("value", [None, 5, b"x", ["x"], {"a": 1}])
def test_a_marker_that_is_not_text_is_not_running(value):
    assert core.decode_running(value, 1100) is False


def test_a_value_that_cannot_be_encoded_is_described_in_plain_words_without_the_value():
    value = "secret-7f3a" + chr(0xD800)
    with pytest.raises(UnicodeEncodeError) as caught:
        value.encode("utf-8")
    text = core.describe_error(caught.value)
    assert "a character that cannot be sent" in text and "settings and secrets" in text
    assert "secret-7f3a" not in text and "UnicodeEncodeError" not in text


# undefined raises UnicodeError itself, not the decode subclass; punycode does on Python 3.9.
@pytest.mark.parametrize("charset", ["undefined", "punycode"])
def test_a_character_set_that_cannot_decode_the_body_is_a_response_error(charset):
    with pytest.raises(core.ResponseError) as caught:
        core.decode_body(b"[1]", "application/json; charset=" + charset)
    assert str(caught.value) == ("the response is not valid text in its character set "
                                 "(the declared one)")


@pytest.mark.parametrize("error, text", [
    (OSError(), "a network error occurred (OSError)"),
    (UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
     "an unexpected error occurred (UnicodeDecodeError)"),
    (KeyError("x"), "an unexpected error occurred (KeyError)")])
def test_only_an_encoding_failure_is_described_as_a_character_that_cannot_be_sent(error, text):
    assert core.describe_error(error) == text


# ----------------------------------------- a dotted key: a name that holds a dot


def test_data_field_finds_records_under_a_dotted_key():
    body = b'{"d": {"value.list": [{"id": 1}, {"id": 2}]}}'
    assert core.extract_records(body, "application/json", "d.value.list") == ['{"id":1}', '{"id":2}']


def test_a_data_field_in_neither_the_levels_nor_a_dotted_key_is_not_found():
    with pytest.raises(core.ResponseError) as info:
        core.extract_records(b'{"d.value": [1]}', "application/json", "d.items")
    assert str(info.value) == ("data_field was not found in the response; check the setting against "
                               "the response's structure")
