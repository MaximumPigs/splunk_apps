"""Unit tests of restcollector's authentication logic (pure: no Splunk, no network)."""
import base64
import json
import logging
import time

import pytest

import restcollector_auth_core as auth
import restcollector_core as core
import restcollector_http as http

URL = "https://api.example.test/records"
LOGIN = "https://auth.example.test/login"


def parsed(**raw):
    raw = dict({"collect_url": URL}, **raw)
    settings = core.parse_settings(raw)
    return auth.parse_auth(raw, settings)


def refused(**raw):
    with pytest.raises(core.SettingError) as info:
        parsed(**raw)
    return info.value


LOGIN_RAW = {"authentication": "login", "username": "alice", "login_url": LOGIN}


def login(**more):
    return dict(LOGIN_RAW, **more)


# ------------------------------------------------------- save-time refusals

@pytest.mark.parametrize("raw,setting,words", [
    ({"authentication": "sideways"}, "authentication", "must be one of none, basic, login"),
    ({"authentication": "basic"}, "username", "is required"),
    ({"authentication": "basic", "username": "a:b"}, "username", "colon"),
    ({"authentication": "login", "username": "a"}, "login_url", "required"),
    (login(login_url="http://auth.example.test/x"), "login_url", "https://"),
    (login(login_url="https://u:p@auth.example.test/x"), "login_url", "user name"),
    (login(login_url="https://auth.example.test/${username}"), "login_url", "no placeholders"),
    (login(token_from_header="X-T", token_attribute="a.b"), "token_attribute", "cannot be set together"),
    (login(token_attribute="a..b"), "token_attribute", "dotted path"),
    (login(token_from_header="bad name"), "token_from_header", "header name"),
    (login(auth_header="Host"), "auth_header", "set by the request itself"),
    (login(auth_header="bad name"), "auth_header", "header name"),
    (login(authorize_expression="Bearer"), "authorize_expression", "${token}"),
    (login(authorize_expression="Bearer ${token"), "authorize_expression", "position"),
    (login(authorize_expression="${token} ${earliest}"), "authorize_expression", "unknown placeholder"),
    (login(login_body="x" * 65537), "login_body", "at most 65536"),
    (login(login_body="a=${nope}"), "login_body", "unknown placeholder"),
    (login(login_body="a=${token}"), "login_body", "authentication = login"),
    (login(auth_request_headers="not json"), "auth_request_headers", "JSON array"),
    (login(auth_request_headers='[{"name":"Host","value":"x"}]'), "auth_request_headers", "not accepted"),
    (login(auth_request_headers='[{"name":"X","value":"${token}"}]'), "auth_request_headers", "authentication = login"),
    (login(collect_headers='[{"name":"authorization","value":"${secret:k}"}]'), "collect_headers", "set by authentication"),
    # basic sends its own Authorization; a second one would be replaced without a word.
    ({"authentication": "basic", "username": "a",
      "collect_headers": '[{"name":"Authorization","value":"Bearer ${secret:k}"}]'},
     "collect_headers", "the Authorization header is set by authentication"),
    ({"authentication": "basic", "username": "a", "collect_url": URL + "?x=${token}"}, "collect_url", "authentication = login"),
    ({"authentication": "none", "collect_headers": '[{"name":"X","value":"${password}"}]'}, "collect_headers", "only available in login_body"),
    ({"authentication": "login", "username": "a", "login_url": LOGIN, "collect_headers": '[{"name":"X","value":"${username}"}]'}, "collect_headers", "only available in login_body"),
])
def test_save_time_refusals_name_the_setting_and_never_a_value(raw, setting, words):
    raw = dict({"collect_url": URL}, **raw)
    with pytest.raises(core.SettingError) as info:
        auth.parse_auth(raw, core.parse_settings(raw))
    assert info.value.setting == setting and words in str(info.value), str(info.value)
    assert "api.example.test" not in str(info.value) and "alice" not in str(info.value)


# The sign-in templates are built once with sample values when saved, as the
# collect request is: what parses but can only fail at sign-in is refused then.
@pytest.mark.parametrize("more,setting,words", [
    ({"login_body": "a=${'abc'|iso8601}"}, "login_body", "position 11: iso8601 needs a time"),
    ({"login_body": "a=${username|epoch}"}, "login_body", "position 14: epoch needs a time"),
    ({"auth_request_headers": '[{"name":"X","value":"${username|epoch_ms}"}]'},
     "auth_request_headers", "entry 1: the value: position 12: epoch_ms needs a time"),
    ({"authorize_expression": "Bearer ${token} ${'abc'|epoch}"}, "authorize_expression",
     "position 25: epoch needs a time"),
])
def test_a_sign_in_template_that_can_only_fail_at_sign_in_is_refused_when_saved(more, setting, words):
    error = refused(**login(**more))
    assert error.setting == setting and words in str(error), str(error)
    assert "abc" not in str(error) and "alice" not in str(error)


def test_the_sign_in_sample_reads_no_secret_and_refuses_no_working_template():
    a = parsed(**login(
        login_body='{"u":"${username}","p":"${password|base64}","k":"${secret:api.key|urlencode}"}',
        auth_request_headers='[{"name":"X-Client","value":"${secret:client}"}]',
        authorize_expression="Token ${token|base64} ${secret:extra}"))
    assert a.uses_password


def test_a_sign_in_render_failure_still_fails_the_run_when_saving_was_skipped():
    a = parsed(**login())._replace(body_template=core.compile_template(
        "${'abc'|iso8601}", "login_body", roots=auth.LOGIN_ROOTS))
    with pytest.raises(core.SettingError) as info:
        auth.build_login_request(a, "pw", lambda name: "s")
    assert str(info.value) == "login_body: position 9: iso8601 needs a time in epoch seconds"


def test_a_refusal_in_a_collect_template_is_raised_by_parse_settings():
    # ${token} with basic is refused before parse_auth runs
    with pytest.raises(core.SettingError) as info:
        core.parse_settings({"collect_url": URL, "authentication": "basic",
                             "collect_params": '[{"name":"a","value":"${token}"}]'})
    assert "authentication = login" in str(info.value)


def test_authorization_header_needs_a_secret_placeholder():
    ok = {"collect_url": URL, "collect_headers": '[{"name":"Authorization","value":"Bearer ${secret:k}"}]'}
    assert core.parse_settings(ok).headers == [("Authorization", "Bearer ${secret:k}")]
    for value in ("Bearer literal", "${earliest}"):
        with pytest.raises(core.SettingError) as info:
            core.parse_settings(dict(ok, collect_headers=json.dumps(
                [{"name": "Authorization", "value": value}])))
        assert "not accepted" in str(info.value) and "literal" not in str(info.value)
    for name in ("Proxy-Authorization", "Cookie"):
        with pytest.raises(core.SettingError):
            core.parse_settings(dict(ok, collect_headers=json.dumps(
                [{"name": name, "value": "${secret:k}"}])))


def test_defaults_and_the_settings_of_other_types_are_ignored():
    a = parsed(**login())
    assert a.auth_header == "Authorization"
    assert a.authorize_template.render({"token": "T"}) == "Bearer T"
    assert a.body_template.render({"username": "a b", "password": "p&q"}) == "username=a%20b&password=p%26q"
    assert a.uses_password
    junk = {"username": ":::", "login_url": "http://x", "token_attribute": "..", "auth_header": "bad name"}
    assert parsed(**junk).type == "none"
    assert parsed(authentication="BASIC", username="u", login_url="http://x").type == "basic"


def test_a_login_that_never_uses_the_password_does_not_need_it():
    assert not parsed(**login(login_body='{"key":"${secret:k}"}')).uses_password


# ---------------------------------------------------------------- helpers

def test_own_secret_names_and_entity_ids():
    assert auth.own_secret_name("restcollector://my_collector", "password") == "my_collector.password"
    assert auth.entity_name("restcollector", "a.password") == "restcollector:a.password:"
    assert auth.entity_name("restcollector", "a:b") == "restcollector:a\\:b:"
    assert auth.entity_name("r", "a\\b") == "r:a\\\\b:"


def test_basic_header_encodes_utf8():
    value = auth.basic_header("alice", "pässwörd")
    assert base64.b64decode(value.split()[1]).decode("utf-8") == "alice:pässwörd"


# -------------------------------------------------------- token extraction

def response(body=b"", headers=(), content_type="application/json"):
    return http.Response(200, content_type, body, tuple(headers))


def test_extract_token_from_a_header_case_insensitively():
    a = parsed(**login(token_from_header="x-auth-token"))
    assert auth.extract_token(a, response(headers=[("X-AUTH-Token", " abc123 ")])) == "abc123"


def test_extract_token_from_a_nested_attribute_a_number_and_plain_text():
    a = parsed(**login(token_attribute="data.token"))
    assert auth.extract_token(a, response(b'{"data":{"token":"abc"}}')) == "abc"
    assert auth.extract_token(a, response(b'{"data":{"token":12345}}')) == "12345"
    plain = parsed(**login())
    assert auth.extract_token(plain, response(b" abc \n", content_type="text/plain")) == "abc"


@pytest.mark.parametrize("kind,body,words", [
    ("attribute", b'{"data":{}}', "not found"),
    ("attribute", b'{"data":{"token":true}}', "not found"),
    ("attribute", b'{"data":{"token":{"a":1}}}', "not found"),
    ("attribute", b"<html>", "not JSON"),
    ("plain", b"   ", "empty token"),
    ("plain", b"abc\r\nX: y", "cannot carry"),
    ("plain", "toké".encode(), "cannot carry"),
    ("plain", b"x" * 8193, "longer than 8192"),
    ("plain", b"\xff\xfe\x00", "not valid text"),
])
def test_extraction_failures_have_fixed_text(kind, body, words):
    a = parsed(**login(**({"token_attribute": "data.token"} if kind == "attribute" else {})))
    with pytest.raises(auth.AuthError) as info:
        auth.extract_token(a, response(body))
    assert words in info.value.safe_text
    assert body.decode("latin-1")[:12] not in info.value.safe_text or len(body) < 4


def test_a_missing_header_is_a_named_failure():
    a = parsed(**login(token_from_header="X-T"))
    with pytest.raises(auth.AuthError) as info:
        auth.extract_token(a, response(headers=[("Other", "x")]))
    assert "token_from_header" in info.value.safe_text


# ---------------------------------------------------------- login request

def test_login_request_form_vs_json():
    a = parsed(**login())
    request = auth.build_login_request(a, "p&w", lambda name: "s")
    assert request.method == "POST" and request.url == LOGIN
    assert request.body == b"username=alice&password=p%26w"
    assert dict(request.headers)["Content-Type"] == "application/x-www-form-urlencoded"
    a = parsed(**login(login_body='{"u":"${username}","k":"${secret:api.key}"}'))
    request = auth.build_login_request(a, "", lambda name: "S3")
    assert json.loads(request.body) == {"u": "alice", "k": "S3"}
    assert dict(request.headers)["Content-Type"] == "application/json"


def test_login_request_headers_are_rendered_and_can_set_the_content_type():
    a = parsed(**login(auth_request_headers=json.dumps([
        {"name": "Content-Type", "value": "application/vnd.x+json"},
        {"name": "X-Client", "value": "${secret:client}"}])))
    request = auth.build_login_request(a, "pw", lambda name: "cid-1")
    headers = dict(request.headers)
    assert headers["Content-Type"] == "application/vnd.x+json" and headers["X-Client"] == "cid-1"


# ---------------------------------------------------------------- session

class Scripted:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, prepared, setting="collect_url", cap=None):
        self.requests.append((prepared, setting, cap))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def session(raw, secrets, *answers):
    redactor = auth.Redactor()
    a = parsed(**raw)
    send = Scripted(*answers)
    stanza = "restcollector://c1"
    return auth.AuthSession(a, stanza, secrets.get, send, redactor), send, redactor


def test_the_secret_resolver_reads_once_and_registers_the_value():
    reads = []
    redactor = auth.Redactor()
    s = auth.AuthSession(parsed(), "restcollector://c1", lambda n: reads.append(n) or "val-12345",
                         Scripted(), redactor)
    assert s.resolver("k") == "val-12345" and s.resolver("k") == "val-12345"
    assert reads == ["k"] and redactor.redact("a val-12345 b") == "a ******** b"
    with pytest.raises(auth.SecretMissing):
        auth.AuthSession(parsed(), "restcollector://c1", lambda n: None, Scripted(), redactor).resolver("zz")


def test_login_uses_the_login_cap_and_names_the_setting():
    s, send, _ = session(login(), {"c1.password": "pw-1234"}, response(b'{"t":"x"}'))
    s.auth = s.auth._replace(token_attribute="t")
    s.start()
    assert send.requests[0][1:] == ("login_url", auth.MAX_LOGIN_RESPONSE_BYTES)


def test_apply_adds_the_header_and_context_holds_the_token():
    s, _, redactor = session(login(token_attribute="t", authorize_expression="Token ${token}"),
                             {"c1.password": "pw-1234"}, response(b'{"t":"abcd1234"}'))
    s.start()
    prepared = core.PreparedRequest("GET", URL, [("Accept", "x")], None)
    assert s.apply(prepared).headers == [("Accept", "x"), ("Authorization", "Token abcd1234")]
    assert s.context()["token"] == "abcd1234"
    assert redactor.redact("Token abcd1234 pw-1234") == "******** ********"


def test_a_token_that_holds_a_placeholder_stays_literal():
    s, _, _ = session(login(token_attribute="t"), {"c1.password": "pw-1234"},
                      response(b'{"t":"${secret:other}"}'))
    s.start()
    assert s.apply(core.PreparedRequest("GET", URL, [], None)).headers == [
        ("Authorization", "Bearer ${secret:other}")]


def test_basic_masks_the_bare_base64_credential_too():
    s, _, redactor = session({"authentication": "basic", "username": "alice"},
                             {"c1.password": "pw-1234"})
    s.start()
    bare = base64.b64encode(b"alice:pw-1234").decode()
    assert redactor.redact("echo=%s;" % bare) == "echo=********;"
    assert redactor.redact("Basic " + bare) == "********"


def test_a_refused_sign_in_without_the_password_names_the_settings_instead():
    s, _, _ = session(login(login_body="key=${secret:k1}"), {"k1": "key-1234"},
                      core.HTTPStatusError(403))
    with pytest.raises(auth.AuthError) as info:
        s.start()
    text = info.value.safe_text
    assert "HTTP 403" in text and "login_body" in text and "password" not in text


def test_send_with_auth_retries_one_401_then_gives_up():
    s, send, _ = session(login(token_attribute="t"), {"c1.password": "pw-1234"},
                         response(b'{"t":"one-1234"}'), response(b'{"t":"two-1234"}'))
    s.start()
    seen = []
    calls = [core.HTTPStatusError(401), "ok"]

    def sender(prepared):
        seen.append(dict(prepared.headers)["Authorization"])
        answer = calls.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    build = lambda ctx: core.PreparedRequest("GET", URL, [], None)  # noqa: E731
    assert auth.send_with_auth(s, build, sender) == "ok"
    assert seen == ["Bearer one-1234", "Bearer two-1234"]

    always = lambda prepared: (_ for _ in ()).throw(core.HTTPStatusError(401))  # noqa: E731
    s2, _, _ = session(login(token_attribute="t"), {"c1.password": "pw-1234"},
                       response(b'{"t":"one-1234"}'), response(b'{"t":"two-1234"}'))
    s2.start()
    with pytest.raises(auth.AuthRejected):
        auth.send_with_auth(s2, build, always)


def test_other_statuses_and_none_are_not_retried():
    s, _, _ = session({}, {})
    for status in (403, 500):
        with pytest.raises(core.HTTPStatusError):
            auth.send_with_auth(s, lambda c: core.PreparedRequest("GET", URL, [], None),
                                lambda p: (_ for _ in ()).throw(core.HTTPStatusError(status)))
    with pytest.raises(core.HTTPStatusError):
        auth.send_with_auth(s, lambda c: core.PreparedRequest("GET", URL, [], None),
                            lambda p: (_ for _ in ()).throw(core.HTTPStatusError(401)))


def test_describe_error_uses_the_fixed_text_of_an_auth_error():
    assert core.describe_error(auth.SecretStoreError(403)) == (
        "the secrets could not be read from storage/passwords (HTTP 403)")
    assert "HTTP 401 again" in core.describe_error(auth.AuthRejected())


# --------------------------------------------------------------- redactor

def test_the_redactor_masks_every_form_of_a_value():
    r = auth.Redactor()
    secret = 'p&ss "w0rd"/é'
    r.add(secret)
    import urllib.parse
    forms = [secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret),
             json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]]
    for form in forms:
        assert r.redact("x " + form + " y") == "x ******** y", form
    credential = base64.b64encode(("u:" + secret).encode()).decode()
    r.add("Basic " + credential)
    assert r.redact("authorization: Basic " + credential) == "authorization: ********"


def test_the_redactor_ignores_short_values_and_prefers_the_longest():
    r = auth.Redactor()
    r.add("abc")
    r.add(None)
    assert not r.active and r.redact("abc") == "abc"
    r.add("abcd")
    r.add("abcdwxyz")
    assert r.redact("abcdwxyz abcd") == "******** ********"
    r.clear()
    assert r.redact("abcd") == "abcd"


def test_the_redactor_is_fast_on_a_large_event():
    r = auth.Redactor()
    for number in range(20):
        r.add("secret-value-number-%02d" % number)
    text = ("x" * 60 + "secret-value-number-07") * 1000
    began = time.perf_counter()
    out = r.redact(text)
    assert time.perf_counter() - began < 1 and "secret-value" not in out and len(text) > 64 * 1024


def test_the_filter_masks_the_message_and_its_arguments():
    r = auth.Redactor()
    r.add("hunter2-secret")
    record = logging.LogRecord("x", logging.INFO, "f", 1, "got %s", ("hunter2-secret",), None)
    assert auth.RedactingFilter(r).filter(record) and record.getMessage() == "got ********"
    record = logging.LogRecord("x", logging.INFO, "f", 1, "no secret %s", ("here",), None)
    auth.RedactingFilter(r).filter(record)
    assert record.getMessage() == "no secret here"
