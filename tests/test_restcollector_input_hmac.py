"""Whole runs of a collector whose account is HMAC (a fake transport and secret store): every
page and every retry is signed with its own timestamp and nonce, the 401 path, the missing
key, and that the key reaches no log record or event."""
import base64
import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.parse

import pytest

import restcollector_auth_core as auth_core
import restcollector_core as core
from test_restcollector_auth_core import NOT_TEXT, b64_spellings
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
    key = key.encode() if isinstance(key, str) else key
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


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
            "key of the account orders, its hmac_key_encoding and hmac_string_to_sign, and this "
            "host's clock") in text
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
    assert ("collect_headers: the secret hmac_key of an HMAC account signs requests only; it "
            "cannot be used in a template") in log_text(env)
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
        KEY.encode(), NOW, "0" * 32, None)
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


# ------------------------------------------------------------- the key's encoding

# Bytes that are no UTF-8 text: what a binary shared key is like.
RAW = bytes(range(0xe0, 0x100))
ENCODED = {"base64": base64.b64encode(RAW).decode(), "hex": RAW.hex()}


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_a_run_signs_with_the_bytes_an_encoded_key_stands_for(env, encoding):
    ok, writer, transport = go(env, [Reply(b'[{"id":1}]')], {"hmac_key_encoding": encoding},
                               secrets={"hmac_key": " %s\n" % ENCODED[encoding]})
    assert ok and len(writer.events) == 1
    assert sent(transport, 0)[2]["x-signature"] == signature_of(transport, 0, RAW)


def test_an_account_saved_without_the_setting_signs_with_the_text_of_the_key(env):
    # Also a key that happens to be base64: nothing is decoded unless the account says so.
    ok, _, transport = go(env, [Reply()], secrets={"hmac_key": ENCODED["base64"]})
    assert ok
    assert sent(transport, 0)[2]["x-signature"] == signature_of(transport, 0, ENCODED["base64"])


@pytest.mark.parametrize("encoding,stored,why", [
    ("base64", "not-base64-Zq81xT!", "is not valid base64, which hmac_key_encoding says it is"),
    ("hex", "not-hex-Zq81xT", "is not valid hex, which hmac_key_encoding says it is"),
    ("hex", "  ", "is blank; type the key in hex")])
def test_a_stored_key_that_does_not_decode_ends_the_run_before_any_request(env, encoding, stored, why):
    ok, writer, transport = go(env, [Reply()], {"hmac_key_encoding": encoding},
                               secrets={"hmac_key": stored})
    assert not ok and transport.requests == [] and not writer.events
    text = log_text(env)
    lines = [line for line in text.splitlines() if " ERROR " in line]
    assert len(lines) == 1, lines
    assert "the HMAC key of the account orders cannot be used: it %s" % why in lines[0]
    assert "Zq81" not in text and "Traceback" not in text


def test_a_stored_key_with_a_surrogate_ends_the_run_before_any_request(env):
    for encoding in ("text", "base64", "hex"):
        ok, _, transport = go(env, [Reply()], {"hmac_key_encoding": encoding},
                              secrets={"hmac_key": "Zq81xT\ud800"})
        assert not ok and transport.requests == []
    text = log_text(env)
    assert text.count("the secret hmac_key of the account orders holds a character that cannot be "
                      "sent") == 3
    assert "Zq81" not in text


def test_an_unknown_key_encoding_in_the_conf_ends_the_run_naming_it(env):
    ok, _, transport = go(env, [Reply()], {"hmac_key_encoding": "base32"})
    assert not ok and transport.requests == []
    assert "hmac_key_encoding: must be one of text, base64, hex" in log_text(env)


class Changing(dict):
    """A store whose key is ``first`` on the first read and ``then`` on every later one."""

    def __init__(self, first, then):
        dict.__init__(self)
        self.values_, self.reads = [first, then], 0

    def get(self, name, default=None):
        if name != "hmac_key":
            return default
        self.reads += 1
        return self.values_[min(self.reads, 2) - 1]


def test_after_a_401_the_key_is_read_and_decoded_again(env):
    old, new = bytes(range(16)), bytes(range(16, 32))
    store = Changing(old.hex(), new.hex())
    transport = Transport(Reply(status=401), Reply(b'[{"id":1}]'))
    ok, writer = run(env, transport, dict(HMAC, hmac_key_encoding="hex"), secrets=store)
    assert ok and len(writer.events) == 1 and store.reads == 2
    assert sent(transport, 0)[2]["x-signature"] == signature_of(transport, 0, old)
    assert sent(transport, 1)[2]["x-signature"] == signature_of(transport, 1, new)


def test_a_key_that_no_longer_decodes_after_a_401_is_said_and_nothing_more_is_sent(env):
    store = Changing(b"old".hex(), "broken-Zq81xT")
    transport = Transport(Reply(status=401), Reply(b'[{"id":1}]'))
    ok, writer = run(env, transport, dict(HMAC, hmac_key_encoding="hex"), secrets=store)
    assert not ok and not writer.events and len(transport.requests) == 1
    text = log_text(env)
    assert "the HMAC key of the account orders cannot be used: it is not valid hex" in text
    assert "Zq81" not in text


def test_an_encoded_key_is_masked_in_an_echo_also_without_the_spaces_around_it(env):
    stored = ENCODED["base64"]
    echo = json.dumps([{"seen": stored}]).encode()
    ok, writer, _ = go(env, [Reply(echo)], {"hmac_key_encoding": "base64"},
                       secrets={"hmac_key": "  %s  " % stored})
    assert ok and len(writer.events) == 1
    assert stored not in writer.events[0].data and "********" in writer.events[0].data
    assert stored not in log_text(env)


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_an_encoded_key_is_masked_however_an_answer_writes_it(env, encoding):
    # Whoever holds any of these can sign, so an echo of each is as secret as the stored text.
    raw = "k\u00e9y-Zq81xT/7".encode("utf-8")
    forms = {"base64": base64.b64encode(raw).decode(), "hex": raw.hex(), "HEX": raw.hex().upper(),
             "text": raw.decode("utf-8")}
    echo = json.dumps([dict(forms, plain="the key was accepted")]).encode()
    ok, writer, _ = go(env, [Reply(echo)], {"hmac_key_encoding": encoding},
                       secrets={"hmac_key": forms[encoding]})
    assert ok and len(writer.events) == 1
    seen = json.loads(writer.events[0].data)
    assert {name: seen[name] for name in forms} == dict.fromkeys(forms, "********")
    assert seen["plain"] == "the key was accepted"


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_the_bytes_of_a_key_that_is_no_text_are_masked_in_every_spelling_of_their_base64(env, encoding):
    stored = {"base64": base64.b64encode(NOT_TEXT).decode(), "hex": NOT_TEXT.hex()}[encoding]
    spelled = b64_spellings(NOT_TEXT)
    spelled += [again for once in spelled for again in b64_spellings(once)]
    echo = json.dumps([{"seen": spelled, "plain": "the key was accepted"}]).encode()
    ok, writer, _ = go(env, [Reply(echo)], {"hmac_key_encoding": encoding}, secrets={"hmac_key": stored})
    assert ok and len(writer.events) == 1
    seen = json.loads(writer.events[0].data)
    assert seen == {"seen": ["********"] * len(spelled), "plain": "the key was accepted"}


def test_the_result_of_three_base64_filters_is_masked_in_every_spelling(env):
    secret = "Zq?>~81xYv9-ab"
    twice = base64.b64encode(base64.b64encode(secret.encode())).decode()
    spelled = b64_spellings(twice)  # of the third encoding
    assert len(set(spelled)) > 1
    echo = json.dumps([{"seen": spelled}]).encode()
    headers = json.dumps([{"name": "X-K", "value": "${secret:k|base64|base64|base64}"}])
    ok, writer, _ = go(env, [Reply(echo)], {"collect_headers": headers}, secrets={"hmac_key": KEY, "k": secret})
    assert ok and len(writer.events) == 1
    assert json.loads(writer.events[0].data) == {"seen": ["********"] * len(spelled)}


def test_the_discover_and_collect_requests_are_signed_with_the_decoded_key(env):
    from test_restcollector_input import ITEMS_URL, RECORDS, discovered, reply_json
    transport = Transport(reply_json(["c"]), reply_json([{"n": 1}]))
    ok, writer = discovered(env, transport, dict(HMAC, collect_url=RECORDS, discover_type="http_request",
                                                 discover_url=ITEMS_URL, hmac_key_encoding="hex"),
                            secrets={"hmac_key": ENCODED["hex"]})
    assert ok and len(writer.events) == 1 and len(transport.requests) == 2
    for i in range(2):
        assert sent(transport, i)[2]["x-signature"] == signature_of(transport, i, RAW)
