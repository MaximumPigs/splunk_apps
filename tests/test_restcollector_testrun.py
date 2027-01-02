"""Unit tests of a test run of a collector: a scripted transport, a fake clock, a fake store.

The leak sweep (``test_no_secret_of_the_account_is_anywhere_in_the_answer``) was run once against a
redactor that masks nothing (``monkeypatch`` of ``Redactor.redact``) and failed on every form it
checks, so it bites. The rest tests new code and so did not fail first.
"""
import base64
import hashlib
import hmac
import importlib
import io
import json
import logging
import sys
import types
import urllib.error
import urllib.parse

import pytest

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_sa_testkeys as sa_keys
import restcollector_statecore as sc
import restcollector_testrun as tr
import restcollector_testruncore as tc
from test_restcollector_auth_core import b64_spellings
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    API, CUT_OFF, HOST, NOW, FakeTime, FakeWriter, Reply, Transport, cut_off, env, page_reply)

STANZA = "restcollector://tested"
MASK = tc.MASK


class Store:
    """A KV store that records what a test does to it."""

    def __init__(self, documents=None):
        self.documents = dict(documents or {})
        self.finds = []
        self.writes = []

    def find(self, key):
        self.finds.append(key)
        return self.documents.get(key)

    def save(self, document):
        self.writes.append(("save", document))

    def delete(self, key):
        self.writes.append(("delete", key))


def go(transport, params=None, secrets=None, account=None, earliest=None, latest=None, stanza=STANZA,
       store=None, previous=None, fake=None, write_secret=None, wall=None, hide_values=False):
    """One test run. ``secrets`` are the account's stored secrets (a dict); a test that gives some
    has an account of type ``account`` (default basic, user alice)."""
    fake = fake or FakeTime()
    params = dict({"collect_url": API, "interval": "60"}, **(params or {}))
    read_account = None
    if secrets is not None:
        params["account"] = "orders"
        settings = dict({"authentication": "basic", "username": "alice"}, **(account or {}))
        read_account = lambda name: dict(settings) if name == "orders" else None  # noqa: E731
    return tr.run_test(
        stanza, params, earliest, latest, read_account,
        secrets.get if secrets is not None else None, lambda: sorted(secrets or {}),
        write_secret, lambda: store, previous, opener=transport, clock=fake.clock,
        wall=wall or fake.wall, now=NOW, sleep=fake.wait, **({"hide_values": True} if hide_values else {}))


def records(count, start=0):
    return Reply(json.dumps([{"id": n} for n in range(start, start + count)]).encode())


def reasons(result):
    return [(e["stage"], e["page"], e["retry"], e["response"] and e["response"]["status"]) for e in result["exchanges"]]


# ---------------------------------------------------------------- basics

def test_a_test_shows_the_request_the_response_and_the_records_and_writes_nothing(env):
    transport = Transport(Reply(b'[{"id": 1}, {"id": 2}]', headers={"X-Rate": "5"}))
    store = Store()
    result = go(transport, {"collect_headers": '[{"name": "X-Trace", "value": "t1"}]', "state_tracking": "true"},
                store=store)
    assert result["ok"] is True and result["message"] == "Test finished: 1 request, 2 records."
    assert result["range"] == {"earliest": NOW - 60, "latest": NOW}
    [sent] = result["exchanges"]
    assert (sent["stage"], sent["setting"], sent["page"], sent["retry"], sent["item"]) == \
        ("collect", "collect_url", 1, 0, None)
    assert sent["request"]["method"] == "GET" and sent["request"]["url"] == API
    headers = {h["name"]: h["value"] for h in sent["request"]["headers"]}
    assert headers["X-Trace"] == MASK and headers["User-Agent"] == core.USER_AGENT
    assert sent["response"]["status"] == 200 and isinstance(sent["response"]["elapsed_ms"], int)
    assert {h["name"]: h["value"] for h in sent["response"]["headers"]}["X-Rate"] == MASK
    assert [json.loads(r["text"]) for r in result["records"]] == [{"id": 1}, {"id": 2}]
    assert result["records_total"] == 2 and result["notes"] == [] and result["messages"] == []
    # Nothing was written: the saved state was read and never changed.
    assert store.finds and store.writes == []




def test_a_failed_answer_shows_its_status_and_headers_and_the_error(env):
    transport = Transport(Reply(b"nope", status=500, headers={"X-Req": "abc"}))
    result = go(transport, {"retry_type": "disabled"})
    assert result["ok"] is False and result["message"] == "the server answered HTTP 500 to the collect_url request"
    [sent] = result["exchanges"]
    assert sent["response"]["status"] == 500 and sent["error"] == "the server answered HTTP 500 to the collect_url request"
    assert {h["name"]: h["value"] for h in sent["response"]["headers"]}["X-Req"] == MASK
    assert result["records"] == [] and result["records_total"] == 0


def test_a_failure_with_no_answer_has_an_error_and_no_response(env):
    result = go(Transport(TimeoutError()), {"retry_type": "disabled"})
    [sent] = result["exchanges"]
    assert sent["response"] is None and sent["error"] == "the server did not answer in time (see request_timeout)"
    assert result["ok"] is False


def test_plain_http_is_refused_and_nothing_is_sent(env):
    transport = Transport()
    result = go(transport, {"collect_url": "http://api.example.test/x"})
    assert result["ok"] is False and "collect_url" in result["message"] and transport.requests == []


def test_an_unsaved_test_uses_no_saved_state_and_a_saved_one_reads_its_checkpoint(env):
    store = Store()
    result = go(Transport(records(1)), {"state_tracking": "true"}, stanza=None, store=store)
    assert result["ok"] and store.finds == []
    result = go(Transport(records(1)), previous=NOW - 500, store=store)
    assert result["range"] == {"earliest": NOW - 500, "latest": NOW}


def test_the_time_range_is_the_one_asked_for(env):
    assert go(Transport(records(1)), earliest=100, latest=200)["range"] == {"earliest": 100, "latest": 200}
    assert go(Transport(records(1)), earliest=100)["range"] == {"earliest": 100, "latest": NOW}
    assert go(Transport(records(1)), latest=1000)["range"] == {"earliest": 940, "latest": 1000}
    with pytest.raises(sc.RequestError):
        go(Transport(), earliest=300, latest=200)


# ------------------------------------------------------------------ caps

def test_a_paged_collect_stops_after_two_pages_and_says_what_it_did_not_ask_for(env):
    transport = Transport(
        page_reply([1, 2], "https://%s/records?cursor=2" % HOST),
        page_reply([3, 4], "/records?cursor=4"),
        page_reply([5], None))
    result = go(transport, {"data_field": "items", "pagination_type": "response_body",
                            "response_attribute": "next_url"})
    assert len(transport.requests) == 2 and len(transport.answers) == 1
    assert [e["page"] for e in result["exchanges"]] == [1, 2]
    assert result["ok"] is True and result["records_total"] == 4
    assert result["notes"] == ["Stopped after 2 pages of collect_url: the run would ask for page 3."]
    assert result["cut_short"] == result["notes"]


def test_more_than_twenty_records_show_twenty_and_count_them_all(env):
    result = go(Transport(records(57)))
    assert len(result["records"]) == 20 and result["records_total"] == 57
    # Showing fewer records than were collected is not a cap on the run.
    assert result["cut_short"] == []
    assert "20 of 57 records are shown." in result["notes"]
    assert result["message"] == "Test finished: 1 request, 57 records."


def items_reply(count):
    return Reply(json.dumps([{"id": n} for n in range(count)]).encode())


DISCOVER = {"discover_type": "http_request", "discover_url": "https://%s/items" % HOST,
            "collect_url": "https://%s/records/${id|urlencode}" % HOST}


def test_discover_collects_the_first_three_items_and_labels_each_request(env):
    transport = Transport(items_reply(5), records(1), records(1), records(1))
    result = go(transport, DISCOVER)
    assert result["ok"] is True
    assert [(e["stage"], e["item"]) for e in result["exchanges"]] == [
        ("discover", None), ("collect", "item 1 of 3 (id 0)"), ("collect", "item 2 of 3 (id 1)"),
        ("collect", "item 3 of 3 (id 2)")]
    assert "Discover found 5 items; the test collected the first 3." in result["notes"]
    assert result["cut_short"] == ["Discover found 5 items; the test collected the first 3."]
    assert len(transport.requests) == 4


def test_a_failing_item_fails_the_test_and_the_log_lines_become_messages(env):
    transport = Transport(items_reply(2), records(1), Reply(b"x", status=500))
    result = go(transport, dict(DISCOVER, retry_type="disabled"))
    assert result["ok"] is False and result["message"] == "1 of 2 discovered items failed"
    assert result["messages"] == ["item 2 of 2 (id 1): failed: the server answered HTTP 500 to the collect_url request"] \
        or "item 2 of 2 (id 1)" in result["messages"][0]
    assert result["records_total"] == 1


def test_discover_with_no_items_is_a_success_that_says_so(env):
    result = go(Transport(Reply(b"[]")), DISCOVER)
    assert result["ok"] is True and "Discover found no items; there was nothing to collect." in result["notes"]
    assert result["cut_short"] == []


def test_discover_stops_at_two_pages_too(env):
    first = Reply(json.dumps({"items": [{"id": 1}], "next_url": "https://%s/items?p=2" % HOST}).encode())
    second = Reply(json.dumps({"items": [{"id": 2}], "next_url": "https://%s/items?p=3" % HOST}).encode())
    transport = Transport(first, second, records(1), records(1))
    result = go(transport, dict(DISCOVER, discover_data_field="items", discover_pagination_type="response_body",
                                discover_response_attribute="next_url"))
    assert [e["stage"] for e in result["exchanges"]] == ["discover", "discover", "collect", "collect"]
    assert "Stopped after 2 pages of discover_url: the run would ask for page 3." in result["notes"]
    assert result["cut_short"] == ["Stopped after 2 pages of discover_url: the run would ask for page 3."]


# ------------------------------------------------------- retries and auth

def test_each_retry_is_marked_with_its_number(env):
    transport = Transport(Reply(status=503), Reply(status=503), records(1))
    result = go(transport, {"retry_type": "static", "retry_codes": "503", "retry_limit": "3",
                            "retry_interval_ms": "100"})
    assert result["ok"] is True
    assert reasons(result) == [("collect", 1, 0, 503), ("collect", 1, 1, 503), ("collect", 1, 2, 200)]
    assert result["exchanges"][0]["error"] == "the server answered HTTP 503 to the collect_url request"
    assert result["exchanges"][2]["error"] is None


LOGGED = {"authentication": "login", "login_url": "https://auth.example.test/login",
          "token_attribute": "data.token"}


def test_a_login_account_shows_the_sign_in_and_hides_the_token(env):
    token = "tok-Zq81xYv"
    transport = Transport(Reply(json.dumps({"data": {"token": token}}).encode()), records(1))
    result = go(transport, secrets={"password": "p4ss-w0rd/9z"}, account=LOGGED)
    assert [(e["stage"], e["setting"]) for e in result["exchanges"]] == [
        ("authentication", "login_url"), ("collect", "collect_url")]
    dump = json.dumps(result)
    assert token not in dump and "p4ss-w0rd" not in dump and "alice" not in json.dumps(
        [e["request"]["headers"] for e in result["exchanges"]])


def test_a_401_signs_in_again_and_both_sign_ins_show(env):
    transport = Transport(
        Reply(json.dumps({"data": {"token": "tok-one-1111"}}).encode()), Reply(status=401),
        Reply(json.dumps({"data": {"token": "tok-two-2222"}}).encode()), records(1))
    result = go(transport, {"retry_type": "disabled"}, secrets={"password": "p4ss-w0rd/9z"}, account=LOGGED)
    assert result["ok"] is True
    assert [(e["stage"], e["response"]["status"]) for e in result["exchanges"]] == [
        ("authentication", 200), ("collect", 401), ("authentication", 200), ("collect", 200)]
    assert "tok-one" not in json.dumps(result) and "tok-two" not in json.dumps(result)


def test_a_missing_secret_is_a_failed_test_with_the_fixed_text(env):
    result = go(Transport(), secrets={}, account={"authentication": "basic", "username": "alice"})
    assert result["ok"] is False and "no password stored" in result["message"]


def test_a_test_says_an_answer_was_cut_off_and_marks_the_retry(env):
    result = go(Transport(cut_off(b"order 1 shi", "text/plain"), records(1)))
    assert result["ok"] is True and result["records_total"] == 1
    assert reasons(result) == [("collect", 1, 0, None), ("collect", 1, 1, 200)]
    assert result["exchanges"][0]["error"] == CUT_OFF


def test_a_test_of_an_answer_cut_off_fails_and_shows_no_record_of_it(env):
    result = go(Transport(cut_off(b"order 1 shi", "text/plain")), {"retry_type": "disabled"})
    assert result["ok"] is False and result["message"] == CUT_OFF
    assert result["records"] == [] and result["records_total"] == 0
    assert "order 1" not in json.dumps(result)


def test_a_cut_off_sign_in_answer_is_asked_for_again_and_its_token_never_shown(env):
    token = "tok-Zq81xYv"
    transport = Transport(cut_off(b'{"data": {"token": "tok-Zq81', "application/json"),
                          Reply(json.dumps({"data": {"token": token}}).encode()), records(1))
    result = go(transport, secrets={"password": "p4ss-w0rd/9z"}, account=LOGGED)
    assert result["ok"] is True, result["message"]
    assert [(e["stage"], e["retry"], e["error"]) for e in result["exchanges"]] == [
        ("authentication", 0, CUT_OFF), ("authentication", 1, None), ("collect", 0, None)]
    assert "tok-Zq81" not in json.dumps(result)


# ----------------------------------------------------------- time limit

def test_a_test_run_has_no_paging_time_limit_of_its_own(env, monkeypatch):
    # Its 25-second limit is far below the run's paging limit (600 s at least). This guards
    # against the limit being wired into a test run later; it cannot fail before that.
    seen = []
    real = rc.paging.Pager

    def spy(*args, **kwargs):
        seen.append(kwargs.get("time_limit"))
        return real(*args, **kwargs)
    monkeypatch.setattr(rc.paging, "Pager", spy)
    transport = Transport(page_reply([1], "/records?cursor=1"), page_reply([2], None))
    go(transport, {"data_field": "items", "pagination_type": "response_body",
                   "response_attribute": "next_url"})
    assert seen == [None]


def test_the_test_stops_at_25_seconds_and_says_so(env):
    fake = FakeTime()
    transport = Transport(items_reply(3), records(1), records(1), records(1))
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += 12  # each request takes 12 s
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, dict(DISCOVER, request_timeout="30"), fake=fake)
    # Discover ends at 12 s, the first item at 24 s; the second starts with 1 s left; the third is not sent.
    assert result["ok"] is False and result["message"] == tc.LIMIT_NOTE
    assert len(transport.requests) == 3
    assert [r[1] for r in transport.requests][0] <= 25 and transport.requests[2][1] <= 1.0 + 1e-6
    assert [e["stage"] for e in result["exchanges"]] == ["discover", "collect", "collect"]
    assert result["cut_short"] == [tc.LIMIT_NOTE]


def test_a_failure_that_ends_after_the_limit_also_says_the_time_ran_out(env):
    fake = FakeTime()
    transport = Transport(Reply(b"x", status=500))
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += 26  # the answer comes after the whole test's time
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, {"retry_type": "disabled"}, fake=fake)
    assert result["ok"] is False and result["message"] != tc.LIMIT_NOTE
    assert tc.LIMIT_NOTE in result["notes"]
    assert result["cut_short"] == [tc.LIMIT_NOTE]


@pytest.mark.parametrize("params, takes, error, message", [
    # Cut by the test: request_timeout (300) is not why it ended, so it is not named.
    ({"request_timeout": "300"}, 25, tc.LIMIT_ERROR, tc.LIMIT_ERROR),
    # The answer trickles in: no single wait passes request_timeout, the whole test's time does.
    ({"request_timeout": "5"}, 26, tc.LIMIT_ERROR, tc.LIMIT_ERROR),
    # request_timeout ended both attempts.
    ({"request_timeout": "5"}, 5, "the server did not answer in time (see request_timeout)",
     "the server did not answer in time (see request_timeout); gave up after 1 retry"),
])
@pytest.mark.parametrize("wrapped", [False, True])
def test_a_request_that_ran_out_of_time_names_what_ended_it(env, params, takes, error, message, wrapped):
    fake = FakeTime()
    failure = urllib.error.URLError(TimeoutError()) if wrapped else TimeoutError()
    transport = Transport(failure, failure)
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += takes
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, params, fake=fake)
    assert result["ok"] is False and result["message"] == message
    assert {e["error"] for e in result["exchanges"]} == {error}
    assert result["cut_short"] == ([tc.LIMIT_NOTE] if error == tc.LIMIT_ERROR else [])


@pytest.mark.parametrize("wrapped", [False, True])
def test_a_request_the_transport_stopped_at_the_tests_limit_names_that_limit(env, wrapped):
    """The transport ends a request at the time the test has left (core.ResponseTooSlow, from a
    server that sends its headers or redirects slowly): the test's limit is named, as for a wait."""
    fake = FakeTime()
    failure = core.ResponseTooSlow(25)
    failure = urllib.error.URLError(failure) if wrapped else failure
    transport = Transport(failure)
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += 25
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, {"request_timeout": "5"}, fake=fake)
    assert result["ok"] is False and result["message"] == tc.LIMIT_ERROR
    assert [e["error"] for e in result["exchanges"]] == [tc.LIMIT_ERROR]


@pytest.mark.parametrize("params, takes, answer, error", [
    ({"request_timeout": "24"}, 24, TimeoutError(), "the server did not answer in time (see request_timeout)"),
    ({"retry_type": "static", "retry_codes": "503"}, 24.5, Reply(status=503),
     "the server answered HTTP 503 to the collect_url request"),
])
def test_a_request_that_failed_too_late_to_retry_says_the_tests_limit_is_why(env, params, takes, answer, error):
    """It ended before the limit, so its own reason stands, and the missing retry is explained by the
    test's 25 seconds, not by a run's own limit (90% of interval)."""
    fake = FakeTime()
    transport = Transport(answer, records(1))
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += takes
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, params, fake=fake)
    assert result["ok"] is False
    assert result["message"] == error + "; not retried: the test's 25-second limit would pass"
    assert [e["error"] for e in result["exchanges"]] == [error]
    assert len(transport.requests) == 1 and fake.waits == []
    assert result["cut_short"] == []


@pytest.mark.parametrize("path, message", [
    ("sign-in", "the sign-in request failed: " + tc.LIMIT_ERROR),
    ("discover", "discover: " + tc.LIMIT_ERROR),
    ("item", tc.LIMIT_NOTE),
])
def test_the_limit_is_named_whichever_request_it_ends(env, path, message):
    fake = FakeTime()
    transport = Transport(*([items_reply(2)] if path == "item" else []), TimeoutError())
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += 13 if path == "item" else 25
        return inner(request, timeout)
    transport.open = slow
    if path == "sign-in":
        result = go(transport, {"request_timeout": "300"}, secrets={"password": "p4ss-w0rd/9z"},
                    account=LOGGED, fake=fake)
    else:
        result = go(transport, dict(DISCOVER, request_timeout="300"), fake=fake)
    assert result["ok"] is False and result["message"] == message
    assert result["exchanges"][-1]["error"] == tc.LIMIT_ERROR
    assert "request_timeout" not in json.dumps(result)
    assert result["cut_short"] == [tc.LIMIT_NOTE]


def test_every_request_timeout_is_shortened_to_the_time_left(env):
    fake = FakeTime()
    transport = Transport(records(1))
    go(transport, {"request_timeout": "300"}, fake=fake)
    assert transport.requests[0][1] <= tc.TIME_LIMIT


def test_a_retry_wait_that_would_end_past_the_limit_is_not_made(env):
    fake = FakeTime()
    transport = Transport(Reply(status=503, headers={"Retry-After": "20"}), records(1))
    inner = transport.open

    def slow(request, timeout=None):
        fake.now += 10
        return inner(request, timeout)
    transport.open = slow
    result = go(transport, {"retry_type": "static", "retry_codes": "503", "retry_limit": "3",
                            "honor_retry_after": "true", "request_timeout": "5"}, fake=fake)
    assert result["ok"] is False and fake.waits == []
    assert len(transport.requests) == 1


# ------------------------------------------------ nothing escapes the test

def test_the_inputs_own_state_is_untouched_by_a_test(env):
    before = (list(rc.log.handlers), rc.log.propagate, rc.log.level)
    rc.redactor.add("an-input-secret-1234")
    try:
        go(Transport(page_reply([1], "/records?cursor=2"), page_reply([2], None)),
           {"data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url"},
           secrets={"password": "p4ss-w0rd/9z"})
        assert rc.redactor.active and rc.redactor.redact("an-input-secret-1234") == MASK
        assert (list(rc.log.handlers), rc.log.propagate, rc.log.level) == before
    finally:
        rc.redactor.clear()


def test_a_test_writes_no_log_line_and_no_file(env, tmp_path):
    result = go(Transport(Reply(b"x", status=500)), {"retry_type": "disabled"})
    assert result["ok"] is False
    assert not env["log"].exists() or env["log"].read_text() == ""
    assert not (tmp_path / "ckpt").exists()


def test_warnings_of_the_run_are_in_the_answer_not_in_the_log(env):
    transport = Transport(
        page_reply([1], "https://%s/records?cursor=2" % HOST), page_reply([1], "https://%s/records?cursor=2" % HOST))
    result = go(transport, {"data_field": "items", "pagination_type": "response_body",
                            "response_attribute": "next_url"})
    assert result["ok"] is True and result["messages"] and "tested" not in result["messages"][0]
    assert not env["log"].exists() or "repeat" not in env["log"].read_text().lower()


def test_state_is_read_but_never_written_even_when_the_run_would_save_it(env):
    store = Store()
    result = go(Transport(Reply(b'[{"id":1}]')), {"state_tracking": "true"}, store=store)
    assert result["ok"] and store.finds and store.writes == []


def test_a_store_that_cannot_be_read_fails_the_test_with_the_states_words(env):
    class Broken(Store):
        def find(self, key):
            raise sc.StateStoreError(500)
    result = go(Transport(), {"state_tracking": "true"}, store=Broken())
    assert result["ok"] is False and "saved state could not be read" in result["message"]


def test_a_rotated_refresh_token_is_saved_as_a_real_run_does_and_never_shown(env):
    written = []
    account = {"authentication": "oauth", "login_url": "https://idp.example.test/token",
               "auth_request_params": '[{"name":"grant_type","value":"refresh_token"}]',
               "refresh_grant_params": '[{"name":"grant_type","value":"refresh_token"}]',
               "rotate_refresh_token": "true"}
    transport = Transport(
        Reply(json.dumps({"access_token": "access-0001-zz", "refresh_token": "rotated-refresh-BBBB2222",
                          "token_type": "Bearer", "expires_in": 300}).encode()),
        records(1))
    result = go(transport, secrets={"client_secret": "client-secret-Q7x9", "refresh_token": "stored-refresh-AAAA1111"},
                account=account, write_secret=lambda name, value: written.append((name, value)))
    dump = json.dumps(result)
    for secret in ("access-0001-zz", "rotated-refresh-BBBB2222", "stored-refresh-AAAA1111", "client-secret-Q7x9"):
        assert secret not in dump
    assert result["ok"] is True and written == [("refresh_token", "rotated-refresh-BBBB2222")]


def test_a_stored_refresh_token_refused_as_invalid_grant_tells_the_tester_how_to_clear_it(env):
    # The Test panel shows the run's WARNING in its messages: the advice must reach it whole.
    account = {"authentication": "oauth", "login_url": "https://idp.example.test/token",
               "auth_request_params": '[{"name":"grant_type","value":"client_credentials"}]'}
    transport = Transport(
        Reply(json.dumps({"error": "invalid_grant", "error_description": "SECRET-DETAIL"}).encode(),
              status=400),
        Reply(json.dumps({"access_token": "access-0001-zz", "token_type": "Bearer",
                          "expires_in": 300}).encode()),
        records(1))
    result = go(transport, secrets={"client_secret": "client-secret-Q7x9", "refresh_token": "stored-refresh-AAAA1111"},
                account=account)
    assert result["ok"] is True
    assert ("the stored refresh token of the account orders was refused (HTTP 400, invalid_grant); getting a "
            "token with auth_request_params instead; if this warning comes back, edit the account and press "
            "Delete under Refresh token and save, or enter a new one") in result["messages"]
    dump = json.dumps(result)
    for secret in ("SECRET-DETAIL", "access-0001-zz", "stored-refresh-AAAA1111", "client-secret-Q7x9"):
        assert secret not in dump


# ----------------------------------------------------- the leak sweep

PASSWORD = "p4ss w/ord&\"1\\ \u00e9"
API_KEY = "ak-9f8e7d6c5b4a"
UNUSED = "never-used-by-the-run-7777"


def forms(secret):
    return {secret, urllib.parse.quote(secret, safe=""), urllib.parse.quote_plus(secret),
            json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1]}


def echoing(everything):
    """A server that echoes every secret form in a header, a record and an allowed header."""
    body = json.dumps([{"echo": text} for text in everything]).encode()
    return Reply(body, content_type="application/json; echo=" + everything[0],
                 headers={"Set-Cookie": "s=" + everything[0], "X-Echo": everything[1]})


def test_no_secret_of_the_account_is_anywhere_in_the_answer(env):
    credential = base64.b64encode(("alice:" + PASSWORD).encode()).decode()
    secrets = {"password": PASSWORD, "apikey": API_KEY, "spare": UNUSED}
    everything = sorted(forms(PASSWORD) | forms(API_KEY) | forms(UNUSED) | {credential})
    params = {
        "collect_url": "https://%s/records?k=${secret:apikey}&plain=${secret:apikey|urlencode}" % HOST,
        "collect_method": "post_with_body",
        "collect_body": json.dumps({"key": "${secret:apikey}", "note": "x-${secret:apikey}-y"}),
        "collect_headers": json.dumps([{"name": "X-Api-Key", "value": "${secret:apikey}"},
                                       {"name": "User-Agent", "value": "ua-${secret:apikey}"}]),
        "safe_headers": "X-Api-Key, X-Echo",
    }
    transport = Transport(echoing(everything))
    result = go(transport, params, secrets=secrets)
    assert result["exchanges"], result
    for dump in (json.dumps(result), json.dumps(result, ensure_ascii=False)):
        for secret in (PASSWORD, API_KEY, UNUSED, credential):
            for form in forms(secret) | {credential}:
                assert form not in dump, form
    # The sweep is not vacuous: the requests did carry the key and the response did echo it.
    sent = transport.requests[0][0]
    assert API_KEY in sent.full_url and API_KEY in sent.data.decode()
    assert "Authorization" in {name.title() for name in dict(sent.header_items())}


def b64(text):
    return base64.b64encode(text.encode()).decode()


def encoded_forms(secret, chains=False):
    """What an API could echo of ``secret``: base64 of each spelling, and that in a URL. ``chains``:
    the secrets a template encodes twice (the run reports those chains)."""
    out = set()
    for form in forms(secret):
        out |= {b64(form), urllib.parse.quote(b64(form), safe=""), urllib.parse.quote_plus(b64(form))}
    if chains:
        out |= {b64(b64(secret)), urllib.parse.quote(b64(secret), safe=""),
                b64(urllib.parse.quote(b64(secret), safe=""))}
    return out


def test_no_base64_form_of_a_secret_is_anywhere_in_the_answer(env):
    secrets = {"password": PASSWORD, "apikey": API_KEY, "spare": UNUSED}
    everything = sorted(encoded_forms(PASSWORD) | encoded_forms(API_KEY, True) | encoded_forms(UNUSED))
    params = {
        "collect_url": "https://%s/records?k=${secret:apikey|base64}&c=${secret:apikey|base64|base64}" % HOST,
        "collect_method": "post_with_body",
        "collect_body": json.dumps({"a": "${secret:apikey|base64}", "b": "${secret:apikey|base64|base64}",
                                    "c": "${secret:apikey|urlencode|base64}",
                                    "d": "${secret:apikey|json|base64}",
                                    "e": "${secret:apikey|base64|urlencode}"}),
        "collect_headers": json.dumps([{"name": "X-Api-Key", "value": "${secret:apikey|base64}"}]),
        "safe_headers": "X-Api-Key, X-Echo",
    }
    transport = Transport(echoing(everything))
    result = go(transport, params, secrets=secrets)
    assert result["exchanges"], result
    for dump in (json.dumps(result), json.dumps(result, ensure_ascii=False)):
        for form in everything:
            assert form not in dump, form
    # Not vacuous: the requests did carry the base64 text, and what is shown is the mask per value.
    sent = transport.requests[0][0]
    assert b64(API_KEY) in sent.full_url and b64(b64(API_KEY)) in sent.data.decode()
    shown = result["exchanges"][0]["request"]
    assert shown["body"].count(MASK) == 5 and b64(API_KEY) not in json.dumps(shown)
    assert [r["text"] for r in result["records"]]


def test_a_login_account_masks_the_base64_of_the_token_and_the_password(env):
    token = "tok-Zq81xYv"
    password = "p4ss-w0rd/9z"
    account = dict(LOGGED, login_body='{"u": "alice", "p": "${password|base64}"}')
    echoed = sorted({b64(token), b64(b64(token)), b64(password), urllib.parse.quote(b64(password), safe="")})
    transport = Transport(Reply(json.dumps({"data": {"token": token}}).encode()),
                          Reply(json.dumps([{"echo": text} for text in echoed]).encode()))
    result = go(transport, {"collect_headers": json.dumps(
        [{"name": "X-T", "value": "${token|base64}"}, {"name": "X-T2", "value": "${token|base64|base64}"}])},
        secrets={"password": password}, account=account)
    assert result["ok"] is True, result["message"]
    sign_in = transport.requests[0][0]
    assert b64(password) in sign_in.data.decode()
    assert b64(token) in dict(transport.requests[1][0].header_items()).get("X-t")
    dump = json.dumps(result)
    for form in echoed:
        assert form not in dump, form
    assert dump.count(MASK) >= len(echoed)


def test_an_oauth_account_masks_the_base64_of_the_access_token(env):
    access = "access-0001-zz"
    account = {"authentication": "oauth", "login_url": "https://idp.example.test/token",
               "auth_request_params": '[{"name":"grant_type","value":"client_credentials"}]'}
    echoed = [b64(access), b64(b64(access))]
    transport = Transport(
        Reply(json.dumps({"access_token": access, "token_type": "Bearer", "expires_in": 300}).encode()),
        Reply(json.dumps([{"echo": text} for text in echoed]).encode()))
    result = go(transport, {"collect_headers": json.dumps(
        [{"name": "X-T", "value": "${token|base64}"}, {"name": "X-T2", "value": "${token|base64|base64}"}])},
        secrets={"client_secret": "client-secret-Q7x9"}, account=account)
    assert result["ok"] is True, result["message"]
    assert b64(access) in dict(transport.requests[1][0].header_items()).get("X-t")
    dump = json.dumps(result)
    for form in echoed + [access]:
        assert form not in dump, form


def test_a_secret_with_a_lone_surrogate_does_not_end_the_test_with_a_traceback(env):
    result = go(Transport(records(1)), secrets={"password": "p4ss-\ud800-w0rd"})
    assert isinstance(result, dict) and "traceback" not in json.dumps(result).lower()
    # The refusal the admin can act on, naming the secret and not its value.
    assert result["ok"] is False and result["message"] == (
        "the secret password of the account orders holds a character that cannot be sent (an "
        "unpaired surrogate); set it again on the account")


def test_a_secret_of_one_to_three_characters_is_masked_with_its_base64_in_a_test_run(env):
    # The test run masks a secret of any length (a log does not, min 4): its base64 too, and that
    # base64 as a URL spells it. "Zq" is a secret the run never sends.
    echoed = [b64("Zq"), "x " + urllib.parse.quote(b64("Zq"), safe="") + " y"]
    result = go(Transport(echoing(echoed)), secrets={"password": PASSWORD, "spare": "Zq"})
    assert result["ok"] is True, result["message"]
    dump = json.dumps(result)
    assert b64("Zq") not in dump and urllib.parse.quote(b64("Zq"), safe="") not in dump
    assert [r["text"] for r in result["records"]] == ['{"echo": "********"}', '{"echo": "x ******** y"}']


def test_the_sweep_bites_when_the_redactor_masks_nothing(env, monkeypatch):
    monkeypatch.setattr(auth_core.Redactor, "redact", lambda self, text: text)
    everything = [API_KEY, API_KEY]
    result = go(Transport(echoing(everything)), {"collect_headers": json.dumps(
        [{"name": "User-Agent", "value": "ua-${secret:apikey}"}])}, secrets={"password": PASSWORD, "apikey": API_KEY})
    assert API_KEY in json.dumps(result)


def test_a_one_character_secret_is_masked_in_a_test(env):
    result = go(Transport(Reply(b'[{"v": "zzq"}]')), secrets={"password": "q"})
    assert "q" not in json.dumps(result["records"]).replace("records", "")


@pytest.mark.parametrize("secret", ["q", "~?", "q~?"])
def test_a_one_to_three_character_secret_is_masked_in_every_spelling_of_its_base64(env, secret):
    spelled = b64_spellings(secret)
    spelled += [again for once in spelled for again in b64_spellings(once)]
    spelled = list(dict.fromkeys(spelled + [urllib.parse.quote(one, safe="") for one in spelled]))
    # One record: a test shows only the first few. The secret is one the run never sends.
    result = go(Transport(Reply(json.dumps([{"echo": spelled}]).encode())),
                secrets={"password": PASSWORD, "spare": secret})
    assert result["ok"] is True, result["message"]
    assert json.loads(result["records"][0]["text"]) == {"echo": [MASK] * len(spelled)}
    # A log and an event leave them: a value this short would blank ordinary text.
    log = auth_core.Redactor()
    log.add(secret)
    assert [log.redact(one) for one in spelled] == spelled


def test_the_hmac_signature_and_key_never_show(env):
    account = {"authentication": "hmac", "hmac_algorithm": "sha256", "hmac_encoding": "hex",
               "hmac_string_to_sign": "${method}\\n${path}\\n${timestamp}", "signature_header": "X-Signature",
               "timestamp_header": "X-Timestamp", "nonce_header": "X-Nonce"}
    key = "hmac-key-VERY-secret-00"
    result = go(Transport(records(1)), secrets={"hmac_key": key}, account=account)
    assert result["ok"] is True, result["message"]
    names = [h["name"] for h in result["exchanges"][0]["request"]["headers"]]
    assert "X-Signature" in names
    assert all(h["value"] == MASK for h in result["exchanges"][0]["request"]["headers"]
               if h["name"] in ("X-Signature", "X-Timestamp", "X-Nonce"))
    assert key not in json.dumps(result)


# ------------------------------------------------------------------ parity

def test_a_test_sends_the_requests_a_real_run_sends(env):
    def script():
        return Transport(page_reply([1, 2], "https://%s/records?cursor=2" % HOST),
                         page_reply([3, 4], "https://%s/records?cursor=4" % HOST),
                         page_reply([5], None))
    params = {"collect_url": API, "interval": "60", "data_field": "items",
              "pagination_type": "response_body", "response_attribute": "next_url"}
    real = script()
    writer = FakeWriter()
    fake = FakeTime()
    assert rc.collect(STANZA, dict(params), env["checkpoints"], writer, opener=real, now=NOW,
                      flush=lambda: None, clock=fake.clock, wall=fake.wall, stop=fake)
    tested = script()
    result = go(tested, params)
    assert [r[0].full_url for r in tested.requests] == [r[0].full_url for r in real.requests][:2]
    assert [dict(r[0].header_items()) for r in tested.requests] == [dict(r[0].header_items()) for r in real.requests][:2]
    assert [json.loads(r["text"]) for r in result["records"]] == [json.loads(e.data) for e in writer.events][:4]


def test_a_token_in_a_link_of_a_record_or_a_request_body_is_nowhere_in_the_answer(env):
    link = "https://other.example.test/x?page=2&access_token=third-party-Q7"
    params = {"collect_method": "post_with_body",
              "collect_body": '{"callback": "/done?token=template-Zx9&ok=1"}'}
    transport = Transport(Reply(json.dumps([{"next": link, "/seen?token=key-Lm4": 1}]).encode()))
    result = go(transport, params)
    assert result["ok"] is True, result["message"]
    dump = json.dumps(result)
    for token in ("third-party-Q7", "template-Zx9", "key-Lm4"):
        assert token not in dump
    assert json.loads(result["records"][0]["text"]) == {
        "next": "https://other.example.test/x?page=2&access_token=" + MASK, "/seen?token=" + MASK: MASK}
    assert result["exchanges"][0]["request"]["body"] == '{"callback": "/done?token=%s&ok=1"}' % MASK
    # The sweep is not vacuous: the tokens were sent and received.
    assert "template-Zx9" in transport.requests[0][0].data.decode()


def test_a_captured_link_header_is_hidden_in_the_record_and_shown_in_the_response_headers(env):
    link = '<https://api.example.test/x?page=2&access_token=third-party-Q7>; rel="next"'
    params = {"capture_response_headers": "true", "safe_headers": "Link"}
    result = go(Transport(Reply(b'[{"id": 1}]', headers={"Link": link})), params)
    assert json.loads(result["records"][0]["text"])["response_headers"]["link"] == \
        link.replace("third-party-Q7", MASK)
    # The response's own list keeps the rule for headers, which a real run's events share.
    shown = result["exchanges"][0]["response"]["headers"]
    assert {h["name"]: h["value"] for h in shown}["Link"] == link


def test_an_xml_answer_that_was_cut_off_shows_no_secret_in_its_sample_or_the_request_body(env):
    cut = "<r><user>bob</user><password>SECRET-cut-off"
    body = "<q><client_secret><![CDATA[SECRET-in-body"
    result = go(Transport(Reply(cut.encode(), content_type="text/xml")),
                {"collect_method": "post_with_body", "collect_body": body})
    assert result["records"][0]["text"] == "<r><user>bob</user><password>%s" % MASK
    assert result["exchanges"][0]["request"]["body"] == "<q><client_secret>%s" % MASK
    assert "SECRET-" not in json.dumps(result)


def test_an_xml_answer_that_nests_a_secret_shows_none_of_it_in_its_sample_or_the_request_body(env):
    answer = "<r><token><value>SECRET-nested</value></token><id>5</id></r>"
    body = '<q><client_secret><v k="SECRET-attr">SECRET-child</v></client_secret><id>5</id></q>'
    result = go(Transport(Reply(answer.encode(), content_type="text/xml")),
                {"collect_method": "post_with_body", "collect_body": body})
    assert result["records"][0]["text"] == "<r><token>%s</token><id>5</id></r>" % MASK
    assert result["exchanges"][0]["request"]["body"] == "<q><client_secret>%s</client_secret><id>5</id></q>" % MASK
    assert "SECRET-" not in json.dumps(result)


def test_xml_in_a_json_string_shows_no_secret_in_its_sample_or_the_request_body(env):
    answer = [{"payload": "<r><password>SECRET-element</password><id>5</id></r>",
               "envelope": '<r password="SECRET-attribute, two" n="2"/>', "cut": "<r><token>SECRET-cut", "id": 7}]
    body = json.dumps({"payload": "<q><client_secret>SECRET-in-body</client_secret></q>",
                       "envelope": "<q token='SECRET-body-attribute'/>"})
    result = go(Transport(Reply(json.dumps(answer).encode())),
                {"collect_method": "post_with_body", "collect_body": body})
    assert result["ok"] is True, result["message"]
    assert json.loads(result["records"][0]["text"]) == {
        "payload": "<r><password>%s</password><id>5</id></r>" % MASK,
        "envelope": '<r password="%s" n="2"/>' % MASK, "cut": "<r><token>%s" % MASK, "id": 7}
    assert json.loads(result["exchanges"][0]["request"]["body"]) == {
        "payload": "<q><client_secret>%s</client_secret></q>" % MASK, "envelope": "<q token='%s'/>" % MASK}
    assert "SECRET-" not in json.dumps(result)


def test_json_and_pairs_in_a_json_string_show_no_secret_in_its_sample_or_the_request_body(env):
    inner = json.dumps({"password": "SECRET-inner, two", "tokens": ["SECRET-list"], "id": 5})
    answer = [{"payload": inner, "log": "login failed for bob password=SECRET-pair id=5",
               "twice": json.dumps({"m": '{"client_secret": "SECRET-twice"}'}), "id": 7}]
    body = json.dumps({"payload": inner, "note": "Error: password: SECRET-note"})
    result = go(Transport(Reply(json.dumps(answer).encode())),
                {"collect_method": "post_with_body", "collect_body": body})
    assert result["ok"] is True, result["message"]
    shown = json.dumps({"password": MASK, "tokens": "%s", "id": 5}).replace('"%s"', MASK)
    assert json.loads(result["records"][0]["text"]) == {
        "payload": shown, "log": "login failed for bob password=%s id=5" % MASK,
        "twice": json.dumps({"m": '{"client_secret": "%s"}' % MASK}), "id": 7}
    assert json.loads(result["exchanges"][0]["request"]["body"]) == {
        "payload": shown, "note": "Error: password: %s" % MASK}
    assert "SECRET-" not in json.dumps(result)


def test_name_and_value_pairs_show_no_secret_in_a_sample_or_the_request_body(env):
    answer = [{"settings": [{"name": "password", "value": "SECRET-json"}, {"name": "region", "value": "eu"}],
               "xml": '<r><property name="password" value="SECRET-tag"/><entry key="api_key">SECRET-element</entry></r>',
               "packed": json.dumps({"Key": "DB_PASSWORD", "Value": "SECRET-packed"}), "id": 7,
               "printed": "{'name': 'password', 'value': 'SECRET-printed'} {name: token, value: SECRET-bare}"}]
    body = json.dumps({"ParameterKey": "DBPassword", "ParameterValue": "SECRET-body", "note": "kept"})
    result = go(Transport(Reply(json.dumps(answer).encode())),
                {"collect_method": "post_with_body", "collect_body": body})
    assert result["ok"] is True, result["message"]
    assert json.loads(result["records"][0]["text"]) == {
        "settings": [{"name": "password", "value": MASK}, {"name": "region", "value": "eu"}],
        "xml": '<r><property name="password" value="%s"/><entry key="api_key">%s</entry></r>' % (MASK, MASK),
        "packed": json.dumps({"Key": "DB_PASSWORD", "Value": MASK}), "id": 7,
        "printed": "{'name': 'password', 'value': '%s'} {name: token, value: %s}" % (MASK, MASK)}
    assert json.loads(result["exchanges"][0]["request"]["body"]) == {
        "ParameterKey": "DBPassword", "ParameterValue": MASK, "note": "kept"}
    assert "SECRET-" not in json.dumps(result)


def test_a_500_without_a_body_is_an_exchange_on_every_python(env):
    error = urllib.error.HTTPError(API, 500, "scripted", {"X-A": "b"}, None)
    result = go(Transport(error), {"retry_type": "disabled"})
    [sent] = result["exchanges"]
    assert sent["response"]["status"] == 500
    error = urllib.error.HTTPError(API, 500, "scripted", {"X-A": "b"}, io.BytesIO(b""))
    assert go(Transport(error), {"retry_type": "disabled"})["exchanges"][0]["response"]["status"] == 500


def test_a_whole_response_is_cut_at_the_time_the_test_has_left():
    import restcollector_http as http

    class Trickle:
        headers = {}

        def read1(self, size):
            return b"x"

    ticks = iter(range(100))
    with pytest.raises(TimeoutError):
        http._read_capped(Trickle(), 10 ** 6, lambda: next(ticks), 3)
    # Without a limit of its own a response keeps the module's.
    ticks = iter(range(100))
    with pytest.raises(TimeoutError):
        http._read_capped(Trickle(), 10 ** 6, lambda: next(ticks) * 1000, None)


def test_a_token_sent_in_the_body_is_masked_in_the_shown_request(env):
    account = {"authentication": "token", "token_location": "body"}
    token = 'body-tok "1" /+=&'
    params = {"collect_method": "post_with_body", "collect_body": '{"api_token": "${token|json}"}'}
    transport = Transport(records(1))
    result = go(transport, params, secrets={"api_token": token}, account=account)
    assert result["ok"] is True, result["message"]
    request = result["exchanges"][0]["request"]
    assert request["body"] == '{"api_token": "%s"}' % MASK, request["body"]
    assert "body-tok" not in json.dumps(result)
    # The sweep is not vacuous: the token was sent.
    assert json.loads(transport.requests[0][0].data.decode()) == {"api_token": token}


def test_a_basic_oauth_test_shows_neither_the_secret_nor_the_credential_even_when_safe(env):
    secret = "client-secret Q7x9:\u00e9"
    pair = "cid-1:%s" % urllib.parse.quote_plus(secret)
    header = base64.b64encode(pair.encode()).decode()
    account = {"authentication": "oauth", "login_url": "https://idp.example.test/token",
               "client_authentication": "basic", "client_id": "cid-1"}
    echo = json.dumps({"access_token": "access-0001-zz", "expires_in": 300, "note": "Basic " + header}).encode()
    transport = Transport(Reply(echo, headers={"X-Echo": header}),
                          Reply(json.dumps([{"seen": "Basic " + header, "pair": pair}]).encode(),
                                headers={"X-Echo": header}))
    result = go(transport, {"safe_headers": "Authorization, X-Echo"}, secrets={"client_secret": secret},
                account=account)
    assert result["ok"] is True, result["message"]
    for dump in (json.dumps(result), json.dumps(result, ensure_ascii=False)):
        for value in (secret, header, urllib.parse.quote_plus(secret)):
            assert value not in dump, value
    sent_headers = [h for e in result["exchanges"] for h in e["request"]["headers"]
                    if h["name"].lower() == "authorization"]
    assert {h["value"] for h in sent_headers} >= {"Basic " + MASK}


def test_a_test_run_signs_with_a_base64_key_and_never_shows_it(env):
    raw = bytes(range(0xe0, 0x100))
    stored = base64.b64encode(raw).decode()
    transport = Transport(records(1))
    result = go(transport, secrets={"hmac_key": stored},
                account={"authentication": "hmac", "hmac_key_encoding": "base64"})
    assert result["ok"] is True, result
    request = transport.requests[0][0]
    headers = {k.lower(): v for k, v in request.header_items()}
    parts = urllib.parse.urlsplit(request.full_url)
    canonical = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(parts.query)))
    text = "\n".join([request.get_method(), parts.path, canonical, headers["x-timestamp"],
                      hashlib.sha256(b"").hexdigest()])
    assert headers["x-signature"] == hmac.new(raw, text.encode(), hashlib.sha256).hexdigest()
    assert stored not in json.dumps(result)


def test_a_test_run_says_why_a_stored_key_cannot_be_used_and_never_shows_it(env):
    transport = Transport(records(1))
    result = go(transport, secrets={"hmac_key": "not-hex-Zq81xT"},
                account={"authentication": "hmac", "hmac_key_encoding": "hex"})
    assert result["ok"] is False and transport.requests == []
    dump = json.dumps(result)
    assert "the HMAC key of the account orders cannot be used: it is not valid hex" in dump
    assert "Zq81" not in dump


# ---------------------------------------------------------------- every value hidden

SEEN = "zqMarker7"
NUMBER = "918273645"
PLAIN = {"name": "password", "value": SEEN, "n": int(NUMBER), "f": 1.5, "t": True, "z": None, "e": "",
         "l": [SEEN, int(NUMBER), [], {}], "o": {"xml": "<a>%s</a>" % SEEN, "js": json.dumps({"k": SEEN})}}
LINKS = {"Link": "<https://%s/n/%s?c=%s>; rel=\"next\"" % (HOST, SEEN, SEEN), "Set-Cookie": SEEN, "X-Safe": SEEN}
BY_VALUE = {"pagination_type": "response_body", "response_attribute": "next", "data_field": "items"}


def reply(value, status=200, **headers):
    return Reply(json.dumps(value).encode(), status=status, headers=headers)


HIDDEN_CASES = {
    "records and headers": (lambda: [reply([PLAIN], **LINKS)], {
        "safe_headers": "X-Safe, Link, Set-Cookie", "capture_response_headers": "true",
        "event_fields": json.dumps([{"name": "ef", "value": "${record.value}"}])}),
    "500 body": (lambda: [reply({"error": SEEN}, 500, **LINKS)], {"safe_headers": "Link"}),
    "next link": (lambda: [reply([PLAIN], **LINKS), reply([PLAIN], **LINKS)], {"pagination_type": "rfc5988"}),
    "next value": (lambda: [reply({"items": [PLAIN], "next": SEEN}), reply({"items": [PLAIN], "next": SEEN})],
                   BY_VALUE),
    "next refused": (lambda: [reply({"items": [PLAIN], "next": "https://%s.example/x" % SEEN})], BY_VALUE),
    "discover": (lambda: [reply([{"id": SEEN, "p": SEEN}, {"id": NUMBER}, {"id": "a/" + SEEN}]), reply([PLAIN]),
                          reply({"e": SEEN}, 500), reply([PLAIN])], {
        "collect_url": "https://%s/v1/users/${id}/x-${id}/orders?a=${id}&api-version=2" % HOST,
        "discover_type": "http_request", "discover_url": "https://%s/v1/list?kind=all" % HOST,
        "collect_method": "post_with_body", "collect_body": '{"q": "${id}", "k": {"d": 1}}',
        "collect_headers": json.dumps([{"name": "X-Item", "value": "${id}"}])}),
    "discover paged": (lambda: [reply([{"id": SEEN}]), reply([PLAIN], **LINKS), reply([PLAIN], **LINKS)], {
        "collect_url": "https://%s/v1/${id}" % HOST, "discover_type": "http_request",
        "discover_url": "https://%s/l" % HOST, "pagination_type": "rfc5988"}),
}


@pytest.mark.parametrize("name", sorted(HIDDEN_CASES))
def test_a_run_that_hides_values_shows_none_of_what_the_api_sent(env, name):
    make, params = HIDDEN_CASES[name]
    off = json.dumps(go(Transport(*make()), params))
    assert SEEN in off  # the premise: without the option this run does show what the API sent
    result = go(Transport(*make()), params, hide_values=True)
    assert result["values_hidden"] is True
    dump = json.dumps(result)
    assert SEEN not in dump and NUMBER not in dump and "1.5" not in dump
    assert len(result["exchanges"]) == len(json.loads(off)["exchanges"])


def test_a_discovered_item_is_named_by_its_number_alone_and_the_rest_of_the_lines_stay(env):
    make, params = HIDDEN_CASES["discover"]
    off = go(Transport(*make()), params)
    result = go(Transport(*make()), params, hide_values=True)
    assert off["exchanges"][2]["item"] == "item 2 of 3 (id %s)" % NUMBER
    assert [e["item"] for e in result["exchanges"]] == [None, "item 1 of 3", "item 2 of 3", "item 3 of 3"]
    assert result["message"] == "1 of 3 discovered items failed"
    assert any(line.startswith("item 2 of 3: ") and "HTTP 500" in line for line in result["messages"]), result
    assert result["exchanges"][2]["response"]["status"] == 500
    assert [e["request"]["url"] for e in result["exchanges"][:2]] == [
        "https://%s/v1/list?kind=********" % HOST,
        "https://%s/v1/users/********/********/orders?a=********&api-version=********" % HOST]
    assert result["exchanges"][1]["request"]["body"] == '{"q": "********", "k": {"d": "********"}}'


def test_a_record_keeps_its_names_when_hidden(env):
    result = go(Transport(reply([PLAIN])), hide_values=True)
    assert json.loads(result["records"][0]["text"]) == {
        "name": tc.MASK, "value": tc.MASK, "n": tc.MASK, "f": tc.MASK, "t": tc.MASK, "z": tc.MASK, "e": tc.MASK,
        "l": [tc.MASK, tc.MASK, [], {}], "o": {"xml": tc.MASK, "js": tc.MASK}}


def test_a_record_that_echoes_a_secret_as_a_number_keeps_its_names_when_hidden(env):
    result = go(Transport(reply([{"pin": int(NUMBER), "user": "u"}])), secrets={"password": NUMBER},
                hide_values=True)
    assert result["records"][0]["text"] == '{"pin": "********", "user": "********"}'


@pytest.mark.parametrize("answers", [
    lambda: [reply({"access_token": SEEN, "x": SEEN}), reply([{"a": SEEN}])],
    lambda: [reply({"error": "invalid_client", "error_description": SEEN}, 401)],
    lambda: [reply({"error": SEEN}, 400)],
], ids=["a token", "a refusal", "an unknown refusal"])
def test_a_sign_in_shows_its_typed_address_and_parameter_names_and_no_value(env, answers):
    account = {"authentication": "oauth", "login_url": "https://%s/oauth/token" % HOST, "client_id": "cid-" + SEEN,
               "auth_request_params": json.dumps([{"name": "scope", "value": SEEN}])}
    result = go(Transport(*answers()), secrets={"client_secret": "s&x=3cret"}, account=account, hide_values=True)
    sent = result["exchanges"][0]["request"]
    assert sent["url"] == "https://%s/oauth/token" % HOST
    assert sent["body"] == "scope=********&client_secret=********"
    assert SEEN not in json.dumps(result) and "3cret" not in json.dumps(result)


def test_a_refresh_request_shows_the_typed_refresh_address(env):
    account = {"authentication": "oauth", "login_url": "https://%s/oauth/token" % HOST, "client_id": "cid",
               "refresh_url": "https://%s/oauth/renew" % HOST}
    result = go(Transport(reply({"access_token": "tok"}), reply([])),
                secrets={"client_secret": "s3cret", "refresh_token": "r3fresh"}, account=account, hide_values=True)
    assert result["exchanges"][0]["setting"] == "refresh_url"
    assert result["exchanges"][0]["request"]["url"] == "https://%s/oauth/renew" % HOST


def test_a_login_accounts_sign_in_shows_its_typed_address(env):
    account = {"authentication": "login", "username": "alice", "login_url": "https://%s/session/new?realm=%s" % (HOST, SEEN)}
    result = go(Transport(reply({"token": SEEN}), reply([])), secrets={"password": "s3cret"}, account=account,
                hide_values=True)
    assert result["exchanges"][0]["request"]["url"] == "https://%s/session/new?realm=********" % HOST
    assert SEEN not in json.dumps(result)


def test_a_run_that_stops_before_its_settings_are_read_still_says_values_are_hidden(env):
    result = go(Transport(), {"interval": "no"}, hide_values=True)
    assert result["ok"] is False and result["values_hidden"] is True and result["exchanges"] == []


def test_a_run_that_does_not_ask_for_hidden_values_says_so(env):
    assert go(Transport(reply([{"a": 1}])))["values_hidden"] is False


def test_the_endpoints_runner_hands_hide_values_to_the_run(monkeypatch):
    stubbed = ("splunk", "splunk.persistconn", "splunk.persistconn.application")
    for name in stubbed:
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules[stubbed[-1]].PersistentServerConnectionApplication = object
    monkeypatch.delitem(sys.modules, "restcollector_testrun_rest", raising=False)
    handler = importlib.import_module("restcollector_testrun_rest")
    monkeypatch.delitem(sys.modules, "restcollector_testrun_rest")  # not left behind with the stubs
    asked = []
    monkeypatch.setattr(handler.testrun, "run_test", lambda *args, **kwargs: asked.append(kwargs["hide_values"]))
    monkeypatch.setattr(handler.accounts, "make_account_reader", lambda uri, token: None)
    for hide in (True, False):
        handler.make_runner("https://127.0.0.1:8089", "key")(None, {"collect_url": API}, None, None, hide)
    assert asked == [True, False]


def test_a_google_accounts_token_address_stands_in_no_setting_and_its_path_is_hidden(env):
    account = {"authentication": "google_service_account", "scopes": "https://www.googleapis.com/auth/x"}
    key = json.dumps(sa_keys.key_file(2048), separators=(",", ":"))
    result = go(Transport(reply({"access_token": "ya29.tok"}), reply([])), secrets={"service_account_key": key},
                account=account, hide_values=True)
    token = result["exchanges"][0]
    assert token["setting"] == "token_uri"
    path = urllib.parse.urlsplit(sa_keys.TOKEN_URI).path.strip("/")
    assert token["request"]["url"] == "https://%s/%s" % (
        urllib.parse.urlsplit(sa_keys.TOKEN_URI).netloc, "/".join([tc.MASK] * len(path.split("/"))))
    assert token["request"]["body"] == "grant_type=********&assertion=********"


def test_a_next_page_links_address_shows_the_typed_parts_and_hides_the_rest_when_values_are_hidden(env):
    link = "<%s/%s?cursor=%s#%s>; rel=\"next\"" % (API, SEEN, SEEN, SEEN)
    result = go(Transport(reply([{"a": 1}], Link=link), reply([])), {"pagination_type": "rfc5988"}, hide_values=True)
    assert [e["request"]["url"] for e in result["exchanges"]] == [API, API + "/********?cursor=********"]


def test_the_notes_and_the_cut_short_list_name_a_discovered_item_by_number_alone(env):
    def answers():
        more = {"items": [{"a": 1}], "next": "%s?page=2" % API}
        again = {"items": [{"a": 2}], "next": "%s?page=3" % API}
        return [reply([{"id": SEEN}]), reply(more), reply(again)]

    params = dict(BY_VALUE, collect_url=API + "?for=${id}", discover_type="http_request",
                  discover_url="https://%s/l" % HOST)
    off = go(Transport(*answers()), params)
    assert off["cut_short"] and SEEN in off["cut_short"][0]  # the premise: the note does name the item
    result = go(Transport(*answers()), params, hide_values=True)
    assert result["cut_short"] == [
        "Stopped after 2 pages of collect_url for item 1 of 1: the run would ask for page 3."]
    assert result["cut_short"][0] in result["notes"] and SEEN not in json.dumps(result)
    # Status codes, counts, times and the app's own wording stay.
    assert result["message"] == "Test finished: 3 requests, 2 records." and result["records_total"] == 2
    assert [e["response"]["status"] for e in result["exchanges"]] == [200, 200, 200]
    assert result["range"] == off["range"] and result["range"]["latest"] == NOW
    assert all(isinstance(e["response"]["elapsed_ms"], int) for e in result["exchanges"])


# ----------------------------------------- a dotted key: a name that holds a dot


def test_a_test_run_follows_a_dotted_key_to_the_next_page(env):
    link = "https://%s/v1/items?$skiptoken=1" % HOST
    transport = Transport(Reply(json.dumps({"value": [1], "@odata.nextLink": link}).encode()),
                          Reply(b'{"value": [2]}'))
    result = go(transport, {"data_field": "value", "pagination_type": "response_body",
                            "response_attribute": "@odata.nextLink"})
    assert result["ok"] is True and result["records_total"] == 2
    assert [e["page"] for e in result["exchanges"]] == [1, 2]
    assert len(transport.requests) == 2


def test_a_token_under_a_dotted_key_is_masked_when_the_api_echoes_it(env):
    token = "tok-Zq81xYv"
    transport = Transport(Reply(json.dumps({"auth.token": token}).encode()),
                          Reply(json.dumps([{"seen": token, "note": "you sent " + token}]).encode()))
    account = dict(LOGGED, token_attribute="auth.token")
    result = go(transport, secrets={"password": "p4ss-w0rd/9z"}, account=account)
    assert result["ok"] is True, result["message"]
    assert result["records_total"] == 1 and MASK in result["records"][0]["text"]
    assert token not in json.dumps(result)


def test_oauth_tokens_under_a_dotted_key_are_masked_when_the_api_echoes_them(env):
    access, rotated, written = "access-0001-zz", "rotated-refresh-BBBB2222", []
    account = {"authentication": "oauth", "login_url": "https://idp.example.test/token",
               "token_attribute": "auth.access", "refresh_token_field": "auth.renewal",
               "rotate_refresh_token": "true"}
    transport = Transport(
        Reply(json.dumps({"auth.access": access, "auth.renewal": rotated}).encode()),
        Reply(json.dumps([{"seen": access, "note": "you sent %s and %s" % (access, rotated)}]).encode()))
    result = go(transport, secrets={"client_secret": "client-secret-Q7x9", "refresh_token": "stored-refresh-AAAA1111"},
                account=account, write_secret=lambda name, value: written.append((name, value)))
    assert result["ok"] is True, result["message"]
    assert dict(transport.requests[1][0].header_items())["Authorization"] == "Bearer " + access
    assert written == [("refresh_token", rotated)]
    assert result["records_total"] == 1 and MASK in result["records"][0]["text"]
    dump = json.dumps(result)
    assert access not in dump and rotated not in dump


# ---------------------------------------------- nothing at the next-page attribute (#521)

def nothing_there(request="collect_url", setting="response_attribute", item=None):
    where = "" if item is None else " for %s" % item
    return ("Paging stopped after page 1 of %s%s: the first response had nothing at %s. This may be the only page; "
            "if the API has more, check %s." % (request, where, setting, setting))


BY_BODY = {"data_field": "items", "pagination_type": "response_body", "response_attribute": "meta.paging.nxt"}
BY_HEADER = {"data_field": "items", "pagination_type": "response_header", "response_attribute": "X-Nxt"}
# The whole body as one record: for an answer that is no object and has no ``items``.
WHOLE = dict(BY_BODY, data_field="")
NEXT = "https://%s/records?cursor=2" % HOST


def answered(headers=None, **body):
    body.setdefault("items", [{"id": 1}])
    return Reply(json.dumps(body).encode(), headers=headers)


def under(value):
    return {"paging": {"nxt": value}}


def assert_noted(result, *notes):
    """The test succeeded, the notes are exactly ``notes`` and none of them says the run was cut short."""
    assert result["ok"] is True, (result["message"], result["messages"])
    assert result["notes"] == list(notes)
    assert result["cut_short"] == [] and result["messages"] == []


@pytest.mark.parametrize("params, reply", [
    # The typo the item was filed for: the API says meta.paging.next, the setting meta.paging.nxt.
    (BY_BODY, lambda: answered(meta={"paging": {"next": NEXT}})),
    (BY_BODY, lambda: answered(meta=None)),
    (WHOLE, lambda: Reply(b'[{"id": 1}]')),
    (WHOLE, lambda: Reply(b'"only text in quotes"')),
    (WHOLE, lambda: Reply(b"only plain text", content_type="text/plain")),
    (BY_HEADER, lambda: answered(headers={"X-Next": NEXT})),
], ids=["typo", "parent-null", "list", "json-text", "plain-text", "header"])
def test_a_first_response_with_nothing_at_the_attribute_is_noted(env, params, reply):
    result = go(Transport(reply()), params)
    assert_noted(result, nothing_there())
    assert result["message"] == "Test finished: 1 request, 1 record."


EMPTY_OFF = dict(BY_BODY, stop_on_empty_results="false")
BY_MORE = dict(BY_BODY, last_page_expression="more == false")


# Each case twice: paging ends on page 1 without a note, and its twin, where only the thing under
# test differs, has one. A "no note" assertion alone would pass with the feature taken out.
@pytest.mark.parametrize("quiet, twin", [
    ((BY_BODY, lambda: [answered(meta=under(None))]), (BY_BODY, lambda: [answered()])),
    ((BY_BODY, lambda: [answered(meta=under(""))]), (BY_BODY, lambda: [answered()])),
    ((BY_BODY, lambda: [answered(meta=under("  "))]), (BY_BODY, lambda: [answered()])),
    ((BY_HEADER, lambda: [answered(headers={"X-Nxt": ""})]), (BY_HEADER, lambda: [answered()])),
    ((BY_MORE, lambda: [answered(more=False)]), (BY_MORE, lambda: [answered(more=True)])),
    ((BY_BODY, lambda: [answered(items=[])]), (EMPTY_OFF, lambda: [answered(items=[])])),
    ((BY_BODY, lambda: [answered(meta=under(NEXT)), answered()]), (BY_BODY, lambda: [answered()])),
    ((BY_HEADER, lambda: [answered(headers={"X-Nxt": NEXT}), answered()]), (BY_HEADER, lambda: [answered()])),
    (({"data_field": "items", "pagination_type": "rfc5988"}, lambda: [answered()]),
     (dict(BY_HEADER, response_attribute="Link"), lambda: [answered()])),
], ids=["null", "empty", "spaces", "header-empty", "expression", "empty-page", "page-2-body",
        "page-2-header", "link-header"])
def test_paging_that_ends_for_another_reason_or_on_a_present_value_has_no_note(env, quiet, twin):
    params, replies = quiet
    assert_noted(go(Transport(*replies()), params))
    params, replies = twin
    assert_noted(go(Transport(*replies()), params), nothing_there())


BY_DISCOVER = dict(DISCOVER, discover_data_field="items", discover_pagination_type="response_body",
                   discover_response_attribute="nxt")


@pytest.mark.parametrize("params, reply", [
    (BY_DISCOVER, lambda: answered(next=NEXT)),
    (dict(BY_DISCOVER, discover_pagination_type="response_header", discover_response_attribute="X-Nxt"),
     lambda: answered(headers={"X-Next": NEXT})),
], ids=["body", "header"])
def test_a_discover_request_with_nothing_at_its_attribute_is_noted_by_its_own_settings(env, params, reply):
    result = go(Transport(reply(), records(1)), params)
    assert_noted(result, nothing_there("discover_url", "discover_response_attribute"))
    assert [e["stage"] for e in result["exchanges"]] == ["discover", "collect"]


@pytest.mark.parametrize("params, reply", [
    (BY_DISCOVER, lambda: answered(nxt=None)),
    (dict(BY_DISCOVER, discover_pagination_type="response_header", discover_response_attribute="X-Nxt"),
     lambda: answered(headers={"X-Nxt": ""})),
], ids=["body-null", "header-empty"])
def test_a_discover_request_whose_attribute_is_there_but_empty_has_no_note(env, params, reply):
    assert_noted(go(Transport(reply(), records(1)), params))


def test_each_discovered_item_without_the_value_has_its_own_note(env):
    params = dict(DISCOVER, **BY_BODY)
    result = go(Transport(items_reply(3), answered(), answered(meta=under(None)), answered()), params)
    assert_noted(result, nothing_there(item="item 1 of 3 (id 0)"), nothing_there(item="item 3 of 3 (id 2)"))


def test_a_test_that_hides_values_names_an_item_by_its_number_alone(env):
    params = dict(DISCOVER, **BY_BODY)
    found = Reply(b'[{"id": "zz-first"}, {"id": "zz-second"}]')
    result = go(Transport(found, answered(), answered(meta=under(None))), params, hide_values=True)
    assert_noted(result, nothing_there(item="item 1 of 2"))
    assert "zz-first" not in json.dumps(result["notes"])


def test_the_note_repeats_neither_the_path_nor_anything_the_api_sent(env):
    params = dict(DISCOVER, **BY_BODY)
    params["response_attribute"] = "zzparent.zzleaf"
    transport = Transport(Reply(b'[{"id": "zzident", "name": "zzname"}]'),
                          answered(items=["zzrecord"], zzparent={"zzother": "zzvalue"},
                                   headers={"X-Zz": "zzheader"}))
    result = go(transport, params)
    assert_noted(result, nothing_there(item="item 1 of 1 (id zzident)"))
    assert "zz" not in result["notes"][0].replace("zzident", "")


def test_the_note_stays_when_a_later_item_fails_the_test(env):
    params = dict(DISCOVER, retry_type="disabled", **BY_BODY)
    result = go(Transport(items_reply(2), answered(), Reply(b"x", status=500)), params)
    assert result["ok"] is False and result["message"] == "1 of 2 discovered items failed"
    assert result["notes"] == [nothing_there(item="item 1 of 2 (id 0)")]
    assert result["cut_short"] == []


def test_the_discover_note_stays_when_the_items_are_too_many_to_collect(env):
    found = [{"id": n} for n in range(discovercore.MAX_ITEMS + 1)]
    result = go(Transport(answered(items=found)), BY_DISCOVER)
    assert result["ok"] is False and "items, more than" in result["message"]
    assert result["notes"] == [nothing_there("discover_url", "discover_response_attribute")]


# ---------------------------------------------- records against a key's order (#522)

def against(rule, key="top", items=None):
    """The note for ``key``, kept by ``rule``, whose records did not come in the order the rule needs."""
    found = "" if items is None else " (%d discovered item%s)" % (items, "" if items == 1 else "s")
    return ("State key %s%s: the records are not in the order %s needs: the %s value first, over all pages. "
            "In another order, a run that fails part-way or stops at a page limit can make the next run skip "
            "records or collect some again. Ask the API for that order, for example with a sort parameter."
            % (key, found, rule, {"greatest": "smallest", "least": "largest"}[rule]))


AS_TEXT = (" Text is compared character by character, so the text 10 comes before the text 9. For numbers sent as text, "
           "name a field that holds a number in state_update_expression instead.")


def mixed(rule, key="top", items=None, after_order=False):
    """The sentences for values that changed between number and text, alone or after those of the order."""
    found = "" if items is None else " (%d discovered item%s)" % (items, "" if items == 1 else "s")
    text = ("ts values change between number and text, which %s cannot compare, so the saved value can be the "
            "wrong one. In state_update_expression, name a field that is always a number or always text." % rule)
    return " I" + text if after_order else "State key %s%s: i%s" % (key, found, text)


def ordered(rule="greatest", **extra):
    return dict({"data_field": "items", "state_tracking": "true", "state_update_expression": "top=n",
                 "state_merge_expression": "top=" + rule}, **extra)


def numbered(*values):
    return answered(items=[{"n": value} for value in values])


def listed(params, *values, **kwargs):
    return go(Transport(numbered(*values)), params, **kwargs)


@pytest.mark.parametrize("rule, values", [("greatest", (3, 2, 1)), ("least", (1, 2, 3))])
def test_records_against_the_order_their_key_needs_are_noted(env, rule, values):
    result = listed(ordered(rule), *values)
    assert_noted(result, against(rule))
    assert result["message"] == "Test finished: 1 request, 3 records."


# Each "no note" case with its twin, which differs only in the thing under test and has the note.
@pytest.mark.parametrize("rule, quiet, twin", [
    ("greatest", (1, 2, 3), (3, 2, 1)),
    ("least", (3, 2, 1), (1, 2, 3)),
    ("greatest", (5,), (5, 4)),
    ("least", (5,), (5, 6)),
    ("greatest", (5, 5, 5), (5, 5, 4)),
    ("least", (5, 5, 5), (5, 5, 6)),
    ("greatest", (1, 1.0, 2), (1, 2, 1.0)),
    ("greatest", (2, None, True, [1], 3), (2, None, True, [1], 1)),
], ids=["greatest-in-order", "least-in-order", "one-record-greatest", "one-record-least", "equal-greatest",
        "equal-least", "int-and-float", "unusable-values"])
def test_records_that_never_go_against_the_rule_have_no_note(env, rule, quiet, twin):
    assert_noted(listed(ordered(rule), *quiet))
    assert_noted(listed(ordered(rule), *twin), against(rule))


def test_a_value_against_the_rule_on_page_2_alone_is_noted(env):
    params = ordered(pagination_type="response_body", response_attribute="next_url")

    def pages(second):
        return Transport(page_reply([{"n": 5}, {"n": 6}], "/records?cursor=2"), page_reply([{"n": second}], None))

    assert_noted(go(pages(7), params))
    assert_noted(go(pages(4), params), against("greatest"))


@pytest.mark.parametrize("values", [(5, "1"), ("1", 5)])
def test_values_that_change_between_number_and_text_are_noted_as_that(env, values):
    assert_noted(listed(ordered(), *values), mixed("greatest"))
    assert_noted(listed(ordered("least"), *values), mixed("least"))


def test_numbers_in_order_before_a_text_are_noted_as_mixed_alone(env):
    assert_noted(listed(ordered(), 1, 2, "3"), mixed("greatest"))
    # For least the numbers before it had already gone against the rule.
    assert_noted(listed(ordered("least"), 1, 2, "3"), against("least") + mixed("least", after_order=True))


def test_values_against_the_rule_and_of_both_kinds_are_noted_once_as_both(env):
    assert_noted(listed(ordered(), 3, 2, "1"), against("greatest") + mixed("greatest", after_order=True))


@pytest.mark.parametrize("rule, values", [("greatest", ("b", "a")), ("greatest", ("9", "10")), ("least", ("a", "b"))])
def test_text_against_the_rule_is_noted_as_compared_character_by_character(env, rule, values):
    assert_noted(listed(ordered(rule), *values), against(rule) + AS_TEXT)


@pytest.mark.parametrize("cause, told, done", [
    # The note asks for the other order: the same records, sorted that way.
    ([{"n": 3}, {"n": 2}], {}, [{"n": 2}, {"n": 3}]),
    # Ids sent as text, listed in order, which no sorting helps: a field that holds a number.
    ([{"n": "9", "id": 9}, {"n": "10", "id": 10}], {"state_update_expression": "top=id"},
     [{"n": "9", "id": 9}, {"n": "10", "id": 10}]),
    # Values of both kinds: a field that is always a number.
    ([{"n": 5, "id": 1}, {"n": "x", "id": 2}], {"state_update_expression": "top=id"},
     [{"n": 5, "id": 1}, {"n": "x", "id": 2}]),
], ids=["sorted", "text-ids", "one-kind"])
def test_doing_what_the_note_says_makes_it_go(env, cause, told, done):
    assert len(go(Transport(answered(items=cause)), ordered())["notes"]) == 1
    assert_noted(go(Transport(answered(items=done)), ordered(**told)))


@pytest.mark.parametrize("rule", ["greatest", "least"])
def test_a_key_read_from_the_event_time_is_never_noted(env, rule):
    params = ordered(rule, state_update_expression="seen=_time,top=n",
                     state_merge_expression="seen=%s,top=%s" % (rule, rule))
    values = (3, 2, 1) if rule == "greatest" else (1, 2, 3)
    # Beside it, the same rule on a key read from the records is noted.
    assert_noted(listed(params, *values), against(rule))


def test_a_latest_written_key_is_never_noted(env):
    assert_noted(listed(ordered("latest_written"), 3, 1, 2, "0"))
    assert_noted(listed(ordered(), 3, 1, 2), against("greatest"))


def test_with_state_tracking_off_there_is_no_note(env):
    off = ordered(state_tracking="false")
    del off["state_update_expression"], off["state_merge_expression"]
    assert_noted(listed(off, 3, 2, 1))
    assert_noted(listed(dict(off, state_tracking="true", state_update_expression="top=n",
                             state_merge_expression="top=greatest"), 3, 2, 1), against("greatest"))


def test_the_saved_value_is_not_compared_and_the_store_is_only_read(env):
    def saved():
        return Store({sc.record_key(STANZA): sc.encode_record(STANZA, None, {"top": 99}, 1)})

    quiet, noted = saved(), saved()
    assert_noted(listed(ordered(), 1, 2, store=quiet))
    assert_noted(listed(ordered(), 2, 1, store=noted), against("greatest"))
    assert quiet.finds and quiet.writes == [] and noted.finds and noted.writes == []


def test_the_note_stays_on_a_test_that_fails_after_the_page_against_the_rule(env):
    params = ordered(pagination_type="response_body", response_attribute="next_url", retry_type="disabled")
    result = go(Transport(page_reply([{"n": 6}, {"n": 5}], "/records?cursor=2"), Reply(b"x", status=500)), params)
    assert result["ok"] is False and result["message"].startswith("page 2: ")
    assert result["notes"] == [against("greatest")] and result["cut_short"] == []


def test_two_keys_have_a_line_each_in_the_order_of_their_names(env):
    params = ordered(state_update_expression="zed=n,alpha=m", state_merge_expression="zed=greatest,alpha=least")
    result = go(Transport(answered(items=[{"n": 2, "m": 1}, {"n": 1, "m": 2}])), params)
    assert_noted(result, against("least", "alpha"), against("greatest", "zed"))


def found(*ids):
    return Reply(json.dumps([{"id": value} for value in ids]).encode())


def test_discovered_items_have_one_line_a_key_with_how_many_and_are_not_compared_with_each_other(env):
    params = dict(DISCOVER, **ordered())
    # Each item's own records rise; the second item's are all below the first's.
    assert_noted(go(Transport(found(1, 2), numbered(5, 6), numbered(1, 2)), params))
    result = go(Transport(found(1, 2), numbered(5, 6), numbered(2, 1)), params)
    assert_noted(result, against("greatest", items=1))
    result = go(Transport(found(1, 2, 3), numbered(6, 5), numbered(1, 2), numbered(8, 7)), params)
    assert_noted(result, against("greatest", items=2))


def test_what_each_discovered_item_showed_is_put_in_the_one_line(env):
    params = dict(DISCOVER, **ordered())
    result = go(Transport(found(1, 2), numbered(2, 1), numbered("b", 3)), params)
    assert_noted(result, against("greatest", items=2) + mixed("greatest", after_order=True))


def test_a_discovered_item_that_fails_is_still_counted(env):
    params = dict(DISCOVER, retry_type="disabled", **ordered(pagination_type="response_body",
                                                            response_attribute="next_url"))
    result = go(Transport(found(1, 2), page_reply([{"n": 6}, {"n": 5}], "/records?cursor=2"),
                          Reply(b"x", status=500), page_reply([{"n": 2}, {"n": 1}], None)), params)
    assert result["ok"] is False and result["message"] == "1 of 2 discovered items failed"
    assert result["notes"] == [against("greatest", items=2)] and result["cut_short"] == []


def test_a_test_that_hides_values_has_the_same_note_with_no_value_and_no_item_id(env):
    params = dict(DISCOVER, **ordered())

    def run(hide):
        replies = Transport(found("zzident"), numbered("zzsecond", "zzfirst"))
        return go(replies, params, hide_values=hide)

    shown, hidden = run(False), run(True)
    assert_noted(hidden, against("greatest", items=1) + AS_TEXT)
    assert shown["notes"] == hidden["notes"] and "zz" not in json.dumps(hidden["notes"])


@pytest.mark.parametrize("key", ["token", "api_key", "password"])
@pytest.mark.parametrize("hide_values", [False, True])
def test_the_note_names_a_key_called_like_a_secret(env, key, hide_values):
    params = ordered(state_update_expression=key + "=n", state_merge_expression=key + "=greatest")
    assert_noted(listed(params, 2, 1, hide_values=hide_values), against("greatest", key))


def test_a_test_that_fails_before_the_saved_state_is_set_up_is_still_an_answer(env):
    # The order notes are read after every test, also one that never got as far as its saved state.
    transport = Transport()
    result = go(transport, ordered(retry_type="sometimes"))
    assert result["ok"] is False and "retry_type" in result["message"]
    assert result["notes"] == [] and transport.requests == []
