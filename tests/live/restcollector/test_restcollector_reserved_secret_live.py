"""Live tests of the refusal of a secret an account's type keeps to itself (``client_secret``,
``refresh_token``, ``hmac_key``, ``api_token``, ``service_account_key``) in a collector: when it is
saved (Data inputs, the collectors endpoint, a test run) and when a collector saved earlier runs.
The URLs are on the ``.invalid`` domain, which never resolves, and the refusal comes before any
request. The secrets are made up, and the service account key is generated for the tests.
"""
import json
import time

import pytest

import restcollector_sa_testkeys as sa_keys
from conftest import secret_path
from splk.rest import SplunkError
from splk.sandbox import modinput_name, new_name

APP = "restcollector"
SCHEME = "restcollector"
URL = "https://example.invalid/x"
REFUSED = ("the secret service_account_key of a Google service account signs the token request only; "
           "it cannot be used in a template")
USE = "${secret:service_account_key}"


def pair(name, value):
    return json.dumps([{"name": name, "value": value}])


def google():
    return {"authentication": "google_service_account",
            "scopes": "https://www.googleapis.com/auth/admin.directory.user.readonly",
            "service_account_key": sa_keys.key_file_json(2048)}


def oauth():
    return {"authentication": "oauth", "login_url": "https://idp.example.invalid/token",
            "client_secret": "splktest-not-a-secret"}


def hmac_account():
    return {"authentication": "hmac", "hmac_key": "splktest-not-a-key"}


def token_account():
    return {"authentication": "token", "api_token": "splktest-not-a-token"}


OAUTH_REFUSED = ("the secret %s of an OAuth account is sent with the token request only; it cannot "
                 "be used in a template")


def reads(secret):
    return {"collect_url": URL, "collect_params": pair("k", "${secret:%s}" % secret)}


@pytest.mark.parametrize("make,setting,settings,words", [
    (google, "collect_params", {"collect_url": URL, "collect_params": pair("k", USE)}, REFUSED),
    (google, "discover_headers", {"collect_url": URL + "/${id}", "discover_type": "http_request",
                                  "discover_url": URL, "discover_headers": pair("X-K", USE)}, REFUSED),
    (oauth, "collect_params", reads("client_secret"), OAUTH_REFUSED % "client_secret"),
    (oauth, "collect_params", reads("refresh_token"), OAUTH_REFUSED % "refresh_token"),
    (hmac_account, "collect_params", reads("hmac_key"),
     "the secret hmac_key of an HMAC account signs requests only; it cannot be used in a template"),
    (token_account, "collect_params", reads("api_token"),
     "the secret api_token of a token account cannot be used as ${secret:api_token}; use ${token}"),
], ids=["google collect", "google discover", "client_secret", "refresh_token", "hmac_key",
        "api_token"])
def test_a_template_that_reads_the_accounts_own_secret_is_refused_at_every_save(
        account, sandbox, target, splunk, scheme_registered, make, setting, settings, words):
    name, _ = account.create(**make())
    settings = dict(settings, account=name, index=target.test_index, interval="3600")
    expected = "%s: %s" % (setting, words)

    # Settings > Data inputs.
    with pytest.raises(SplunkError) as info:
        sandbox.create_modinput(APP, SCHEME, label="bad", **settings)
    assert expected in (info.value.body or ""), info.value.body

    # The Inputs page's form. Tracked first, so that a collector wrongly created is still removed.
    collector = new_name("rcform")
    sandbox.track("modinput", modinput_name(APP, collector))
    with pytest.raises(SplunkError) as info:
        splunk.request("POST", "/services/restcollector/collectors",
                       json_body={"action": "create", "name": collector, "settings": settings})
    assert info.value.status == 400
    assert json.loads(info.value.body)["messages"][0]["text"] == expected

    # A test run of what the form holds.
    with pytest.raises(SplunkError) as info:
        splunk.request("POST", "/services/restcollector/testrun", json_body={"settings": settings})
    assert info.value.status == 400 and expected in info.value.body, info.value.body

    found = splunk.request("GET", "/servicesNS/-/-/data/inputs/%s" % SCHEME, {"count": 0})
    assert [e["name"] for e in found.get("entry", []) if e["name"].startswith("splktest_")] == []


@pytest.mark.parametrize("make,secret,words", [
    (google, "service_account_key", REFUSED),
    (oauth, "client_secret", OAUTH_REFUSED % "client_secret"),
], ids=["google", "oauth"])
def test_a_collector_saved_before_its_account_changed_type_fails_its_run_naming_the_setting(
        account, collector, collector_log, make, secret, words):
    name, _ = account.create(authentication="none")
    made = collector(account=name, interval="60", **reads(secret))
    account.update(name, **make())
    expected = "collect_params: " + words
    deadline = time.time() + 300
    lines = []
    while time.time() < deadline:
        lines = collector_log(made)
        if any(expected in line for line in lines):
            break
        time.sleep(5)
    assert any(expected in line for line in lines), "\n".join(lines)


def test_splunk_finds_a_secret_by_its_exact_name_only(sandbox, splunk):
    """The refusal compares the name exactly, which holds only while splunkd does too: were
    ``${secret:SERVICE_ACCOUNT_KEY}`` to find the key, it would be sent to the API."""
    owner = new_name("acct")
    sandbox.create_secret(APP, "restcollector_account_" + owner, "service_account_key", "not-a-key-1234")
    answer = splunk.request("GET", secret_path(owner, "service_account_key"))
    assert answer["entry"][0]["content"]["username"] == "service_account_key"
    for other in ("SERVICE_ACCOUNT_KEY", "Service_Account_Key"):
        with pytest.raises(SplunkError) as info:
            splunk.request("GET", secret_path(owner, other))
        assert info.value.status == 404
