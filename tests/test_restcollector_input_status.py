"""Unit tests of what a run leaves for the Inputs page (the last-run record) and of
the log level the input applies."""
import json
import logging
import os

import pytest

import restcollector as rc
import restcollector_core as core
import restcollector_settingscore as ss
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    API, HOST, LOGGED, NOW, OWN, PASSWORD, STANZA, TOKEN, FakeTime, FakeWriter, Reply, Slow,
    Transport, discovered, env, error_lines, log_text, login_json, page_reply, paged, reply_json,
    run)


def record_path(env):
    return os.path.join(env["checkpoints"], core.status_name(STANZA))


def last_run(env):
    with open(record_path(env), encoding="utf-8") as handle:
        return core.decode_last_run(handle.read())


def test_a_successful_run_leaves_the_record_with_its_record_count_and_time(env):
    ok, _ = run(env, Transport(Reply(b'[{"id":1},{"id":2},{"id":3}]')))
    assert ok
    assert last_run(env) == {"finished": NOW, "ok": True, "records": 3, "pages": None, "message": ""}


def test_a_paged_run_counts_its_pages(env):
    transport = Transport(page_reply([1, 2], "/records?cursor=2"), page_reply([3], None))
    ok, _ = paged(env, transport)
    assert ok and last_run(env)["records"] == 3 and last_run(env)["pages"] == 2


def test_a_failed_run_says_why_with_the_same_text_as_the_log(env):
    ok, _ = run(env, Transport(Reply(b"nope", status=500)), {"retry_type": "disabled"})
    assert not ok
    found = last_run(env)
    assert found["ok"] is False and found["records"] is None
    assert found["message"] == "the server answered HTTP 500 to the collect_url request"
    assert found["message"] in log_text(env)
    assert HOST not in found["message"]


def test_a_failure_on_page_two_names_the_page(env):
    ok, _ = paged(env, Transport(page_reply([1], "/records?cursor=1"), Reply(b"no", status=500)))
    assert not ok and last_run(env)["message"].startswith("page 2: the server answered HTTP 500")


def test_a_failed_run_after_a_good_one_replaces_the_record(env):
    run(env, Transport(Reply(b"[1]")))
    assert last_run(env)["ok"] is True
    run(env, Transport(Reply(b"x", status=500)), now=NOW + 60, params={"retry_type": "disabled"})
    assert last_run(env)["ok"] is False


def test_a_secret_registered_in_the_run_never_reaches_the_record(env):
    # The sign-in works, then the collect request fails: the message is built from the
    # run's own text, and the redactor masks every value the run registered.
    transport = Transport(login_json(), Reply(b"x", status=500))
    ok, _ = run(env, transport, LOGGED | {"retry_type": "disabled"}, secrets={OWN: PASSWORD})
    assert not ok
    text = open(record_path(env), encoding="utf-8").read()
    assert PASSWORD not in text and TOKEN not in text and HOST not in text
    rc.redactor.add("sk-live-123")
    try:
        assert "sk-live-123" not in rc.redactor.redact("failed: sk-live-123")
    finally:
        rc.redactor.clear()


def test_a_message_that_holds_a_secret_is_masked_when_the_record_is_written(env, monkeypatch):
    def failing(*args, **kwargs):
        rc.redactor.add("sk-live-123")
        raise ValueError("boom")
    monkeypatch.setattr(rc.core, "describe_error", lambda exc: "request with sk-live-123 failed")
    monkeypatch.setattr(rc.auth_core, "send_with_auth", lambda *a, **k: (rc.redactor.add("sk-live-123"), (_ for _ in ()).throw(ValueError("x")))[1])
    ok, _ = run(env, Transport(Reply(b"[]")))
    assert not ok
    text = open(record_path(env), encoding="utf-8").read()
    assert "sk-live-123" not in text and "********" in text


def test_a_run_that_discovers_nothing_still_records_a_success(env):
    ok, _ = discovered(env, Transport(reply_json([])))
    assert ok and last_run(env)["ok"] is True and last_run(env)["records"] == 0


def test_a_discover_run_totals_its_records_and_a_failed_item_fails_the_record(env):
    transport = Transport(reply_json(["a", "b"]), reply_json([{"n": 1}]), reply_json([{"n": 2}, {"n": 3}]))
    ok, _ = discovered(env, transport)
    assert ok and last_run(env)["records"] == 3
    transport = Transport(reply_json(["a", "b"]), reply_json([{"n": 1}]), Reply(b"x", status=500))
    ok, _ = discovered(env, transport)
    assert not ok
    found = last_run(env)
    assert found["ok"] is False and found["message"].startswith("1 of 2 discovered items failed")


def test_a_discover_failure_is_recorded_as_discover_colon_and_the_reason(env):
    ok, _ = discovered(env, Transport(Reply(b"x", status=500)), {"retry_type": "disabled"})
    assert not ok
    message = last_run(env)["message"]
    assert message.startswith("discover: ") and "discover : " not in message


def test_a_non_ascii_or_control_character_failure_message_still_reaches_the_page(env, monkeypatch):
    # An API's error in another language, or one with a NUL in it, used to leave a record the
    # reader refused (over its size cap, or holding a NUL): the page then said "Not run yet".
    for said, shown in (("\u00e9chec " * 400, "\u00e9chec"), ("a\x00b\x01c\u2028d", "a b c d")):
        monkeypatch.setattr(rc.core, "describe_error", lambda exc, said=said: said)
        ok, _ = run(env, Transport(Reply(b"nope", status=500)), {"retry_type": "disabled"})
        assert not ok
        found = last_run(env)
        assert found is not None and found["ok"] is False and shown in found["message"]


def test_a_run_stopped_by_splunk_records_that(env):
    fake = FakeTime()
    fake.requested = True
    transport = Transport(Reply(b"x", status=503), Reply(b"x", status=503))
    ok, _ = run(env, transport, {"retry_type": "static", "retry_limit": "2"}, fake=fake)
    assert not ok
    found = last_run(env)
    assert found["ok"] is False and "stopped" in found["message"]


def test_a_record_that_cannot_be_written_warns_once_and_never_changes_the_result(env):
    os.makedirs(env["checkpoints"], exist_ok=True)
    os.makedirs(record_path(env))  # a directory where the record goes: os.replace fails
    ok, writer = run(env, Transport(Reply(b'[{"id":1}]')))
    assert ok and [e.data for e in writer.events] == ['{"id":1}']
    warnings = [l for l in log_text(env).splitlines() if "last-run record could not be written" in l]
    assert len(warnings) == 1 and "WARNING" in warnings[0]
    assert core.decode_state(open(os.path.join(env["checkpoints"], core.checkpoint_name(STANZA))).read()) == NOW


def test_the_record_is_replaced_whole_never_half_written(env, monkeypatch):
    run(env, Transport(Reply(b"[1]")))
    before = open(record_path(env), encoding="utf-8").read()
    monkeypatch.setattr(rc.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("full")))
    run(env, Transport(Reply(b"[1,2]")), now=NOW + 60)
    assert open(record_path(env), encoding="utf-8").read() == before


# ------------------------------------------------------------ log level

@pytest.fixture
def level_reset():
    yield
    rc.log.setLevel(logging.INFO)


@pytest.mark.parametrize("text,expected", [
    ("DEBUG", logging.DEBUG), ("debug", logging.DEBUG), ("WARNING", logging.WARNING),
    ("Error", logging.ERROR), ("INFO", logging.INFO), ("", logging.INFO), (None, logging.INFO)])
def test_the_saved_level_is_applied(env, level_reset, text, expected):
    assert rc.apply_log_level(lambda: text) == logging.getLevelName(expected)
    assert rc.log.level == expected
    assert "level setting" not in log_text(env)


@pytest.mark.parametrize("failure", [ValueError("x"), OSError("net"), ss.CollectorStoreError(403),
                                     ss.CollectorStoreError(0)])
def test_an_unreadable_setting_means_info_and_one_warning(env, level_reset, failure):
    def read():
        raise failure
    assert rc.apply_log_level(read) == "INFO" and rc.log.level == logging.INFO
    lines = [l for l in log_text(env).splitlines() if "log level setting" in l]
    assert len(lines) == 1 and "WARNING" in lines[0] and "using Info" in lines[0]


@pytest.mark.parametrize("text", ["verbose", "10", "info;x", 5])
def test_an_invalid_value_means_info_and_one_warning_that_does_not_repeat_it(env, level_reset, text):
    assert rc.apply_log_level(lambda: text) == "INFO"
    lines = [l for l in log_text(env).splitlines() if "log level setting" in l]
    assert len(lines) == 1 and "verbose" not in lines[0]


def test_debug_adds_a_line_per_request_and_page_with_no_url_or_header_value(env, level_reset):
    rc.apply_log_level(lambda: "DEBUG")
    url = "https://%s/private/path-9f8e?token=abc123" % HOST
    transport = Transport(page_reply([1, 2], "/records?cursor=2&key=LEAK-1"), page_reply([3], None))
    ok, _ = paged(env, transport, {"collect_url": url,
                                   "collect_headers": json.dumps([{"name": "X-Api-Key", "value": "hdr-LEAK-2"}])})
    assert ok
    text = log_text(env)
    debug = [l for l in text.splitlines() if " DEBUG " in l]
    assert len(debug) == 4  # a request line and a page line, twice
    assert "collector my_collector: the collect_url request answered HTTP 200," in debug[0]
    assert "collector my_collector: page 1: 2 records" in debug[1]
    assert debug[3].endswith("page 2: 1 record")
    for leaked in (HOST, "private", "abc123", "LEAK-1", "LEAK-2", "cursor"):
        assert leaked not in "\n".join(debug)


def test_at_info_and_above_there_are_no_debug_lines_and_the_summary_stays_at_info(env, level_reset):
    run(env, Transport(Reply(b"[1]")))
    assert " DEBUG " not in log_text(env) and "1 record in" in log_text(env)
    rc.apply_log_level(lambda: "WARNING")
    run(env, Transport(Reply(b"[1]")), now=NOW + 60)
    assert log_text(env).count("1 record in") == 1  # the second run's summary is left out


def test_stream_events_reads_the_level_with_the_inputs_own_session(env, level_reset, monkeypatch, tmp_path):
    seen = []

    def reader(uri, key):
        seen.append((uri, key))
        return lambda: "DEBUG"
    monkeypatch.setattr(rc.settings_store, "make_level_reader", reader)

    class Inputs:
        metadata = {"server_uri": "https://127.0.0.1:8089", "session_key": "input-key",
                    "checkpoint_dir": str(tmp_path)}
        inputs = {}
    rc.RestCollector().stream_events(Inputs, FakeWriter())
    assert seen == [("https://127.0.0.1:8089", "input-key")] and rc.log.level == logging.DEBUG


# ------------------------------------------- a successful run that left pages uncollected

def more_pages(number):
    return page_reply([number], "/records?c=%d" % number)


class Endless(Transport):
    """An API that always names another page."""

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        return more_pages(len(self.requests))


def test_a_run_stopped_at_page_limit_says_so_in_the_record(env):
    ok, _ = paged(env, Endless(), {"page_limit": "2"})
    assert ok
    assert last_run(env) == {"finished": NOW, "ok": True, "records": 2, "pages": 2,
                             "message": "Incomplete: stopped at page_limit"}


def test_a_run_stopped_at_the_ceiling_says_so_in_the_record(env):
    ok, _ = paged(env, Endless(), {"page_limit": "0"})
    assert ok and last_run(env)["message"] == "Incomplete: stopped at the 1000-page ceiling per run"


@pytest.mark.parametrize("interval,seconds", [("60", 600), ("300", 900)])
def test_a_run_stopped_at_the_paging_time_limit_names_the_seconds(env, interval, seconds):
    fake = FakeTime()
    ok, _ = paged(env, Slow(fake, 100), {"page_limit": "0", "interval": interval}, fake=fake)
    assert ok and last_run(env)["message"] == (
        "Incomplete: stopped at the %d-second paging limit per run" % seconds)


def test_a_run_stopped_by_a_repeated_next_value_says_possibly_incomplete(env):
    ok, _ = paged(env, Transport(page_reply([1], "/records?c=1"), page_reply([2], "/records?c=1")))
    assert ok and last_run(env)["message"] == (
        "Possibly incomplete: stopped at a repeated next-page value")


@pytest.mark.parametrize("total,word", [(None, "Possibly incomplete"), (9, "Incomplete")])
def test_an_offset_run_at_page_limit_claims_missing_data_only_with_a_total(env, total, word):
    body = {"items": [1, 2]}
    if total is not None:
        body["total"] = total
    ok, _ = paged(env, Transport(reply_json(body)), {
        "pagination_type": "offset_limit", "record_limit": "2", "page_limit": "1",
        "total_record_field": "total"})
    assert ok and last_run(env)["message"] == word + ": stopped at page_limit"


@pytest.mark.parametrize("next_url", ["/records?c=1", "c-one"])
def test_a_value_repeated_on_the_page_that_reaches_the_limit_claims_no_missing_data(env, next_url):
    ok, _ = paged(env, Transport(page_reply([1], next_url), page_reply([2], next_url)),
                  {"page_limit": "2"})
    assert ok and last_run(env)["message"] == "Possibly incomplete: stopped at page_limit"
    assert "stopped after 2 pages (page_limit)" in log_text(env)


@pytest.mark.parametrize("limit,pages", [("1", 1), ("3", 3)])
def test_a_run_that_reached_the_last_page_records_no_message(env, limit, pages):
    # Also when that page is exactly the page_limit-th.
    replies = [more_pages(n) for n in range(1, pages)] + [page_reply([pages], None)]
    ok, _ = paged(env, Transport(*replies), {"page_limit": limit})
    assert ok and last_run(env)["pages"] == pages and last_run(env)["message"] == ""


def items_params(**extra):
    params = {"data_field": "items", "pagination_type": "response_body",
              "response_attribute": "next_url", "page_limit": "1"}
    params.update(extra)
    return params


def test_a_discover_run_records_one_message_with_the_number_of_items_that_stopped(env):
    transport = Transport(reply_json(["a", "b", "c"]), more_pages(1), page_reply([2], None),
                          more_pages(3))
    ok, _ = discovered(env, transport, items_params())
    assert ok and last_run(env)["message"] == (
        "Incomplete: 2 of 3 discovered items stopped at page_limit")


def test_items_that_stopped_for_different_reasons_name_each_cause_once(env):
    transport = Transport(reply_json(["a", "b", "c"]), more_pages(1), more_pages(2), more_pages(3),
                          page_reply([4], "/records/b?c=1"), page_reply([5], "/records/b?c=1"),
                          more_pages(6), more_pages(7), more_pages(8))
    ok, _ = discovered(env, transport, items_params(page_limit="3"))
    assert ok and last_run(env)["message"] == (
        "Incomplete: 3 of 3 discovered items stopped at page_limit or a repeated next-page value")


def test_a_discover_run_where_every_item_reached_its_last_page_records_no_message(env):
    transport = Transport(reply_json(["a", "b"]), page_reply([1], None), page_reply([2], None))
    ok, _ = discovered(env, transport, items_params())
    assert ok and last_run(env)["message"] == ""


def discover_params(**extra):
    params = {"discover_data_field": "items", "discover_pagination_type": "response_body",
              "discover_response_attribute": "next_url", "discover_page_limit": "1"}
    params.update(extra)
    return params


def test_a_discover_request_that_stopped_at_its_page_limit_is_named(env):
    transport = Transport(reply_json({"items": ["a"], "next_url": "/items?c=1"}),
                          reply_json([{"n": 1}]))
    ok, _ = discovered(env, transport, discover_params())
    assert ok and last_run(env)["message"] == (
        "Incomplete: discover stopped at discover_page_limit")


def test_discover_and_an_item_that_both_stopped_share_one_message(env):
    transport = Transport(reply_json({"items": ["a"], "next_url": "/items?c=1"}), more_pages(1))
    ok, _ = discovered(env, transport, items_params(**discover_params()) | {"data_field": "items"})
    assert ok and last_run(env)["message"] == (
        "Incomplete: discover stopped at discover_page_limit; 1 of 1 discovered item stopped at "
        "page_limit")


def test_a_discover_stop_is_recorded_when_no_item_was_usable(env):
    transport = Transport(reply_json({"items": [{"other": 1}], "next_url": "/items?c=1"}))
    ok, _ = discovered(env, transport, discover_params(discover_item_field="id"))
    assert ok and len(transport.requests) == 1
    assert last_run(env) == {"finished": NOW, "ok": True, "records": 0, "pages": None,
                             "message": "Incomplete: discover stopped at discover_page_limit"}


def test_a_failed_run_says_only_why_it_failed_also_when_an_item_stopped_early(env):
    transport = Transport(reply_json(["a", "b"]), more_pages(1), Reply(b"x", status=500))
    ok, _ = discovered(env, transport, items_params())
    assert not ok and last_run(env)["message"] == (
        "1 of 2 discovered items failed; the first failures are in restcollector.log")


def test_no_message_of_a_stopped_run_holds_a_url_a_cursor_or_an_item(env):
    transport = Transport(
        reply_json({"items": ["item-s3cr3t"], "next_url": "/items?token=disc-cursor"}),
        page_reply([1], "/records?token=col-cursor"))
    ok, _ = discovered(env, transport, items_params(**discover_params()) | {"data_field": "items"})
    assert ok
    message = last_run(env)["message"]
    assert message.startswith("Incomplete: ")
    for value in (HOST, "item-s3cr3t", "disc-cursor", "col-cursor", "token", "https", "/"):
        assert value not in message


def test_a_scheduled_run_says_nothing_of_a_next_page_value_that_was_not_there(env, level_reset):
    # Every response lacks the configured value: a test run notes it (#521), a scheduled run writes what
    # it wrote before, not one line more even at Debug.
    rc.apply_log_level(lambda: "DEBUG")
    transport = Transport(reply_json({"items": ["a", "b"]}), reply_json({"items": [{"n": 1}]}),
                          reply_json({"items": [{"n": 2}]}))
    ok, _ = discovered(env, transport, {
        "data_field": "items", "pagination_type": "response_body", "response_attribute": "meta.paging.nxt",
        "discover_data_field": "items", "discover_pagination_type": "response_header",
        "discover_response_attribute": "X-Nxt"})
    assert ok
    # Without the date and time at the start of each line.
    assert [line.split(" ", 2)[2] for line in log_text(env).splitlines()] == [
        "DEBUG collector my_collector: the discover_url request answered HTTP 200, 21 bytes in 0.0 s",
        "DEBUG collector my_collector: the collect_url request answered HTTP 200, 21 bytes in 0.0 s",
        "DEBUG collector my_collector: page 1: 1 record",
        "DEBUG collector my_collector: the collect_url request answered HTTP 200, 21 bytes in 0.0 s",
        "DEBUG collector my_collector: page 1: 1 record",
        "INFO collector my_collector: GET 2 records from 2 discovered items, 2 pages in 0.0 s",
    ]
    assert last_run(env) == {"finished": NOW, "ok": True, "records": 2, "pages": 2, "message": ""}
