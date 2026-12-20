"""Live tests of restcollector's collectors endpoint (the Inputs page) and settings endpoint
(the Logging tab) on the dev Splunk.

A collector is a ``restcollector://`` input. The tests use the app's own endpoints as the admin and
as a user without the role, and check on splunkd itself what was changed. Collectors are
sandbox (``splktest_``) objects, deleted at cleanup, and so is every clone (tracked straight after
the call). No test changes the log level: it is a shipped setting the sandbox cannot restore.
"""
import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/restcollector/collectors"
SETTINGS = "/services/restcollector/settings"
FORBIDDEN = ("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add, "
             "change or delete collectors.")
MARKER = "apikey-live-7714-qZ"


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


def listed(splunk, name):
    """The endpoint's row for ``name`` (or None) and the whole answer's text."""
    answer = splunk.request("GET", ENDPOINT)
    rows = [r for r in answer["collectors"] if r["name"] == name]
    return (rows[0] if rows else None), json.dumps(answer)


def post(client, action, name):
    return client.request("POST", ENDPOINT, json_body={"action": action, "name": name})


def entity(splunk, name):
    """splunkd's own view of one input (the content), or None."""
    path = "/servicesNS/-/-/data/inputs/restcollector/%s" % urllib.parse.quote(name, safe="")
    try:
        return splunk.request("GET", path)["entry"][0]
    except SplunkError as exc:
        if exc.status == 404:
            return None
        raise


@pytest.fixture
def clone_of(splunk, sandbox):
    """``clone(name)`` posts a clone and tracks the copy straight away, so cleanup removes it
    whatever the test then asserts."""
    from splk.sandbox import modinput_name

    def clone(name, expect_created=True):
        answer = post(splunk, "clone", name)
        sandbox.track("modinput", modinput_name("restcollector", answer["collector"]["name"]))
        return answer
    return clone


# --------------------------------------------------------------------- list

def test_the_list_shows_a_collector_with_its_host_only_and_never_a_query_value(collector, splunk):
    c = collector(collect_url="https://api.example.invalid/v1/items?apikey=%s" % MARKER, interval="3600",
                  account="", sourcetype="splktest_rc")
    row, text = listed(splunk, c.stanza)
    assert row["host"] == "api.example.invalid" and row["interval"] == 3600
    assert row["app"] == "restcollector" and row["enabled"] is True and row["sourcetype"] == "splktest_rc"
    assert row["account"] == "" and row["index"]
    assert MARKER not in text and "/v1/items" not in text
    answer = splunk.request("GET", ENDPOINT)
    assert answer["can_edit"] is True
    names = [r["name"] for r in answer["collectors"]]
    assert names == sorted(names, key=lambda n: (n.lower(), n))


def test_a_collector_that_is_disabled_is_listed_as_not_enabled(collector, sandbox, splunk):
    c = collector(collect_url="https://api.example.invalid/x")
    sandbox.disable_modinput("restcollector", c.stanza)
    assert listed(splunk, c.stanza)[0]["enabled"] is False


# ----------------------------------------------------------- enable / disable

def test_disable_and_enable_change_the_input_on_splunkd_and_answer_with_the_row(collector, splunk):
    c = collector(collect_url="https://api.example.invalid/x")
    answer = post(splunk, "disable", c.stanza)
    assert answer["collector"]["name"] == c.stanza and answer["collector"]["enabled"] is False
    assert str(entity(splunk, c.stanza)["content"]["disabled"]).lower() in ("1", "true")
    answer = post(splunk, "enable", c.stanza)
    assert answer["collector"]["enabled"] is True
    assert str(entity(splunk, c.stanza)["content"]["disabled"]).lower() in ("0", "false")
    assert listed(splunk, c.stanza)[0]["enabled"] is True


@pytest.mark.parametrize("action", ["enable", "disable", "delete", "clone"])
def test_an_unknown_collector_is_404_for_every_action(splunk, action):
    status, text = refused(lambda: post(splunk, action, "splktest_no_such_collector"))
    assert status == 404 and "splktest_no_such_collector" in text


# ------------------------------------------------------------------- clone

def test_a_clone_is_created_disabled_with_the_same_settings_and_does_not_run(
        collector, clone_of, splunk, collector_log, mock_url):
    c = collector(collect_url="%s/records?total=2" % mock_url, interval="3600", sourcetype="splktest_rc",
                  data_field="items", retry_limit="2")
    # The source runs once on creation: its first log line is the marker that the log is being
    # written, so the clone's absence from it means something.
    assert collector_log(c, wait=180), "the source collector never logged a run"
    answer = clone_of(c.stanza)
    name = answer["collector"]["name"]
    assert name == c.stanza + "-CLONE"
    assert answer["collector"]["enabled"] is False and answer["collector"]["last_run"] is None
    content = entity(splunk, name)["content"]
    assert str(content["disabled"]).lower() in ("1", "true")
    assert content["collect_url"] == "%s/records?total=2" % mock_url
    assert content["sourcetype"] == "splktest_rc" and content["data_field"] == "items"
    assert content["retry_limit"] == "2" and content["interval"] == "3600"
    assert entity(splunk, name)["acl"]["app"] == "restcollector"
    # still disabled, still listed, and it has not run
    time.sleep(60)
    assert listed(splunk, name)[0]["enabled"] is False
    assert not [l for l in collector_log(type(c)(name)) if "collector %s:" % name in l]


def test_a_second_clone_is_refused_with_409_and_nothing_new_is_created(collector, clone_of, splunk):
    c = collector(collect_url="https://api.example.invalid/x")
    clone_of(c.stanza)
    before = [r["name"] for r in splunk.request("GET", ENDPOINT)["collectors"]]
    status, text = refused(lambda: post(splunk, "clone", c.stanza))
    assert status == 409 and text == (
        "A collector named \"%s-CLONE\" already exists. Rename or delete it, then clone again." % c.stanza)
    assert [r["name"] for r in splunk.request("GET", ENDPOINT)["collectors"]] == before


def test_a_clone_keeps_the_account_name_and_copies_no_secret(collector, clone_of, account, splunk):
    name, _ = account.create(authentication="basic", username="u", password="Pw-live-4417-xQ")
    c = collector(collect_url="https://api.example.invalid/x", account=name)
    answer = clone_of(c.stanza)
    assert answer["collector"]["account"] == name
    assert "Pw-live-4417-xQ" not in json.dumps(answer)


# ------------------------------------------------------------------- delete

def test_delete_removes_the_input_and_a_second_delete_is_404(collector, splunk, sandbox):
    c = collector(collect_url="https://api.example.invalid/x")
    assert post(splunk, "delete", c.stanza) == {"deleted": c.stanza}
    assert entity(splunk, c.stanza) is None and listed(splunk, c.stanza)[0] is None
    assert refused(lambda: post(splunk, "delete", c.stanza))[0] == 404


# ----------------------------------------------------------------- last run

def wait_for_last_run(splunk, name, timeout=180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = listed(splunk, name)[0]
        if row and row["last_run"]:
            return row["last_run"]
        time.sleep(5)
    pytest.fail("%s left no last-run record within %d s" % (name, timeout))


def test_a_run_that_worked_shows_its_records_and_time(collector, splunk, mock_url):
    c = collector(collect_url="%s/records?total=5&wrap=none" % mock_url, interval="3600")
    last = wait_for_last_run(splunk, c.stanza)
    assert last["ok"] is True and last["records"] == 5 and last["message"] == ""
    assert abs(last["finished"] - time.time()) < 3600


def test_a_run_that_failed_shows_the_reason_and_no_address_or_credential(collector, splunk, mock_url):
    c = collector(collect_url="%s/status/500?marker=%s" % (mock_url, MARKER), interval="3600",
                  retry_type="disabled")
    last = wait_for_last_run(splunk, c.stanza)
    assert last["ok"] is False and "HTTP 500" in last["message"] and last["records"] is None
    text = json.dumps(last)
    assert MARKER not in text and mock_url.split("//", 1)[1].split("/", 1)[0] not in text


# ------------------------------------------------------- who may change what

def test_a_user_without_admin_or_sc_admin_sees_the_list_read_only_and_every_post_is_refused(
        collector, splunk, sandbox):
    c = collector(collect_url="https://api.example.invalid/x?k=%s" % MARKER)
    user, password = sandbox.create_user(roles=["user"], label="rc_plain")
    client = splunk.as_user(user, password)
    answer = client.request("GET", ENDPOINT)
    assert answer["can_edit"] is False and MARKER not in json.dumps(answer)
    for action in ("enable", "disable", "delete", "clone"):
        status, text = refused(lambda: post(client, action, c.stanza))
        assert status == 403 and text == FORBIDDEN, (action, status, text)
    row, _ = listed(splunk, c.stanza)
    assert row["enabled"] is True and listed(splunk, c.stanza + "-CLONE")[0] is None
    assert entity(splunk, c.stanza) is not None


def test_no_session_is_401(target):
    import ssl
    import urllib.error
    import urllib.request
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for path in (ENDPOINT, SETTINGS):
        with pytest.raises(urllib.error.HTTPError) as info:
            urllib.request.urlopen(urllib.request.Request(target.base_url + path + "?output_mode=json"),
                                   context=context, timeout=30)
        assert info.value.code == 401


def test_a_bad_body_is_400_and_an_oversized_one_413(splunk):
    for body, status in [({"action": "explode", "name": "x"}, 400), ({"action": "enable"}, 400),
                         ({"action": "enable", "name": 5}, 400),
                         ({"action": "enable", "name": "x", "extra": 1}, 400),
                         ({"action": "enable", "name": "a\ud800"}, 400),
                         ({"action": "enable", "name": "x" * 70000}, 413)]:
        code, text = refused(lambda: splunk.request("POST", ENDPOINT, json_body=body))
        assert code == status and text, (body.get("action"), code, text)


# ----------------------------------------------------------------- settings

def test_the_settings_answer_holds_a_known_level_and_can_edit(splunk):
    answer = splunk.request("GET", SETTINGS)
    assert answer["logging"]["loglevel"] in ("DEBUG", "INFO", "WARNING", "ERROR")
    assert answer["can_edit"] is True and sorted(answer) == ["can_edit", "logging"]


def test_a_level_that_is_not_one_is_400_naming_the_levels_and_the_level_is_unchanged(splunk):
    before = splunk.request("GET", SETTINGS)
    for body in ({"loglevel": "verbose"}, {"loglevel": ""}, {"loglevel": 5}, {"other": "INFO"},
                 {"loglevel": "INFO", "other": 1}):
        status, text = refused(lambda: splunk.request("POST", SETTINGS, json_body=body))
        assert status == 400 and ("Debug, Info, Warning, Error" in text or "loglevel" in text), (body, text)
    assert splunk.request("GET", SETTINGS) == before


def test_a_user_without_admin_or_sc_admin_reads_the_level_but_cannot_change_it(splunk, sandbox):
    user, password = sandbox.create_user(roles=["user"], label="rc_plain_s")
    client = splunk.as_user(user, password)
    answer = client.request("GET", SETTINGS)
    assert answer["can_edit"] is False and answer["logging"]["loglevel"] in ("DEBUG", "INFO", "WARNING", "ERROR")
    before = splunk.request("GET", SETTINGS)
    status, text = refused(lambda: client.request("POST", SETTINGS, json_body={"loglevel": before["logging"]["loglevel"]}))
    assert status == 403 and "only the admin and sc_admin roles, or a role with the admin_all_objects capability, can change the log level" in text
    assert splunk.request("GET", SETTINGS) == before


def test_the_accounts_list_carries_the_form_schema_with_no_secret(splunk, account):
    name, _ = account.create(authentication="basic", username="u", password="Pw-live-9915-aB")
    answer = splunk.request("GET", "/services/restcollector/accounts")
    assert [t["id"] for t in answer["schema"]["types"]] == ["none", "basic", "login", "oauth", "google_service_account", "hmac"]
    assert "Pw-live-9915-aB" not in json.dumps(answer)
    login = answer["schema"]["types"][2]
    assert {"login_url", "username", "auth_header"} <= {s["name"] for s in login["settings"]}
