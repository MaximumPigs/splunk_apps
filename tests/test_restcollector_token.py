"""Token authentication (an account of type token): the settings and their refusals, what a
collector must hold for a token sent in the body, and which pasted values are accepted.
Pure logic only; whole runs are in test_restcollector_input_token.py."""
import base64
import json

import pytest

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_paginationcore as paging

URL = "https://api.example.test/records"


def account(**settings):
    raw = {"authentication": "token"}
    raw.update(settings)
    return auth_core.parse_account(raw)


def refused(**settings):
    with pytest.raises(core.SettingError) as caught:
        account(**settings)
    return caught.value


def sample(_name):
    return core.SAMPLE_VALUE


# ------------------------------------------------------------- settings

def test_the_type_is_listed_after_basic_and_its_token_may_be_used_in_a_template():
    assert core.AUTH_TYPES[:3] == ("none", "basic", "token")
    assert "token" in core.TOKEN_TYPES
    assert "token" in core.roots_for("token", has_account=True)


def test_the_advice_for_token_without_a_token_account_names_the_type():
    assert core.LATER_ROOTS["token"].startswith(
        "uses ${token}, which needs an account with authentication = login, oauth, "
        "google_service_account or token")


@pytest.mark.parametrize("blank", [{}, {"token_location": "", "auth_header": "",
                                        "authorize_expression": ""},
                                   {"token_location": None, "auth_header": None,
                                    "authorize_expression": None}],
                         ids=["absent", "empty", "none"])
def test_the_default_is_a_bearer_token_in_the_authorization_header(blank):
    auth = account(**blank)
    assert (auth.type, auth.token_location, auth.auth_header) == ("token", "header",
                                                                  "Authorization")
    assert auth_core.authorization_value(auth, "abc123", sample) == "Bearer abc123"
    assert auth_core.auth_headers(auth) == ["Authorization"]
    assert auth_core.required_secrets(auth) == ("api_token",)
    assert auth_core.optional_secrets(auth) == ()
    assert not auth.uses_password


def test_another_header_and_a_bare_token_are_value_changes():
    auth = account(auth_header="X-API-Key", authorize_expression="${token}")
    assert auth_core.auth_headers(auth) == ["X-API-Key"]
    assert auth_core.authorization_value(auth, "abc123", sample) == "abc123"


@pytest.mark.parametrize("word", ["body", "BODY", " Body "])
def test_a_body_account_adds_no_header_and_ignores_the_header_settings(word):
    # Left over from the header form: neither is read, so a bad one cannot block the save.
    auth = account(token_location=word, auth_header="Host", authorize_expression="nothing")
    assert auth.token_location == "body"
    assert auth_core.auth_headers(auth) == []
    assert auth.authorize_template is None


@pytest.mark.parametrize("settings,name,words", [
    ({"token_location": "query"}, "token_location", "must be one of header, body"),
    ({"token_location": "\ud800"}, "token_location", "cannot be stored"),
    ({"auth_header": "bad name"}, "auth_header", "must be a valid header name"),
    ({"auth_header": "Content-Length"}, "auth_header", "set by the request itself"),
    ({"authorize_expression": "Bearer"}, "authorize_expression", "must contain ${token}"),
    ({"authorize_expression": "${username} ${token}"}, "authorize_expression",
     "a token account does not have"),
    ({"authorize_expression": "${password} ${token}"}, "authorize_expression",
     "a token account does not have"),
    ({"authorize_expression": "${secret:api_token} ${token}"}, "authorize_expression",
     "use ${token}"),
    ({"authorize_expression": "${token}\u00e9"}, "authorize_expression",
     "a header cannot carry"),
    ({"authorize_expression": "x" * 8193}, "authorize_expression", "at most 8192"),
])
def test_a_wrong_setting_is_refused_by_name(settings, name, words):
    error = refused(**settings)
    assert error.setting == name and words in str(error), str(error)
    assert "OAuth" not in str(error)


def test_another_secret_may_be_part_of_the_header_value():
    auth = account(authorize_expression="${secret:key_id}:${token}")
    assert auth_core.authorization_value(auth, "tok", lambda name: "id-" + name) == "id-key_id:tok"


# ------------------------------------------------------- the pasted value

def check(auth, text):
    return auth_core.check_api_token(auth, text, sample)


def token_refused(auth, text):
    with pytest.raises(core.SettingError) as caught:
        check(auth, text)
    assert caught.value.setting == "api_token"
    message = str(caught.value)
    assert "authorize_expression:" not in message and "the header value" not in message
    if len(text.strip()) >= 4:
        assert text.strip() not in message
    return message


@pytest.mark.parametrize("location", ["header", "body"])
@pytest.mark.parametrize("pasted", ["abc123\n", "  abc123  ", "\tabc123\r\n", "\u00a0abc123\u2028"])
def test_blank_space_around_a_pasted_token_is_removed(location, pasted):
    assert check(account(token_location=location), pasted) == "abc123"


@pytest.mark.parametrize("location", ["header", "body"])
@pytest.mark.parametrize("pasted", ["", "   ", "\r\n", "\u00a0\u2028"])
def test_a_blank_token_is_refused(location, pasted):
    assert "is blank" in token_refused(account(token_location=location), pasted)


@pytest.mark.parametrize("location", ["header", "body"])
@pytest.mark.parametrize("pasted", ["ab\ud800cd", "ab\x00cd"], ids=["surrogate", "nul"])
def test_a_token_that_cannot_be_stored_is_refused(location, pasted):
    assert "cannot be stored" in token_refused(account(token_location=location), pasted)


@pytest.mark.parametrize("size", [1, 8185])
def test_a_token_that_fits_the_header_is_accepted(size):
    assert check(account(), "t" * size) == "t" * size


@pytest.mark.parametrize("size", [8186, 8192])
def test_a_token_too_long_for_the_header_is_refused(size):
    assert "too long" in token_refused(account(), "t" * size)
    # The same value fits where no header carries it.
    assert check(account(token_location="body"), "t" * size) == "t" * size


@pytest.mark.parametrize("pasted", ["t\u00f6ken-1", "ab\ncd", "ab\u00a0cd", "ab\u2028cd",
                                    "ab\x85cd", "ab\x7fcd"])
def test_a_token_a_header_cannot_carry_is_refused_for_a_header_account_only(pasted):
    assert "a header cannot carry" in token_refused(account(), pasted)
    assert check(account(token_location="body"), pasted) == pasted


def test_the_rendered_header_value_decides_not_the_raw_token():
    encoded = account(authorize_expression="Basic ${token|base64}")
    assert check(encoded, "us\u00e9r:pass") == "us\u00e9r:pass"
    assert "too long" in token_refused(encoded, "t" * 8000)


# ------------------------------------------- what the collector must hold

def collector(auth, **more):
    raw = dict({"collect_url": URL}, **more)
    return core.parse_settings(raw, authentication=auth.type, has_account=True)


def pairs(*items):
    return json.dumps([{"name": n, "value": v} for n, v in items])


@pytest.mark.parametrize("more,setting,words", [
    ({}, "collect_method", "is get, which sends no body"),
    ({"collect_method": "get", "collect_params": pairs(("api_token", "${token}"))},
     "collect_method", "is get, which sends no body"),
    ({"collect_method": "post"}, "collect_params", "must contain ${token}"),
    ({"collect_method": "post", "collect_params": pairs(("api_token", "$${token}"))},
     "collect_params", "must contain ${token}"),
    ({"collect_method": "post", "collect_url": URL + "?api_token=1",
      "collect_params": pairs(("api_token", "${token}"))},
     "collect_params", "must contain ${token}"),
    ({"collect_method": "post_with_body"}, "collect_body", "must contain ${token}"),
    ({"collect_method": "post_with_body", "collect_params": pairs(("api_token", "${token}"))},
     "collect_body", "parameters go in the URL"),
    ({"collect_method": "post_with_body", "collect_body": '{"k": "$${token}"}'},
     "collect_body", "must contain ${token}"),
    ({"collect_method": "other", "collect_verb": "PUT"}, "collect_body", "must contain ${token}"),
], ids=["get", "get-with-params", "post", "post-literal", "post-name-in-url", "body", "body-params",
        "body-literal", "other"])
def test_a_body_account_needs_the_token_in_what_the_request_sends(more, setting, words):
    auth = account(token_location="body")
    with pytest.raises(core.SettingError) as caught:
        auth_core.check_against_collector(auth, collector(auth, **more))
    assert caught.value.setting == setting and words in str(caught.value), str(caught.value)


@pytest.mark.parametrize("more", [
    {"collect_method": "post", "collect_params": pairs(("api_token", "${token}"))},
    {"collect_method": "post", "collect_params": pairs(("${token}", ""))},
    {"collect_method": "post", "collect_url": URL + "?v=2",
     "collect_params": pairs(("api_token", "${token}"))},
    {"collect_method": "post_with_body", "collect_body": '{"api_token": "${token|json}"}'},
    {"collect_method": "other", "collect_verb": "PATCH", "collect_body": "token=${token|urlencode}"},
], ids=["post", "post-name", "post-with-query", "body-json", "other"])
def test_a_body_account_accepts_a_request_that_sends_the_token(more):
    auth = account(token_location="body")
    auth_core.check_against_collector(auth, collector(auth, **more))


def test_a_header_account_needs_no_token_in_the_body_and_keeps_its_header():
    auth = account(auth_header="X-API-Key")
    auth_core.check_against_collector(auth, collector(auth))
    with pytest.raises(core.SettingError) as caught:
        auth_core.check_against_collector(
            auth, collector(auth, collect_headers=pairs(("x-api-key", "mine"))))
    assert caught.value.setting == "collect_headers"


def test_a_body_account_leaves_every_header_to_the_collector():
    auth = account(token_location="body", auth_header="X-API-Key")
    auth_core.check_against_collector(auth, collector(
        auth, collect_method="post_with_body", collect_body="${token}",
        collect_headers=pairs(("X-API-Key", "mine"))))


@pytest.mark.parametrize("paged,name", [
    ({"pagination_type": "offset_limit"}, "offset"),
    ({"pagination_type": "page_size"}, "page"),
    ({"pagination_type": "response_body", "response_attribute": "next", "next_parameter": "cursor"}, "cursor"),
], ids=["offset", "page", "cursor"])
def test_a_token_parameter_that_pagination_would_replace_does_not_count(paged, name):
    auth = account(token_location="body")
    more = dict(paged, collect_method="post", collect_params=pairs((name, "${token}")))
    pagination = paging.parse_pagination(dict({"collect_url": URL}, **more))
    with pytest.raises(core.SettingError) as caught:
        auth_core.check_against_collector(auth, collector(auth, **more), pagination)
    assert caught.value.setting == "collect_params" and "pagination" in str(caught.value)
    auth_core.check_against_collector(
        auth, collector(auth, **dict(more, collect_params=pairs(("api_token", "${token}")))), pagination)


# ------------------------------------------------------------ the session

def session(auth, stored):
    return auth_core.AuthSession(auth, "orders", stored.get, None, auth_core.Redactor())


def test_the_session_sends_the_header_and_reads_the_token_again_after_a_401():
    stored = {"api_token": " first-token\n"}
    run = session(account(), stored)
    run.start()
    request = core.PreparedRequest("GET", URL, [], None)
    assert run.apply(request).headers == [("Authorization", "Bearer first-token")]
    assert run.context()["token"] == "first-token"
    stored["api_token"] = "second-token"
    run.reauthenticate()
    assert run.apply(request).headers == [("Authorization", "Bearer second-token")]
    for value in ("first-token", "second-token", "Bearer second-token"):
        assert value not in run._redactor.redact("x %s y" % value)


def test_the_session_of_a_body_account_adds_no_header():
    run = session(account(token_location="body"), {"api_token": "body-token-9"})
    run.start()
    request = core.PreparedRequest("POST", URL, [], b"")
    assert run.apply(request).headers == []
    assert run.context()["token"] == "body-token-9"


@pytest.mark.parametrize("settings", [{"authorize_expression": "Basic ${token|base64}"},
                                      {"token_location": "body"}], ids=["header", "body"])
def test_the_base64_form_of_the_token_is_masked_too(settings):
    run = session(account(**settings), {"api_token": "tok-abcdef-123"})
    run.start()
    encoded = base64.b64encode(b"tok-abcdef-123").decode()
    assert encoded not in run._redactor.redact('echo: {"k": "%s"}' % encoded)


@pytest.mark.parametrize("expression,token,plain", [
    ("${token} json", "tok-abcdef-123", '{"format": "json"}'),
    ("${token}", "tok-abcdef passphrase", "the passphrase field"),
], ids=["text-after-the-token", "token-with-a-space"])
def test_only_the_credential_is_masked_not_the_words_beside_it(expression, token, plain):
    # What is masked is masked in every event, so an ordinary word there would lose data.
    run = session(account(authorize_expression=expression), {"api_token": token})
    run.start()
    assert run._redactor.redact(plain) == plain
    assert token not in run._redactor.redact("echo: " + run._header_value)


def test_the_sample_token_of_the_header_check_masks_nothing():
    # The header is checked with the sample token "1" first; its encodings ("MQ==", "TVE9PQ==") are
    # no secret's, and masking them would blank that text in every event.
    run = session(account(authorize_expression="Basic ${token|base64|base64}"), {"api_token": "tok-abcdef-123"})
    run.start()
    plain = '{"a": "MQ==", "b": "TVE9PQ=="}'
    assert run._redactor.redact(plain) == plain
    twice = base64.b64encode(base64.b64encode(b"tok-abcdef-123")).decode()
    assert run._redactor.redact("x " + twice) == "x ********"


def test_the_credential_after_a_typed_scheme_word_is_masked_whole():
    run = session(account(authorize_expression="Key ${secret:key_id}:${token|base64}"),
                  {"api_token": "tok-abcdef-123", "key_id": "ab"})
    run.start()
    credential = run._header_value.partition(" ")[2]
    assert credential.startswith("ab:")
    assert run._redactor.redact("echo " + credential) == "echo ********"


@pytest.mark.parametrize("bad", ["id\u00e9", "id\nx"], ids=["non-ascii", "line-break"])
def test_a_named_secret_the_header_cannot_carry_is_not_blamed_on_the_token(bad):
    run = session(account(authorize_expression="${secret:key_id}:${token}"),
                  {"api_token": "tok-abcdef-123", "key_id": bad})
    with pytest.raises(auth_core.AuthError) as caught:
        run.start()
    text = caught.value.safe_text
    assert "authorize_expression" in text and "API token" not in text
    assert bad not in text and "tok-abcdef" not in text


def test_a_template_cannot_read_the_token_as_a_secret():
    run = session(account(), {"api_token": "tok-abcdef"})
    run.start()
    with pytest.raises(auth_core.AuthError) as caught:
        run.resolver("api_token")
    assert "use ${token}" in caught.value.safe_text and "tok-abcdef" not in caught.value.safe_text


def test_a_missing_token_is_named():
    with pytest.raises(auth_core.SecretMissing) as caught:
        session(account(), {}).start()
    assert "the account orders has no secret api_token" in caught.value.safe_text


def test_a_stored_token_that_cannot_be_used_ends_the_run_without_showing_it():
    # The store can be edited after the account was saved.
    with pytest.raises(auth_core.AuthError) as caught:
        session(account(), {"api_token": "bad\ntoken-77"}).start()
    text = caught.value.safe_text
    assert "the API token of the account orders cannot be used" in text
    assert "set it again on the account" in text and "token-77" not in text


def test_a_token_echoed_without_its_blank_space_is_masked():
    run = session(account(token_location="body"), {"api_token": "  padded-token-1\n"})
    run.start()
    assert "padded-token-1" not in run._redactor.redact("echo: padded-token-1")
