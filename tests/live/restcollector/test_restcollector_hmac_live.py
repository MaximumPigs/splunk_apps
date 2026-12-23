"""Live tests of the HMAC account type against the owner's mock: /auth/hmac checks a signature of
METHOD, path, canonical query, timestamp and the body's SHA-256 inside a 300 s window, and answers
like /records (so it pages). The key comes from the environment (see conftest.mock_hmac_secret) and
is never printed. These observe the mock only; no other signed API was available. The mock's key is
text, so a base64 or hex account is given that text's bytes encoded."""
import base64
import json

import pytest

from test_restcollector_live import encode, indexed_ids, read_all_logs, run_summary, wait_for_marker
from conftest import ACCOUNT_CONF, realm_secrets


def signed(account, key, **more):
    return account.create(authentication="hmac", hmac_key=key, **more)


def test_a_default_hmac_account_signs_each_request_and_the_collector_indexes_the_records(
        collector, events, collector_log, mock_url, mock_hmac_secret, account, splunk):
    name, answer = signed(account, mock_hmac_secret)
    assert answer["account"]["hmac_key_set"] is True and mock_hmac_secret not in json.dumps(answer)
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]
    assert realm_secrets(splunk, name) == ["hmac_key"]


def test_every_page_is_signed_for_its_own_query(collector, collector_log, search, target, mock_url,
                                                mock_hmac_secret, account):
    """total=5, limit=2: three requests, each a different query (the next URL), each accepted."""
    name, _ = signed(account, mock_hmac_secret)
    c = collector(collect_url="%s/auth/hmac?%s" % (mock_url, encode(total=5, limit=2)), data_field="items",
                  pagination_type="response_body", response_attribute="next_url", account=name)
    summary, lines = run_summary(collector_log, c)
    assert "5 records, 3 pages" in summary, lines
    assert indexed_ids(search, target, c) == [1, 2, 3, 4, 5]
    assert not [line for line in lines if "WARNING" in line or "ERROR" in line], lines


def test_base64_with_sha256_is_accepted_too(collector, events, mock_url, mock_hmac_secret, account):
    name, _ = signed(account, mock_hmac_secret, hmac_encoding="base64", hmac_algorithm="sha256")
    c = collector(collect_url="%s/auth/hmac?total=2" % mock_url, data_field="items", account=name)
    assert len(events(c, 2)) == 2


def test_a_query_written_in_another_order_and_escaped_is_signed_in_the_canonical_form(
        collector, events, mock_url, mock_hmac_secret, account):
    name, _ = signed(account, mock_hmac_secret)
    c = collector(collect_url="%s/auth/hmac?total=2&z=a%%20b&b=1&y=%%7E" % mock_url, data_field="items",
                  account=name)
    assert len(events(c, 2)) == 2


def test_a_wrong_key_is_one_clear_error_and_the_key_is_nowhere(
        collector, collector_log, mock_url, mock_hmac_secret, account, search, target, splunk):
    wrong = "wrong-hmac-key-" + "0" * 12
    name, _ = signed(account, wrong)
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    lines = wait_for_marker(collector_log, c, "again after signing the request again", timeout=150)
    line = [x for x in lines if "again after signing the request again" in x][0]
    assert " ERROR " in line and name in line and "check the HMAC key of the account" in line
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"
    everything = "\n".join(lines) + read_all_logs(search)
    everything += json.dumps(splunk.request("GET", ACCOUNT_CONF, {"count": 0}))
    assert wrong not in everything and mock_hmac_secret not in everything


def test_the_key_is_not_in_the_index_the_logs_or_the_conf_and_a_header_echo_does_not_show_it(
        collector, events, mock_url, mock_hmac_secret, account, search, target, splunk):
    """/echo reflects the request headers, the signature and timestamp among them: the key is in
    none of what Splunk keeps."""
    name, _ = signed(account, mock_hmac_secret, hmac_nonce_header="X-Nonce")
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers", account=name)
    (row,) = events(c, 1)
    headers = json.loads(row["_raw"])
    assert len(headers["x-signature"]) == 64 and headers["x-timestamp"].isdigit()
    assert len(headers["x-nonce"]) == 32
    everything = row["_raw"] + read_all_logs(search)
    for path in ("/servicesNS/-/-/configs/conf-inputs", "/servicesNS/-/-/data/inputs/restcollector", ACCOUNT_CONF,
                 "/servicesNS/nobody/restcollector/configs/conf-passwords"):
        everything += json.dumps(splunk.request("GET", path, {"count": 0}))
    assert mock_hmac_secret not in everything


def test_a_deleted_key_ends_the_run_with_a_clear_error_before_any_request(
        collector, collector_log, mock_url, mock_hmac_secret, account, splunk):
    from conftest import secret_path
    name, _ = signed(account, mock_hmac_secret)
    splunk.request("DELETE", secret_path(name, "hmac_key"))
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    lines = wait_for_marker(collector_log, c, "has no secret hmac_key", timeout=150)
    assert any("the account %s has no secret hmac_key; set it on the account" % name in x for x in lines)


def test_the_endpoint_refuses_what_cannot_work_and_never_returns_the_key(account, mock_hmac_secret):
    from splk.rest import SplunkError
    import pytest
    for body, text in (
            ({"hmac_algorithm": "md5"}, "hmac_algorithm: must be one of sha256, sha512, sha1"),
            ({"hmac_encoding": "base32"}, "hmac_encoding: must be one of hex, base64"),
            ({"hmac_string_to_sign": "${foo}"}, "hmac_string_to_sign: position 3: unknown placeholder"),
            ({"hmac_string_to_sign": "${nonce}"}, "hmac_nonce_header: is blank")):
        with pytest.raises(SplunkError) as caught:
            account.create(authentication="hmac", hmac_key=mock_hmac_secret, **body)
        assert caught.value.status == 400 and text in caught.value.body
        assert mock_hmac_secret not in caught.value.body
    with pytest.raises(SplunkError) as caught:
        account.create(authentication="hmac")
    assert caught.value.status == 400 and "hmac_key is required for hmac" in caught.value.body
    name, answer = signed(account, mock_hmac_secret, hmac_algorithm="SHA512")
    shown = account.get(name)["account"]
    assert shown["hmac_algorithm"] == "sha512" and shown["hmac_key_set"] is True
    assert mock_hmac_secret not in json.dumps(shown) and "hmac_key" not in shown


# ------------------------------------------------------------- the key's encoding

def encoded(key, encoding):
    raw = key.encode("utf-8")
    return base64.b64encode(raw).decode("ascii") if encoding == "base64" else raw.hex()


def refusal(caught):
    assert caught.value.status == 400, caught.value
    return json.loads(caught.value.body)["messages"][0]["text"]


@pytest.mark.parametrize("encoding", ["base64", "hex"])
def test_a_key_given_encoded_signs_with_the_bytes_it_stands_for(
        collector, events, collector_log, mock_url, mock_hmac_secret, account, encoding):
    typed = encoded(mock_hmac_secret, encoding)
    name, answer = signed(account, "  %s  " % typed, hmac_key_encoding=encoding)
    assert answer["account"]["hmac_key_encoding"] == encoding and typed not in json.dumps(answer)
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]


@pytest.mark.parametrize("wrong", ["base64 left as text", "spaces around a text key"])
def test_a_text_key_is_used_as_typed_and_the_401_names_the_key_encoding(
        collector, collector_log, mock_url, mock_hmac_secret, account, search, wrong):
    typed = encoded(mock_hmac_secret, "base64") if wrong.startswith("base64") else "  %s  " % mock_hmac_secret
    name, answer = signed(account, typed)
    assert answer["account"]["hmac_key_encoding"] == "text"
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    lines = wait_for_marker(collector_log, c, "again after signing the request again", timeout=150)
    line = [x for x in lines if "again after signing the request again" in x][0]
    assert " ERROR " in line and "its hmac_key_encoding and hmac_string_to_sign" in line
    everything = "\n".join(lines) + read_all_logs(search)
    assert typed.strip() not in everything and mock_hmac_secret not in everything


def test_the_endpoint_refuses_a_key_that_does_not_fit_its_encoding_and_changes_nothing(account, splunk):
    from splk.rest import SplunkError
    typed = "not base64 nor hex! Zq81xT"
    for encoding in ("base64", "hex"):
        with pytest.raises(SplunkError) as caught:
            account.create(authentication="hmac", hmac_key=typed, hmac_key_encoding=encoding)
        assert refusal(caught).startswith(
            "hmac_key: is not valid %s, which hmac_key_encoding says it is: " % encoding)
        assert "Zq81" not in caught.value.body
    with pytest.raises(SplunkError) as caught:
        account.create(authentication="hmac", hmac_key=typed, hmac_key_encoding="base64url")
    assert refusal(caught) == "hmac_key_encoding: must be one of text, base64, hex"

    # An update that keeps the stored key judges it: text that is not hex, then text that is.
    name, _ = signed(account, typed)
    with pytest.raises(SplunkError) as caught:
        account.update(name, authentication="hmac", hmac_key_encoding="hex")
    assert refusal(caught).startswith("hmac_key: the stored key is not valid hex, ")
    assert "Zq81" not in caught.value.body
    assert account.get(name)["account"]["hmac_key_encoding"] == "text"
    name, _ = signed(account, "00ff10Ab")
    answer = account.update(name, authentication="hmac", hmac_key_encoding="hex")
    assert answer["account"]["hmac_key_encoding"] == "hex" and "00ff10Ab" not in json.dumps(answer)


def test_a_stored_key_that_no_longer_decodes_ends_the_run_before_any_request(
        collector, collector_log, search, target, mock_url, mock_hmac_secret, account, splunk):
    from conftest import secret_path
    name, _ = signed(account, encoded(mock_hmac_secret, "hex"), hmac_key_encoding="hex")
    # As an edit of the secret outside the app would leave it.
    splunk.request("POST", secret_path(name, "hmac_key"), {"password": "edited-outside-Zq81xT"})
    c = collector(collect_url="%s/auth/hmac?total=3" % mock_url, data_field="items", account=name)
    lines = wait_for_marker(collector_log, c, "cannot be used", timeout=150)
    line = [x for x in lines if "cannot be used" in x][0]
    assert " ERROR " in line
    assert ("the HMAC key of the account %s cannot be used: it is not valid hex, which "
            "hmac_key_encoding says it is" % name) in line
    assert not [x for x in lines if "HTTP 401" in x]
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"
    assert "edited-outside-Zq81xT" not in "\n".join(lines) + read_all_logs(search)
