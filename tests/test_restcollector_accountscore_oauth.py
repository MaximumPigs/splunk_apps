"""The accounts endpoint's logic for an OAuth account: its secrets (the client secret is
required, the refresh token optional and kept by a save) and what changing the token server does."""
import json

import pytest

import restcollector_auth_core as auth
from test_restcollector_accountscore import Gateway, call, create, message

CLIENT_SECRET = "client-secret-Q7x9"
REFRESH = "refresh-token-ZZ11"
OAUTH = {"name": "idp", "authentication": "oauth", "login_url": "https://idp.example.test/token",
         "client_secret": CLIENT_SECRET,
         "auth_request_params": '[{"name":"client_id","value":"cid"}]'}


def update(gateway, name="idp", **body):
    return call(gateway, "POST", name, dict({"action": "update"}, **body))


def settings(**more):
    body = {k: v for k, v in OAUTH.items() if k != "name"}
    body.update(more)
    return body


def test_create_needs_the_client_secret():
    g = Gateway()
    status, payload = create(g, **{k: v for k, v in OAUTH.items() if k != "client_secret"})
    assert status == 400 and "client_secret is required for oauth" in message(payload)
    assert g.accounts == {} and g.secrets == {}


def test_create_stores_the_secret_and_reports_only_that_it_is_set():
    g = Gateway()
    status, payload = create(g, **OAUTH)
    assert status == 201
    account = payload["account"]
    assert account["client_secret_set"] is True and account["refresh_token_set"] is False
    assert CLIENT_SECRET not in json.dumps(payload) and CLIENT_SECRET not in json.dumps(g.accounts)
    assert g.secrets == {("idp", "client_secret"): CLIENT_SECRET}


def test_a_flag_is_stored_as_true_or_false_whatever_was_typed():
    g = Gateway()
    create(g, **dict(OAUTH, rotate_refresh_token=" Yes "))
    assert g.accounts["idp"]["rotate_refresh_token"] == "true"
    update(g, **settings(rotate_refresh_token="off"))
    assert g.accounts["idp"]["rotate_refresh_token"] == "false"


def test_a_refresh_token_may_be_given_and_is_kept_by_a_save_that_does_not_give_one():
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    assert g.secrets[("idp", "refresh_token")] == REFRESH
    status, payload = update(g, **settings(token_attribute="data.token"))
    assert status == 200 and payload["account"]["refresh_token_set"] is True
    assert g.secrets[("idp", "refresh_token")] == REFRESH
    assert g.secrets[("idp", "client_secret")] == CLIENT_SECRET


def test_an_update_without_secrets_keeps_both():
    g = Gateway()
    create(g, **OAUTH)
    g.secrets[("idp", "refresh_token")] = REFRESH  # a run saved one
    update(g, **settings())
    assert {n for _, n in g.secrets} == {"client_secret", "refresh_token"}


def test_a_given_refresh_token_replaces_the_stored_one():
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    update(g, **settings(refresh_token="another-refresh-77"))
    assert g.secrets[("idp", "refresh_token")] == "another-refresh-77"


@pytest.mark.parametrize("change", [{"login_url": "https://other.example.test/token"},
                                    {"refresh_url": "https://other.example.test/refresh"}])
def test_pointing_the_account_at_another_server_drops_the_stored_refresh_token(change):
    g = Gateway()
    audit = []
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    call(g, "POST", "idp", dict({"action": "update"}, **settings(**change)), log=audit.append)
    assert ("idp", "refresh_token") not in g.secrets
    assert ("idp", "client_secret") in g.secrets
    assert any("deleted refresh_token (the token URL changed)" in line for line in audit)
    assert REFRESH not in "".join(audit)


def test_another_server_with_a_new_refresh_token_keeps_the_new_one():
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    update(g, **settings(login_url="https://other.example.test/token", refresh_token="new-refresh-55"))
    assert g.secrets[("idp", "refresh_token")] == "new-refresh-55"


def test_a_refresh_url_equal_to_the_token_url_is_not_a_change():
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    update(g, **settings(refresh_url=OAUTH["login_url"]))
    assert ("idp", "refresh_token") in g.secrets


def test_changing_the_type_away_from_oauth_drops_both_secrets():
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH))
    status, _ = update(g, authentication="basic", username="u", password="pw-123456")
    assert status == 200
    assert {n for _, n in g.secrets} == {"password"}


@pytest.mark.parametrize("field", ["client_secret", "refresh_token"])
def test_the_type_secrets_are_not_named_secrets(field):
    g = Gateway()
    status, payload = create(g, **dict(OAUTH, secrets={field: "x-value-1"}))
    assert status == 400 and "secrets.%s" % field in message(payload)


def test_a_secret_of_another_type_is_refused():
    g = Gateway()
    status, _ = create(g, **dict(OAUTH, password="pw-123456"))
    assert status == 400


def test_a_bad_setting_is_refused_naming_it():
    g = Gateway()
    status, payload = create(g, **dict(OAUTH, auth_request_params='[{"name":"client_secret","value":"x"}]'))
    assert status == 400 and "auth_request_params" in message(payload) and "added by the app" in message(payload)
    assert g.accounts == {}


def test_the_schema_does_not_hold_a_secret():
    g = Gateway()
    create(g, **OAUTH)
    _, payload = call(g, "GET")
    assert CLIENT_SECRET not in json.dumps(payload)
    assert any(t["id"] == "oauth" for t in payload["schema"]["types"])
    assert auth.TYPE_SECRETS["oauth"] == ("client_secret", "refresh_token")
