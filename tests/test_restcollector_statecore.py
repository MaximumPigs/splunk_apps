"""Unit tests of the saved-state rules (no Splunk): settings, update, merge, records, endpoint."""
import json

import pytest

import restcollector_core as core
import restcollector_statecore as sc


def settings(**raw):
    return sc.parse_state(dict({"state_tracking": "true"}, **raw))


def refused(**raw):
    with pytest.raises(core.SettingError) as caught:
        settings(**raw)
    return caught.value


# ---------------------------------------------------------------- settings

def test_state_tracking_is_off_by_default_and_changes_nothing():
    assert sc.parse_state({}) == sc.NOT_TRACKED
    assert not sc.parse_state({"state_tracking": "false"}).enabled


def test_the_defaults_keep_the_latest_time_by_greatest():
    parsed = settings()
    assert parsed.enabled
    assert parsed.updates == (("latestTime", "_time"),)
    assert parsed.rules == {"latestTime": "greatest"}


def test_expressions_are_comma_separated_and_a_key_with_no_rule_is_latest_written():
    parsed = settings(state_update_expression="cursor = data.next, newest=epoch",
                      state_merge_expression="newest=greatest")
    assert parsed.updates == (("cursor", "data.next"), ("newest", "epoch"))
    assert parsed.rules == {"newest": "greatest"}


@pytest.mark.parametrize("raw,fragment", [
    ({"state_tracking": "maybe"}, "state_tracking"),
    ({"state_update_expression": "a"}, "state_update_expression: entry 1 must be key=path"),
    ({"state_update_expression": "a=b,,c=d"}, "entry 2 is empty"),
    ({"state_update_expression": "=b"}, "entry 1 must be key=path"),
    ({"state_update_expression": "a="}, "entry 1 must be key=path"),
    ({"state_update_expression": "a b=c"}, "the key must be"),
    ({"state_update_expression": "__a=c"}, "the key must be"),
    ({"state_update_expression": "1a=c"}, "the key must be"),
    ({"state_update_expression": "a=b,a=c"}, "the key a is given twice"),
    ({"state_update_expression": "a=b..c"}, "no empty part"),
    ({"state_update_expression": "a=b. c"}, "no empty part"),
    ({"state_update_expression": "a=b=c"}, "must not contain ="),
    ({"state_update_expression": "a=" + "x" * 1025}, "longer than 1024"),
    ({"state_update_expression": "a=b\x01c"}, "control character"),
    ({"state_update_expression": ",".join("k%d=a" % n for n in range(25))}, "more than the 24"),
    ({"state_update_expression": "a=b", "state_merge_expression": "a=biggest"}, "a: the rule must be one of"),
    ({"state_update_expression": "a=b", "state_merge_expression": "z=greatest"}, "z is not a key of state_update_expression"),
    ({"state_merge_expression": "latestTime"}, "state_merge_expression: entry 1 must be key=rule"),
])
def test_a_bad_setting_is_refused_naming_it(raw, fragment):
    assert fragment in str(refused(**raw))


def test_expressions_set_with_tracking_off_are_still_checked():
    with pytest.raises(core.SettingError):
        sc.parse_state({"state_update_expression": "oops"})
    assert not sc.parse_state({"state_update_expression": "a=b"}).enabled


# ------------------------------------------------------------------ update

def observe(records, **raw):
    parsed = settings(**raw)
    observer = sc.Observer(parsed)
    for record in records:
        observer.observe(record, 1700000000)
    observer.flush()
    return observer


def test_the_default_keeps_the_event_time():
    assert observe([{"a": 1}]).flushed == {"latestTime": 1700000000}


def test_a_dotted_path_and_a_list_position_are_read_from_the_record():
    observer = observe([{"data": {"next": "c1"}, "items": [{"id": 7}, {"id": 8}]}],
                       state_update_expression="cursor=data.next,second=items.1.id")
    assert observer.flushed == {"cursor": "c1", "second": 8}


def test_a_missing_or_null_value_is_skipped_without_a_count():
    observer = observe([{"a": None}, {"b": 1}, "text", None],
                       state_update_expression="x=a")
    assert observer.flushed == {} and observer.skipped == {}


@pytest.mark.parametrize("value", [True, {"a": 1}, [1], float("inf"), float("nan"), 10 ** 19,
                                   "x" * 2049, "a\nb", "a\x00b"])
def test_a_value_state_cannot_hold_is_skipped_and_counted(value):
    observer = observe([{"v": value}, {"v": "ok"}], state_update_expression="k=v")
    assert observer.flushed == {"k": "ok"}
    assert observer.skipped == {"k": 1}


def test_the_longest_text_and_a_tab_are_kept():
    text = "a\t" + "x" * 2046
    assert observe([{"v": text}], state_update_expression="k=v").flushed == {"k": text}


def test_values_merge_by_the_rule_event_by_event():
    records = [{"n": 3}, {"n": 9}, {"n": 5}]
    assert observe(records, state_update_expression="k=n", state_merge_expression="k=greatest").flushed == {"k": 9}
    assert observe(records, state_update_expression="k=n", state_merge_expression="k=least").flushed == {"k": 3}
    assert observe(records, state_update_expression="k=n").flushed == {"k": 5}


def test_working_values_reach_the_state_only_after_a_flush():
    observer = sc.Observer(settings())
    observer.observe({}, 5)
    assert observer.flushed == {}
    observer.flush()
    observer.observe({}, 9)
    assert observer.flushed == {"latestTime": 5}  # 9 was written but never handed to Splunk


# ------------------------------------------------- what a failed collect may save

@pytest.mark.parametrize("values,greatest,least", [
    ([1, 2, 3], True, False),
    ([3, 2, 1], False, True),
    ([2], False, False),
    ([2, 2, 2], False, False),
    ([1, 1.0], False, False),
    ([1, 1, 2], True, False),
    ([2, 2, 1], False, True),
    ([1, 3, 2], False, False),
    ([3, 1, 2], False, False),
    (["a", "b"], True, False),
    (["b", "a"], False, True),
    ([1, 2, "3"], False, False),
    ([2, 1, "0"], False, False),
    (["1", 2, 3], False, False),
    ([1, None, True, [1], 2], True, False),
    ([2, None, True, [1], 1], False, True),
])
@pytest.mark.parametrize("pages", ["one", "a record each"])
def test_an_ordered_key_is_saved_after_a_failure_only_when_the_records_show_its_order(values, greatest,
                                                                                      least, pages):
    for rule, saved in (("greatest", greatest), ("least", least)):
        observer = sc.Observer(settings(state_update_expression="k=n", state_merge_expression="k=" + rule))
        for value in values:
            observer.observe({"n": value}, 1700000000)
            if pages == "a record each":
                observer.flush()
        observer.flush()
        assert observer.after_failure() == ({"k": observer.flushed["k"]} if saved else {}), rule
        assert observer.held_back() == ([] if saved else ["k"]), rule


def test_a_cursor_and_the_event_time_are_not_held_back():
    observer = sc.Observer(settings(state_update_expression="c=n,latestTime=_time"))
    observer.observe({"n": 6}, 10)
    observer.observe({"n": 5}, 10)
    observer.flush()
    assert observer.after_failure() == {"c": 5} and observer.held_back() == []


@pytest.mark.parametrize("values", [["c1"], ["c1", "c1"]])
def test_a_latest_written_key_needs_no_order_to_be_saved_after_a_failure(values):
    """One record, or equal values, show no order; that holds back only greatest and least."""
    observer = sc.Observer(settings(state_update_expression="c=n"))
    for value in values:
        observer.observe({"n": value}, 10)
    observer.flush()
    assert observer.held_back() == [] and observer.after_failure() == {"c": "c1"}


def test_nothing_is_held_back_before_the_first_flush():
    observer = sc.Observer(settings(state_update_expression="k=n", state_merge_expression="k=greatest"))
    observer.observe({"n": 6}, 1)
    assert observer.held_back() == [] and observer.after_failure() == {}


# ------------------------------------------------------------------- merge

@pytest.mark.parametrize("rule,old,new,expected", [
    ("greatest", 5, 3, 5), ("greatest", 3, 5, 5), ("least", 5, 3, 3), ("least", 3, 5, 3),
    ("greatest", 1.5, 2, 2), ("greatest", "b", "a", "b"), ("least", "b", "a", "a"),
    ("latest_written", 5, 3, 3),
    ("greatest", 5, "a", "a"), ("least", "a", 5, 5),  # the other kind replaces
])
def test_each_rule(rule, old, new, expected):
    assert sc.merge_value(rule, old, new) == expected


def test_a_run_merges_into_the_record_as_it_is_now_and_changes_nothing_else():
    stored = {"latestTime": 100, "keep": "x"}
    merged, changed, dropped = sc.merge(stored, {"latestTime": 50, "cursor": "c"}, {"latestTime": "greatest"})
    assert merged == {"latestTime": 100, "keep": "x", "cursor": "c"} and changed and dropped == []
    assert stored == {"latestTime": 100, "keep": "x"}
    assert sc.merge(stored, {"latestTime": 100}, {"latestTime": "greatest"}) == (stored, False, [])


def test_a_record_that_was_deleted_after_loading_gets_only_the_runs_values():
    assert sc.merge({}, {"latestTime": 7}, {}) == ({"latestTime": 7}, True, [])


def test_a_key_that_would_pass_the_limits_is_dropped_and_the_rest_are_merged():
    """Refusing the whole merge would fail the collector on every run for good."""
    stored = {"k%d" % n: "x" * 2000 for n in range(24)}
    merged, changed, dropped = sc.merge(stored, {"extra": 1, "k0": "y"}, {})
    assert dropped == ["extra"] and changed and merged == dict(stored, k0="y")
    assert len(merged) == 24
    big = {"k%d" % n: "é" * 2048 for n in range(24)}
    with pytest.raises(sc.StateTooLarge):
        sc.check_state(big)
    assert not sc.fits(big) and sc.fits({})


def test_valid_values_that_together_pass_64_kb_save_what_fits():
    """24 values a run accepts (2048 characters each) can pass 64 KB once encoded:
    a quote is written as two bytes, a non-ASCII character as up to four."""
    observed = {"k%d" % n: '"' * 2048 for n in range(24)}
    assert all(sc.valid_value(v) for v in observed.values())
    merged, changed, dropped = sc.merge({}, observed, {})
    assert changed and dropped and sc.fits(merged)
    assert set(merged) | set(dropped) == set(observed)
    assert len(sc.encode_state(merged).encode("utf-8")) <= sc.MAX_RECORD_BYTES
    wide = {"k%d" % n: "\u4e2d" * 2048 for n in range(24)}
    merged, _, dropped = sc.merge({}, wide, {})
    assert dropped and sc.fits(merged)


def test_a_record_already_over_the_limits_keeps_everything_out():
    over = {"k%d" % n: "é" * 2048 for n in range(24)}
    assert sc.merge(over, {"k1": "a"}, {}) == (over, False, ["k1"])


# ----------------------------------------------------------------- records

def test_keys_are_stable_hashes_distinct_per_collector_and_item():
    a = sc.record_key("restcollector://a")
    assert a == sc.record_key("restcollector://a") and len(a) == 64
    assert a != sc.record_key("restcollector://b")
    assert sc.record_key("restcollector://a", '"x"') != sc.record_key("restcollector://a", '"y"')
    assert sc.record_key("restcollector://a", '"x"') != a


@pytest.mark.parametrize("item,identity", [
    ("a", '"a"'), (5, "5"), ({"id": "a", "n": 1}, '"a"'), ({"id": 5, "n": 1}, "5"),
    ({"name": "b", "a": 1}, '{"a":1,"name":"b"}'), ({"id": {"x": 1}}, '{"id":{"x":1}}'),
    ({"id": None, "a": 1}, '{"a":1,"id":null}'),
])
def test_an_item_is_known_by_its_id_when_it_has_a_plain_one(item, identity):
    assert sc.item_identity(item) == identity


def test_the_same_item_with_other_fields_keeps_its_identity():
    assert sc.item_identity({"id": "a", "seen": 1}) == sc.item_identity({"id": "a", "seen": 2})


def test_a_record_round_trips_and_garbage_reads_as_empty():
    document = sc.encode_record("restcollector://c", '"a"', {"k": 1, "t": "x"}, 123.9)
    assert document["collector"] == "c" and document["item"] == '"a"' and document["updated"] == 123
    assert document["_key"] == sc.record_key("restcollector://c", '"a"')
    assert sc.decode_record(document) == ({"k": 1, "t": "x"}, True)
    assert sc.decode_record(None) == ({}, True)
    for bad in ("not json", "[1]", '{"a":true}', '{"__a":1}', json.dumps({"k%d" % n: 1 for n in range(25)}), None):
        assert sc.decode_record({"state": bad}) == ({}, False)


# ---------------------------------------------------------------- endpoint

# The keys the older tests set; the key-shape rule has its own tests below.
OLD_TEST_KEYS = ",".join("%s=path.%s" % (k, k) for k in
                         ("newest", "old", "a", "x", "tok", "cursor", "k"))


def collector_info(discover=False, can_write=True, disabled=False, tracking="true",
                   update=OLD_TEST_KEYS, merge=""):
    """What ``Store.collector`` answers for one collector."""
    return {"discover": discover, "can_write": can_write, "disabled": disabled,
            "settings": {"state_tracking": tracking, "state_update_expression": update,
                         "state_merge_expression": merge}}


class Gateway:
    """An in-memory KV store with the gateway interface."""

    def __init__(self, collectors=None):
        self.documents = {}
        self.collectors = collectors if collectors is not None else {
            "orders": collector_info(), "multi": collector_info(discover=True)}
        self.error = None
        self.calls = []
        # The signed-in caller, as authentication/current-context describes them.
        self.context = {"roles": ["admin"], "capabilities": ["admin_all_objects"]}
        self.context_error = None

    def _check(self, name):
        self.calls.append(name)
        if self.error:
            raise self.error

    def find(self, key):
        self._check("find")
        return self.documents.get(key)

    def query(self, collector, skip, limit):
        self._check("query")
        found = sorted((d for d in self.documents.values() if d["collector"] == collector),
                       key=lambda d: d["item"])
        return found[skip:skip + limit]

    def save(self, document):
        self._check("save")
        self.documents[document["_key"]] = document

    def delete(self, key):
        self._check("delete")
        self.documents.pop(key, None)

    def collector(self, name):
        self._check("collector")
        return self.collectors.get(name)

    def caller(self):
        self.calls.append("caller")
        if self.context_error:
            raise self.context_error
        return self.context


def put(gateway, collector, identity, state):
    document = sc.encode_record(sc.stanza_of(collector), identity or None, state, 10)
    gateway.documents[document["_key"]] = document
    return document["_key"]


def call(gateway, method, query=None, body=None, **kwargs):
    if isinstance(body, dict):
        body = json.dumps(body, ensure_ascii=False)
    return sc.handle_request(method, query, body, gateway, user="alice", now=99, **kwargs)


def message(payload):
    return payload["messages"][0]["text"]


def test_get_lists_a_collectors_records_and_an_empty_one_is_not_an_error():
    gateway = Gateway()
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert (status, payload["records"], payload["more"]) == (200, [], False)
    key = put(gateway, "orders", "", {"a": 1})
    put(gateway, "other", "", {"b": 2})
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert status == 200 and payload["records"] == [
        {"key": key, "item": "", "state": {"a": 1}, "updated": 10}]


def test_get_gives_at_most_a_hundred_records_and_says_there_are_more():
    gateway = Gateway()
    for number in range(101):
        put(gateway, "multi", '"i%03d"' % number, {"a": number})
    status, payload = call(gateway, "GET", [["collector", "multi"]])
    assert len(payload["records"]) == 100 and payload["more"] is True
    status, payload = call(gateway, "GET", [["collector", "multi"], ["skip", "100"]])
    assert len(payload["records"]) == 1 and payload["more"] is False


@pytest.mark.parametrize("query,fragment", [
    ([], "collector must be"), ([["collector", ""]], "collector must be"),
    ([["collector", "a\nb"]], "collector must be"), ([["collector", ".."]], "collector must be"),
    ([["collector", "."]], "collector must be"), ([["collector", "x" * 1025]], "collector must be"),
    ([["collector", "orders"], ["skip", "-1"]], "skip must be"),
    ([["collector", "orders"], ["skip", "x"]], "skip must be"),
])
def test_get_refuses_a_bad_query(query, fragment):
    status, payload = call(Gateway(), "GET", query)
    assert status == 400 and fragment in message(payload)


def test_a_collector_name_with_a_quote_or_operator_is_only_ever_data():
    gateway = Gateway()
    assert call(gateway, "GET", [["collector", '{"$ne": ""}']])[0] == 200


def test_set_replaces_the_collectors_state_without_merging():
    gateway = Gateway()
    put(gateway, "orders", "", {"old": 1})
    status, payload = call(gateway, "POST", body={"action": "set", "collector": "orders",
                                                   "state": {"newest": 5}})
    assert status == 200
    assert payload["record"]["state"] == {"newest": 5} and payload["record"]["updated"] == 99
    assert [d["state"] for d in gateway.documents.values()] == ['{"newest":5}']


def test_set_for_a_collector_that_does_not_exist_or_uses_discover_is_refused():
    gateway = Gateway()
    status, payload = call(gateway, "POST", body={"action": "set", "collector": "nope", "state": {}})
    assert (status, message(payload)) == (404, 'There is no collector named "nope".')
    status, payload = call(gateway, "POST", body={"action": "set", "collector": "multi", "state": {}})
    assert status == 400 and "uses discover_type, so its state is kept per discovered item" in message(payload)
    assert not gateway.documents


def test_set_with_a_key_changes_that_record_only_when_it_belongs_to_the_collector():
    gateway = Gateway()
    mine = put(gateway, "multi", '"a"', {"x": 1})
    theirs = put(gateway, "other", "", {"x": 1})
    status, payload = call(gateway, "POST", body={"action": "set", "collector": "multi", "key": mine,
                                                   "state": {"x": 2}})
    assert status == 200 and payload["record"]["item"] == '"a"'
    for key in (theirs, "0" * 64):
        status, payload = call(gateway, "POST", body={"action": "set", "collector": "multi", "key": key,
                                                       "state": {}})
        assert (status, message(payload)) == (404, 'There is no saved state with that key for collector "multi".')
    assert json.loads(gateway.documents[theirs]["state"]) == {"x": 1}


@pytest.mark.parametrize("body,fragment", [
    ({"action": "set", "collector": "orders", "state": {"a": True}}, "The value of a must be"),
    ({"action": "set", "collector": "orders", "state": {"a": None}}, "The value of a must be"),
    ({"action": "set", "collector": "orders", "state": {"a": {"b": 1}}}, "The value of a must be"),
    ({"action": "set", "collector": "orders", "state": {"a": "x" * 2049}}, "The value of a must be"),
    ({"action": "set", "collector": "orders", "state": {"a": float("inf")}}, "The value of a must be"),
    ({"action": "set", "collector": "orders", "state": {"__a": 1}}, "A state key must be"),
    ({"action": "set", "collector": "orders", "state": {"a b": 1}}, "A state key must be"),
    ({"action": "set", "collector": "orders", "state": {"k%d" % n: 1 for n in range(25)}}, "at most 24"),
    ({"action": "set", "collector": "orders", "state": [1]}, "state must be an object"),
    ({"action": "set", "collector": "orders"}, "state must be an object"),
    ({"action": "set", "collector": "orders", "state": {}, "key": "xyz"}, "key must be"),
    ({"action": "set", "collector": 5, "state": {}}, "collector must be"),
    ({"action": "drop", "collector": "orders"}, "action must be set or delete"),
    ({"collector": "orders"}, "action must be set or delete"),
    ([1], "must be a JSON object"),
    ("{not json", "not valid JSON"),
    ("", "Send a JSON object"),
])
def test_a_bad_post_is_refused_without_echoing_a_value(body, fragment):
    gateway = Gateway()
    status, payload = call(gateway, "POST", body=body if not isinstance(body, str) else None) \
        if not isinstance(body, str) else sc.handle_request("POST", [], body, gateway)
    assert status == 400 and fragment in message(payload)
    assert "xxxx" not in message(payload) and not gateway.documents


def test_a_record_over_64_kb_is_refused_and_the_body_cap_is_413():
    gateway = Gateway()
    # 24 keys of 2048 two-byte characters is over 64 KB but under the body cap.
    state = {"k%d" % n: "é" * 2048 for n in range(24)}
    status, payload = call(gateway, "POST", body={"action": "set", "collector": "orders", "state": state})
    assert status == 400 and "larger than 64 KB" in message(payload)
    limit = sc.MAX_REQUEST_BYTES
    padded = '{"action":"delete","collector":"orders"}' + " " * (limit - 40)
    assert len(padded) == limit
    assert sc.handle_request("POST", [], padded, gateway)[0] == 200
    status, payload = sc.handle_request("POST", [], padded + " ", gateway)
    assert status == 413 and str(limit + 1) in message(payload) and str(limit) in message(payload)


def test_delete_removes_one_record_or_every_record_of_a_collector():
    gateway = Gateway()
    keep = put(gateway, "other", "", {"a": 1})
    one = put(gateway, "multi", '"a"', {"a": 1})
    for number in range(130):
        put(gateway, "multi", '"i%d"' % number, {"a": 1})
    assert call(gateway, "POST", body={"action": "delete", "collector": "multi", "key": one}) == (200, {"deleted": 1})
    assert call(gateway, "POST", body={"action": "delete", "collector": "multi"}) == (200, {"deleted": 130})
    assert list(gateway.documents) == [keep]
    assert call(gateway, "POST", body={"action": "delete", "collector": "gone"}) == (200, {"deleted": 0})


def test_delete_with_another_collectors_key_is_a_404():
    gateway = Gateway()
    theirs = put(gateway, "other", "", {"a": 1})
    status, _ = call(gateway, "POST", body={"action": "delete", "collector": "orders", "key": theirs})
    assert status == 404 and theirs in gateway.documents


def test_other_methods_are_405():
    for method in ("DELETE", "PUT", None):
        status, payload = call(Gateway(), method)
        assert status == 405 and "GET" in message(payload)


def test_a_forbidden_store_is_403_with_the_role_names_and_any_other_failure_503():
    gateway = Gateway()
    gateway.error = sc.StateStoreError(403)
    for args in (("GET", [["collector", "orders"]], None),
                 ("POST", None, {"action": "delete", "collector": "orders"})):
        status, payload = call(gateway, *args)
        assert status == 403
        assert message(payload) == ("You need the admin or sc_admin role to read or change a "
                                    "collector's saved state.")
    gateway.error = sc.StateStoreError(503)
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert status == 503 and "(HTTP 503)" in message(payload) and "KV store" in message(payload)
    gateway.error = sc.StateStoreError(0)
    assert "(HTTP" not in message(call(gateway, "GET", [["collector", "orders"]])[1])


FORBIDDEN = "You need the admin or sc_admin role to read or change a collector's saved state."
NOT_PRIVILEGED = [{"roles": ["user"], "capabilities": ["search"]}, {"roles": "power"}, {}]


@pytest.mark.parametrize("context", NOT_PRIVILEGED)
@pytest.mark.parametrize("status", [404, 500, 0])
def test_any_store_refusal_of_a_caller_without_admin_or_sc_admin_is_403(context, status):
    """splunkd hides the collection from a role its ACL leaves out, and does not say 403."""
    gateway = Gateway()
    gateway.error, gateway.context = sc.StateStoreError(status), context
    for args in (("GET", [["collector", "orders"]], None),
                 ("POST", None, {"action": "delete", "collector": "orders"}),
                 ("POST", None, {"action": "set", "collector": "orders", "state": {"a": 1}})):
        status_code, payload = call(gateway, *args)
        assert (status_code, message(payload)) == (403, FORBIDDEN)


def test_a_missing_record_or_collector_is_403_for_a_caller_without_admin():
    gateway = Gateway()
    gateway.context = {"roles": ["user"], "capabilities": []}
    for body in ({"action": "delete", "collector": "orders", "key": "a" * 64},
                 {"action": "set", "collector": "orders", "key": "a" * 64, "state": {"a": 1}},
                 {"action": "set", "collector": "nosuch", "state": {"a": 1}}):
        status, payload = call(gateway, "POST", body=body)
        assert (status, message(payload)) == (403, FORBIDDEN)
    # A request the caller got wrong is still answered as such: nothing is read for it.
    gateway.calls.clear()
    assert call(gateway, "POST", body={"action": "nope", "collector": "orders"})[0] == 400
    assert gateway.calls == []


@pytest.mark.parametrize("context", [{"roles": ["sc_admin"]}, {"roles": ["user", "admin"]},
                                     {"roles": ["ops"], "capabilities": ["admin_all_objects"]}])
def test_an_admin_whose_store_failed_is_told_the_store_failed(context):
    gateway = Gateway()
    gateway.error, gateway.context = sc.StateStoreError(500), context
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert status == 503 and "(HTTP 500)" in message(payload)
    assert call(gateway, "POST", body={"action": "delete", "collector": "orders", "key": "a" * 64})[0] == 503
    gateway.error = None
    status, payload = call(gateway, "POST", body={"action": "delete", "collector": "orders", "key": "a" * 64})
    assert status == 404 and "no saved state" in message(payload)


def test_an_admin_is_told_to_restart_when_the_collection_does_not_exist_yet():
    gateway = Gateway()
    gateway.error = sc.StateStoreError(404)
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert status == 503
    assert message(payload) == ("The KV store has no restcollector_state collection yet. Restart "
                                "Splunk after installing or upgrading the app, then try again.")


def test_when_the_caller_cannot_be_looked_up_the_store_failure_is_reported():
    gateway = Gateway()
    gateway.error, gateway.context_error = sc.StateStoreError(500), sc.StateStoreError(0)
    status, payload = call(gateway, "GET", [["collector", "orders"]])
    assert status == 503 and "(HTTP 500)" in message(payload)
    gateway.context_error, gateway.context = None, "not a dict"
    assert call(gateway, "GET", [["collector", "orders"]])[0] == 503


def test_a_store_failure_is_logged_with_its_status_only():
    lines = []
    gateway = Gateway()
    gateway.error, gateway.context = sc.StateStoreError(404), {"roles": ["user"]}
    call(gateway, "GET", [["collector", "orders"]], log=lines.append)
    assert lines == ["state endpoint: alice was refused: the KV store answered HTTP 404 and the "
                     "caller holds neither admin nor sc_admin"]


def test_each_change_is_audited_without_a_value():
    lines = []
    gateway = Gateway()
    call(gateway, "POST", body={"action": "set", "collector": "orders", "state": {"tok": "s3cretvalue"}},
         log=lines.append)
    call(gateway, "POST", body={"action": "delete", "collector": "orders"}, log=lines.append)
    assert lines == ['state endpoint: alice set the saved state of collector "orders" (1 record)',
                     'state endpoint: alice deleted the saved state of collector "orders" (1 record)']
    assert not any("s3cretvalue" in line for line in lines)


# ------------------------------------------------------- lone surrogates
# JSON accepts "\ud800"; UTF-8 cannot carry it. Built at run time: pytest cannot
# rewrite an assert holding one.
LONE = "a" + chr(0xD800)


def test_a_lone_surrogate_cannot_be_held_or_observed():
    assert not sc.valid_value(LONE)
    observer = observe([{"v": LONE}, {"v": "ok"}], state_update_expression="k=v")
    assert observer.flushed == {"k": "ok"} and observer.skipped == {"k": 1}


def test_a_stored_record_holding_a_lone_surrogate_reads_as_unreadable_not_as_state():
    assert sc.decode_record({"state": '{"a":"a\\ud800"}'}) == ({}, False)


def test_set_with_a_lone_surrogate_value_is_a_400_naming_the_key():
    """It raised UnicodeEncodeError from the size check, so the endpoint answered 500."""
    gateway = Gateway()
    body = '{"action":"set","collector":"orders","state":{"cursor":"x\\ud800"}}'
    status, payload = sc.handle_request("POST", [], body, gateway)
    assert status == 400
    assert message(payload) == ("The value of cursor is not valid text (it holds an unpaired "
                                "surrogate); remove it.")
    assert not gateway.documents
    with pytest.raises(sc.RequestError):
        sc.validate_state({"cursor": LONE})


@pytest.mark.parametrize("method,query,body", [
    ("GET", [["collector", LONE]], None),
    ("POST", [], '{"action":"set","collector":"a\\ud800","state":{"k":1}}'),
    ("POST", [], '{"action":"delete","collector":"a\\ud800"}'),
])
def test_a_collector_name_with_a_lone_surrogate_is_a_400_before_the_store_is_called(
        method, query, body):
    """The adapter quotes the name into a URL, which raises; that read as a store failure."""
    gateway = Gateway()
    status, payload = sc.handle_request(method, query, body, gateway)
    assert status == 400 and "collector must be" in message(payload)
    assert gateway.calls == []


# ------------------------------------------- view, change and delete (#223)

class Runs:
    """A stand-in for ``RunMarkers``: the collectors that are running now."""

    def __init__(self, *names):
        self.names = set(names)
        self.asked = []

    def running(self, collector, now):
        self.asked.append((collector, now))
        return collector in self.names


def post(gateway, body, **kwargs):
    return call(gateway, "POST", body=body, **kwargs)


def get(gateway, name="orders", **kwargs):
    return call(gateway, "GET", [["collector", name]], **kwargs)[1]


def test_get_says_what_a_page_needs_to_draw_the_panel():
    gateway = Gateway({"orders": collector_info(update="newest=data.n"),
                       "multi": collector_info(discover=True, update="cursor=c,newest=n"),
                       "off": collector_info(tracking="false", update=""),
                       "bad": collector_info(update="oops"),
                       "ro": collector_info(can_write=False),
                       "stopped": collector_info(disabled=True)})
    runs = Runs("orders", "stopped")
    base = {"exists": True, "can_edit": True, "tracking": True, "discover": False,
            "keys": ["newest"], "running": False, "problem": None}
    expected = {
        "orders": dict(base, running=True),
        "multi": dict(base, discover=True, keys=["cursor", "newest"]),
        "off": dict(base, tracking=False, keys=[]),
        "ro": dict(base, can_edit=False, keys=["a", "cursor", "k", "newest", "old", "tok", "x"]),
        "stopped": dict(base, keys=["a", "cursor", "k", "newest", "old", "tok", "x"]),
        "gone": {"exists": False, "can_edit": False, "tracking": False, "discover": False,
                 "keys": [], "running": False, "problem": None},
    }
    for name, fields in expected.items():
        answer = get(gateway, name, runs=runs)
        assert {key: answer[key] for key in fields} == fields, name
    bad = get(gateway, "bad", runs=runs)
    assert bad["tracking"] is False and bad["keys"] == []
    assert bad["problem"].startswith("state_update_expression: entry 1 must be key=path")


def test_get_without_run_markers_never_says_running():
    assert get(Gateway())["running"] is False


def test_set_by_a_caller_without_write_access_to_the_input_is_403_and_changes_nothing():
    gateway = Gateway({"orders": collector_info(can_write=False)})
    key = put(gateway, "orders", "", {"a": 1})
    status, payload = post(gateway, {"action": "set", "collector": "orders", "state": {"a": 2}})
    assert (status, message(payload)) == (403, sc.READ_ONLY)
    status, payload = post(gateway, {"action": "delete", "collector": "orders"})
    assert (status, message(payload)) == (403, sc.READ_ONLY)
    status, payload = post(gateway, {"action": "delete", "collector": "orders", "key": key})
    assert status == 403 and "write access to the collector's input" in message(payload)
    assert json.loads(gateway.documents[key]["state"]) == {"a": 1}
    assert "save" not in gateway.calls and "delete" not in gateway.calls


def test_a_caller_who_may_not_read_state_at_all_is_not_told_they_could_see_it():
    """READ_ONLY says 'you can see this'; for a caller holding neither admin nor sc_admin it would be false."""
    gateway = Gateway({"orders": collector_info(can_write=False)})
    key = put(gateway, "orders", "", {"a": 1})
    gateway.context = {"roles": ["user"], "capabilities": []}
    for body in ({"action": "set", "collector": "orders", "state": {"a": 2}},
                 {"action": "delete", "collector": "orders"},
                 {"action": "delete", "collector": "orders", "key": key}):
        status, payload = post(gateway, body)
        assert (status, message(payload)) == (403, sc.FORBIDDEN), body
    assert json.loads(gateway.documents[key]["state"]) == {"a": 1}


def test_set_with_a_key_the_collector_does_not_keep_is_400_naming_the_key_and_the_kept_ones():
    gateway = Gateway({"orders": collector_info(update="newest=n,cursor=c")})
    status, payload = post(gateway, {"action": "set", "collector": "orders",
                                     "state": {"newest": 1, "bogus": 2}})
    assert status == 400
    assert message(payload) == ("bogus is not a key this collector keeps (state_update_expression "
                                "keeps: cursor, newest). Remove it, or add it to "
                                "state_update_expression in Edit.")
    assert not gateway.documents
    assert post(gateway, {"action": "set", "collector": "orders", "state": {"newest": 1}})[0] == 200
    assert post(gateway, {"action": "set", "collector": "orders", "state": {}})[0] == 200


def test_set_for_a_key_of_a_discovered_item_is_held_to_the_same_shape():
    gateway = Gateway({"multi": collector_info(discover=True, update="cursor=c")})
    key = put(gateway, "multi", '"a"', {"cursor": 1})
    status, payload = post(gateway, {"action": "set", "collector": "multi", "key": key,
                                     "state": {"nope": 1}})
    assert status == 400 and "nope is not a key this collector keeps" in message(payload)
    assert post(gateway, {"action": "set", "collector": "multi", "key": key,
                          "state": {"cursor": 2}})[0] == 200


def test_a_key_left_from_an_older_expression_must_be_removed_before_saving():
    gateway = Gateway({"orders": collector_info(update="newest=n")})
    put(gateway, "orders", "", {"newest": 1, "old": 2})
    status, payload = post(gateway, {"action": "set", "collector": "orders",
                                     "state": {"newest": 5, "old": 2}})
    assert status == 400 and message(payload).startswith("old is not a key this collector keeps")


def test_set_is_refused_when_tracking_is_off_but_delete_still_clears_leftovers():
    gateway = Gateway({"orders": collector_info(tracking="false", update="")})
    key = put(gateway, "orders", "", {"a": 1})
    status, payload = post(gateway, {"action": "set", "collector": "orders", "state": {}})
    assert status == 400
    assert message(payload) == ('Saved state is off for "orders" (state_tracking), so a run would '
                                "not use it. Turn on state tracking in Edit to keep state.")
    assert post(gateway, {"action": "delete", "collector": "orders"}) == (200, {"deleted": 1})
    assert key not in gateway.documents


def test_set_is_refused_when_the_collectors_own_state_settings_are_invalid():
    gateway = Gateway({"orders": collector_info(update="newest=n=m")})
    status, payload = post(gateway, {"action": "set", "collector": "orders", "state": {}})
    assert status == 400
    assert message(payload) == ('The state settings of "orders" need attention: '
                                "state_update_expression: newest: the path must not contain =. "
                                "Fix them in Edit, then try again.")


def test_set_and_delete_are_409_while_a_run_is_going_and_change_nothing():
    gateway = Gateway()
    key = put(gateway, "orders", "", {"a": 1})
    runs = Runs("orders")
    for body in ({"action": "set", "collector": "orders", "state": {"a": 2}},
                 {"action": "delete", "collector": "orders"},
                 {"action": "delete", "collector": "orders", "key": key}):
        status, payload = post(gateway, body, runs=runs)
        assert status == 409
        assert message(payload) == ('"orders" is running now, so its saved state was not changed. '
                                    "Try again when the run has ended (Refresh shows when), or "
                                    "disable the collector first.")
    assert json.loads(gateway.documents[key]["state"]) == {"a": 1}
    assert post(gateway, {"action": "set", "collector": "orders", "state": {"a": 2}},
                runs=Runs("other"))[0] == 200


def test_a_disabled_collector_is_never_running_whatever_its_marker_says():
    gateway = Gateway({"orders": collector_info(disabled=True)})
    runs = Runs("orders")
    assert post(gateway, {"action": "set", "collector": "orders", "state": {"a": 1}}, runs=runs)[0] == 200
    assert post(gateway, {"action": "delete", "collector": "orders"}, runs=runs) == (200, {"deleted": 1})


def test_delete_of_a_collector_that_no_longer_exists_clears_its_leftovers_even_during_a_marker():
    gateway = Gateway({})
    put(gateway, "gone", "", {"a": 1})
    assert post(gateway, {"action": "delete", "collector": "gone"}, runs=Runs("gone")) == (
        200, {"deleted": 1})


def test_set_with_a_stale_updated_is_409_and_with_the_current_one_is_saved():
    gateway = Gateway()
    put(gateway, "orders", "", {"a": 1})  # updated is 10
    stale = {"action": "set", "collector": "orders", "state": {"a": 2}, "updated": 9}
    status, payload = post(gateway, stale)
    assert status == 409
    assert message(payload) == ('The saved state of "orders" changed after you opened it (a run or '
                                "someone else wrote it); nothing was saved. Refresh to see the "
                                "current values, then make your change again.")
    assert post(gateway, dict(stale, updated=10))[0] == 200
    # The record is now 99. A page that opened with no record says null, and a record exists now.
    assert post(gateway, dict(stale, updated=None))[0] == 409
    assert post(gateway, {"action": "set", "collector": "orders", "state": {"a": 3}})[0] == 200


def test_updated_null_is_accepted_when_there_is_no_record_and_a_float_store_value_compares_whole():
    gateway = Gateway()
    assert post(gateway, {"action": "set", "collector": "orders", "state": {}, "updated": None})[0] == 200
    document = next(iter(gateway.documents.values()))
    document["updated"] = 10.0
    assert post(gateway, {"action": "set", "collector": "orders", "state": {}, "updated": 10})[0] == 200
    next(iter(gateway.documents.values()))["updated"] = "garbage"
    assert post(gateway, {"action": "set", "collector": "orders", "state": {}, "updated": 10})[0] == 409
    assert post(gateway, {"action": "set", "collector": "orders", "state": {}, "updated": None})[0] == 200


@pytest.mark.parametrize("updated", [True, False, "10", -1, 10 ** 12 + 1, 1.5, [1], {"a": 1}, 10 ** 400])
def test_updated_that_is_not_a_whole_number_a_get_could_answer_is_400(updated):
    gateway = Gateway()
    status, payload = post(gateway, {"action": "set", "collector": "orders", "state": {"a": 1},
                                     "updated": updated})
    assert status == 400 and message(payload) == "updated must be the number a GET answered, or null."
    assert not gateway.documents


def test_set_with_a_stored_update_of_the_wrong_shape_does_not_crash():
    gateway = Gateway()
    key = put(gateway, "orders", "", {"a": 1})
    for stored in (float("inf"), float("nan"), 10 ** 400, None, [1], True):
        gateway.documents[key]["updated"] = stored
        status, _ = post(gateway, {"action": "set", "collector": "orders", "state": {}, "updated": 5})
        assert status == 409


def test_a_collector_info_of_the_wrong_shape_is_a_403_or_400_never_a_crash():
    gateway = Gateway({"orders": {"discover": False}})
    status, _ = post(gateway, {"action": "set", "collector": "orders", "state": {}})
    assert status == 403
    assert get(gateway)["can_edit"] is False and get(gateway)["tracking"] is False


# ----------------------------------------- a dotted key: a name that holds a dot


def test_state_reads_a_value_under_a_dotted_key():
    observer = observe([{"@odata.etag": "e1", "meta": {"x.y": 7}}],
                       state_update_expression="e=@odata.etag,n=meta.x.y,none=meta.z")
    assert observer.flushed == {"e": "e1", "n": 7}


# ------------------------------------------------- what a test run says about the order

def seen(values, **raw):
    observer = sc.Observer(settings(**raw))
    for value in values:
        observer.observe({"n": value}, 1700000000)
    return observer.out_of_order()


@pytest.mark.parametrize("values,greatest,least", [
    ([1, 2, 3], set(), {"number"}),
    ([3, 2, 1], {"number"}, set()),
    ([2], set(), set()),
    ([2, 2, 2], set(), set()),
    ([1, 1.0], set(), set()),
    ([1, 3, 2], {"number"}, {"number"}),
    (["a", "b"], set(), {"text"}),
    (["b", "a"], {"text"}, set()),
    ([1, 2, "3"], {"mixed"}, {"number", "mixed"}),
    (["1", 2, 3], {"mixed"}, {"mixed", "number"}),
    ([1, None, True, [1], 2], set(), {"number"}),
])
def test_out_of_order_says_how_the_values_of_an_ordered_key_went_against_its_rule(values, greatest, least):
    for rule, why in (("greatest", greatest), ("least", least)):
        expected = {"k": why} if why else {}
        assert seen(values, state_update_expression="k=n", state_merge_expression="k=" + rule) == expected, rule


def test_out_of_order_leaves_out_a_latest_written_key_and_one_read_from_the_event_time():
    observer = sc.Observer(settings(state_update_expression="c=n,seen=_time,top=n",
                                    state_merge_expression="seen=greatest,top=greatest"))
    observer.observe({"n": 2}, 20)
    observer.observe({"n": 1}, 10)
    assert observer.out_of_order() == {"top": {"number"}}


ORDER = ("the records are not in the order %s needs: the %s value first, over all pages. In another order, a run "
         "that fails part-way or stops at a page limit can make the next run skip records or collect some again. "
         "Ask the API for that order, for example with a sort parameter.")
TEXT = ("Text is compared character by character, so the text 10 comes before the text 9. For numbers sent as text, "
        "name a field that holds a number in state_update_expression instead.")
MIXED = ("values change between number and text, which %s cannot compare, so the saved value can be the wrong one. "
         "In state_update_expression, name a field that is always a number or always text.")


@pytest.mark.parametrize("rule,first", [("greatest", "smallest"), ("least", "largest")])
def test_the_order_note_says_each_reason(rule, first):
    order, both = ORDER % (rule, first), MIXED % rule
    assert sc.order_note("k", rule, {"number"}) == "State key k: " + order
    assert sc.order_note("k", rule, {"text"}) == "State key k: %s %s" % (order, TEXT)
    assert sc.order_note("k", rule, {"mixed"}) == "State key k: its " + both
    assert sc.order_note("k", rule, {"number", "mixed"}) == "State key k: %s Its %s" % (order, both)
    assert sc.order_note("k", rule, {"number", "text", "mixed"}) == "State key k: %s %s Its %s" % (order, TEXT, both)


@pytest.mark.parametrize("items,found", [(1, " (1 discovered item)"), (2, " (2 discovered items)")])
def test_the_order_note_counts_the_discovered_items(items, found):
    assert sc.order_note("k", "greatest", {"mixed"}, items).startswith("State key k%s: its values" % found)


def test_the_longest_order_note_is_whole_in_an_answer_and_never_recommends_latest_written():
    # The answer cuts a sentence at 1,024 characters (testruncore._line).
    longest = sc.order_note("k" * 64, "greatest", {"number", "text", "mixed"}, 3)
    assert len(longest) < 1024
    assert "latest_written" not in longest
