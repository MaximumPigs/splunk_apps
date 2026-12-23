"""The accounts endpoint's logic for an OAuth account: its secrets (the client secret is
required, the refresh token optional and kept by a save) and what changing the token server does."""
import json

import pytest

import restcollector_accountscore as ac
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


def account_reading(setting, secret):
    """An OAuth account setting that reads the secret ``secret``."""
    use = "${secret:%s}" % secret
    if setting == "authorize_expression":
        return {setting: "Bearer ${token} " + use}
    return {setting: json.dumps([{"name": "X-Extra", "value": use}])}


ACCOUNT_TEMPLATES = ["auth_request_params", "refresh_grant_params", "auth_request_headers",
                     "authorize_expression"]


@pytest.mark.parametrize("secret", ["client_secret", "refresh_token"])
@pytest.mark.parametrize("setting", ACCOUNT_TEMPLATES)
def test_an_account_whose_own_templates_read_either_secret_is_refused(setting, secret):
    """The run refused these, so such an account saved and then failed every run."""
    refusal = ("%s: the secret %s of an OAuth account is sent with the token request only; it "
               "cannot be used in a template" % (setting, secret))
    g = Gateway()
    status, payload = create(g, **dict(OAUTH, **account_reading(setting, secret)))
    assert status == 400 and message(payload) == refusal
    assert g.accounts == {} and g.secrets == {}

    create(g, **dict(OAUTH, refresh_token=REFRESH))
    before = (dict(g.accounts["idp"]), dict(g.secrets))
    status, payload = update(g, **settings(**account_reading(setting, secret)))
    assert status == 400 and message(payload) == refusal
    assert (g.accounts["idp"], g.secrets) == before


@pytest.mark.parametrize("setting", ["auth_request_params", "refresh_grant_params"])
def test_a_parameter_name_that_reads_the_client_secret_is_refused_too(setting):
    named = json.dumps([{"name": "${secret:client_secret}", "value": "x"}])
    status, payload = create(Gateway(), **dict(OAUTH, **{setting: named}))
    assert status == 400 and message(payload).startswith(setting + ": the secret client_secret")


@pytest.mark.parametrize("setting", ACCOUNT_TEMPLATES)
def test_an_account_may_read_a_named_secret_in_its_own_templates(setting):
    status, payload = create(Gateway(), **dict(OAUTH, **account_reading(setting, "aud")))
    assert status == 201, message(payload)


def test_the_schema_does_not_hold_a_secret():
    g = Gateway()
    create(g, **OAUTH)
    _, payload = call(g, "GET")
    assert CLIENT_SECRET not in json.dumps(payload)
    assert any(t["id"] == "oauth" for t in payload["schema"]["types"])
    assert auth.TYPE_SECRETS["oauth"] == ("client_secret", "refresh_token")


# ------------------------------------------------- deleting the stored refresh token

DELETE = {"refresh_token": None}


def stored(**more):
    """A gateway holding an OAuth account with a refresh token, and the audit lines it gets."""
    g = Gateway()
    create(g, **dict(OAUTH, refresh_token=REFRESH, **more))
    return g, []


def save(gateway, audit, **body):
    return call(gateway, "POST", "idp", dict({"action": "update"}, **settings(**body)), log=audit.append)


def test_a_null_in_secrets_deletes_the_stored_refresh_token():
    g, audit = stored()
    body = {k: v for k, v in settings(secrets=DELETE).items() if k != "client_secret"}
    status, payload = call(g, "POST", "idp", dict(body, action="update"), log=audit.append)
    assert status == 200, message(payload)
    assert payload["account"]["refresh_token_set"] is False and payload["account"]["client_secret_set"] is True
    assert set(g.secrets) == {("idp", "client_secret")}
    assert audit[-1].endswith("deleted refresh_token)")
    assert REFRESH not in "".join(audit) + json.dumps(payload)


@pytest.mark.parametrize("sent", [{}, {"refresh_token": ""}, {"refresh_token": None}],
                         ids=["no field", "blank field", "null field"])
def test_a_blank_refresh_token_beside_the_null_still_deletes(sent):
    g, audit = stored()
    status, payload = save(g, audit, secrets=DELETE, **sent)
    assert status == 200, message(payload)
    assert ("idp", "refresh_token") not in g.secrets


def test_deleting_a_refresh_token_the_account_does_not_hold_changes_nothing():
    g = Gateway()
    audit = []
    create(g, **OAUTH)
    del g.calls[:]
    status, payload = save(g, audit, secrets=DELETE)
    assert status == 200, message(payload)
    assert payload["account"]["refresh_token_set"] is False
    assert set(g.secrets) == {("idp", "client_secret")}
    assert "delete_secret" not in g.calls and "deleted" not in audit[-1]


def test_a_create_accepts_the_null_and_stores_no_refresh_token():
    g = Gateway()
    audit = []
    status, payload = call(g, "POST", None, dict(OAUTH, action="create", secrets=DELETE), log=audit.append)
    assert status == 201, message(payload)
    assert set(g.secrets) == {("idp", "client_secret")} and "deleted" not in audit[-1]


@pytest.mark.parametrize("action", ["create", "update"])
def test_setting_and_deleting_the_refresh_token_at_once_is_refused_and_writes_nothing(action):
    g = Gateway()
    if action == "update":
        create(g, **dict(OAUTH, refresh_token=REFRESH))
    before = (dict(g.accounts), dict(g.secrets))
    body = dict(OAUTH, action=action, refresh_token="another-refresh-77", secrets=DELETE, token_attribute="t")
    status, payload = call(g, "POST", None if action == "create" else "idp", body)
    assert status == 400
    assert message(payload) == ("refresh_token is both set and deleted in this request; "
                                "send only one of the two.")
    assert (g.accounts, g.secrets) == before


@pytest.mark.parametrize("named", [{"client_secret": None}, {"refresh_token": ""}, {"refresh_token": "x-1"},
                                   {"refresh_token": 0}, {"refresh_token": False}, {"refresh_token": []},
                                   {"refresh_token": {}}],
                         ids=["required", "blank", "text", "number", "false", "list", "object"])
def test_only_null_deletes_and_only_an_optional_secret(named):
    g, audit = stored()
    field = list(named)[0]
    status, payload = save(g, audit, secrets=named)
    assert status == 400
    assert message(payload) == "secrets.%s is set with the %s field, not in secrets." % (field, field)
    assert {n for _, n in g.secrets} == {"client_secret", "refresh_token"}


def test_the_null_is_refused_for_an_account_of_another_type():
    g, audit = stored()
    status, payload = call(g, "POST", "idp", {"action": "update", "authentication": "none", "secrets": DELETE})
    assert status == 400 and "secrets.refresh_token is set with" in message(payload)
    assert {n for _, n in g.secrets} == {"client_secret", "refresh_token"}


def test_a_top_level_null_still_keeps_the_refresh_token():
    g, audit = stored()
    status, _ = save(g, audit, refresh_token=None)
    assert status == 200 and g.secrets[("idp", "refresh_token")] == REFRESH


def test_deleting_the_token_while_changing_the_server_deletes_and_reports_it_once():
    g, audit = stored()
    del g.calls[:]
    status, payload = save(g, audit, secrets=DELETE, login_url="https://other.example.test/token")
    assert status == 200, message(payload)
    assert ("idp", "refresh_token") not in g.secrets
    assert g.calls.count("delete_secret") == 1
    assert audit[-1].count("deleted refresh_token") == 1 and "token URL changed" not in audit[-1]


def test_deleting_the_token_does_not_count_towards_the_named_secret_limit():
    g, audit = stored()
    named = {"n%02d" % i: "value-%02d" % i for i in range(ac.MAX_NAMED_SECRETS)}
    status, payload = save(g, audit, secrets=dict(named, **DELETE))
    assert status == 200, message(payload)
    assert ("idp", "refresh_token") not in g.secrets and len(payload["account"]["secret_names"]) == 21
    # One more named change is still refused: the limit itself is as it was.
    status, payload = save(g, audit, secrets=dict(named, extra="value-x", **DELETE))
    assert status == 400 and "at most %d are accepted" % ac.MAX_NAMED_SECRETS in message(payload)


OTHER_SERVER = {"login_url": "https://other.example.test/token"}


@pytest.mark.parametrize("change", [{"secrets": DELETE}, dict(OTHER_SERVER, secrets=DELETE), OTHER_SERVER],
                         ids=["asked", "asked, new server", "new server"])
def test_a_failed_deletion_changes_nothing_and_saving_again_deletes_the_token(change):
    """Settings saved beside a token that could not be deleted would name the new server, so the next
    save would see no change of server, keep the token and have it sent there."""
    g, audit = stored()
    before = (json.dumps(g.accounts, sort_keys=True), dict(g.secrets))
    g.fail_on["delete_secret"] = 500
    status, payload = save(g, audit, **change)
    assert status == 503 and "could not be read or saved (HTTP 500)" in message(payload)
    assert (json.dumps(g.accounts, sort_keys=True), g.secrets) == before
    assert not [line for line in audit if "deleted" in line]
    del g.fail_on["delete_secret"]
    status, payload = save(g, audit, **change)
    assert status == 200 and ("idp", "refresh_token") not in g.secrets
    assert "deleted refresh_token" in audit[-1]


@pytest.mark.parametrize("change", [{"secrets": DELETE}, OTHER_SERVER], ids=["asked", "new server"])
def test_a_deletion_whose_settings_then_fail_is_still_audited(change):
    g, audit = stored()
    g.fail_on["update"] = 500
    status, payload = save(g, audit, **change)
    assert status == 503 and ("idp", "refresh_token") not in g.secrets
    assert [line for line in audit if "deleted refresh_token" in line and "could not save its settings" in line]
    assert REFRESH not in "".join(audit) + json.dumps(payload)


@pytest.mark.parametrize("change", [{"secrets": dict(DELETE, apikey="value-1")},
                                    dict(OTHER_SERVER, secrets={"apikey": "value-1"})],
                         ids=["asked", "new server"])
def test_a_deletion_whose_other_secrets_then_fail_is_still_audited(change):
    g, audit = stored()
    g.fail_on["write_secret"] = 500
    status, payload = save(g, audit, **change)
    assert status == 503 and ("idp", "refresh_token") not in g.secrets
    assert "deleted refresh_token" in audit[-1] and "but its secrets failed" in audit[-1]
    assert "value-1" not in "".join(audit) and REFRESH not in "".join(audit) + json.dumps(payload)


def test_a_caller_the_store_refuses_is_told_who_may_change_accounts():
    g, audit = stored()
    g.fail_on["delete_secret"] = 403
    status, payload = save(g, audit, secrets=DELETE)
    assert status == 403 and message(payload) == ac.FORBIDDEN


def test_the_schema_says_only_the_oauth_refresh_token_may_be_deleted():
    deletable = [(kind["id"], secret["name"]) for kind in ac.account_schema()["types"]
                 for secret in kind["secrets"] if secret["deletable"]]
    assert deletable == [("oauth", "refresh_token")]


def test_an_asked_for_deletion_happens_before_the_secrets_are_written():
    """A token left behind by a failed write would be sent to the server the account now points at."""
    g, audit = stored()
    g.fail_on["write_secret"] = 500
    status, _ = save(g, audit, secrets=DELETE, login_url="https://other.example.test/token")
    assert status == 503 and ("idp", "refresh_token") not in g.secrets


# ------------------------------------------------- HTTP Basic client authentication

def basic_settings(**more):
    return settings(client_authentication="Basic", client_id=" cid-9 ", auth_request_params="", **more)


def test_a_basic_account_stores_the_word_and_the_id_and_answers_without_the_secret():
    g = Gateway()
    status, payload = create(g, name="idp", **basic_settings(client_secret_param="left-over"))
    assert status == 201, payload
    assert g.accounts["idp"]["client_authentication"] == "basic"
    assert g.accounts["idp"]["client_id"] == "cid-9"
    assert not g.accounts["idp"].get("client_secret_param")
    assert payload["account"]["client_id"] == "cid-9"
    assert CLIENT_SECRET not in json.dumps(payload) and CLIENT_SECRET not in json.dumps(g.accounts)


def test_switching_between_the_methods_blanks_the_other_ones_setting_and_keeps_the_secrets():
    g = Gateway()
    create(g, **dict(OAUTH, client_secret_param="sec", refresh_token=REFRESH))
    assert g.accounts["idp"]["client_authentication"] == "post"
    status, payload = update(g, **{k: v for k, v in basic_settings(client_secret_param="sec").items()
                                   if k != "client_secret"})
    assert status == 200, payload
    assert g.accounts["idp"]["client_authentication"] == "basic"
    assert g.accounts["idp"]["client_secret_param"] == ""
    status, payload = update(g, **{k: v for k, v in settings(client_id="cid-9").items()
                                   if k != "client_secret"})
    assert status == 200, payload
    assert g.accounts["idp"]["client_authentication"] == "post" and g.accounts["idp"]["client_id"] == ""
    assert g.secrets == {("idp", "client_secret"): CLIENT_SECRET, ("idp", "refresh_token"): REFRESH}


@pytest.mark.parametrize("change,words", [
    ({"client_id": ""}, "client_id: is required"),
    ({"client_authentication": "jwt"}, "client_authentication: must be one of post, basic"),
    ({"auth_request_params": '[{"name":"client_id","value":"x"}]'}, "client_id is sent in the Authorization header"),
])
def test_a_basic_account_the_endpoint_refuses_writes_nothing(change, words):
    g = Gateway()
    body = dict(basic_settings(), name="idp")
    body.update(change)
    status, payload = create(g, **body)
    assert status == 400 and words in message(payload)
    assert g.accounts == {} and g.secrets == {}
