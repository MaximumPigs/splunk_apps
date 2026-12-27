# coding=utf-8
#
# Copyright 2026 MaximumPigs - https://github.com/maximumpigs
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License. You may obtain a copy of
# the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations under
# the License.

"""The one outbound call of the restcollector input, on the standard library.

HTTPS only and certificates always verified: there is no setting, argument or
environment variable that relaxes either. The opener is built by hand, without
``HTTPHandler`` (or the FTP and file handlers ``build_opener`` adds), so a
plain ``http://`` URL has no handler to reach even if a check were missed.

No splunklib import: the opener is injectable so unit tests script the
transport.
"""

import http.client
import math
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import namedtuple

from restcollector_core import (
    MAX_REDIRECTS,
    MAX_RESPONSE_BYTES,
    REDIRECT_CODES,
    HTTPStatusError,
    RedirectRefused,
    ResponseTooLarge,
    ResponseTooSlow,
    SettingError,
    check_https_url,
)

# The timeout bounds each connect and each wait for data; a server sending a
# byte at a time would otherwise hold a run for ever, so a whole request is
# also bounded: connecting, the TLS handshake, the headers, every redirect hop
# and the body share this one limit (``_Limit``).
MAX_TOTAL_SECONDS = 600
CHUNK = 64 * 1024

# headers: [(name, value)], kept for the paging types and sign-in steps that
# read one. Never logged.
Response = namedtuple("Response", ["status", "content_type", "body", "headers"], defaults=((),))


class _Limit(object):
    """The one time limit of a fetch, and the time each socket wait may take.

    urllib and http.client hold each wait (a connect, a read of the status line or of a header,
    a handshake) to the socket timeout on its own and start again on every redirect hop, so a
    server that sends its headers a byte at a time inside ``request_timeout`` could hold a
    request for as long as it liked. Each wait is therefore given ``request_timeout`` or what is
    left of the limit, whichever is shorter (``_timed``)."""

    def __init__(self, seconds, timeout, clock):
        self.seconds = seconds
        self._timeout = timeout if isinstance(timeout, (int, float)) and timeout > 0 else None
        self._clock = clock
        self._end = clock() + seconds

    def expired(self):
        return self._clock() > self._end

    def refused(self):
        return ResponseTooSlow(int(math.ceil(self.seconds)))

    def next_wait(self):
        """``(seconds, cut)``: the timeout of the next wait, and whether the limit cut it."""
        left = self._end - self._clock()
        if left <= 0:
            raise self.refused()
        if self._timeout is None or left < self._timeout:
            return left, True
        return self._timeout, False


# The limit of the fetch in progress on this thread. The sockets read it at each wait, so it
# reaches every connection urllib opens for the request, redirect hops and proxies included.
_active = threading.local()


def _timed(sock, call, *args):
    limit = getattr(_active, "limit", None)
    if limit is None:
        return call(*args)
    wait, cut = limit.next_wait()
    sock.settimeout(wait)
    try:
        return call(*args)
    except socket.timeout:  # TimeoutError from Python 3.10 on
        if cut:
            raise limit.refused()
        raise


class _TimedSocket(socket.socket):
    """The TCP socket of a request: connecting, a proxy's answer and plain sends."""

    def connect(self, address):
        return _timed(self, super(_TimedSocket, self).connect, address)

    def recv(self, *args):
        return _timed(self, super(_TimedSocket, self).recv, *args)

    def recv_into(self, *args):
        return _timed(self, super(_TimedSocket, self).recv_into, *args)

    def send(self, *args):
        return _timed(self, super(_TimedSocket, self).send, *args)

    def sendall(self, *args):
        # One timeout covers the whole of sendall since Python 3.5.
        return _timed(self, super(_TimedSocket, self).sendall, *args)


class _TimedSSLSocket(ssl.SSLSocket):
    """The TLS socket of a request. ``recv``, ``recv_into`` and ``sendall`` all come down to
    ``read`` and ``send``. The handshake is held to one socket timeout as a whole (CPython's
    ``do_handshake`` keeps one deadline across its waits), so it gets what is left too."""

    def do_handshake(self, *args):
        return _timed(self, super(_TimedSSLSocket, self).do_handshake, *args)

    def read(self, *args):
        return _timed(self, super(_TimedSSLSocket, self).read, *args)

    def send(self, *args):
        return _timed(self, super(_TimedSSLSocket, self).send, *args)


def _connect(address, timeout=None, source_address=None):
    """``socket.create_connection`` with ``_TimedSocket``: each address tried gets what is left."""
    host, port = address
    failure = None
    for family, kind, proto, _name, where in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        sock = _TimedSocket(family, kind, proto)
        try:
            if source_address:
                sock.bind(source_address)
            sock.connect(where)
            return sock
        except ResponseTooSlow:
            sock.close()
            raise
        except OSError as exc:
            sock.close()
            failure = exc
    if failure is None:
        failure = OSError("getaddrinfo returned no address")
    raise failure


class _TimedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        http.client.HTTPSConnection.__init__(self, *args, **kwargs)
        # The hook http.client itself offers for this (it is set in __init__ on 3.9 to 3.13).
        self._create_connection = _connect


class _TimedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_TimedHTTPSConnection, req, context=self._context)


def make_context():
    """The TLS context: verified certificates and host names, TLS 1.2 or newer."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # Defence in depth: create_default_context already does this.
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _origin(url):
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").lower(), parts.port or 443


class _BoundedBody(object):
    """Stands in for the redirect response urllib reads before it follows.

    urllib calls ``fp.read()`` with no limit on a 3xx body, so a server could
    send an endless one and bypass the response cap. Only the first few KiB
    are read (one ``read1``, so it waits for no more than one socket timeout)
    and ``close`` drops the connection with the rest unread."""

    def __init__(self, fp):
        self._fp = fp

    def read(self, *_args):
        reader = getattr(self._fp, "read1", None) or self._fp.read
        return reader(4096)

    def close(self):
        self._fp.close()


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follows redirects to ``https://`` only, and never carries the
    configured headers (which may hold an API key) to another host or port.
    urllib's own handler forwards every header to whatever it is redirected
    to. A request body cannot follow either: urllib turns a 301/302/303 POST
    into a body-less GET and refuses a 307/308 POST, which this module reports
    as a refused redirect."""

    max_redirections = MAX_REDIRECTS

    def http_error_301(self, req, fp, code, msg, headers):
        return urllib.request.HTTPRedirectHandler.http_error_302(
            self, req, _BoundedBody(fp), code, msg, headers)

    http_error_302 = http_error_303 = http_error_307 = http_error_308 = http_error_301

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            check_https_url(newurl, "redirect")
        except SettingError:
            raise RedirectRefused()
        new = urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        if _origin(req.full_url) != _origin(newurl):
            new.headers.clear()
            new.unredirected_hdrs.clear()
        return new


def make_opener(context=None):
    """An opener with no plain-HTTP handler, whose connections keep to the limit of the fetch
    that uses them."""
    context = context or make_context()
    # The documented way to have wrap_socket return a subclass.
    context.sslsocket_class = _TimedSSLSocket
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        _TimedHTTPSHandler(context=context),
        urllib.request.HTTPDefaultErrorHandler(),
        SafeRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _seconds(max_seconds):
    # Read at call time: a test lowers the module's limit.
    return MAX_TOTAL_SECONDS if max_seconds is None else max_seconds


def _over(declared, cap):
    """Whether a Content-Length, any text a server likes to send, is a number above ``cap``."""
    if not (declared.isascii() and declared.isdigit()):
        return False
    digits = declared.lstrip("0")
    # Counted first: int() raises ValueError on more than 4300 digits.
    return len(digits) > len(str(cap)) or int(digits or "0") > cap


def _read_capped(resp, cap, clock, max_seconds=None, limit=None):
    length = resp.headers.get("Content-Length") if resp.headers is not None else None
    if length and _over(length.strip(), cap):
        raise ResponseTooLarge()
    limit = limit or _Limit(_seconds(max_seconds), None, clock)
    chunks = []
    total = 0
    # read1 returns what has arrived; read(n) would wait for n bytes, each
    # arriving inside the socket timeout, and the deadline below would never
    # get a turn.
    reader = getattr(resp, "read1", None) or resp.read
    while True:
        chunk = reader(CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > cap:
            raise ResponseTooLarge()
        chunks.append(chunk)
        # Also for a response whose reads are not on a socket of this module.
        if limit.expired():
            raise limit.refused()
    # A body that stops short of its Content-Length just ends here, as a complete one does (a cut
    # chunked body raises on its own). http.client counts down the bytes still promised: None when
    # no length was declared, 0 when all arrived or no body belongs to the answer (HEAD, 204, 304).
    missing = getattr(resp, "length", None)
    if missing:
        # The same error as a cut chunked body, so it is retried and described the same way.
        # Nothing of the part that arrived goes with it: it may hold a token no mask knows yet.
        raise http.client.IncompleteRead(b"", missing)
    return b"".join(chunks)


def _pairs(headers):
    """The (name, value) pairs of an error's headers, whatever type holds them."""
    items = getattr(headers, "items", None)
    return list(items()) if items else []


def _error_body(exc, limit):
    """At most ``limit`` bytes of an error answer's body, or ``b""``. Whatever
    goes wrong reading it is not worth losing the status over: an
    ``HTTPError`` built without a body behaves differently on 3.9 and 3.13."""
    try:
        reader = getattr(exc, "read", None)
        data = reader(limit) if reader else b""
        return data if isinstance(data, bytes) else b""
    except Exception:  # noqa: BLE001 - the status is what matters
        return b""


def fetch(prepared, timeout, opener=None, cap=MAX_RESPONSE_BYTES, clock=time.monotonic,
          setting="collect_url", error_cap=0, max_seconds=None):
    """Send one prepared request; return ``Response`` for a 2xx answer.

    Any other outcome raises: ``HTTPStatusError`` (the body is discarded, never
    logged; the first ``error_cap`` bytes of a 4xx body are kept on it when the
    caller asks, for an API whose error code says what to fix), ``RedirectRefused``, ``ResponseTooLarge``, or the transport's
    own exception, which the caller describes with ``describe_error``.

    ``max_seconds`` bounds the whole request, from connecting to the last byte of the body and across
    every redirect hop (``ResponseTooSlow`` when it is used up): a run keeps ``MAX_TOTAL_SECONDS``, a
    test run passes the time it has left. Only looking up the host name is not held to it.
    """
    # The last line of defence before bytes leave: the URL is re-checked here.
    check_https_url(prepared.url, setting)
    request = urllib.request.Request(prepared.url, data=prepared.body, method=prepared.method)
    for name, value in prepared.headers:
        request.add_header(name, value)
    opener = opener or make_opener()
    limit = _Limit(_seconds(max_seconds), timeout, clock)
    previous = getattr(_active, "limit", None)
    _active.limit = limit
    try:
        return _fetch(opener, request, timeout, cap, error_cap, limit)
    finally:
        _active.limit = previous


def _fetch(opener, request, timeout, cap, error_cap, limit):
    try:
        resp = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = _error_body(exc, error_cap) if error_cap > 0 and 400 <= status < 500 else b""
        try:
            exc.close()
        except Exception:  # noqa: BLE001 - 3.9 raises KeyError closing an HTTPError built without a body
            pass
        if status in REDIRECT_CODES:
            raise RedirectRefused()
        raise HTTPStatusError(status, _pairs(exc.headers), body)
    try:
        status = getattr(resp, "status", None) or resp.getcode()
        body = _read_capped(resp, cap, None, limit=limit)
        content_type = resp.headers.get("Content-Type") if resp.headers is not None else None
        headers = list(resp.headers.items()) if resp.headers is not None else []
    finally:
        resp.close()
    return Response(status, content_type, body, headers)
