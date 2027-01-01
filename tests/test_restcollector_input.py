"""Unit tests of the restcollector input script with a fake event writer and transport."""
import io
import json
import logging
import os
import signal
import threading
import time
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET

import pytest

import restcollector as rc
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_paginationcore as pagination
import restcollector_retrycore as retry
from test_restcollector_http import wire_reply

STANZA = "restcollector://my_collector"
HOST = "secret-host.example.test"
URL = "https://%s/private/path-9f8e?token=abc123" % HOST
NOW = 1_700_000_000


class FakeWriter:
    def __init__(self):
        self.events = []

    def write_event(self, event):
        self.events.append(event)


class Reply:
    def __init__(self, body=b"[]", status=200, content_type="application/json", headers=None):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = dict({"Content-Type": content_type}, **(headers or {}))

    def read(self, n=-1):
        return self.body.read(n)

    def close(self):
        pass


class Transport:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if answer.status >= 300:  # what the real opener's HTTPErrorProcessor does
            # A body stream, as the real opener always supplies: on Python 3.9 an
            # HTTPError built with fp=None raises KeyError from close().
            raise urllib.error.HTTPError(
                request.full_url, answer.status, "scripted", answer.headers, io.BytesIO(answer.body.getvalue()))
        return answer


@pytest.fixture
def env(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    rc.setup_logging(str(log_dir))
    yield {"checkpoints": str(tmp_path / "ckpt"), "log": log_dir / "restcollector.log"}
    rc.setup_logging(str(log_dir))  # closes the file handler before tmp_path goes
    for handler in list(rc.log.handlers):
        rc.log.removeHandler(handler)
        handler.close()


class FakeTime:
    """A clock that only moves when something waits, so a retry never sleeps for real.

    It stands in for the monotonic clock, the wall clock and the stop signal
    (whose ``wait`` is the one place a run sleeps)."""

    def __init__(self, wall=NOW):
        self.now = 1000.0
        self.wall_start = wall
        self.waits = []
        self.requested = False
        self.in_flight = False
        self.on_wait = None

    def clock(self):
        return self.now

    def wall(self):
        return self.wall_start + (self.now - 1000.0)

    def wait(self, seconds):
        self.waits.append(seconds)
        if self.on_wait:
            self.on_wait(len(self.waits))
        if self.requested:
            return True
        self.now += seconds
        return False


ACCOUNT = "orders"
ACCOUNT_KEYS = {"authentication"} | set(rc.auth_core.ACCOUNT_SETTING_NAMES)


def with_account(params, secrets=None):
    """``(collector params, read_account)``. A test describes a collector by the
    authentication settings it needs; they are split off and held by the account
    ``orders`` (as the accounts conf would), and the collector names it. A test
    that gives secrets has an account too, even one of type none."""
    params = dict(params)
    account = {k: params.pop(k) for k in list(params) if k in ACCOUNT_KEYS}
    if "account" in params:
        return params, lambda name: None
    if account or secrets is not None:
        params["account"] = ACCOUNT
        return params, lambda name: dict(account) if name == ACCOUNT else None
    return params, None


def run(env, transport, params=None, now=NOW, writer=None, secrets=None, fake=None,
        write_secret=None):
    params, read_account = with_account(dict({"collect_url": URL, "interval": "60"}, **(params or {})),
                                        secrets)
    writer = writer or FakeWriter()
    fake = fake or FakeTime()
    ok = rc.collect(STANZA, params, env["checkpoints"], writer, opener=transport, now=now,
                    flush=lambda: None, read_secret=secrets.get if secrets is not None else None,
                    read_account=read_account, clock=fake.clock, wall=fake.wall, stop=fake,
                    write_secret=write_secret)
    run.fake = fake
    return ok, writer


def log_text(env):
    for handler in rc.log.handlers:
        handler.flush()
    return env["log"].read_text(encoding="utf-8")


def state_file(env):
    return os.path.join(env["checkpoints"], core.checkpoint_name(STANZA))


def test_one_event_per_record_with_the_run_time(env):
    transport = Transport(Reply(b'[{"id":1},{"id":2},{"id":3}]'))
    ok, writer = run(env, transport)
    assert ok
    assert [e.data for e in writer.events] == ['{"id":1}', '{"id":2}', '{"id":3}']
    assert {e.stanza for e in writer.events} == {STANZA}
    assert {e.time for e in writer.events} == {str(NOW)}
    assert "3 records" in log_text(env)


def test_an_event_is_written_as_a_complete_unbroken_event(env):
    _, writer = run(env, Transport(Reply(b'[{"id":1}]')))
    xml = io.StringIO()
    writer.events[0].write_to(xml)
    event = ET.fromstring(xml.getvalue())
    assert event.get("unbroken") == "1" and event.find("done") is not None
    assert event.find("time").text == str(NOW)
    assert event.find("data").text == '{"id":1}'
    assert event.get("stanza") == STANZA
    assert event.find("sourcetype") is None and event.find("index") is None


def test_the_first_run_covers_one_interval_and_the_range_is_saved(env):
    transport = Transport(Reply())
    run(env, transport, {"collect_params": json.dumps(
        [{"name": "since", "value": "${earliest}"}, {"name": "until", "value": "${latest}"}])})
    url = transport.requests[0][0].full_url
    assert url.endswith("&since=%d&until=%d" % (NOW - 60, NOW))
    assert core.decode_state(open(state_file(env)).read()) == NOW


def test_the_second_run_starts_where_the_first_ended(env):
    params = {"collect_params": json.dumps([{"name": "since", "value": "${earliest}"}])}
    run(env, Transport(Reply()), params, now=NOW)
    transport = Transport(Reply())
    run(env, transport, params, now=NOW + 75)
    assert transport.requests[0][0].full_url.endswith("since=%d" % NOW)
    assert core.decode_state(open(state_file(env)).read()) == NOW + 75


def test_a_record_holding_a_link_is_indexed_exactly_as_the_api_sent_it(env):
    record = {"next": "https://h.example/x?page=2&access_token=third-party-Q7", "/a?token=b": 1}
    ok, writer = run(env, Transport(Reply(json.dumps([record]).encode())))
    assert ok and [json.loads(e.data) for e in writer.events] == [record]


def test_a_failed_run_writes_nothing_and_does_not_move_the_range(env):
    run(env, Transport(Reply()), now=NOW)
    ok, writer = run(env, Transport(Reply(b"nope", status=500)), now=NOW + 60)
    assert not ok and writer.events == []
    assert core.decode_state(open(state_file(env)).read()) == NOW
    assert "HTTP 500" in log_text(env)


def test_a_first_failed_run_leaves_no_state(env):
    ok, _ = run(env, Transport(TimeoutError("slow")), {"retry_type": "disabled"})
    assert not ok
    assert not os.path.exists(state_file(env))
    assert "request_timeout" in log_text(env)


def test_the_range_is_saved_only_after_the_events_are_written(env):
    order = []

    class Writer(FakeWriter):
        def write_event(self, event):
            order.append("event")

    def flush():
        order.append("flush")

    original = rc.save_state
    rc.save_state = lambda path, latest: (order.append("save"), original(path, latest))
    try:
        rc.collect(STANZA, {"collect_url": URL}, env["checkpoints"], Writer(),
                   opener=Transport(Reply(b"[1,2]")), now=NOW, flush=flush)
    finally:
        rc.save_state = original
    assert order == ["event", "event", "flush", "save"]


def test_each_record_is_written_before_the_next_is_serialised(env, monkeypatch):
    order = []
    real = core.json.dumps
    monkeypatch.setattr(core.json, "dumps", lambda *a, **k: (order.append("dump"), real(*a, **k))[1])

    class Writer(FakeWriter):
        def write_event(self, event):
            order.append("write")
            FakeWriter.write_event(self, event)

    ok, writer = run(env, Transport(Reply(b"[1,2,3]")), writer=Writer())
    assert ok and [e.data for e in writer.events] == ["1", "2", "3"]
    # (The saved range, written last, is one more json.dumps.)
    assert order[:6] == ["dump", "write"] * 3
    assert "3 records" in log_text(env)


def test_a_write_failure_does_not_move_the_range(env):
    class Broken(FakeWriter):
        def write_event(self, event):
            raise BrokenPipeError("gone")

    ok, _ = run(env, Transport(Reply(b"[1]")), writer=Broken())
    assert not ok and not os.path.exists(state_file(env))


def test_an_empty_answer_succeeds_with_zero_records(env):
    ok, writer = run(env, Transport(Reply(b"[]")))
    assert ok and writer.events == []
    assert "0 records" in log_text(env)
    assert os.path.exists(state_file(env))


def test_a_garbage_state_file_is_a_first_run(env):
    os.makedirs(env["checkpoints"])
    open(state_file(env), "w").write("not json")
    transport = Transport(Reply())
    run(env, transport, {"collect_params": json.dumps([{"name": "s", "value": "${earliest}"}])})
    assert transport.requests[0][0].full_url.endswith("s=%d" % (NOW - 60))


def test_a_state_in_the_future_is_ignored_with_a_warning(env):
    os.makedirs(env["checkpoints"])
    open(state_file(env), "w").write(core.encode_state(NOW + 5000))
    transport = Transport(Reply())
    run(env, transport, {"collect_params": json.dumps([{"name": "s", "value": "${earliest}"}])})
    assert transport.requests[0][0].full_url.endswith("s=%d" % (NOW - 60))
    assert "not usable" in log_text(env)


def test_bad_settings_make_no_request_and_name_the_setting(env):
    transport = Transport()
    ok, writer = run(env, transport, {"request_timeout": "0"})
    assert not ok and transport.requests == []
    assert "request_timeout" in log_text(env)


def test_plain_http_is_refused_at_run_time_too(env):
    transport = Transport()
    ok, _ = run(env, transport, {"collect_url": "http://%s/x" % HOST})
    assert not ok and transport.requests == []
    assert "https://" in log_text(env)


def test_a_response_over_the_cap_indexes_nothing(env, monkeypatch):
    import restcollector_http as http
    original = http.fetch  # its default cap was bound at import, so pass a small one
    monkeypatch.setattr(http, "fetch", lambda p, t, o=None, **kw: original(p, t, o, cap=10))
    ok, writer = run(env, Transport(Reply(b'[{"a": 1}, {"a": 2}]')))
    assert not ok and writer.events == []
    assert "16 MiB" in log_text(env)


def test_one_failing_stanza_does_not_stop_the_next(env):
    class Inputs:
        metadata = {"checkpoint_dir": env["checkpoints"]}
        inputs = {
            "restcollector://bad": {"collect_url": "http://nope.example.test/"},
            "restcollector://good": {"collect_url": URL, "interval": "60"},
        }

    transport = Transport(Reply(b"[1]"))
    writer = FakeWriter()
    # stream_events uses the real transport; point it at the scripted one.
    import restcollector_http as http
    original = http.fetch
    http.fetch = lambda p, t, o=None, **kw: original(p, t, transport, **kw)
    try:
        os.environ.setdefault("SPLUNK_HOME", os.path.dirname(env["checkpoints"]))
        rc.RestCollector().stream_events(Inputs, writer)
    finally:
        http.fetch = original
    assert [e.stanza for e in writer.events] == ["restcollector://good"]


def test_nothing_in_the_log_holds_the_url_headers_params_or_body(env):
    secrets = ["sk-live-777", "param-secret-555", "body-secret-444"]
    params = {
        "collect_headers": json.dumps([{"name": "X-Api-Key", "value": secrets[0]}]),
        "collect_params": json.dumps([{"name": "key", "value": secrets[1]}]),
        "collect_method": "post_with_body",
        "collect_body": secrets[2],
        # What each failure logs, one request each; retries have their own test.
        "retry_type": "disabled",
    }
    failures = [Reply(b"x", status=500), TimeoutError(HOST), ConnectionResetError(HOST),
                core.ResponseError("data_field was not found"), RuntimeError(URL),
                Reply(b'{"a": "' + secrets[0].encode() + b'"}'),
                OSError(URL)]
    for failure in failures:
        run(env, Transport(failure), params)
    run(env, Transport(Reply(b"[]")), params)
    text = log_text(env)
    for forbidden in [HOST, "private", "path-9f8e", "abc123", "token"] + secrets:
        assert forbidden not in text
    assert text.count("ERROR") >= 5


def test_every_log_line_names_the_collector(env):
    run(env, Transport(Reply(b"[1]")))
    run(env, Transport(Reply(b"x", status=404)))
    for line in log_text(env).splitlines():
        assert "collector my_collector:" in line


# ----------------------------------------------------- validation and scheme

class Definition:
    def __init__(self, **parameters):
        self.parameters = parameters
        self.metadata = {"name": "my_collector"}


def test_validate_input_passes_good_settings(env, monkeypatch):
    monkeypatch.setenv("SPLUNK_HOME", str(env["log"].parent.parent))
    rc.RestCollector().validate_input(Definition(collect_url=URL, request_timeout="30"))


@pytest.mark.parametrize("parameters,setting", [
    ({"collect_url": "http://x.example.test/"}, "collect_url"),
    ({"collect_url": URL, "request_timeout": "301"}, "request_timeout"),
    ({"collect_url": URL, "collect_method": "put"}, "collect_method"),
    ({"collect_url": URL, "collect_params": "[oops"}, "collect_params"),
    ({"collect_url": URL, "collect_headers": '[{"name":"Authorization","value":"x"}]'}, "collect_headers"),
    ({"collect_url": URL, "interval": "*/5 * * * *"}, "interval"),
    ({"collect_url": URL, "collect_params": '[{"name": "a", "value": "${earliest|nope}"}]'}, "collect_params"),
    ({}, "collect_url"),
])
def test_validate_input_refuses_with_the_setting_named(env, monkeypatch, tmp_path, parameters, setting):
    home = tmp_path / "home"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(Definition(**parameters))
    assert str(info.value).startswith(setting + ":")
    assert "abc123" not in str(info.value)
    # The log line says which collector was refused, like every other line.
    for handler in rc.log.handlers:
        handler.flush()
    logged = (home / "var" / "log" / "splunk" / "restcollector.log").read_text(encoding="utf-8")
    assert "collector my_collector: validation refused it: %s:" % setting in logged
    assert "abc123" not in logged


def test_validate_input_gives_the_position_of_a_bad_template(env, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(Definition(collect_url=URL + "&a=${earliest|nope}"))
    assert str(info.value).startswith("collect_url: position ")
    assert "unknown filter" in str(info.value)
    assert "nope" not in str(info.value)


def test_a_run_with_a_bad_template_is_one_error_line_and_sends_nothing(env):
    transport = Transport()
    ok, writer = run(env, transport, {
        "collect_params": '[{"name": "a", "value": "${\'abc\'|epoch}"}]'})
    assert ok is False and transport.requests == [] and writer.events == []
    lines = [line for line in log_text(env).splitlines() if "failed" in line]
    assert len(lines) == 1
    assert "collector my_collector: failed: collect_params: entry 1: the value: position" in lines[0]
    assert "epoch needs a time in epoch seconds" in lines[0] and "abc" not in lines[0]


def test_the_scheme_lists_every_setting_with_a_description():
    xml = ET.fromstring(ET.tostring(rc.RestCollector().get_scheme().to_xml()))
    args = {a.find("name").text if a.find("name") is not None else a.get("name"): a
            for a in xml.iter("arg")}
    expected = {"collect_url", "collect_method", "collect_verb", "collect_body",
                "collect_params", "collect_headers", "request_timeout", "data_field",
                "account", "safe_headers", "capture_response_headers", "event_fields"}
    expected |= set(pagination.SETTING_NAMES)
    expected |= set(discovercore.SETTING_NAMES)
    expected |= set(retry.SETTING_NAMES)
    expected |= {"state_tracking", "state_update_expression", "state_merge_expression"}
    assert set(args) == expected
    for name, node in args.items():
        assert node.find("description").text
        # Splunk's form shows the title; errors name the setting, so the title
        # carries the setting's name too (UX W2).
        assert node.find("title").text.endswith("(%s)" % name)
    assert args["collect_url"].find("required_on_create").text.lower() in ("1", "true")
    assert xml.find("use_external_validation").text.lower() in ("1", "true")
    assert xml.find("use_single_instance").text.lower() in ("0", "false")


def test_the_spec_and_the_scheme_agree():
    spec = open(os.path.join(os.path.dirname(rc.__file__), "..", "README", "inputs.conf.spec"),
                encoding="utf-8").read()
    declared = {line.split("=")[0].strip() for line in spec.splitlines()
                if "=" in line and not line.startswith(("*", "#", " "))}
    scheme = {a.get("name") for a in ET.fromstring(
        ET.tostring(rc.RestCollector().get_scheme().to_xml())).iter("arg")}
    assert declared == scheme


def test_logging_setup_does_not_stack_handlers(tmp_path):
    for _ in range(3):
        rc.setup_logging(str(tmp_path))
    assert len(rc.log.handlers) == 1
    for handler in list(rc.log.handlers):
        rc.log.removeHandler(handler)
        handler.close()


def test_logging_falls_back_to_stderr_when_the_directory_is_missing(tmp_path):
    rc.setup_logging(str(tmp_path / "missing"))
    assert isinstance(rc.log.handlers[0], logging.StreamHandler)
    for handler in list(rc.log.handlers):
        rc.log.removeHandler(handler)
        handler.close()


# ------------------------------------------------------------ pagination

API = "https://%s/records" % HOST


def page_reply(records, next_url=None, headers=None):
    reply = Reply(json.dumps({"items": records, "next_url": next_url}).encode())
    reply.headers.update(headers or {})
    return reply


def paged(env, transport, params=None, writer=None, **kwargs):
    base = {"collect_url": API, "data_field": "items", "pagination_type": "response_body",
            "response_attribute": "next_url"}
    base.update(params or {})
    writer = writer or FakeWriter()
    fake = kwargs.get("fake") or FakeTime()
    ok = rc.collect(STANZA, base, env["checkpoints"], writer, opener=transport, now=NOW,
                    flush=kwargs.get("flush", lambda: None), clock=fake.clock, wall=fake.wall,
                    stop=fake)
    paged.fake = fake
    return ok, writer


def three_pages():
    return Transport(
        page_reply([1, 2], "https://%s/records?cursor=2" % HOST),
        page_reply([3, 4], "/records?cursor=4"),
        page_reply([5], None))


def test_every_page_is_collected_once_and_the_range_is_saved_once(env):
    transport = three_pages()
    ok, writer = paged(env, transport)
    assert ok
    assert [e.data for e in writer.events] == ["1", "2", "3", "4", "5"]
    assert [r[0].full_url for r in transport.requests] == [
        API, "https://%s/records?cursor=2" % HOST, "https://%s/records?cursor=4" % HOST]
    assert core.decode_state(open(state_file(env)).read()) == NOW
    assert "5 records, 3 pages in" in log_text(env)


def test_without_a_pagination_type_there_is_one_request_and_the_log_is_unchanged(env):
    transport = Transport(page_reply([1], "https://%s/records?cursor=1" % HOST))
    ok, writer = run(env, transport, {"data_field": "items"})
    assert ok and len(transport.requests) == 1 and len(writer.events) == 1
    assert "1 record in" in log_text(env) and "pages" not in log_text(env)


def test_page_one_is_written_and_flushed_before_page_two_is_requested(env):
    order = []

    class Ordered(Transport):
        def open(self, request, timeout=None):
            order.append("request")
            return Transport.open(self, request, timeout)

    class Writer(FakeWriter):
        def write_event(self, event):
            order.append("event")

    transport = Ordered(page_reply([1, 2], "/records?cursor=2"), page_reply([3], None))
    ok, _ = paged(env, transport, writer=Writer(), flush=lambda: order.append("flush"))
    assert ok
    assert order == ["request", "event", "event", "flush", "request", "event", "flush"]


def test_a_failure_on_page_two_keeps_page_one_and_does_not_move_the_range(env):
    transport = Transport(page_reply([1, 2], "/records?cursor=2"), Reply(b"no", status=500))
    ok, writer = paged(env, transport)
    assert not ok
    assert [e.data for e in writer.events] == ["1", "2"]
    assert not os.path.exists(state_file(env))
    lines = [l for l in log_text(env).splitlines() if "ERROR" in l]
    assert len(lines) == 1 and "failed on page 2: the server answered HTTP 500" in lines[0]


def test_a_failure_on_page_one_of_a_paged_run_names_the_page(env):
    ok, _ = paged(env, Transport(Reply(b"no", status=500)))
    assert not ok and "failed on page 1: the server answered HTTP 500" in log_text(env)


def test_a_next_url_on_another_host_stops_the_run_and_nothing_more_is_requested(env):
    transport = Transport(page_reply([1], "https://evil.example.test/x?token=s3cr3t"),
                          page_reply([2], None))
    ok, writer = paged(env, transport)
    assert not ok and len(transport.requests) == 1 and len(writer.events) == 1
    assert not os.path.exists(state_file(env))
    text = log_text(env)
    assert "failed on page 1: the next-page URL was refused" in text
    assert "evil" not in text and "s3cr3t" not in text


def test_a_plain_http_next_url_is_refused(env):
    transport = Transport(page_reply([1], "http://%s/records?c=1" % HOST), page_reply([2], None))
    ok, _ = paged(env, transport)
    assert not ok and len(transport.requests) == 1
    assert "not an https:// URL" in log_text(env)


def test_a_repeated_next_value_stops_with_a_warning_and_the_run_succeeds(env):
    transport = Transport(page_reply([1], "/records?c=1"), page_reply([2], "/records?c=1"),
                          page_reply([3], None))
    ok, writer = paged(env, transport)
    assert ok and len(transport.requests) == 2
    assert [e.data for e in writer.events] == ["1", "2"]
    assert os.path.exists(state_file(env))
    text = log_text(env)
    assert "WARNING collector my_collector: the next-page value repeated one already requested" in text


def test_the_page_limit_warns_that_pages_were_left_and_the_run_succeeds(env):
    transport = Transport(page_reply([1], "/records?c=1"), page_reply([2], "/records?c=2"),
                          page_reply([3], None))
    ok, writer = paged(env, transport, {"page_limit": "2"})
    assert ok and len(transport.requests) == 2 and len(writer.events) == 2
    assert os.path.exists(state_file(env))
    assert "WARNING collector my_collector: stopped after 2 pages (page_limit)" in log_text(env)


def test_an_empty_page_stops_the_run_without_a_warning(env):
    transport = Transport(page_reply([1], "/records?c=1"), page_reply([], "/records?c=2"),
                          page_reply([3], None))
    ok, writer = paged(env, transport)
    assert ok and len(transport.requests) == 2 and len(writer.events) == 1
    assert "WARNING" not in log_text(env)


def test_a_cursor_attribute_adds_a_parameter_to_the_first_request(env):
    def reply(records, cursor):
        return Reply(json.dumps({"items": records, "meta": {"paging": {"next": cursor}}}).encode())

    transport = Transport(reply([1], "abc"), reply([2], None))
    ok, _ = paged(env, transport, {"response_attribute": "meta.paging.next",
                                   "collect_url": API + "?next=old&keep=1"})
    assert ok
    first, second = (r[0].full_url for r in transport.requests)
    assert first == API + "?next=old&keep=1"
    assert second == API + "?keep=1&next=abc"


def next_reply(records, cursor):
    return Reply(json.dumps({"items": records, "next": cursor}).encode())


def test_next_parameter_replaces_the_cursor_in_the_url_and_the_params(env):
    transport = Transport(next_reply([1], "abc"), next_reply([2], None))
    ok, _ = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor",
                                   "collect_url": API + "?cursor=old&keep=1"})
    assert ok
    assert [r[0].full_url for r in transport.requests] == [
        API + "?cursor=old&keep=1", API + "?keep=1&cursor=abc"]
    transport = Transport(next_reply([1], "abc"), next_reply([2], None))
    ok, _ = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor",
                                   "collect_params": json.dumps([{"name": "cursor", "value": "0"}])})
    assert ok
    assert [r[0].full_url for r in transport.requests] == [
        API + "?cursor=0", API + "?cursor=abc"]


def test_next_parameter_goes_in_the_form_body_of_a_post(env):
    transport = Transport(next_reply([1], "abc"), next_reply([2], None))
    ok, _ = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor",
                                   "collect_method": "post",
                                   "collect_params": json.dumps([{"name": "q", "value": "x"}])})
    assert ok
    bodies = [urllib.parse.parse_qs(r[0].data.decode()) for r in transport.requests]
    assert bodies == [{"q": ["x"]}, {"q": ["x"], "cursor": ["abc"]}]


def test_next_parameter_for_a_header_cursor_and_a_followed_url(env):
    first = page_reply([1], None, {"X-Next-Cursor": "c1"})
    transport = Transport(first, page_reply([2], None))
    ok, _ = paged(env, transport, {"pagination_type": "response_header",
                                   "response_attribute": "X-Next-Cursor", "next_parameter": "cursor"})
    assert ok and transport.requests[1][0].full_url == API + "?cursor=c1"
    transport = Transport(next_reply([1], "/records?page=2"), next_reply([2], None))
    ok, _ = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor"})
    assert ok and transport.requests[1][0].full_url == API + "?page=2"


def test_a_repeat_of_the_first_requests_cursor_stops_the_run(env):
    transport = Transport(next_reply([1], "0"), next_reply([2], None))
    ok, writer = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor",
                                        "collect_url": API + "?cursor=0"})
    assert ok and len(transport.requests) == 1 and len(writer.events) == 1
    assert "repeated" in log_text(env)


def test_a_cursor_with_a_lone_surrogate_fails_the_run_with_a_clear_reason(env):
    transport = Transport(Reply(b'{"items": [1], "next": "\\ud800"}'), next_reply([2], None))
    ok, writer = paged(env, transport, {"response_attribute": "next", "next_parameter": "cursor"})
    assert not ok and len(transport.requests) == 1 and len(writer.events) == 1
    assert "unpaired surrogate" in log_text(env) and "UnicodeEncodeError" not in log_text(env)


def test_the_header_type_reads_the_response_headers(env):
    first = page_reply([1], None, {"X-Next-Url": "/records?c=1"})
    transport = Transport(first, page_reply([2], None))
    ok, writer = paged(env, transport, {"pagination_type": "response_header",
                                        "response_attribute": "x-next-url"})
    assert ok and [e.data for e in writer.events] == ["1", "2"]


def test_offset_and_page_parameters_are_sent_on_every_page_including_the_first(env):
    def records(*ids):
        return Reply(json.dumps({"items": list(ids)}).encode())

    transport = Transport(records(1, 2), records(3, 4), records(5))
    ok, writer = paged(env, transport, {"pagination_type": "offset_limit", "record_limit": "2",
                                        "collect_url": API + "?offset=99"})
    assert ok and len(writer.events) == 5
    queries = [urllib.parse.parse_qs(urllib.parse.urlsplit(r[0].full_url).query)
               for r in transport.requests]
    assert queries == [{"offset": ["1"], "limit": ["2"]}, {"offset": ["3"], "limit": ["2"]},
                       {"offset": ["5"], "limit": ["2"]}]


def test_a_post_collector_sends_the_paging_parameters_in_the_body(env):
    def records(*ids):
        return Reply(json.dumps({"items": list(ids)}).encode())

    transport = Transport(records(1, 2), records(3))
    ok, _ = paged(env, transport, {"pagination_type": "page_size", "record_limit": "2",
                                   "collect_method": "post",
                                   "collect_params": json.dumps([{"name": "page", "value": "9"},
                                                                 {"name": "q", "value": "x"}])})
    assert ok
    bodies = [urllib.parse.parse_qs(r[0].data.decode()) for r in transport.requests]
    assert bodies == [{"q": ["x"], "page": ["1"], "size": ["2"]},
                      {"q": ["x"], "page": ["2"], "size": ["2"]}]


def test_a_followed_url_keeps_the_method_headers_and_body(env):
    headers = json.dumps([{"name": "X-Api-Key", "value": "k1"}])
    transport = Transport(page_reply([1], "/records?c=1"), page_reply([2], None))
    ok, _ = paged(env, transport, {"collect_method": "post_with_body", "collect_body": '{"a":1}',
                                   "collect_headers": headers})
    assert ok
    for request, _ in transport.requests:
        assert request.get_method() == "POST" and request.data == b'{"a":1}'
        assert request.get_header("X-api-key") == "k1"


def test_no_log_line_holds_a_next_url_or_cursor(env):
    transport = Transport(page_reply([1], "/records?token=s3cr3t-cursor"), Reply(b"x", status=502))
    paged(env, transport)
    assert "s3cr3t" not in log_text(env) and "token" not in log_text(env)


def test_the_hard_ceiling_applies_with_page_limit_zero(env):
    class Endless(Transport):
        def open(self, request, timeout=None):
            self.requests.append((request, timeout))
            return page_reply([len(self.requests)], "/records?c=%d" % len(self.requests))

    transport = Endless()
    ok, writer = paged(env, transport, {"page_limit": "0"})
    assert ok and len(transport.requests) == 1000 and len(writer.events) == 1000
    assert "stopped after 1000 pages (the 1000-page ceiling per run)" in log_text(env)


class Slow(Transport):
    """An API with a next page on every page, each taking ``seconds`` of the run's clock."""

    def __init__(self, fake, seconds, first=None):
        Transport.__init__(self)
        self.fake = fake
        self.seconds = seconds
        self.first = first

    def open(self, request, timeout=None):
        self.requests.append((request, timeout))
        n = len(self.requests)
        self.fake.now += self.first if (n == 1 and self.first is not None) else self.seconds
        return page_reply([n], "/records?c=%d" % n)


def limit_line(pages, seconds, limit):
    return ("WARNING collector my_collector: stopped after %d pages, %d s into the run "
            "(the %d-second paging limit per run); the API had more pages, which this run did "
            "not collect" % (pages, seconds, limit))


def test_a_slow_api_ends_a_paged_run_at_the_paging_time_limit(env):
    fake = FakeTime()
    transport = Slow(fake, 100)
    ok, writer = paged(env, transport, {"page_limit": "0", "interval": "60"}, fake=fake)
    assert ok and len(transport.requests) == 6 and len(writer.events) == 6
    assert limit_line(6, 600, 600) in log_text(env)
    assert core.decode_state(open(state_file(env)).read()) == NOW
    assert "6 records, 6 pages in" in log_text(env)


def test_the_paging_time_limit_is_three_intervals_by_default(env):
    fake = FakeTime()
    transport = Slow(fake, 50)
    ok, _ = paged(env, transport, {"page_limit": "0", "interval": "300"}, fake=fake)
    assert ok and len(transport.requests) == 18
    assert limit_line(18, 900, 900) in log_text(env)


def test_the_paging_time_limit_is_never_over_an_hour(env):
    fake = FakeTime()
    transport = Slow(fake, 500)
    ok, _ = paged(env, transport, {"page_limit": "0", "interval": "7200"}, fake=fake)
    assert ok and len(transport.requests) == 8
    assert limit_line(8, 4000, 3600) in log_text(env)


def test_one_slow_page_within_the_response_limit_does_not_end_a_run(env):
    fake = FakeTime()
    transport = Slow(fake, 1, first=590)
    ok, writer = paged(env, transport, {"page_limit": "5", "interval": "60"}, fake=fake)
    assert ok and len(transport.requests) == 5 and "paging limit" not in log_text(env)
    assert "5 pages (page_limit)" in log_text(env)


def test_a_last_page_that_arrives_after_the_limit_is_no_warning(env):
    fake = FakeTime()

    class Late(Transport):
        def open(self, request, timeout=None):
            self.requests.append((request, timeout))
            n = len(self.requests)
            fake.now += 700 if n == 2 else 1
            return page_reply([n], "/records?c=%d" % n if n < 2 else None)

    ok, writer = paged(env, Late(), {"page_limit": "0", "interval": "60"}, fake=fake)
    assert ok and len(writer.events) == 2 and "paging limit" not in log_text(env)


def test_discover_paging_stops_at_the_limit_and_the_items_found_are_still_collected(env):
    fake = FakeTime()

    class Pages(Transport):
        def open(self, request, timeout=None):
            self.requests.append((request, timeout))
            n = len(self.requests)
            if request.full_url.startswith(ITEMS_URL):
                fake.now += 400
                return page_reply(["i%d" % n], "/items?c=%d" % n)
            return Reply(b"[]")

    transport = Pages()
    ok, _ = discovered(env, transport, {
        "interval": "60", "discover_data_field": "items", "discover_pagination_type": "response_body",
        "discover_response_attribute": "next_url"}, fake=fake)
    assert ok and len(transport.requests) == 4   # 2 discover pages, then one request per item
    assert ("WARNING collector my_collector: discover: stopped after 2 pages, 800 s into the run "
            "(the 600-second paging limit per run);") in log_text(env)
    assert core.decode_state(open(state_file(env)).read()) == NOW


def test_the_limit_is_the_runs_and_every_later_item_collects_one_page(env):
    fake = FakeTime()

    class Items(Transport):
        def open(self, request, timeout=None):
            self.requests.append((request, timeout))
            n = len(self.requests)
            if request.full_url == ITEMS_URL:
                return reply_json(["a", "b", "c"])
            fake.now += 400
            return page_reply([n], "/more?c=%d" % n)

    transport = Items()
    ok, writer = discovered(env, transport, {
        "interval": "60", "data_field": "items", "pagination_type": "response_body",
        "response_attribute": "next_url", "page_limit": "0"}, fake=fake)
    assert ok and len(transport.requests) == 1 + 2 + 1 + 1   # a: 2 pages, b: 1, c: 1
    assert log_text(env).count("paging limit per run") == 3
    assert "collector my_collector: stopped after 2 pages, 800 s into the run" in log_text(env)
    assert core.decode_state(open(state_file(env)).read()) == NOW


def test_the_paging_limit_message_holds_no_url_or_cursor(env):
    fake = FakeTime()
    ok, _ = paged(env, Slow(fake, 400), {"page_limit": "0", "interval": "60"}, fake=fake)
    assert ok and "paging limit" in log_text(env)
    assert "records?c" not in log_text(env) and "cursor" not in log_text(env)


@pytest.mark.parametrize("parameters,setting", [
    ({"pagination_type": "sideways"}, "pagination_type"),
    ({"pagination_type": "response_body"}, "response_attribute"),
    ({"pagination_type": "rfc5988", "page_limit": "1001"}, "page_limit"),
    ({"pagination_type": "response_body", "response_attribute": "n", "next_parameter": "a=b"},
     "next_parameter"),
    ({"discover_type": "http_request", "discover_url": "https://example.test/i",
      "discover_pagination_type": "response_header",
      "discover_response_attribute": "X-N", "discover_next_parameter": "a b"},
     "discover_next_parameter"),
])
def test_validate_input_refuses_bad_pagination_naming_the_setting(env, monkeypatch, tmp_path,
                                                                  parameters, setting):
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    (tmp_path / "var" / "log" / "splunk").mkdir(parents=True)

    class Definition:
        metadata = {"name": "restcollector://x"}

    definition = Definition()
    definition.parameters = dict({"collect_url": URL}, **parameters)
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(definition)
    assert str(info.value).startswith(setting + ":")


# ---------------------------------------------------------------- authentication

import base64  # noqa: E402

PASSWORD = "p4ss-w0rd/9z"
OWN = "password"
LOGIN = "https://auth.example.test/login"
TOKEN = "tok-Zq81xYv"


def sent(transport, index):
    """(method, url, headers dict with lower-case names, body text) of one request."""
    request = transport.requests[index][0]
    headers = {k.lower(): v for k, v in request.header_items()}
    return (request.get_method(), request.full_url, headers,
            request.data.decode() if request.data else None)


def login_json(token=TOKEN):
    return Reply(json.dumps({"data": {"token": token}}).encode())


BASIC = {"authentication": "basic", "username": "alice"}
LOGGED = {"authentication": "login", "username": "alice", "login_url": LOGIN,
          "token_attribute": "data.token"}


def test_no_authentication_reads_no_secret_and_sends_no_credentials(env):
    reads = []
    transport = Transport(Reply())
    ok, _ = run(env, transport, secrets=type("S", (), {"get": staticmethod(
        lambda name: reads.append(name))})())
    assert ok and reads == []
    assert "authorization" not in sent(transport, 0)[2]


def test_basic_sends_the_credential_on_the_request(env):
    transport = Transport(Reply())
    ok, _ = run(env, transport, BASIC, secrets={OWN: PASSWORD})
    assert ok
    expected = "Basic " + base64.b64encode(("alice:" + PASSWORD).encode()).decode()
    assert sent(transport, 0)[2]["authorization"] == expected


def test_basic_encodes_a_non_ascii_password_as_utf8(env):
    transport = Transport(Reply())
    run(env, transport, BASIC, secrets={OWN: "pässwörd-€"})
    value = sent(transport, 0)[2]["authorization"]
    assert base64.b64decode(value.split()[1]).decode("utf-8") == "alice:pässwörd-€"


def test_login_signs_in_once_and_sends_the_token(env):
    transport = Transport(login_json(), Reply())
    ok, _ = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert ok
    method, url, headers, body = sent(transport, 0)
    assert (method, url) == ("POST", LOGIN)
    assert body == "username=alice&password=" + "p4ss-w0rd%2F9z"
    assert headers["content-type"] == "application/x-www-form-urlencoded"
    assert sent(transport, 1)[2]["authorization"] == "Bearer " + TOKEN
    assert "authorization" not in headers


def test_a_json_login_body_is_sent_as_json_with_the_sign_in_headers_only_there(env):
    transport = Transport(login_json(), Reply())
    params = dict(LOGGED, login_body='{"u":"${username}","p":"${password}"}',
                  auth_request_headers='[{"name":"X-Tenant","value":"acme"}]')
    ok, _ = run(env, transport, params, secrets={OWN: PASSWORD})
    assert ok
    _, _, headers, body = sent(transport, 0)
    assert headers["content-type"] == "application/json"
    assert json.loads(body) == {"u": "alice", "p": PASSWORD}
    assert headers["x-tenant"] == "acme"
    assert "x-tenant" not in sent(transport, 1)[2]


def test_the_token_can_come_from_a_header_or_the_plain_body(env):
    params = {k: v for k, v in LOGGED.items() if k != "token_attribute"}
    reply = Reply(b"ignored")
    reply.headers["X-Auth-Token"] = TOKEN
    transport = Transport(reply, Reply())
    run(env, transport, dict(params, token_from_header="x-auth-token"), secrets={OWN: PASSWORD})
    assert sent(transport, 1)[2]["authorization"] == "Bearer " + TOKEN
    transport = Transport(Reply(b"  " + TOKEN.encode() + b"\n", content_type="text/plain"), Reply())
    run(env, transport, params, secrets={OWN: PASSWORD})
    assert sent(transport, 1)[2]["authorization"] == "Bearer " + TOKEN


def test_the_token_is_available_in_the_url_params_headers_and_body(env):
    transport = Transport(login_json(), Reply())
    params = dict(LOGGED, collect_url="https://api.example.test/${token}/x",
                  collect_params='[{"name":"t","value":"${token}"}]',
                  collect_headers='[{"name":"X-Api-Token","value":"${token}"}]',
                  authorize_expression="Token ${token}")
    ok, _ = run(env, transport, params, secrets={OWN: PASSWORD})
    assert ok
    _, url, headers, _ = sent(transport, 1)
    assert url == "https://api.example.test/%s/x?t=%s" % (TOKEN, TOKEN)
    assert headers["x-api-token"] == TOKEN and headers["authorization"] == "Token " + TOKEN


def test_a_secret_in_an_authorization_header_is_read_from_storage(env):
    transport = Transport(Reply())
    reads = []

    def read(name):
        reads.append(name)
        return "key-77aa"
    # An account of type none holding a named secret: an API key.
    ok = rc.collect(STANZA, {"collect_url": URL, "interval": "60", "account": ACCOUNT, "collect_headers":
                             '[{"name":"Authorization","value":"ApiKey ${secret:svc.key}${secret:svc.key}"}]'},
                    env["checkpoints"], FakeWriter(), opener=transport, now=NOW,
                    flush=lambda: None, read_secret=read, read_account=lambda name: {})
    assert ok and reads == ["svc.key"]
    assert sent(transport, 0)[2]["authorization"] == "ApiKey key-77aakey-77aa"


def test_a_missing_secret_in_a_template_fails_the_run_naming_it_and_sends_nothing(env):
    transport = Transport(Reply())
    ok, _ = run(env, transport, {"collect_headers": '[{"name":"X-K","value":"${secret:svc.key}"}]'},
                secrets={})
    assert not ok and transport.requests == []
    assert ("the account orders has no secret svc.key; set it on the account (see the README's "
            "Accounts)") in log_text(env)


def test_several_requests_of_a_run_sign_in_once(env):
    transport = Transport(login_json(), Reply())
    session_log = []
    original = rc.auth_core.AuthSession.start
    rc.auth_core.AuthSession.start = lambda self: (session_log.append(1), original(self))[1]
    try:
        run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    finally:
        rc.auth_core.AuthSession.start = original
    assert len(session_log) == 1 and len(transport.requests) == 2


def test_a_401_signs_in_again_and_retries_with_the_new_token(env):
    transport = Transport(login_json("old-token-1"), Reply(status=401), login_json("new-token-2"),
                          Reply(b'[{"a":1}]'))
    params = dict(LOGGED, collect_params='[{"name":"t","value":"${token}"}]')
    ok, writer = run(env, transport, params, secrets={OWN: PASSWORD})
    assert ok and len(writer.events) == 1
    assert [r[0].get_method() for r in transport.requests] == ["POST", "GET", "POST", "GET"]
    assert sent(transport, 1)[2]["authorization"] == "Bearer old-token-1"
    assert sent(transport, 3)[2]["authorization"] == "Bearer new-token-2"
    assert sent(transport, 3)[1].endswith("t=new-token-2")


def test_a_second_401_fails_the_run_and_does_not_move_the_range(env):
    transport = Transport(login_json("old-token-1"), Reply(status=401), login_json("new-token-2"),
                          Reply(status=401))
    ok, writer = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok and writer.events == []
    assert "HTTP 401 again after signing in again" in log_text(env)
    assert not os.path.exists(state_file(env))
    assert len(transport.requests) == 4


def test_basic_reads_the_password_again_after_a_401(env):
    passwords = iter(["first-pass", "second-pass"])
    transport = Transport(Reply(status=401), Reply())
    ok = rc.collect(STANZA, {"collect_url": URL, "interval": "60", "account": ACCOUNT},
                    env["checkpoints"], FakeWriter(), opener=transport, now=NOW,
                    flush=lambda: None, read_secret=lambda name: next(passwords),
                    read_account=lambda name: dict(BASIC))
    assert ok
    first, second = (base64.b64decode(sent(transport, i)[2]["authorization"].split()[1]).decode()
                     for i in (0, 1))
    assert (first, second) == ("alice:first-pass", "alice:second-pass")


def test_without_authentication_a_401_is_an_ordinary_error_with_no_retry(env):
    transport = Transport(Reply(status=401))
    ok, _ = run(env, transport)
    assert not ok and len(transport.requests) == 1
    assert "the server answered HTTP 401" in log_text(env)


def test_a_refused_sign_in_is_not_retried_and_says_what_to_check(env):
    transport = Transport(Reply(status=401))
    ok, _ = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok and len(transport.requests) == 1
    text = log_text(env)
    assert ("the sign-in request was refused (HTTP 401); check the user name and the password of "
            "the account orders") in text


def test_a_missing_own_password_sends_no_request_and_says_where_to_store_it(env):
    for params in (BASIC, LOGGED):
        transport = Transport(Reply())
        ok, _ = run(env, transport, params, secrets={})
        assert not ok and transport.requests == []
    text = log_text(env)
    assert text.count("the account orders has no password stored; set it on the account "
                      "(see the README's Accounts)") == 2


def test_an_unreadable_secret_store_gives_fixed_text(env):
    def read(name):
        raise rc.auth_core.SecretStoreError(403)
    ok = rc.collect(STANZA, {"collect_url": URL, "account": ACCOUNT}, env["checkpoints"], FakeWriter(),
                    opener=Transport(), now=NOW, flush=lambda: None, read_secret=read,
                    read_account=lambda name: dict(BASIC))
    assert not ok
    assert ("the secrets of the account orders could not be read from storage/passwords (HTTP 403)"
            in log_text(env))


@pytest.mark.parametrize("reply,words", [
    (Reply(b"{}"), "token_attribute: not found"),
    (Reply(b"not json"), "token_attribute: the sign-in response is not JSON"),
    (Reply(b'{"data":{"token":""}}'), "empty token"),
    (Reply(b'{"data":{"token":"a\\r\\nX-Evil: 1"}}'), "a character a header cannot carry"),
    (Reply(json.dumps({"data": {"token": "x" * 9000}}).encode()), "longer than 8192"),
])
def test_a_sign_in_response_without_a_usable_token_fails_with_fixed_text(env, reply, words):
    transport = Transport(reply)
    ok, _ = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok and len(transport.requests) == 1
    text = log_text(env)
    assert words in text and "x" * 20 not in text and "X-Evil" not in text


def test_a_missing_token_header_is_named(env):
    params = {k: v for k, v in LOGGED.items() if k != "token_attribute"}
    ok, _ = run(env, Transport(Reply()), dict(params, token_from_header="X-Token"),
                secrets={OWN: PASSWORD})
    assert not ok and "token_from_header: the sign-in response has no such header" in log_text(env)


def test_a_sign_in_response_over_one_mebibyte_is_refused(env):
    ok, _ = run(env, Transport(Reply(b"x" * (1024 * 1024 + 1))), LOGGED, secrets={OWN: PASSWORD})
    assert not ok and "larger than 1 MiB" in log_text(env)


# ------------------------------------------------------------- redaction

class Capture(logging.Handler):
    def __init__(self):
        logging.Handler.__init__(self)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


SECRET_SCENARIOS = [
    ("basic ok", BASIC, [Reply()]),
    ("basic 401 twice", BASIC, [Reply(status=401), Reply(status=401)]),
    ("login ok", LOGGED, [login_json(), Reply()]),
    ("login 401 twice", LOGGED, [login_json(), Reply(status=401), login_json(), Reply(status=401)]),
    ("login refused", LOGGED, [Reply(status=403)]),
    ("login bad token", LOGGED, [Reply(b'{"data":{"token":"a b\\u00e9"}}')]),
    ("server error", dict(LOGGED, collect_params='[{"name":"t","value":"${token}"}]'),
     [login_json(), Reply(status=500)]),
]


@pytest.mark.parametrize("name,params,answers", SECRET_SCENARIOS, ids=[s[0] for s in SECRET_SCENARIOS])
def test_no_log_record_holds_a_secret_token_or_credential(env, name, params, answers):
    """Run with a capturing handler and no filter: it fails if any code path
    formats a value into a log record (the filter is only the second layer)."""
    capture = Capture()
    rc.log.addHandler(capture)
    try:
        run(env, Transport(*answers), params, secrets={OWN: PASSWORD})
    finally:
        rc.log.removeHandler(capture)
    assert capture.messages, name
    credential = base64.b64encode(("alice:" + PASSWORD).encode()).decode()
    for message in capture.messages:
        for value in (PASSWORD, TOKEN, "old-token-1", credential, "p4ss-w0rd%2F9z"):
            assert value not in message, (name, message)


def test_the_log_file_masks_a_secret_that_is_logged_anyway(env):
    redactor = rc.redactor
    redactor.add("hunter2-secret")
    try:
        rc.log.info("note %s and %s", "hunter2-secret", "hunter2%2Dsecret")
        text = log_text(env)
    finally:
        redactor.clear()
    assert "hunter2-secret" not in text and "note ******** and" in text


def test_an_event_that_echoes_the_credentials_is_masked(env):
    credential = "Basic " + base64.b64encode(("alice:" + PASSWORD).encode()).decode()
    body = json.dumps({"headers": {"authorization": credential}, "note": PASSWORD})
    ok, writer = run(env, Transport(Reply(body.encode())), BASIC, secrets={OWN: PASSWORD})
    assert ok
    data = writer.events[0].data
    assert PASSWORD not in data and credential not in data
    assert json.loads(data) == {"headers": {"authorization": "********"}, "note": "********"}


def test_values_do_not_carry_over_to_the_next_run(env):
    run(env, Transport(Reply()), BASIC, secrets={OWN: PASSWORD})
    assert not rc.redactor.active


# --------------------------------------------------------------- discover

ITEMS_URL = "https://%s/items" % HOST
RECORDS = "https://%s/records/${id|urlencode}" % HOST


def discovered(env, transport, params=None, **kwargs):
    base = {"collect_url": RECORDS, "discover_type": "http_request", "discover_url": ITEMS_URL}
    base.update(params or {})
    writer = kwargs.pop("writer", None) or FakeWriter()
    secrets = kwargs.pop("secrets", None)
    fake = kwargs.pop("fake", None) or FakeTime()
    base, read_account = with_account(base, secrets)
    ok = rc.collect(STANZA, base, env["checkpoints"], writer, opener=transport, now=NOW,
                    flush=lambda: None, read_secret=secrets.get if secrets is not None else None,
                    read_account=read_account, clock=fake.clock, wall=fake.wall, stop=fake)
    discovered.fake = fake
    return ok, writer


def reply_json(value):
    return Reply(json.dumps(value).encode())


def urls(transport):
    return [r[0].full_url for r in transport.requests]


def error_lines(env):
    return [line for line in log_text(env).splitlines() if " ERROR " in line]


def test_discover_by_http_request_runs_one_collect_per_item_in_order(env):
    transport = Transport(reply_json(["a b", "c"]), reply_json([{"n": 1}, {"n": 2}]), reply_json([{"n": 3}]))
    ok, writer = discovered(env, transport)
    assert ok
    assert urls(transport) == [ITEMS_URL, "https://%s/records/a%%20b" % HOST, "https://%s/records/c" % HOST]
    assert [e.data for e in writer.events] == ['{"n":1}', '{"n":2}', '{"n":3}']
    assert {e.time for e in writer.events} == {str(NOW)}
    assert "GET 3 records from 2 discovered items in" in log_text(env)
    assert core.decode_state(open(state_file(env)).read()) == NOW


def test_the_item_fields_reach_the_url_parameters_headers_and_body(env):
    items = [{"id": "x", "region": "eu", "n": 5}]
    transport = Transport(reply_json({"data": items}), Reply(b"[]"))
    ok, _ = discovered(env, transport, {
        "discover_data_field": "data", "collect_method": "post_with_body",
        "collect_url": "https://%s/${region}/${id}" % HOST,
        "collect_params": '[{"name":"n","value":"${n}"}]',
        "collect_headers": '[{"name":"X-Region","value":"${region}"}]',
        "collect_body": '{"id":"${id}"}'})
    assert ok
    method, url, headers, body = sent(transport, 1)
    assert (method, url) == ("POST", "https://%s/eu/x?n=5" % HOST)
    assert headers["x-region"] == "eu" and body == '{"id":"x"}'


def test_scalar_items_are_the_id_and_an_item_field_picks_one_value(env):
    transport = Transport(reply_json([{"log": "/a.log"}, {"log": "/b.log"}]), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_item_field": "log",
                                        "collect_url": "https://%s/f?p=${id|urlencode}" % HOST})
    assert ok and urls(transport)[1:] == ["https://%s/f?p=%%2Fa.log" % HOST, "https://%s/f?p=%%2Fb.log" % HOST]


def test_item_list_and_json_response_need_no_discover_request(env):
    transport = Transport(Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_type": "item_list", "discover_items": '["a","b"]'})
    assert ok and urls(transport) == ["https://%s/records/a" % HOST, "https://%s/records/b" % HOST]
    transport = Transport(Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_type": "json_response",
                                        "discover_result": '{"r":[{"id":"z"}]}', "discover_data_field": "r"})
    assert ok and urls(transport) == ["https://%s/records/z" % HOST]


def test_the_discover_request_has_its_own_settings_and_the_collect_ones_do_not_leak(env):
    transport = Transport(reply_json(["a"]), Reply(b"[]"))
    ok, _ = discovered(env, transport, {
        "discover_method": "post_with_body", "discover_body": '{"since":${earliest}}',
        "discover_headers": '[{"name":"X-D","value":"d"}]',
        "collect_headers": '[{"name":"X-C","value":"c"}]'})
    assert ok
    method, url, headers, body = sent(transport, 0)
    assert method == "POST" and body == '{"since":%d}' % (NOW - 300)
    assert headers["x-d"] == "d" and "x-c" not in headers
    assert sent(transport, 1)[2]["x-c"] == "c" and "x-d" not in sent(transport, 1)[2]


def test_discover_pages_are_followed_and_collect_paginates_per_item(env):
    transport = Transport(
        page_reply(["a"], "https://%s/items?cursor=1" % HOST),
        page_reply(["b"], None),
        page_reply([{"n": 1}], "/records/a?cursor=1"), page_reply([{"n": 2}], None),
        page_reply([{"n": 3}], None))
    ok, writer = discovered(env, transport, {
        "discover_data_field": "items", "discover_pagination_type": "response_body",
        "discover_response_attribute": "next_url", "data_field": "items",
        "pagination_type": "response_body", "response_attribute": "next_url",
        "collect_url": "https://%s/records/${id}" % HOST})
    assert ok
    assert urls(transport) == [ITEMS_URL, "https://%s/items?cursor=1" % HOST, "https://%s/records/a" % HOST,
                               "https://%s/records/a?cursor=1" % HOST, "https://%s/records/b" % HOST]
    assert [e.data for e in writer.events] == ["{\"n\":1}", "{\"n\":2}", "{\"n\":3}"]
    assert "3 records from 2 discovered items, 3 pages in" in log_text(env)


def test_the_discover_summary_says_1_record_and_1_page(env):
    transport = Transport(reply_json(["a"]), page_reply([{"n": 1}], None))
    ok, _ = discovered(env, transport, {
        "data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url",
        "collect_url": "https://%s/records/${id}" % HOST})
    assert ok
    assert "GET 1 record from 1 discovered item, 1 page in" in log_text(env)


def test_discover_next_parameter_names_the_discover_cursor_parameter(env):
    transport = Transport(next_reply(["a"], "p2"), next_reply(["b"], None),
                          Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {
        "discover_data_field": "items", "discover_pagination_type": "response_body",
        "discover_response_attribute": "next", "discover_next_parameter": "after",
        # The collect setting is not the discover one's fallback.
        "next_parameter": "cursor"})
    assert ok and urls(transport)[:2] == [ITEMS_URL, ITEMS_URL + "?after=p2"]


def test_discover_paging_is_off_unless_its_own_type_is_set(env):
    transport = Transport(page_reply(["a"], "https://%s/items?cursor=1" % HOST), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_data_field": "items", "pagination_type": "response_body",
                                        "response_attribute": "next_url"})
    assert ok and len(transport.requests) == 2


def test_collect_pagination_applies_to_each_item_with_its_own_page_limit(env):
    transport = Transport(reply_json(["a", "b"]), page_reply([1], "/r?c=1"), page_reply([2], "/r?c=2"),
                          page_reply([3], "/r?c=3"), page_reply([4], "/r?c=4"))
    ok, writer = discovered(env, transport, {
        "data_field": "items", "pagination_type": "response_body", "response_attribute": "next_url",
        "page_limit": "2"})
    assert ok and [e.data for e in writer.events] == ["1", "2", "3", "4"]
    assert "page_limit" in log_text(env)


def test_one_failed_item_does_not_stop_the_others_and_the_range_does_not_move(env):
    transport = Transport(reply_json(["ok-1", "500", "ok-3"]), reply_json([{"n": 1}]),
                          Reply(b"x", status=500), reply_json([{"n": 3}]))
    ok, writer = discovered(env, transport)
    assert not ok
    assert [e.data for e in writer.events] == ['{"n":1}', '{"n":3}']
    assert len(transport.requests) == 4
    errors = error_lines(env)
    assert len(errors) == 2
    assert "collector my_collector: item 2 of 3 (id 500): failed: the server answered HTTP 500" in errors[0]
    assert ("collector my_collector: 2 of 3 discovered items collected, 1 failed; 2 records; the time "
            "range was not moved, so the next run covers it again for every item") in errors[1]
    assert not os.path.exists(state_file(env))


def test_a_failed_item_on_a_later_page_names_the_page(env):
    transport = Transport(reply_json(["a"]), page_reply([1], "/r?c=1"), Reply(b"x", status=500))
    ok, _ = discovered(env, transport, {"data_field": "items", "pagination_type": "response_body",
                                        "response_attribute": "next_url"})
    assert not ok and "item 1 of 1 (id a): failed on page 2: the server answered HTTP 500" in log_text(env)


def test_the_item_label_is_printable_and_short_and_a_token_in_it_is_masked(env):
    long_id = "line\nbreak-" + TOKEN + "-" + "x" * 100
    transport = Transport(login_json(), reply_json([long_id]), Reply(b"x", status=500))
    ok, _ = discovered(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok
    first = error_lines(env)[0]
    assert "line?break-" in first and TOKEN not in first and "********" in first
    assert len(first.split("(id ", 1)[1].split(")", 1)[0]) <= 64


def test_at_most_fifty_failed_items_are_listed(env):
    count = 60
    transport = Transport(reply_json(["i%d" % n for n in range(count)]),
                          *[Reply(b"x", status=500) for _ in range(count)])
    ok, _ = discovered(env, transport)
    errors = error_lines(env)
    assert not ok and len(errors) == 51
    assert "60 failed" in errors[-1] and "first 50" in errors[-1]


def test_a_discover_failure_fails_the_run_before_any_collect_request(env):
    for answer, words in [(Reply(b"x", status=500), "discover failed: the server answered HTTP 500"),
                          (Reply(b"<html>", content_type="application/json"), "discover failed: the response is not valid JSON"),
                          (reply_json({"other": []}), "discover failed: discover_data_field was not found")]:
        transport = Transport(answer)
        ok, writer = discovered(env, transport, {"discover_data_field": "items"})
        assert not ok and len(transport.requests) == 1 and writer.events == []
        assert words in log_text(env)
        assert not os.path.exists(state_file(env))


def test_a_discover_failure_on_a_later_page_names_the_page(env):
    transport = Transport(page_reply(["a"], "/items?cursor=1"), Reply(b"x", status=500))
    ok, _ = discovered(env, transport, {"discover_data_field": "items", "discover_pagination_type": "response_body",
                                        "discover_response_attribute": "next_url"})
    assert not ok and "discover failed on page 2: the server answered HTTP 500" in log_text(env)


def test_discover_next_page_off_host_is_refused_naming_discover_url(env):
    transport = Transport(page_reply(["a"], "https://other.example.test/items?c=1"))
    ok, _ = discovered(env, transport, {"discover_data_field": "items", "discover_pagination_type": "response_body",
                                        "discover_response_attribute": "next_url"})
    assert not ok and "discover_url" in log_text(env) and "other.example.test" not in log_text(env)


def test_discover_over_the_cap_fails_with_the_count_and_collects_nothing(env):
    transport = Transport(reply_json(["i%d" % n for n in range(1001)]))
    ok, writer = discovered(env, transport)
    assert not ok and len(transport.requests) == 1 and writer.events == []
    assert "discover failed: found 1001 items, more than the 1000 a run can collect" in log_text(env)


def test_discover_stops_asking_for_pages_once_the_cap_is_passed(env):
    transport = Transport(page_reply(["i%d" % n for n in range(1001)], "/items?cursor=1"))
    ok, _ = discovered(env, transport, {"discover_data_field": "items", "discover_pagination_type": "response_body",
                                        "discover_response_attribute": "next_url"})
    assert not ok and len(transport.requests) == 1 and "found at least 1001 items" in log_text(env)


def test_exactly_the_cap_is_collected(env):
    transport = Transport(reply_json(["i%d" % n for n in range(1000)]), *[Reply(b"[]")] * 1000)
    ok, _ = discovered(env, transport)
    assert ok and len(transport.requests) == 1001


def test_zero_items_is_a_success_that_moves_the_range(env):
    transport = Transport(reply_json([]))
    ok, writer = discovered(env, transport)
    assert ok and writer.events == [] and len(transport.requests) == 1
    assert "collector my_collector: discover found no items; nothing to collect" in log_text(env)
    assert core.decode_state(open(state_file(env)).read()) == NOW


def test_records_without_an_item_are_skipped_with_one_warning(env):
    transport = Transport(reply_json([{"f": "a"}, {"f": None}, {"g": 1}, {"f": ""}, {"f": "a"}, {"f": "b"}]),
                          Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_item_field": "f"})
    warnings = [line for line in log_text(env).splitlines() if " WARNING " in line]
    assert ok and len(transport.requests) == 3
    assert len(warnings) == 1 and "3 discovered records had no usable item and were skipped" in warnings[0]


def test_an_item_missing_a_field_the_template_uses_fails_only_that_item(env):
    transport = Transport(reply_json([{"id": "a", "region": "eu"}, {"id": "b"}, {"id": "c", "region": "us"}]),
                          Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"collect_url": "https://%s/${region}/${id}" % HOST})
    assert not ok and len(transport.requests) == 3
    assert "item 2 of 3 (id b): failed: collect_url: uses ${region}, which this discovered item does not have" \
        in log_text(env)


def test_an_item_that_cannot_be_sent_as_utf8_fails_only_that_item_by_position(env):
    # The API spells a lone surrogate ("\\ud800"): it was "an unexpected error occurred
    # (UnicodeEncodeError)", with no word of which setting.
    transport = Transport(reply_json([{"id": "a"}, {"id": "b" + chr(0xD800)}, {"id": "c"}]),
                          Reply(b"[]"), Reply(b"[]"))
    url = "https://%s/r/${id|urlencode}" % HOST
    ok, _ = discovered(env, transport, {"collect_url": url})
    assert not ok and urls(transport)[1:] == ["https://%s/r/a" % HOST, "https://%s/r/c" % HOST]
    assert ("item 2 of 3 (id b?): failed: collect_url: position %d: the value is not valid text "
            "(it holds an unpaired surrogate) and cannot be sent" % (url.index("urlencode") + 1)
            ) in log_text(env)
    assert "UnicodeEncodeError" not in log_text(env)


def test_a_null_item_field_renders_empty(env):
    transport = Transport(reply_json([{"id": "a", "region": None}]), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"collect_url": "https://%s/r/${id}?x=${region}" % HOST})
    assert ok and urls(transport)[1] == "https://%s/r/a?x=" % HOST


def test_item_fields_are_added_to_object_records_and_the_records_own_value_wins(env):
    transport = Transport(reply_json([{"id": "item-1", "LogFile": "/l", "region": "eu"}]),
                          reply_json([{"id": 7, "n": 1}, [1, 2], "text", 5]))
    ok, writer = discovered(env, transport, {"remove_discover_fields": "Log*"})
    assert ok
    assert [json.loads(e.data) for e in writer.events] == [
        {"id": 7, "n": 1, "region": "eu"}, [1, 2], "text", 5]


def test_scalar_items_add_nothing_to_events(env):
    transport = Transport(reply_json(["a"]), reply_json([{"n": 1}]))
    ok, writer = discovered(env, transport)
    assert ok and writer.events[0].data == '{"n":1}'


def test_identical_items_are_collected_once(env):
    transport = Transport(reply_json(["a", "a", "b"]), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport)
    assert ok and len(transport.requests) == 3 and "from 2 discovered items" in log_text(env)


def test_strict_formats_fail_discover_on_a_mismatch_and_parse_the_right_body(env):
    xml = b"<items><item><id>a</id></item><item><id>b</id></item></items>"
    transport = Transport(Reply(xml, content_type="text/plain"), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_response_format": "xml", "discover_data_field": "item",
                                        "collect_url": "https://%s/r/${id}" % HOST})
    assert ok and urls(transport)[1:] == ["https://%s/r/a" % HOST, "https://%s/r/b" % HOST]
    transport = Transport(Reply(b"[1]", content_type="application/xml"))
    ok, _ = discovered(env, transport, {"discover_response_format": "xml"})
    assert not ok and "discover failed: the response is not well-formed XML" in log_text(env)
    transport = Transport(Reply(b'{"a":1}\nbad\n'), )
    ok, _ = discovered(env, transport, {"discover_response_format": "ndjson"})
    assert not ok and "discover failed: line 2 of the response is not valid JSON" in log_text(env)


def test_text_format_gives_one_item_per_line(env):
    transport = Transport(Reply(b"a\n\nb\n", content_type="text/plain"), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"discover_response_format": "text"})
    assert ok and len(transport.requests) == 3


def test_authentication_signs_in_once_for_discover_and_every_item(env):
    transport = Transport(login_json(), reply_json(["a", "b"]), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert ok
    assert [r[0].get_method() for r in transport.requests] == ["POST", "GET", "GET", "GET"]
    assert all(sent(transport, n)[2]["authorization"] == "Bearer " + TOKEN for n in (1, 2, 3))


def test_a_401_on_discover_signs_in_again_and_retries(env):
    transport = Transport(login_json("old-token-1"), Reply(status=401), login_json("new-token-2"),
                          reply_json(["a"]), Reply(b"[]"))
    ok, _ = discovered(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert ok and sent(transport, 3)[2]["authorization"] == "Bearer new-token-2"


def test_the_token_is_available_in_discover_templates_and_the_request_stays_on_its_host(env):
    transport = Transport(login_json(), reply_json(["a"]), Reply(b"[]"))
    ok, _ = discovered(env, transport, dict(LOGGED, discover_params='[{"name":"t","value":"${token}"}]'),
                       secrets={OWN: PASSWORD})
    assert ok and sent(transport, 1)[1].endswith("?t=" + TOKEN)


def test_an_item_cannot_move_the_request_to_another_host(env):
    transport = Transport(reply_json(["../../x", "@evil.example.test"]), Reply(b"[]"), Reply(b"[]"))
    ok, _ = discovered(env, transport, {"collect_url": "https://%s/records/${id}" % HOST})
    for url in urls(transport)[1:]:
        assert url.startswith("https://%s/" % HOST)


def test_an_item_field_named_like_a_built_in_never_replaces_it(env):
    transport = Transport(reply_json([{"id": "a", "earliest": "BAD", "latest": "BAD"}]), Reply(b"[]"))
    ok, _ = discovered(env, transport, {
        "collect_url": "https://%s/r/${id}?e=${earliest}&l=${latest}" % HOST})
    assert ok and urls(transport)[1].endswith("/r/a?e=%d&l=%d" % (NOW - 300, NOW))


def test_no_log_line_holds_a_url_parameter_header_body_or_item_value_but_the_label(env):
    params = {"discover_params": '[{"name":"key","value":"param-secret-555"}]',
              "discover_headers": '[{"name":"X-Api-Key","value":"sk-live-777"}]',
              "collect_headers": '[{"name":"X-Api-Key","value":"sk-live-777"}]',
              "retry_type": "disabled"}
    for first in (Reply(b"x", status=500), TimeoutError(HOST), reply_json([{"id": "a", "secretfield": "field-secret-1"}])):
        answers = [first]
        if not isinstance(first, (BaseException,)) and first.status == 200:
            answers += [Reply(b"x", status=500)]
        discovered(env, Transport(*answers), params)
    text = log_text(env)
    for forbidden in (HOST, "private", "param-secret-555", "sk-live-777", "field-secret-1", "/items"):
        assert forbidden not in text


def test_a_write_failure_stops_the_run_instead_of_failing_every_item(env):
    class Broken(FakeWriter):
        def write_event(self, event):
            raise BrokenPipeError("gone")

    transport = Transport(reply_json(["a", "b", "c"]), Reply(b"[1]"))
    ok, _ = discovered(env, transport, writer=Broken())
    assert not ok and len(transport.requests) == 2 and len(error_lines(env)) == 1
    assert not os.path.exists(state_file(env))


def test_a_record_that_cannot_be_serialised_fails_only_its_item(env, monkeypatch):
    # Only the output is fatal; a problem with one item's data is that item's.
    real = rc.redactor.redact

    def redact(text):
        if "poison" in text:
            raise ValueError("cannot serialise")
        return real(text)

    monkeypatch.setattr(rc.redactor, "redact", redact)
    transport = Transport(reply_json(["a", "b", "c"]), Reply(b'[{"n":1}]'),
                          Reply(b'[{"n":"poison"}]'), Reply(b'[{"n":3}]'))
    ok, writer = discovered(env, transport)
    assert not ok and len(transport.requests) == 4 and len(writer.events) == 2
    errors = error_lines(env)
    assert len(errors) == 2 and "item 2 of 3 (id b)" in errors[0]
    assert "2 of 3 discovered items collected, 1 failed" in errors[1]


def test_a_rejected_sign_in_stops_the_run_instead_of_failing_every_item(env):
    transport = Transport(login_json(), reply_json(["a", "b"]), Reply(status=401), login_json(), Reply(status=401))
    ok, _ = discovered(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok and len(error_lines(env)) == 1 and "401" in error_lines(env)[0]


def test_none_runs_exactly_as_before(env):
    transport = Transport(Reply(b'[{"a":1}]'))
    ok, writer = run(env, transport, {"discover_type": "none", "discover_url": "http://ignored.example.test/"})
    assert ok and len(transport.requests) == 1 and "1 record in" in log_text(env)
    assert "discovered" not in log_text(env)


@pytest.mark.parametrize("parameters,setting", [
    ({"discover_type": "http_request"}, "discover_url"),
    ({"discover_type": "http_request", "discover_url": "http://x.example.test/"}, "discover_url"),
    ({"discover_type": "item_list", "discover_items": "[oops"}, "discover_items"),
    ({"discover_type": "json_response", "discover_result": '[{"a":"x"}]', "discover_item_field": "a..b"},
     "discover_item_field"),
    ({"discover_type": "sideways"}, "discover_type"),
    ({"collect_url": "https://a.example.test/${id}"}, "collect_url"),
    ({"discover_type": "http_request", "discover_url": "https://a.example.test/",
      "discover_pagination_type": "offset_limit", "discover_record_limit": "0"}, "discover_record_limit"),
])
def test_validate_input_refuses_bad_discover_settings_naming_them(env, monkeypatch, tmp_path, parameters, setting):
    home = tmp_path / "home"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    parameters = dict({"collect_url": "https://a.example.test/${id}"}, **parameters)
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(Definition(**parameters))
    assert str(info.value).startswith(setting + ":")


# ---------------------------------------------------------------- retries

def retry_lines(env):
    return [line for line in log_text(env).splitlines() if "; retry " in line]


def test_a_503_then_a_200_indexes_the_records_and_moves_the_range(env):
    transport = Transport(Reply(status=503), Reply(b'[{"id":1},{"id":2}]'))
    ok, writer = run(env, transport)
    assert ok and [e.data for e in writer.events] == ['{"id":1}', '{"id":2}']
    assert len(transport.requests) == 2
    assert core.decode_state(open(state_file(env)).read()) == NOW
    lines = retry_lines(env)
    assert len(lines) == 1 and " INFO " in lines[0]
    assert "collector my_collector: the collect_url request was answered HTTP 503; " \
           "retry 1 of 5 in 1.0 s" in lines[0]
    assert "GET 2 records, 1 retry in" in log_text(env)
    assert run.fake.waits == [1.0]


def test_the_waits_grow_and_the_success_line_counts_the_retries(env):
    transport = Transport(Reply(status=429), Reply(status=503), Reply(status=503), Reply())
    ok, _ = run(env, transport)
    assert ok and run.fake.waits == [1.0, 2.0, 4.0]
    assert "GET 0 records, 3 retries in" in log_text(env)


def test_a_run_that_needed_no_retry_says_nothing_about_them(env):
    run(env, Transport(Reply()))
    assert "retr" not in log_text(env)


def test_a_503_that_never_clears_is_one_error_and_writes_nothing(env):
    transport = Transport(*[Reply(b'[{"id":1}]', status=503) for _ in range(6)])
    # A 10 minute interval: a 60 second one leaves the run too little time for 5 retries.
    ok, writer = run(env, transport, {"interval": "600"})
    assert not ok and writer.events == [] and len(transport.requests) == 6
    assert not os.path.exists(state_file(env))
    assert len(error_lines(env)) == 1
    assert ("collector my_collector: failed: the server answered HTTP 503 to the collect_url "
            "request; gave up after 5 retries") in error_lines(env)[0]
    assert len(retry_lines(env)) == 5


def test_a_run_that_fails_after_a_range_was_saved_leaves_the_range_where_it_was(env):
    run(env, Transport(Reply()), now=NOW)
    ok, _ = run(env, Transport(*[Reply(status=503)] * 6), {"retry_limit": "2"}, now=NOW + 60)
    assert not ok and core.decode_state(open(state_file(env)).read()) == NOW


@pytest.mark.parametrize("code", [400, 404, 500])
def test_a_status_outside_the_codes_is_an_error_and_not_retried(env, code):
    transport = Transport(Reply(b'[{"id":1}]', status=code))
    ok, writer = run(env, transport)
    assert not ok and writer.events == [] and len(transport.requests) == 1
    assert "the server answered HTTP %d to the collect_url request" % code in log_text(env)
    assert "retr" not in log_text(env)


def test_the_body_of_an_error_answer_is_never_indexed(env):
    body = b'[{"id": 1, "secret": "from-an-error-body"}]'
    ok, writer = run(env, Transport(Reply(body, status=500)))
    assert not ok and writer.events == []
    assert "from-an-error-body" not in log_text(env)


def test_a_server_that_asks_for_a_wait_is_waited_for(env):
    transport = Transport(Reply(status=503, headers={"Retry-After": "3"}), Reply())
    ok, _ = run(env, transport)
    assert ok and run.fake.waits == [3.0]
    assert "retry 1 of 5 in 3.0 s" in log_text(env)


def test_a_server_that_asks_for_more_than_twenty_seconds_ends_the_run_with_a_clear_error(env):
    transport = Transport(Reply(status=429, headers={"Retry-After": "120"}), Reply())
    ok, writer = run(env, transport)
    assert not ok and len(transport.requests) == 1 and run.fake.waits == []
    assert ("the server answered HTTP 429 to the collect_url request; not retried: the server "
            "asked to wait 120 s, more than the 20 s a run waits; the next run tries again"
            in log_text(env))
    assert not os.path.exists(state_file(env))


def test_retry_after_is_ignored_when_honouring_is_off(env):
    transport = Transport(Reply(status=503, headers={"Retry-After": "120"}), Reply())
    ok, _ = run(env, transport, {"honor_retry_after": "false"})
    assert ok and run.fake.waits == [1.0]


def test_a_timeout_is_retried_once_and_then_the_run_fails(env):
    transport = Transport(TimeoutError(HOST), TimeoutError(HOST), Reply())
    ok, _ = run(env, transport)
    assert not ok and len(transport.requests) == 2
    text = log_text(env)
    assert "the collect_url request timed out; retry 1 of 1 in 1.0 s" in text
    assert "failed: the server did not answer in time (see request_timeout); gave up after 1 retry" in text
    assert HOST not in text


def test_a_reset_is_retried_and_the_run_recovers(env):
    transport = Transport(ConnectionResetError(HOST), Reply(b"[1]"))
    ok, writer = run(env, transport)
    assert ok and len(writer.events) == 1
    assert "the collect_url request lost its connection; retry 1 of 5 in 1.0 s" in log_text(env)


def test_a_certificate_error_is_never_retried(env):
    import ssl
    transport = Transport(urllib.error.URLError(ssl.SSLCertVerificationError(HOST)), Reply())
    ok, _ = run(env, transport)
    assert not ok and len(transport.requests) == 1 and "retr" not in log_text(env)


def test_retries_can_be_turned_off(env):
    transport = Transport(Reply(status=503), Reply())
    ok, _ = run(env, transport, {"retry_type": "disabled"})
    assert not ok and len(transport.requests) == 1


def test_the_run_stops_retrying_when_the_next_try_would_pass_its_time_limit(env):
    # interval 10 -> a 9 s budget; a request may take 30 s, so no retry fits.
    transport = Transport(Reply(status=503), Reply())
    ok, _ = run(env, transport, {"interval": "10"})
    assert not ok and len(transport.requests) == 1 and run.fake.waits == []
    assert ("not retried: the run's time limit of 9 s (90% of interval, at most 3600 s) "
            "would pass") in log_text(env)


def test_no_retry_line_holds_the_address_a_header_or_the_body(env):
    params = {"collect_headers": '[{"name":"X-Api-Key","value":"sk-live-777"}]',
              "collect_params": '[{"name":"key","value":"param-secret-555"}]'}
    run(env, Transport(Reply(status=503), TimeoutError(URL), ConnectionResetError(URL), Reply()),
        params)
    run(env, Transport(*[Reply(status=503)] * 6), params)
    text = log_text(env)
    assert "retry 1 of" in text
    for forbidden in (HOST, "private", "path-9f8e", "abc123", "sk-live-777", "param-secret-555"):
        assert forbidden not in text


def test_a_failed_page_two_is_retried_and_page_one_is_indexed_once(env):
    transport = Transport(
        page_reply([1, 2], "https://%s/records?cursor=2" % HOST), Reply(status=503),
        page_reply([3], None))
    ok, writer = paged(env, transport)
    assert ok and [e.data for e in writer.events] == ["1", "2", "3"]
    assert len(transport.requests) == 3
    assert "3 records, 2 pages, 1 retry in" in log_text(env)


def test_a_failed_page_two_that_never_clears_keeps_page_one_and_does_not_move_the_range(env):
    transport = Transport(page_reply([1, 2], "https://%s/records?cursor=2" % HOST),
                          *[Reply(status=503)] * 6)
    ok, writer = paged(env, transport)
    assert not ok and [e.data for e in writer.events] == ["1", "2"]
    assert not os.path.exists(state_file(env))
    assert "failed on page 2: the server answered HTTP 503 to the collect_url request; gave up" in log_text(env)


def test_the_sign_in_request_is_retried_and_named_by_its_setting(env):
    transport = Transport(Reply(status=503), login_json(), Reply(b"[1]"))
    ok, writer = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert ok and len(writer.events) == 1
    assert "the login_url request was answered HTTP 503; retry 1 of 5" in log_text(env)
    assert sent(transport, 1)[1] == LOGIN


def test_a_sign_in_that_keeps_failing_says_what_retrying_did(env):
    transport = Transport(*[Reply(status=503)] * 3)
    ok, _ = run(env, transport, dict(LOGGED, retry_limit="2"), secrets={OWN: PASSWORD})
    assert not ok and len(transport.requests) == 3
    assert ("the sign-in request failed: the server answered HTTP 503; gave up after 2 retries"
            in log_text(env))


def test_a_refused_sign_in_is_still_not_retried(env):
    transport = Transport(Reply(status=403), Reply())
    ok, _ = run(env, transport, LOGGED, secrets={OWN: PASSWORD})
    assert not ok and len(transport.requests) == 1


def test_the_discover_request_is_retried_and_named_by_its_setting(env):
    transport = Transport(Reply(status=503), reply_json(["a"]), Reply(b"[1]"))
    ok, writer = discovered(env, transport)
    assert ok and len(writer.events) == 1
    assert "the discover_url request was answered HTTP 503; retry 1 of 5" in log_text(env)
    assert "1 discovered item, 1 retry in" in log_text(env)


def test_a_collect_request_of_one_item_is_retried(env):
    transport = Transport(reply_json(["a", "b"]), Reply(status=503), Reply(b"[1]"), Reply(b"[2]"))
    ok, writer = discovered(env, transport)
    assert ok and len(writer.events) == 2
    assert "2 discovered items, 1 retry in" in log_text(env)


def test_a_401_that_signs_in_again_is_not_a_retry_and_is_not_counted_against_the_limit(env):
    transport = Transport(login_json("old"), Reply(status=401), login_json("new"), Reply(b"[1]"))
    ok, writer = run(env, transport, dict(LOGGED, retry_limit="0"), secrets={OWN: PASSWORD})
    assert ok and len(writer.events) == 1 and run.fake.waits == []
    assert "retr" not in log_text(env)
    assert sent(transport, 3)[2]["authorization"] == "Bearer new"


def test_validate_input_refuses_a_bad_retry_setting_by_name(env, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    for parameters, setting in (
            ({"retry_limit": "21"}, "retry_limit"),
            ({"retry_codes": "200"}, "retry_codes"),
            ({"retry_type": "never"}, "retry_type")):
        with pytest.raises(ValueError) as info:
            rc.RestCollector().validate_input(Definition(collect_url=URL, **parameters))
        assert str(info.value).startswith(setting + ":")
    rc.RestCollector().validate_input(Definition(
        collect_url=URL, retry_type="static", retry_limit="3", retry_codes="500, 502"))


def test_a_bad_retry_setting_fails_the_run_naming_it(env):
    ok, _ = run(env, Transport(Reply()), {"retry_multiplier": "99"})
    assert not ok and "retry_multiplier: must be a number from 1 to 10" in log_text(env)


# ------------------------------------------------------------------ stop

@pytest.fixture
def real_stop():
    """The module's own stop signal with its SIGTERM handler installed, as
    stream_events does, restored afterwards."""
    previous = signal.signal(signal.SIGTERM, rc.STOP.handler)
    rc.STOP.clear()
    yield rc.STOP
    signal.signal(signal.SIGTERM, previous)
    rc.STOP.clear()


def sigterm_after(seconds):
    timer = threading.Timer(seconds, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    return timer


def test_sigterm_during_a_retry_wait_ends_the_run_at_once_is_quick(env, real_stop):
    timers = []

    class StoppedSoon(Transport):
        # Timed from the request: timed from the start of the test, a busy host could deliver the
        # signal before anything had been asked for.
        def open(self, request, timeout=None):
            timers.append(sigterm_after(0.3))
            return super().open(request, timeout)

    started = time.monotonic()
    transport = StoppedSoon(Reply(status=503), Reply(b"[1]"))
    writer = FakeWriter()
    params = {"collect_url": URL, "interval": "600", "retry_interval_ms": "20000"}
    ok = rc.collect(STANZA, params, env["checkpoints"], writer, opener=transport, now=NOW,
                    flush=lambda: None)
    for timer in timers:
        timer.join()
    # Real waits: the signal after 0.3 s. A wait it did not end would be the 20 s before the retry.
    assert not ok and time.monotonic() - started < 10
    assert len(transport.requests) == 1 and writer.events == []
    assert not os.path.exists(state_file(env))
    text = log_text(env)
    assert ("WARNING collector my_collector: stopped: Splunk asked the input to stop; the time "
            "range was not moved") in text
    assert "ERROR" not in text


def test_sigterm_during_a_request_abandons_it_is_quick(env, real_stop):
    class Slow:
        def __init__(self):
            self.requests = []

        def open(self, request, timeout=None):
            self.requests.append(request)
            # Timed from the request, as above: a signal that came before it would abandon nothing.
            sigterm_after(0.3)
            time.sleep(30)
            raise AssertionError("the request was not abandoned")

    started = time.monotonic()
    transport = Slow()
    ok = rc.collect(STANZA, {"collect_url": URL, "interval": "600"}, env["checkpoints"],
                    FakeWriter(), opener=transport, now=NOW, flush=lambda: None)
    assert len(transport.requests) == 1
    # Real waits: the signal after 0.3 s, the request it has to cut short after 30 s.
    assert not ok and time.monotonic() - started < 10
    assert "stopped: Splunk asked the input to stop" in log_text(env)
    assert rc.STOP.in_flight is False


def test_a_stop_asked_for_while_a_page_is_written_lets_the_page_finish_and_asks_for_no_more(env):
    fake = FakeTime()

    class Writer(FakeWriter):
        def write_event(self, event):
            FakeWriter.write_event(self, event)
            fake.requested = True  # what the handler does outside a request

    transport = Transport(page_reply([1, 2, 3], "https://%s/records?cursor=3" % HOST),
                          page_reply([4], None))
    ok, writer = paged(env, transport, writer=Writer(), fake=fake)
    assert not ok and [e.data for e in writer.events] == ["1", "2", "3"]
    assert len(transport.requests) == 1
    assert not os.path.exists(state_file(env))
    assert "stopped: Splunk asked the input to stop" in log_text(env)


def test_stopped_is_not_swallowed_by_a_discovered_item_failing(env):
    fake = FakeTime()
    fake.requested = False

    def on_wait(_count):
        fake.requested = True

    fake.on_wait = on_wait
    transport = Transport(reply_json(["a", "b"]), Reply(status=503), Reply(b"[1]"), Reply(b"[2]"))
    ok, writer = discovered(env, transport, fake=fake)
    assert not ok and writer.events == [] and len(transport.requests) == 2
    text = log_text(env)
    assert "stopped: Splunk asked the input to stop" in text
    assert "discovered items collected" not in text


def test_stream_events_installs_the_handler_and_puts_the_old_one_back(env):
    seen = []

    class Inputs:
        metadata = {"checkpoint_dir": env["checkpoints"]}
        inputs = {"restcollector://one": {"collect_url": URL, "interval": "60"},
                  "restcollector://two": {"collect_url": URL, "interval": "60"}}

    original = rc.collect

    def fake_collect(stanza, params, checkpoint_dir, writer, **kwargs):
        seen.append((stanza, signal.getsignal(signal.SIGTERM)))
        rc.STOP.request()  # Splunk asks to stop during the first stanza
        return True

    before = signal.getsignal(signal.SIGTERM)
    rc.collect = fake_collect
    try:
        rc.RestCollector().stream_events(Inputs, FakeWriter())
    finally:
        rc.collect = original
        rc.STOP.clear()
    assert [stanza for stanza, _ in seen] == ["restcollector://one"]
    assert seen[0][1] == rc.STOP.handler
    assert signal.getsignal(signal.SIGTERM) == before


# ---------------------------------------------------------------- accounts

def collect_with(env, transport, params, read_account, read_secret=None, writer=None):
    writer = writer or FakeWriter()
    fake = FakeTime()
    ok = rc.collect(STANZA, dict({"collect_url": URL, "interval": "60"}, **params), env["checkpoints"],
                    writer, opener=transport, now=NOW, flush=lambda: None, read_secret=read_secret,
                    read_account=read_account, clock=fake.clock, wall=fake.wall, stop=fake)
    return ok, writer


def failed_line(env):
    lines = [line for line in log_text(env).splitlines() if "failed" in line]
    assert len(lines) == 1, lines
    return lines[0]


def test_an_account_that_does_not_exist_fails_the_run_naming_it_before_any_request(env):
    transport = Transport(Reply())
    ok, writer = collect_with(env, transport, {"account": "gone"}, lambda name: None)
    assert not ok and transport.requests == [] and writer.events == []
    assert failed_line(env).endswith("collector my_collector: failed: the account gone does not exist; "
                                     "create it or change the collector's account")
    assert not os.path.exists(state_file(env))  # the time range did not move


def test_an_unreadable_account_store_says_which_account_and_the_status_only(env):
    def read(name):
        raise rc.auth_core.AccountStoreError(503)
    transport = Transport(Reply())
    ok, _ = collect_with(env, transport, {"account": "orders"}, read)
    assert not ok and transport.requests == []
    assert failed_line(env).endswith("failed: the account orders could not be read (HTTP 503)")
    ok, _ = collect_with(env, transport, {"account": "orders"}, None)
    assert not ok and "the account orders could not be read" in log_text(env)


def test_an_account_whose_stored_settings_are_no_longer_valid_names_the_account_and_setting(env):
    transport = Transport(Reply())
    ok, _ = collect_with(env, transport, {"account": "orders"},
                         lambda name: {"authentication": "login", "username": "u", "login_url": "http://x"})
    assert not ok and transport.requests == []
    assert "failed: the account orders is not valid: login_url: must start with https://" in log_text(env)


def test_a_bad_account_name_in_the_collector_is_refused_before_anything_is_read(env):
    reads = []
    transport = Transport(Reply())
    ok, _ = collect_with(env, transport, {"account": "../x"}, lambda name: reads.append(name))
    assert not ok and reads == [] and transport.requests == []
    assert "failed: account: must be 1 to 64 letters, digits, _ or -, starting with a letter or digit" in log_text(env)


def test_a_stanza_that_still_holds_the_removed_settings_sends_no_credential(env):
    transport = Transport(Reply())
    reads = []
    ok, _ = collect_with(env, transport, dict(BASIC, password="x"), lambda name: reads.append(name),
                         read_secret=lambda name: reads.append(name))
    assert ok and reads == [] and "authorization" not in sent(transport, 0)[2]


def test_two_collectors_on_one_account_use_it_and_a_replaced_password_reaches_the_next_run(env):
    passwords = {"password": "first-pass"}

    def one_run(stanza):
        transport = Transport(Reply())
        rc.collect(stanza, {"collect_url": URL, "interval": "60", "account": ACCOUNT}, env["checkpoints"],
                   FakeWriter(), opener=transport, now=NOW, flush=lambda: None,
                   read_secret=passwords.get, read_account=lambda name: dict(BASIC))
        return base64.b64decode(sent(transport, 0)[2]["authorization"].split()[1]).decode()

    assert one_run("restcollector://a") == "alice:first-pass"
    assert one_run("restcollector://b") == "alice:first-pass"
    passwords["password"] = "second-pass"
    assert one_run("restcollector://a") == "alice:second-pass"
    assert one_run("restcollector://b") == "alice:second-pass"


def test_a_secret_of_an_account_never_reaches_the_log_or_an_event(env):
    body = json.dumps({"echo": PASSWORD, "note": "APIKEY-9981"})
    transport = Transport(Reply(body.encode()))
    ok, writer = collect_with(env, transport, {"account": ACCOUNT, "collect_headers":
                                               '[{"name":"X-Key","value":"${secret:apikey}"}]'},
                              lambda name: dict(BASIC),
                              read_secret={"password": PASSWORD, "apikey": "APIKEY-9981"}.get)
    assert ok
    assert PASSWORD not in writer.events[0].data and "APIKEY-9981" not in writer.events[0].data
    assert PASSWORD not in log_text(env) and "APIKEY-9981" not in log_text(env)
    assert sent(transport, 0)[2]["x-key"] == "APIKEY-9981"


def test_a_secret_sent_through_base64_never_reaches_the_log_or_an_event(env):
    key = "APIKEY-9981"
    once = base64.b64encode(key.encode()).decode()
    twice = base64.b64encode(once.encode()).decode()
    body = json.dumps({"one": once, "two": twice, "url": urllib.parse.quote(once, safe="")})
    transport = Transport(Reply(body.encode()))
    headers = ('[{"name":"X-K","value":"${secret:apikey|base64}"},'
               '{"name":"X-K2","value":"${secret:apikey|base64|base64}"}]')
    ok, writer = collect_with(env, transport, {"account": ACCOUNT, "collect_headers": headers},
                              lambda name: dict(BASIC),
                              read_secret={"password": PASSWORD, "apikey": key}.get)
    assert ok
    data = writer.events[0].data
    assert once not in data and twice not in data and data.count("********") == 3
    assert sent(transport, 0)[2]["x-k"] == once and sent(transport, 0)[2]["x-k2"] == twice
    assert once not in log_text(env) and twice not in log_text(env)


def test_a_base64_form_of_a_secret_that_a_log_line_names_is_masked_there(env):
    # A failed discovered item is logged with its id, which comes from the response: an API that
    # lists the base64 text it was sent puts it in restcollector.log unless the redactor knows it.
    key = "APIKEY-9981"
    once = base64.b64encode(key.encode()).decode()
    twice = base64.b64encode(once.encode()).decode()
    transport = Transport(reply_json([once, twice]), Reply(b"x", status=500), Reply(b"x", status=500))
    ok, _ = discovered(env, transport, {"collect_headers":
                                        '[{"name":"X-K","value":"${secret:apikey|base64|base64}"}]'},
                       secrets={"apikey": key})
    assert not ok
    lines = error_lines(env)
    # Not vacuous: each item's line is there, naming a masked id.
    assert sum("(id ********)" in line for line in lines) == 2, lines
    assert once not in log_text(env) and twice not in log_text(env)


def test_a_collector_with_no_account_cannot_use_a_secret_or_a_token(env):
    transport = Transport(Reply())
    for params in ({"collect_headers": '[{"name":"X","value":"${secret:k}"}]'},
                   {"collect_url": URL + "?t=${token}"}):
        ok, _ = collect_with(env, transport, params, None)
        assert not ok and transport.requests == []
    text = log_text(env)
    assert "which needs an account (see the README's Accounts)" in text


def test_discover_uses_the_account_too(env):
    transport = Transport(reply_json(["a"]), Reply(b"[]"))
    ok, _ = discovered(env, transport, dict(BASIC), secrets={OWN: PASSWORD})
    assert ok
    assert all("authorization" in sent(transport, n)[2] for n in (0, 1))


class AccountDefinition(Definition):
    def __init__(self, **parameters):
        Definition.__init__(self, **parameters)
        self.metadata = {"name": "my_collector", "server_uri": "https://127.0.0.1:8089",
                         "session_key": "k"}


@pytest.fixture
def validating(env, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))
    accounts = {}
    reads = []

    def make(uri, key, transport=None):
        reads.append((uri, key))
        return lambda name: accounts.get(name)
    monkeypatch.setattr(rc.accounts, "make_account_reader", make)
    return accounts, reads


def test_saving_a_collector_whose_account_does_not_exist_is_refused(validating):
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(AccountDefinition(collect_url=URL, account="orders"))
    assert str(info.value) == ("account: no account named orders exists; create it first (see the "
                               "README's Accounts)")


def test_saving_reads_the_account_with_the_validation_session_and_checks_the_type(validating):
    accounts, reads = validating
    accounts["orders"] = {"authentication": "basic", "username": "u"}
    rc.RestCollector().validate_input(AccountDefinition(collect_url=URL, account="orders"))
    assert reads == [("https://127.0.0.1:8089", "k")]
    with pytest.raises(ValueError, match="authentication = login"):
        rc.RestCollector().validate_input(AccountDefinition(collect_url=URL + "?t=${token}", account="orders"))
    accounts["orders"] = {"authentication": "login", "username": "u", "login_url": LOGIN}
    rc.RestCollector().validate_input(AccountDefinition(collect_url=URL + "?t=${token}", account="orders"))
    with pytest.raises(ValueError, match="collect_headers: the Authorization header is set by authentication"):
        rc.RestCollector().validate_input(AccountDefinition(
            collect_url=URL, account="orders",
            collect_headers='[{"name":"Authorization","value":"${secret:k}"}]'))
    accounts["orders"] = {}
    rc.RestCollector().validate_input(AccountDefinition(
        collect_url=URL, account="orders", collect_headers='[{"name":"Authorization","value":"${secret:k}"}]'))


@pytest.mark.parametrize("account,secret,words", [
    ({"authentication": "oauth", "login_url": LOGIN}, "client_secret",
     "the secret client_secret of an OAuth account is sent with the token request only; it "
     "cannot be used in a template"),
    ({"authentication": "oauth", "login_url": LOGIN}, "refresh_token",
     "the secret refresh_token of an OAuth account is sent with the token request only; it "
     "cannot be used in a template"),
    ({"authentication": "hmac"}, "hmac_key",
     "the secret hmac_key of an HMAC account signs requests only; it cannot be used in a template"),
    ({"authentication": "token"}, "api_token",
     "the secret api_token of a token account cannot be used as ${secret:api_token}; use ${token}"),
], ids=["client_secret", "refresh_token", "hmac_key", "api_token"])
def test_saving_a_collector_that_reads_the_accounts_own_secret_is_refused(validating, account,
                                                                          secret, words):
    accounts, _ = validating
    accounts["orders"] = account
    use = '[{"name":"k","value":"${secret:%s}"}]' % secret
    with pytest.raises(ValueError) as info:
        rc.RestCollector().validate_input(AccountDefinition(
            collect_url=URL, account="orders", collect_params=use))
    assert str(info.value) == "collect_params: " + words


def test_saving_with_no_account_refuses_a_secret_and_reads_nothing(validating):
    _, reads = validating
    with pytest.raises(ValueError, match="needs an account"):
        rc.RestCollector().validate_input(AccountDefinition(
            collect_url=URL, collect_headers='[{"name":"X","value":"${secret:k}"}]'))
    rc.RestCollector().validate_input(AccountDefinition(collect_url=URL))
    assert reads == []


def test_saving_an_account_that_is_no_longer_valid_says_so(validating):
    accounts, _ = validating
    accounts["orders"] = {"authentication": "login", "username": "u", "login_url": "http://x"}
    with pytest.raises(ValueError, match="account: the account orders is not valid: login_url"):
        rc.RestCollector().validate_input(AccountDefinition(collect_url=URL, account="orders"))


def test_saving_when_the_accounts_cannot_be_read_keeps_the_checks_the_run_makes(env, monkeypatch, tmp_path):
    home = tmp_path / "home2"
    (home / "var" / "log" / "splunk").mkdir(parents=True)
    monkeypatch.setenv("SPLUNK_HOME", str(home))

    def unreadable(uri, key, transport=None):
        raise rc.auth_core.AccountStoreError(0)
    monkeypatch.setattr(rc.accounts, "make_account_reader", unreadable)
    rc.RestCollector().validate_input(Definition(collect_url=URL + "?t=${token}", account="orders"))
    with pytest.raises(ValueError, match="collect_url"):
        rc.RestCollector().validate_input(Definition(collect_url="http://x.example.test/", account="orders"))
    for handler in rc.log.handlers:
        handler.flush()
    assert "validation could not read the account orders; its type was not checked" in (
        home / "var" / "log" / "splunk" / "restcollector.log").read_text(encoding="utf-8")


def test_stream_events_reads_each_collectors_secrets_from_its_own_accounts_realm(env, monkeypatch):
    built = []

    def make_reader(uri, key, account, transport=None):
        built.append(("secret", uri, key, account))
        return lambda name: "%s-%s" % (account, name)

    def make_account_reader(uri, key, transport=None):
        built.append(("account", uri, key))
        return lambda name: {"authentication": "basic", "username": "u"}
    monkeypatch.setattr(rc.secrets, "make_reader", make_reader)
    monkeypatch.setattr(rc.accounts, "make_account_reader", make_account_reader)
    seen = []

    class Inputs:
        metadata = {"checkpoint_dir": env["checkpoints"], "server_uri": "https://127.0.0.1:8089",
                    "session_key": "sk"}
        inputs = {"restcollector://one": {"collect_url": URL, "account": "a1"},
                  "restcollector://two": {"collect_url": URL, "account": " a2 "},
                  "restcollector://three": {"collect_url": URL, "account": "a1"}}

    def fake_collect(stanza, params, checkpoint_dir, writer, **kwargs):
        seen.append((kwargs["read_secret"]("password"), kwargs["read_account"]("x")["username"]))
        return True
    monkeypatch.setattr(rc, "collect", fake_collect)
    rc.RestCollector().stream_events(Inputs, FakeWriter())
    assert seen == [("a1-password", "u"), ("a2-password", "u"), ("a1-password", "u")]
    # one account reader, and one secret reader per account, each built on first use with the
    # input's own session
    uri = "https://127.0.0.1:8089"
    assert built == [("secret", uri, "sk", "a1"), ("account", uri, "sk"), ("secret", uri, "sk", "a2")]


# ------------------------------------------------------- a cut-off answer

CUT_OFF = "the connection was closed before the response was complete"


def cut_off(body, content_type):
    """An answer whose connection closed after ``body``, short of the 500 bytes it declared."""
    return wire_reply(body, ["Content-Type: %s" % content_type, "Content-Length: 500"])


@pytest.mark.parametrize("content_type, part, whole", [
    ("text/plain", b"order 1 shipped\norder 2 shi", b"order 1 shipped\norder 2 shipped"),
    ("application/xml", b"<orders><order>1</order><order>", b"<orders><order>1</order></orders>"),
])
def test_an_answer_cut_off_is_asked_for_again_and_only_the_whole_one_is_indexed(env, content_type, part, whole):
    transport = Transport(cut_off(part, content_type), Reply(whole, content_type=content_type))
    ok, writer = run(env, transport)
    assert ok and len(transport.requests) == 2
    assert [e.data for e in writer.events] == [whole.decode()]
    assert "the collect_url request lost its connection; retry 1 of 5" in log_text(env)


@pytest.mark.parametrize("params", [{"retry_connection_reset": "false"}, {"retry_limit": "0"},
                                    {"retry_type": "disabled"}])
def test_an_answer_cut_off_with_no_retry_indexes_nothing_and_keeps_the_range(env, params):
    run(env, Transport(Reply()), now=NOW)
    transport = Transport(cut_off(b"order 1 shi", "text/plain"))
    ok, writer = run(env, transport, params, now=NOW + 60)
    assert not ok and writer.events == [] and len(transport.requests) == 1
    assert core.decode_state(open(state_file(env)).read()) == NOW
    text = log_text(env)
    assert "collector my_collector: failed: %s" % CUT_OFF in text and "order 1" not in text


def test_a_cut_off_list_of_items_is_asked_for_again_not_collected_in_part(env):
    transport = Transport(cut_off(b"alpha\nbra", "text/plain"), Reply(b"alpha\nbravo\n", content_type="text/plain"),
                          Reply(b"[1]"), Reply(b"[2]"))
    ok, writer = run(env, transport, {
        "discover_type": "http_request", "discover_url": "https://%s/items" % HOST,
        "discover_response_format": "text", "collect_url": "https://%s/records/${id}" % HOST})
    assert ok and [e.data for e in writer.events] == ["1", "2"]
    assert [request.full_url.rsplit("/", 1)[1] for request, _ in transport.requests] == [
        "items", "items", "alpha", "bravo"]
    assert "the discover_url request lost its connection; retry 1 of 5" in log_text(env)


# ----------------------------------------- a dotted key: a name that holds a dot


def odata_page(ids, **more):
    return Reply(json.dumps(dict({"value": ids}, **more)).encode())


@pytest.mark.parametrize("last", [{}, {"@odata.nextLink": None}, {"@odata.nextLink": ""}],
                         ids=["without the key", "null", "empty"])
def test_three_odata_pages_linked_by_a_dotted_key_are_each_collected_once(env, last):
    links = ["https://%s/v1/items?$skiptoken=%d" % (HOST, n) for n in (1, 2)]
    transport = Transport(odata_page([1], **{"@odata.nextLink": links[0]}),
                          odata_page([2], **{"@odata.nextLink": links[1]}), odata_page([3], **last))
    ok, writer = paged(env, transport, {"data_field": "value", "response_attribute": "@odata.nextLink"})
    assert ok
    assert [e.data for e in writer.events] == ["1", "2", "3"]
    assert [r[0].full_url for r in transport.requests] == [API] + links
    text = env["log"].read_text(encoding="utf-8")
    assert "3 records, 3 pages" in text and "WARNING" not in text and "ERROR" not in text


@pytest.mark.parametrize("link", ["https://elsewhere.example.test/next?k=sk-123",
                                  "http://%s/next?k=sk-123" % HOST], ids=["another host", "not https"])
def test_a_refused_next_link_under_a_dotted_key_fails_the_run_without_naming_it(env, link):
    transport = Transport(odata_page([1], **{"@odata.nextLink": link}))
    ok, writer = paged(env, transport, {"data_field": "value", "response_attribute": "@odata.nextLink"})
    assert not ok
    assert [e.data for e in writer.events] == ["1"] and len(transport.requests) == 1
    text = env["log"].read_text(encoding="utf-8")
    assert "next-page URL was refused" in text and "sk-123" not in text
