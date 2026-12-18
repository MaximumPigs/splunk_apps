"""Live tests of restcollector's saved state on the dev Splunk.

A collector with ``state_tracking`` keeps ``newest`` (the greatest ``epoch`` it
indexed) in the KV store and asks the mock only for what came after it. The
tests read the state through the app's own endpoint, /services/restcollector/state,
and every test deletes its collector's state through it afterwards, so no record
outlives the test. They never write to the collection any other way.
"""
import json
import time

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/restcollector/state"
SINCE = '[{"name":"since","value":"${state.newest|default(\\"0\\")}"}]'
TRACKED = {"state_tracking": "true", "state_update_expression": "newest=epoch",
           "state_merge_expression": "newest=greatest", "collect_params": SINCE}


def state_of(client, stanza):
    return client.request("GET", ENDPOINT, {"collector": stanza})


def post(client, **body):
    return client.request("POST", ENDPOINT, json_body=body)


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
            post(splunk, action="delete", collector=c.stanza)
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
        if len([line for line in lines if " records" in line and "INFO" in line]) >= count:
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
    assert post(splunk, action="delete", collector=c.stanza) == {"deleted": 1}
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
    done = post(splunk, action="set", collector=c.stanza, key=key, state={"newest": 1700000180})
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
    assert info.value.status == 403 and message in (info.value.body or "")
    with pytest.raises(SplunkError) as info:
        post(client, action="delete", collector=c.stanza)
    assert info.value.status == 403 and message in (info.value.body or "")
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
        assert info.value.status == 400 and "uses discover_type" in (info.value.body or "")
    finally:
        post(splunk, action="delete", collector=c.stanza)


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
