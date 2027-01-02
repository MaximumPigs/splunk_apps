"""Live tests of restcollector's test-run endpoint (``/services/restcollector/testrun``) on the dev
Splunk, against the owner's mock API.

A test run sends the collector's real requests from splunkd and answers with what was sent and
received, redacted on the server. These tests read the answer, and check on splunkd itself that
nothing was indexed, logged as a run or saved: a saved collector is tested through a disabled
clone, so it never runs on its own. Collectors are sandbox (``splktest_``) objects.
"""
import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/restcollector/testrun"
COLLECTORS = "/services/restcollector/collectors"
FORBIDDEN = ("You can see the collectors but not test them: only the admin and sc_admin roles, or a role with "
             "the admin_all_objects capability, can test collectors.")
ANSWER_KEYS = ["cut_short", "exchanges", "message", "messages", "notes", "ok", "range", "records", "records_total",
               "values_hidden"]
EXCHANGE_KEYS = ["error", "item", "page", "request", "response", "retry", "setting", "stage"]
REQUEST_KEYS = ["body", "headers", "method", "truncated", "url"]
MASK = "********"


def refused(call):
    """``(status, text)`` of the endpoint's refusal; fails when the call succeeded."""
    with pytest.raises(SplunkError) as info:
        call()
    body = info.value.body or ""
    try:
        text = json.loads(body)["messages"][0]["text"]
    except (ValueError, KeyError, IndexError, TypeError):
        text = body
    return info.value.status, text


def post_test(client, **body):
    """POST one test-run request as ``client``."""
    return client.request("POST", ENDPOINT, json_body=body)


def headers_of(message):
    return {h["name"].lower(): h["value"] for h in message["headers"]}


@pytest.fixture
def clone_of(splunk, sandbox):
    """``clone(name)`` makes a disabled copy through the collectors endpoint and tracks it straight
    away, so cleanup removes it whatever the test then asserts."""
    from splk.sandbox import modinput_name

    def clone(name):
        answer = splunk.request("POST", COLLECTORS, json_body={"action": "clone", "name": name})
        sandbox.track("modinput", modinput_name("restcollector", answer["collector"]["name"]))
        return answer["collector"]["name"]
    return clone


def count_events(search, spl_filter):
    rows = search('search %s | stats count' % spl_filter, earliest="-1h", latest="+1d")
    return int(rows[0]["count"]) if rows else 0


# -------------------------------------------------------------- a saved collector

def test_a_saved_collector_is_tested_with_its_account_and_nothing_is_indexed_logged_or_saved(
        collector, clone_of, account, mock_url, mock_credentials, splunk, search, target, collector_log):
    user, password = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password=password,
                             secrets={"apikey": "apikey-live-31337-zQ"})
    source = collector(collect_url="%s/auth/basic?total=30" % mock_url, data_field="items", account=name,
                       collect_headers=json.dumps([{"name": "X-Api-Key", "value": "${secret:apikey}"}]))
    clone = clone_of(source.stanza)
    answer = post_test(splunk, name=clone)
    assert sorted(answer) == ANSWER_KEYS, answer.keys()
    assert answer["values_hidden"] is False
    assert answer["ok"] is True and answer["message"].startswith("Test finished: 1 request, 30 records")
    [sent] = answer["exchanges"]
    assert sorted(sent) == EXCHANGE_KEYS and sorted(sent["request"]) == REQUEST_KEYS
    assert (sent["stage"], sent["setting"], sent["retry"], sent["page"]) == ("collect", "collect_url", 0, 1)
    assert sent["request"]["method"] == "GET" and sent["request"]["url"].startswith(mock_url + "/auth/basic?total=30")
    sent_headers = headers_of(sent["request"])
    assert sent_headers["authorization"] == MASK and sent_headers["x-api-key"] == MASK
    assert sent_headers["accept"] and sent_headers["user-agent"]
    assert sent["response"]["status"] == 200 and isinstance(sent["response"]["elapsed_ms"], int)
    assert len(answer["records"]) == 20 and answer["records_total"] == 30
    assert "20 of 30 records are shown." in answer["notes"]
    assert answer["range"]["latest"] > answer["range"]["earliest"]
    everything = json.dumps(answer)
    for secret in (password, "apikey-live-31337-zQ"):
        assert secret not in everything
    # Nothing came of it: no event, no last run, no run line in the log, no state.
    time.sleep(20)
    assert count_events(search, 'index=%s source="restcollector://%s"' % (target.test_index, clone)) == 0
    rows = [r for r in splunk.request("GET", COLLECTORS)["collectors"] if r["name"] == clone]
    assert rows[0]["last_run"] is None and rows[0]["enabled"] is False
    assert not [line for line in collector_log(type("C", (), {"stanza": clone})()) if line]


def test_a_paged_collect_stops_after_two_pages_and_says_so(collector, clone_of, mock_url, splunk):
    source = collector(collect_url="%s/records?total=70&limit=30" % mock_url, data_field="items",
                       pagination_type="response_body", response_attribute="next_url")
    answer = post_test(splunk, name=clone_of(source.stanza))
    assert answer["ok"] is True and [e["page"] for e in answer["exchanges"]] == [1, 2]
    assert answer["records_total"] == 60 and len(answer["records"]) == 20
    assert "Stopped after 2 pages of collect_url: the run would ask for page 3." in answer["notes"]
    # The page names the cuts from this key: it never has to recognise a sentence among the notes.
    assert answer["cut_short"] == ["Stopped after 2 pages of collect_url: the run would ask for page 3."]


def test_a_mistyped_next_page_attribute_is_noted_and_a_null_value_at_the_right_one_is_not(mock_url, splunk):
    note = ("Paging stopped after page 1 of collect_url: the first response had nothing at response_attribute. "
            "This may be the only page; if the API has more, check response_attribute.")
    paging = {"pagination_type": "response_body"}
    answer = post_test(splunk, settings=dict(paging, collect_url="%s/records?total=70&limit=30" % mock_url,
                                             data_field="items", response_attribute="next_ur"))
    assert answer["ok"] is True, answer["message"]
    assert len(answer["exchanges"]) == 1 and answer["records_total"] == 30
    assert answer["notes"] == [note, "20 of 30 records are shown."]
    assert answer["cut_short"] == []
    # With data_field blank the record is the body itself, which shows the premise: the mock's only
    # page holds next_url, as null. The name is right there, so there is nothing to note.
    answer = post_test(splunk, settings=dict(paging, collect_url="%s/records?total=2" % mock_url,
                                             data_field="", response_attribute="next_url"))
    assert answer["ok"] is True, answer["message"]
    [record] = answer["records"]
    assert '"next_url": null' in record["text"], record["text"]
    assert answer["notes"] == [] and answer["cut_short"] == []


def test_records_against_a_least_keys_order_are_noted_and_in_order_for_greatest_are_not(mock_url, splunk):
    answer = post_test(splunk, settings={"collect_url": "%s/records?total=5" % mock_url, "data_field": "items",
                                         "state_tracking": "true", "state_update_expression": "high=epoch,low=epoch",
                                         "state_merge_expression": "high=greatest,low=least"})
    # The premise: the mock lists the oldest first, which is greatest's order and against least's.
    epochs = [json.loads(record["text"])["epoch"] for record in answer["records"]]
    assert len(epochs) == 5 and epochs == sorted(set(epochs)), epochs
    assert answer["ok"] is True and answer["message"] == "Test finished: 1 request, 5 records."
    assert answer["notes"] == [
        "State key low: the records are not in the order least needs: the largest value first, over all pages. In "
        "another order, a run that fails part-way or stops at a page limit can make the next run skip records or "
        "collect some again. Ask the API for that order, for example with a sort parameter."]
    assert answer["cut_short"] == [] and answer["messages"] == []


def test_a_failing_answer_shows_its_status_and_every_retry_is_marked(collector, clone_of, mock_url, splunk):
    source = collector(collect_url="%s/status/503" % mock_url, retry_type="static", retry_codes="503",
                       retry_limit="1", retry_interval_ms="100")
    answer = post_test(splunk, name=clone_of(source.stanza))
    assert answer["ok"] is False and "HTTP 503" in answer["message"]
    assert [(e["retry"], e["response"]["status"]) for e in answer["exchanges"]] == [(0, 503), (1, 503)]
    assert answer["exchanges"][0]["error"] and answer["records_total"] == 0


# ----------------------------------------------------- settings that are not saved

def test_unsaved_settings_are_tested_hiding_secrets_and_showing_safe_headers_and_index_nothing(
        account, mock_url, splunk, search, target):
    from splk.sandbox import new_name
    marker = new_name("rcmark")
    key = "ak-live-" + marker
    name, _ = account.create(authentication="none", secrets={"k": key})
    settings = {
        "collect_url": "%s/echo?marker=%s" % (mock_url, marker), "account": name, "data_field": "headers",
        "collect_headers": json.dumps([{"name": "X-Api-Key", "value": "${secret:k}"},
                                       {"name": "X-Trace", "value": "trace-" + marker},
                                       {"name": "X-Other", "value": "other-1"}]),
        "safe_headers": "x-trace",
    }
    answer = post_test(splunk, settings=settings)
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    shown = headers_of(sent["request"])
    assert shown["x-api-key"] == MASK and shown["x-other"] == MASK and shown["x-trace"] == "trace-" + marker
    assert marker in sent["request"]["url"]
    # The mock echoes the key back in a record: it is masked there too.
    assert answer["records_total"] == 1 and key not in json.dumps(answer)
    # The record is the headers the mock received: a sample shows every field (safe_headers is about
    # the request and response headers only), and hides one whose name says it holds a secret.
    echoed = answer["records"][0]["text"]
    # The marker is in a header, so the searches below would find an event that was indexed.
    assert '"x-trace": "trace-%s"' % marker in echoed and '"x-other": "other-1"' in echoed, echoed
    assert '"x-api-key": "%s"' % MASK in echoed, echoed
    time.sleep(20)
    assert count_events(search, 'index=* "%s"' % marker) == 0
    assert count_events(search, 'index=_internal source=*restcollector.log "%s"' % marker) == 0


def test_a_test_that_hides_values_shows_names_and_no_value_on_a_real_splunk(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rchide")
    # The mock echoes the request headers into the record: the marker is sent in a header listed in safe_headers,
    # in the query and in the body.
    settings = {
        "collect_url": "%s/echo?marker=%s" % (mock_url, marker), "collect_method": "post_with_body",
        "data_field": "headers", "safe_headers": "x-trace", "collect_body": json.dumps({"q": marker, "n": 41}),
        "collect_headers": json.dumps([{"name": "X-Trace", "value": marker}])}
    # The premise: without the option the marker is shown in each of the four places.
    plain = post_test(splunk, settings=settings)
    assert plain["ok"] is True and plain["values_hidden"] is False, plain
    [sent] = plain["exchanges"]
    for place in (sent["request"]["url"], sent["request"]["body"], headers_of(sent["request"])["x-trace"],
                  plain["records"][0]["text"]):
        assert marker in place, plain
    answer = post_test(splunk, settings=settings, hide_values=True)
    assert answer["ok"] is True and answer["values_hidden"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["url"] == "%s/echo?marker=%s" % (mock_url, MASK)
    assert json.loads(sent["request"]["body"]) == {"q": MASK, "n": MASK}
    shown = headers_of(sent["request"])
    assert shown["x-trace"] == MASK and shown["content-type"] == "application/json"
    record = {k.lower(): v for k, v in json.loads(answer["records"][0]["text"]).items()}
    assert record["x-trace"] == MASK and set(record.values()) == {MASK}, record
    assert marker not in json.dumps(answer)


def test_a_token_in_a_link_of_a_record_is_hidden_and_the_rest_of_the_link_shown(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rclink")
    # The mock echoes the request headers into the record, so the record holds a link whose token
    # is no account secret: only the rule for a parameter's name can hide it. The header itself is
    # not one of the shown ones, so the marker is nowhere else in the answer.
    link = "https://api.example.invalid/x?page=2&access_token=%s&sort=name" % marker
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "data_field": "headers",
        "collect_headers": json.dumps([{"name": "X-Next", "value": link}])})
    assert answer["ok"] is True, answer
    record = json.loads(answer["records"][0]["text"])
    assert {k.lower(): v for k, v in record.items()}["x-next"] == \
        "https://api.example.invalid/x?page=2&access_token=%s&sort=name" % MASK, record
    assert marker not in json.dumps(answer)


def test_xml_carried_in_a_json_string_is_shown_with_its_secrets_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcxml")
    xml = '<r id="5" password="%s two"><token>%s</token></r>' % (marker, marker)
    shown = '<r id="5" password="%s"><token>%s</token></r>' % (MASK, MASK)
    # The mock echoes the request headers as a JSON object: with them as the record, the XML of a
    # header is a string inside JSON, and so it is in the JSON body that is sent.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "headers",
        "collect_headers": json.dumps([{"name": "X-Doc", "value": xml},
                                       {"name": "X-Cut", "value": "<r><password>%s" % marker}]),
        "collect_body": json.dumps({"payload": xml, "help": "send <token> as a header", "id": 7})})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert json.loads(sent["request"]["body"]) == \
        {"payload": shown, "help": "send <token>%s" % MASK, "id": 7}, sent["request"]
    record = {k.lower(): v for k, v in json.loads(answer["records"][0]["text"]).items()}
    assert record["x-doc"] == shown and record["x-cut"] == "<r><password>%s" % MASK, record
    assert marker not in json.dumps(answer)


def test_json_and_pairs_carried_in_a_json_string_are_shown_with_their_secrets_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcjson")
    doc = json.dumps({"password": "%s two" % marker, "id": 5})
    note = "login failed: password: %s" % marker
    shown = {"doc": '{"password": "%s", "id": 5}' % MASK, "note": "login failed: password: %s" % MASK}
    # The mock echoes the request headers as a JSON object: with them as the record, the text of a
    # header is a string inside JSON, and so it is in the JSON body that is sent.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "headers",
        "collect_headers": json.dumps([{"name": "X-Doc", "value": doc}, {"name": "X-Note", "value": note}]),
        "collect_body": json.dumps({"doc": doc, "note": note, "id": 7})})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert json.loads(sent["request"]["body"]) == dict(shown, id=7), sent["request"]
    record = {k.lower(): v for k, v in json.loads(answer["records"][0]["text"]).items()}
    assert record["x-doc"] == shown["doc"] and record["x-note"] == shown["note"], record
    assert marker not in json.dumps(answer)


def test_name_and_value_pairs_are_shown_with_their_values_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcpair")
    pair = json.dumps({"name": "password", "value": marker})
    entry = '<r><entry key="api_key">%s</entry><b>eu</b></r>'
    shown = {"pair": '{"name": "password", "value": "%s"}' % MASK, "entry": entry % MASK}
    # "API key", a display name, is read as api_key: in a pair, a "name: value" note and a link's parameter.
    settings = [{"name": "password", "value": marker}, {"name": "API key", "value": marker},
                {"name": "region", "value": "eu"}]
    hidden = [{"name": "password", "value": MASK}, {"name": "API key", "value": MASK},
              {"name": "region", "value": "eu"}]
    note = "login failed: API key: %s"
    # The mock echoes the request headers as the record: each header's text is a string inside JSON.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo?API%%20key=%s&page=2" % (mock_url, marker), "collect_method": "post_with_body",
        "data_field": "headers",
        "collect_headers": json.dumps([{"name": "X-Pair", "value": pair},
                                       {"name": "X-Entry", "value": entry % marker},
                                       {"name": "X-Note", "value": note % marker}]),
        "collect_body": json.dumps({"pair": pair, "entry": entry % marker, "note": note % marker,
                                    "settings": settings})})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["url"] == "%s/echo?API%%20key=%s&page=2" % (mock_url, MASK), sent["request"]
    assert json.loads(sent["request"]["body"]) == dict(shown, note=note % MASK, settings=hidden), sent["request"]
    record = {k.lower(): v for k, v in json.loads(answer["records"][0]["text"]).items()}
    assert record["x-pair"] == shown["pair"] and record["x-entry"] == shown["entry"], record
    assert record["x-note"] == note % MASK, record
    assert marker not in json.dumps(answer)
    # And with the pairs in the body itself, which comes back as the record: one JSON string.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": json.dumps({"settings": settings})})
    assert answer["ok"] is True, answer
    assert marker not in json.dumps(answer)
    assert "eu" in answer["records"][0]["text"] and MASK in answer["records"][0]["text"], answer["records"]


def test_xml_that_stops_inside_a_password_element_is_shown_with_it_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rccut")
    shown = "<q><user>bob</user><password>%s" % MASK
    # The mock echoes the body as a JSON string, and that string alone is the record: it is not
    # JSON to the masking (it starts with a quote), so it is read as text, as a cut XML answer is.
    # Its closing quote stands after the opening tag, so it is hidden with the value.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": "<q><user>bob</user><password>%s" % marker})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["body"] == shown, sent["request"]
    assert [r["text"] for r in answer["records"]] == ['"' + shown], answer["records"]
    assert marker not in json.dumps(answer)


def test_a_password_that_starts_with_and_holds_separators_is_hidden_whole(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcsep")
    shown = "user=bob password=%s id=5" % MASK
    # The mock echoes the body as a JSON string, so the record is read as text too.
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": "user=bob password=&%s;<%sx id=5" % (marker, marker)})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["body"] == shown, sent["request"]
    assert [r["text"] for r in answer["records"]] == ['"%s"' % shown], answer["records"]
    assert marker not in json.dumps(answer)


def test_text_straight_behind_the_closing_quote_of_a_password_is_hidden_with_it(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcquote")
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": 'user=bob password="%s"%sx id=5' % (marker, marker)})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["body"] == 'user=bob password="%s id=5' % MASK, sent["request"]
    # The mock echoes the body as a JSON string, so the record is read as text too: its quotes are escaped there.
    assert [r["text"] for r in answer["records"]] == ['"user=bob password=%s id=5"' % MASK], answer["records"]
    assert marker not in json.dumps(answer)


def test_xml_that_nests_a_secret_in_a_token_element_is_shown_with_all_it_holds_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcnest")
    shown = "<q><user>bob</user><token>%s</token><id>5</id></q>" % MASK
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": "<q><user>bob</user><token><value>%s</value></token><id>5</id></q>" % marker})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["body"] == shown, sent["request"]
    assert [r["text"] for r in answer["records"]] == ['"%s"' % shown], answer["records"]
    assert marker not in json.dumps(answer)


def test_json_percent_encoded_in_a_parameter_is_shown_with_its_secret_hidden(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcenc")

    def encoded(text):
        return urllib.parse.quote(text, safe="")

    # A webhook's whole document in one form field, and a JSON filter in the query: the secret is one
    # the account does not store, so only its field's name can hide it.
    sent = encoded('{"password":"%s","id":5}' % marker)
    hidden = encoded('{"password":"') + MASK + encoded('","id":5}')
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo?filter=%s" % (mock_url, sent), "collect_method": "post_with_body",
        "data_field": "headers",
        "collect_headers": json.dumps([{"name": "Content-Type", "value": "application/x-www-form-urlencoded"},
                                       {"name": "X-Doc", "value": "payload=" + sent}]),
        "collect_body": 'payload=%s&filter={"token":"%s"}&b=2' % (sent, marker)})
    assert answer["ok"] is True, answer
    [request] = [exchange["request"] for exchange in answer["exchanges"]]
    assert request["url"] == "%s/echo?filter=%s" % (mock_url, hidden), request
    assert request["body"] == 'payload=%s&filter={"token":"%s"}&b=2' % (hidden, MASK), request
    # The mock echoes the request headers as the record: the header's text is a string inside JSON.
    record = {k.lower(): v for k, v in json.loads(answer["records"][0]["text"]).items()}
    assert record["x-doc"] == "payload=" + hidden, record
    assert marker not in json.dumps(answer)


def test_a_range_is_taken_as_given(splunk, mock_url):
    answer = post_test(splunk, settings={"collect_url": "%s/records?total=2" % mock_url, "data_field": "items"},
                      earliest=1700000000, latest="1700003600")
    assert answer["range"] == {"earliest": 1700000000, "latest": 1700003600}
    assert answer["ok"] is True and answer["records_total"] == 2


# -------------------------------------------------------------------- refusals

def test_a_user_without_admin_or_sc_admin_is_refused_and_no_request_is_sent(
        collector, clone_of, mock_url, sandbox, splunk):
    source = collector(collect_url="%s/records?total=2" % mock_url)
    clone = clone_of(source.stanza)
    user, password = sandbox.create_user(roles=["user"], label="rc_plain")
    client = splunk.as_user(user, password)
    for body in ({"name": clone}, {"settings": {"collect_url": mock_url + "/records"}}):
        status, text = refused(lambda: post_test(client, **body))
        assert status == 403 and text == FORBIDDEN, (body, status, text)


def test_a_url_a_real_run_refuses_is_a_400_naming_the_setting(splunk):
    status, text = refused(lambda: post_test(splunk, settings={"collect_url": "http://api.example.invalid/x"}))
    assert status == 400 and "collect_url" in text and "https://" in text and "api.example.invalid" not in text


def test_bad_requests_are_refused_with_their_status(splunk):
    cases = [({"name": "splktest_no_such_collector"}, 404), ({}, 400), ({"name": 5}, 400),
             ({"settings": []}, 400), ({"settings": {"nope": "x"}}, 400), ({"settings": {"collect_url": 5}}, 400),
             ({"name": "x", "extra": 1}, 400), ({"settings": {"collect_url": "https://a.example.invalid/"},
                                                  "earliest": -1}, 400),
             ({"settings": {"collect_url": "https://a.example.invalid/"}, "earliest": 1.5}, 400),
             ({"settings": {"collect_url": "https://a.example.invalid/"}, "earliest": 20, "latest": 10}, 400),
             ({"settings": {"collect_url": "https://a.example.invalid/", "safe_headers": "X Trace"}}, 400),
             ({"settings": {"collect_url": "https://a.example.invalid/"}, "hide_values": "yes"}, 400)]
    for body, status in cases:
        code, text = refused(lambda: post_test(splunk, **body))
        assert code == status and text, (list(body), code, text)


def test_only_post_is_answered_and_no_session_is_401(target, splunk):
    import ssl
    import urllib.error
    import urllib.request
    code, text = refused(lambda: splunk.request("GET", ENDPOINT))
    assert code in (404, 405), (code, text)
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    request = urllib.request.Request(target.base_url + ENDPOINT + "?output_mode=json", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as info:
        urllib.request.urlopen(request, context=context, timeout=30)
    assert info.value.code == 401


def test_a_private_key_is_hidden_by_its_name(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcpkey")
    listed = new_name("rcakey")  # an access key is not on the list: it shows that the echo came back
    pem = "-----BEGIN PRIVATE KEY-----\n%s\n-----END PRIVATE KEY-----" % marker
    # The note is last: in the record, which is this body as one JSON string, its value runs to the end.
    body = {"access_key": listed, "private_key": pem, "privateKey": marker, "private_key_id": marker,
            "note": "new private key: %s" % marker}
    shown = {"access_key": listed, "private_key": MASK, "privateKey": MASK, "private_key_id": MASK,
             "note": "new private key: %s" % MASK}
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo?private_key=%s&page=2" % (mock_url, marker),
        "collect_method": "post_with_body", "data_field": "body", "collect_body": json.dumps(body)})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert sent["request"]["url"] == "%s/echo?private_key=%s&page=2" % (mock_url, MASK), sent["request"]
    assert json.loads(sent["request"]["body"]) == shown, sent["request"]
    assert listed in answer["records"][0]["text"] and MASK in answer["records"][0]["text"], answer["records"]
    assert marker not in json.dumps(answer)


def test_a_private_key_block_is_hidden_under_any_name(mock_url, splunk):
    from splk.sandbox import new_name
    marker = new_name("rcpkey")
    listed = new_name("rcakey")  # behind the cut block: it shows that only the rest of that value is hidden
    # Put together here: no file holds a block for secret scanning to flag.
    begin, end = ("%s%s PRIVATE KEY%s" % ("-" * 5, word, "-" * 5) for word in ("BEGIN", "END"))
    body = {"pem": "\n".join((begin, marker, end)), "note": "\n".join((begin, marker)), "access_key": listed}
    shown = {"pem": MASK, "note": MASK, "access_key": listed}
    answer = post_test(splunk, settings={
        "collect_url": "%s/echo" % mock_url, "collect_method": "post_with_body", "data_field": "body",
        "collect_body": json.dumps(body)})
    assert answer["ok"] is True, answer
    [sent] = answer["exchanges"]
    assert json.loads(sent["request"]["body"]) == shown, sent["request"]
    # The record is the body the API received, as one string of JSON.
    assert json.loads(json.loads(answer["records"][0]["text"])) == shown, answer["records"]
    assert marker not in json.dumps(answer) and "PRIVATE KEY" not in json.dumps(answer)
