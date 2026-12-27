"""The one time limit of a request, against a real local TLS server that answers slowly.

Each wait of a request (connecting, the handshake, a header line, a redirect hop) is held to the
request's timeout on its own by urllib, so a server that sends a little inside every timeout could
hold a run, or a 25-second test run, for as long as it liked. These tests send through the app's
real opener (its TLS context, with a test CA added) and show that the request as a whole stops at
its limit, and that a server inside it is still answered as before.
"""
import shutil
import socket
import ssl
import subprocess
import threading
import time

import pytest

import restcollector_core as core
import restcollector_http as http

TIMEOUT = 15  # request_timeout: longer than STOPPED_BY, so a wait the limit did not cut short shows
LIMIT = 1.0  # the whole request
# These tests wait by the clock, so the timed ones end in _is_quick: they then run after the suite's
# other tests, not beside them. Other items' suites still share the CPUs, hence the room.
ROOM = 5
# A request the limit stops ends close to it; the slow servers below would take far longer. It is
# also the limit of the requests that are meant to be answered.
STOPPED_BY = LIMIT + ROOM


def _openssl(*args, cwd):
    if shutil.which("openssl") is None:
        pytest.fail("these tests need the openssl command to make a test certificate")
    done = subprocess.run(("openssl",) + args, cwd=str(cwd), capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    """A test CA and a certificate for 127.0.0.1 signed by it, made for this run only."""
    folder = tmp_path_factory.mktemp("pki")
    (folder / "leaf.ext").write_text(
        "basicConstraints = critical, CA:FALSE\n"
        "keyUsage = critical, digitalSignature\n"
        "extendedKeyUsage = serverAuth\n"
        "subjectAltName = IP:127.0.0.1\n"
        "subjectKeyIdentifier = hash\n"
        "authorityKeyIdentifier = keyid\n")
    _openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", "ca.key", "-out", "ca.pem", "-days", "2", "-subj", "/CN=restcollector test CA",
             "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=folder)
    _openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=127.0.0.1", cwd=folder)
    _openssl("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
             "-out", "leaf.pem", "-days", "2", "-extfile", "leaf.ext", cwd=folder)
    return folder


def client_opener(pki):
    """The app's own opener: its context (verified, TLS 1.2+) trusting the test CA as well."""
    context = http.make_context()
    context.load_verify_locations(str(pki / "ca.pem"))
    return http.make_opener(context)


def server_context(pki):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(pki / "leaf.pem"), str(pki / "leaf.key"))
    return context


class Server:
    """Accepts on 127.0.0.1 and hands each connection to ``serve(conn, number)`` in a thread."""

    def __init__(self, serve):
        self.serve = serve
        self.stop = threading.Event()
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.listener.settimeout(0.2)
        self.port = self.listener.getsockname()[1]
        self.connections = 0
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def url(self, path="/x"):
        return "https://127.0.0.1:%d%s" % (self.port, path)

    def _accept(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._run, args=(conn, self.connections), daemon=True).start()

    def _run(self, conn, number):
        try:
            conn.settimeout(10)
            self.serve(conn, number)
        except (OSError, ValueError):
            pass  # the client gave up: that is what most of these tests want
        finally:
            conn.close()

    def pause(self, seconds):
        """Sleep, but end at once when the test is over."""
        return not self.stop.wait(seconds)

    def close(self):
        self.stop.set()
        self.listener.close()
        self.thread.join(5)


@pytest.fixture
def serve():
    servers = []

    def start(handler):
        server = Server(handler)
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.close()


def read_request(tls):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = tls.recv(4096)
        if not chunk:
            raise OSError("closed")
        data += chunk
    return data


def request(url):
    return core.PreparedRequest("GET", url, [("X-Key", "secret-key")], None)


def timed_fetch(url, opener, max_seconds=LIMIT):
    started = time.monotonic()
    try:
        return http.fetch(request(url), TIMEOUT, opener, max_seconds=max_seconds), None, \
            time.monotonic() - started
    except Exception as exc:  # noqa: BLE001 - the test looks at what came out
        return None, exc, time.monotonic() - started


def unwrap(exc):
    while getattr(exc, "reason", None) is not None and isinstance(exc.reason, BaseException):
        exc = exc.reason
    return exc


def test_a_server_inside_the_limit_is_answered(pki, serve):
    context = server_context(pki)

    def answer(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 3\r\n"
                    b"Connection: close\r\n\r\n[1]")

    server = serve(answer)
    response, failure, _ = timed_fetch(server.url(), client_opener(pki), max_seconds=STOPPED_BY)
    assert failure is None
    assert (response.status, response.content_type, response.body) == (200, "application/json", b"[1]")


def test_the_certificate_is_still_verified(pki, serve):
    """The test CA is what lets the other tests through: without it the same server is refused."""
    context = server_context(pki)

    def answer(conn, _number):
        context.wrap_socket(conn, server_side=True)

    server = serve(answer)
    _, failure, _ = timed_fetch(server.url(), http.make_opener(), max_seconds=STOPPED_BY)
    assert isinstance(unwrap(failure), ssl.SSLCertVerificationError)
    # Trusted CA, wrong name: the certificate is for 127.0.0.1 only.
    _, failure, _ = timed_fetch("https://localhost:%d/x" % server.port, client_opener(pki),
                                max_seconds=STOPPED_BY)
    assert isinstance(unwrap(failure), ssl.SSLCertVerificationError), repr(failure)
    assert "hostname" in str(unwrap(failure)).lower() or "ip address" in str(unwrap(failure)).lower()


def test_headers_sent_a_byte_at_a_time_are_stopped_at_the_limit_is_quick(pki, serve):
    """The finding's reproduction: each byte arrives well inside the timeout, and the header
    line would take minutes."""
    context = server_context(pki)

    def trickle(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        while server.pause(0.05):
            tls.sendall(b"a")

    server = serve(trickle)
    _, failure, took = timed_fetch(server.url(), client_opener(pki))
    assert isinstance(failure, core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY
    assert core.describe_error(failure) == (
        "the server did not send its whole response within 1 seconds, the limit for one request "
        "and its redirects")


def test_a_status_line_sent_a_byte_at_a_time_is_stopped_at_the_limit_is_quick(pki, serve):
    context = server_context(pki)

    def trickle(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        for byte in b"HTTP/1.1 200 OK" + b" " * 100000:
            if not server.pause(0.05):
                return
            tls.sendall(bytes([byte]))

    server = serve(trickle)
    _, failure, took = timed_fetch(server.url(), client_opener(pki))
    assert isinstance(unwrap(failure), core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY


def test_a_slow_handshake_is_stopped_at_the_limit_is_quick(pki, serve):
    """The server's half of the handshake arrives in small pieces, each inside the timeout, over
    about 12 seconds in all."""
    context = server_context(pki)

    def slow_handshake(conn, _number):
        incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        tls = context.wrap_bio(incoming, outgoing, server_side=True)
        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                pending = outgoing.read()
                pieces = max(len(pending) // 40, 1)
                for start in range(0, len(pending), pieces):
                    if not server.pause(0.3):
                        return
                    conn.sendall(pending[start:start + pieces])
                data = conn.recv(65536)
                if not data:
                    return
                incoming.write(data)
        conn.sendall(outgoing.read())
        server.pause(20)

    server = serve(slow_handshake)
    _, failure, took = timed_fetch(server.url(), client_opener(pki))
    assert isinstance(unwrap(failure), core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY


def test_redirect_hops_share_the_one_limit_is_quick(pki, serve):
    """Each hop answers whole in 1.6 s, a new connection each time: with a limit per hop, six of
    them would take 9.6 s and end in a refused redirect."""
    context = server_context(pki)

    def hop(conn, number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        if not server.pause(1.6):
            return
        tls.sendall(("HTTP/1.1 302 Found\r\nLocation: /hop%d\r\nContent-Length: 0\r\n"
                     "Connection: close\r\n\r\n" % number).encode("ascii"))

    server = serve(hop)
    _, failure, took = timed_fetch(server.url(), client_opener(pki), max_seconds=3)
    assert isinstance(unwrap(failure), core.ResponseTooSlow), repr(failure)
    assert took < 3 + ROOM
    assert 1 < server.connections <= 3


def test_a_redirect_hop_inside_the_limit_is_followed(pki, serve):
    context = server_context(pki)

    def hop(conn, number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        if number == 1:
            tls.sendall(b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n"
                        b"Connection: close\r\n\r\n")
        else:
            tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    server = serve(hop)
    response, failure, _ = timed_fetch(server.url(), client_opener(pki), max_seconds=STOPPED_BY)
    assert failure is None and response.body == b"ok"
    assert server.connections == 2


def test_a_proxy_that_answers_connect_a_byte_at_a_time_is_stopped_at_the_limit_is_quick(pki, serve, monkeypatch):
    """With https_proxy set (the opener honours it), the proxy's answer to CONNECT is read on the
    plain socket before TLS starts: that socket keeps to the limit too."""
    def trickle(conn, _number):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        assert data.startswith(b"CONNECT ")
        conn.sendall(b"HTTP/1.1 200 Connection established\r\nX-Slow: ")
        while proxy.pause(0.05):
            conn.sendall(b"a")

    proxy = serve(trickle)
    for name in ("no_proxy", "NO_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:%d" % proxy.port)
    _, failure, took = timed_fetch("https://127.0.0.1:9/x", client_opener(pki))
    assert proxy.connections == 1
    assert isinstance(unwrap(failure), core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY


def test_a_body_sent_a_byte_at_a_time_is_stopped_at_the_limit_is_quick(pki, serve):
    context = server_context(pki)

    def trickle(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
        while server.pause(0.05):
            tls.sendall(b"x")

    server = serve(trickle)
    _, failure, took = timed_fetch(server.url(), client_opener(pki))
    assert isinstance(failure, core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY


def test_one_wait_longer_than_request_timeout_is_still_a_timeout_is_quick(pki, serve):
    """When request_timeout ends a wait before the limit does, the message still names it."""
    context = server_context(pki)

    def silent(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        server.pause(30)

    server = serve(silent)
    started = time.monotonic()
    with pytest.raises(Exception) as caught:
        http.fetch(request(server.url()), 0.5, client_opener(pki), max_seconds=20)
    assert time.monotonic() - started < 10
    assert not isinstance(caught.value, core.ResponseTooSlow)
    assert core.describe_error(caught.value) == "the server did not answer in time (see request_timeout)"


def test_a_wait_the_limit_cut_short_is_the_limit_not_request_timeout_is_quick(pki, serve):
    """A silent server and less of the limit left than request_timeout: the wait ends with the
    limit, and says so rather than sending the person to request_timeout."""
    context = server_context(pki)

    def silent(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        server.pause(20)

    server = serve(silent)
    _, failure, took = timed_fetch(server.url(), client_opener(pki))
    assert isinstance(unwrap(failure), core.ResponseTooSlow), repr(failure)
    assert took < STOPPED_BY


def test_an_answer_the_server_cuts_off_is_not_taken_as_whole(pki, serve):
    """Over TLS through the app's own opener: the connection closes after 16 of the 500 bytes."""
    context = server_context(pki)

    def cut(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 500\r\n\r\n"
                    b"0123456789abcdef")
        tls.close()

    server = serve(cut)
    response, failure, _ = timed_fetch(server.url(), client_opener(pki), max_seconds=STOPPED_BY)
    assert response is None, response
    assert core.describe_error(failure) == "the connection was closed before the response was complete"


def test_the_limit_is_left_behind_when_the_fetch_ends(pki, serve):
    """A later fetch, or a socket used outside a fetch, is not held to an earlier fetch's limit."""
    context = server_context(pki)

    def answer(conn, _number):
        tls = context.wrap_socket(conn, server_side=True)
        read_request(tls)
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    server = serve(answer)
    opener = client_opener(pki)
    # A clock the test moves: the first limit can run out without a wait, and neither request has to
    # be answered fast.
    now = [1000.0]

    def fetched():
        return http.fetch(request(server.url()), TIMEOUT, opener, clock=lambda: now[0], max_seconds=STOPPED_BY)

    assert fetched().body == b"ok"
    assert getattr(http._active, "limit", None) is None
    now[0] += STOPPED_BY + 1
    assert fetched().body == b"ok"


def test_a_limit_used_up_before_a_wait_refuses_it():
    ticks = iter([0, 5])
    limit = http._Limit(1, 30, lambda: next(ticks))
    with pytest.raises(core.ResponseTooSlow):
        limit.next_wait()


@pytest.mark.parametrize("timeout, left, expected", [
    (30, 600, (30, False)), (30, 10, (10, True)), (None, 7, (7, True)), (0, 7, (7, True)),
    (-1, 7, (7, True)), (float("nan"), 7, (7, True)),
])
def test_each_wait_is_the_timeout_or_what_is_left(timeout, left, expected):
    limit = http._Limit(left, timeout, lambda: 0)
    assert limit.next_wait() == expected


def test_the_retry_policy_still_treats_a_used_up_limit_as_a_timeout():
    import restcollector_retrycore as retry

    assert retry.classify(core.ResponseTooSlow(600)) == "timeout"
    assert retry.classify(__import__("urllib.error").error.URLError(core.ResponseTooSlow(600))) == "timeout"
