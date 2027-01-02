"""Unit tests of saved state in a run of the input: first run, partial failure, discover, store failures."""
import json
import os
import re

import pytest

import restcollector as rc
import restcollector_core as core
import restcollector_statecore as sc
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    API, HOST, NOW, STANZA, FakeTime, FakeWriter, Reply, Transport, env, error_lines, log_text,
    page_reply, reply_json, state_file, urls)

MARKER = "marker-value-9f3a"


class Store:
    """An in-memory KV store with the adapter's interface, and hooks to break it."""

    def __init__(self):
        self.documents = {}
        self.finds = []
        self.saves = []
        self.fail_find = None
        self.fail_save = None
        self.before_find = None  # called with the key: simulates a change made meanwhile

    def find(self, key):
        self.finds.append(key)
        if self.before_find:
            self.before_find(key)
        if self.fail_find:
            raise self.fail_find
        return self.documents.get(key)

    def save(self, document):
        if self.fail_save:
            raise self.fail_save
        self.saves.append(document)
        self.documents[document["_key"]] = document

    def state(self, identity=None):
        document = self.documents.get(sc.record_key(STANZA, identity))
        return sc.decode_record(document)[0] if document else None


def tracked(env, transport, params=None, store=None, writer=None, fake=None, now=NOW, opened=None,
            flush=None):
    params = dict({"collect_url": API, "interval": "60", "state_tracking": "true"}, **(params or {}))
    store = Store() if store is None else store
    writer = writer or FakeWriter()
    fake = fake or FakeTime()

    def open_store():
        if opened is not None:
            opened.append(1)
        return store
    ok = rc.collect(STANZA, params, env["checkpoints"], writer, opener=transport, now=now,
                    flush=flush or (lambda: None), clock=fake.clock, wall=fake.wall, stop=fake,
                    open_store=open_store)
    return ok, writer, store


def test_with_tracking_off_the_store_is_never_opened_and_requests_are_unchanged(env):
    opened = []
    transport = Transport(Reply(b'[{"id":1}]'))
    ok, writer, store = tracked(env, transport, {"state_tracking": "false"}, opened=opened)
    assert ok and not opened and not store.finds and not store.saves
    assert [e.data for e in writer.events] == ['{"id":1}']
    assert urls(transport) == [API]
    assert "state saved" not in log_text(env)


def test_the_default_saves_the_runs_end_as_latestTime(env):
    ok, writer, store = tracked(env, Transport(Reply(b'[{"id":1}]')))
    assert ok
    assert store.state() == {"latestTime": NOW}
    assert {e.time for e in writer.events} == {str(NOW)}
    document = store.saves[0]
    assert document["collector"] == "my_collector" and document["item"] == "" and document["updated"] == NOW
    assert "1 record; state saved in" in log_text(env)


def test_nothing_collected_writes_nothing(env):
    ok, _, store = tracked(env, Transport(Reply(b"[]")))
    assert ok and store.saves == [] and "state saved" not in log_text(env)


PARAMS = {"collect_params": '[{"name":"since","value":"${state.newest|default(\\"0\\")}"}]',
          "state_update_expression": "newest=epoch", "state_merge_expression": "newest=greatest"}


def since(transport, number):
    return dict(__import__("urllib.parse").parse.parse_qsl(
        __import__("urllib.parse").parse.urlsplit(transport.requests[number][0].full_url).query))["since"]


def test_the_first_run_sends_an_empty_state_and_the_second_the_saved_value(env):
    first = Transport(Reply(b'[{"epoch":5},{"epoch":9},{"epoch":7}]'))
    ok, _, store = tracked(env, first, PARAMS)
    assert ok and since(first, 0) == "0" and store.state() == {"newest": 9}
    second = Transport(Reply(b'[{"epoch":12}]'))
    ok, _, store = tracked(env, second, PARAMS, store=store)
    assert ok and since(second, 0) == "9" and store.state() == {"newest": 12}


class Ordered(Transport):
    """An API of six records that answers those whose value is after ``since``, two a page, in one order."""

    def __init__(self, newest_first, values):
        super().__init__()
        self.newest_first = newest_first
        self.values = values

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        after = int(since(self, -1))
        ids = sorted((n for n, value in enumerate(self.values, 1) if value > after), reverse=self.newest_first)
        return reply_json({"items": [{"id": n, "epoch": self.values[n - 1]} for n in ids[:2]],
                           "next": "more" if len(ids) > 2 else None})


UNIQUE = (1, 2, 3, 4, 5, 6)
LATEST_TIME = {"collect_params": PARAMS["collect_params"].replace("newest", "latestTime")}


@pytest.mark.parametrize("state,newest_first,values,indexed", [
    (PARAMS, False, UNIQUE, [1, 2, 3, 4, 5, 6]),
    (PARAMS, True, UNIQUE, [6, 5]),
    # Record 3 has the value of record 2, the last one of the first page: what comes after it is record 4.
    (PARAMS, False, (1, 2, 2, 4, 5, 6), [1, 2, 4, 5, 6]),
    # The default expressions save the end of the run, which is after every record left.
    (LATEST_TIME, False, UNIQUE, [1, 2]),
], ids=["oldest-first", "newest-first", "shared-value", "default-latestTime"])
def test_pages_left_at_page_limit_are_reached_later_only_from_a_saved_value_oldest_first(
        env, state, newest_first, values, indexed):
    # The README's exception to "not collected later" (Pagination, Limits), and its limits.
    params = dict(state, data_field="items", pagination_type="response_body", response_attribute="next",
                  page_limit="1")
    store, got, messages = Store(), [], []
    for _ in range(4):
        ok, writer, _ = tracked(env, Ordered(newest_first, values), params, store=store)
        assert ok
        got += [json.loads(event.data)["id"] for event in writer.events]
        with open(os.path.join(env["checkpoints"], core.status_name(STANZA)), encoding="utf-8") as handle:
            messages.append(core.decode_last_run(handle.read())["message"])
    assert got == indexed
    assert messages[0] == "Incomplete: stopped at page_limit" and messages[-1] == ""


def test_a_value_that_went_backwards_does_not_move_a_greatest_key(env):
    store = Store()
    tracked(env, Transport(Reply(b'[{"epoch":50}]')), PARAMS, store=store)
    tracked(env, Transport(Reply(b'[{"epoch":20}]')), PARAMS, store=store)
    assert store.state() == {"newest": 50}


def test_a_page_that_fails_still_saves_the_pages_that_were_indexed(env):
    transport = Transport(page_reply([{"e": 4}, {"e": 8}], "/records?c=1"), Reply(b"x", status=500))
    ok, writer, store = tracked(env, transport, {
        "data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url",
        "state_update_expression": "top=e", "state_merge_expression": "top=greatest"})
    assert not ok and len(writer.events) == 2
    assert store.state() == {"top": 8}
    assert "state saved for what was indexed before the failure" in log_text(env)
    assert not __import__("os").path.exists(state_file(env))  # the time range did not move


def test_records_written_but_not_flushed_never_reach_the_state(env):
    calls = []

    def flush():
        calls.append(1)
        raise OSError("sink closed")
    ok, writer, store = tracked(env, Transport(Reply(b'[{"e":3}]')), {"state_update_expression": "top=e"},
                                flush=flush)
    assert not ok and len(writer.events) == 1 and store.saves == []


def test_state_is_only_what_was_flushed_page_by_page(env):
    pages = Transport(page_reply([{"e": 1}], "/records?c=1"), page_reply([{"e": 2}], None))
    seen = []
    store = Store()
    ok, _, _ = tracked(env, pages, {"data_field": "items", "pagination_type": "response_body",
                                    "response_attribute": "next_url", "state_update_expression": "top=e"},
                       store=store, flush=lambda: seen.append(dict(store.documents)))
    assert ok and store.state() == {"top": 2}
    assert seen[-1] == {}  # nothing is written until the collect ends


def test_a_value_that_is_not_text_or_a_number_is_skipped_with_one_warning_per_key(env):
    body = json.dumps([{"v": True}, {"v": [1]}, {"v": "ok"}, {"v": {"a": 1}}]).encode()
    ok, _, store = tracked(env, Transport(Reply(body)), {"state_update_expression": "k=v"})
    assert ok and store.state() == {"k": "ok"}
    warnings = [line for line in log_text(env).splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and "state key k: 3 values were skipped" in warnings[0]
    assert "ok" not in warnings[0].split("skipped")[0].split("k:")[1]


def test_a_read_failure_fails_the_run_before_any_request(env):
    store = Store()
    store.fail_find = sc.StateStoreError(503)
    transport = Transport()
    ok, writer, _ = tracked(env, transport, store=store)
    assert not ok and transport.requests == [] and writer.events == []
    assert ("collector my_collector: failed: the saved state could not be read (the KV store "
            "answered HTTP 503); nothing was collected") in log_text(env)


def test_a_missing_collection_fails_the_run_before_any_request_and_says_to_restart(env):
    """Taken as a first run, it would index the window, fail to save and repeat on every run."""
    store = Store()
    store.fail_find = sc.StateStoreError(404)
    transport = Transport()
    ok, writer, _ = tracked(env, transport, store=store)
    assert not ok and transport.requests == [] and writer.events == []
    assert ("collector my_collector: failed: the saved state could not be read: the KV store has no "
            "restcollector_state collection yet; restart Splunk after installing or upgrading the "
            "app. Nothing was collected") in log_text(env)
    assert not __import__("os").path.exists(state_file(env))


def test_state_that_would_not_fit_saves_what_does_and_the_run_succeeds(env):
    """Keys set through the endpoint fill the record: the run's own key is not saved, it says
    so once, and the run and its time range go on instead of failing on every run."""
    store = Store()
    key = sc.record_key(STANZA)
    kept = {"k%d" % n: "x" * 2000 for n in range(24)}
    store.documents[key] = sc.encode_record(STANZA, None, kept, 1)
    ok, writer, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), store=store)
    assert ok and len(writer.events) == 1 and store.state() == kept
    assert __import__("os").path.exists(state_file(env))
    warnings = [line for line in log_text(env).splitlines() if "WARNING" in line]
    assert len(warnings) == 1
    assert ("collector my_collector: state key latestTime was not saved: it would put the saved "
            "state over 24 keys or 64 KB; the key keeps its old value.") in warnings[0]


def test_a_key_that_does_not_fit_for_several_items_is_counted_once(env):
    store = Store()
    kept = {"k%d" % n: "x" * 2000 for n in range(24)}
    for identity in ('"a"', '"b"'):
        store.documents[sc.record_key(STANZA, identity)] = sc.encode_record(STANZA, identity, kept, 1)
    ok, _, _ = tracked(env, Transport(Reply(b'[{"n":3}]'), Reply(b'[{"n":8}]')), DISCOVER, store=store)
    assert ok
    warnings = [line for line in log_text(env).splitlines() if "WARNING" in line]
    assert len(warnings) == 1 and "state key top was not saved for 2 discovered items" in warnings[0]


def test_an_unopenable_store_is_a_read_failure_too(env):
    transport = Transport()
    params = dict({"collect_url": API, "state_tracking": "true"})
    ok = rc.collect(STANZA, params, env["checkpoints"], FakeWriter(), opener=transport, now=NOW,
                    flush=lambda: None, open_store=None)
    assert not ok and transport.requests == []
    assert "the saved state could not be read" in log_text(env)


def test_a_write_failure_fails_the_run_and_the_time_range_does_not_move(env):
    store = Store()
    store.fail_save = sc.StateStoreError(500)
    ok, writer, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), store=store)
    assert not ok and len(writer.events) == 1
    assert ("failed: the saved state could not be written (the KV store answered HTTP 500); the next "
            "run may collect this run's records again") in log_text(env)
    assert not __import__("os").path.exists(state_file(env))


def test_an_unreadable_stored_record_is_ignored_with_a_warning(env):
    store = Store()
    store.documents[sc.record_key(STANZA)] = {"_key": sc.record_key(STANZA), "state": "garbage"}
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), store=store)
    assert ok and store.state() == {"latestTime": NOW}
    assert "the saved state of this collector could not be read and was ignored" in log_text(env)


def test_a_change_made_through_the_endpoint_during_the_run_is_respected(env):
    store = Store()
    key = sc.record_key(STANZA)
    store.documents[key] = sc.encode_record(STANZA, None, {"latestTime": 10 ** 12, "cursor": "a"}, 1)
    calls = []

    def hook(_key):
        calls.append(1)
        if len(calls) == 2:  # the read before the write: the admin set it meanwhile
            store.documents[key] = sc.encode_record(STANZA, None, {"latestTime": 10 ** 12, "cursor": "b"}, 2)
    store.before_find = hook
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), store=store)
    assert ok and store.state() == {"latestTime": 10 ** 12, "cursor": "b"}


def test_a_record_deleted_during_the_run_gets_only_this_runs_values(env):
    store = Store()
    key = sc.record_key(STANZA)
    store.documents[key] = sc.encode_record(STANZA, None, {"latestTime": 10 ** 12, "other": 1}, 1)
    calls = []

    def hook(_key):
        calls.append(1)
        if len(calls) == 2:
            store.documents.pop(key, None)
    store.before_find = hook
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), store=store)
    assert ok and store.state() == {"latestTime": NOW}


def test_no_value_is_ever_logged(env):
    body = json.dumps([{"tok": MARKER, "id": 1}]).encode()
    store = Store()
    ok, _, _ = tracked(env, Transport(Reply(body)), {"state_update_expression": "tok=tok"}, store=store)
    assert ok and store.state() == {"tok": MARKER}
    store.fail_save = sc.StateStoreError(500)
    tracked(env, Transport(Reply(body)), {"state_update_expression": "tok=tok,x=tok"}, store=store)
    assert MARKER not in log_text(env)


def test_a_state_value_goes_into_the_next_request_and_a_bad_one_is_refused_at_render(env):
    store = Store()
    tracked(env, Transport(Reply(b'[{"c":"a b&c=d"}]')), {"state_update_expression": "cursor=c"}, store=store)
    transport = Transport(Reply(b"[]"))
    ok, _, _ = tracked(env, transport, {"state_update_expression": "cursor=c",
                                        "collect_url": API + "?q=${state.cursor|urlencode}"},
                       store=store)
    assert ok and "q=a%20b%26c%3Dd" in transport.requests[0][0].full_url
    store.documents[sc.record_key(STANZA)] = sc.encode_record(STANZA, None, {"cursor": "caf\u00e9"}, 1)
    transport = Transport(Reply(b"[]"))
    ok, _, _ = tracked(env, transport, {"collect_headers": '[{"name":"X-C","value":"${state.cursor}"}]'},
                       store=store)
    assert not ok and transport.requests == []


# --------------------------------------------------------------- discover

ITEMS = "https://%s/items" % HOST
RECORD_URL = "https://%s/records/${id|urlencode}" % HOST
DISCOVER = {"collect_url": RECORD_URL, "discover_type": "item_list",
            "discover_items": json.dumps([{"id": "a", "v": 1}, {"id": "b", "v": 2}]),
            "state_update_expression": "top=n", "state_merge_expression": "top=greatest"}


def test_each_discovered_item_has_its_own_record_keyed_by_its_id(env):
    transport = Transport(Reply(b'[{"n":3}]'), Reply(b'[{"n":8}]'))
    ok, _, store = tracked(env, transport, DISCOVER)
    assert ok
    assert store.state('"a"') == {"top": 3} and store.state('"b"') == {"top": 8}
    assert store.state() is None
    assert {d["item"] for d in store.documents.values()} == {'"a"', '"b"'}
    assert "GET 2 records from 2 discovered items; state saved for 2 items in" in log_text(env)


def test_an_item_whose_other_fields_change_keeps_its_state_and_sends_it(env):
    store = Store()
    tracked(env, Transport(Reply(b'[{"n":3}]'), Reply(b"[]")), DISCOVER, store=store)
    changed = dict(DISCOVER, discover_items=json.dumps([{"id": "a", "v": 99}]),
                   collect_params='[{"name":"since","value":"${state.top}"}]')
    transport = Transport(Reply(b"[]"))
    ok, _, _ = tracked(env, transport, changed, store=store)
    assert ok and since(transport, 0) == "3"


def test_one_failed_item_still_saves_the_others_and_the_range_does_not_move(env):
    transport = Transport(Reply(b'[{"n":3}]'), Reply(b"x", status=500))
    ok, _, store = tracked(env, transport, DISCOVER)
    assert not ok and store.state('"a"') == {"top": 3} and store.state('"b"') is None
    assert "1 of 2 discovered items collected, 1 failed; 1 record; state saved for 1 item; the time range" in log_text(env)


def test_a_failed_item_that_indexed_a_page_saves_that_page(env):
    transport = Transport(page_reply([{"n": 5}, {"n": 6}], "/r?c=1"), Reply(b"x", status=500), Reply(b"[]"))
    ok, _, store = tracked(env, transport, dict(DISCOVER, data_field="items", pagination_type="response_body",
                                                response_attribute="next_url"))
    assert not ok and store.state('"a"') == {"top": 6}


def test_items_saving_while_the_store_changes_keep_the_merged_value(env):
    """Concurrent discovered items: the write merges into the record as it is then."""
    store = Store()
    key_a = sc.record_key(STANZA, '"a"')
    store.documents[key_a] = sc.encode_record(STANZA, '"a"', {"top": 5}, 1)
    seen = []

    def hook(key):
        seen.append(key)
        # Between item a's read and its write another run saved a higher value.
        if key == key_a and seen.count(key_a) == 2:
            store.documents[key_a] = sc.encode_record(STANZA, '"a"', {"top": 40}, 2)
    store.before_find = hook
    transport = Transport(Reply(b'[{"n":9}]'), Reply(b'[{"n":2}]'))
    ok, _, _ = tracked(env, transport, DISCOVER, store=store)
    assert ok and store.state('"a"') == {"top": 40} and store.state('"b"') == {"top": 2}
    assert len(store.saves) == 1  # a's merge changed nothing, so nothing was written for it


def test_a_store_that_cannot_be_read_ends_a_discover_run_at_once(env):
    store = Store()
    store.fail_find = sc.StateStoreError(503)
    transport = Transport()
    ok, _, _ = tracked(env, transport, DISCOVER, store=store)
    assert not ok and transport.requests == [] and len(store.finds) == 1
    assert "failed: the saved state could not be read (the KV store answered HTTP 503)" in log_text(env)


def test_a_store_that_cannot_be_written_ends_a_discover_run_at_once(env):
    store = Store()
    store.fail_save = sc.StateStoreError(503)
    transport = Transport(Reply(b'[{"n":3}]'), Reply(b'[{"n":8}]'))
    ok, _, _ = tracked(env, transport, DISCOVER, store=store)
    assert not ok and len(transport.requests) == 1
    assert "the saved state could not be written" in log_text(env)


# --------------------------------------------------------------- settings

def refused_input(**params):
    with pytest.raises(core.SettingError) as caught:
        core.parse_settings(dict({"collect_url": API}, **params))
    return str(caught.value)


@pytest.mark.parametrize("where", ["collect_url", "collect_params", "collect_headers", "collect_body"])
def test_state_placeholders_need_state_tracking(where):
    raw = {"collect_url": API + "?a=${state.x}"} if where == "collect_url" else {
        "collect_params": '[{"name":"a","value":"${state.x}"}]',
        "collect_headers": '[{"name":"X-A","value":"${state.x}"}]',
        "collect_method": "post_with_body", "collect_body": "${state.x}"}
    if where != "collect_url":
        raw = {where: raw[where], **({"collect_method": "post_with_body"} if where == "collect_body" else {})}
    with pytest.raises(core.SettingError) as caught:
        core.parse_settings(dict({"collect_url": API}, **raw))
    assert "uses ${state.<key>}, which needs state_tracking = true" in str(caught.value)
    parsed = core.parse_settings(dict({"collect_url": API, "state_tracking": "true"}, **raw))
    assert parsed.state


def test_a_bare_state_and_a_deeper_path_are_refused_even_when_tracking_is_on():
    on = {"state_tracking": "true"}
    with pytest.raises(core.SettingError, match=r"uses \$\{state\} without a key; write \$\{state.<key>\}"):
        core.parse_settings(dict(on, collect_url=API + "?a=${state}"))
    with pytest.raises(core.SettingError, match="a saved state value has no fields; use"):
        core.parse_settings(dict(on, collect_url=API + "?a=${state.a.b}"))
    with pytest.raises(core.SettingError, match="state_tracking"):
        core.parse_settings(dict(on, state_tracking="maybe", collect_url=API))


def test_the_discover_request_and_sign_in_settings_refuse_state():
    base = {"collect_url": API, "state_tracking": "true", "discover_type": "http_request"}
    with pytest.raises(core.SettingError, match="discover_url: .*which the discover request cannot use"):
        rc.discovercore.parse_discover(
            dict(base, discover_url=ITEMS + "?a=${state.x}"),
            core.parse_settings(dict(base, discover_url=ITEMS), item_fields=True), None)
    with pytest.raises(core.SettingError, match="login_body: .*sign-in settings cannot use"):
        rc.auth_core.parse_account(
            dict(authentication="login", username="u", login_url=API,
                 login_body="a=${state.x}", token_attribute="t"))


def test_validate_input_refuses_a_bad_state_setting_naming_it():
    class Definition:
        metadata = {"name": "x"}
        parameters = {"collect_url": API, "state_tracking": "true", "state_merge_expression": "a=greatest"}
    with pytest.raises(ValueError, match="state_merge_expression: a is not a key"):
        rc.RestCollector().validate_input(Definition)


def test_a_failed_run_does_not_save_a_key_read_from_the_event_time(env):
    """latestTime is the end of the whole window: saved after a failure it would make the next
    run skip what the failed page never delivered. A cursor read from the records is kept."""
    transport = Transport(page_reply([{"e": 3}, {"e": 4}], "/records?c=1"), Reply(b"x", status=500))
    ok, writer, store = tracked(env, transport, {
        "data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url",
        "state_update_expression": "latestTime=_time,top=e",
        "state_merge_expression": "top=greatest"})
    assert not ok and len(writer.events) == 2
    assert store.state() == {"top": 4}
    only_time = Transport(page_reply([{"e": 4}], "/records?c=1"), Reply(b"x", status=500))
    ok, _, store = tracked(env, only_time, {"data_field": "items", "pagination_type": "response_body",
                                            "response_attribute": "next_url"})
    assert not ok and store.saves == []


def test_a_long_item_is_known_by_its_hash():
    big = {"name": "x" * 5000}
    identity = sc.item_identity(big)
    assert identity.startswith("#") and len(identity) == 65
    assert identity == sc.item_identity(dict(big))


# ------------------------------------------------ the run-in-progress marker (#223)

def marker_path(env):
    return os.path.join(env["checkpoints"], core.running_name(STANZA))


def test_with_tracking_on_a_marker_exists_while_the_run_is_going_and_is_gone_after_it(env):
    seen = []

    def flush():
        # Called after a page was written, in the middle of the run.
        with open(marker_path(env), encoding="utf-8") as handle:
            seen.append(handle.read())
    fake = FakeTime()
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), fake=fake, flush=flush)
    assert ok and seen
    data = json.loads(seen[0])
    assert data["pid"] == os.getpid() and data["started"] == NOW
    # Until the run's time limit (0.9 of the 60 s interval), one whole response started inside it
    # (600 s) and a minute of slack.
    assert data["until"] == NOW + 54 + 600 + core.RUNNING_SLACK_SECONDS
    assert not os.path.exists(marker_path(env))
    assert not [name for name in os.listdir(env["checkpoints"]) if name.endswith(".tmp")]


def test_a_paged_runs_marker_lasts_until_its_paging_time_limit_and_one_more_response(env):
    # A paged run may go on past the 54-second retry budget to its paging time limit (600 s with
    # interval = 60). A marker that ended at 114 s let the state endpoint accept a change that the
    # run then overwrote when it ended.
    seen = []

    def flush():
        with open(marker_path(env), encoding="utf-8") as handle:
            seen.append(json.loads(handle.read()))
    pages = Transport(page_reply([{"e": 1}], "/records?c=1"), page_reply([{"e": 2}], None))
    ok, _, _ = tracked(env, pages, {"data_field": "items", "pagination_type": "response_body",
                                    "response_attribute": "next_url"}, flush=flush)
    assert ok and seen
    assert seen[0]["until"] == NOW + 600 + 600 + core.RUNNING_SLACK_SECONDS
    assert core.decode_running(json.dumps(seen[0]), NOW + 1150) is True


def test_a_discover_runs_paging_counts_for_the_marker_too(env):
    seen = []

    def flush():
        with open(marker_path(env), encoding="utf-8") as handle:
            seen.append(json.loads(handle.read()))
    transport = Transport(page_reply(["a"], None), Reply(b'[{"e":1}]'))
    ok, _, _ = tracked(env, transport, {
        "collect_url": RECORD_URL, "discover_type": "http_request",
        "discover_url": "https://%s/items" % HOST, "discover_data_field": "items",
        "discover_pagination_type": "response_body", "discover_response_attribute": "next_url"},
        flush=flush)
    assert ok and seen
    assert seen[0]["until"] == NOW + 600 + 600 + core.RUNNING_SLACK_SECONDS


@pytest.mark.parametrize("interval,paged,span", [
    (60, False, 54 + 600),          # one request: the budget, then one whole response
    (60, True, 600 + 600),          # the paging limit's 600-second floor is over the budget
    (300, True, 900 + 600),         # three intervals
    (1000, True, 3000 + 600),       # the 3000 s paging limit beats the 900 s budget
    (7200, True, 3600 + 600),       # both ceilings
    (31536000, False, 3600 + 600),
    (1, False, 0.9 + 600),
])
def test_the_marker_span_covers_the_longest_a_run_may_still_be_going(interval, paged, span):
    assert rc.running_span(interval, rc.retry.run_budget(interval), paged) == pytest.approx(span)
    # A marker of the longest run is still read as a run, not refused as a broken marker.
    assert span + core.RUNNING_SLACK_SECONDS <= core.MAX_RUNNING_SPAN


class SlowTransport(Transport):
    """Each request takes ``seconds`` of the fake clock; the marker is read as the state endpoint
    would, when the request starts and again when its answer is in (the moment the run's own
    store write is about to overwrite a change made meanwhile)."""

    def __init__(self, fake, env, seconds, answers):
        super().__init__(*answers)
        self.fake, self.env, self.seconds = fake, env, seconds
        self.readings = []

    def reading(self):
        try:
            with open(marker_path(self.env), encoding="utf-8") as handle:
                text = handle.read()
        except FileNotFoundError:
            return "no marker"
        return core.decode_running(text, int(self.fake.wall()))

    def open(self, request, timeout=None):
        self.readings.append(self.reading())
        self.fake.now += self.seconds
        self.readings.append(self.reading())
        return super().open(request, timeout)


def discovered(count):
    return dict(DISCOVER, discover_items=json.dumps([{"id": "i%d" % n} for n in range(count)]),
                state_update_expression="", state_merge_expression="")


def test_a_discover_run_with_many_slow_items_is_seen_running_throughout(env):
    # 200 items at 20 s each is 4000 s, far past the first until (54 + 600 + 60 s): the marker read
    # as "not running" from item 36 on, so a set or delete made through the state endpoint was
    # accepted and then overwritten by the item that was in flight.
    fake = FakeTime()
    transport = SlowTransport(fake, env, 20, [Reply(b"[]") for _ in range(200)])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(200)["discover_items"]},
                       fake=fake)
    assert ok and len(transport.requests) == 200
    assert transport.readings == [True] * 400
    assert not os.path.exists(marker_path(env))


def test_a_failing_discover_run_is_seen_running_throughout_and_leaves_no_marker(env):
    fake = FakeTime()
    transport = SlowTransport(fake, env, 20, [Reply(b"x", status=500) for _ in range(60)])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(60)["discover_items"],
                                         "retry_type": "disabled"}, fake=fake)
    assert not ok and len(transport.requests) == 60
    assert transport.readings == [True] * 120
    assert not os.path.exists(marker_path(env))


def test_a_slow_sign_in_before_a_slow_request_is_seen_running_throughout(env):
    # A token request of 590 s, then a collect request of 590 s: 1180 s, over the first until.
    from test_restcollector_input import with_account
    from test_restcollector_input_oauth import OAUTH, TOKEN_URL, token_reply
    fake = FakeTime()
    transport = SlowTransport(fake, env, 590, [token_reply(), Reply(b'[{"id":1}]')])
    params, read_account = with_account(dict(OAUTH, interval="60", state_tracking="true"),
                                        {"client_secret": "client-secret-Q7x9"})
    ok = rc.collect(STANZA, params, env["checkpoints"], FakeWriter(), opener=transport, now=NOW,
                    flush=lambda: None, read_secret={"client_secret": "client-secret-Q7x9"}.get,
                    read_account=read_account, clock=fake.clock, wall=fake.wall, stop=fake,
                    open_store=Store, write_secret=lambda name, value: None)
    assert ok and transport.requests[0][0].full_url == TOKEN_URL and len(transport.requests) == 2
    assert transport.readings == [True] * 4
    assert not os.path.exists(marker_path(env))


@pytest.mark.parametrize("discover", [False, True])
def test_a_request_that_waits_its_whole_timeout_three_times_is_seen_running_throughout(env, discover):
    # request_timeout 300: the transport holds a request to 600 s in all (tests/
    # test_restcollector_http_limit.py), and the renewal keeps three request timeouts beyond that
    # for the host name lookup and to spare. A request that took nearly all of it is still seen as
    # running throughout; a renewal to 600 s and a minute would read "not running" from 660 s.
    fake = FakeTime()
    count = 3 if discover else 1
    transport = SlowTransport(fake, env, 3 * 300 + 600 - 10, [Reply(b"[]") for _ in range(count)])
    params = {"request_timeout": "300"}
    if discover:
        params.update({"collect_url": RECORD_URL, "discover_type": "item_list",
                       "discover_items": discovered(count)["discover_items"]})
    ok, _, _ = tracked(env, transport, params, fake=fake)
    assert ok and len(transport.requests) == count
    assert transport.readings == [True] * (2 * count)
    assert not os.path.exists(marker_path(env))


def write_counter(monkeypatch, fail_from=None, error=OSError("disk full")):
    """Count the marker writes; from the ``fail_from``-th on they raise ``error``."""
    real, writes = rc.write_running, []

    def counted(path, started, until):
        writes.append((int(started), int(until)))
        if fail_from is not None and len(writes) >= fail_from:
            raise error
        return real(path, started, until)
    monkeypatch.setattr(rc, "write_running", counted)
    return writes


@pytest.mark.parametrize("params,answers", [
    ({}, [Reply(b'[{"id":1}]')]),
    ({"data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url"},
     [page_reply([{"e": 1}], "/records?c=1"), page_reply([{"e": 2}], None)]),
])
def test_a_run_inside_its_first_span_writes_the_marker_once(env, monkeypatch, params, answers):
    # New behaviour (a run that never renews), so it cannot fail first.
    writes = write_counter(monkeypatch)
    fake = FakeTime()
    ok, _, _ = tracked(env, SlowTransport(fake, env, 5, answers), params, fake=fake)
    assert ok and len(writes) == 1


def test_a_renewed_marker_keeps_when_the_run_began_and_moves_until_on(env, monkeypatch):
    writes = write_counter(monkeypatch)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 590, [Reply(b"[]"), Reply(b"[]")])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(2)["discover_items"]},
                       fake=fake)
    first = NOW + 54 + 600 + core.RUNNING_SLACK_SECONDS
    # The second item starts at 590 s: its request could end at 590 + 3 x 30 + 600 s (the default
    # request_timeout three times), after the first until.
    assert ok and writes == [(NOW, first), (NOW, NOW + 590 + 3 * 30 + 600)]


def test_a_renewal_counts_three_times_the_request_timeout_when_that_is_over_a_minute(env, monkeypatch):
    writes = write_counter(monkeypatch)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 5, [Reply(b"[]")])
    ok, _, _ = tracked(env, transport, {"request_timeout": "300"}, fake=fake)
    # The first until (54 + 600 + 60 s) is shorter than 3 x 300 + 600 s from the request's start.
    assert ok and writes == [(NOW, NOW + 54 + 600 + core.RUNNING_SLACK_SECONDS),
                             (NOW, NOW + 3 * 300 + 600)]


def test_a_renewal_rounds_up_a_wall_clock_with_a_fraction(env, monkeypatch):
    # Cut off, the fraction would end the marker up to a second before the request may end.
    writes = write_counter(monkeypatch)
    fake = FakeTime(wall=NOW + 0.75)
    transport = SlowTransport(fake, env, 5, [Reply(b"[]")])
    ok, _, _ = tracked(env, transport, {"request_timeout": "300"}, fake=fake)
    assert ok and writes[-1][1] == NOW + 3 * 300 + 600 + 1


@pytest.mark.parametrize("timeout", ["1", "20"])
def test_a_short_request_timeout_renews_with_a_minute_of_slack(env, monkeypatch, timeout):
    writes = write_counter(monkeypatch)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 590, [Reply(b"[]"), Reply(b"[]")])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(2)["discover_items"],
                                         "request_timeout": timeout}, fake=fake)
    assert ok and writes[-1] == (NOW, NOW + 590 + 600 + core.RUNNING_SLACK_SECONDS)


def test_a_wall_clock_that_goes_back_never_moves_until_earlier(env, monkeypatch):
    writes = write_counter(monkeypatch)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 590, [Reply(b"[]") for _ in range(4)])
    open_ = transport.open

    def back_after_the_second(request, timeout=None):
        if len(transport.requests) == 2:
            fake.wall_start -= 5000
        return open_(request, timeout)
    transport.open = back_after_the_second
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(4)["discover_items"]},
                       fake=fake)
    assert ok and len(transport.requests) == 4
    untils = [until for _, until in writes]
    assert len(untils) >= 2 and untils == sorted(untils)


def test_a_marker_that_cannot_be_renewed_warns_once_and_never_changes_the_run(env, monkeypatch):
    writes = write_counter(monkeypatch, fail_from=2)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 100, [Reply(b"[]") for _ in range(30)])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(30)["discover_items"]},
                       fake=fake)
    assert ok and len(transport.requests) == 30
    lines = [line for line in log_text(env).splitlines() if "could not be renewed" in line]
    assert len(lines) == 1 and "WARNING collector my_collector:" in lines[0]
    assert len(writes) == 2          # one failed write, and none tried after it
    assert not os.path.exists(marker_path(env))


@pytest.mark.parametrize("error", [ValueError("x"), OverflowError("x")])
def test_a_renewal_that_raises_another_error_is_the_same_warning(env, monkeypatch, error):
    write_counter(monkeypatch, fail_from=2, error=error)
    fake = FakeTime()
    transport = SlowTransport(fake, env, 400, [Reply(b"[]") for _ in range(3)])
    ok, _, _ = tracked(env, transport, {"collect_url": RECORD_URL, "discover_type": "item_list",
                                         "discover_items": discovered(3)["discover_items"]},
                       fake=fake)
    assert ok and "could not be renewed" in log_text(env)


def test_the_marker_is_gone_after_a_failed_run_too(env):
    ok, _, _ = tracked(env, Transport(Reply(b"nope", status=500)), {"retry_type": "disabled"})
    assert not ok and not os.path.exists(marker_path(env))


def test_the_marker_is_gone_after_a_run_stopped_by_splunk(env):
    fake = FakeTime()
    fake.requested = True
    transport = Transport(Reply(b"x", status=503), Reply(b"x", status=503))
    ok, _, _ = tracked(env, transport, {"retry_type": "static", "retry_limit": "2"}, fake=fake)
    assert not ok and not os.path.exists(marker_path(env))


def test_the_marker_is_gone_after_a_store_failure(env):
    store = Store()
    store.fail_find = sc.StateStoreError(500)
    ok, _, _ = tracked(env, Transport(Reply(b"[]")), store=store)
    assert not ok and not os.path.exists(marker_path(env))


def test_with_tracking_off_no_marker_is_written(env):
    seen = []
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')), {"state_tracking": "false"},
                       flush=lambda: seen.append(os.path.exists(marker_path(env))))
    assert ok and seen == [False]
    assert not os.path.exists(marker_path(env))


def test_a_marker_that_cannot_be_written_warns_once_and_never_changes_the_run(env):
    os.makedirs(marker_path(env))  # a directory where the file goes: os.replace fails
    ok, writer, store = tracked(env, Transport(Reply(b'[{"id":1}]')))
    assert ok and [e.data for e in writer.events] == ['{"id":1}'] and store.state() == {"latestTime": NOW}
    lines = [line for line in log_text(env).splitlines() if "run-in-progress marker" in line]
    assert len(lines) == 1 and "WARNING collector my_collector:" in lines[0]
    assert os.path.isdir(marker_path(env))  # not ours: left alone


def test_an_unremovable_marker_warns_and_never_changes_the_result(env, monkeypatch):
    real = os.remove

    def refuse(path):
        if path.endswith(core.RUNNING_SUFFIX):
            raise PermissionError("no")
        return real(path)
    monkeypatch.setattr(os, "remove", refuse)
    ok, _, _ = tracked(env, Transport(Reply(b'[{"id":1}]')))
    assert ok and "marker could not be removed" in log_text(env)


# ------------------------------------- a failed run and the order of the records (#516)

PAGED = {"data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url"}
LAST = dict(PAGED, collect_params='[{"name":"since","value":"${state.last|default(\\"0\\")}"}]',
            state_update_expression="last=id", state_merge_expression="last=greatest")
NOT_SAVED = "was not saved after the failure"


def pages_then_failure(*pages, status=500):
    """Answers each page of ids, with a link to a next one, then fails the page after them."""
    replies = [page_reply([{"id": value} for value in page], "/records?c=%d" % number)
               for number, page in enumerate(pages)]
    return Transport(*(replies + [Reply(b"x", status=status)]))


def held_lines(env):
    return [line for line in log_text(env).splitlines() if NOT_SAVED in line]


def seeded(state, identity=None):
    store = Store()
    document = sc.encode_record(STANZA, identity, state, 1)
    store.documents[document["_key"]] = document
    return store


@pytest.mark.parametrize("before", [None, 2])
def test_newest_first_and_a_failed_page_loses_no_record(env, before):
    store = seeded({"last": before}) if before else Store()
    first = pages_then_failure([6, 5])
    ok, writer, _ = tracked(env, first, LAST, store=store)
    assert not ok and len(writer.events) == 2
    assert store.state() == ({"last": before} if before else None) and store.saves == []
    again = Transport(page_reply([{"id": 6}, {"id": 5}], "/records?c=1"),
                      page_reply([{"id": 4}, {"id": 3}], "/records?c=2"),
                      page_reply([{"id": 2}, {"id": 1}], None))
    ok, writer, _ = tracked(env, again, LAST, store=store)
    assert ok and since(again, 0) == str(before or 0)
    assert [json.loads(event.data)["id"] for event in writer.events] == [6, 5, 4, 3, 2, 1]
    assert store.state() == {"last": 6}


@pytest.mark.parametrize("rule,pages", [
    ("least", [[1, 2]]),                  # rising: the smaller ones came first
    ("least", [[1], [2]]),
    ("greatest", [[6]]),                  # one record shows no order
    ("least", [[6]]),
    ("greatest", [[5, 5]]),               # nor do equal values
    ("least", [[5], [5]]),
    ("greatest", [[1, 2], [1]]),          # the order breaks only on a later page
    ("least", [[6, 5], [6]]),
    ("greatest", [[5], [6], [4]]),
    ("greatest", [[1, 2, "3"]]),          # a number, then text
    ("greatest", [["1", "2", 3]]),
    ("least", [["b", "a", 1]]),
    ("greatest", [["9", "10"]]),          # text compares by code point
])
def test_a_failed_run_keeps_the_old_value_when_the_order_is_not_the_one_the_rule_needs(env, rule, pages):
    store = seeded({"last": 3})
    ok, writer, _ = tracked(env, pages_then_failure(*pages), dict(LAST, state_merge_expression="last=" + rule),
                            store=store)
    assert not ok and len(writer.events) == sum(len(page) for page in pages)
    assert store.state() == {"last": 3} and store.saves == []
    assert len(held_lines(env)) == 1
    assert "state saved for what was indexed before the failure" not in log_text(env)


@pytest.mark.parametrize("rule,pages,saved", [
    ("greatest", [[1, 2]], 2),
    ("greatest", [[1], [2]], 2),
    ("greatest", [[1, 1], [2, 2]], 2),
    ("greatest", [["a", "b"]], "b"),
    ("least", [[6, 5]], 5),
    ("least", [[6], [5]], 5),
    ("least", [["b", "a"]], "a"),
])
def test_a_failed_run_still_saves_records_that_came_in_order(env, rule, pages, saved):
    ok, _, store = tracked(env, pages_then_failure(*pages), dict(LAST, state_merge_expression="last=" + rule))
    assert not ok and store.state() == {"last": saved}
    assert held_lines(env) == []
    assert "state saved for what was indexed before the failure" in log_text(env)


class BrokenAfter(FakeWriter):
    """The output takes ``count`` events and then fails."""

    def __init__(self, count):
        FakeWriter.__init__(self)
        self.count = count

    def write_event(self, event):
        if len(self.events) == self.count:
            raise OSError("sink closed")
        FakeWriter.write_event(self, event)


@pytest.mark.parametrize("pages", [
    [[5], [6]],      # the only rise is in a record that was never indexed
    [[5, 6], [1]],   # a fall read but not indexed: saving 6 would skip it
])
def test_a_record_that_was_read_but_not_indexed_can_break_the_order_and_never_shows_it(env, pages):
    replies = Transport(*[page_reply([{"id": value} for value in page], "/records?c=%d" % number)
                          for number, page in enumerate(pages)])
    ok, writer, store = tracked(env, replies, LAST, writer=BrokenAfter(len(pages[0])))
    assert not ok and len(writer.events) == len(pages[0])
    assert store.saves == [] and len(held_lines(env)) == 1


@pytest.mark.parametrize("ids,held", [([6, None, 5], True), ([5, None, 6], False),
                                      ([6, {"a": 1}, 5], True), ([5, True, 6], False)])
def test_a_record_without_a_usable_value_says_nothing_about_the_order(env, ids, held):
    ok, _, store = tracked(env, pages_then_failure(ids), LAST)
    assert not ok and (store.state() is None) == held
    assert len(held_lines(env)) == (1 if held else 0)


def test_a_held_key_beside_a_cursor_saves_the_cursor_and_logs_both(env):
    transport = Transport(page_reply([{"id": 6, "c": "abc"}, {"id": 5, "c": "def"}], "/records?c=1"),
                          Reply(b"x", status=500))
    store = seeded({"last": 3})
    params = dict(PAGED, state_update_expression="last=id,cursor=c,latestTime=_time",
                  state_merge_expression="last=greatest,latestTime=greatest")
    ok, _, _ = tracked(env, transport, params, store=store)
    assert not ok and store.state() == {"last": 3, "cursor": "def"}
    assert "state saved for what was indexed before the failure" in log_text(env)
    assert len(held_lines(env)) == 1 and "state key last " in held_lines(env)[0]


@pytest.mark.parametrize("rule,first", [("greatest", "smallest"), ("least", "largest")])
def test_the_line_for_a_held_key_names_the_key_and_the_reason_and_no_value(env, rule, first):
    params = dict(PAGED, state_update_expression="newest=id", state_merge_expression="newest=" + rule)
    values = [90817, 90816] if rule == "greatest" else [90816, 90817]
    ok, _, _ = tracked(env, pages_then_failure(values[:1], values[1:]), params)
    assert not ok
    (line,) = held_lines(env)
    assert "INFO collector my_collector: state key newest was not saved after the failure: " in line
    assert ("do not show that the API lists the %s value first, which %s needs" % (first, rule)) in line
    assert "discovered" not in line
    assert "9081" not in line.split("collector my_collector:")[1]
    assert "failed on page 3" in log_text(env)


def test_two_held_keys_have_a_line_each(env):
    """One record shows no order for either rule."""
    params = dict(PAGED, state_update_expression="high=id,low=id", state_merge_expression="high=greatest,low=least")
    ok, _, store = tracked(env, pages_then_failure([6]), params)
    assert not ok and store.saves == []
    high, low = held_lines(env)
    assert "state key high " in high and "the smallest value first, which greatest needs" in high
    assert "state key low " in low and "the largest value first, which least needs" in low


@pytest.mark.parametrize("transport", [
    Transport(page_reply([{"id": 6}, {"id": 5}], None)),     # a run that succeeds
    Transport(Reply(b"x", status=500)),                      # nothing was flushed
    Transport(page_reply([{"x": 1}], "/records?c=1"), Reply(b"x", status=500)),  # no value at all
])
def test_a_run_that_held_nothing_back_has_no_such_line(env, transport):
    tracked(env, transport, LAST)
    assert held_lines(env) == []


def test_a_run_stopped_by_splunk_part_way_holds_the_key_back_too(env):
    fake = FakeTime()
    # Splunk asks the input to stop while it waits to retry page 2.
    fake.on_wait = lambda number: setattr(fake, "requested", True)
    store = seeded({"last": 3})
    transport = pages_then_failure([6, 5], status=503)
    ok, writer, _ = tracked(env, transport, dict(LAST, retry_type="static", retry_limit="2"), store=store, fake=fake)
    assert not ok and len(writer.events) == 2
    assert "stopped: Splunk asked the input to stop" in log_text(env)
    assert store.state() == {"last": 3} and len(held_lines(env)) == 1


WRONG_ORDER = [("greatest", [6, 5], 6), ("least", [5, 6], 5)]


@pytest.mark.parametrize("rule,ids,saved", WRONG_ORDER)
@pytest.mark.parametrize("params,warning", [
    ({}, None),
    ({"page_limit": "1"}, "stopped after 1 page (page_limit)"),
])
def test_a_run_that_does_not_fail_saves_records_that_came_in_the_wrong_order(env, params, warning, rule, ids, saved):
    transport = Transport(page_reply([{"id": value} for value in ids], "/records?c=1" if params else None))
    ok, _, store = tracked(env, transport, dict(LAST, state_merge_expression="last=" + rule, **params))
    assert ok and store.state() == {"last": saved} and held_lines(env) == []
    assert warning is None or warning in log_text(env)


@pytest.mark.parametrize("rule,ids,saved", WRONG_ORDER)
def test_a_run_stopped_by_the_paging_time_limit_saves_records_that_came_in_the_wrong_order(env, rule, ids, saved):
    fake = FakeTime()

    class SlowPages(Transport):
        def open(self, request, timeout=None):
            fake.now += 700
            return Transport.open(self, request, timeout)

    transport = SlowPages(page_reply([{"id": value} for value in ids], "/records?c=1"))
    ok, _, store = tracked(env, transport, dict(LAST, page_limit="0", state_merge_expression="last=" + rule), fake=fake)
    assert ok and store.state() == {"last": saved} and held_lines(env) == []
    assert "paging limit per run" in log_text(env)


def test_a_discovered_item_that_fails_out_of_order_keeps_its_value_and_the_others_are_saved(env):
    store = seeded({"top": 3}, '"a"')
    transport = Transport(page_reply([{"n": 9}, {"n": 8}], "/r?c=1"), Reply(b"x", status=500),
                          page_reply([{"n": 2}], None))
    ok, _, _ = tracked(env, transport, dict(DISCOVER, **PAGED), store=store)
    assert not ok and store.state('"a"') == {"top": 3} and store.state('"b"') == {"top": 2}
    (line,) = held_lines(env)
    assert "state key top was not saved after the failure: " in line


def test_two_held_discovered_items_are_one_line_with_the_count(env):
    transport = Transport(page_reply([{"n": 9}], "/r?c=1"), Reply(b"x", status=500),
                          page_reply([{"n": 7}], "/r?c=1"), Reply(b"x", status=500))
    ok, _, store = tracked(env, transport, dict(DISCOVER, **PAGED))
    assert not ok and store.saves == []
    (line,) = held_lines(env)
    assert "was not saved after the failure for 2 discovered items: " in line


def test_in_a_failed_discover_run_an_item_that_finished_saves_every_key(env):
    """The README says the order is judged for each collect, not for the run."""
    transport = Transport(page_reply([{"n": 6}, {"n": 5}], None), Reply(b"x", status=500))
    params = dict(DISCOVER, state_update_expression="top=n,latestTime=_time",
                  state_merge_expression="top=greatest,latestTime=greatest", **PAGED)
    ok, _, store = tracked(env, transport, params)
    assert not ok and store.state('"a"') == {"top": 6, "latestTime": NOW} and store.state('"b"') is None
    assert held_lines(env) == []


def messages_logged(env):
    """The log without each line's time, and without the run's duration."""
    return [re.sub(r" in [0-9.]+ s\b", " in N s", line[line.index(" ") + 1:].split(" ", 1)[1])
            for line in log_text(env).splitlines()]


def test_a_run_over_records_against_the_order_logs_and_saves_what_it_did_before(env):
    """A test run warns of the order (#522); a scheduled run says nothing new."""
    params = dict(PAGED, state_update_expression="top=id,code=c", state_merge_expression="top=greatest,code=least")
    store = Store()
    ok, _, _ = tracked(env, Transport(page_reply([{"id": 6, "c": "a"}, {"id": 5, "c": 1}], None)), params,
                       store=store)
    assert ok and store.state() == {"top": 6, "code": 1}
    failing = Transport(page_reply([{"id": 9, "c": 2}, {"id": 8, "c": 3}], "/records?c=1"), Reply(b"x", status=500))
    ok, _, _ = tracked(env, failing, params, store=store)
    assert not ok and store.state() == {"top": 6, "code": 1}
    held = ("INFO collector my_collector: state key %s was not saved after the failure: the records read before it do "
            "not show that the API lists the %s value first, which %s needs; the saved value is left as it was, so "
            "records may be collected again")
    assert messages_logged(env) == [
        "INFO collector my_collector: GET 2 records, 1 page; state saved in N s",
        "ERROR collector my_collector: failed on page 2: the server answered HTTP 500 to the collect_url request",
        held % ("code", "largest", "least"),
        held % ("top", "smallest", "greatest")]
