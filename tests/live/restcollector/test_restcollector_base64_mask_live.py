"""Live tests: a secret a template sends through ``base64`` is masked where an API echoes it.

The mock's /echo answers with the headers it received, so ``X-K: ${secret:k|base64}`` comes back
as the base64 text of the secret. The app must index ``********`` for it, keep it out of its log,
and show ``********`` in a test run's request and records. A header typed as the hex of the secret
stands for an API that answers with a spelling it was never sent, and so does its base64 without
the padding or in the URL-safe alphabet. Collectors and accounts are
sandbox (``splktest_``) objects."""
import base64
import json
import re
import urllib.parse

from test_restcollector_live import read_all_logs
from test_restcollector_testrun_live import MASK, headers_of, post_test


def b64(text):
    return base64.b64encode(text.encode()).decode()


def settings_for(mock_url, name, marker):
    return {
        "collect_url": "%s/echo?marker=%s" % (mock_url, marker), "account": name, "data_field": "headers",
        "collect_headers": json.dumps([
            {"name": "X-K", "value": "${secret:k|base64}"},
            {"name": "X-K2", "value": "${secret:k|base64|base64}"},
            {"name": "X-K3", "value": "${secret:k|urlencode|base64}"}]),
    }


def test_a_real_run_indexes_a_masked_base64_secret_and_logs_no_form_of_it(
        collector, events, account, mock_url, search, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcb64")
    key = "ak-b64+/=live-" + marker
    name, _ = account.create(authentication="none", secrets={"k": key})
    c = collector(**settings_for(mock_url, name, marker))
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert echoed["x-k"] == MASK and echoed["x-k2"] == MASK and echoed["x-k3"] == MASK
    forms = [b64(key), b64(b64(key)), b64(key.replace("+", "%2B").replace("/", "%2F").replace("=", "%3D"))]
    kept = row["_raw"] + read_all_logs(search)
    for form in forms + [key]:
        assert form not in kept


def test_a_test_run_shows_the_mask_for_the_request_and_the_echoed_records(account, mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcb64t")
    key = "ak-b64-test-" + marker
    name, _ = account.create(authentication="none", secrets={"k": key, "spare": "spare-" + marker})
    answer = post_test(splunk, settings=settings_for(mock_url, name, marker))
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    shown = headers_of(sent["request"])
    assert shown["x-k"] == MASK and shown["x-k2"] == MASK and shown["x-k3"] == MASK
    # What the API echoed, and the base64 of a secret the run never sent, are masked in the answer.
    dump = json.dumps(answer)
    for form in (b64(key), b64(b64(key)), b64("spare-" + marker), key):
        assert form not in dump
    assert answer["records_total"] == 1 and MASK in answer["records"][0]["text"]


def other_base64(text):
    """The base64 of ``text`` without its padding, in the URL-safe alphabet, and both."""
    url_safe = base64.urlsafe_b64encode(text.encode()).decode()
    return [b64(text).rstrip("="), url_safe, url_safe.rstrip("=")]


def test_the_hex_and_other_spellings_of_a_secret_an_api_answers_with_are_masked(
        collector, events, account, mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rchex")
    # After three characters, so its base64 holds a + and a /; and of a length that needs padding.
    key = "ak-~~~???+/=live-" + marker
    key += "" if len(key) % 3 else "x"
    other = other_base64(key)
    assert len(set(other + [b64(key)])) == 4, "the spellings must differ, or they prove nothing"
    percent = re.sub("%[0-9A-F]{2}", lambda found: found.group().lower(), urllib.parse.quote(key, safe=""))
    spelled = [key.encode().hex(), key.encode().hex().upper(), b64(b64(key)), percent] + other
    name, _ = account.create(authentication="none", secrets={"k": key})
    settings = {
        "collect_url": "%s/echo?marker=%s" % (mock_url, marker), "account": name, "data_field": "headers",
        # X-K makes the run read the secret; the others are what the API answers with.
        "collect_headers": json.dumps([{"name": "X-K", "value": "${secret:k}"}]
                                      + [{"name": "X-S%d" % n, "value": value}
                                         for n, value in enumerate(spelled)])}
    c = collector(**settings)
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert [echoed["x-s%d" % n] for n in range(len(spelled))] == [MASK] * len(spelled), row["_raw"]
    answer = post_test(splunk, settings=settings)
    assert answer["ok"] is True, answer
    assert answer["records_total"] == 1 and MASK in answer["records"][0]["text"]
    dump = json.dumps(answer)
    for form in spelled + [key]:
        assert form not in dump, form
