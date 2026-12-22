"""Live tests of restcollector's accounts endpoint on the dev Splunk.

An account is a stanza of ``restcollector_accounts.conf`` plus entries of
storage/passwords in the realm ``restcollector_account_<name>``. These tests use the
app's own endpoint, /services/restcollector/accounts, as the admin and as a user without
the role, and check on splunkd itself what was stored. Every test deletes what it made
(see the ``account`` fixture) and fails when anything is left.

Every call's answer text is searched for the secret values the test sent: a secret is
write-only.
"""
import json

import pytest

import restcollector_sa_testkeys as sa_keys
from splk.rest import SplunkError

ENDPOINT = "/services/restcollector/accounts"
PASSWORD = "Pw-live-7391-xQ"
APIKEY = "key-live-5512-zT"
SECRETS = (PASSWORD, APIKEY, "rotated-Pw-8842-kL")


def refused(call):
    """``(status, text)`` of the endpoint's refusal; fails when the call succeeded."""
    with pytest.raises(SplunkError) as info:
        call()
    body = info.value.body or ""
    try:
        text = json.loads(body)["messages"][0]["text"]
    except (ValueError, KeyError, IndexError, TypeError):
        text = body
    return info.value.status, text


def seen(answer):
    """The answer as one text, to search for a value that must not be in it."""
    text = json.dumps(answer)
    for value in SECRETS:
        assert value not in text, "a secret value is in an answer"
    return text


def conf_of(splunk, name):
    return splunk.request("GET", "/servicesNS/nobody/restcollector/configs/conf-restcollector_accounts/%s" % name)


@pytest.fixture
def secret_names(splunk):
    def read(name):
        answer = splunk.request("GET", "/servicesNS/nobody/restcollector/storage/passwords", {"count": 0})
        return sorted(e["content"]["username"] for e in answer.get("entry", [])
                      if e["content"].get("realm") == "restcollector_account_" + name)
    return read


# ------------------------------------------------------------------ the calls

def test_an_account_is_created_read_listed_changed_and_deleted_and_no_secret_is_ever_returned(
        account, splunk, secret_names):
    name, created = account.create(authentication="basic", username="reporting", password=PASSWORD)
    assert created == {"account": {"name": name, "authentication": "basic", "username": "reporting",
                                   "password_set": True, "secret_names": ["password"]}}
    seen(created)
    # splunkd holds the settings in conf and the password only in storage/passwords.
    content = conf_of(splunk, name)["entry"][0]["content"]
    assert content["authentication"] == "basic" and content["username"] == "reporting"
    assert PASSWORD not in json.dumps(conf_of(splunk, name))
    assert secret_names(name) == ["password"]

    one = account.get(name)
    assert one == {"account": created["account"]}
    listed = splunk.request("GET", ENDPOINT)
    seen(listed)
    assert name in [a["name"] for a in listed["accounts"]]
    assert [a["name"] for a in listed["accounts"]] == sorted(a["name"] for a in listed["accounts"])

    # A blank password keeps the stored one; a new one replaces it.
    kept = account.update(name, authentication="basic", username="other", password="")
    assert kept["account"]["username"] == "other" and kept["account"]["password_set"] is True
    replaced = account.update(name, authentication="basic", username="other", password=SECRETS[2])
    seen(replaced)
    assert replaced["account"]["password_set"] is True and secret_names(name) == ["password"]

    # Changing the type to none deletes the password and clears the settings of basic.
    none = account.update(name, authentication="none")
    assert none["account"] == {"name": name, "authentication": "none", "secret_names": []}
    assert secret_names(name) == []
    assert not conf_of(splunk, name)["entry"][0]["content"].get("username")

    assert account.delete(name) == {"deleted": name}
    status, text = refused(lambda: account.get(name))
    assert status == 404 and text == "No account named %s. Create it first, or check the name." % name


def test_named_secrets_are_set_kept_and_deleted_and_reported_by_name_only(account, splunk, secret_names):
    name, created = account.create(authentication="none", secrets={"apikey": APIKEY, "second": "second-value-1"})
    assert created["account"]["secret_names"] == ["apikey", "second"]
    seen(created)
    changed = account.update(name, authentication="none",
                             secrets={"apikey": "", "second": None, "third": "third-value-3"})
    assert changed["account"]["secret_names"] == ["apikey", "third"]
    assert secret_names(name) == ["apikey", "third"]
    status, text = refused(lambda: account.update(name, authentication="none", secrets={"password": "x-12345"}))
    assert status == 400 and "password field" in text


def test_the_list_answer_is_an_accounts_list_and_never_an_error(splunk):
    """Whatever else is on the box (an empty list included), GET answers {"accounts": [...]}."""
    answer = splunk.request("GET", ENDPOINT)
    assert sorted(answer) == ["accounts", "schema"] and isinstance(answer["accounts"], list)


def test_an_account_is_reachable_by_name_under_both_splunkd_paths(splunk, account):
    """/services/restcollector/accounts/<name> and the app's own namespace path give one answer, so
    the path after the match reaches the handler as the account's name."""
    name, _ = account.create(authentication="none")
    one = splunk.request("GET", "%s/%s" % (ENDPOINT, name))
    through_namespace = splunk.request(
        "GET", "/servicesNS/nobody/restcollector/restcollector/accounts/%s" % name)
    assert one == through_namespace and one["account"]["name"] == name


# ---------------------------------------------------------------- refusals

BIG = "x" * 8193
GOOGLE_SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"
GOOGLE_BODY = {"authentication": "google_service_account", "scopes": GOOGLE_SCOPE,
               "service_account_key": sa_keys.key_file_json(2048)}


REFUSALS = [
    ("a bad name", {"name": "a b", "authentication": "none"}, 400, "name: must be 1 to 64 letters"),
    ("a name that is too long", {"name": "a" * 65, "authentication": "none"}, 400, "name: must be 1 to 64"),
    ("the reserved name", {"name": "Default", "authentication": "none"}, 400, "name: cannot be named default"),
    ("an unknown key", {"name": "splktest_x", "bogus": "1"}, 400, "bogus is not a setting of an account"),
    ("an unknown type", {"authentication": "sideways"}, 400, "authentication: must be one of none, basic, token, login, oauth, google_service_account"),
    ("basic without a user", {"authentication": "basic", "password": PASSWORD}, 400, "username: is required"),
    ("basic without a password", {"authentication": "basic", "username": "u"}, 400,
     "password is required for basic"),
    ("a password a none account cannot use", {"authentication": "none", "password": PASSWORD}, 400,
     "does not use a password"),
    ("login over http", {"authentication": "login", "username": "u", "password": PASSWORD,
                         "login_url": "http://example.invalid/login"}, 400, "login_url: must start with https://"),
    ("both token settings", {"authentication": "login", "username": "u", "password": PASSWORD,
                             "login_url": "https://example.invalid/login", "token_attribute": "a",
                             "token_from_header": "X-T"}, 400, "token_attribute: cannot be set together"),
    ("a time filter on text in the sign-in body", {"authentication": "login", "username": "u",
                                                   "password": PASSWORD, "login_url": "https://example.invalid/l",
                                                   "login_body": "a=${'abc'|iso8601}"}, 400,
     "login_body: position 11: iso8601 needs a time"),
    ("a secret over 8192 characters", {"authentication": "none", "secrets": {"k": BIG}}, 400, "at most 8192"),
    ("a password over 8192 characters", {"authentication": "basic", "username": "u", "password": BIG}, 400,
     "at most 8192"),
    ("21 named secrets", {"authentication": "none", "secrets": {"k%d" % n: "value-%d" % n for n in range(21)}},
     400, "at most 20"),
    ("a type secret in secrets", {"authentication": "none", "secrets": {"password": "x-12345"}}, 400,
     "password field"),
    ("a service account key that is not JSON", dict(GOOGLE_BODY, service_account_key="{nope"), 400,
     "service_account_key: is not valid JSON"),
    ("a key file of another type", dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(2048, type="x")), 400,
     "is not a service account key file"),
    ("a key file with no token_uri", dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(2048, token_uri=None)),
     400, "the key file has no token_uri"),
    ("a token_uri over http", dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(
        2048, token_uri="http://oauth2.googleapis.com/token")), 400, "token_uri must be https://oauth2.googleapis.com/"),
    ("a token_uri on another host", dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(
        2048, token_uri="https://example.invalid/token")), 400, "other hosts are refused"),
    ("a private key that is not a PEM key", dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(
        2048, private_key="-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")), 400,
     "private_key is not a usable RSA private key (2048 to 4096 bits, PEM)"),
    ("google scopes missing", dict(GOOGLE_BODY, scopes=""), 400, "scopes: is required"),
    ("a subject that is not an email", dict(GOOGLE_BODY, subject="not an email"), 400, "subject: must be one email"),
    ("google without a key", {"authentication": "google_service_account", "scopes": "a"}, 400,
     "service_account_key is required for google_service_account"),
    ("a key on a basic account", {"authentication": "basic", "username": "u", "password": PASSWORD,
                                  "service_account_key": sa_keys.key_file_json(2048)}, 400,
     "a basic account does not use a service account key"),
    ("the key in secrets", {"authentication": "none", "secrets": {"service_account_key": "x-12345"}}, 400,
     "service_account_key field"),
    ("a surrogate in a setting", {"authentication": "basic", "username": "caf\ud800", "password": PASSWORD}, 400,
     "username holds a character that cannot be stored"),
    ("a NUL in a secret", {"authentication": "none", "secrets": {"k": "a\x00b"}}, 400, "cannot be stored"),
    ("a setting that is not text", {"authentication": "basic", "username": ["u"], "password": PASSWORD}, 400,
     "username must be text"),
    ("a service account email named by the caller", dict(GOOGLE_BODY, service_account_email="forged@x.co"), 400,
     "service_account_email is written by the endpoint from the key file and cannot be sent; leave it out."),
    ("a key ID named by the caller", {"authentication": "none", "service_account_key_id": ""}, 400,
     "service_account_key_id is written by the endpoint from the key file and cannot be sent; leave it out."),
]


@pytest.mark.parametrize("label,body,status,words", REFUSALS, ids=[row[0] for row in REFUSALS])
def test_a_bad_request_is_refused_naming_the_field_and_nothing_is_stored(
        label, body, status, words, account, splunk, secret_names):
    body = dict(body)
    body.setdefault("name", "splktest_refused")
    name = body["name"]
    code, text = refused(lambda: account.create(**body))
    assert (code, words in text) == (status, True), text
    assert "caf" not in text and PASSWORD not in text
    assert "MIIE" not in text and "BEGIN" not in text
    # nothing was kept: no stanza, no secret
    assert name in ("a b", "Default") or secret_names(name) == []
    code, _ = refused(lambda: splunk.request("GET", "%s/%s" % (ENDPOINT, "splktest_refused")))
    assert code in (404, 400)


def test_a_name_equal_to_an_existing_one_ignoring_case_is_refused(account):
    name, _ = account.create(authentication="none")
    status, text = refused(lambda: account.create(name=name.upper(), authentication="none"))
    assert status == 409 and "already exists" in text


def test_the_body_cap_and_a_malformed_body_are_refused(splunk):
    status, text = refused(lambda: splunk.request("POST", ENDPOINT, json_body={
        "action": "create", "name": "splktest_big", "authentication": "none",
        "secrets": {"k": "x" * (300 * 1024)}}))
    assert status == 413, text
    status, text = refused(lambda: splunk.request("POST", ENDPOINT, json_body={"action": "rename"}))
    assert status == 400 and "action must be create, update or delete" in text
    status, text = refused(lambda: splunk.request("POST", ENDPOINT + "/splktest_x", json_body={"action": "create"}))
    assert status == 400 and "Post create to /accounts" in text


def test_an_account_cannot_be_renamed(account):
    name, _ = account.create(authentication="none")
    status, text = refused(lambda: account.client.request(
        "POST", "%s/%s" % (ENDPOINT, name),
        json_body={"action": "update", "name": "renamed", "authentication": "none"}))
    assert status == 400 and "cannot be renamed" in text


# ------------------------------------------------------------------ who may

def test_a_user_without_admin_or_sc_admin_is_refused_on_every_call(splunk, sandbox, account):
    name, _ = account.create(authentication="none", secrets={"apikey": APIKEY})
    user, password = sandbox.create_user(roles=["user"], label="rc_plain")
    client = splunk.as_user(user, password)
    calls = [
        lambda: client.request("GET", ENDPOINT),
        lambda: client.request("GET", "%s/%s" % (ENDPOINT, name)),
        lambda: client.request("POST", ENDPOINT, json_body={"action": "create", "name": "splktest_nope",
                                                            "authentication": "none"}),
        lambda: client.request("POST", "%s/%s" % (ENDPOINT, name),
                               json_body={"action": "update", "authentication": "none"}),
        lambda: client.request("POST", "%s/%s" % (ENDPOINT, name), json_body={"action": "delete"}),
    ]
    for call in calls:
        status, text = refused(call)
        assert status == 403 and text == "Only the admin and sc_admin roles, or a role with the admin_all_objects capability, can see and change accounts.", (status, text)
        assert APIKEY not in text
    # nothing was changed
    assert account.get(name)["account"]["secret_names"] == ["apikey"]
    status, _ = refused(lambda: splunk.request("GET", "%s/%s" % (ENDPOINT, "splktest_nope")))
    assert status == 404


def test_no_session_is_refused(target):
    import urllib.error
    import urllib.request
    import ssl
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(target.base_url + ENDPOINT + "?output_mode=json")
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request, context=context, timeout=30)
    assert info.value.code == 401


# --------------------------------------------------------- in use by a collector

def test_an_account_in_use_is_not_deleted_and_the_collectors_are_named_disabled_ones_included(
        account, collector, sandbox, splunk, secret_names):
    name, _ = account.create(authentication="basic", username="u", password=PASSWORD)
    running = collector(collect_url="https://example.invalid/x", account=name)
    stopped = collector(collect_url="https://example.invalid/y", account=name)
    sandbox.disable_modinput("restcollector", stopped.stanza)
    status, text = refused(lambda: account.delete(name))
    assert status == 409
    assert text == ("The account %s is used by 2 collectors: %s. Change their account or delete them first."
                    % (name, ", ".join(sorted([running.stanza, stopped.stanza]))))
    with pytest.raises(SplunkError) as info:
        account.delete(name)
    assert json.loads(info.value.body)["collectors"] == sorted([running.stanza, stopped.stanza])
    assert secret_names(name) == ["password"] and account.get(name)["account"]["name"] == name
    sandbox.delete_modinput("restcollector", running.stanza)
    sandbox.delete_modinput("restcollector", stopped.stanza)
    assert account.delete(name) == {"deleted": name}
    assert secret_names(name) == []


# ------------------------------------------------- Google service account

def key_runs():
    """Every 16-character run of the test key's private part: none may be in an answer."""
    pem = sa_keys.pem(2048)
    body = "".join(pem.splitlines()[1:-1])
    return {text[i:i + 16] for text in (body, json.dumps(pem)[1:-1]) for i in range(0, len(text) - 16, 5)}


def no_key_in(answer):
    text = json.dumps(answer)
    for run in key_runs():
        assert run not in text, "key material is in an answer"
    return text


KEY_ID = sa_keys.key_file(2048)["private_key_id"]
OTHER_EMAIL = "rotated@example-project.iam.gserviceaccount.com"
OTHER_KEY_ID = "fedcba9876543210fedcba9876543210fedcba98"
OTHER_KEY = sa_keys.key_file_json(4096, client_email=OTHER_EMAIL, private_key_id=OTHER_KEY_ID)


def identity(content):
    """The (email, key ID) an answer or a conf stanza holds; None for one that is not there."""
    return content.get("service_account_email"), content.get("service_account_key_id")


def stored_identity(splunk, name):
    # splunkd answers a blank value as "" or leaves it null.
    return tuple(value or "" for value in identity(conf_of(splunk, name)["entry"][0]["content"]))


def test_a_google_account_saves_and_its_key_is_never_readable_back(account, splunk, secret_names):
    name, created = account.create(**dict(GOOGLE_BODY, subject="boss@example.com"))
    assert created["account"]["authentication"] == "google_service_account"
    assert created["account"]["scopes"] == GOOGLE_SCOPE and created["account"]["subject"] == "boss@example.com"
    assert created["account"]["service_account_key_set"] is True
    assert created["account"]["secret_names"] == ["service_account_key"]
    # Which account and key were stored: from the key file, in the answers and in conf.
    assert identity(created["account"]) == (sa_keys.EMAIL, KEY_ID)
    assert stored_identity(splunk, name) == (sa_keys.EMAIL, KEY_ID)
    assert identity(account.get(name)["account"]) == (sa_keys.EMAIL, KEY_ID)
    listed_one = [a for a in splunk.request("GET", ENDPOINT)["accounts"] if a["name"] == name]
    assert identity(listed_one[0]) == (sa_keys.EMAIL, KEY_ID)
    no_key_in(created)
    # The conf holds the settings, never the key; the key is a secret of the account's realm.
    content = conf_of(splunk, name)["entry"][0]["content"]
    assert content["authentication"] == "google_service_account" and content["scopes"] == GOOGLE_SCOPE
    no_key_in(conf_of(splunk, name))
    assert secret_names(name) == ["service_account_key"]
    # No answer of the endpoint holds it.
    no_key_in(account.get(name))
    listed = splunk.request("GET", ENDPOINT)
    no_key_in(listed)
    schema = {t["id"]: t for t in listed["schema"]["types"]}["google_service_account"]
    assert [s["name"] for s in schema["settings"]] == ["scopes", "subject"]
    assert schema["secrets"][0]["name"] == "service_account_key" and schema["secrets"][0]["kind"] == "json_key"


def test_a_blank_key_is_kept_a_new_one_replaces_it_and_another_type_deletes_it(account, splunk, secret_names):
    name, _ = account.create(**GOOGLE_BODY)
    kept = account.update(name, authentication="google_service_account", scopes="a b", service_account_key="")
    assert kept["account"]["scopes"] == "a b" and kept["account"]["service_account_key_set"] is True
    assert identity(kept["account"]) == (sa_keys.EMAIL, KEY_ID)
    assert stored_identity(splunk, name) == (sa_keys.EMAIL, KEY_ID)
    replaced = account.update(name, authentication="google_service_account", scopes="a",
                              service_account_key=OTHER_KEY)
    assert identity(replaced["account"]) == (OTHER_EMAIL, OTHER_KEY_ID)
    assert stored_identity(splunk, name) == (OTHER_EMAIL, OTHER_KEY_ID)
    no_key_in(replaced)
    assert secret_names(name) == ["service_account_key"]
    basic = account.update(name, authentication="basic", username="u", password=PASSWORD)
    assert basic["account"]["secret_names"] == ["password"] and "service_account_key_set" not in basic["account"]
    assert secret_names(name) == ["password"]
    assert not conf_of(splunk, name)["entry"][0]["content"].get("scopes")
    assert identity(basic["account"]) == (None, None) and stored_identity(splunk, name) == ("", "")


def test_a_key_stored_before_its_identity_was_recorded_is_recorded_when_it_is_saved_again(account, splunk):
    name, _ = account.create(**GOOGLE_BODY)
    # As a key saved by an earlier version of the app left the stanza. Written where the app
    # writes it: sandbox.update would post to the creator's own namespace, which the app never reads.
    splunk.request("POST", account.conf_path(name), {"service_account_email": "", "service_account_key_id": ""})
    old = account.get(name)["account"]
    assert old["service_account_key_set"] is True and identity(old) == ("", "")
    # A save without the key file does not record it: nothing reads the stored secret for this.
    kept = account.update(name, authentication="google_service_account", scopes=GOOGLE_SCOPE)
    assert identity(kept["account"]) == ("", "")
    saved = account.update(name, **GOOGLE_BODY)
    assert identity(saved["account"]) == (sa_keys.EMAIL, KEY_ID)
    assert identity(account.get(name)["account"]) == (sa_keys.EMAIL, KEY_ID)


def test_a_key_file_with_no_key_id_is_saved_with_the_email_alone(account, splunk):
    name, created = account.create(**dict(GOOGLE_BODY, service_account_key=sa_keys.key_file_json(
        2048, private_key_id=None)))
    assert identity(created["account"]) == (sa_keys.EMAIL, "")
    assert stored_identity(splunk, name) == (sa_keys.EMAIL, "")


def test_a_named_secret_called_service_account_key_on_another_type_survives_a_save(account, sandbox, secret_names):
    name, _ = account.create(authentication="none")
    sandbox.create_secret("restcollector", "restcollector_account_" + name, "service_account_key", "mine-1234567")
    account.update(name, authentication="none")
    assert secret_names(name) == ["service_account_key"]
