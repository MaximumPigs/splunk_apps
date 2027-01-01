"""Live tests of restcollector's saved state on the dev Splunk.

A collector with ``state_tracking`` keeps ``newest`` (the greatest ``epoch`` it
indexed) in the KV store and asks the mock only for what came after it. The
tests read the state through the app's own endpoint, /services/restcollector/state,
and every test deletes its collector's state through it afterwards, so no record
outlives the test. They never write to the collection any other way.

A change or a delete is refused (409) while the collector's run is going, and an interval-60
collector runs every minute, so a POST that follows a run goes through ``when_idle``.

The case of a user who may read the state but not write the collector's input (what the page shows
read-only) cannot be built here: on this Splunk every role that may read the collection holds
admin_all_objects, which passes every input's permissions. It is covered by the unit tests of
``statecore`` and the page-script tests. A user-role account is refused on read, set and delete below.
"""
import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/restcollector/state"
SINCE = '[{"name":"since","value":"${state.newest|default(\\"0\\")}"}]'
TRACKED = {"state_tracking": "true", "state_update_expression": "newest=epoch",
           "state_merge_expression": "newest=greatest", "collect_params": SINCE}


def encode(**query):
    return urllib.parse.urlencode(query)


def state_of(client, stanza):
    return client.request("GET", ENDPOINT, {"collector": stanza})


def post(client, **body):
    return client.request("POST", ENDPOINT, json_body=body)


def when_idle(call, timeout=120):
    """``call()``, tried again while the endpoint answers 409 because the collector is running.

    The endpoint answers 409 for other refusals too (a change made since the read), which waiting
    does not mend: those are raised at once."""
    deadline = time.time() + timeout
    while True:
        try:
            return call()
        except SplunkError as error:
            running = error.status == 409 and "is running now" in str(error)
            if not running or time.time() > deadline:
                raise
            time.sleep(5)


@pytest.fixture
def tracked(collector, splunk):
    """``make(**settings)`` creates a collector that tracks state; its state is deleted afterwards."""
    made = []

    def make(mock_url, **settings):
        c = collector(collect_url="%s/records?total=5&wrap=none" % mock_url,
                      **{**TRACKED, "interval": "60", **settings})
        made.append(c)
        return c
    yield make
    for c in made:
        try:
            when_idle(lambda: post(splunk, action="delete", collector=c.stanza))
        except SplunkError:
            pass


def wait_for(read, done, timeout=240, what="the state"):
    deadline = time.time() + timeout
    value = read()
    while time.time() < deadline:
        value = read()
        if done(value):
            return value
        time.sleep(5)
    pytest.fail("%s did not reach the expected value within %d s; last seen: %s"
                % (what, timeout, json.dumps(value)[:500]))


def wait_for_runs(collector_log, c, count, timeout=300):
    """The collector's log lines once it has finished ``count`` runs."""
    deadline = time.time() + timeout
    lines = []
    while time.time() < deadline:
        lines = collector_log(c)
        if len([line for line in lines if " record" in line and "INFO" in line]) >= count:
            return lines
        time.sleep(5)
    pytest.fail("fewer than %d runs of %s within %d s; lines:\n%s" % (count, c.stanza, timeout, "\n".join(lines)))


def test_two_runs_index_each_record_once_and_deleting_the_state_collects_again(
        tracked, events, collector_log, splunk, mock_url):
    """Run 1 indexes ids 1-5 and saves newest = 1700000300; run 2 asks since that and finds nothing;
    after the state is deleted through the endpoint the next run collects ids 1-5 again."""
    c = tracked(mock_url)
    first = events(c, 5)
    assert sorted(json.loads(r["_raw"])["id"] for r in first) == [1, 2, 3, 4, 5]
    answer = wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]))
    assert answer["more"] is False and len(answer["records"]) == 1
    record = answer["records"][0]
    assert record["item"] == "" and record["state"] == {"newest": 1700000300}
    lines = wait_for_runs(collector_log, c, 2)
    assert any("GET 5 records; state saved in" in line for line in lines), lines
    assert any("GET 0 records in" in line for line in lines), lines
    assert not [line for line in lines if "ERROR" in line or "WARNING" in line], lines
    rows = events(c, 5)
    assert len(rows) == 5, "the second run must not index anything"
    assert when_idle(lambda: post(splunk, action="delete", collector=c.stanza)) == {"deleted": 1}
    assert state_of(splunk, c.stanza)["records"] == []
    again = events(c, 10, timeout=300)
    ids = sorted(json.loads(r["_raw"])["id"] for r in again)
    assert ids == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]


def test_the_default_keeps_the_end_of_the_last_run_that_collected(tracked, events, splunk, mock_url):
    """With no expressions the state is latestTime, and it equals the indexed events' _time."""
    c = tracked(mock_url, collect_params="", state_update_expression="", state_merge_expression="")
    rows = events(c, 5)
    answer = wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]))
    assert set(answer["records"][0]["state"]) == {"latestTime"}
    assert {int(float(r["epoch"])) for r in rows} == {answer["records"][0]["state"]["latestTime"]}


def test_an_admin_can_change_a_record_through_the_endpoint(tracked, events, splunk, mock_url):
    """POST set replaces the record (no merge); a later GET shows the new value."""
    c = tracked(mock_url, interval="3600")
    events(c, 5)
    wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]))
    key = state_of(splunk, c.stanza)["records"][0]["key"]
    done = when_idle(lambda: post(splunk, action="set", collector=c.stanza, key=key,
                                  state={"newest": 1700000180}))
    assert done["record"]["state"] == {"newest": 1700000180}
    assert state_of(splunk, c.stanza)["records"][0]["state"] == {"newest": 1700000180}


def test_the_endpoint_refuses_what_it_should_naming_the_problem(tracked, splunk, mock_url, events):
    c = tracked(mock_url, interval="3600")
    events(c, 5)
    wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]))

    def refused(**body):
        with pytest.raises(SplunkError) as info:
            post(splunk, **body)
        return info.value.status, info.value.body or str(info.value)

    status, text = refused(action="set", collector=c.stanza, state={"a": True})
    assert status == 400 and "The value of a must be" in text
    # JSON's "\ud800" (sent as that escape) used to raise UnicodeEncodeError: a 500.
    status, text = refused(action="set", collector=c.stanza, state={"a": "x" + chr(0xD800)})
    assert status == 400 and "The value of a is not valid text" in text
    status, text = refused(action="set", collector="splktest_no_such_collector", state={})
    assert status == 404 and "There is no collector named" in text
    status, text = refused(action="set", collector=c.stanza, key="0" * 64, state={})
    assert status == 404 and "There is no saved state with that key" in text
    status, text = refused(action="drop", collector=c.stanza)
    assert status == 400 and "action must be set or delete" in text
    with pytest.raises(SplunkError) as info:
        splunk.request("POST", ENDPOINT, json_body={"action": "set", "collector": c.stanza,
                                                    "state": {"a": "x" * 140000}})
    assert info.value.status == 413
    with pytest.raises(SplunkError) as info:
        splunk.request("GET", ENDPOINT)
    assert info.value.status == 400


def test_a_user_without_admin_or_sc_admin_cannot_read_or_change_state(tracked, splunk, sandbox, mock_url, events):
    c = tracked(mock_url, interval="3600")
    events(c, 5)
    wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]))
    role = sandbox.create_role(label="rc_state", imported_roles="user")
    user, password = sandbox.create_user(roles=[role], label="rc_state")
    client = splunk.as_user(user, password)
    message = "You need the admin or sc_admin role to read or change a collector's saved state."
    with pytest.raises(SplunkError) as info:
        state_of(client, c.stanza)
    assert info.value.status == 403 and message in str(info.value)
    for body in ({"action": "delete", "collector": c.stanza},
                 {"action": "set", "collector": c.stanza, "state": {"newest": 1}}):
        with pytest.raises(SplunkError) as info:
            post(client, **body)
        assert info.value.status == 403 and message in str(info.value)
    assert len(state_of(splunk, c.stanza)["records"]) == 1


def test_each_discovered_item_keeps_its_own_state(tracked, collector, events, splunk, mock_url):
    """Discover over two items: each has its own record keyed by its id, and set without a key is refused."""
    c = collector(discover_type="item_list", discover_items='["g1","g2"]', interval="3600",
                  collect_url="%s/records?total=2&wrap=none&group=${id|urlencode}" % mock_url,
                  state_tracking="true", state_update_expression="newest=epoch",
                  state_merge_expression="newest=greatest")
    try:
        events(c, 4)
        answer = wait_for(lambda: state_of(splunk, c.stanza), lambda a: len(a["records"]) == 2)
        assert sorted(r["item"] for r in answer["records"]) == ['"g1"', '"g2"']
        assert all(r["state"] == {"newest": 1700000120} for r in answer["records"])
        with pytest.raises(SplunkError) as info:
            post(splunk, action="set", collector=c.stanza, state={"newest": 1})
        assert info.value.status == 400 and "uses discover_type" in str(info.value)
    finally:
        when_idle(lambda: post(splunk, action="delete", collector=c.stanza))


# ------------------------------------------- the saved state panel's endpoint (#223)

def test_get_says_what_the_panel_needs_to_draw(tracked, splunk, mock_url, events):
    c = tracked(mock_url, interval="3600")
    events(c, 5)
    answer = wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]) and a["running"] is False)
    assert answer["exists"] is True and answer["can_edit"] is True and answer["tracking"] is True
    assert answer["discover"] is False and answer["keys"] == ["newest"] and answer["problem"] is None
    assert answer["running"] is False
    gone = state_of(splunk, "splktest_no_such_collector")
    assert gone["exists"] is False and gone["can_edit"] is False and gone["records"] == []
    assert gone["tracking"] is False and gone["running"] is False and gone["keys"] == []


def test_set_refuses_a_key_the_collector_does_not_keep_and_a_change_made_since_the_read(
        tracked, splunk, mock_url, events):
    c = tracked(mock_url, interval="3600")
    events(c, 5)
    first = wait_for(lambda: state_of(splunk, c.stanza), lambda a: bool(a["records"]) and a["running"] is False)
    updated = first["records"][0]["updated"]

    def refused(**body):
        with pytest.raises(SplunkError) as info:
            when_idle(lambda: post(splunk, action="set", collector=c.stanza, **body))
        return info.value.status, info.value.body or str(info.value)

    status, text = refused(state={"newest": 1, "bogus": 2})
    assert status == 400
    assert "bogus is not a key this collector keeps (state_update_expression keeps: newest)" in text, text
    status, text = refused(state={"newest": 1}, updated=updated - 5)
    assert status == 409 and "changed after you opened it" in text, text
    status, text = refused(state={"newest": 1}, updated=True)
    assert status == 400 and "updated must be the number a GET answered, or null" in text, text
    assert state_of(splunk, c.stanza)["records"][0]["state"] == {"newest": 1700000300}
    done = when_idle(lambda: post(splunk, action="set", collector=c.stanza, state={"newest": 7},
                                  updated=updated))
    assert done["record"]["state"] == {"newest": 7}
    # The same read now names an older write: refused again, and the new value stays.
    status, text = refused(state={"newest": 8}, updated=updated - 1)
    assert status == 409
    assert state_of(splunk, c.stanza)["records"][0]["state"] == {"newest": 7}


def test_a_collector_with_tracking_off_refuses_a_change_but_lets_leftovers_be_deleted(
        collector, splunk, mock_url):
    c = collector(collect_url="%s/records?total=5&wrap=none" % mock_url, interval="3600",
                  state_tracking="false")
    try:
        answer = state_of(splunk, c.stanza)
        assert answer["exists"] is True and answer["tracking"] is False and answer["keys"] == []
        with pytest.raises(SplunkError) as info:
            post(splunk, action="set", collector=c.stanza, state={})
        assert info.value.status == 400
        assert ('Saved state is off for "%s" (state_tracking), so a run would not use it. Turn on state '
                "tracking in Edit to keep state." % c.stanza) in str(info.value)
        assert post(splunk, action="delete", collector=c.stanza) == {"deleted": 0}
    finally:
        post(splunk, action="delete", collector=c.stanza)


def test_a_change_and_a_delete_are_refused_while_a_run_is_going_and_allowed_when_it_ends(
        collector, splunk, mock_url, events):
    """The mock answers 503 for 90 seconds and the run keeps retrying, so the run is in progress for
    that long: its marker makes the endpoint say ``running`` and refuse both calls."""
    until = int(time.time()) + 90
    c = collector(collect_url="%s/status/503?%s" % (mock_url, encode(total=3, wrap="none", fail_until=until)),
                  retry_type="static", retry_interval_ms="20000", retry_limit="8", interval="3600",
                  state_tracking="true", state_update_expression="newest=epoch",
                  state_merge_expression="newest=greatest")
    try:
        wait_for(lambda: state_of(splunk, c.stanza), lambda a: a["running"] is True, timeout=60,
                 what="the run marker")
        text = ('"%s" is running now, so its saved state was not changed. Try again when the run has ended '
                "(Refresh shows when), or disable the collector first." % c.stanza)
        for body in ({"action": "set", "state": {"newest": 1}}, {"action": "delete"}):
            with pytest.raises(SplunkError) as info:
                post(splunk, collector=c.stanza, **body)
            assert info.value.status == 409 and text in str(info.value), info.value.body
        events(c, 3, timeout=240)
        wait_for(lambda: state_of(splunk, c.stanza), lambda a: a["running"] is False, timeout=120,
                 what="the end of the run")
        done = post(splunk, action="set", collector=c.stanza, state={"newest": 5})
        assert done["record"]["state"] == {"newest": 5}
    finally:
        when_idle(lambda: post(splunk, action="delete", collector=c.stanza))


def test_a_run_that_fails_part_way_saves_only_a_key_whose_records_came_in_order(
        collector, collector_log, splunk, mock_url):
    """The mock lists the oldest first and answers ``more`` (true or false), which is no next-page
    value, so the run indexes page 1 (ids 1 and 2) and then fails. Their epochs rose: the
    ``greatest`` key is saved. The ``least`` key would skip whatever came after, so it is not (#516)."""
    c = collector(collect_url="%s/records?total=5&limit=2" % mock_url, data_field="items",
                  pagination_type="response_body", response_attribute="more", retry_type="disabled",
                  state_tracking="true", state_update_expression="high=epoch,low=epoch",
                  state_merge_expression="high=greatest,low=least")
    try:
        lines = wait_for(lambda: collector_log(c),
                         lambda seen: any("ERROR" in line for line in seen)
                         and any("was not saved" in line for line in seen), what="the failed run")
        assert any("failed on page 1: response_attribute holds" in line for line in lines), lines
        (held,) = [line for line in lines if "was not saved" in line]
        assert held.endswith(
            "state key low was not saved after the failure: the records read before it do not show that "
            "the API lists the largest value first, which least needs; the saved value is left as it "
            "was, so records may be collected again"), held
        assert "INFO" in held
        assert state_of(splunk, c.stanza)["records"][0]["state"] == {"high": 1700000120}
    finally:
        when_idle(lambda: post(splunk, action="delete", collector=c.stanza))


STATE_REFUSED = [
    ("state placeholder with tracking off", {"collect_url": "https://example.invalid/x?a=${state.x}"},
     "collect_url", "state_tracking = true"),
    ("bare state", {"collect_url": "https://example.invalid/x?a=${state}", "state_tracking": "true"},
     "collect_url", "without a key"),
    ("a path under a state key", {"collect_url": "https://example.invalid/x?a=${state.a.b}",
                                  "state_tracking": "true"}, "collect_url", "no fields"),
    ("state in the discover request", {"collect_url": "https://example.invalid/${id}", "discover_type": "http_request",
                                       "discover_url": "https://example.invalid/items?a=${state.x}",
                                       "state_tracking": "true"}, "discover_url", "cannot use"),
    ("bad update expression", {"collect_url": "https://example.invalid/x", "state_tracking": "true",
                               "state_update_expression": "a"}, "state_update_expression", "key=path"),
    ("unknown merge rule", {"collect_url": "https://example.invalid/x", "state_tracking": "true",
                            "state_update_expression": "a=b", "state_merge_expression": "a=biggest"},
     "state_merge_expression", "greatest, least, latest_written"),
    ("merge key not kept", {"collect_url": "https://example.invalid/x", "state_tracking": "true",
                            "state_update_expression": "a=b", "state_merge_expression": "z=greatest"},
     "state_merge_expression", "not a key"),
    ("too many keys", {"collect_url": "https://example.invalid/x", "state_tracking": "true",
                       "state_update_expression": ",".join("k%d=a" % n for n in range(25))},
     "state_update_expression", "24"),
    ("state flag that is not a flag", {"collect_url": "https://example.invalid/x", "state_tracking": "maybe"},
     "state_tracking", "true or false"),
]


@pytest.mark.parametrize("label,settings,setting,words", STATE_REFUSED, ids=[r[0] for r in STATE_REFUSED])
def test_a_bad_state_setting_is_refused_naming_it(sandbox, target, scheme_registered, label, settings, setting, words):
    settings = dict(settings, index=target.test_index, interval="3600")
    with pytest.raises(SplunkError) as info:
        sandbox.create_modinput("restcollector", "restcollector", label="bad", **settings)
    text = info.value.body or str(info.value)
    assert setting in text and words in text, text
    assert "example.invalid" not in text, text
