"""Unit tests of restcollector_http with a scripted transport (no network)."""
import email.message
import io
import ssl
import urllib.error
import urllib.request
import urllib.response
from http.client import HTTPResponse, IncompleteRead

import pytest

import restcollector_core as core
import restcollector_http as http
import restcollector_retrycore as retry


def prepared(url="https://a.example.test/x", method="GET", headers=(("X-Key", "secret-key"),), body=None):
    return core.PreparedRequest(method, url, list(headers), body)


def reply(code=200, body=b"[]", headers=None, url="https://a.example.test/x"):
    message = email.message.Message()
    for key, value in (headers or {}).items():
        message[key] = value
    response = urllib.response.addinfourl(io.BytesIO(body), message, url, code)
    response.msg = "scripted"
    return response


class ScriptedHTTPS(urllib.request.BaseHandler):
    """Stands in for HTTPSHandler: answers each request from a script and records them."""

    handler_order = 100

    def __init__(self, script):
        self.script = script  # url -> reply or exception, or a callable(request)
        self.seen = []

    def https_open(self, req):
        self.seen.append(req)
        answer = self.script[req.full_url]
        if callable(answer):
            answer = answer(req)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def opener_for(script):
    scripted = ScriptedHTTPS(script)
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.UnknownHandler(), scripted, urllib.request.HTTPDefaultErrorHandler(),
                    http.SafeRedirectHandler(), urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener, scripted


# ------------------------------------------------------------------ TLS

def test_the_context_always_verifies():
    context = http.make_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_the_real_opener_has_no_plain_http_handler():
    opener = http.make_opener()
    names = {type(handler).__name__ for handler in opener.handlers}
    assert "HTTPHandler" not in names
    assert {"FTPHandler", "FileHandler", "DataHandler"}.isdisjoint(names)
    https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https) == 1
    assert https[0]._context.verify_mode == ssl.CERT_REQUIRED
    assert https[0]._context.check_hostname is True


def test_plain_http_is_refused_before_anything_is_sent():
    opener, scripted = opener_for({})
    with pytest.raises(core.SettingError):
        http.fetch(prepared(url="http://a.example.test/x"), 5, opener)
    assert scripted.seen == []


# ------------------------------------------------------------- the answer

def test_a_2xx_answer_returns_status_type_and_body():
    opener, scripted = opener_for({"https://a.example.test/x": reply(200, b'[{"a":1}]', {"Content-Type": "application/json"})})
    result = http.fetch(prepared(), 5, opener)
    assert (result.status, result.content_type, result.body) == (200, "application/json", b'[{"a":1}]')
    sent = scripted.seen[0]
    assert sent.get_header("X-key") == "secret-key"
    assert sent.get_method() == "GET"


def test_body_and_verb_are_sent():
    opener, scripted = opener_for({"https://a.example.test/x": reply()})
    http.fetch(prepared(method="PUT", body=b"abc", headers=[("Content-Type", "text/x")]), 5, opener)
    assert scripted.seen[0].get_method() == "PUT"
    assert scripted.seen[0].data == b"abc"


@pytest.mark.parametrize("code", [400, 401, 404, 429, 500, 503])
def test_a_non_2xx_answer_is_an_http_status_error_without_the_body(code):
    answer = reply(code, b"SECRET BODY with token=abc")
    opener, _ = opener_for({"https://a.example.test/x": answer})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener)
    assert info.value.status == code
    assert "SECRET" not in str(info.value)


def test_a_status_error_keeps_the_response_headers_for_retry_after():
    answer = reply(503, b"SECRET BODY", {"Retry-After": "7", "X-Other": "1"})
    opener, _ = opener_for({"https://a.example.test/x": answer})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener)
    headers = {name.lower(): value for name, value in info.value.headers}
    assert headers["retry-after"] == "7"
    assert "7" not in str(info.value) and "SECRET" not in str(info.value)


def test_a_status_error_without_headers_has_an_empty_tuple():
    assert core.HTTPStatusError(500).headers == ()
    assert core.HTTPStatusError(500, [("A", "1")] * 500).headers == (("A", "1"),) * 100


def test_transport_failures_pass_through_for_describe_error():
    for failure in (TimeoutError("t"), ConnectionResetError("r"),
                    urllib.error.URLError(ssl.SSLCertVerificationError("c"))):
        opener, _ = opener_for({"https://a.example.test/x": failure})
        with pytest.raises(type(failure)):
            http.fetch(prepared(), 5, opener)


# ------------------------------------------------------------ size cap

class Stream:
    def __init__(self, chunks, length=None, fail=None):
        self.chunks = list(chunks)
        self.headers = {"Content-Length": length} if length is not None else {}
        self.fail = fail
        self.reads = 0
        self.closed = False
        self.status = 200

    def read(self, n=-1):
        self.reads += 1
        if not self.chunks:
            if self.fail:
                raise self.fail
            return b""
        return self.chunks.pop(0)

    def close(self):
        self.closed = True


class OneShot:
    def __init__(self, stream):
        self.stream = stream

    def open(self, request, timeout=None):
        return self.stream


def test_a_declared_length_over_the_cap_is_refused_before_reading():
    stream = Stream([b"x"], length="101")
    with pytest.raises(core.ResponseTooLarge):
        http.fetch(prepared(), 5, OneShot(stream), cap=100)
    assert stream.reads == 0 and stream.closed


def test_a_streamed_body_over_the_cap_is_refused():
    stream = Stream([b"x" * 60, b"x" * 41])
    with pytest.raises(core.ResponseTooLarge):
        http.fetch(prepared(), 5, OneShot(stream), cap=100)
    assert stream.closed


def test_exactly_the_cap_is_accepted():
    stream = Stream([b"x" * 60, b"x" * 40])
    assert len(http.fetch(prepared(), 5, OneShot(stream), cap=100).body) == 100


def test_the_real_cap_is_16_mib():
    assert core.MAX_RESPONSE_BYTES == 16 * 1024 * 1024


def test_a_reset_mid_read_is_raised_and_the_stream_closed():
    stream = Stream([b"abc"], fail=ConnectionResetError("reset"))
    with pytest.raises(ConnectionResetError):
        http.fetch(prepared(), 5, OneShot(stream))
    assert stream.closed


def test_a_server_that_trickles_is_stopped_by_the_overall_deadline():
    ticks = iter(range(0, 100000, 400))
    stream = Stream([b"x"] * 50)
    with pytest.raises(TimeoutError):
        http.fetch(prepared(), 5, OneShot(stream), clock=lambda: next(ticks))


# ------------------------------------------------------- a cut-off answer

class _Wire:
    def __init__(self, data):
        self.data = data

    def makefile(self, *_args):
        return io.BytesIO(self.data)


def wire_reply(body=b"", headers=("Content-Length: 500",), status="200 OK", method="GET"):
    """A real ``http.client.HTTPResponse`` read from these bytes and then a closed connection, as
    urllib hands one to ``fetch``. A scripted stream has no count of the bytes still to come."""
    head = "".join("%s\r\n" % line for line in ("HTTP/1.1 " + status,) + tuple(headers))
    response = HTTPResponse(_Wire(head.encode("latin-1") + b"\r\n" + body), method=method)
    response.begin()
    return response


@pytest.mark.parametrize("body, length, missing", [
    (b'{"token": "tok-Zq81', 500, 481),  # part of the body
    (b"", 500, 500),                     # the headers only
    (b"abc", 4, 1),                      # one byte short
])
def test_an_answer_shorter_than_its_content_length_is_a_closed_connection(body, length, missing):
    response = wire_reply(body, ["Content-Length: %d" % length])
    with pytest.raises(IncompleteRead) as caught:
        http.fetch(prepared(), 5, OneShot(response))
    assert response.isclosed()
    # Nothing of the answer travels with the error: it may hold a token no mask knows yet.
    assert (caught.value.partial, caught.value.expected) == (b"", missing)
    assert core.describe_error(caught.value) == "the connection was closed before the response was complete"
    assert retry.classify(caught.value) == "reset"


@pytest.mark.parametrize("body", [
    b"",                           # the headers only
    b"5\r\nab",                    # inside a chunk
    b"3\r\nabc\r\n",               # between two chunks
    b"3\r\nabc\r\n5",              # inside the size of the next one
])
def test_a_chunked_answer_without_its_end_is_a_closed_connection(body):
    response = wire_reply(body, ["Transfer-Encoding: chunked"])
    with pytest.raises(IncompleteRead) as caught:
        http.fetch(prepared(), 5, OneShot(response))
    assert response.isclosed() and retry.classify(caught.value) == "reset"


@pytest.mark.parametrize("length", ["9" * 5000, "0" * 5000 + "101"], ids=["nines", "zeros first"])
def test_a_declared_length_too_long_to_convert_is_over_the_cap(length):
    """int() refuses more than 4300 digits on Python 3.11 and later (and on patched older ones)."""
    with pytest.raises(core.ResponseTooLarge):
        http.fetch(prepared(), 5, OneShot(wire_reply(b"abc", ["Content-Length: " + length])), cap=100)


@pytest.mark.parametrize("answer, body", [
    (dict(body=b"ok", headers=["Content-Length: 2"]), b"ok"),
    (dict(body=b"", headers=["Content-Length: 0"]), b""),
    (dict(body=b"okay", headers=["Content-Length: 2"]), b"ok"),  # what was declared, as before
    (dict(body=b"until the close", headers=[]), b"until the close"),
    (dict(body=b"", headers=[]), b""),
    # A length that is no number declares nothing: there is nothing to hold the body to.
    (dict(body=b"abc", headers=["Content-Length: 500, 500"]), b"abc"),
    (dict(body=b"abc", headers=["Content-Length: -5"]), b"abc"),
    (dict(body=b"abc", headers=["Content-Length: \u00b2"]), b"abc"),  # a digit to isdigit(), not to int()
    (dict(body=b"abc", headers=["Content-Length: " + "0" * 5000 + "3"]), b"abc"),
    (dict(body=b"3\r\nabc\r\n0\r\n\r\n", headers=["Transfer-Encoding: chunked"]), b"abc"),
    # Chunked framing decides, whatever a Content-Length beside it says.
    (dict(body=b"3\r\nabc\r\n0\r\n\r\n", headers=["Transfer-Encoding: chunked", "Content-Length: 500"]),
     b"abc"),
    # Answers that have no body, whatever length they declare.
    (dict(method="HEAD"), b""),
    (dict(status="204 No Content"), b""),
    (dict(status="304 Not Modified"), b""),
])
def test_an_answer_that_is_not_short_of_a_declared_length_is_accepted(answer, body):
    assert http.fetch(prepared(), 5, OneShot(wire_reply(**answer))).body == body


# ------------------------------------------------------------- redirects

START = "https://a.example.test/x"


def test_a_redirect_to_https_on_the_same_host_keeps_the_headers():
    opener, scripted = opener_for({
        START: reply(302, b"", {"Location": "https://a.example.test/y"}),
        "https://a.example.test/y": reply(200, b"[1]"),
    })
    assert http.fetch(prepared(), 5, opener).body == b"[1]"
    assert scripted.seen[1].get_header("X-key") == "secret-key"


def test_a_relative_redirect_is_followed():
    opener, scripted = opener_for({
        START: reply(301, b"", {"Location": "/z"}),
        "https://a.example.test/z": reply(200, b"[2]"),
    })
    assert http.fetch(prepared(), 5, opener).body == b"[2]"


def test_a_redirect_to_another_host_drops_the_configured_headers():
    opener, scripted = opener_for({
        START: reply(302, b"", {"Location": "https://b.example.test/y"}),
        "https://b.example.test/y": reply(200, b"[3]"),
    })
    assert http.fetch(prepared(headers=[("X-Key", "secret-key"), ("User-Agent", "u")]), 5, opener).body == b"[3]"
    assert scripted.seen[1].get_header("X-key") is None
    assert scripted.seen[1].get_header("User-agent") is None


def test_a_redirect_to_another_port_drops_the_configured_headers():
    opener, scripted = opener_for({
        START: reply(302, b"", {"Location": "https://a.example.test:8443/y"}),
        "https://a.example.test:8443/y": reply(200, b"[3]"),
    })
    http.fetch(prepared(), 5, opener)
    assert scripted.seen[1].get_header("X-key") is None


@pytest.mark.parametrize("target", ["http://a.example.test/y", "ftp://a.example.test/y", "file:///etc/passwd",
                                    "https://user:pw@a.example.test/y"])
def test_a_redirect_to_anything_but_plain_https_is_refused(target):
    opener, scripted = opener_for({START: reply(302, b"", {"Location": target})})
    with pytest.raises((core.RedirectRefused, urllib.error.HTTPError)):
        http.fetch(prepared(), 5, opener)
    assert len(scripted.seen) == 1


@pytest.mark.parametrize("code", [307, 308])
@pytest.mark.parametrize("target", ["https://b.example.test/y", "https://a.example.test/y"])
def test_a_307_or_308_post_is_never_replayed(code, target):
    # urllib refuses to repeat a POST body for these codes; so does this module.
    opener, scripted = opener_for({START: reply(code, b"", {"Location": target})})
    with pytest.raises(core.RedirectRefused):
        http.fetch(prepared(method="POST", body=b"payload"), 5, opener)
    assert len(scripted.seen) == 1


def test_a_303_post_becomes_a_get_without_a_body():
    opener, scripted = opener_for({
        START: reply(303, b"", {"Location": "https://a.example.test/y"}),
        "https://a.example.test/y": reply(200, b"[]"),
    })
    http.fetch(prepared(method="POST", body=b"payload"), 5, opener)
    assert scripted.seen[1].get_method() == "GET" and scripted.seen[1].data is None


def test_a_redirect_loop_stops_after_the_limit():
    opener, scripted = opener_for({START: reply(302, b"", {"Location": START})})
    # Each hop needs a fresh reply: the scripted one is read once.
    scripted.script[START] = lambda req: reply(302, b"", {"Location": START})
    with pytest.raises(core.RedirectRefused):
        http.fetch(prepared(), 5, opener)
    assert len(scripted.seen) <= core.MAX_REDIRECTS + 1


def test_a_redirect_with_no_location_is_a_refused_redirect():
    opener, _ = opener_for({START: reply(302, b"")})
    with pytest.raises(core.RedirectRefused):
        http.fetch(prepared(), 5, opener)


@pytest.mark.parametrize("code", [300, 304, 305])
def test_a_3xx_that_is_not_a_redirect_is_reported_as_its_status(code):
    # A 304 is an answer (Not Modified), not a redirect that went wrong: the
    # log must say "HTTP 304", not blame a redirect target.
    opener, _ = opener_for({START: reply(code, b"")})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener)
    assert core.describe_error(info.value) == "the server answered HTTP %d" % code


# ------------------------------------------------- review findings (security)

class Endless:
    """A body that must never be read without a limit."""

    def __init__(self):
        self.read_sizes = []

    def read(self, n=-1):
        assert n is not None and n >= 0, "unbounded read of a redirect body"
        self.read_sizes.append(n)
        return b"x" * n

    def close(self):
        pass


def test_a_redirect_body_is_never_read_without_a_limit():
    endless = Endless()
    message = email.message.Message()
    message["Location"] = "https://a.example.test/y"
    redirect = urllib.response.addinfourl(endless, message, START, 302)
    redirect.msg = "scripted"
    opener, scripted = opener_for({START: redirect, "https://a.example.test/y": reply(200, b"[5]")})
    assert http.fetch(prepared(), 5, opener).body == b"[5]"
    assert endless.read_sizes and max(endless.read_sizes) <= 4096


def test_a_real_socket_that_trickles_is_stopped_by_the_deadline_is_quick(monkeypatch):
    """read(n) on a real response waits for n bytes, each arriving inside the
    socket timeout; the deadline must still fire."""
    import http.client as httpclient
    import socket
    import threading
    import time

    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def trickle():
        theirs.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nContent-Type: text/plain\r\n\r\n")
        while not stop.is_set():
            try:
                theirs.sendall(b"x")
            except OSError:
                return
            time.sleep(0.05)

    worker = threading.Thread(target=trickle, daemon=True)
    worker.start()
    ours.settimeout(5)
    response = httpclient.HTTPResponse(ours)
    response.begin()
    monkeypatch.setattr(http, "MAX_TOTAL_SECONDS", 1)
    started = time.monotonic()
    try:
        with pytest.raises(TimeoutError):
            http.fetch(prepared(), 5, OneShot(response))
        # A real wait of 1 s. The rest is room for a busy host; the trickle itself would take far longer.
        assert time.monotonic() - started < 10
    finally:
        stop.set()
        ours.close()
        theirs.close()


def test_fetch_returns_the_response_headers_in_order_including_repeats():
    opener, _ = opener_for({"https://a.example.test/x": reply(
        headers={"Content-Type": "application/json", "X-Next-Url": "/p2"})})
    response = http.fetch(prepared(), 5, opener)
    assert ("X-Next-Url", "/p2") in response.headers
    assert ("Content-Type", "application/json") in response.headers
    message = email.message.Message()
    message["Link"] = "<a>; rel=next"
    message["Link"] = "<b>; rel=prev"
    answer = urllib.response.addinfourl(io.BytesIO(b"[]"), message, "https://a.example.test/x", 200)
    answer.msg = "scripted"
    opener, _ = opener_for({"https://a.example.test/x": answer})
    links = [value for name, value in http.fetch(prepared(), 5, opener).headers if name == "Link"]
    assert links == ["<a>; rel=next", "<b>; rel=prev"]


# -------------------------------------------------------- authentication

def test_fetch_returns_the_response_headers():
    opener, _ = opener_for({"https://a.example.test/x": reply(200, b"[]", {"X-Auth-Token": "t-1234"})})
    response = http.fetch(prepared(), 5, opener)
    assert [(k.lower(), v) for k, v in response.headers] == [("x-auth-token", "t-1234")]


def test_the_url_check_names_the_setting_it_was_given():
    opener, scripted = opener_for({})
    with pytest.raises(core.SettingError) as info:
        http.fetch(prepared("http://a.example.test/x"), 5, opener, setting="login_url")
    assert info.value.setting == "login_url" and scripted.seen == []


def test_a_redirect_to_another_host_drops_the_authorization_header():
    start = "https://a.example.test/x"
    other = "https://b.example.test/y"
    opener, scripted = opener_for({start: reply(302, b"", {"Location": other}), other: reply(200, b"[1]")})
    http.fetch(prepared(start, headers=(("Authorization", "Bearer tok-1234"),)), 5, opener)
    assert scripted.seen[0].get_header("Authorization") == "Bearer tok-1234"
    assert scripted.seen[1].get_header("Authorization") is None


def test_a_sign_in_post_answered_307_is_refused_and_its_body_is_not_resent():
    start = "https://a.example.test/login"
    opener, scripted = opener_for({start: reply(307, b"", {"Location": "https://b.example.test/y"})})
    with pytest.raises(core.RedirectRefused):
        http.fetch(prepared(start, "POST", (), b"password=pw"), 5, opener, setting="login_url")
    assert len(scripted.seen) == 1


# ----------------------------------------------- the start of an error body

def status_error(code, body, **kwargs):
    opener, _ = opener_for({"https://a.example.test/x": reply(code, body)})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener, **kwargs)
    return info.value


def test_by_default_no_error_body_is_kept():
    assert status_error(400, b'{"error":"invalid_grant"}').body == b""


def test_error_cap_keeps_at_most_that_many_bytes_of_a_4xx_body():
    error = status_error(400, b"x" * 10000, error_cap=4096)
    assert error.body == b"x" * 4096 and "xxxx" not in str(error)
    assert status_error(401, b'{"error":"invalid_client"}', error_cap=4096).body == b'{"error":"invalid_client"}'


@pytest.mark.parametrize("code", [500, 503])
def test_error_cap_keeps_nothing_of_a_5xx_answer(code):
    assert status_error(code, b'{"error":"x"}', error_cap=4096).body == b""


def test_an_error_without_a_body_stream_still_gives_the_status():
    """On Python 3.9 an HTTPError built with fp=None raises KeyError from attribute probes."""
    message = email.message.Message()
    exc = urllib.error.HTTPError("https://a.example.test/x", 400, "bad", message, None)
    opener, _ = opener_for({"https://a.example.test/x": exc})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener, error_cap=4096)
    assert info.value.status == 400 and info.value.body == b""


def test_a_body_that_fails_to_read_does_not_lose_the_status():
    class Broken(io.BytesIO):
        def read(self, *args):
            raise OSError("reset")
    message = email.message.Message()
    exc = urllib.error.HTTPError("https://a.example.test/x", 400, "bad", message, Broken(b"x"))
    opener, _ = opener_for({"https://a.example.test/x": exc})
    with pytest.raises(core.HTTPStatusError) as info:
        http.fetch(prepared(), 5, opener, error_cap=4096)
    assert info.value.status == 400 and info.value.body == b""


def test_the_status_error_body_is_bytes_only():
    assert core.HTTPStatusError(400, (), "text").body == b""
    assert core.HTTPStatusError(400, (), b"ab").body == b"ab"
