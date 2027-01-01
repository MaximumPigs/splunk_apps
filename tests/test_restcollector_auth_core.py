"""Unit tests of restcollector's authentication logic (pure: no Splunk, no network)."""
import base64
import json
import logging
import random
import re
import time
import urllib.parse

import pytest

import restcollector_auth_core as auth
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_http as http

URL = "https://api.example.test/records"
LOGIN = "https://auth.example.test/login"


def parsed(**raw):
    """An account's settings, validated with the definition the endpoint and the input share."""
    return auth.parse_account(raw)


def refused(**raw):
    with pytest.raises(core.SettingError) as info:
        parsed(**raw)
    return info.value


LOGIN_RAW = {"authentication": "login", "username": "alice", "login_url": LOGIN}


def login(**more):
    return dict(LOGIN_RAW, **more)


# ------------------------------------------------------- save-time refusals

@pytest.mark.parametrize("raw,setting,words", [
    ({"authentication": "sideways"}, "authentication", "must be one of none, basic, token, login"),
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
    (login(login_body="a=${token}"), "login_body", "the sign-in request cannot use"),
    (login(auth_request_headers="not json"), "auth_request_headers", "JSON array"),
    (login(auth_request_headers='[{"name":"Host","value":"x"}]'), "auth_request_headers", "not accepted"),
    (login(auth_request_headers='[{"name":"X","value":"${token}"}]'), "auth_request_headers", "the sign-in request cannot use"),
    ({"authentication": "BASIC", "username": "a" * 257}, "username", "at most 256"),
    ({"authentication": "basic", "username": "a\nb"}, "username", "control characters"),
    ({"authentication": "basic", "username": 5}, "username", "must be text"),
    ({"authentication": "basic", "username": "caf\ud800"}, "username", "cannot be"),
])
def test_save_time_refusals_name_the_setting_and_never_a_value(raw, setting, words):
    with pytest.raises(core.SettingError) as info:
        auth.parse_account(raw)
    assert info.value.setting == setting and words in str(info.value), str(info.value)
    assert "api.example.test" not in str(info.value) and "alice" not in str(info.value)


# What an account and a collector must agree on is checked where the two meet.
def collector(account_raw, **more):
    raw = dict({"collect_url": URL}, **more)
    account = auth.parse_account(account_raw)
    settings = core.parse_settings(raw, authentication=account.type, has_account=True)
    return account, settings


@pytest.mark.parametrize("account_raw,more,setting,words", [
    (login(), {"collect_headers": '[{"name":"authorization","value":"${secret:k}"}]'},
     "collect_headers", "set by authentication"),
    # basic sends its own Authorization; a second one would be replaced without a word.
    ({"authentication": "basic", "username": "a"},
     {"collect_headers": '[{"name":"Authorization","value":"Bearer ${secret:k}"}]'},
     "collect_headers", "the Authorization header is set by authentication"),
    (login(auth_header="X-Token"), {"collect_headers": '[{"name":"x-token","value":"v"}]'},
     "collect_headers", "the X-Token header is set by authentication"),
])
def test_the_header_an_account_sets_cannot_also_be_a_collector_header(account_raw, more, setting, words):
    account, settings = collector(account_raw, **more)
    with pytest.raises(core.SettingError) as info:
        auth.check_against_collector(account, settings)
    assert info.value.setting == setting and words in str(info.value), str(info.value)


def test_a_collector_with_no_clash_or_an_account_of_type_none_passes():
    account, settings = collector(login(), collect_headers='[{"name":"X-Other","value":"v"}]')
    auth.check_against_collector(account, settings)
    account, settings = collector({"authentication": "none"},
                                  collect_headers='[{"name":"Authorization","value":"${secret:k}"}]')
    auth.check_against_collector(account, settings)
    auth.check_against_collector(auth.NO_AUTH, core.parse_settings({"collect_url": URL}))


@pytest.mark.parametrize("kind,raw,words", [
    ("basic", {"collect_url": URL + "?x=${token}"}, "authentication = login"),
    ("none", {"collect_headers": '[{"name":"X","value":"${password}"}]'}, "only available in login_body"),
    ("login", {"collect_headers": '[{"name":"X","value":"${username}"}]'}, "only available in login_body"),
])
def test_a_collector_template_can_only_use_what_its_account_supplies(kind, raw, words):
    with pytest.raises(core.SettingError) as info:
        core.parse_settings(dict({"collect_url": URL}, **raw), authentication=kind, has_account=True)
    assert words in str(info.value)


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


def test_authorization_header_needs_a_secret_placeholder():
    ok = {"collect_url": URL, "collect_headers": '[{"name":"Authorization","value":"Bearer ${secret:k}"}]'}
    assert core.parse_settings(ok, has_account=True).headers == [("Authorization", "Bearer ${secret:k}")]
    for value in ("Bearer literal", "${earliest}"):
        with pytest.raises(core.SettingError) as info:
            core.parse_settings(dict(ok, collect_headers=json.dumps(
                [{"name": "Authorization", "value": value}])), has_account=True)
        assert "not accepted" in str(info.value) and "literal" not in str(info.value)
    for name in ("Proxy-Authorization", "Cookie"):
        with pytest.raises(core.SettingError):
            core.parse_settings(dict(ok, collect_headers=json.dumps(
                [{"name": name, "value": "${secret:k}"}])), has_account=True)


def test_a_secret_needs_an_account_and_a_collector_without_one_is_told_so():
    ok = {"collect_url": URL, "collect_headers": '[{"name":"Authorization","value":"Bearer ${secret:k}"}]'}
    with pytest.raises(core.SettingError) as info:
        core.parse_settings(ok)
    assert info.value.setting == "collect_headers" and "needs an account" in str(info.value)
    with pytest.raises(core.SettingError) as info:
        core.parse_settings({"collect_url": URL + "?k=${secret:k}"})
    assert "uses ${secret:<name>}, which needs an account (see the README's Accounts)" in str(info.value)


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

def test_an_accounts_secrets_have_a_realm_of_their_own_and_entity_ids():
    assert auth.account_realm("orders_api") == "restcollector_account_orders_api"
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


# undefined raises UnicodeError itself, not the decode subclass; punycode does on Python 3.9.
@pytest.mark.parametrize("charset", ["undefined", "punycode", "no-such-charset"])
def test_a_sign_in_answer_its_character_set_cannot_decode_is_a_named_failure(charset):
    with pytest.raises(auth.AuthError) as info:
        auth.extract_token(parsed(**login()), response(
            b"[1]", content_type="text/plain; charset=" + charset))
    assert info.value.safe_text == "the sign-in response is not valid text"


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
    return auth.AuthSession(a, "c1", secrets.get, send, redactor), send, redactor


def test_the_secret_resolver_reads_once_and_registers_the_value():
    reads = []
    redactor = auth.Redactor()
    s = auth.AuthSession(parsed(), "c1", lambda n: reads.append(n) or "val-12345",
                         Scripted(), redactor)
    assert s.resolver("k") == "val-12345" and s.resolver("k") == "val-12345"
    assert reads == ["k"] and redactor.redact("a val-12345 b") == "a ******** b"
    with pytest.raises(auth.SecretMissing) as info:
        auth.AuthSession(parsed(), "c1", lambda n: None, Scripted(), redactor).resolver("zz")
    assert info.value.safe_text == ("the account c1 has no secret zz; set it on the account "
                                    "(see the README's Accounts)")


def test_login_uses_the_login_cap_and_names_the_setting():
    s, send, _ = session(login(), {"password": "pw-1234"}, response(b'{"t":"x"}'))
    s.auth = s.auth._replace(token_attribute="t")
    s.start()
    assert send.requests[0][1:] == ("login_url", auth.MAX_LOGIN_RESPONSE_BYTES)


def test_apply_adds_the_header_and_context_holds_the_token():
    s, _, redactor = session(login(token_attribute="t", authorize_expression="Token ${token}"),
                             {"password": "pw-1234"}, response(b'{"t":"abcd1234"}'))
    s.start()
    prepared = core.PreparedRequest("GET", URL, [("Accept", "x")], None)
    assert s.apply(prepared).headers == [("Accept", "x"), ("Authorization", "Token abcd1234")]
    assert s.context()["token"] == "abcd1234"
    assert redactor.redact("Token abcd1234 pw-1234") == "******** ********"


def test_a_token_that_holds_a_placeholder_stays_literal():
    s, _, _ = session(login(token_attribute="t"), {"password": "pw-1234"},
                      response(b'{"t":"${secret:other}"}'))
    s.start()
    assert s.apply(core.PreparedRequest("GET", URL, [], None)).headers == [
        ("Authorization", "Bearer ${secret:other}")]


def test_basic_masks_the_bare_base64_credential_too():
    s, _, redactor = session({"authentication": "basic", "username": "alice"},
                             {"password": "pw-1234"})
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
    s, send, _ = session(login(token_attribute="t"), {"password": "pw-1234"},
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
    s2, _, _ = session(login(token_attribute="t"), {"password": "pw-1234"},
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


def _b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def b64_spellings(value):
    """The base64 of ``value`` (text or bytes) as encoders write it: either alphabet, with padding
    and without."""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    padded = [base64.b64encode(raw).decode("ascii"), base64.urlsafe_b64encode(raw).decode("ascii")]
    return [one for text in padded for one in (text, text.rstrip("="))]


@pytest.mark.parametrize("secret", ["ak-9f8e7d6c5b4a", 'p&ss "w0rd"/\u00e9 +x', "a/b+c=d e", "Zq?>~81xYv9-ab"])
def test_the_redactor_masks_the_base64_of_every_form_of_a_value(secret):
    import urllib.parse
    r = auth.Redactor()
    r.add(secret)
    spellings = [secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret),
                 json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]]
    for spelling in spellings:
        for encoded in b64_spellings(spelling):
            # One mask, with no = left behind it; and the text put in a URL, where = + / are
            # percent-encoded, in upper or lower case.
            quoted = urllib.parse.quote(encoded, safe="")
            lower = re.sub("%[0-9A-F]{2}", lambda found: found.group().lower(), quoted)
            for one in (encoded, quoted, lower):
                assert r.redact("x " + one + " y") == "x ******** y", (spelling, one)


def test_the_redactor_masks_hex_base64_twice_and_lower_case_escapes_of_a_value():
    r = auth.Redactor()
    r.add("p&ss/w0rd")
    raw = b"p&ss/w0rd"
    for spelling in (raw.hex(), raw.hex().upper(), _b64(_b64("p&ss/w0rd")), "p%26ss%2fw0rd"):
        assert r.redact("x " + spelling + " y") == "x ******** y", spelling


def test_the_issues_secret_is_masked_in_the_four_spellings_of_its_base64():
    secret = "Zq?>~81xYv9-ab"
    spelled = b64_spellings(secret)
    assert len(set(spelled)) == 4  # else one spelling would prove another
    r = auth.Redactor(1)
    r.add(secret)
    for one in spelled:
        assert r.redact("x " + one + " y") == "x ******** y", one


def test_the_redactor_masks_base64_twice_with_either_alphabet_at_each_step():
    secret = "Zq?>~81xYv9-ab"
    twice = [again for once in b64_spellings(secret) for again in b64_spellings(once)]
    assert len(set(twice)) > 4
    r = auth.Redactor()
    r.add(secret)
    for one in twice:
        assert r.redact("x " + one + " y") == "x ******** y", one


# Bytes that are no text, whose base64 holds a +, a / and padding.
NOT_TEXT = bytes([0xfb, 0xff, 0xfe, 0xfa, 0x3f, 0x81, 0x9c])


def test_a_value_that_is_base64_is_masked_in_its_other_spellings_and_encoded_again():
    # The bytes of an HMAC key, a Basic credential or a template's chain reach the redactor encoded.
    spelled = b64_spellings(NOT_TEXT)
    assert len(set(spelled)) == 4
    r = auth.Redactor()
    r.add(spelled[0])
    for one in spelled + [again for once in spelled for again in b64_spellings(once)]:
        assert r.redact("x " + one + " y") == "x ******** y", one


def test_the_pattern_finds_what_a_longest_first_alternation_finds():
    # Forms that begin with one another share an alternative; what is found must not change.
    chosen = random.Random(440)
    letters = "ab=.*|(?"
    for _trial in range(3000):
        forms = set()
        for _form in range(chosen.randint(1, 8)):
            start = chosen.choice(sorted(forms)) if forms and chosen.random() < 0.6 else ""
            forms.add(start + "".join(chosen.choice(letters) for _ in range(chosen.randint(1, 3))))
        text = "".join(chosen.choice(letters) for _ in range(30)) + "".join(sorted(forms))
        plain = re.compile("(?=(" + "|".join(re.escape(f) for f in sorted(forms, key=len, reverse=True)) + "))")
        found = [(m.start(), m.end(1)) for m in auth.Redactor._compiled(forms).finditer(text)]
        assert found == [(m.start(), m.end(1)) for m in plain.finditer(text)], (forms, text)


def test_a_form_that_begins_with_another_adds_no_alternative():
    # base64 is looked for without its padding and with it; each alternative costs time on every record.
    assert auth.Redactor._compiled({"Zq81xT", "Zq81xT=", "Zq81xT%3D", "other"}).pattern.count("Zq81xT") == 1
    assert auth.Redactor._compiled(set()) is None


@pytest.mark.parametrize("spelled", [
    "p&amp;s&lt;w>r\"d'\u00e9", "p&amp;s&lt;w&gt;r\"d'\u00e9", "p&amp;s&lt;w&gt;r&quot;d'\u00e9",
    "p&amp;s&lt;w&gt;r&quot;d&#x27;\u00e9", "p&amp;s&lt;w&gt;r&#34;d&#39;&#233;", "p&amp;s&lt;w>r&quot;d&apos;&#233;"])
def test_the_redactor_masks_the_xml_forms_of_a_value_also_inside_json(spelled):
    r = auth.Redactor()
    r.add("p&s<w>r\"d'\u00e9")
    assert r.redact("<a>%s</a>" % spelled) == "<a>********</a>"
    for ensure_ascii in (True, False):
        assert r.redact(json.dumps({"x": spelled}, ensure_ascii=ensure_ascii)) == '{"x": "********"}'
    assert r.redact("p&amp;s and &lt;w&gt;") == "p&amp;s and &lt;w&gt;"


@pytest.mark.parametrize("secret, spelled", [
    ("it's-Secret9", ["it&#039;s-Secret9", "it&#X27;s-Secret9", "it&#x27;s-Secret9", "it&#0000000039;s-Secret9",
                      "it&apos;s-Secret9"]),
    ('it"s-Secret9', ["it&#x22;s-Secret9", "it&#034;s-Secret9", "it&quot;s-Secret9"]),
    ("p&s-Secret9", ["p&#38;s-Secret9", "p&#038;s-Secret9", "p&#x26;s-Secret9", "p&amp;s-Secret9", "p&AMP;s-Secret9"]),
    ("p<s>-Secret9", ["p&#60;s&#62;-Secret9", "p&#x3C;s&#x3E;-Secret9", "p&#x3c;s>-Secret9", "p&lt;s&#062;-Secret9"]),
    ("p\u00e9-Secret9", ["p&#xE9;-Secret9", "p&#xe9;-Secret9", "p&#x00E9;-Secret9", "p&eacute;-Secret9",
                         "p&#233;-Secret9"]),
    # A writer may escape what XML does not ask for: base64 text and a URL's own marks among them.
    ("a+b/c=-Secret9", ["a&#43;b&#x2F;c&#x3D;-Secret9", "a&#x2B;b&sol;c&equals;-Secret9"]),
    ("\U0001f600-Secret9", ["&#128512;-Secret9", "&#x1F600;-Secret9"]),
    ("p&lt;s-Secret9", ["p&amp;lt;s-Secret9", "p&#38;lt;s-Secret9"])])
def test_the_redactor_masks_every_way_to_write_a_character_of_a_value_in_xml(secret, spelled):
    r = auth.Redactor(1)
    r.add(secret)
    for one in spelled:
        assert r.redact("<note>%s</note>" % one) == "<note>********</note>", one
        # XML in a field of an event, and XML in a field of XML.
        assert r.redact(json.dumps({"x": one})) == '{"x": "********"}', one
        assert r.redact("<a>%s</a>" % one.replace("&", "&amp;")) == "<a>********</a>", one


@pytest.mark.parametrize("spelled", [
    r"Zq81\u0026/\u003c\"q\\z\u00e9!\ud83d\ude00", r"Zq81&\/<\"q\\z\u00E9!\uD83D\uDE00", r"Zq81\u0026\/<\u0022q\u005cz" "\u00e9!\U0001f600"])
def test_the_redactor_masks_a_value_whichever_characters_json_escapes(spelled):
    r = auth.Redactor()
    r.add('Zq81&/<"q\\z\u00e9!\U0001f600')
    assert r.redact('text {"n":"%s"}' % spelled) == 'text {"n":"********"}'
    # The same document as a string of an event.
    for ensure_ascii in (True, False):
        nested = json.dumps({"data": '{"n":"%s"}' % spelled}, ensure_ascii=ensure_ascii)
        assert r.redact(nested) == json.dumps({"data": '{"n":"********"}'})
    # A backslash that is no part of the JSON does not hide the escape after it.
    assert r.redact("DOMAIN\\" + "\\u0026" + "Zq81") == "DOMAIN\\\\u0026Zq81"


def test_a_backslash_before_an_escaped_value_does_not_show_it():
    r = auth.Redactor()
    r.add('\u00e9+/="Zq81')
    assert r.redact(r"C:\\u00e9+/=&#34;Zq81 end") == "C:\\******** end"


@pytest.mark.parametrize("spelled", ["a!b*c'(d)%2F1+%C3%A9%F0%9F%98%80", "a!b*c%27(d)/1%20%c3%a9%f0%9f%98%80", "a%21b*c'(d)%2f1%20\u00e9\U0001f600"])
def test_the_redactor_masks_a_value_whichever_characters_a_url_escapes(spelled):
    r = auth.Redactor()
    r.add("a!b*c'(d)/1 \u00e9\U0001f600")
    assert r.redact("/x?key=" + spelled + "&page=2") == "/x?key=********&page=2"


def test_a_percent_sign_before_an_escaped_value_does_not_show_it():
    r = auth.Redactor()
    r.add("0c{X/1=Zq81")
    for spelled in ("0c%7BX%2F1%3DZq81", "0c%7bX%2f1%3dZq81"):
        assert r.redact("100%" + spelled + " end") == "100%******** end", spelled


def test_only_the_value_goes_from_a_text_full_of_escapes():
    r = auth.Redactor()
    r.add("p&s-Secret9")
    before = "&eacute;&#0038;%C3%A9\\u00e9\\n&lt;b&gt;%2F "
    after = " &amp;&#x26;%25\\\"\\\\ &p"
    for spelled in ("p&s-Secret9", "p&amp;s-Secret9", "p%26s-Secret9", "p\\u0026s-Secret9", "p&amp;amp;s-Secret9"):
        assert r.redact(before + spelled + after + spelled) == before + "********" + after + "********", spelled
    # Two that touch stay two masks; one in part of an escape takes the whole of it.
    assert r.redact("p&amp;s-Secret9p&#38;s-Secret9") == "****************"


@pytest.mark.parametrize("text", [
    "&#;", "&#x;", "&#0;", "&;", "&nosuch;", "&#x110000;", "&#9999999;", "&#99999999999;", "&#xD800;", "&amp", "%", "%ff%fe",
    "%C3", "%E0%80%80", "%zz", "\\", "\\\\\\", "\\x41", "\\u12", "\\ud800", "\\ude00\\ud83d", ""])
def test_a_text_with_a_malformed_escape_is_left_as_it_is_and_a_value_after_it_masked(text):
    r = auth.Redactor()
    r.add("p&s-Secret9")
    assert r.redact(text) == text
    assert r.redact(text + " p&amp;s-Secret9") == text + " ********"


@pytest.mark.parametrize("hostile", [
    "&amp;" * 60000, "&" + "amp;" * 75000, "&#" + "0" * 300000, "&#000" * 60000, "\\" * 300001, "%25" * 100000,
    "\\u0026" * 50000, "&" * 300000], ids=lambda text: text[:12])
def test_reading_the_escapes_of_a_hostile_answer_takes_linear_time(hostile):
    r = auth.Redactor()
    r.add("p&s-Secret9")
    start = time.process_time()
    assert r.redact(hostile + " p&#038;s-Secret9").endswith(" ********")
    assert time.process_time() - start < 10


def test_a_value_first_added_as_it_stands_is_looked_for_in_every_spelling_once_added_again():
    r = auth.Redactor()
    r.add("p&s-Secret9", respelled=False)
    assert r.redact("p&amp;s-Secret9") == "p&amp;s-Secret9"
    r.add("p&s-Secret9")
    r.add("line/of/a/key", respelled=False)
    assert r.redact("p&amp;s-Secret9 line/of/a/key") == "******** ********"
    # A value with no bytes has no hex, so the second add brings no form the first had not.
    r.add("t&\ud800-Secret901", respelled=False)
    r.add("t&\ud800-Secret901")
    assert r.redact("t&amp;\ud800-Secret901") == "********"
    # The key's line is still looked for only as it stands.
    assert r.redact("line&#47;of/a/key") == "line&#47;of/a/key"


def test_a_value_added_after_a_redaction_is_masked_too():
    # The pattern is built on first use: one added later must build it again.
    r = auth.Redactor()
    r.add("first-secret")
    assert r.redact("first-secret later-secret") == "******** later-secret"
    r.add("later-secret")
    assert r.redact("first-secret later-secret") == "******** ********"
    r.clear()
    assert not r.active and r.redact("first-secret") == "first-secret"


def test_the_pattern_is_built_once_for_the_values_that_were_added(monkeypatch):
    # A service account's key is registered line by line: compiled at each add, that took seconds.
    built = []
    compile_pattern = auth.re.compile
    r = auth.Redactor()
    with monkeypatch.context() as patch:
        patch.setattr(auth.re, "compile", lambda *args: built.append(args) or compile_pattern(*args))
        for number in range(40):
            r.add("line-of-a-key-%02d" % number)
        assert built == []
        assert r.redact("line-of-a-key-07") == r.redact("line-of-a-key-39") == "********"
        assert len(built) == 1
        # A run registers its secrets again for each request: what is known builds nothing.
        r.add("line-of-a-key-07")
        assert r.redact("line-of-a-key-07") == "********" and len(built) == 1
        # A value looked for only as it stands has a pattern of its own, built once too.
        for _again in range(2):
            r.add("only-as-it-stands", respelled=False)
            assert r.redact("only-as-it-stands") == "********"
            assert len(built) == 3


def test_a_value_not_respelled_keeps_the_forms_a_message_could_hold():
    r = auth.Redactor()
    r.add("p&ss/w0rd", respelled=False)
    assert r.redact("x p&ss/w0rd " + _b64("p&ss/w0rd") + " p%26ss%2Fw0rd") == "x ******** ******** ********"
    for spelling in (b"p&ss/w0rd".hex(), _b64(_b64("p&ss/w0rd")), "p%26ss%2fw0rd", "p&amp;ss/w0rd"):
        assert r.redact(spelling) == spelling, spelling
    # Its base64 is a message's too, however the encoder writes it; not that base64 encoded again.
    r.add("Zq?>~81xYv9-ab", respelled=False)
    for spelling in b64_spellings("Zq?>~81xYv9-ab"):
        assert r.redact(spelling) == "********", spelling
        assert r.redact(_b64(spelling)) == _b64(spelling), spelling


def test_the_redactor_does_not_raise_on_a_lone_surrogate_and_keeps_the_other_forms():
    r = auth.Redactor()
    r.add("ab\ud800cd")
    assert r.active
    assert r.redact("x ab\\ud800cd y") == "x ******** y"
    assert r.redact("x ab\ud800cd y") == "x ******** y"


def test_a_short_value_registers_no_base64_form_in_a_log_and_all_of_it_in_a_test_run():
    r = auth.Redactor()
    r.add("abc")
    assert not r.active and r.redact(_b64("abc")) == _b64("abc")
    shown = auth.Redactor(min_length=1)
    shown.add("q")
    assert shown.redact("x cQ== y") == "x ******** y"
    assert shown.redact("x cQ y") == "x ******** y"
    # A log's redactor takes no spelling of a three character value either.
    r.add("q~?")
    for spelling in b64_spellings("q~?"):
        assert r.redact(spelling) == spelling, spelling


def test_two_values_that_overlap_in_the_text_are_masked_whole():
    r = auth.Redactor()
    r.add("abcd1234")
    r.add("1234wxyz")
    assert r.redact("abcd1234wxyz") == "********"
    assert r.redact("a abcd1234wxyz b") == "a ******** b"
    # Two that only touch are two masks, as before.
    r.clear()
    r.add("abcd")
    r.add("wxyz")
    assert r.redact("abcdwxyz") == "****************"


def test_the_log_filter_masks_the_base64_of_a_secret_and_of_that_base64():
    r = auth.Redactor()
    r.add("hunter2-secret")
    once = _b64("hunter2-secret")
    r.add(_b64(once))
    record = logging.LogRecord("x", logging.INFO, "f", 1, "sent %s and %s", (once, _b64(once)), None)
    auth.RedactingFilter(r).filter(record)
    assert record.getMessage() == "sent ******** and ********"


def test_the_resolver_returns_the_secret_and_registers_what_a_template_encoded():
    redactor = auth.Redactor()
    session = auth.AuthSession(parsed(authentication="basic", username="u"), "c1",
                               lambda name: "apikey-value-1" if name == "apikey" else "pw-value-12",
                               Scripted(), redactor)
    assert session.resolver("apikey") == "apikey-value-1"
    session.resolver.encoded("some-encoded-text")
    assert redactor.redact("a some-encoded-text b") == "a ******** b"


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
    # CPU time, not the clock: a busy host makes a test wait for a core.
    began = time.process_time()
    out = r.redact(text)
    assert time.process_time() - began < 1 and "secret-value" not in out and len(text) > 64 * 1024


def test_the_filter_masks_the_message_and_its_arguments():
    r = auth.Redactor()
    r.add("hunter2-secret")
    record = logging.LogRecord("x", logging.INFO, "f", 1, "got %s", ("hunter2-secret",), None)
    assert auth.RedactingFilter(r).filter(record) and record.getMessage() == "got ********"
    record = logging.LogRecord("x", logging.INFO, "f", 1, "no secret %s", ("here",), None)
    auth.RedactingFilter(r).filter(record)
    assert record.getMessage() == "no secret here"


# --------------------------------------------------------------- accounts

def test_an_account_of_each_type_is_parsed_with_the_settings_it_reads():
    assert auth.parse_account({}) is auth.NO_AUTH and auth.parse_account({"authentication": " NONE "}) is auth.NO_AUTH
    basic = auth.parse_account({"authentication": "basic", "username": "u"})
    assert (basic.type, basic.username, basic.uses_password) == ("basic", "u", True)
    assert parsed(**login()).type == "login"
    # the settings of a type that was not chosen are ignored, whatever they hold
    assert auth.parse_account({"authentication": "none", "username": "a:b", "login_url": "http://x"}) is auth.NO_AUTH


def test_the_settings_each_type_reads_cover_every_account_setting():
    assert set(auth.ACCOUNT_SETTINGS) == set(core.AUTH_TYPES)
    assert set(auth.ACCOUNT_SETTING_NAMES) == (set(auth.ACCOUNT_SETTINGS["login"])
                                               | set(auth.ACCOUNT_SETTINGS["oauth"])
                                               | set(auth.ACCOUNT_SETTINGS["google_service_account"])
                                               | set(auth.ACCOUNT_SETTINGS["hmac"])
                                               | set(auth.ACCOUNT_SETTINGS["token"]))
    assert auth.TYPE_SECRET_NAMES == ("api_token", "client_secret", "hmac_key", "password",
                                      "refresh_token", "service_account_key")
    assert auth.ACCOUNT_SETTINGS["basic"] == ("username",) and auth.ACCOUNT_SETTINGS["none"] == ()


def test_required_secrets_are_the_password_of_basic_and_of_a_login_that_uses_it():
    assert auth.required_secrets(auth.NO_AUTH) == ()
    assert auth.required_secrets(parsed(authentication="basic", username="u")) == ("password",)
    assert auth.required_secrets(parsed(**login())) == ("password",)
    assert auth.required_secrets(parsed(**login(login_body='{"k":"${secret:apikey}"}'))) == ()


@pytest.mark.parametrize("name", ["a", "A1", "orders_api", "a-b", "0" * 64])
def test_check_account_name_accepts(name):
    assert auth.check_account_name(name) == name


@pytest.mark.parametrize("name", ["", "0" * 65, "_a", "-a", "a b", "a/b", "..", "a:b", "a\\b", "default", "Default",
                                  "a\ud800", "a\x00", "é", None, 5])
def test_check_account_name_refuses_naming_the_setting_not_the_value(name):
    with pytest.raises(core.SettingError) as info:
        auth.check_account_name(name, "name")
    assert str(info.value).startswith("name: ") and "\ud800" not in str(info.value)


def test_the_account_errors_have_fixed_text_naming_the_account():
    assert auth.AccountMissing("orders").safe_text == (
        "the account orders does not exist; create it or change the collector's account")
    assert auth.AccountStoreError(503, "orders").safe_text == "the account orders could not be read (HTTP 503)"
    assert auth.AccountStoreError(0).safe_text == "the account could not be read"
    assert auth.SecretStoreError(403, "orders").safe_text == (
        "the secrets of the account orders could not be read from storage/passwords (HTTP 403)")
    assert auth.SecretMissing("orders", "password").safe_text == (
        "the account orders has no password stored; set it on the account (see the README's Accounts)")
    assert core.describe_error(auth.AccountMissing("orders")).startswith("the account orders does not exist")


def test_the_session_reads_the_password_of_its_account_and_a_missing_one_names_the_account():
    s, _, redactor = session({"authentication": "basic", "username": "alice"}, {"password": "pw-1234"})
    s.start()
    assert s.apply(core.PreparedRequest("GET", URL, [], None)).headers == [
        ("Authorization", "Basic " + base64.b64encode(b"alice:pw-1234").decode())]
    assert redactor.redact("pw-1234") == "********"
    s, _, _ = session({"authentication": "basic", "username": "alice"}, {})
    with pytest.raises(auth.AuthError) as info:
        s.start()
    assert info.value.safe_text == ("the account c1 has no password stored; set it on the account "
                                    "(see the README's Accounts)")


def test_a_refused_sign_in_names_the_account_to_check():
    s, _, _ = session(login(), {"password": "pw-1234"}, core.HTTPStatusError(401))
    with pytest.raises(auth.AuthError) as info:
        s.start()
    assert info.value.safe_text == ("the sign-in request was refused (HTTP 401); check the user name "
                                    "and the password of the account c1")


def test_a_store_failure_while_reading_a_secret_names_the_account():
    def read(name):
        raise auth.SecretStoreError(500)
    s = auth.AuthSession(parsed(authentication="basic", username="u"), "c1", read, Scripted(), auth.Redactor())
    with pytest.raises(auth.SecretStoreError) as info:
        s.start()
    assert info.value.status == 500 and "of the account c1" in info.value.safe_text


def test_reauthentication_reads_the_password_again():
    passwords = iter(["one-1234", "two-1234"])
    s = auth.AuthSession(parsed(authentication="basic", username="u"), "c1",
                         lambda name: next(passwords), Scripted(), auth.Redactor())
    s.start()
    first = s.apply(core.PreparedRequest("GET", URL, [], None)).headers
    s.reauthenticate()
    second = s.apply(core.PreparedRequest("GET", URL, [], None)).headers
    assert first != second and base64.b64decode(second[0][1].split()[1]) == b"u:two-1234"


# ------------------------------------------------------- the type's own secrets in a collector

TYPE_ACCOUNTS = {
    "oauth": {"authentication": "oauth", "login_url": "https://idp.example.test/token"},
    "hmac": {"authentication": "hmac"},
    "token": {"authentication": "token"},
}
REFUSALS = {
    ("oauth", "client_secret"): "the secret client_secret of an OAuth account is sent with the "
                                "token request only; it cannot be used in a template",
    ("oauth", "refresh_token"): "the secret refresh_token of an OAuth account is sent with the "
                                "token request only; it cannot be used in a template",
    ("hmac", "hmac_key"): "the secret hmac_key of an HMAC account signs requests only; it cannot "
                          "be used in a template",
    ("token", "api_token"): "the secret api_token of a token account cannot be used as "
                            "${secret:api_token}; use ${token}",
}


def pair(name, value):
    return json.dumps([{"name": name, "value": value}])


def use_of(name):
    """``(setting, collector settings)`` for every place a collect template can read ``name``."""
    use = "${secret:%s}" % name
    return [
        ("collect_url", {"collect_url": URL + "?k=" + use}),
        ("collect_params", {"collect_params": pair("k", use)}),
        ("collect_params", {"collect_params": pair(use, "v")}),
        ("collect_headers", {"collect_headers": pair("X-K", use)}),
        ("collect_body", {"collect_method": "post_with_body", "collect_body": "k=" + use}),
        ("collect_body", {"collect_method": "other", "collect_verb": "PUT", "collect_body": use}),
        # A branch no sample value takes, and a filtered value: found in the parsed template.
        ("collect_params", {"collect_params": pair("k", "${if earliest == 0 then secret:%s}" % name)}),
        ("collect_params", {"collect_params": pair("k", "${secret:%s|base64}" % name)}),
        ("collect_params", {"collect_params": pair("k", "${latest}-" + use)}),
    ]


@pytest.mark.parametrize("kind,name", sorted(REFUSALS))
def test_a_collector_template_that_reads_the_accounts_own_secret_is_refused(kind, name):
    account = parsed(**TYPE_ACCOUNTS[kind])
    for setting, more in use_of(name):
        settings = core.parse_settings(dict({"collect_url": URL}, **more),
                                       authentication=account.type, has_account=True)
        with pytest.raises(core.SettingError) as info:
            auth.check_against_collector(account, settings)
        assert info.value.setting == setting, more
        assert str(info.value) == "%s: %s" % (setting, REFUSALS[kind, name]), more


@pytest.mark.parametrize("kind,name", sorted(REFUSALS))
def test_a_discover_template_that_reads_the_accounts_own_secret_is_refused(kind, name):
    account = parsed(**TYPE_ACCOUNTS[kind])
    use = "${secret:%s}" % name
    for setting, more in [("discover_url", {"discover_url": URL + "?k=" + use}),
                          ("discover_params", {"discover_params": pair("k", use)}),
                          ("discover_headers", {"discover_headers": pair("X-K", use)}),
                          ("discover_body", {"discover_method": "post_with_body",
                                             "discover_body": use})]:
        raw = dict({"collect_url": URL + "/${id}", "discover_type": "http_request",
                    "discover_url": URL}, **more)
        settings = core.parse_settings(raw, item_fields=True, authentication=account.type,
                                       has_account=True)
        with pytest.raises(core.SettingError) as info:
            discovercore.parse_discover(raw, settings, account)
        assert str(info.value) == "%s: %s" % (setting, REFUSALS[kind, name]), more


@pytest.mark.parametrize("kind,name", sorted(REFUSALS))
def test_only_that_secret_of_that_type_is_refused(kind, name):
    account = parsed(**TYPE_ACCOUNTS[kind])
    others = sorted({n for _, n in REFUSALS} - {n for k, n in REFUSALS if k == kind})
    for more in ([{"collect_params": pair("k", "${secret:other}")},
                  {"collect_params": pair("k", "$${secret:%s}" % name)},
                  {"collect_params": pair(name, "v")},
                  # splunkd finds a secret by its exact name only: another (named) secret.
                  {"collect_params": pair("k", "${secret:%s}" % name.upper())},
                  # A body that collect_method does not send is never rendered.
                  {"collect_body": "${secret:%s}" % name}]
                 + [{"collect_params": pair("k", "${secret:%s}" % n)} for n in others]):
        auth.check_against_collector(account, core.parse_settings(
            dict({"collect_url": URL}, **more), authentication=account.type, has_account=True))


@pytest.mark.parametrize("kind,setting,text,name", [
    ("token", "authorize_expression", "${token}${if token == 'x' then secret:api_token}", "api_token"),
    ("hmac", "hmac_string_to_sign", "${method}${if method == 'PUT' then secret:hmac_key}", "hmac_key"),
    ("hmac", "hmac_signature_expression",
     "${signature}${if timestamp == 'x' then secret:hmac_key}", "hmac_key"),
])
def test_an_accounts_own_template_is_refused_in_a_branch_the_samples_do_not_take(kind, setting,
                                                                                 text, name):
    error = refused(**dict(TYPE_ACCOUNTS[kind], **{setting: text}))
    assert error.setting == setting and str(error) == "%s: %s" % (setting, REFUSALS[kind, name])


# ----------------------------------------- a dotted key: a name that holds a dot


def test_a_sign_in_token_under_a_dotted_key_is_found():
    a = parsed(**login(token_attribute="auth.token"))
    assert auth.extract_token(a, response(b'{"auth.token": "abc"}')) == "abc"
    a = parsed(**login(token_attribute="d.auth.token"))
    assert auth.extract_token(a, response(b'{"d": {"auth.token": "abc"}}')) == "abc"
