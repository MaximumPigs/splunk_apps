"""The accounts endpoint's logic for a token account: its token (required, write-only, stored
without the blank space around it), where it goes, and what changing the type drops."""
import json

import pytest

from test_restcollector_accountscore import Gateway, call, create, message

TOKEN = "tok-Zq81xT99"
ACCOUNT = {"name": "keyed", "authentication": "token", "api_token": TOKEN}


def update(gateway, name="keyed", **body):
    return call(gateway, "POST", name, dict({"action": "update"}, **body))


def test_create_stores_the_token_as_a_secret_and_reports_only_that_it_is_set():
    g = Gateway()
    status, payload = create(g, **ACCOUNT)
    assert status == 201
    account = payload["account"]
    assert account == {"name": "keyed", "authentication": "token", "token_location": "header",
                       "auth_header": "", "authorize_expression": "", "api_token_set": True,
                       "secret_names": ["api_token"]}
    assert g.accounts["keyed"] == {"authentication": "token", "token_location": "header"}
    assert g.secrets == {("keyed", "api_token"): TOKEN}
    assert TOKEN not in json.dumps(payload) and TOKEN not in json.dumps(g.accounts)


def test_the_token_is_stored_without_the_blank_space_around_it():
    g = Gateway()
    status, _ = create(g, **dict(ACCOUNT, api_token="  %s\r\n" % TOKEN))
    assert status == 201 and g.secrets == {("keyed", "api_token"): TOKEN}


def test_create_needs_the_token():
    g = Gateway()
    status, payload = create(g, name="keyed", authentication="token")
    assert status == 400
    assert message(payload) == "api_token is required for token: set it with the api_token field."
    assert g.accounts == {} and g.secrets == {}


@pytest.mark.parametrize("change,expected", [
    ({"api_token": " \n "}, "api_token: is blank"),
    ({"api_token": "abcd\nefgh"}, "api_token: holds a character a header cannot carry"),
    ({"api_token": "abcd-\u00e9fgh"}, "api_token: holds a character a header cannot carry"),
    ({"api_token": "t" * 8186}, "api_token: is too long for a header"),
    ({"api_token": "t" * 8193}, "api_token must be at most 8192 characters"),
    ({"api_token": "ab\ud800cd"}, "api_token holds a character that cannot be stored"),
    ({"api_token": 12345}, "api_token must be text."),
    ({"token_location": "query"}, "token_location: must be one of header, body"),
    ({"token_location": 5}, "token_location must be text."),
    ({"authorize_expression": "Bearer"}, "authorize_expression: must contain ${token}"),
    ({"authorize_expression": "${secret:api_token} ${token}"},
     "authorize_expression: the secret api_token of a token account cannot be used"),
])
def test_a_bad_value_is_refused_naming_it_and_nothing_is_stored(change, expected):
    g = Gateway()
    status, payload = create(g, **dict(ACCOUNT, **change))
    assert status == 400 and message(payload).startswith(expected), message(payload)
    assert g.accounts == {} and g.secrets == {}
    value = change.get("api_token")
    if isinstance(value, str) and len(value.strip()) >= 4:
        assert value.strip() not in message(payload)
    assert TOKEN not in message(payload)


@pytest.mark.parametrize("typed", ["body", " BODY "])
def test_a_body_account_keeps_no_header_setting_and_may_hold_any_text(typed):
    g = Gateway()
    status, payload = create(g, **dict(ACCOUNT, token_location=typed, auth_header="X-API-Key",
                                       authorize_expression="${token}", api_token="l\u00efne-1\nline-2"))
    assert status == 201, message(payload)
    assert g.accounts["keyed"] == {"authentication": "token", "token_location": "body"}
    assert g.secrets == {("keyed", "api_token"): "l\u00efne-1\nline-2"}
    assert payload["account"]["auth_header"] == "" == payload["account"]["authorize_expression"]


def test_moving_to_the_body_clears_the_stored_header_settings():
    g = Gateway()
    create(g, **dict(ACCOUNT, auth_header="X-API-Key", authorize_expression="${token}"))
    status, payload = update(g, authentication="token", token_location="body",
                             auth_header="X-API-Key", authorize_expression="${token}")
    assert status == 200, message(payload)
    assert g.accounts["keyed"]["auth_header"] == g.accounts["keyed"]["authorize_expression"] == ""


def test_a_save_without_a_token_keeps_the_stored_one_and_a_given_token_replaces_it():
    g = Gateway()
    create(g, **ACCOUNT)
    status, payload = update(g, authentication="token", api_token="")
    assert status == 200 and g.secrets[("keyed", "api_token")] == TOKEN
    assert payload["account"]["api_token_set"] is True
    status, _ = update(g, authentication="token", api_token=" rotated-token-22\n")
    assert status == 200 and g.secrets[("keyed", "api_token")] == "rotated-token-22"


def test_the_token_is_in_no_audit_line():
    g, lines = Gateway(), []
    call(g, "POST", None, dict(ACCOUNT, action="create", api_token=" %s \n" % TOKEN), log=lines.append)
    call(g, "POST", "keyed", {"action": "update", "authentication": "token",
                              "api_token": "rotated-token-22"}, log=lines.append)
    text = "\n".join(lines)
    assert "api_token set" in text and TOKEN not in text and "rotated-token-22" not in text


def test_the_token_is_not_a_named_secret():
    g = Gateway()
    status, payload = create(g, name="keys", secrets={"api_token": TOKEN})
    assert status == 400
    assert message(payload) == "secrets.api_token is set with the api_token field, not in secrets."
    assert g.secrets == {} and TOKEN not in message(payload)


def test_another_type_takes_no_token():
    g = Gateway()
    status, payload = create(g, name="keys", authentication="none", api_token=TOKEN)
    assert status == 400 and message(payload) == "api_token: a none account does not use an API token."
    assert g.secrets == {}


def test_changing_the_type_deletes_the_stored_token():
    g = Gateway()
    create(g, **ACCOUNT)
    status, payload = update(g, authentication="none")
    assert status == 200, message(payload)
    assert g.secrets == {} and payload["account"]["secret_names"] == []
