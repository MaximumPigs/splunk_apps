"""Live tests of the token account type against the owner's mock. No route of the mock takes a token
of its own, so /auth/basic stands in for a server that checks one: its Authorization header is
``Basic <base64 of user:password>``, which is a fixed token sent in a header. /echo shows what
arrived; the app masks the token in the event only when it is echoed exactly, so ``********``
where it went is the proof it was sent. These observe the mock only; no other API was available."""
import base64
import json

import pytest

from splk.rest import SplunkError
from test_restcollector_accounts_live import refused
from test_restcollector_live import read_all_logs, wait_for_marker
from conftest import ACCOUNT_CONF, realm_secrets

MASK = "********"


def keyed(account, token, **more):
    return account.create(authentication="token", api_token=token, **more)


def everything_splunk_keeps(splunk, search):
    seen = read_all_logs(search)
    for path in ("/servicesNS/-/-/configs/conf-inputs", "/servicesNS/-/-/data/inputs/restcollector", ACCOUNT_CONF,
                 "/servicesNS/nobody/restcollector/configs/conf-passwords"):
        seen += json.dumps(splunk.request("GET", path, {"count": 0}))
    return seen


def test_a_token_in_the_header_is_accepted_by_a_server_that_checks_it(
        collector, events, collector_log, mock_url, mock_credentials, account, search, splunk):
    token = base64.b64encode(("%s:%s" % mock_credentials).encode()).decode()
    # Pasted with blank space around it: the server would refuse it if it were sent that way.
    name, answer = keyed(account, "  %s\n" % token, authorize_expression="Basic ${token}")
    assert answer["account"]["api_token_set"] is True and token not in json.dumps(answer)
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]
    assert realm_secrets(splunk, name) == ["api_token"]
    assert token not in everything_splunk_keeps(splunk, search)


def test_another_header_carries_the_bare_token_and_no_authorization_header_is_sent(
        collector, events, mock_url, account, search, splunk):
    token = "splktest-header-token-Zq81xT"
    name, _ = keyed(account, token, auth_header="X-API-Key", authorize_expression="${token}")
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers", account=name)
    (row,) = events(c, 1)
    headers = json.loads(row["_raw"])
    assert headers["x-api-key"] == MASK and "authorization" not in headers
    assert token not in row["_raw"] + everything_splunk_keeps(splunk, search)


def test_a_body_token_is_sent_in_a_json_body_and_in_no_header(
        collector, events, mock_url, account, search, splunk):
    token = "splktest-body-token-Zq81xT"
    name, _ = keyed(account, token, token_location="body")
    c = collector(collect_url="%s/echo" % mock_url, collect_method="post_with_body",
                  collect_body='{"api_token": "${token|json}"}', account=name)
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert echoed["method"] == "POST" and json.loads(echoed["body"]) == {"api_token": MASK}
    assert "authorization" not in echoed["headers"]
    assert token not in row["_raw"] + everything_splunk_keeps(splunk, search)


def test_a_body_token_is_sent_as_a_form_parameter_with_the_post_method(
        collector, events, mock_url, account, search, splunk):
    token = "splktest form+token/=Zq81"
    name, _ = keyed(account, token, token_location="body")
    c = collector(collect_url="%s/echo" % mock_url, collect_method="post",
                  collect_params='[{"name": "api_token", "value": "${token}"}]', account=name)
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert echoed["method"] == "POST" and "authorization" not in echoed["headers"]
    assert echoed["headers"]["content-type"] == "application/x-www-form-urlencoded"
    assert MASK in row["_raw"] and "Zq81" not in row["_raw"]
    assert "Zq81" not in everything_splunk_keeps(splunk, search)


def test_a_wrong_token_is_one_clear_error_and_the_token_is_nowhere(
        collector, collector_log, mock_url, account, search, target, splunk):
    wrong = "splktest-wrong-token-000000"
    name, _ = keyed(account, wrong, authorize_expression="Basic ${token}")
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name)
    lines = wait_for_marker(collector_log, c, "again after signing in again", timeout=150)
    line = [x for x in lines if "again after signing in again" in x][0]
    assert " ERROR " in line and c.stanza in line and "check the credentials" in line
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"
    assert wrong not in "\n".join(lines) + everything_splunk_keeps(splunk, search)


@pytest.mark.parametrize("settings,setting,words", [
    ({}, "collect_method", "is get, which sends no body"),
    ({"collect_method": "post"}, "collect_params", "must contain ${token}"),
    ({"collect_method": "post_with_body", "collect_body": '{"a": 1}'}, "collect_body", "must contain ${token}"),
], ids=["get", "post", "post_with_body"])
def test_a_collector_that_would_not_send_a_body_token_is_refused_on_save(
        sandbox, target, account, splunk, scheme_registered, mock_url, settings, setting, words):
    name, _ = keyed(account, "splktest-refusal-token", token_location="body")
    stanza = None
    with pytest.raises(SplunkError) as info:
        stanza = sandbox.create_modinput("restcollector", "restcollector", label="bad", collect_url=mock_url + "/echo",
                                         account=name, index=target.test_index, interval="3600", **settings)
    text = info.value.body or str(info.value)
    assert setting in text and words in text, text
    assert "splktest-refusal-token" not in text
    assert stanza is None


def test_the_endpoint_refuses_what_cannot_work_keeps_a_blank_token_and_drops_it_with_the_type(
        account, splunk):
    token = "splktest-endpoint-token-Zq81"
    for body, text in (
            ({}, "api_token is required for token"),
            ({"api_token": "   "}, "api_token: is blank"),
            ({"api_token": "splktest-t\u00f6ken"}, "api_token: holds a character a header cannot carry"),
            ({"api_token": token, "token_location": "query"}, "token_location: must be one of header, body"),
            ({"api_token": token, "authorize_expression": "${secret:api_token} ${token}"}, "use ${token}"),
            ({"secrets": {"api_token": token}}, "secrets.api_token is set with the api_token field")):
        status, message = refused(lambda: account.create(authentication="token", **body))
        assert status == 400 and text in message, message
        assert token not in message
    name, _ = keyed(account, token, auth_header="X-API-Key")
    account.update(name, authentication="token", api_token="")
    assert realm_secrets(splunk, name) == ["api_token"]
    moved = account.update(name, authentication="token", token_location="BODY", auth_header="X-API-Key")
    assert moved["account"]["token_location"] == "body" and moved["account"]["auth_header"] == ""
    shown = account.get(name)["account"]
    assert shown["api_token_set"] is True and "api_token" not in shown and token not in json.dumps(shown)
    changed = account.update(name, authentication="none")
    assert changed["account"]["secret_names"] == [] and realm_secrets(splunk, name) == []
