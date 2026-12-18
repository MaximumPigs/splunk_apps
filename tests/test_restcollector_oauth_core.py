"""Unit tests of the OAuth account type (pure: no Splunk, no network): its settings, the token
and refresh requests, what is read from the answer, and what a refusal says."""
import json
import urllib.parse

import pytest

import restcollector_accountscore as accountscore
import restcollector_auth_core as auth
import restcollector_core as core
import restcollector_http as http

TOKEN_URL = "https://idp.example.test/oauth/token"
BASE = {"authentication": "oauth", "login_url": TOKEN_URL}


def raw(**more):
    return dict(BASE, **more)


def parsed(**more):
    return auth.parse_account(raw(**more))


def refused(**more):
    with pytest.raises(core.SettingError) as info:
        parsed(**more)
    return info.value


def answer(data, status=200, content_type="application/json"):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    return http.Response(status, content_type, body, ())


def secret_of(name):
    return "S-" + name


def form(prepared):
    return urllib.parse.parse_qsl(prepared.body.decode(), keep_blank_values=True)


# ------------------------------------------------------------ the settings

def test_a_minimal_account_gets_the_defaults():
    account = parsed()
    assert account.type == "oauth"
    assert account.login_url == TOKEN_URL and account.refresh_url == ""
    assert account.token_params == [("grant_type", "client_credentials")]
    assert account.refresh_params == [("grant_type", "refresh_token")]
    assert account.client_secret_param == "client_secret"
    assert account.token_attribute == "access_token"
    assert account.refresh_token_field == "refresh_token"
    assert account.rotate is False
    assert account.auth_header == "Authorization"
    assert core.AUTH_TYPES.count("oauth") == 1 and "oauth" in core.TOKEN_TYPES


def test_every_setting_is_read():
    account = parsed(
        auth_request_params='[{"name":"grant_type","value":"password"},{"name":"client_id","value":"abc"}]',
        refresh_grant_params='[{"name":"client_id","value":"abc"}]',
        client_secret_param="secret", token_attribute="data.token", refresh_token_field="data.refresh",
        rotate_refresh_token="Yes", refresh_url="https://idp.example.test/refresh",
        auth_header="X-Token", authorize_expression="Token ${token}")
    assert account.token_params == [("grant_type", "password"), ("client_id", "abc")]
    assert account.refresh_params == [("client_id", "abc")]
    assert (account.client_secret_param, account.token_attribute) == ("secret", "data.token")
    assert account.refresh_token_field == "data.refresh" and account.rotate is True
    assert account.refresh_url == "https://idp.example.test/refresh"


@pytest.mark.parametrize("more,setting,words", [
    ({"login_url": ""}, "login_url", "https://"),
    ({"login_url": "http://idp.example.test/t"}, "login_url", "https://"),
    ({"login_url": "https://idp.example.test/${secret:x}"}, "login_url", "no placeholders"),
    ({"refresh_url": "http://idp.example.test/t"}, "refresh_url", "https://"),
    ({"refresh_url": "https://idp.example.test/${secret:x}"}, "refresh_url", "no placeholders"),
    ({"auth_request_params": "nope"}, "auth_request_params", "JSON array"),
    ({"auth_request_params": json.dumps([{"name": "n%d" % i, "value": "v"} for i in range(51)])},
     "auth_request_params", "at most 50"),
    ({"auth_request_params": '[{"name":"a","value":"1"},{"name":"a","value":"2"}]'},
     "auth_request_params", "listed twice"),
    ({"auth_request_params": '[{"name":"client_secret","value":"x"}]'}, "auth_request_params",
     "added by the app"),
    ({"client_secret_param": "sec", "auth_request_params": '[{"name":"sec","value":"x"}]'},
     "auth_request_params", "added by the app"),
    ({"auth_request_params": '[{"name":"a","value":"${username}"}]'}, "auth_request_params",
     "${username}"),
    ({"auth_request_params": '[{"name":"a","value":"${password}"}]'}, "auth_request_params",
     "${password}"),
    ({"auth_request_params": '[{"name":"a","value":"${token}"}]'}, "auth_request_params", "token"),
    ({"auth_request_params": '[{"name":"a","value":"\\ud800"}]'}, "auth_request_params", "surrogate"),
    ({"refresh_grant_params": '[{"name":"refresh_token","value":"x"}]'}, "refresh_grant_params",
     "added by the app"),
    ({"refresh_grant_params": '[{"name":"client_secret","value":"x"}]'}, "refresh_grant_params",
     "added by the app"),
    ({"refresh_grant_params": '[{"name":"a","value":"1"},{"name":"a","value":"2"}]'},
     "refresh_grant_params", "listed twice"),
    ({"auth_request_headers": '[{"name":"X","value":"${password}"}]'}, "auth_request_headers",
     "${password}"),
    ({"auth_request_headers": '[{"name":"Host","value":"x"}]'}, "auth_request_headers", "not accepted"),
    ({"rotate_refresh_token": "maybe"}, "rotate_refresh_token", "true or false"),
    ({"client_secret_param": "a" * 257}, "client_secret_param", "at most 256"),
    ({"client_secret_param": "a\nb"}, "client_secret_param", "control"),
    ({"client_secret_param": "\ud800"}, "client_secret_param", "surrogate"),
    ({"token_attribute": "a..b"}, "token_attribute", "dotted path"),
    ({"token_attribute": "a" * 1025}, "token_attribute", "dotted path"),
    ({"refresh_token_field": "a..b"}, "refresh_token_field", "dotted path"),
    ({"refresh_token_field": "a" * 1025}, "refresh_token_field", "dotted path"),
    ({"refresh_token_field": "\ud800"}, "refresh_token_field", "surrogate"),
    ({"auth_header": "Host"}, "auth_header", "set by the request itself"),
    ({"authorize_expression": "Bearer"}, "authorize_expression", "${token}"),
    ({"client_secret_param": "refresh_token"}, "client_secret_param", "cannot be refresh_token"),
    ({"client_secret_param": "grant_type"}, "client_secret_param",
     "already sent by the default of auth_request_params"),
])
def test_a_wrong_setting_is_refused_naming_it_and_never_its_value(more, setting, words):
    error = refused(**more)
    assert error.setting == setting and words in error.message
    for value in more.values():
        if isinstance(value, str) and len(value) > 4 and value.isalpha():
            assert value not in str(error)


@pytest.mark.parametrize("setting,value", [
    ("auth_request_params", '[{"name":"a","value":"${%s}"}]'),
    ("refresh_grant_params", '[{"name":"a","value":"${%s}"}]'),
    ("auth_request_headers", '[{"name":"X-A","value":"${%s}"}]'),
])
@pytest.mark.parametrize("root,words", [
    ("token", "the token and refresh requests cannot use"),
    ("username", "an OAuth account does not have"),
    ("password", "the app adds the client secret"),
])
def test_a_placeholder_an_oauth_request_cannot_use_is_explained_for_oauth(setting, value, root,
                                                                         words):
    # The general advice ("needs an account with authentication = login, oauth or ...") would
    # send an admin who is already on an OAuth account round in a circle.
    error = refused(**{setting: value % root})
    assert error.setting == setting and words in error.message
    assert "needs an account with authentication" not in error.message


def test_a_placeholder_the_authorize_expression_cannot_use_is_explained_for_oauth():
    error = refused(authorize_expression="Bearer ${token} ${username}")
    assert error.setting == "authorize_expression"
    assert "an OAuth account does not have" in error.message


def test_a_sign_in_request_that_uses_the_token_says_it_cannot():
    for more in ({"login_body": '{"t": "${token}"}'},
                 {"auth_request_headers": '[{"name":"X-A","value":"${token}"}]'}):
        with pytest.raises(core.SettingError) as info:
            auth.parse_account(dict({"authentication": "login", "username": "u",
                                     "login_url": TOKEN_URL}, **more))
        assert "the sign-in request cannot use" in info.value.message
        assert "needs an account with authentication" not in info.value.message


@pytest.mark.parametrize("setting,reserved", [
    ("auth_request_params", "client_secret"), ("refresh_grant_params", "client_secret"),
    ("refresh_grant_params", "refresh_token"),
])
def test_a_parameter_name_that_comes_out_as_a_field_the_app_adds_is_refused(setting, reserved):
    # Typed, the name is refused at save; from ${secret:...} it is known only at run time, and
    # the server must not get a second client_secret or refresh_token beside the real one.
    account = parsed(**{setting: '[{"name":"${secret:n}","value":"v"}]'})
    with pytest.raises(core.SettingError) as info:
        if setting == "auth_request_params":
            auth.build_token_request(account, "the-client-secret", lambda name: reserved)
        else:
            auth.build_refresh_request(account, "the-client-secret", "rt", lambda name: reserved)
    assert info.value.setting == setting and "which the app adds itself" in info.value.message
    assert "the-client-secret" not in str(info.value)


def test_values_with_special_characters_are_accepted_and_sent_encoded():
    params = json.dumps([{"name": "scope", "value": "a b&c=d+e\u00a0\u2028\u0085\u00e9"}])
    account = parsed(auth_request_params=params)
    request = auth.build_token_request(account, "s3cret-value", secret_of)
    assert ("scope", "a b&c=d+e\u00a0\u2028\u0085\u00e9") in form(request)


def test_only_the_oauth_settings_are_read_by_an_oauth_account():
    assert set(auth.ACCOUNT_SETTINGS["oauth"]) == {
        "login_url", "auth_request_params", "client_secret_param", "token_attribute", "auth_header",
        "authorize_expression", "auth_request_headers", "refresh_token_field",
        "rotate_refresh_token", "refresh_url", "refresh_grant_params"}
    assert auth.TYPE_SECRETS["oauth"] == ("client_secret", "refresh_token")
    assert auth.required_secrets(parsed()) == ("client_secret",)
    assert auth.optional_secrets(parsed()) == ("refresh_token",)
    assert auth.optional_secrets(auth.parse_account({"authentication": "none"})) == ()


# --------------------------------------------------------- the two requests

def test_the_token_request_is_a_form_post_with_the_client_secret_added_by_the_app():
    account = parsed(auth_request_params='[{"name":"grant_type","value":"client_credentials"},'
                                         '{"name":"client_id","value":"cid"}]',
                     client_secret_param="secret")
    request = auth.build_token_request(account, "the-client-secret", secret_of)
    assert (request.method, request.url) == ("POST", TOKEN_URL)
    headers = dict(request.headers)
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert "User-Agent" in headers and "Accept" in headers
    assert form(request) == [("grant_type", "client_credentials"), ("client_id", "cid"),
                             ("secret", "the-client-secret")]


def test_the_refresh_request_goes_to_the_refresh_url_and_carries_the_token_and_secret():
    account = parsed(refresh_url="https://idp.example.test/refresh",
                     refresh_grant_params='[{"name":"grant_type","value":"refresh_token"},'
                                          '{"name":"client_id","value":"cid"}]')
    request = auth.build_refresh_request(account, "the-client-secret", "the-refresh-token", secret_of)
    assert (request.method, request.url) == ("POST", "https://idp.example.test/refresh")
    assert form(request) == [("grant_type", "refresh_token"), ("client_id", "cid"),
                             ("refresh_token", "the-refresh-token"),
                             ("client_secret", "the-client-secret")]


def test_the_refresh_url_defaults_to_the_token_url():
    request = auth.build_refresh_request(parsed(), "c", "r", secret_of)
    assert request.url == TOKEN_URL


def test_a_named_secret_in_a_value_is_rendered_and_a_hostile_value_round_trips():
    account = parsed(auth_request_params='[{"name":"audience","value":"${secret:aud}"}]',
                     auth_request_headers='[{"name":"X-Key","value":"${secret:key}"}]')
    values = {"aud": "a&b=c d+\u00e9", "key": "plain-key"}
    request = auth.build_token_request(account, "c", values.get)
    assert ("audience", "a&b=c d+\u00e9") in form(request)
    assert dict(request.headers)["X-Key"] == "plain-key"


def test_a_header_value_a_header_cannot_carry_is_refused_at_run_time():
    account = parsed(auth_request_headers='[{"name":"X-Key","value":"${secret:key}"}]')
    with pytest.raises(core.SettingError):
        auth.build_token_request(account, "c", lambda name: "line\nbreak")


def test_a_surrogate_from_the_store_is_refused_not_a_crash():
    account = parsed(auth_request_params='[{"name":"audience","value":"${secret:aud}"}]')
    with pytest.raises(core.SettingError) as info:
        auth.build_token_request(account, "c", lambda name: "\ud800")
    assert "surrogate" in str(info.value)


def test_the_headers_go_with_both_requests():
    account = parsed(auth_request_headers='[{"name":"X-Tenant","value":"t1"}]')
    assert ("X-Tenant", "t1") in auth.build_token_request(account, "c", secret_of).headers
    assert ("X-Tenant", "t1") in auth.build_refresh_request(account, "c", "r", secret_of).headers


@pytest.mark.parametrize("name", ["client_secret", "refresh_token"])
def test_the_resolver_of_a_session_refuses_the_apps_own_secrets(name):
    session = auth.AuthSession(parsed(), "acct", lambda n: "x", None, auth.Redactor())
    with pytest.raises(auth.AuthError) as info:
        session.resolver(name)
    assert "cannot be used in a template" in info.value.safe_text
    assert session.resolver("other") == "x"


# ------------------------------------------------------------ the answer

def test_the_tokens_are_read_from_their_paths():
    account = parsed(token_attribute="data.token", refresh_token_field="data.refresh")
    reply = answer({"data": {"token": "AT-1", "refresh": "RT-1"}})
    assert auth.parse_oauth_answer(account, reply) == ("AT-1", "RT-1")


def test_an_answer_without_a_refresh_token_gives_none():
    assert auth.parse_oauth_answer(parsed(), answer({"access_token": "AT-1"})) == ("AT-1", None)
    assert auth.parse_oauth_answer(parsed(), answer({"access_token": "AT-1", "refresh_token": None})) \
        == ("AT-1", None)


BAD_TOKENS = [None, 12, True, 1.5, [], {}, "", "x" * 8193, "a\nb", "a\x7fb", "\ud800", "caf\u00e9"]


@pytest.mark.parametrize("value", BAD_TOKENS)
def test_a_bad_access_token_is_refused_naming_the_setting(value):
    reply = answer(json.dumps({"access_token": value}).encode())
    with pytest.raises(auth.AuthError) as info:
        auth.parse_oauth_answer(parsed(), reply)
    assert "token_attribute" in info.value.safe_text


@pytest.mark.parametrize("value", [v for v in BAD_TOKENS if v is not None])
def test_a_bad_refresh_token_is_refused_naming_the_setting(value):
    reply = answer(json.dumps({"access_token": "AT-1", "refresh_token": value}).encode())
    with pytest.raises(auth.AuthError) as info:
        auth.parse_oauth_answer(parsed(), reply)
    assert "refresh_token_field" in info.value.safe_text
    assert "AT-1" not in info.value.safe_text


@pytest.mark.parametrize("body", [b"not json", b"[1,2]", b'"text"', b"", b"\xff\xfe", b"{" * 5000])
def test_an_answer_that_is_not_a_json_object_is_refused(body):
    with pytest.raises(auth.AuthError) as info:
        auth.parse_oauth_answer(parsed(), answer(body))
    assert "token response" in info.value.safe_text


# ------------------------------------------------------------ a refusal

def refusal(status, body, refresh=False):
    exc = core.HTTPStatusError(status, (), body)
    return auth.oauth_refusal(exc, "acct", refresh)


@pytest.mark.parametrize("code", ["invalid_client", "invalid_grant", "unauthorized_client",
                                  "invalid_scope", "invalid_request", "unsupported_grant_type",
                                  "access_denied"])
def test_a_known_error_code_gives_fixed_advice(code):
    text = refusal(401, json.dumps({"error": code, "error_description": "SECRET-DETAIL"}).encode())
    assert "the token request was refused (HTTP 401, %s)" % code in text
    assert "SECRET-DETAIL" not in text and "acct" in text


@pytest.mark.parametrize("body", [b"", b"not json", b'{"error":"made_up_by_server"}',
                                  b'{"error":["invalid_client"]}', b"x" * 70000,
                                  b'{"error_description":"SECRET-DETAIL"}'])
def test_anything_else_gives_the_status_only(body):
    text = refusal(500, body)
    assert text.startswith("the token request failed: the server answered HTTP 500")
    assert "SECRET-DETAIL" not in text and "made_up" not in text


def test_a_refused_refresh_names_the_refresh_request():
    text = refusal(500, b"", refresh=True)
    assert text.startswith("the refresh request failed: the server answered HTTP 500")


# --------------------------------------------------------------- the form

def test_the_schema_offers_oauth_with_its_fields_secrets_and_a_flag():
    schema = accountscore.account_schema()
    kinds = {t["id"]: t for t in schema["types"]}
    oauth = kinds["oauth"]
    assert oauth["label"] == "OAuth"
    fields = {s["name"]: s for s in oauth["settings"]}
    assert fields["login_url"]["label"] == "Token URL" and fields["login_url"]["required"]
    assert fields["rotate_refresh_token"]["kind"] == "flag"
    assert fields["auth_request_params"]["kind"] == "pairs"
    assert fields["token_attribute"]["default"] == "access_token"
    # the sign-in type keeps its own label
    login = {s["name"]: s for s in kinds["login"]["settings"]}
    assert login["login_url"]["label"] == "Sign-in URL"
    secrets = {s["name"]: s for s in oauth["secrets"]}
    assert secrets["client_secret"]["required"] and not secrets["refresh_token"]["required"]
    assert "${username}" not in fields["auth_request_headers"]["help"]
