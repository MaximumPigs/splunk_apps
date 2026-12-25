"""Unit tests of the accounts endpoint's logic (pure: a fake gateway, no Splunk)."""
import json

import pytest

import restcollector_accountscore as ac
import restcollector_auth_core as auth

PASSWORD = "p4ss-w0rd/9z"
APIKEY = "key-77aa-zz"


class Gateway:
    """A store that keeps accounts and secrets in memory and records what it was asked."""

    def __init__(self, admin=True):
        self.accounts = {}
        self.secrets = {}  # (account, name) -> value
        self.collectors = {}  # account -> [collector names]
        self.admin = admin
        self.calls = []
        self.fail_on = {}  # method -> AccountStoreError status

    def _maybe_fail(self, method):
        self.calls.append(method)
        if method in self.fail_on:
            raise auth.AccountStoreError(self.fail_on[method])

    def read(self, name):
        self._maybe_fail("read")
        return dict(self.accounts[name]) if name in self.accounts else None

    def all(self):
        self._maybe_fail("all")
        return {n: dict(s) for n, s in self.accounts.items()}

    def create(self, name, settings):
        self._maybe_fail("create")
        assert name not in self.accounts
        self.accounts[name] = dict(settings)

    def update(self, name, settings):
        self._maybe_fail("update")
        self.accounts[name].update(settings)

    def delete(self, name):
        self._maybe_fail("delete")
        self.accounts.pop(name, None)

    def all_secret_names(self):
        self._maybe_fail("all_secret_names")
        found = {}
        for account, name in self.secrets:
            found.setdefault(account, set()).add(name)
        return found

    def secret_names(self, account):
        self._maybe_fail("secret_names")
        return {n for a, n in self.secrets if a == account}

    def write_secret(self, account, field, value):
        self._maybe_fail("write_secret")
        self.secrets[(account, field)] = value

    def read_secret(self, account, field):
        self._maybe_fail("read_secret")
        return self.secrets.get((account, field))

    def delete_secret(self, account, field):
        self._maybe_fail("delete_secret")
        self.secrets.pop((account, field), None)

    def collectors_using(self, account):
        self._maybe_fail("collectors_using")
        return sorted(self.collectors.get(account, []))

    def caller(self):
        self._maybe_fail("caller")
        return {"roles": ["admin"] if self.admin else ["user"], "capabilities": []}


def call(gateway, method, name=None, body=None, log=None):
    raw = json.dumps(body) if body is not None and not isinstance(body, (str, bytes)) else body
    return ac.handle_request(method, name, raw, gateway, user="alice", log=log)


def create(gateway, log=None, **body):
    return call(gateway, "POST", None, dict({"action": "create"}, **body), log=log)


def message(payload):
    return payload["messages"][0]["text"]


BASIC = {"name": "orders_api", "authentication": "basic", "username": "reporting", "password": PASSWORD}
LOGIN = {"name": "portal", "authentication": "login", "username": "bob", "password": PASSWORD,
         "login_url": "https://auth.example.test/login", "token_attribute": "data.token"}


# ------------------------------------------------------------ create and read

def test_create_basic_stores_settings_in_conf_and_the_password_as_a_secret():
    g = Gateway()
    status, payload = create(g, **BASIC)
    assert status == 201
    assert payload == {"account": {"name": "orders_api", "authentication": "basic",
                                   "username": "reporting", "password_set": True,
                                   "secret_names": ["password"]}}
    assert g.accounts["orders_api"] == {"authentication": "basic", "username": "reporting"}
    assert g.secrets == {("orders_api", "password"): PASSWORD}
    assert PASSWORD not in json.dumps(g.accounts)


def test_create_login_reports_every_login_setting_and_stores_only_the_ones_given():
    g = Gateway()
    status, payload = create(g, **LOGIN)
    assert status == 201
    account = payload["account"]
    assert account["login_url"] == "https://auth.example.test/login"
    assert account["token_attribute"] == "data.token" and account["auth_header"] == ""
    assert set(g.accounts["portal"]) == {"authentication", "username", "login_url", "token_attribute"}


def test_create_none_with_named_secrets_is_an_api_key_account():
    g = Gateway()
    status, payload = create(g, name="keys", secrets={"apikey": APIKEY, "other": "", "gone": None})
    assert status == 201
    assert payload["account"] == {"name": "keys", "authentication": "none", "secret_names": ["apikey"]}
    assert g.secrets == {("keys", "apikey"): APIKEY}


def _without_schema(answer):
    """The list answer also carries the form's schema (tested on its own below)."""
    status, payload = answer
    return status, {k: v for k, v in payload.items() if k != "schema"}


def test_get_one_and_the_list_are_sorted_and_empty_is_an_empty_list():
    g = Gateway()
    assert _without_schema(call(g, "GET")) == (200, {"accounts": []})
    create(g, **BASIC)
    create(g, **LOGIN)
    status, payload = call(g, "GET")
    assert status == 200 and [a["name"] for a in payload["accounts"]] == ["orders_api", "portal"]
    status, payload = call(g, "GET", "orders_api")
    assert status == 200 and payload["account"]["password_set"] is True


def test_an_unknown_account_is_a_404_that_says_what_to_do():
    status, payload = call(Gateway(), "GET", "nope")
    assert status == 404
    assert message(payload) == "No account named nope. Create it first, or check the name."


# --------------------------------------------------------------------- update

def test_update_replaces_the_settings_and_a_blank_password_keeps_the_stored_one():
    g = Gateway()
    create(g, **BASIC)
    status, payload = call(g, "POST", "orders_api", {"action": "update", "authentication": "basic",
                                                     "username": "other", "password": ""})
    assert status == 200
    assert payload["account"]["username"] == "other" and payload["account"]["password_set"] is True
    assert g.secrets[("orders_api", "password")] == PASSWORD


def test_update_with_a_password_replaces_it():
    g = Gateway()
    create(g, **BASIC)
    call(g, "POST", "orders_api", {"action": "update", "authentication": "basic",
                                   "username": "reporting", "password": "new-pass-1"})
    assert g.secrets[("orders_api", "password")] == "new-pass-1"


def test_changing_the_type_to_none_deletes_the_password_and_clears_the_old_settings():
    g = Gateway()
    create(g, **BASIC)
    status, payload = call(g, "POST", "orders_api", {"action": "update", "authentication": "none"})
    assert status == 200
    assert payload["account"] == {"name": "orders_api", "authentication": "none", "secret_names": []}
    assert g.secrets == {}
    assert g.accounts["orders_api"]["username"] == ""


def test_named_secrets_are_set_kept_and_deleted_and_the_password_is_not_one_of_them():
    g = Gateway()
    create(g, name="k", secrets={"a": "aaaa-1", "b": "bbbb-2"})
    status, payload = call(g, "POST", "k", {"action": "update", "authentication": "none",
                                            "secrets": {"a": "", "b": None, "c": "cccc-3"}})
    assert status == 200 and payload["account"]["secret_names"] == ["a", "c"]
    assert g.secrets == {("k", "a"): "aaaa-1", ("k", "c"): "cccc-3"}
    status, payload = call(g, "POST", "k", {"action": "update", "authentication": "none",
                                            "secrets": {"password": "x-1234"}})
    assert status == 400 and "password" in message(payload) and "password field" in message(payload)


def test_changing_the_type_keeps_the_named_secrets():
    g = Gateway()
    create(g, **dict(BASIC, secrets={"apikey": APIKEY}))
    call(g, "POST", "orders_api", {"action": "update", "authentication": "none"})
    assert g.secrets == {("orders_api", "apikey"): APIKEY}


def test_a_password_the_type_does_not_use_is_refused_and_so_is_a_missing_one():
    g = Gateway()
    status, payload = create(g, name="n", authentication="none", password="x-12345")
    assert status == 400 and message(payload).startswith("password: a none account does not use a password")
    status, payload = create(g, name="b", authentication="basic", username="u")
    assert status == 400 and message(payload).startswith("password is required for basic")
    assert g.accounts == {} and g.secrets == {}
    # a login whose sign-in never uses ${password}
    status, payload = create(g, **dict(LOGIN, login_body='{"k":"${secret:apikey}"}'))
    assert status == 400 and "does not use a password" in message(payload)
    # ... and one that does needs it
    status, payload = create(g, **dict(LOGIN, password=""))
    assert status == 400 and message(payload).startswith("password is required for login")


def test_an_update_of_a_stored_account_needs_no_password_when_one_is_stored():
    g = Gateway()
    create(g, **BASIC)
    g.secrets.clear()  # deleted by hand
    status, payload = call(g, "POST", "orders_api", {"action": "update", "authentication": "basic",
                                                     "username": "reporting"})
    assert status == 400 and message(payload).startswith("password is required for basic")


def test_an_update_cannot_rename_and_an_unknown_account_is_a_404():
    g = Gateway()
    create(g, **BASIC)
    status, payload = call(g, "POST", "orders_api", {"action": "update", "name": "renamed",
                                                     "authentication": "basic", "username": "u"})
    assert status == 400 and "cannot be renamed" in message(payload)
    assert call(g, "POST", "ghost", {"action": "update", "authentication": "none"})[0] == 404


# --------------------------------------------------------------------- delete

def test_delete_is_refused_while_a_collector_uses_the_account_and_names_them():
    g = Gateway()
    create(g, **BASIC)
    g.collectors["orders_api"] = ["b_disabled", "a"]
    status, payload = call(g, "POST", "orders_api", {"action": "delete"})
    assert status == 409
    assert message(payload) == ("The account orders_api is used by 2 collectors: a, b_disabled. "
                                "Change their account or delete them first.")
    assert payload["collectors"] == ["a", "b_disabled"]
    assert "orders_api" in g.accounts and g.secrets
    g.collectors["orders_api"] = ["solo"]
    assert message(call(g, "POST", "orders_api", {"action": "delete"})[1]) == (
        "The account orders_api is used by 1 collector: solo. Change its account or delete it first.")


def test_a_long_list_of_collectors_is_cut_in_the_message_but_not_in_the_payload():
    g = Gateway()
    create(g, **BASIC)
    g.collectors["orders_api"] = ["c%02d" % n for n in range(15)]
    status, payload = call(g, "POST", "orders_api", {"action": "delete"})
    assert "c09 and 5 more." in message(payload) and len(payload["collectors"]) == 15


def test_delete_removes_every_secret_and_then_the_stanza():
    g = Gateway()
    create(g, **dict(BASIC, secrets={"apikey": APIKEY}))
    create(g, **dict(LOGIN))
    status, payload = call(g, "POST", "orders_api", {"action": "delete"})
    assert (status, payload) == (200, {"deleted": "orders_api"})
    assert "orders_api" not in g.accounts and set(g.secrets) == {("portal", "password")}
    assert g.calls.index("delete_secret") < len(g.calls) - 1 and g.calls[-1] == "delete"
    assert call(g, "POST", "orders_api", {"action": "delete"})[0] == 404


# ---------------------------------------------------------------- refusals

@pytest.mark.parametrize("name", ["", "a" * 65, "_a", "a b", "a/b", "..", "a.b", "default", "DEFAULT",
                                  "a\ud800", "a\x00", 5, None])
def test_a_bad_name_is_refused_without_echoing_it(name):
    status, payload = create(Gateway(), **{"name": name, "authentication": "none"})
    assert status == 400 and message(payload).startswith("name")
    assert "\ud800" not in message(payload) and "a b" not in message(payload)


def test_a_name_equal_to_an_existing_one_ignoring_case_is_a_409():
    g = Gateway()
    create(g, **BASIC)
    status, payload = create(g, **dict(BASIC, name="ORDERS_API"))
    assert status == 409 and "already exists" in message(payload)
    assert list(g.accounts) == ["orders_api"]


@pytest.mark.parametrize("body,words", [
    ({"unknown": "x"}, "unknown is not a setting"),
    ({"authentication": "sideways"}, "authentication: must be one of none, basic, token, login"),
    ({"authentication": "login", "username": "u", "login_url": "http://x.example.test/"},
     "login_url: must start with https://"),
    ({"authentication": "basic", "username": ["u"]}, "username must be text"),
    ({"authentication": "basic", "username": "u", "password": 5}, "password must be text"),
    ({"authentication": "basic", "username": "u", "password": "x" * 8193}, "at most 8192"),
    ({"authentication": "none", "secrets": ["a"]}, "secrets must be an object"),
    ({"authentication": "none", "secrets": {"bad name": "x-1234"}}, "A secret name must be"),
    ({"authentication": "none", "secrets": {"a": 5}}, "secrets.a must be text"),
    ({"authentication": "none", "secrets": {"a": "x" * 8193}}, "secrets.a must be at most 8192"),
    ({"authentication": "none", "secrets": {"n%d" % n: "v-12345" for n in range(21)}}, "at most 20"),
    ({"authentication": "basic", "username": "caf\ud800", "password": "x-12345"}, "username holds a character"),
    ({"authentication": "none", "secrets": {"a": "p\x00q"}}, "secrets holds a character"),
    ({"authentication": "none", "secrets": {"a\ud800": "pq-1234"}}, "secrets holds a character"),
])
def test_a_bad_request_is_a_400_naming_the_field_and_never_a_value(body, words):
    g = Gateway()
    status, payload = create(g, **dict({"name": "n1"}, **body))
    assert status == 400 and words in message(payload), message(payload)
    assert g.accounts == {} and g.secrets == {}
    text = json.dumps(payload)
    for value in ("x" * 20, "u", "caf", "p\\u0000q"):
        assert value not in text or value == "u"


def test_twenty_named_secrets_are_accepted_and_a_twenty_first_added_later_is_not():
    g = Gateway()
    status, _ = create(g, name="many", secrets={"n%d" % n: "value-%d" % n for n in range(20)})
    assert status == 201
    status, payload = call(g, "POST", "many", {"action": "update", "authentication": "none",
                                               "secrets": {"extra": "value-x"}})
    assert status == 400 and "at most 20 named secrets" in message(payload)
    assert ("many", "extra") not in g.secrets



@pytest.mark.parametrize("to", [{"authentication": "none"},
                                {"authentication": "google_service_account",
                                 "scopes": "https://www.googleapis.com/auth/drive.readonly"}])
def test_a_type_secret_the_save_deletes_is_not_counted_as_a_named_secret(to):
    # 20 named secrets and the basic password: changing the type deletes the password, so the
    # account still holds 20 named secrets after the save and it must not be refused.
    g = Gateway()
    status, _ = create(g, **dict(BASIC, secrets={"n%d" % n: "value-%d" % n for n in range(20)}))
    assert status == 201 and ("orders_api", "password") in g.secrets
    g.secrets[("orders_api", "service_account_key")] = "placeholder-held-key"
    if to["authentication"] == "none":
        del g.secrets[("orders_api", "service_account_key")]
    status, payload = call(g, "POST", "orders_api", dict({"action": "update"}, **to))
    assert status == 200, message(payload)
    assert ("orders_api", "password") not in g.secrets
    assert sum(1 for a, n in g.secrets if a == "orders_api" and n.startswith("n")) == 20

def test_a_secret_of_8192_characters_is_accepted():
    g = Gateway()
    status, _ = create(g, name="big", secrets={"k": "x" * 8192})
    assert status == 201 and len(g.secrets[("big", "k")]) == 8192


def test_the_body_cap_malformed_json_and_the_action_are_checked():
    g = Gateway()
    big = json.dumps({"action": "create", "name": "x", "secrets": {"a": "y" * (ac.MAX_REQUEST_BYTES)}})
    assert call(g, "POST", None, big)[0] == 413
    assert call(g, "POST", None, "{not json")[0] == 400
    assert call(g, "POST", None, "[1]")[0] == 400
    assert call(g, "POST", None, "")[0] == 400
    assert call(g, "POST", None, {"action": "rename"})[0] == 400
    assert call(g, "POST", None, {"name": "x"})[0] == 400
    status, payload = call(g, "POST", None, {"action": "update", "authentication": "none"})
    assert status == 400 and "Post create to /accounts" in message(payload)
    status, payload = call(g, "POST", "x1", {"action": "create", "name": "x1"})
    assert status == 400
    assert call(g, "POST", "x1", {"action": "delete", "authentication": "none"})[0] == 400
    assert call(g, "PUT", None, {})[0] == 405
    assert g.calls == [] or set(g.calls) <= {"caller", "read"}


def test_a_path_name_that_is_not_a_name_is_a_400():
    for name in ("a b", "..", "a.b", "x" * 65, "default"):
        assert call(Gateway(), "GET", name)[0] == 400
        assert call(Gateway(), "POST", name, {"action": "delete"})[0] == 400


# --------------------------------------------------------------- secrets stay secret

def test_no_response_and_no_log_line_holds_a_secret_value_given_in_any_request():
    g = Gateway()
    lines = []
    seen = []
    calls = [
        ("POST", None, dict(BASIC, action="create", secrets={"apikey": APIKEY})),
        ("GET", None, None), ("GET", "orders_api", None),
        ("POST", "orders_api", {"action": "update", "authentication": "basic", "username": "u2",
                                "password": "rotated-pass-77", "secrets": {"apikey": "rotated-key-88"}}),
        ("POST", "orders_api", {"action": "update", "authentication": "basic", "username": "bad\x00"}),
        ("POST", "orders_api", {"action": "delete"}),
        ("POST", None, dict(LOGIN, action="create", login_url="http://x.example.test/")),
    ]
    values = [PASSWORD, APIKEY, "rotated-pass-77", "rotated-key-88"]
    for method, name, body in calls:
        status, payload = call(g, method, name, body, log=lines.append)
        seen.append(json.dumps(payload))
    for text in seen + lines:
        for value in values:
            assert value not in text, text
    assert lines and all(line.startswith("accounts endpoint: alice ") for line in lines)


def test_the_audit_line_names_the_account_and_what_was_set_not_its_value():
    g = Gateway()
    lines = []
    create_status = call(g, "POST", None, dict(BASIC, action="create"), log=lines.append)[0]
    assert create_status == 201
    assert lines == ["accounts endpoint: alice created account orders_api (basic; secrets set: password)"]


def test_a_redactor_masks_a_value_that_reached_the_audit_text():
    redactor = auth.Redactor()
    redactor.add(PASSWORD)
    assert PASSWORD not in redactor.redact("x %s y" % PASSWORD)


def test_the_public_view_is_built_from_names_only():
    view = ac.to_public("a", {"authentication": "basic", "username": "u", "password": "LEAK-1234"},
                        {"password"})
    assert "LEAK-1234" not in json.dumps(view) and view["password_set"] is True
    assert ac.to_public("a", {"authentication": "weird"}, set())["authentication"] == "none"


# ------------------------------------------------------------------ failures

def test_a_secret_that_cannot_be_saved_rolls_the_new_account_back_and_says_so():
    g = Gateway()
    original = g.write_secret

    def failing(account, field, value):
        if field == "second":
            raise auth.AccountStoreError(503)
        original(account, field, value)
    g.write_secret = failing
    status, payload = create(g, **dict(BASIC, secrets={"second": "value-2222"}))
    assert status == 503
    assert message(payload).startswith("The account orders_api was not created") and "HTTP 503" in message(payload)
    assert g.accounts == {} and g.secrets == {}


def test_a_failed_update_of_the_secrets_says_the_settings_were_saved():
    g = Gateway()
    create(g, **BASIC)
    g.fail_on["write_secret"] = 500
    status, payload = call(g, "POST", "orders_api", {"action": "update", "authentication": "basic",
                                                     "username": "u2", "password": "new-pass-1"})
    assert status == 503 and "settings of orders_api were saved" in message(payload)
    assert "new-pass-1" not in message(payload)


def test_a_store_failure_is_a_503_with_the_status_and_none_of_the_stores_text():
    g = Gateway()
    g.fail_on["all"] = 500
    status, payload = call(g, "GET")
    assert status == 503 and "(HTTP 500)" in message(payload)
    g = Gateway()
    g.fail_on["read"] = 0
    assert message(call(g, "GET", "x")[1]).startswith("The accounts could not be read or saved;")


def test_a_create_that_loses_a_race_for_the_name_is_a_409():
    g = Gateway()
    g.fail_on["create"] = 409
    status, payload = create(g, **BASIC)
    assert status == 409 and "already exists" in message(payload)


# --------------------------------------------------------------- who may call

@pytest.mark.parametrize("method,name,body", [
    ("GET", None, None), ("GET", "orders_api", None),
    ("POST", None, dict(BASIC, action="create")),
    ("POST", "orders_api", {"action": "update", "authentication": "none"}),
    ("POST", "orders_api", {"action": "delete"}),
])
def test_a_user_without_admin_or_sc_admin_is_told_so_on_every_call(method, name, body):
    g = Gateway(admin=False)
    # splunkd hides the accounts from the role: reads find nothing, writes fail.
    g.fail_on["create"] = 404
    g.fail_on["update"] = 403
    g.fail_on["delete"] = 403
    status, payload = call(g, method, name, body)
    assert status == 403 and message(payload) == "Only the admin and sc_admin roles, or a role with the admin_all_objects capability, can see and change accounts."


def test_sc_admin_and_admin_all_objects_may_use_it():
    g = Gateway(admin=False)
    g.caller = lambda: {"roles": ["sc_admin"], "capabilities": []}
    assert _without_schema(call(g, "GET")) == (200, {"accounts": []})
    g.caller = lambda: {"roles": ["custom"], "capabilities": ["admin_all_objects"]}
    assert _without_schema(call(g, "GET")) == (200, {"accounts": []})


def test_a_caller_that_cannot_be_looked_up_gets_the_plain_answer():
    g = Gateway()
    g.fail_on["caller"] = 500
    assert call(g, "GET", "ghost")[0] == 404
    assert _without_schema(call(g, "GET")) == (200, {"accounts": []})


# ------------------------------------------------------------------ schema

def test_the_schema_covers_exactly_the_settings_and_secrets_the_types_use():
    schema = ac.account_schema()
    assert [t["id"] for t in schema["types"]] == ["none", "basic", "token", "login", "oauth", "google_service_account", "hmac"]
    for kind in schema["types"]:
        assert tuple(s["name"] for s in kind["settings"]) == auth.ACCOUNT_SETTINGS[kind["id"]]
        assert tuple(s["name"] for s in kind["secrets"]) == auth.TYPE_SECRETS[kind["id"]]
        assert kind["label"] and kind["help"]
    used = {s["name"] for kind in schema["types"] for s in kind["settings"]}
    assert used == set(auth.ACCOUNT_SETTING_NAMES)
    assert {s["name"] for kind in schema["types"] for s in kind["secrets"]} == set(auth.TYPE_SECRET_NAMES)


def test_every_entry_has_a_label_help_kind_and_limit_the_page_can_draw():
    for kind in ac.account_schema()["types"]:
        for setting in kind["settings"]:
            assert setting["label"] and len(setting["help"]) > 20
            assert setting["kind"] in ("text", "url", "header_name", "textarea", "pairs", "flag", "choice")
            assert isinstance(setting["max_length"], int) and 0 < setting["max_length"]
            assert isinstance(setting["required"], bool)
            if setting["kind"] == "choice":
                # What the select draws: [value, label] pairs, one of them the default.
                assert all(len(pair) == 2 and all(isinstance(t, str) and t for t in pair)
                           for pair in setting["choices"])
                assert setting["default"] in [pair[0] for pair in setting["choices"]]
        for secret in kind["secrets"]:
            assert secret["label"] and secret["help"] and isinstance(secret["required"], bool)
            assert secret["kind"] in ("password", "json_key") and secret["max_chars"] == ac.MAX_SECRET_CHARS


def _username_help(kind):
    types = {t["id"]: t for t in ac.account_schema()["types"]}
    return next(s for s in types[kind]["settings"] if s["name"] == "username")["help"]


def test_the_username_help_names_the_colon_rule_only_where_it_applies():
    # Basic joins the user name and password with a colon, so the endpoint refuses one that holds a colon;
    # a sign-in account sends it in a body, so its form must not talk about Basic (#363).
    assert _username_help("basic") == ("Required. The user name sent with the password. "
                                       "It must not hold a colon.")
    assert _username_help("login") == "Required. The user name sent with the password."
    for kind in ("basic", "login"):
        assert "Basic" not in _username_help(kind)
    # Each help matches what the save does: Basic refuses a colon, a sign-in account takes one.
    with pytest.raises(auth.core.SettingError):
        auth.parse_account({"authentication": "basic", "username": "a:b"})
    assert auth.parse_account({"authentication": "login", "username": "a:b",
                               "login_url": "https://auth.example.test/x"}).username == "a:b"


def test_the_rules_come_from_the_definitions_the_endpoint_checks_with():
    schema = ac.account_schema()
    assert schema["name_rule"] == ac.core.ACCOUNT_NAME_RULE and schema["name_max"] == 64
    import re
    assert re.fullmatch(schema["name_pattern"], "a" * 64) and not re.fullmatch(schema["name_pattern"], "a" * 65)
    assert not re.fullmatch(schema["name_pattern"], "_a") and schema["reserved_names"] == ["default"]
    assert re.fullmatch(schema["secret_name_pattern"], "api.key-1") and not re.fullmatch(schema["secret_name_pattern"], "a b")
    assert schema["max_named_secrets"] == ac.MAX_NAMED_SECRETS and schema["max_secret_chars"] == ac.MAX_SECRET_CHARS
    assert re.compile(schema["header_name_pattern"]).pattern == ac.core.HEADER_NAME.pattern
    by_name = {s["name"]: s for kind in schema["types"] for s in kind["settings"]}
    assert by_name["login_url"]["max_length"] == ac.core.MAX_URL_LENGTH
    assert by_name["login_body"]["max_length"] == ac.core.MAX_BODY_LENGTH
    assert by_name["username"]["max_length"] == auth.MAX_USERNAME_LENGTH
    assert by_name["auth_header"]["default"] == auth.DEFAULT_AUTH_HEADER
    assert by_name["authorize_expression"]["default"] == auth.DEFAULT_AUTHORIZE


VALID_RAW = {"username": "alice", "login_url": "https://auth.example.test/login",
             "login_body": "u=${username}&p=${password}", "authorize_expression": "Bearer ${token}",
             "auth_header": "Authorization",
             "scopes": "https://www.googleapis.com/auth/admin.directory.user.readonly"}


def test_each_required_flag_agrees_with_parse_account():
    for kind in ac.account_schema()["types"]:
        for setting in kind["settings"]:
            raw = dict(VALID_RAW, authentication=kind["id"])
            # A setting shown for one choice only is asked for with that choice made.
            for other, words in setting.get("when", {}).items():
                raw[other] = words[0]
            if raw.get("client_authentication") == "basic":
                raw["client_id"] = "cid-1"
            auth.parse_account(raw)  # the baseline is valid
            raw[setting["name"]] = ""
            try:
                auth.parse_account(raw)
                refused = False
            except ac.core.SettingError as exc:
                refused = setting["name"] in str(exc)
            assert refused == setting["required"], (kind["id"], setting["name"])


def test_the_password_is_required_where_the_endpoint_demands_it():
    types = {t["id"]: t for t in ac.account_schema()["types"]}
    assert types["basic"]["secrets"][0]["required"] is True
    assert types["login"]["secrets"][0]["required"] is False  # only when the body uses ${password}
    gateway = Gateway()
    status, payload = ac.handle_request("POST", None, json.dumps(
        {"action": "create", "name": "b", "authentication": "basic", "username": "u"}), gateway)
    assert status == 400 and "password is required" in payload["messages"][0]["text"]


def test_the_list_answer_carries_the_schema_empty_or_not_and_no_secret_value():
    gateway = Gateway()
    status, payload = ac.handle_request("GET", None, None, gateway)
    assert status == 200 and payload["accounts"] == [] and payload["schema"] == ac.account_schema()
    gateway.accounts["a"] = {"authentication": "basic", "username": "u"}
    gateway.secrets[("a", "password")] = PASSWORD
    status, payload = ac.handle_request("GET", None, None, gateway)
    assert payload["schema"] == ac.account_schema() and payload["accounts"][0]["password_set"] is True
    assert PASSWORD not in json.dumps(payload)
    status, payload = ac.handle_request("GET", "a", None, gateway)
    assert "schema" not in payload  # one account: the list answer carries it


# ------------------------------------------------- Google service account

import base64 as _base64  # noqa: E402

import restcollector_sa_testkeys as sa_keys  # noqa: E402

SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
KEY_TEXT = sa_keys.key_file_json(2048)
GOOGLE = {"name": "g", "authentication": "google_service_account", "scopes": SCOPE,
          "service_account_key": KEY_TEXT}


KEY_ID = sa_keys.key_file(2048)["private_key_id"]
OTHER_EMAIL = "rotated@example-project.iam.gserviceaccount.com"
OTHER_KEY_ID = "fedcba9876543210fedcba9876543210fedcba98"
OTHER_KEY = sa_keys.key_file_json(4096, client_email=OTHER_EMAIL, private_key_id=OTHER_KEY_ID)
KEEP = {"action": "update", "authentication": "google_service_account", "scopes": "a"}
IDENTITY_NAMES = ("service_account_email", "service_account_key_id")


def identity(mapping):
    """The (email, key ID) an answer or a conf stanza holds; None for one that is not there."""
    return tuple(mapping.get(name) for name in IDENTITY_NAMES)


def key_runs(text):
    """Every 16-character run of the key's private part (base64 body, JSON-escaped PEM)."""
    pem = sa_keys.pem(2048)
    body = "".join(pem.splitlines()[1:-1])
    return {text[i:i + 16] for text in (body, json.dumps(pem)) for i in range(0, len(text) - 16, 5)}


def test_create_google_stores_the_settings_and_the_key_whole_as_compact_json():
    g = Gateway()
    status, payload = create(g, **dict(GOOGLE, scopes=" a, b ", subject="boss@example.com"))
    assert status == 201
    assert payload == {"account": {
        "name": "g", "authentication": "google_service_account", "scopes": "a b",
        "subject": "boss@example.com", "service_account_key_set": True,
        "service_account_email": sa_keys.EMAIL, "service_account_key_id": KEY_ID,
        "secret_names": ["service_account_key"]}}
    assert set(g.accounts["g"]) == {"authentication", "scopes", "subject",
                                    "service_account_email", "service_account_key_id"}
    assert identity(g.accounts["g"]) == (sa_keys.EMAIL, KEY_ID)
    stored = g.secrets[("g", "service_account_key")]
    assert "\n" not in stored and stored.isascii() and json.loads(stored) == sa_keys.key_file(2048)
    for run in key_runs(KEY_TEXT):
        assert run not in json.dumps(g.accounts) and run not in json.dumps(payload)


def test_google_scopes_are_stored_with_single_spaces():
    g = Gateway()
    create(g, **dict(GOOGLE, scopes="a,\n  b   c"))
    # the conf value never holds a newline; the page and the run read the same normalised text
    assert "\n" not in g.accounts["g"]["scopes"]


BAD_KEY_REQUESTS = [
    ("not json", dict(service_account_key="{nope"), "service_account_key: is not valid JSON"),
    ("wrong type", dict(service_account_key=sa_keys.key_file_json(2048, type="authorized_user")),
     "service_account_key: is not a service account key file"),
    ("missing", dict(service_account_key=sa_keys.key_file_json(2048, client_email=None, token_uri=None)),
     "service_account_key: the key file has no client_email, token_uri"),
    ("http uri", dict(service_account_key=sa_keys.key_file_json(2048, token_uri="http://oauth2.googleapis.com/t")),
     "service_account_key: token_uri must be https://oauth2.googleapis.com/"),
    ("other host", dict(service_account_key=sa_keys.key_file_json(2048, token_uri="https://evil.example/t")),
     "other hosts are refused"),
    ("bad pem", dict(service_account_key=sa_keys.key_file_json(2048, private_key="x")),
     "service_account_key: private_key is not a usable RSA private key (2048 to 4096 bits, PEM)"),
    ("no scopes", dict(scopes="  "), "scopes: is required when authentication is google_service_account"),
    ("bad scope", dict(scopes='a"b'), "scopes:"),
    ("bad subject", dict(subject="not an email"), "subject: must be one email address"),
    ("no key", dict(service_account_key=None),
     "service_account_key is required for google_service_account: set it with the service_account_key field."),
    ("key in secrets", dict(secrets={"service_account_key": "x"}),
     "secrets.service_account_key is set with the service_account_key field, not in secrets."),
]


@pytest.mark.parametrize("label,more,words", BAD_KEY_REQUESTS, ids=[r[0] for r in BAD_KEY_REQUESTS])
def test_each_google_refusal_is_a_400_naming_the_field_and_stores_nothing(label, more, words):
    g = Gateway()
    body = dict(GOOGLE, **more)
    body = {k: v for k, v in body.items() if v is not None}
    status, payload = create(g, **body)
    assert status == 400 and words in message(payload)
    assert g.accounts == {} and g.secrets == {}
    for run in key_runs(KEY_TEXT):
        assert run not in json.dumps(payload)


def test_a_key_sent_to_another_type_is_refused():
    g = Gateway()
    status, payload = create(g, **dict(BASIC, service_account_key=KEY_TEXT))
    assert status == 400 and message(payload) == "service_account_key: a basic account does not use a service account key."
    assert g.accounts == {}


def test_a_password_sent_to_a_google_account_is_refused():
    status, payload = create(Gateway(), **dict(GOOGLE, password="a-password-1"))
    assert status == 400 and message(payload).startswith("password: a google_service_account account does not use a password")


def test_the_update_keeps_the_key_when_blank_and_replaces_it_when_given():
    g = Gateway()
    create(g, **GOOGLE)
    before = g.secrets[("g", "service_account_key")]
    status, payload = call(g, "POST", "g", {"action": "update", "authentication": "google_service_account",
                                            "scopes": "a b", "service_account_key": ""})
    assert status == 200 and g.secrets[("g", "service_account_key")] == before
    assert payload["account"]["service_account_key_set"] is True and payload["account"]["scopes"] == "a b"
    other = sa_keys.key_file_json(4096)
    status, _ = call(g, "POST", "g", {"action": "update", "authentication": "google_service_account",
                                      "scopes": "a", "service_account_key": other})
    assert status == 200 and json.loads(g.secrets[("g", "service_account_key")]) == sa_keys.key_file(4096)


def test_changing_the_type_away_deletes_the_key_and_a_new_type_needs_its_own_secret():
    g = Gateway()
    create(g, **GOOGLE)
    status, payload = call(g, "POST", "g", {"action": "update", "authentication": "basic", "username": "u",
                                            "password": PASSWORD})
    assert status == 200 and g.secrets == {("g", "password"): PASSWORD}
    assert payload["account"]["secret_names"] == ["password"]
    status, _ = call(g, "POST", "g", {"action": "update", "authentication": "google_service_account",
                                      "scopes": "a"})
    assert status == 400 and g.secrets == {("g", "password"): PASSWORD}


def test_a_named_secret_called_service_account_key_on_another_type_survives_a_save():
    g = Gateway()
    create(g, name="n", authentication="none")
    g.secrets[("n", "service_account_key")] = "the admins own value"
    g.secrets[("n", "password")] = "another value"
    status, payload = call(g, "POST", "n", {"action": "update", "authentication": "none"})
    assert status == 200 and g.secrets[("n", "service_account_key")] == "the admins own value"
    # a basic account keeps nothing of the old type: only the previous type's own secrets go
    create(g, name="b", authentication="basic", username="u", password=PASSWORD)
    g.secrets[("b", "service_account_key")] = "mine"
    status, _ = call(g, "POST", "b", {"action": "update", "authentication": "basic", "username": "u"})
    assert status == 200 and g.secrets[("b", "service_account_key")] == "mine"
    assert g.secrets[("b", "password")] == PASSWORD


def test_the_audit_and_every_answer_hold_no_key_material_on_create_update_and_refusal():
    g = Gateway()
    lines = []
    seen = []
    other = sa_keys.key_file_json(4096)
    steps = [("POST", None, dict(GOOGLE, action="create")), ("GET", None, None), ("GET", "g", None),
             ("POST", "g", {"action": "update", "authentication": "google_service_account", "scopes": "a",
                            "service_account_key": other}),
             ("POST", None, dict(GOOGLE, action="create", name="h", service_account_key=KEY_TEXT.replace("service_account", "x"))),
             ("POST", None, dict(GOOGLE, action="create", name="i", subject="\u00e9" + KEY_TEXT)),
             ("POST", "g", {"action": "delete"})]
    for method, name, body in steps:
        seen.append(json.dumps(call(g, method, name, body, log=lines.append)[1]))
    blob = "\n".join(seen + lines)
    body = "".join(sa_keys.pem(4096).splitlines()[1:-1])
    for run in key_runs(KEY_TEXT) | {body[i:i + 16] for i in range(0, 1500, 5)}:
        assert run not in blob
    assert "accounts endpoint: alice created account g (google_service_account; secrets set: service_account_key)" in lines


# ------------------------------------------ which service account and key are stored

def test_every_answer_names_the_service_account_and_key_that_are_stored():
    g = Gateway()
    create(g, **GOOGLE)
    assert identity(call(g, "GET", "g")[1]["account"]) == (sa_keys.EMAIL, KEY_ID)
    assert identity(call(g, "GET")[1]["accounts"][0]) == (sa_keys.EMAIL, KEY_ID)


def test_a_blank_key_keeps_the_recorded_identity_and_a_new_key_replaces_it():
    g = Gateway()
    create(g, **GOOGLE)
    status, payload = call(g, "POST", "g", dict(KEEP, service_account_key=""))
    assert status == 200 and identity(payload["account"]) == (sa_keys.EMAIL, KEY_ID)
    assert identity(g.accounts["g"]) == (sa_keys.EMAIL, KEY_ID)
    status, payload = call(g, "POST", "g", dict(KEEP, service_account_key=OTHER_KEY))
    assert status == 200 and identity(payload["account"]) == (OTHER_EMAIL, OTHER_KEY_ID)
    assert identity(g.accounts["g"]) == (OTHER_EMAIL, OTHER_KEY_ID)


@pytest.mark.parametrize("to", [{"authentication": "none"},
                                {"authentication": "basic", "username": "u", "password": PASSWORD}],
                         ids=["none", "basic"])
def test_a_change_of_type_removes_the_recorded_identity(to):
    g = Gateway()
    create(g, **GOOGLE)
    status, payload = call(g, "POST", "g", dict({"action": "update"}, **to))
    assert status == 200, message(payload)
    assert identity(payload["account"]) == (None, None)
    assert identity(g.accounts["g"]) == ("", "")


@pytest.mark.parametrize("key_id", [None, "", "a b", 5, "x" * 129], ids=["absent", "empty", "space", "number", "long"])
def test_a_key_file_with_no_usable_key_id_is_saved_with_the_email_alone(key_id):
    g = Gateway()
    status, payload = create(g, **dict(GOOGLE, service_account_key=sa_keys.key_file_json(2048, private_key_id=key_id)))
    assert status == 201, message(payload)
    assert identity(payload["account"]) == (sa_keys.EMAIL, "")
    assert identity(g.accounts["g"]) == (sa_keys.EMAIL, "")


def test_left_over_values_are_not_shown_for_a_key_that_was_never_parsed():
    # A named secret that happens to be called service_account_key, on a none account, then
    # changed to google with no key sent: nothing says which key that is.
    g = Gateway()
    create(g, name="n", authentication="none")
    g.accounts["n"].update(service_account_email="old@x.co", service_account_key_id="old")
    g.secrets[("n", "service_account_key")] = "the admins own value"
    status, payload = call(g, "POST", "n", KEEP)
    assert status == 200, message(payload)
    assert identity(payload["account"]) == ("", "") and identity(g.accounts["n"]) == ("", "")


def test_the_public_view_shows_an_identity_only_beside_a_stored_key():
    conf = {"authentication": "google_service_account", "service_account_email": "a@x.co",
            "service_account_key_id": "k1"}
    assert identity(ac.to_public("g", conf, {"service_account_key"})) == ("a@x.co", "k1")
    assert identity(ac.to_public("g", conf, set())) == ("", "")
    bare = {"authentication": "google_service_account"}
    assert identity(ac.to_public("g", bare, {"service_account_key"})) == ("", "")
    assert identity(ac.to_public("b", dict(conf, authentication="basic"), {"password"})) == (None, None)


@pytest.mark.parametrize("field", IDENTITY_NAMES)
@pytest.mark.parametrize("value", ["forged@x.co", ""], ids=["value", "blank"])
def test_a_request_can_never_name_the_identity(field, value):
    words = "%s is written by the endpoint from the key file and cannot be sent; leave it out." % field
    g = Gateway()
    status, payload = create(g, **dict(GOOGLE, **{field: value}))
    assert (status, message(payload)) == (400, words)
    status, payload = create(g, **dict(BASIC, **{field: value}))
    assert (status, message(payload)) == (400, words)
    assert g.accounts == {} and g.secrets == {}
    create(g, **GOOGLE)
    before = dict(g.accounts["g"])
    status, payload = call(g, "POST", "g", dict(KEEP, **{field: value}))
    assert (status, message(payload)) == (400, words) and g.accounts["g"] == before


def test_a_key_that_cannot_be_saved_leaves_the_identity_unrecorded_never_wrong():
    g = Gateway()
    create(g, **GOOGLE)
    old = g.secrets[("g", "service_account_key")]
    g.fail_on["write_secret"] = 500
    status, payload = call(g, "POST", "g", dict(KEEP, service_account_key=OTHER_KEY))
    assert status == 503 and g.secrets[("g", "service_account_key")] == old
    assert identity(g.accounts["g"]) == ("", "")
    del g.fail_on["write_secret"]
    assert identity(call(g, "GET", "g")[1]["account"]) == ("", "")


def test_an_identity_that_cannot_be_recorded_says_so_and_how_to_record_it():
    g = Gateway()
    create(g, **GOOGLE)
    original, seen = g.update, []

    def second_update_fails(name, settings):
        seen.append(settings)
        if len(seen) == 2:
            raise auth.AccountStoreError(500)
        original(name, settings)
    g.update = second_update_fails
    lines = []
    status, payload = call(g, "POST", "g", dict(KEEP, service_account_key=OTHER_KEY), log=lines.append)
    assert status == 503
    assert message(payload) == (
        "The settings and secrets of g were saved, but which service account and key are now stored "
        "could not be recorded (HTTP 500). Paste or choose the key file again and save to record it.")
    assert json.loads(g.secrets[("g", "service_account_key")])["client_email"] == OTHER_EMAIL
    assert identity(g.accounts["g"]) == ("", "")
    assert lines == ["accounts endpoint: alice changed account g (google_service_account; "
                     "service_account_key set) but could not record which key is stored: the store "
                     "answered HTTP 500"]


def test_a_new_account_whose_key_cannot_be_saved_leaves_no_identity_behind():
    g = Gateway()
    g.fail_on["write_secret"] = 500
    status, _ = create(g, **GOOGLE)
    assert status == 503 and g.accounts == {}


def test_a_key_changed_directly_in_the_store_does_not_change_the_recorded_identity():
    # Listing and reading accounts never reads a secret to work out which key it is.
    g = Gateway()
    create(g, **GOOGLE)
    g.secrets[("g", "service_account_key")] = OTHER_KEY
    assert identity(call(g, "GET", "g")[1]["account"]) == (sa_keys.EMAIL, KEY_ID)


def test_a_roll_back_that_fails_too_leaves_no_identity_beside_a_left_over_key():
    g = Gateway()
    g.secrets[("g", "service_account_key")] = OTHER_KEY  # left by an account removed by hand
    g.fail_on["write_secret"] = 500
    g.fail_on["delete"] = 500
    status, _ = create(g, **GOOGLE)
    assert status == 503 and "g" in g.accounts
    assert identity(call(g, "GET", "g")[1]["account"]) == ("", "")


def test_a_new_account_whose_identity_cannot_be_recorded_is_created_without_it():
    g = Gateway()
    g.fail_on["update"] = 500
    lines = []
    status, payload = create(g, log=lines.append, **GOOGLE)
    assert status == 201, message(payload)
    assert identity(payload["account"]) == ("", "") and payload["account"]["service_account_key_set"] is True
    assert ("g", "service_account_key") in g.secrets
    assert lines == [
        "accounts endpoint: alice could not record which key account g holds: the store answered HTTP 500",
        "accounts endpoint: alice created account g (google_service_account; secrets set: service_account_key)"]
