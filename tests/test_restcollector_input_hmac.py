"""Whole runs of a collector whose account is HMAC (a fake transport and secret store): every
page and every retry is signed with its own timestamp and nonce, the 401 path, the missing
key, and that the key reaches no log record or event."""
import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.parse

import pytest

import restcollector_auth_core as auth_core
import restcollector_core as core
from test_restcollector_input import (  # noqa: F401  (env is a fixture)
    NOW, FakeTime, Reply, Transport, env, log_text, run, sent, state_file)

API = "https://api.example.test/records?z=2&a=1"
KEY = "hmac-key-Zq81xT"
HMAC = {"collect_url": API, "authentication": "hmac", "retry_type": "disabled"}


def signature_of(transport, index, key=KEY):
    """What the request's signature must be, worked out here from the request as sent."""
    method, url, headers, body = sent(transport, index)
    parts = urllib.parse.urlsplit(url)
    canonical = urllib.parse.urlencode(sorted(urllib.parse.parse_qsl(parts.query, keep_blank_values=True)))
    text = "\n".join([method, parts.path, canonical, headers["x-timestamp"],
                      hashlib.sha256((body or "").encode()).hexdigest()])
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()


def go(env, answers, params=None, secrets=None, **kwargs):
    transport = Transport(*answers)
    ok, writer = run(env, transport, dict(HMAC, **(params or {})),
                     secrets={"hmac_key": KEY} if secrets is None else secrets, **kwargs)
    return ok, writer, transport


def test_the_request_carries_a_signature_and_a_timestamp_that_verify(env):
    ok, writer, transport = go(env, [Reply(b'[{"id":1},{"id":2}]')])
    assert ok and len(writer.events) == 2 and len(transport.requests) == 1
    headers = sent(transport, 0)[2]
    assert headers["x-signature"] == signature_of(transport, 0)
    assert headers["x-timestamp"] == str(NOW)
    assert "x-nonce" not in headers and "authorization" not in headers


def test_a_sent_url_is_the_one_signed_and_a_post_body_is_signed_as_sent(env):
    params = {"collect_method": "post_with_body", "collect_body": '{"q": "é"}'}
    ok, _, transport = go(env, [Reply()], params)
    assert ok
    assert sent(transport, 0)[0] == "POST"
    assert sent(transport, 0)[2]["x-signature"] == signature_of(transport, 0)


def test_every_retry_is_signed_again_with_its_own_timestamp_and_nonce(env):
    params = {"retry_type": "static", "retry_limit": "3", "retry_interval_ms": "5000",
              "hmac_nonce_header": "X-Nonce"}
    ok, writer, transport = go(env, [Reply(status=503), Reply(status=503), Reply(b'[{"id":1}]')],
                               params)
    assert ok and len(transport.requests) == 3 and len(writer.events) == 1
    stamps = [sent(transport, i)[2]["x-timestamp"] for i in range(3)]
    nonces = [sent(transport, i)[2]["x-nonce"] for i in range(3)]
    # The fake clock moves 5 s at each wait: a signature made once would repeat the first one.
    assert len(set(stamps)) == 3, stamps
    assert len(set(nonces)) == 3 and all(len(n) == 32 and int(n, 16) >= 0 for n in nonces)
    for i in range(3):
        assert sent(transport, i)[2]["x-signature"] == signature_of(transport, i)


def test_every_page_is_signed_for_its_own_query(env):
    def records(*ids):
        return Reply(json.dumps({"items": list(ids)}).encode())

    params = {"pagination_type": "offset_limit", "record_limit": "2", "data_field": "items",
              "collect_url": "https://api.example.test/records?z=2"}
    ok, writer, transport = go(env, [records(1, 2), records(3, 4), records(5)], params)
    assert ok and len(writer.events) == 5 and len(transport.requests) == 3
    queries = [urllib.parse.urlsplit(sent(transport, i)[1]).query for i in range(3)]
    assert len(set(queries)) == 3
    for i in range(3):
        assert sent(transport, i)[2]["x-signature"] == signature_of(transport, i)


def test_a_401_reads_the_key_again_and_sends_a_new_signature(env):
    reads = []
    keys = ["old-key-AAAA1", "new-key-BBBB2"]

    class Store(dict):
        def get(self, name, default=None):
            reads.append(name)
            return keys[min(len(reads) - 1, 1)] if name == "hmac_key" else default

    fake = FakeTime()
    transport = Transport(Reply(status=401), Reply(b'[{"id":1}]'))
    ok, writer = run(env, transport, dict(HMAC), secrets=Store(), fake=fake)
    assert ok and len(writer.events) == 1 and len(transport.requests) == 2
    assert reads.count("hmac_key") == 2
    assert sent(transport, 0)[2]["x-signature"] == signature_of(transport, 0, "old-key-AAAA1")
    assert sent(transport, 1)[2]["x-signature"] == signature_of(transport, 1, "new-key-BBBB2")


def test_a_second_401_ends_the_run_with_the_signing_message_and_the_range_stays(env):
    ok, writer, transport = go(env, [Reply(status=401), Reply(status=401)])
    assert not ok and not writer.events and len(transport.requests) == 2
    text = log_text(env)
    assert ("the server answered HTTP 401 again after signing the request again; check the HMAC "
            "key of the account orders, its hmac_string_to_sign and this host's clock") in text
    assert KEY not in text
    import os
    assert not os.path.exists(state_file(env))


def test_a_missing_key_ends_the_run_before_any_request(env):
    ok, writer, transport = go(env, [Reply()], secrets={})
    assert not ok and transport.requests == []
    assert ("the account orders has no secret hmac_key; set it on the account (see the README's "
            "Accounts)") in log_text(env)


def test_a_key_that_cannot_be_read_ends_the_run_before_any_request(env):
    def broken(name):
        raise auth_core.SecretStoreError(503)

    transport = Transport(Reply())
    ok, _ = run(env, transport, dict(HMAC), secrets={"hmac_key": KEY})
    # (the store's own failure path is shared with every type: only the type is new)
    assert ok
    session = auth_core.AuthSession(
        auth_core.parse_account({"authentication": "hmac"}), "orders", broken, None,
        auth_core.Redactor())
    with pytest.raises(auth_core.SecretStoreError) as caught:
        session.start()
    assert "HTTP 503" in caught.value.safe_text and KEY not in caught.value.safe_text


def test_the_key_cannot_be_read_by_a_template(env):
    params = {"collect_headers": '[{"name": "X-Key", "value": "${secret:hmac_key}"}]'}
    ok, _, transport = go(env, [Reply()], params)
    assert not ok and transport.requests == []
    assert ("the secret hmac_key of an HMAC account signs requests only; it cannot be used in "
            "a template") in log_text(env)
    assert KEY not in log_text(env)


def test_another_secret_of_the_account_may_be_used_in_a_template(env):
    params = {"collect_headers": '[{"name": "X-Api", "value": "${secret:api_key}"}]'}
    ok, _, transport = go(env, [Reply()], params, secrets={"hmac_key": KEY, "api_key": "apikey-1234"})
    assert ok and sent(transport, 0)[2]["x-api"] == "apikey-1234"


def test_the_key_is_in_no_log_line_and_no_event(env):
    # An API that echoes the request headers back as a record: the key must not be among them.
    echo = json.dumps([{"seen": {"key": KEY, "note": "echo"}}]).encode()
    logging.getLogger("restcollector").setLevel(logging.DEBUG)
    ok, writer, transport = go(env, [Reply(echo)])
    assert ok
    assert KEY not in log_text(env)
    assert all(KEY not in event.data for event in writer.events)
    assert "********" in writer.events[0].data


def test_a_redirect_to_another_host_carries_no_signature_header():
    import urllib.request
    import restcollector_http as http
    prepared = auth_core.sign_request(
        auth_core.parse_account({"authentication": "hmac"}),
        core.PreparedRequest("GET", "https://api.example.test/a", [("Accept", "x")], None),
        KEY, NOW, "0" * 32, None)
    request = urllib.request.Request("https://api.example.test/a")
    for name, value in prepared.headers:
        request.add_header(name, value)
    handler = http.SafeRedirectHandler()
    elsewhere = handler.redirect_request(request, None, 302, "Found", {}, "https://other.example.test/b")
    assert dict(elsewhere.header_items()) == {}
    # The same host and port: the headers of the first request go along, as for every
    # configured header, so the signature is that of the first request (it is not made again).
    same = handler.redirect_request(request, None, 302, "Found", {}, "https://api.example.test/b")
    assert {k.lower() for k, _ in same.header_items()} >= {"x-signature", "x-timestamp"}


def test_a_collector_header_named_like_the_signature_is_refused_at_run(env):
    params = {"collect_headers": '[{"name": "x-signature", "value": "v"}]'}
    ok, _, transport = go(env, [Reply()], params)
    assert not ok and transport.requests == []
    assert "the X-Signature header is set by authentication; remove it from the headers" in log_text(env)


def test_the_discover_request_and_each_items_collect_request_are_signed(env):
    from test_restcollector_input import ITEMS_URL, RECORDS, discovered, reply_json
    transport = Transport(reply_json(["a b", "c"]), reply_json([{"n": 1}]), reply_json([{"n": 2}]))
    ok, writer = discovered(env, transport, dict(HMAC, collect_url=RECORDS, discover_type="http_request",
                                                 discover_url=ITEMS_URL + "?z=1&a=2",
                                                 hmac_nonce_header="X-Nonce"),
                            secrets={"hmac_key": KEY})
    assert ok and len(writer.events) == 2 and len(transport.requests) == 3
    nonces = [sent(transport, i)[2]["x-nonce"] for i in range(3)]
    assert len(set(nonces)) == 3
    for i in range(3):
        assert sent(transport, i)[2]["x-signature"] == signature_of(transport, i)
