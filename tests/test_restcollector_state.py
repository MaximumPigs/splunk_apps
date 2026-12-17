"""Unit tests of the KV store adapter (no Splunk).

The real vendored Splunk SDK runs; only its transport (the function that sends one
request and returns the answer) is scripted, as in test_restcollector_secrets.
"""
import io
import json
import os
import sys

import pytest

LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "apps", "restcollector", "lib")
sys.path.insert(0, LIB)

import restcollector_state as state  # noqa: E402
import restcollector_statecore as sc  # noqa: E402

BASE = "https://127.0.0.1:8089/servicesNS/nobody/restcollector/storage/collections/data/restcollector_state/"
KEY = "a" * 64


class Transport:
    def __init__(self, status=200, body=b"{}", error=None):
        self.status, self.body, self.error = status, body, error
        self.requests = []

    def __call__(self, url, message, **kwargs):
        self.requests.append((url, message))
        if self.error is not None:
            raise self.error
        return {"status": self.status, "reason": "x", "headers": [], "body": io.BytesIO(self.body)}


def store(transport, uri="https://127.0.0.1:8089"):
    return state.make_store(uri, "sess-key-123", transport)


def headers(message):
    return {k.lower(): v for k, v in message["headers"]}


def test_find_reads_one_record_by_key_with_the_session_key():
    transport = Transport(body=b'{"_key": "%s", "state": "{}"}' % KEY.encode())
    assert store(transport).find(KEY)["_key"] == KEY
    (url, message), = transport.requests
    assert (message["method"], url) == ("GET", BASE + KEY)
    assert headers(message)["authorization"] == "Splunk sess-key-123"


CONFIG = "https://127.0.0.1:8089/servicesNS/nobody/restcollector/storage/collections/config/restcollector_state"
# What the SDK reads from the collection's configuration: one Atom entry.
FEED = (b'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom" '
        b'xmlns:s="http://dev.splunk.com/ns/rest"><title>collections-conf</title><entry>'
        b'<title>restcollector_state</title><id>' + CONFIG.encode() + b'</id>'
        b'<link href="/servicesNS/nobody/restcollector/storage/collections/config/restcollector_state" '
        b'rel="alternate"/><content type="text/xml"><s:dict>'
        b'<s:key name="accelerated_fields.collector">{"collector": 1}</s:key></s:dict></content>'
        b'</entry></feed>')


class Routed(Transport):
    """A record that is missing (404), and a collection that answers ``config``."""

    def __init__(self, config=200):
        Transport.__init__(self)
        self.config = config

    def __call__(self, url, message, **kwargs):
        self.requests.append((url, message))
        status, body = (404, b"no such") if "/collections/data/" in url else (
            self.config, FEED if self.config == 200 else b"secret path")
        return {"status": status, "reason": "x", "headers": [], "body": io.BytesIO(body)}


def test_a_missing_record_is_none_once_the_collection_is_known_to_exist():
    transport = Routed()
    assert store(transport).find(KEY) is None
    assert [url for url, _ in transport.requests] == [BASE + KEY, CONFIG]


def test_a_missing_collection_is_a_404_error_not_an_empty_state():
    """Before the restart that registers it, a run must not take its 404 for a first run."""
    with pytest.raises(sc.StateStoreError) as caught:
        store(Routed(config=404)).find(KEY)
    assert caught.value.status == 404 and "secret" not in str(caught.value)
    with pytest.raises(sc.StateStoreError) as caught:
        store(Routed(config=503)).find(KEY)
    assert caught.value.status == 503


def test_a_record_that_exists_costs_one_request():
    transport = Transport(body=b'{"_key": "%s", "state": "{}"}' % KEY.encode())
    store(transport).find(KEY)
    assert len(transport.requests) == 1


def test_any_other_failure_is_an_error_with_only_its_status():
    for status in (403, 500, 503):
        with pytest.raises(sc.StateStoreError) as caught:
            store(Transport(status, b"secret path /x/y")).find(KEY)
        assert caught.value.status == status
        assert "restcollector_state" not in str(caught.value) and "secret" not in str(caught.value)


def test_a_malformed_answer_is_an_error_with_no_status():
    for body in (b"not json", b"[1]", b""):
        with pytest.raises(sc.StateStoreError) as caught:
            store(Transport(200, body)).find(KEY)
        assert caught.value.status == 0


def test_a_connection_failure_is_an_error_that_carries_none_of_its_text():
    with pytest.raises(sc.StateStoreError) as caught:
        store(Transport(error=OSError("connect to 10.0.0.9 refused"))).find(KEY)
    assert "10.0.0.9" not in str(caught.value)


def test_a_redirect_is_refused_so_the_session_key_never_follows_it():
    with pytest.raises(sc.StateStoreError) as caught:
        store(Transport(302, b"")).find(KEY)
    assert caught.value.status == 302


def test_save_is_one_upsert_request():
    transport = Transport(body=b"[]")
    document = {"_key": KEY, "collector": "c", "item": "", "state": "{}", "updated": 1}
    store(transport).save(document)
    (url, message), = transport.requests
    assert (message["method"], url) == ("POST", BASE + "batch_save")
    assert json.loads(message["body"]) == [document]
    assert headers(message)["content-type"] == "application/json"


def test_delete_removes_one_record_and_a_missing_one_is_fine():
    transport = Transport(body=b"")
    store(transport).delete(KEY)
    (url, message), = transport.requests
    assert (message["method"], url) == ("DELETE", BASE + KEY)
    store(Transport(404)).delete(KEY)
    with pytest.raises(sc.StateStoreError):
        store(Transport(500)).delete(KEY)


def test_a_key_with_odd_characters_stays_one_path_segment():
    transport = Transport()
    store(transport).find("../../x?y#z")
    assert transport.requests[0][0] == BASE + "..%2F..%2Fx%3Fy%23z"


def test_query_filters_by_collector_with_a_json_query_and_pages():
    transport = Transport(body=b'[{"_key": "k"}]')
    assert store(transport).query('o"r}d', 5, 101) == [{"_key": "k"}]
    url, message = transport.requests[0]
    assert message["method"] == "GET" and url.startswith(BASE + "?")
    query = dict(part.split("=") for part in url.split("?")[1].split("&"))
    assert json.loads(__import__("urllib.parse").parse.unquote_plus(query["query"])) == {"collector": 'o"r}d'}
    assert (query["skip"], query["limit"], query["sort"]) == ("5", "101", "item")
    with pytest.raises(sc.StateStoreError):
        store(Transport(body=b'{"a": 1}')).query("c", 0, 1)


def test_the_collector_is_looked_up_by_its_full_name_in_every_app():
    body = json.dumps({"entry": [{"content": {"discover_type": "item_list"}}]}).encode()
    transport = Transport(body=body)
    assert store(transport).collector("a b/c") == {"discover": True}
    url = transport.requests[0][0]
    assert url.startswith("https://127.0.0.1:8089/servicesNS/-/-/data/inputs/restcollector/a%20b%2Fc?")
    plain = json.dumps({"entry": [{"content": {"discover_type": "none"}}]}).encode()
    assert store(Transport(body=plain)).collector("a") == {"discover": False}
    assert store(Transport(body=b'{"entry": [{"content": {}}]}')).collector("a") == {"discover": False}
    assert store(Transport(404)).collector("a") is None
    assert store(Transport(body=b'{"entry": []}')).collector("a") is None


def test_the_caller_is_read_from_current_context_with_their_own_session():
    body = json.dumps({"entry": [{"content": {"roles": ["user", "rc"], "capabilities": ["search"],
                                              "username": "bob"}}]}).encode()
    transport = Transport(body=body)
    assert store(transport).caller() == {"roles": ["user", "rc"], "capabilities": ["search"]}
    (url, message), = transport.requests
    assert url.startswith("https://127.0.0.1:8089/services/authentication/current-context?")
    assert message["method"] == "GET" and headers(message)["authorization"] == "Splunk sess-key-123"
    assert store(Transport(body=b'{"entry": []}')).caller() == {"roles": [], "capabilities": []}
    with pytest.raises(sc.StateStoreError) as caught:
        store(Transport(401, b"secret")).caller()
    assert caught.value.status == 401
    with pytest.raises(sc.StateStoreError):
        store(Transport(body=b"[1]")).caller()


@pytest.mark.parametrize("uri", ["", None, "http://127.0.0.1:8089", "https://", "https://h:0",
                                 "https://h:notaport"])
def test_only_an_https_management_url_is_used(uri):
    with pytest.raises(sc.StateStoreError):
        state.make_store(uri, "key", Transport())
    with pytest.raises(sc.StateStoreError):
        state.make_store("https://127.0.0.1:8089", "", Transport())
