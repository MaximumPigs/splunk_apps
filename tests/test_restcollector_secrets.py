"""Unit tests of the storage/passwords reader with a scripted opener (no Splunk)."""
import io
import json
import urllib.error

import pytest

import restcollector_auth_core as auth
import restcollector_secrets as secrets


class Opener:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return io.BytesIO(self.answer)


def reader(answer):
    opener = Opener(answer)
    return secrets.make_reader("https://127.0.0.1:8089", "sess-key-123", opener), opener


def test_it_reads_one_entry_by_its_escaped_name_with_the_session_key():
    body = json.dumps({"entry": [{"content": {"clear_password": "s3cret-value"}}]}).encode()
    read, opener = reader(body)
    assert read("a:b.password") == "s3cret-value"
    request = opener.requests[0]
    assert request.full_url == ("https://127.0.0.1:8089/servicesNS/nobody/restcollector/"
                                "storage/passwords/restcollector%3Aa%5C%3Ab.password%3A?output_mode=json")
    assert request.get_header("Authorization") == "Splunk sess-key-123"


def test_a_name_cannot_leave_its_path_segment():
    read, opener = reader(b"{}")
    with pytest.raises(auth.SecretStoreError):
        read("../../x/y?z=1")
    assert "/storage/passwords/restcollector%3A..%2F..%2Fx%2Fy%3Fz%3D1%3A?" in opener.requests[0].full_url


def test_a_missing_entry_is_none_and_other_failures_carry_only_the_status():
    url = "https://127.0.0.1:8089/x/with-secret-path"
    read, _ = reader(urllib.error.HTTPError(url, 404, "nf", {}, None))
    assert read("a") is None
    read, _ = reader(urllib.error.HTTPError(url, 403, "denied", {}, None))
    with pytest.raises(auth.SecretStoreError) as info:
        read("a")
    assert info.value.status == 403 and "with-secret-path" not in info.value.safe_text
    for answer in (b"not json", b'{"entry":[]}', OSError("boom with-secret-path")):
        read, _ = reader(answer)
        with pytest.raises(auth.SecretStoreError) as info:
            read("a")
        assert "boom" not in info.value.safe_text and info.value.status == 0


@pytest.mark.parametrize("uri,key", [("http://127.0.0.1:8089", "k"), ("", "k"), (None, "k"),
                                     ("https://127.0.0.1:8089", ""), ("https://127.0.0.1:8089", None)])
def test_it_refuses_a_server_that_is_not_https_or_a_missing_session(uri, key):
    with pytest.raises(auth.SecretStoreError):
        secrets.make_reader(uri, key)


def test_only_a_loopback_address_skips_certificate_verification():
    import ssl
    assert secrets._context("127.0.0.1").verify_mode == ssl.CERT_NONE
    other = secrets._context("splunk.example.test")
    assert other.verify_mode == ssl.CERT_REQUIRED and other.check_hostname


def test_the_opener_uses_no_proxy_and_follows_no_redirect(monkeypatch):
    """The session key goes to splunkd only: not to an https_proxy from the
    environment, and not on to wherever a 3xx answer points."""
    import urllib.request
    monkeypatch.setenv("https_proxy", "http://proxy.example.test:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:3128")
    opener = secrets.make_opener("127.0.0.1")
    proxies = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
    # An empty ProxyHandler registers nothing, so none is installed at all.
    assert all(h.proxies == {} for h in proxies)
    assert not any(isinstance(h, urllib.request.HTTPRedirectHandler) for h in opener.handlers)
    assert not any(isinstance(h, urllib.request.HTTPHandler) for h in opener.handlers)


def test_the_reader_builds_its_opener_with_make_opener(monkeypatch):
    hosts = []
    body = json.dumps({"entry": [{"content": {"clear_password": "v-1234"}}]}).encode()
    monkeypatch.setattr(secrets, "make_opener", lambda host: hosts.append(host) or Opener(body))
    read = secrets.make_reader("https://127.0.0.1:8089", "sess-key-123")
    assert read("a") == "v-1234" and hosts == ["127.0.0.1"]


def test_a_redirect_answer_is_a_failure_not_followed():
    url = "https://127.0.0.1:8089/x"
    read, opener = reader(urllib.error.HTTPError(url, 302, "Found",
                                                 {"Location": "https://elsewhere.test/"}, None))
    with pytest.raises(auth.SecretStoreError) as info:
        read("a")
    assert info.value.status == 302 and len(opener.requests) == 1
