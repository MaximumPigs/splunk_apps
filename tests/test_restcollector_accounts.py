"""Unit tests of the accounts adapter (no Splunk).

The real vendored Splunk SDK runs; only its transport (the function that sends one
request and returns the answer) is scripted, as in test_restcollector_secrets. So the
entity parsing and the SDK's own error mapping are exercised, and each request's path
and body are asserted.
"""
import io
import os
import sys
import urllib.parse

import pytest

LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "apps", "restcollector", "lib")
sys.path.insert(0, LIB)

import restcollector_accounts as store  # noqa: E402
import restcollector_auth_core as auth  # noqa: E402

BASE = "https://127.0.0.1:8089/servicesNS/nobody/restcollector/"
NS = (b'xmlns="http://www.w3.org/2005/Atom" xmlns:s="http://dev.splunk.com/ns/rest" '
      b'xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"')


def entry(title, keys):
    fields = b"".join(b'<s:key name="%s">%s</s:key>' % (k.encode(), v.encode()) for k, v in keys.items())
    return (b'<entry><title>%s</title><link href="/servicesNS/nobody/restcollector/x/%s" '
            b'rel="alternate"/><content type="text/xml"><s:dict>%s</s:dict></content></entry>'
            % (title.encode(), title.encode(), fields))


def feed(*entries):
    return b'<feed %s>%s</feed>' % (NS, b"".join(entries))


class Transport:
    """Records every request; answers from ``routes`` (a function of method and url)
    or with a fixed status and body."""

    def __init__(self, status=200, body=b"<feed/>", route=None, error=None):
        self.status, self.body, self.route, self.error = status, body, route, error
        self.requests = []

    def __call__(self, url, message, **kwargs):
        self.requests.append((url, message))
        if self.error is not None:
            raise self.error
        status, body = self.route(message["method"], url) if self.route else (self.status, self.body)
        return {"status": status, "reason": "x", "headers": [], "body": io.BytesIO(body)}


def accounts(transport):
    return store.make_accounts("https://127.0.0.1:8089", "sess-key-123", transport)


def form(message):
    body = message.get("body") or b""
    body = body.decode() if isinstance(body, bytes) else body
    return dict(urllib.parse.parse_qsl(body, keep_blank_values=True))


CONF_ONE = feed(entry("orders", {"authentication": "basic", "username": "reporting", "disabled": "0",
                                 "eai:acl": "x", "password": "NEVER-READ", "login_url": ""}))


def test_read_gets_one_stanza_by_its_quoted_name_and_keeps_only_the_accounts_settings():
    transport = Transport(body=CONF_ONE)
    # splunkd sends a blank value as an empty element, which the SDK reads as None.
    assert accounts(transport).read("orders") == {"authentication": "basic", "username": "reporting"}
    (url, message), = transport.requests
    assert url == BASE + "configs/conf-restcollector_accounts/orders?count=30&offset=0" or \
        url.startswith(BASE + "configs/conf-restcollector_accounts/orders")
    assert "properties" not in url  # never the listing of every stanza
    assert message["method"] == "GET"
    assert dict(message["headers"])["Authorization"] == "Splunk sess-key-123"


def test_read_and_all_keep_which_service_account_and_key_are_stored():
    keys = {"authentication": "google_service_account", "service_account_email": "a@x.co",
            "service_account_key_id": "k1"}
    assert accounts(Transport(body=feed(entry("g", keys)))).read("g") == keys
    assert accounts(Transport(body=feed(entry("g", keys)))).all() == {"g": keys}


def test_a_name_is_read_in_its_own_case_never_folded():
    """splunkd matches a conf stanza's name exactly (``| rest .../conf-props/SPLUNKD_ACCESS``
    finds nothing where ``splunkd_access`` finds the stanza), and the README says a
    name is matched case included: the request must carry the name as written."""
    transport = Transport(body=CONF_ONE)
    accounts(transport).read("Orders_API")
    url = transport.requests[0][0]
    assert "/conf-restcollector_accounts/Orders_API" in url
    assert "/conf-restcollector_accounts/orders_api" not in url


def test_a_name_cannot_leave_its_path_segment():
    transport = Transport(body=CONF_ONE)
    accounts(transport).read("../x?y=1 z")
    url = transport.requests[0][0]
    assert "/conf-restcollector_accounts/..%2Fx%3Fy%3D1%20z" in url


def test_a_missing_stanza_is_none_and_other_failures_carry_only_the_status():
    assert accounts(Transport(404, b"<response/>")).read("orders") is None
    for status in (401, 403, 500):
        with pytest.raises(auth.AccountStoreError) as info:
            accounts(Transport(status, b"<response><msg>with-secret-path</msg></response>")).read("orders")
        assert info.value.status == status
        assert "with-secret-path" not in info.value.safe_text and info.value.__cause__ is None


@pytest.mark.parametrize("body", [b"not xml", b"{}", b"", b"<feed/>", b"<response><entry/></response>"])
def test_a_malformed_answer_is_a_store_failure_with_no_text(body):
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(200, body)).read("orders")
    assert info.value.status == 0


def test_a_redirect_a_broken_connection_and_a_bad_server_are_failures():
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(302, CONF_ONE)).read("orders")
    assert info.value.status == 302
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(error=OSError("boom with-secret-path"))).read("orders")
    assert "boom" not in info.value.safe_text and info.value.status == 0
    for uri, key in [("http://127.0.0.1:8089", "k"), ("", "k"), (None, "k"), ("https://127.0.0.1:8089", ""),
                     ("https://127.0.0.1:0", "k"), ("https://127.0.0.1:notaport", "k")]:
        with pytest.raises(auth.AccountStoreError):
            store.make_accounts(uri, key, Transport())
        with pytest.raises(auth.AccountStoreError):
            store.make_account_reader(uri, key, Transport())


def test_the_reader_for_the_input_is_the_same_one_stanza_read():
    transport = Transport(body=CONF_ONE)
    assert store.make_account_reader("https://127.0.0.1:8089", "k", transport)("orders")["username"] == "reporting"
    assert len(transport.requests) == 1


def test_all_lists_every_account_in_one_request_and_skips_the_default_stanza():
    transport = Transport(body=feed(entry("default", {"authentication": "none"}),
                                    entry("a", {"authentication": "none"}),
                                    entry("b", {"authentication": "basic", "username": "u"})))
    assert accounts(transport).all() == {"a": {"authentication": "none"},
                                         "b": {"authentication": "basic", "username": "u"}}
    assert len(transport.requests) == 1
    assert transport.requests[0][0].startswith(BASE + "configs/conf-restcollector_accounts")


def test_no_conf_file_yet_is_no_accounts():
    assert accounts(Transport(404, b"<response/>")).all() == {}


def test_create_posts_the_name_and_the_settings_to_the_conf_file():
    transport = Transport(201, feed(entry("orders", {"authentication": "basic"})))
    accounts(transport).create("orders", {"authentication": "basic", "username": "reporting"})
    (url, message), = transport.requests
    assert url == BASE + "configs/conf-restcollector_accounts" and message["method"] == "POST"
    assert form(message) == {"name": "orders", "authentication": "basic", "username": "reporting"}


def test_create_that_finds_the_stanza_present_is_a_409():
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(409, b"<response/>")).create("orders", {"authentication": "none"})
    assert info.value.status == 409


def test_update_posts_to_the_stanza_and_an_empty_value_clears_a_key():
    transport = Transport()
    accounts(transport).update("orders", {"authentication": "none", "username": ""})
    (url, message), = transport.requests
    assert url == BASE + "configs/conf-restcollector_accounts/orders" and message["method"] == "POST"
    assert form(message) == {"authentication": "none", "username": ""}


def test_delete_removes_the_stanza_and_a_missing_one_is_not_an_error():
    transport = Transport()
    accounts(transport).delete("orders")
    assert transport.requests[0][1]["method"] == "DELETE"
    assert transport.requests[0][0] == BASE + "configs/conf-restcollector_accounts/orders"
    accounts(Transport(404, b"<response/>")).delete("orders")
    with pytest.raises(auth.AccountStoreError):
        accounts(Transport(500, b"<response/>")).delete("orders")


def secret(realm, user, value="NEVER-KEPT"):
    return entry("%s:%s:" % (realm, user), {"realm": realm, "username": user, "clear_password": value})


def test_secret_names_compare_the_realm_exactly_and_keep_no_value():
    transport = Transport(body=feed(secret("restcollector_account_a", "password"),
                                    secret("restcollector_account_ab", "password"),
                                    secret("restcollector_account_ab", "apikey"),
                                    secret("restcollector_account_", "x"),
                                    secret("other_realm", "y"),
                                    secret("restcollector_account_a", "token")))
    names = accounts(transport).all_secret_names()
    assert names == {"a": {"password", "token"}, "ab": {"password", "apikey"}}
    assert accounts(transport).secret_names("a") == {"password", "token"}
    assert accounts(transport).secret_names("zz") == set()
    assert "NEVER-KEPT" not in repr(names)
    assert transport.requests[0][0].startswith(BASE + "storage/passwords")


def test_write_secret_creates_the_entry_in_the_accounts_realm():
    transport = Transport(201, feed(secret("restcollector_account_a", "password", "")))
    accounts(transport).write_secret("a", "password", "s3cret-value")
    (url, message), = transport.requests
    assert url == BASE + "storage/passwords" and message["method"] == "POST"
    assert form(message) == {"name": "password", "realm": "restcollector_account_a", "password": "s3cret-value"}


def test_write_secret_replaces_an_entry_that_exists_through_its_own_path():
    def route(method, url):
        return (409, b"<response/>") if url.endswith("/storage/passwords") else (200, b"<feed/>")
    transport = Transport(route=route)
    accounts(transport).write_secret("a", "password", "rotated-value")
    assert [m["method"] for _, m in transport.requests] == ["POST", "POST"]
    url, message = transport.requests[1]
    assert url == BASE + "storage/passwords/restcollector_account_a%3Apassword%3A"
    assert form(message) == {"password": "rotated-value"}


def test_write_secret_failures_carry_the_status_and_never_the_value():
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(500, b"<response>s3cret-value</response>")).write_secret("a", "p", "s3cret-value")
    assert info.value.status == 500 and "s3cret-value" not in info.value.safe_text


def test_delete_secret_addresses_the_entry_and_tolerates_a_missing_one():
    transport = Transport()
    accounts(transport).delete_secret("a", "password")
    assert transport.requests[0][1]["method"] == "DELETE"
    assert transport.requests[0][0] == BASE + "storage/passwords/restcollector_account_a:password:" or \
        transport.requests[0][0] == BASE + "storage/passwords/restcollector_account_a%3Apassword%3A"
    accounts(Transport(404, b"<response/>")).delete_secret("a", "password")


INPUTS = feed(entry("on", {"account": "orders", "disabled": "0"}),
              entry("off", {"account": "orders", "disabled": "1"}),
              entry("other", {"account": "ordersx"}),
              entry("none", {"account": ""}),
              entry("unset", {}))


def test_collectors_using_includes_disabled_ones_in_every_app_and_compares_exactly():
    transport = Transport(body=INPUTS)
    assert accounts(transport).collectors_using("orders") == ["off", "on"]
    url = transport.requests[0][0]
    assert url.startswith("https://127.0.0.1:8089/servicesNS/-/-/data/inputs/restcollector")
    assert "count=0" in url


def test_collectors_using_reports_a_refusal_with_its_status():
    with pytest.raises(auth.AccountStoreError) as info:
        accounts(Transport(403, b"<response/>")).collectors_using("orders")
    assert info.value.status == 403


def test_caller_reads_the_current_context_with_the_callers_session():
    body = (b'{"entry":[{"content":{"roles":["admin"],"capabilities":["x"]}}]}')
    transport = Transport(body=body)
    assert accounts(transport).caller() == {"roles": ["admin"], "capabilities": ["x"]}
    assert "/services/authentication/current-context" in transport.requests[0][0]
    assert accounts(Transport(body=b'{"entry":[]}')).caller() == {"roles": [], "capabilities": []}
    with pytest.raises(auth.AccountStoreError):
        accounts(Transport(body=b"not json")).caller()


def secret_entry(value):
    return feed(entry("restcollector_account_a:hmac_key:",
                      {"clear_password": value, "realm": "restcollector_account_a",
                       "username": "hmac_key"}))


def test_read_secret_gets_one_entry_of_the_accounts_realm_by_its_full_name():
    transport = Transport(body=secret_entry("the-key"))
    assert accounts(transport).read_secret("a", "hmac_key") == "the-key"
    ((url, message),) = transport.requests
    assert message["method"] == "GET"
    assert url.split("?")[0].endswith(
        "/servicesNS/nobody/restcollector/storage/passwords/restcollector_account_a%3Ahmac_key%3A")


def test_read_secret_of_an_entry_that_is_not_there_is_none():
    assert accounts(Transport(status=404, body=b"")).read_secret("a", "hmac_key") is None


@pytest.mark.parametrize("transport,status", [
    (Transport(status=403, body=b"never shown"), 403),
    (Transport(status=500, body=b"never shown"), 500),
    (Transport(body=b"not xml"), 0),
    (Transport(error=OSError("never shown")), 0),
])
def test_read_secret_failures_carry_only_the_status(transport, status):
    with pytest.raises(auth.AccountStoreError) as caught:
        accounts(transport).read_secret("a", "hmac_key")
    assert caught.value.status == status and "never shown" not in str(caught.value)
