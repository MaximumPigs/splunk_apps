"""Live tests of restcollector's collectors endpoint (the Inputs page) and settings endpoint
(the Logging tab) on the dev Splunk.

A collector is a ``restcollector://`` input. The tests use the app's own endpoints as the admin and
as a user without the role, and check on splunkd itself what was changed. Collectors are
sandbox (``splktest_``) objects, deleted at cleanup, and so is every clone (tracked straight after
the call). No test changes the log level: it is a shipped setting the sandbox cannot restore.
"""
import json
import time
import types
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


# A collector made again under the name of a deleted one is a first run (one interval), not a
# continuation of the old time range.

TIME_RANGE = '[{"name":"since","value":"${earliest}"},{"name":"until","value":"${latest}"}]'
APP_ID = "restcollector"


def the_second_run(events, name, mock_url):
    """The event of the collector made the second time (the first one's event is still indexed:
    both have the same source), as its ``since`` and ``until``."""
    again = types.SimpleNamespace(stanza=name, source="restcollector://" + name)
    rows = events(again, 2, timeout=300, fields=("group", "since", "until"))
    (row,) = [r for r in rows if r["group"] == "second"]
    return int(row["until"]) - int(row["since"])


def test_a_collector_deleted_on_the_inputs_page_and_created_again_covers_one_interval(
        collector, sandbox, splunk, events, mock_url, target):
    common = dict(collect_params=TIME_RANGE, data_field="query", interval="3600")
    c = collector(collect_url="%s/echo?group=first" % mock_url, **common)
    assert wait_for_last_run(splunk, c.stanza)["ok"] is True  # the checkpoint is written before this
    assert post(splunk, "delete", c.stanza) == {"deleted": c.stanza}
    # Created as Settings > Data inputs does: no app code runs, so only the delete can have cleaned up.
    sandbox.create_modinput(APP_ID, "restcollector", stanza=c.stanza, index=target.test_index,
                            collect_url="%s/echo?group=second" % mock_url, **common)
    assert the_second_run(events, c.stanza, mock_url) == 3600


def test_a_collector_deleted_in_settings_and_created_again_on_the_form_covers_one_interval(
        collector, sandbox, splunk, events, mock_url, target, made):
    common = dict(collect_params=TIME_RANGE, data_field="query", interval="3600")
    c = collector(collect_url="%s/echo?group=first" % mock_url, **common)
    assert wait_for_last_run(splunk, c.stanza)["ok"] is True
    # Deleted as Settings does (splunkd directly): no app code runs, so the files stay ...
    sandbox.delete("modinput", "restcollector://" + c.stanza)
    # ... until the form creates the collector under the same name.
    name, answer = made(name=c.stanza, settings=dict(
        common, collect_url="%s/echo?group=second" % mock_url, index=target.test_index))
    assert answer["collector"]["last_run"] is None
    assert the_second_run(events, name, mock_url) == 3600


def test_a_run_that_worked_shows_its_records_and_time(collector, splunk, mock_url):
    c = collector(collect_url="%s/records?total=5&wrap=none" % mock_url, interval="3600")
    last = wait_for_last_run(splunk, c.stanza)
    assert last["ok"] is True and last["records"] == 5 and last["message"] == ""
    assert abs(last["finished"] - time.time()) < 3600


def test_a_run_stopped_at_the_page_limit_succeeds_and_says_so(collector, splunk, mock_url):
    c = collector(collect_url="%s/records?total=12&limit=5" % mock_url, data_field="items",
                  pagination_type="response_body", response_attribute="next_url", page_limit="1",
                  interval="3600")
    last = wait_for_last_run(splunk, c.stanza)
    assert last["ok"] is True and last["records"] == 5 and last["pages"] == 1
    assert last["message"] == "Incomplete: stopped at page_limit"
    assert mock_url.split("//", 1)[1].split("/", 1)[0] not in json.dumps(last)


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
    assert [t["id"] for t in answer["schema"]["types"]] == ["none", "basic", "token", "login", "oauth", "google_service_account", "hmac"]
    assert "Pw-live-9915-aB" not in json.dumps(answer)
    login = next(t for t in answer["schema"]["types"] if t["id"] == "login")
    assert {"login_url", "username", "auth_header"} <= {s["name"] for s in login["settings"]}


def test_the_username_help_names_basic_only_on_the_basic_form(splunk):
    # #363: the sign-in form's help once said "For Basic it must not hold a colon."
    answer = splunk.request("GET", "/services/restcollector/accounts")
    helps = {t["id"]: next(s["help"] for s in t["settings"] if s["name"] == "username")
             for t in answer["schema"]["types"] if t["id"] in ("basic", "login")}
    assert helps == {"basic": "Required. The user name sent with the password. It must not hold a colon.",
                     "login": "Required. The user name sent with the password."}


# ------------------------------------------------- the collector form: read, create, update

URL = "https://api.example.invalid/v1/items"


@pytest.fixture
def made(splunk, sandbox):
    """``make(name, settings)`` creates a collector through the endpoint and tracks it straight away,
    so cleanup removes it whatever the test then asserts. ``make.name()`` is a sweepable name."""
    from splk.sandbox import modinput_name, new_name

    def make(name=None, settings=None, client=None):
        name = name or new_name("rcform")
        # Lower case: a name that exists in any case is the same input, and only sandbox names are tracked.
        sandbox.track("modinput", modinput_name("restcollector", name.lower()))
        answer = (client or splunk).request("POST", ENDPOINT, json_body={
            "action": "create", "name": name, "settings": dict({"collect_url": URL, "interval": "3600"}, **(settings or {}))})
        return name, answer
    make.name = lambda: new_name("rcform")
    return make


def save(client, action, name, settings):
    return client.request("POST", ENDPOINT, json_body={"action": action, "name": name, "settings": settings})


def test_a_collector_created_from_the_form_holds_exactly_the_shown_settings_enabled_in_this_app(made, splunk, target):
    name, answer = made(settings={"collect_method": "get", "pagination_type": "none", "index": target.test_index,
                                  "retry_type": "disabled", "retry_limit": "not a number"})
    assert answer["collector"]["name"] == name and answer["collector"]["enabled"] is True
    held = entity(splunk, name)
    content = held["content"]
    assert held["acl"]["app"] == "restcollector" and str(content["disabled"]).lower() in ("0", "false")
    assert content["collect_url"] == URL and content["interval"] == "3600" and content["index"] == target.test_index
    assert content["pagination_type"] == "none" and content["retry_type"] == "disabled"
    # A setting of a type that is not chosen was not sent, so the stanza holds none of it.
    assert content.get("retry_limit") in (None, "5") and content.get("retry_limit") != "not a number"
    assert content.get("page_limit") in (None, "50")


def test_the_form_can_read_what_it_edits_and_a_reader_gets_only_the_public_row(made, splunk, sandbox):
    name, _ = made(settings={"collect_url": URL + "?key=%s" % MARKER, "collect_method": "post", "page_limit": "7",
                             "pagination_type": "response_header", "response_attribute": "X-Next"})
    full = splunk.request("GET", ENDPOINT, {"name": name})
    assert full["can_edit"] is True and isinstance(full["indexes"], list)
    settings = full["collector"]["settings"]
    assert settings["collect_url"] == URL + "?key=%s" % MARKER and settings["collect_method"] == "post"
    assert settings["page_limit"] == "7" and settings["response_attribute"] == "X-Next"
    assert settings["discover_url"] == "" and "disabled" not in settings
    form = splunk.request("GET", ENDPOINT, {"form": "1"})
    assert form["can_edit"] is True and form["indexes"] == sorted(form["indexes"])
    user, password = sandbox.create_user(roles=["user"], label="rc_form_read")
    client = splunk.as_user(user, password)
    reader = client.request("GET", ENDPOINT, {"name": name})
    assert reader["can_edit"] is False and "settings" not in reader["collector"] and MARKER not in json.dumps(reader)
    assert client.request("GET", ENDPOINT, {"form": "1"}) == {"can_edit": False, "indexes": []}
    assert refused(lambda: splunk.request("GET", ENDPOINT, {"name": "splktest_no_such_collector"}))[0] == 404


def test_an_update_that_changes_the_type_leaves_nothing_of_the_old_one_and_keeps_it_enabled(made, splunk, sandbox):
    name, _ = made(settings={"pagination_type": "offset_limit", "record_limit": "25", "offset_field": "off",
                             "limit_field": "lim", "interval": "3600"})
    content = entity(splunk, name)["content"]
    assert content["record_limit"] == "25" and content["offset_field"] == "off"
    sandbox.disable_modinput("restcollector", name)
    answer = save(splunk, "update", name, {"collect_url": URL, "interval": "7200", "pagination_type": "none"})
    assert answer["collector"]["name"] == name and answer["collector"]["interval"] == 7200
    held = entity(splunk, name)
    content = held["content"]
    # Blank in splunkd, and the stanza is still in its own app: the write went where the collector lives.
    assert content["pagination_type"] == "none" and content["interval"] == "7200"
    assert content["record_limit"] in ("", None) and content["offset_field"] in ("", None)
    assert held["acl"]["app"] == "restcollector" and str(content["disabled"]).lower() in ("1", "true")
    assert splunk.request("GET", ENDPOINT, {"name": name})["collector"]["settings"]["record_limit"] == ""


def test_a_collector_edited_in_the_form_still_indexes_with_its_own_source_host_and_index(
        made, splunk, target, mock_url, events):
    # Created with a URL that cannot answer, so nothing is indexed until the edit points it at the mock.
    name, _ = made(settings={"collect_url": "https://api.example.invalid/none", "index": target.test_index})
    # What the form sends on Save after an edit: every setting the chosen types show, as it read them. An
    # update sends a blank for every other setting, and the source the collector never set is sent as read, so
    # this proves the events still get Splunk's own source, host and source type, not empty ones.
    form = splunk.request("GET", ENDPOINT, {"name": name})["collector"]["settings"]
    shown = {key: form[key] for key in ("interval", "collect_url", "collect_method", "pagination_type", "account",
                                        "retry_type", "state_tracking", "discover_type", "index", "sourcetype",
                                        "host", "source")}
    shown["collect_url"] = "%s/records?total=3&wrap=none" % mock_url
    save(splunk, "update", name, shown)

    class Edited:
        stanza = name
        source = "restcollector://%s" % name
    # Found by index and source, so both are the collector's own.
    rows = events(Edited, 3, timeout=240, fields=("host",))
    assert all(row["host"] for row in rows) and all(row["sourcetype"] == "restcollector" for row in rows)


def test_a_template_splunk_refuses_is_a_400_naming_the_setting_and_nothing_is_created(made, splunk):
    name = made.name()
    status, text = refused(lambda: made(name, {"collect_url": URL + "/${nope}"}))
    assert status == 400 and text.startswith("collect_url: position") and "nope" not in text.split(":")[0]
    assert entity(splunk, name) is None


def test_a_parameter_that_parses_to_half_a_surrogate_pair_is_a_400_and_nothing_is_created(made, splunk):
    # The escape is plain ASCII on the wire and becomes half a pair only when the list is parsed.
    name = made.name()
    status, text = refused(lambda: made(name, {"collect_params": r'[{"name": "q", "value": "\ud800"}]'}))
    assert status == 400 and text == ("collect_params: entry 1: the value must not contain an unpaired "
                                      "surrogate (a character that cannot be encoded)")
    assert entity(splunk, name) is None


def test_a_name_that_exists_in_any_case_is_409_and_a_bad_name_400(made, splunk):
    name, _ = made()
    status, text = refused(lambda: made(name.upper()))
    assert status == 409 and text == 'A collector named "%s" already exists.' % name.upper()
    for bad in ("-bad", "has space", "x" * 101, ""):
        assert refused(lambda: save(splunk, "create", bad, {"collect_url": URL}))[0] == 400, bad


def test_a_user_without_admin_cannot_create_or_update_and_nothing_changes(made, splunk, sandbox):
    name, _ = made()
    user, password = sandbox.create_user(roles=["user"], label="rc_form_write")
    client = splunk.as_user(user, password)
    other = made.name()
    for action, target_name in (("create", other), ("update", name)):
        status, text = refused(lambda: save(client, action, target_name, {"collect_url": "https://changed.example.invalid/"}))
        assert status == 403 and text == FORBIDDEN
    assert entity(splunk, other) is None and entity(splunk, name)["content"]["collect_url"] == URL


def test_a_secret_is_never_returned_by_any_answer_of_the_form(made, splunk, account):
    account_name, _ = account.create(authentication="basic", username="u", password=MARKER + "-pw",
                                     secrets={"apikey": MARKER + "-named"})
    header = json.dumps([{"name": "X-Api-Key", "value": "${secret:apikey}"}])
    name, created = made(settings={"account": account_name, "collect_headers": header})
    updated = save(splunk, "update", name, {"collect_url": URL, "account": account_name, "collect_headers": header})
    answers = [created, updated, splunk.request("GET", ENDPOINT), splunk.request("GET", ENDPOINT, {"name": name}),
               splunk.request("GET", ENDPOINT, {"form": "1"})]
    for answer in answers:
        assert MARKER not in json.dumps(answer)
    # The collector names the account and the secret by name; it holds no value.
    assert entity(splunk, name)["content"]["account"] == account_name
    assert MARKER not in json.dumps(entity(splunk, name))


def test_a_save_is_refused_over_its_size_and_a_body_that_is_not_a_collector_is_400(splunk):
    huge = {"collect_url": URL, "collect_body": "x" * (4 * 1024 * 1024)}
    assert refused(lambda: save(splunk, "create", "splktest_toobig", huge))[0] == 413
    for body, status in [({"action": "create", "name": "splktest_x", "settings": "no"}, 400),
                         ({"action": "create", "name": "splktest_x", "settings": {"nope": "1"}}, 400),
                         ({"action": "create", "name": "splktest_x", "settings": {"collect_url": 5}}, 400),
                         ({"action": "create", "name": "splktest_x", "settings": {"collect_url": "https://a\ud800.example"}}, 400),
                         ({"action": "create", "name": "splktest_x", "extra": 1}, 400)]:
        assert refused(lambda: splunk.request("POST", ENDPOINT, json_body=body))[0] == status, body
    assert entity(splunk, "splktest_x") is None
