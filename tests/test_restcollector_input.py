"""Unit tests of the restcollector input script with a fake event writer and transport."""
import io
import json
import logging
import os
import urllib.error
import xml.etree.ElementTree as ET

import pytest

import restcollector as rc
import restcollector_core as core
import restcollector_paginationcore as pagination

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
    def __init__(self, body=b"[]", status=200, content_type="application/json"):
        self.body = io.BytesIO(body)
        self.status = status
        self.headers = {"Content-Type": content_type}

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
                request.full_url, answer.status, "scripted", {}, io.BytesIO(b""))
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


def run(env, transport, params=None, now=NOW, writer=None):
    params = dict({"collect_url": URL, "interval": "60"}, **(params or {}))
    writer = writer or FakeWriter()
    ok = rc.collect(STANZA, params, env["checkpoints"], writer, opener=transport, now=now,
                    flush=lambda: None)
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


def test_a_failed_run_writes_nothing_and_does_not_move_the_range(env):
    run(env, Transport(Reply()), now=NOW)
    ok, writer = run(env, Transport(Reply(b"nope", status=500)), now=NOW + 60)
    assert not ok and writer.events == []
    assert core.decode_state(open(state_file(env)).read()) == NOW
    assert "HTTP 500" in log_text(env)


def test_a_first_failed_run_leaves_no_state(env):
    ok, _ = run(env, Transport(TimeoutError("slow")))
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
    monkeypatch.setattr(http, "fetch", lambda p, t, o=None: original(p, t, o, cap=10))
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
    http.fetch = lambda p, t, o=None: original(p, t, transport)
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
                "collect_params", "collect_headers", "request_timeout", "data_field"}
    expected |= set(pagination.SETTING_NAMES)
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
    ok = rc.collect(STANZA, base, env["checkpoints"], writer, opener=transport, now=NOW,
                    flush=kwargs.get("flush", lambda: None))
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
    assert "1 records in" in log_text(env) and "pages" not in log_text(env)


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


@pytest.mark.parametrize("parameters,setting", [
    ({"pagination_type": "sideways"}, "pagination_type"),
    ({"pagination_type": "response_body"}, "response_attribute"),
    ({"pagination_type": "rfc5988", "page_limit": "1001"}, "page_limit"),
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
