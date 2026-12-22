"""Live tests of the refusal of ``${secret:service_account_key}`` in a collector of a Google
service account: when it is saved (Data inputs, the collectors endpoint, a test run) and when a
collector saved earlier runs. The URLs are on the ``.invalid`` domain, which never resolves, and the
refusal comes before any request. The account's key is generated for the tests and is not real.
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


@pytest.mark.parametrize("setting,settings", [
    ("collect_params", {"collect_url": URL, "collect_params": pair("k", USE)}),
    ("discover_headers", {"collect_url": URL + "/${id}", "discover_type": "http_request",
                          "discover_url": URL, "discover_headers": pair("X-K", USE)}),
], ids=["collect", "discover"])
def test_a_template_that_reads_the_key_is_refused_at_every_save(account, sandbox, target, splunk,
                                                                scheme_registered, setting, settings):
    name, _ = account.create(**google())
    settings = dict(settings, account=name, index=target.test_index, interval="3600")
    expected = "%s: %s" % (setting, REFUSED)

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


def test_a_collector_saved_before_its_account_became_a_google_one_fails_its_run_naming_the_setting(
        account, collector, collector_log):
    name, _ = account.create(authentication="none")
    made = collector(collect_url=URL, collect_params=pair("k", USE), account=name, interval="60")
    account.update(name, **google())
    expected = "collect_params: " + REFUSED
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
