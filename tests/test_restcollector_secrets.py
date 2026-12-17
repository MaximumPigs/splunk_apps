"""Unit tests of the storage/passwords reader (no Splunk).

The real vendored Splunk SDK runs; only its transport (the function that sends
one request and returns the answer) is scripted. So the entity parsing, the
404-to-KeyError mapping and the error classes are the SDK's own.
"""
import io
import os
import ssl
import sys

import pytest

LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "apps", "restcollector", "lib")
sys.path.insert(0, LIB)

import restcollector_auth_core as auth  # noqa: E402
import restcollector_secrets as secrets  # noqa: E402

ENTRY = (b'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:s="http://dev.splunk.com/ns/rest">'
         b'<entry><title>x</title><link href="/servicesNS/nobody/restcollector/storage/passwords/x" '
         b'rel="alternate"/><content type="text/xml"><s:dict>%s</s:dict></content></entry></feed>')
VALUE = ENTRY % b'<s:key name="clear_password">s3cret-value</s:key>'
URL = ("https://127.0.0.1:8089/servicesNS/nobody/restcollector/storage/passwords/"
       "restcollector_account_orders%3Aa%5C%3Ab.password%3A")


class Transport:
    """Records every request; answers with a status and body, or raises."""

    def __init__(self, status=200, body=VALUE, error=None):
        self.status, self.body, self.error = status, body, error
        self.requests = []
        self.bodies = []

    def __call__(self, url, message, **kwargs):
        self.requests.append((url, message))
        if self.error is not None:
            raise self.error
        body = io.BytesIO(self.body)
        self.bodies.append(body)
        return {"status": self.status, "reason": "x", "headers": [], "body": body}


def reader(transport, uri="https://127.0.0.1:8089"):
    return secrets.make_reader(uri, "sess-key-123", "orders", transport)


def headers(message):
    return {k.lower(): v for k, v in message["headers"]}


def test_it_reads_one_entry_by_its_escaped_name_with_the_session_key():
    transport = Transport()
    assert reader(transport)("a:b.password") == "s3cret-value"
    assert len(transport.requests) == 1
    url, message = transport.requests[0]
    assert url == URL
    assert message["method"] == "GET"
    assert headers(message)["authorization"] == "Splunk sess-key-123"


def test_a_name_cannot_leave_its_path_segment():
    transport = Transport()
    reader(transport)("../../x/y?z=1")
    url = transport.requests[0][0]
    assert url.endswith("/storage/passwords/restcollector_account_orders%3A..%2F..%2Fx%2Fy%3Fz%3D1%3A")
    assert "?" not in url
    transport = Transport()
    reader(transport)("a b")
    assert transport.requests[0][0].endswith("/restcollector_account_orders%3Aa%20b%3A")


def test_ipv6_loopback_is_bracketed_in_the_url():
    transport = Transport()
    reader(transport, "https://[::1]:8089")("a")
    assert transport.requests[0][0].startswith("https://[::1]:8089/servicesNS/nobody/restcollector/")


def test_a_missing_entry_is_none():
    assert reader(Transport(404, b"<response/>"))("a") is None


@pytest.mark.parametrize("status", [401, 403, 500])
def test_other_failures_carry_only_the_status(status):
    body = b"<response><messages><msg>with-secret-path</msg></messages></response>"
    with pytest.raises(auth.SecretStoreError) as info:
        reader(Transport(status, body))("a")
    error = info.value
    assert error.status == status
    assert "with-secret-path" not in error.safe_text and "with-secret-path" not in str(error)
    assert error.__cause__ is None and error.__suppress_context__


def test_a_redirect_answer_is_a_failure_not_followed_nor_read():
    transport = Transport(302, VALUE)
    with pytest.raises(auth.SecretStoreError) as info:
        reader(transport)("a")
    assert info.value.status == 302
    assert len(transport.requests) == 1
    assert transport.bodies[0].closed


@pytest.mark.parametrize("body", [
    b"not xml", b"{}", b"",
    b'<feed xmlns="http://www.w3.org/2005/Atom"/>',
    ENTRY % b"",  # an entry without clear_password is not "missing"
    VALUE.replace(b"<entry>", b"<entry>x</entry><entry>", 1),
    b"<response><entry/></response>",  # the SDK raises KeyError here, as for a 404
], ids=["not-xml", "json", "empty", "empty-feed", "no-clear-password", "two-entries", "not-a-feed"])
def test_a_malformed_answer_is_a_store_failure_with_no_text(body):
    with pytest.raises(auth.SecretStoreError) as info:
        reader(Transport(200, body))("a")
    assert info.value.status == 0


def test_a_broken_connection_is_a_store_failure_with_no_text():
    with pytest.raises(auth.SecretStoreError) as info:
        reader(Transport(error=OSError("boom with-secret-path")))("a")
    assert info.value.status == 0
    assert "boom" not in info.value.safe_text and "with-secret-path" not in info.value.safe_text
    assert info.value.__cause__ is None


@pytest.mark.parametrize("uri,key", [("http://127.0.0.1:8089", "k"), ("", "k"), (None, "k"),
                                     ("https://127.0.0.1:8089", ""), ("https://127.0.0.1:8089", None),
                                     ("https://127.0.0.1:notaport", "k"), ("https://127.0.0.1:0", "k")])
def test_it_refuses_a_server_that_is_not_https_or_a_missing_session(uri, key):
    with pytest.raises(auth.SecretStoreError) as info:
        secrets.make_reader(uri, key, "orders", Transport())
    assert info.value.status == 0


def test_only_a_loopback_address_skips_certificate_verification(monkeypatch):
    calls = []
    monkeypatch.setattr(secrets.binding, "handler", lambda **kw: calls.append(kw) or "handler")
    for host in ("127.0.0.1", "localhost", "::1"):
        secrets.make_transport(host)
        assert calls[-1]["verify"] is False and calls[-1]["timeout"] == 30
    secrets.make_transport("splunk.example.test")
    assert calls[-1]["verify"] is True and calls[-1]["timeout"] == 30
    context = calls[-1]["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_the_reader_builds_its_transport_with_make_transport(monkeypatch):
    hosts = []
    monkeypatch.setattr(secrets, "make_transport", lambda host: hosts.append(host) or Transport())
    assert secrets.make_reader("https://127.0.0.1:8089", "sess-key-123", "orders")("a") == "s3cret-value"
    assert hosts == ["127.0.0.1"]


def test_the_session_key_goes_to_splunkd_only_not_to_a_proxy(monkeypatch):
    """http.client reads no proxy from the environment and follows no redirect."""
    import splunklib.binding as binding
    connections = []

    class Connection:
        def __init__(self, host, port=None, **kwargs):
            connections.append((host, port))
            self.sock = type("S", (), {"settimeout": lambda self, t: None})()

        def request(self, method, path, body=None, headers=None):
            pass

        def getresponse(self):
            return type("R", (), {"status": 200, "reason": "OK", "getheaders": lambda s: [],
                                  "getheader": lambda s, n, default=None: default,
                                  "read": lambda s, *a: VALUE,
                                  "close": lambda s: None})()

        def close(self):
            pass

    monkeypatch.setenv("https_proxy", "http://proxy.example.test:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    monkeypatch.setattr(binding.client, "HTTPSConnection", Connection)
    assert secrets.make_reader("https://127.0.0.1:8089", "sess-key-123", "orders")("a") == "s3cret-value"
    assert connections == [("127.0.0.1", 8089)]


def test_each_account_reads_only_its_own_realm():
    first, second = Transport(), Transport()
    secrets.make_reader("https://127.0.0.1:8089", "k", "a", first)("password")
    secrets.make_reader("https://127.0.0.1:8089", "k", "ab", second)("password")
    assert first.requests[0][0].endswith("/restcollector_account_a%3Apassword%3A")
    assert second.requests[0][0].endswith("/restcollector_account_ab%3Apassword%3A")
