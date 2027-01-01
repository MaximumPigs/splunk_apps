"""Live tests for restcollector on the dev Splunk.

The unit suite proves the logic; these prove the packaged input is registered,
runs under splunkd's Python, validates when a stanza is saved and indexes what
the README promises. The tests that call an API use the owner's mock (see
conftest.py); the requests come from Splunk, so a test reads only what was
indexed (``/echo`` shows what the collector sent). Stanzas are created through
``sandbox`` and deleted afterwards.
"""
import base64
import calendar
import json
import time
import urllib.parse

import pytest

from splk.rest import SplunkError

SCHEME = "restcollector"

LOCAL_TIME_RANGE = '[{"name":"group","value":"param"},{"name":"since","value":"${earliest}"},{"name":"until","value":"${latest}"}]'


def basic_credential(user, password):
    return base64.b64encode(("%s:%s" % (user, password)).encode("utf-8")).decode("ascii")


def encode(**query):
    return urllib.parse.urlencode(query)


# ------------------------------------------------------------ validation

REFUSED = [
    ("plain http", {"collect_url": "http://example.invalid/x"}, "collect_url", "https://"),
    ("user info", {"collect_url": "https://user:pw@example.invalid/x"}, "collect_url", "user name"),
    ("not a url", {"collect_url": "example.invalid/x"}, "collect_url", "https://"),
    ("next parameter with an equals sign", {"collect_url": "https://example.invalid/x",
                                            "pagination_type": "response_body", "response_attribute": "next",
                                            "next_parameter": "cur=sor"}, "next_parameter",
     "request parameter name"),
    ("timeout zero", {"collect_url": "https://example.invalid/x", "request_timeout": "0"}, "request_timeout", "1 to 300"),
    ("timeout too high", {"collect_url": "https://example.invalid/x", "request_timeout": "301"}, "request_timeout", "1 to 300"),
    ("timeout text", {"collect_url": "https://example.invalid/x", "request_timeout": "abc"}, "request_timeout", "1 to 300"),
    ("unknown method", {"collect_url": "https://example.invalid/x", "collect_method": "put"}, "collect_method", "post_with_body"),
    ("other without verb", {"collect_url": "https://example.invalid/x", "collect_method": "other"}, "collect_verb", "required"),
    ("malformed params", {"collect_url": "https://example.invalid/x", "collect_params": "[oops"}, "collect_params", "JSON array"),
    ("refused header", {"collect_url": "https://example.invalid/x",
                        "collect_headers": '[{"name":"Authorization","value":"x"}]'}, "collect_headers", "not accepted"),
    ("a bad account name", {"collect_url": "https://example.invalid/x", "account": "a b"}, "account",
     "1 to 64 letters, digits, _ or -"),
    ("an account that does not exist", {"collect_url": "https://example.invalid/x",
                                        "account": "splktest_no_such_account"}, "account",
     "no account named splktest_no_such_account exists; create it first"),
    ("a secret without an account", {"collect_url": "https://example.invalid/x",
                                     "collect_headers": '[{"name":"X-A","value":"${secret:k}"}]'},
     "collect_headers", "needs an account"),
    ("password outside the sign-in", {"collect_url": "https://example.invalid/x",
                                      "collect_headers": '[{"name":"X-A","value":"${password}"}]'},
     "collect_headers", "login_body"),
    ("cron interval", {"collect_url": "https://example.invalid/x", "interval": "*/5 * * * *"}, "interval", "cron"),
    ("unknown placeholder", {"collect_url": "https://example.invalid/x?a=${nope}"}, "collect_url", "position"),
    ("time filter on text", {"collect_url": "https://example.invalid/x",
                             "collect_params": '[{"name":"a","value":"${\'abc\'|iso8601}"}]'},
     "collect_params", "iso8601 needs a time in epoch seconds"),
    ("placeholder that puts a space in the url", {"collect_url": "https://example.invalid/x/${'a b'}"},
     "collect_url", "must not contain spaces"),
    ("dunder name", {"collect_url": "https://example.invalid/x", "collect_method": "post_with_body",
                     "collect_body": "${earliest.__class__}"}, "collect_body", "position"),
    ("field after earliest", {"collect_url": "https://example.invalid/x?a=${earliest.ms}"},
     "collect_url", "no fields"),
    ("placeholder in the host", {"collect_url": "https://example.invalid${latest}/x"},
     "collect_url", "before the first placeholder"),
    ("unknown pagination type", {"collect_url": "https://example.invalid/x", "pagination_type": "sideways"},
     "pagination_type", "must be one of"),
    ("body paging without an attribute", {"collect_url": "https://example.invalid/x",
                                          "pagination_type": "response_body"},
     "response_attribute", "required"),
    ("page limit over the ceiling", {"collect_url": "https://example.invalid/x",
                                     "pagination_type": "rfc5988", "page_limit": "1001"},
     "page_limit", "0 to 1000"),
    ("last page expression that does not parse", {"collect_url": "https://example.invalid/x",
                                                  "pagination_type": "response_body",
                                                  "response_attribute": "next",
                                                  "last_page_expression": "more = false"},
     "last_page_expression", "position"),
    ("token needs a login account", {"collect_url": "https://example.invalid/x",
                                     "collect_headers": '[{"name":"X-A","value":"${token}"}]'},
     "collect_headers", "authentication = login"),
    ("unknown discover type", {"collect_url": "https://example.invalid/x", "discover_type": "sideways"},
     "discover_type", "must be one of"),
    ("http_request without a discover url", {"collect_url": "https://example.invalid/x",
                                             "discover_type": "http_request"}, "discover_url", "required"),
    ("discover url over http", {"collect_url": "https://example.invalid/x", "discover_type": "http_request",
                                "discover_url": "http://example.invalid/items"}, "discover_url", "https://"),
    ("discover items that are not JSON", {"collect_url": "https://example.invalid/${id}",
                                          "discover_type": "item_list", "discover_items": "[oops"},
     "discover_items", "JSON array"),
    ("id without a discover type", {"collect_url": "https://example.invalid/${id}"}, "collect_url",
     "discover_type"),
    ("secret without a name", {"collect_url": "https://example.invalid/x?a=${secret}"}, "collect_url",
     "${secret:<name>}"),
    ("retry limit over the ceiling", {"collect_url": "https://example.invalid/x", "retry_limit": "21"},
     "retry_limit", "0 to 20"),
    ("a 2xx retry code", {"collect_url": "https://example.invalid/x", "retry_codes": "503,200"},
     "retry_codes", "a 2xx answer is never retried; remove 200"),
    ("retry wait ceiling under the first wait", {"collect_url": "https://example.invalid/x",
                                                 "retry_interval_ms": "5000", "retry_max_interval_ms": "1000"},
     "retry_max_interval_ms", "at least retry_interval_ms"),
    ("data field for text", {"collect_url": "https://example.invalid/${id}", "discover_type": "http_request",
                             "discover_url": "https://example.invalid/items", "discover_response_format": "text",
                             "discover_data_field": "items"}, "discover_data_field", "must be blank"),
]


@pytest.mark.parametrize("label,settings,setting,words", REFUSED, ids=[r[0] for r in REFUSED])
def test_a_bad_setting_is_refused_naming_it_and_no_stanza_is_created(sandbox, target, splunk, scheme_registered,
                                                                       label, settings, setting, words):
    """Saving a collector with a wrong setting fails with a message that names the setting."""
    settings = dict(settings, index=target.test_index)
    settings.setdefault("interval", "3600")
    stanza = None
    with pytest.raises(SplunkError) as info:
        stanza = sandbox.create_modinput("restcollector", SCHEME, label="bad", **settings)
    text = info.value.body or str(info.value)
    assert setting in text, text
    assert words in text, text
    assert "example.invalid" not in text and "user:pw" not in text, text
    found = splunk.request("GET", "/servicesNS/-/-/data/inputs/%s" % SCHEME, {"count": 0})
    assert [e["name"] for e in found.get("entry", []) if e["name"].startswith("splktest_")] == []
    assert stanza is None


def test_an_unresolvable_host_is_logged_once_per_run_without_the_address(collector, collector_log):
    """A collector whose host does not exist logs one clear ERROR line and never the URL.
    (.invalid is reserved and never resolves, so no traffic leaves the dev Splunk.)"""
    c = collector(collect_url="https://no-such-host.example.invalid/private/path?token=abc123")
    lines = collector_log(c, wait=150)
    assert lines, "no restcollector.log line for %s within 150 s" % c.stanza
    first = lines[0]
    assert "ERROR" in first and "failed: the host name could not be resolved" in first
    for secret in ("no-such-host", "example.invalid", "private", "abc123", "token"):
        assert secret not in "\n".join(lines)


# ------------------------------------------------------- against the mock

def test_one_event_per_record_with_fields_extracted(collector, events, mock_url):
    """A bare-array response is one JSON event per record, with the stanza's source and sourcetype."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=5, group="g1", wrap="none")))
    rows = events(c, 5, fields=("id", "name", "group", "epoch", "value"))
    assert len(rows) == 5
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3, 4, 5]
    assert {r["group"] for r in rows} == {"g1"}
    assert {r["sourcetype"] for r in rows} == {"restcollector"}
    assert {r["source"] for r in rows} == {c.source}
    assert {r["name"] for r in rows} == {"record-%05d" % n for n in range(1, 6)}
    assert sorted(int(r["epoch"]) for r in rows)[0] == sorted(int(r["epoch"]) for r in rows)[-1], \
        "every event of a run carries the run's time"


def test_data_field_selects_the_records_inside_a_wrapped_response(collector, events, mock_url):
    """data_field = items turns the wrapped page into one event per record, not one event for the page."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=3, group="g2")), data_field="items")
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert all(json.loads(r["_raw"])["group"] == "g2" for r in rows)
    assert not any("total_pages" in r["_raw"] for r in rows)


def test_first_run_covers_one_interval_and_the_url_wins(collector, events, mock_url):
    """The first run covers one interval ending now, the URL's own group beats the parameter,
    and the event's time is the end of the range."""
    c = collector(collect_url="%s/echo?group=url" % mock_url, collect_params=LOCAL_TIME_RANGE,
                  data_field="query", interval="3600")
    (row,) = events(c, 1, fields=("group", "since", "until"))
    assert row["group"] == "url"
    assert int(row["until"]) - int(row["since"]) == 3600
    assert int(float(row["epoch"])) == int(row["until"])


def test_each_run_starts_where_the_last_ended(collector, events, mock_url):
    """The second run's earliest is the first run's latest, so no window is skipped or repeated."""
    c = collector(collect_url="%s/echo" % mock_url, collect_params=LOCAL_TIME_RANGE,
                  data_field="query", interval="60")
    first, second = events(c, 2, timeout=300, fields=("since", "until"))[:2]
    assert second["since"] == first["until"]
    assert int(second["until"]) > int(first["until"])


def test_a_templated_header_is_sent_with_the_run_time(collector, events, mock_url):
    """${latest} in a header value is replaced by a whole-number epoch."""
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers.x-rc-test",
                  collect_headers='[{"name":"X-Rc-Test","value":"${latest}"}]')
    (row,) = events(c, 1)
    assert json.loads(row["_raw"]) == str(int(float(row["epoch"])))


def test_post_with_body_sends_the_substituted_body(collector, events, mock_url):
    """post_with_body POSTs collect_body with the placeholders replaced."""
    c = collector(collect_url="%s/echo" % mock_url, collect_method="post_with_body",
                  collect_body='{"from": ${earliest}, "to": ${latest}}', interval="600")
    (row,) = events(c, 1)
    # The echo returns the whole request; read just what the README promises.
    echoed = json.loads(row["_raw"])
    assert echoed["method"] == "POST"
    body = json.loads(echoed["body"])
    assert body["to"] - body["from"] == 600
    assert echoed["headers"]["content-type"].startswith("application/json")


def test_a_json_filtered_value_keeps_a_json_body_valid(collector, events, mock_url):
    """${...|json} escapes a quote and a backslash, so the body the API receives is valid JSON
    that holds the value (without the filter it would not be)."""
    body = r"""{"p":"${'say \"hi\" C:\\dir'|json}"}"""
    c = collector(collect_url="%s/echo" % mock_url, collect_method="post_with_body",
                  collect_body=body, interval="600")
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert json.loads(echoed["body"]) == {"p": 'say "hi" C:\\dir'}
    assert echoed["headers"]["content-type"].startswith("application/json")


def test_a_response_that_is_not_json_is_one_raw_event(collector, events, mock_url):
    """A plain-text response is indexed as a single event holding the text."""
    c = collector(collect_url="%s/items?%s" % (mock_url, encode(format="text", count=3)))
    (row,) = events(c, 1)
    assert row["_raw"].splitlines() == ["item-1", "item-2", "item-3"]


def test_an_error_status_indexes_nothing_and_logs_one_line_without_the_address(collector, collector_log, events, mock_url, search, target):
    """HTTP 500 logs an ERROR line naming the collector and the status, never the URL or query values."""
    c = collector(collect_url="%s/status/500?%s" % (mock_url, encode(marker="q-secret-31337")))
    lines = collector_log(c, wait=150)
    assert lines, "no log line for %s within 150 s" % c.stanza
    assert "ERROR" in lines[0] and "HTTP 500" in lines[0]
    joined = "\n".join(lines)
    assert "q-secret-31337" not in joined and "/status" not in joined
    assert mock_url.split("//", 1)[1].split("/", 1)[0] not in joined
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"


def test_formatted_times_and_filters_are_sent(collector, events, mock_url):
    """${earliest}/${latest} formatted as ISO 8601, epoch milliseconds and a strftime date, a
    url-encoded value in the URL, and a conditional parameter that comes out empty and is not sent."""
    params = json.dumps([
        {"name": "since", "value": "${earliest|iso8601}"},
        {"name": "until", "value": "${latest|epoch_ms}"},
        {"name": "day", "value": '${earliest|strftime("%Y-%m-%d")}'},
        {"name": "never", "value": "${if earliest < 0 then 'x'}"},
        {"name": "flag", "value": ""},
    ])
    c = collector(collect_url="%s/echo?q=${'a b&c'|urlencode}" % mock_url, collect_params=params,
                  data_field="query", interval="3600")
    (row,) = events(c, 1, fields=("q", "since", "until", "day", "never", "flag"))
    query = json.loads(row["_raw"])
    since = calendar.timegm(time.strptime(query["since"], "%Y-%m-%dT%H:%M:%SZ"))
    assert int(query["until"]) % 1000 == 0
    assert int(query["until"]) // 1000 - since == 3600
    assert query["day"] == query["since"][:10]
    assert query["q"] == "a b&c"
    assert query["flag"] == ""
    assert "never" not in query


def test_filters_in_headers_and_an_empty_header_is_not_sent(collector, events, mock_url):
    """A base64 header, a default() header and a header whose placeholder renders empty."""
    headers = json.dumps([
        {"name": "X-Rc-Basic", "value": "${'user:pw'|base64}"},
        {"name": "X-Rc-Default", "value": "${if earliest < 0 then 'x' else ''|default('fallback')}"},
        {"name": "X-Rc-Gone", "value": "${if earliest < 0 then 'x'}"},
        {"name": "X-Rc-Literal", "value": "$${earliest}"},
    ])
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers", collect_headers=headers)
    (row,) = events(c, 1)
    echoed = json.loads(row["_raw"])
    assert echoed["x-rc-basic"] == "dXNlcjpwdw=="
    assert echoed["x-rc-default"] == "fallback"
    assert echoed["x-rc-literal"] == "${earliest}"
    assert "x-rc-gone" not in echoed


# ------------------------------------------------------------ pagination

def run_summary(collector_log, c, wait=240):
    """The end-of-run INFO line of a collector, once it is logged, and every line so far."""
    deadline = time.time() + wait
    lines = []
    while time.time() < deadline:
        lines = collector_log(c)
        done = [line for line in lines if " INFO " in line and " record" in line]
        if done:
            return done[0], lines
        time.sleep(5)
    pytest.fail("%s: no end-of-run line within %d s; the lines were:\n%s" % (c.stanza, wait, "\n".join(lines)))


def count_text(count, noun):
    """A count as the end-of-run line writes it: '1 record', '3 records'."""
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


def indexed_ids(events, c, count):
    """The sorted ids of the collector's events, once ``count`` of them are searchable: the run's
    end line can reach _internal before its events reach the index."""
    return sorted(int(r["id"]) for r in events(c, count, fields=("id",)))


PAGED = {"total": 12, "limit": 5}

PAGING_CASES = [
    ("body, next url", dict(pagination_type="response_body", response_attribute="next_url"), PAGED, 12, 3),
    ("header, next url", dict(pagination_type="response_header", response_attribute="X-Next-Url"), PAGED, 12, 3),
    ("body, cursor by parameter", dict(pagination_type="response_body", response_attribute="next",
                                       next_parameter="cursor"), PAGED, 12, 3),
    ("header, cursor by parameter", dict(pagination_type="response_header",
                                         response_attribute="X-Next-Cursor", next_parameter="cursor"),
     PAGED, 12, 3),
    ("rfc5988", dict(pagination_type="rfc5988"), PAGED, 12, 3),
    ("offset and limit", dict(pagination_type="offset_limit", zero_based_index="true", record_limit="5",
                              total_record_field="total"), {"total": 12}, 12, 3),
    ("page and size", dict(pagination_type="page_size", record_limit="5", total_page_field="total_pages"),
     {"total": 12}, 12, 3),
    ("offset and limit, no total, short last page", dict(pagination_type="offset_limit",
                                                         zero_based_index="true", record_limit="5"),
     {"total": 12}, 12, 3),
]


@pytest.mark.parametrize("label,settings,query,count,pages", PAGING_CASES, ids=[c[0] for c in PAGING_CASES])
def test_every_record_of_every_page_is_indexed_once(collector, collector_log, events, mock_url, label,
                                                    settings, query, count, pages):
    """Each pagination type pages through the mock's /records: ids 1..N, each once, in `pages` requests."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(**query)), data_field="items", **settings)
    summary, lines = run_summary(collector_log, c)
    assert "%s, %s" % (count_text(count, "record"), count_text(pages, "page")) in summary, lines
    assert indexed_ids(events, c, count) == list(range(1, count + 1))
    assert not [line for line in lines if "WARNING" in line or "ERROR" in line], lines


def test_stop_on_empty_results_ends_an_api_that_never_says_it_is_done(collector, collector_log, events,
                                                                      mock_url):
    """endless=1: the API always claims another page. Two full pages, one short, one empty: the run stops."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=7, limit=5, endless=1)),
                  data_field="items", pagination_type="response_body", response_attribute="next_url")
    summary, lines = run_summary(collector_log, c)
    assert "7 records, 3 pages" in summary
    assert indexed_ids(events, c, 7) == list(range(1, 8))
    assert not [line for line in lines if "WARNING" in line or "ERROR" in line]


def test_page_limit_stops_the_run_with_a_warning_and_keeps_what_was_collected(collector, collector_log,
                                                                              events, mock_url):
    """page_limit = 2 of 3 pages: 10 events, a WARNING that pages were left, and no address in the log."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(**PAGED)), data_field="items",
                  pagination_type="response_body", response_attribute="next_url", page_limit="2")
    summary, lines = run_summary(collector_log, c)
    assert "10 records, 2 pages" in summary
    warnings = [line for line in lines if "WARNING" in line]
    assert len(warnings) == 1 and "stopped after 2 pages (page_limit)" in warnings[0]
    assert indexed_ids(events, c, 10) == list(range(1, 11))
    assert mock_url.split("//", 1)[1] not in "\n".join(lines)


def test_a_next_link_that_repeats_the_current_page_stops_the_run(collector, collector_log, events, mock_url):
    """repeat_cursor=1: the API's next link is the page just fetched. The run stops with a WARNING
    after the second page instead of looping, and the range moves on."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=12, limit=5, repeat_cursor=1)),
                  data_field="items", pagination_type="rfc5988", current_relation="self")
    summary, lines = run_summary(collector_log, c)
    assert "10 records, 2 pages" in summary
    assert any("WARNING" in line and "repeated one already requested" in line for line in lines)
    assert len(indexed_ids(events, c, 10)) == 10


def test_a_cursor_handed_back_under_next_parameter_stops_the_run(collector, collector_log, events, mock_url):
    """repeat_cursor=1 with cursor=0 already in the URL: the API hands back the 0 the first request
    sent, so the run stops after page 1 with the repeat WARNING instead of asking for it again."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=12, limit=5, cursor=0,
                                                                  repeat_cursor=1)),
                  data_field="items", pagination_type="response_body", response_attribute="next",
                  next_parameter="cursor")
    summary, lines = run_summary(collector_log, c)
    assert "5 records, 1 page in" in summary, lines
    assert any("WARNING" in line and "repeated one already requested" in line for line in lines), lines
    assert indexed_ids(events, c, 5) == [1, 2, 3, 4, 5]


def test_a_run_of_one_record_and_one_page_says_so_in_the_singular(collector, collector_log, events, mock_url):
    """The end-of-run line an admin reads says '1 record, 1 page', not '1 records, 1 pages'."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=1, limit=5)), data_field="items",
                  pagination_type="response_body", response_attribute="no.such.attribute")
    summary, lines = run_summary(collector_log, c)
    assert "GET 1 record, 1 page in" in summary, lines
    assert indexed_ids(events, c, 1) == [1]


def test_a_missing_next_page_attribute_ends_the_run_normally(collector, collector_log, events, mock_url):
    """An attribute the response does not have means the first page is the last: its records are
    indexed, the run succeeds and nothing is logged as a problem."""
    c = collector(collect_url="%s/records?%s" % (mock_url, encode(total=12, limit=5)), data_field="items",
                  pagination_type="response_body", response_attribute="no.such.attribute")
    summary, lines = run_summary(collector_log, c)
    assert "5 records, 1 page in" in summary
    assert indexed_ids(events, c, 5) == [1, 2, 3, 4, 5]
    assert not [line for line in lines if "WARNING" in line or "ERROR" in line]


def test_a_next_link_under_a_key_with_a_dot_in_its_name_is_followed(collector, collector_log, events,
                                                                  mock_url):
    """OData's `@odata.nextLink`: /echo sends the parameter of that name back under `query`, so the
    first answer links to a second and the second, without the key, is the last."""
    url = "%s/echo?%s" % (mock_url, encode(**{"id": 1, "@odata.nextLink": "/echo?id=2"}))
    c = collector(collect_url=url, data_field="query", pagination_type="response_body",
                  response_attribute="query.@odata.nextLink")
    summary, lines = run_summary(collector_log, c)
    assert "2 records, 2 pages" in summary, lines
    assert indexed_ids(events, c, 2) == [1, 2]
    assert not [line for line in lines if "WARNING" in line or "ERROR" in line], lines


# ---------------------------------------------------------- authentication

def read_all_logs(search):
    rows = search("search index=_internal source=*restcollector.log | table _raw", earliest="-2h", latest="+1d")
    return "\n".join(row["_raw"] for row in rows)


def wait_for_marker(collector_log, c, marker, timeout=240):
    """The collector's log lines once one holds ``marker``."""
    deadline = time.time() + timeout
    lines = []
    while time.time() < deadline:
        lines = collector_log(c)
        if any(marker in line for line in lines):
            return lines
        time.sleep(5)
    pytest.fail("no log line with %r for %s within %d s; lines:\n%s" % (marker, c.stanza, timeout, "\n".join(lines)))


def test_basic_authentication_through_an_account_indexes_what_the_mock_returns(
        collector, events, mock_url, mock_credentials, account, search):
    """basic: the account holds the user name, the password is in storage/passwords under the
    account's realm, read through the bundled Splunk SDK (splunkd's access log shows its User-Agent)."""
    user, password = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password=password)
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    spl = ('search index=_internal sourcetype=splunkd_access '
           '"/storage/passwords/restcollector_account_%s%%3Apassword%%3A" | table _raw' % name)
    deadline = time.time() + 90
    while True:
        lines = [r["_raw"] for r in search(spl, earliest="-1h", latest="+1d")]
        if lines or time.time() > deadline:
            break
        time.sleep(5)  # the access log is monitored, so a line lands a few seconds late
    assert lines and all('"splunk-sdk-python/' in line for line in lines), lines


@pytest.mark.parametrize("label,extra,path", [
    ("attribute", {"token_attribute": "data.token"}, "/auth/login"),
    ("header", {"token_from_header": "X-Auth-Token"}, "/auth/login"),
    ("plain text", {}, "/auth/login?plain=1"),
    ("json body", {"token_attribute": "token",
                   "login_body": '{"username":"${username}","password":"${password}"}'}, "/auth/login"),
], ids=["attribute", "header", "plain-text", "json-body"])
def test_login_through_an_account_signs_in_once_and_sends_the_token(
        label, extra, path, collector, events, mock_url, mock_credentials, account, collector_log):
    """login: the token comes from an attribute, a header or the plain body, and the
    default Authorization: Bearer header carries it to /auth/bearer."""
    user, password = mock_credentials
    name, _ = account.create(authentication="login", username=user, password=password,
                             login_url=mock_url + path, **extra)
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, data_field="items", account=name)
    rows = events(c, 3, fields=("id",))
    assert sorted(int(r["id"]) for r in rows) == [1, 2, 3]
    assert not [line for line in collector_log(c) if "ERROR" in line]


def test_the_token_is_available_in_a_header(collector, events, mock_url, mock_credentials, account):
    """${token} in collect_headers reaches an API that reads the token from its own header."""
    user, password = mock_credentials
    name, _ = account.create(authentication="login", username=user, password=password,
                             login_url=mock_url + "/auth/login", token_attribute="data.token")
    c = collector(collect_url="%s/auth/bearer?header=x-api-token&total=2" % mock_url,
                  data_field="items", account=name,
                  collect_headers='[{"name":"X-Api-Token","value":"${token}"}]')
    assert len(events(c, 2)) == 2


def test_a_named_secret_of_an_account_is_sent_in_an_authorization_header(
        collector, events, mock_url, mock_credentials, account):
    """An API key is an account of type none holding a named secret, used as ${secret:<name>}."""
    user, password = mock_credentials
    name, answer = account.create(authentication="none",
                                  secrets={"apikey": basic_credential(user, password)})
    assert answer["account"]["secret_names"] == ["apikey"]
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name,
                  collect_headers=json.dumps([{"name": "Authorization", "value": "Basic ${secret:apikey}"}]))
    assert len(events(c, 3)) == 3


def test_two_collectors_share_an_account_and_a_replaced_password_reaches_both(
        collector, events, collector_log, mock_url, mock_credentials, account):
    """Both collectors authenticate through the one account; replacing its password changes what
    both send on their next run (the wrong password is refused by the mock)."""
    user, password = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password=password)
    first = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name,
                      interval="60")
    second = collector(collect_url="%s/auth/basic?total=2" % mock_url, data_field="items", account=name,
                       interval="60")
    assert len(events(first, 3)) == 3 and len(events(second, 2)) == 2
    changed = account.update(name, authentication="basic", username=user, password="wrong-password-0000")
    assert changed["account"]["password_set"] is True
    for c in (first, second):
        lines = wait_for_marker(collector_log, c, "HTTP 401 again after signing in again", timeout=300)
        assert "wrong-password-0000" not in "\n".join(lines)


def test_credentials_are_masked_in_events_and_logs_and_not_readable_from_conf(
        collector, events, mock_url, mock_credentials, account, search, target, splunk):
    """/echo reflects the request: the Authorization value is masked in the event, neither
    the password nor its base64 form is in the index or restcollector.log, and conf holds neither."""
    user, password = mock_credentials
    credential = basic_credential(user, password)
    name, _ = account.create(authentication="basic", username=user, password=password)
    c = collector(collect_url="%s/echo" % mock_url, data_field="headers", account=name)
    (row,) = events(c, 1)
    assert json.loads(row["_raw"])["authorization"] == "********"
    everything = "\n".join(r["_raw"] for r in search(
        'search index=%s source="%s" | table _raw' % (target.test_index, c.source), earliest="-1h", latest="+1d"))
    everything += read_all_logs(search)
    for value in (password, credential):
        assert value not in everything
    # The account and the input are read back through the places conf shows them.
    seen = ""
    for path in ("/servicesNS/-/-/configs/conf-inputs", "/servicesNS/-/-/data/inputs/restcollector",
                 "/servicesNS/nobody/restcollector/configs/conf-restcollector_accounts",
                 "/servicesNS/nobody/restcollector/configs/conf-passwords"):
        seen += json.dumps(splunk.request("GET", path, {"count": 0}))
    assert name in seen and c.stanza in seen
    assert password not in seen and credential not in seen


def test_a_wrong_stored_password_logs_one_clear_error_and_indexes_nothing(
        collector, collector_log, mock_url, mock_credentials, account, search, target):
    user, _ = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password="wrong-password-0000")
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name)
    lines = collector_log(c, wait=150)
    assert lines and "ERROR" in lines[0] and "HTTP 401 again after signing in again" in lines[0]
    assert "wrong-password-0000" not in "\n".join(lines)
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"


def test_a_missing_password_names_the_account_and_says_what_to_do(
        collector, collector_log, mock_url, mock_credentials, account, splunk):
    """The password entry is deleted behind the endpoint's back; the run fails before any request."""
    user, password = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password=password)
    splunk.request("DELETE", account.secret_path(name, "password"))
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name)
    lines = collector_log(c, wait=150)
    assert lines and ("collector %s: failed: the account %s has no password stored; set it on the account "
                      "(see the README's Accounts)" % (c.stanza, name)) in lines[0]


def test_an_account_deleted_by_hand_fails_the_next_run_naming_it(
        collector, events, collector_log, mock_url, mock_credentials, account, splunk):
    """The collector works, then its account's stanza is removed directly: the next run says which
    account is missing and what to do, and sends no request."""
    user, password = mock_credentials
    name, _ = account.create(authentication="basic", username=user, password=password)
    c = collector(collect_url="%s/auth/basic?total=3" % mock_url, data_field="items", account=name,
                  interval="60")
    assert len(events(c, 3)) == 3
    splunk.request("DELETE", account.conf_path(name))
    try:
        lines = wait_for_marker(collector_log, c, "does not exist; create it or change the collector's account",
                                timeout=300)
    finally:
        # The stanza was removed by hand, so the endpoint can no longer delete the account: its
        # secret is this test's residue, removed here.
        splunk.request("DELETE", account.secret_path(name, "password"))
    assert [line for line in lines if "the account %s does not exist" % name in line]


def test_a_refused_sign_in_logs_which_account_to_check(
        collector, collector_log, mock_url, mock_credentials, account):
    user, _ = mock_credentials
    name, _ = account.create(authentication="login", username=user, password="wrong-password-0000",
                             login_url=mock_url + "/auth/login", token_attribute="data.token")
    c = collector(collect_url="%s/auth/bearer?total=3" % mock_url, account=name)
    lines = collector_log(c, wait=150)
    assert lines and ("the sign-in request was refused (HTTP 401); check the user name and the password "
                      "of the account %s" % name) in lines[0]


def test_saving_a_collector_refuses_a_token_from_a_basic_account(sandbox, target, account, scheme_registered):
    """${token} needs an account that signs in: refused when the collector is saved, naming the setting."""
    name, _ = account.create(authentication="basic", username="someone", password="pw-for-the-test-1")
    with pytest.raises(SplunkError) as info:
        sandbox.create_modinput("restcollector", SCHEME, label="bad", index=target.test_index, interval="3600",
                                collect_url="https://example.invalid/x", account=name,
                                collect_headers='[{"name":"X-A","value":"${token}"}]')
    text = info.value.body or str(info.value)
    assert "collect_headers" in text and "authentication = login" in text, text


def test_a_role_that_can_list_passwords_but_is_not_admin_cannot_read_the_secrets(
        splunk, sandbox, account):
    """The README's claim for the [passwords] permissions: a role holding
    list_storage_passwords, which is not admin or sc_admin, cannot read this app's
    secrets, while an admin can."""
    name, _ = account.create(authentication="none", secrets={"apikey": "role-check-value-0000"})
    path = account.secret_path(name, "apikey")
    # The premise: the entry exists and an admin reads it.
    entry = splunk.request("GET", path)["entry"][0]["content"]
    assert entry["clear_password"] == "role-check-value-0000"
    role = sandbox.create_role(label="rc_lister", imported_roles="user")
    splunk.request("POST", "/services/authorization/roles/%s" % role,
                   {"capabilities": "list_storage_passwords"})
    user, password = sandbox.create_user(roles=[role], label="rc_lister")
    client = splunk.as_user(user, password)
    with pytest.raises(SplunkError) as info:
        client.request("GET", path)
    assert info.value.status in (403, 404)
    listed = client.request("GET", "/servicesNS/-/restcollector/storage/passwords", {"count": 0})
    assert "role-check-value-0000" not in json.dumps(listed)


# --------------------------------------------------------------- discover

def wait_for_line(collector_log, collector, marker, timeout=180):
    """The collector's log lines once one holds ``marker`` (the summary comes after the events)."""
    deadline = time.time() + timeout
    lines = []
    while time.time() < deadline:
        lines = collector_log(collector)
        if any(marker in line for line in lines):
            return lines
        time.sleep(5)
    pytest.fail("no log line with %r for %s within %d s; lines:\n%s" % (marker, collector.stanza, timeout,
                                                                     "\n".join(lines)))


def test_discover_by_http_request_collects_every_items_records(collector, events, collector_log, mock_url):
    """Discover pages through /items (3 items, 2 per page), then one collect per item: every item's
    records are indexed, the item's fields are added after the record's own, and the summary says so."""
    c = collector(discover_type="http_request", discover_url="%s/items?count=3&limit=2" % mock_url,
                  discover_data_field="items", discover_pagination_type="response_body",
                  discover_response_attribute="next_url",
                  collect_url="%s/records?total=2&wrap=none&group=${id|urlencode}" % mock_url)
    rows = events(c, 6)
    records = [json.loads(r["_raw"]) for r in rows]
    assert sorted(r["group"] for r in records) == ["item-1"] * 2 + ["item-2"] * 2 + ["item-3"] * 2
    assert sorted(r["id"] for r in records) == [1, 1, 1, 2, 2, 2], "the record's own id wins over the item's"
    assert {r["LogFile"] for r in records if r["group"] == "item-2"} == {"/logs/item-2.log"}
    lines = wait_for_line(collector_log, c, "discovered items")
    assert any("INFO" in line and "6 records from 3 discovered items" in line for line in lines), lines
    assert not [line for line in lines if "ERROR" in line or "WARNING" in line]
    assert mock_url.split("//", 1)[1].split("/", 1)[0] not in "\n".join(lines)


FORMATS = [
    ("ndjson", {"format": "ndjson"}, {"discover_response_format": "ndjson"}, "${id}"),
    ("xml", {"format": "xml"}, {"discover_response_format": "xml", "discover_data_field": "item"}, "${id}"),
    ("text", {"format": "text"}, {"discover_response_format": "text"}, "${id}"),
]


@pytest.mark.parametrize("label,query,settings,item", FORMATS, ids=[f[0] for f in FORMATS])
def test_each_discover_response_format_gives_the_items(collector, events, mock_url, label, query, settings, item):
    """ndjson, xml and text responses each give item-1 and item-2 (xml: the element's fields)."""
    c = collector(discover_type="http_request", discover_url="%s/items?%s" % (mock_url, encode(count=2, **query)),
                  collect_url="%s/records?total=1&wrap=none&group=%s" % (mock_url, item), **settings)
    rows = events(c, 2)
    assert sorted(json.loads(r["_raw"])["group"] for r in rows) == ["item-1", "item-2"]


def test_discover_item_field_takes_one_value_and_remove_discover_fields_leaves_fields_out(
        collector, events, mock_url):
    """discover_item_field=LogFile makes each record's LogFile the item; with object items,
    remove_discover_fields=Log* keeps LogFile out of the events while ${LogFile} still works."""
    c = collector(discover_type="http_request", discover_url="%s/items?count=2&format=ndjson" % mock_url,
                  discover_response_format="ndjson", discover_item_field="LogFile",
                  collect_url="%s/records?total=1&wrap=none&group=${id|urlencode}" % mock_url)
    rows = events(c, 2)
    assert sorted(json.loads(r["_raw"])["group"] for r in rows) == ["/logs/item-1.log", "/logs/item-2.log"]
    assert not any("LogFile" in r["_raw"] for r in rows), "a scalar item adds no fields"

    c = collector(discover_type="http_request", discover_url="%s/items?count=2" % mock_url,
                  discover_data_field="items", remove_discover_fields="Log*",
                  collect_url="%s/records?total=1&wrap=none&group=${LogFile|urlencode}" % mock_url)
    rows = events(c, 2)
    records = [json.loads(r["_raw"]) for r in rows]
    assert sorted(r["group"] for r in records) == ["/logs/item-1.log", "/logs/item-2.log"]
    assert not any("LogFile" in r for r in records)
    assert sorted(r["id"] for r in records) == [1, 1], "the record's own id still wins"


STATIC = [
    ("item_list", {"discover_type": "item_list", "discover_items": '["a", {"id": "b"}]'}),
    ("json_response", {"discover_type": "json_response", "discover_data_field": "r",
                       "discover_result": '{"r": [{"id": "a"}, {"id": "b"}]}'}),
]


@pytest.mark.parametrize("label,settings", STATIC, ids=[s[0] for s in STATIC])
def test_a_fixed_list_of_items_collects_once_per_item(collector, events, mock_url, label, settings):
    c = collector(collect_url="%s/records?total=1&wrap=none&group=${id|urlencode}" % mock_url, **settings)
    rows = events(c, 2)
    assert sorted(json.loads(r["_raw"])["group"] for r in rows) == ["a", "b"]


def test_one_failed_item_does_not_stop_the_others(collector, events, collector_log, mock_url):
    """The middle item answers HTTP 500: items 1 and 3 are indexed, one ERROR names item 2 and the
    status, the summary says the range was not moved, and no line holds the mock's address."""
    c = collector(discover_type="item_list",
                  discover_items='[{"code":"200","g":"a"},{"code":"500","g":"b"},{"code":"200","g":"c"}]',
                  collect_url="%s/status/${code}?total=2&wrap=none&group=${g}" % mock_url)
    rows = events(c, 4)
    assert sorted(json.loads(r["_raw"])["group"] for r in rows) == ["a", "a", "c", "c"]
    lines = wait_for_line(collector_log, c, "discovered items collected")
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 2, lines
    assert "item 2 of 3: failed: the server answered HTTP 500" in errors[0]
    assert ("2 of 3 discovered items collected, 1 failed; 4 records; the time range was not moved, "
            "so the next run covers it again for every item") in errors[1]
    assert mock_url.split("//", 1)[1].split("/", 1)[0] not in "\n".join(lines)


def test_an_item_that_cannot_be_sent_fails_alone_with_the_setting_and_position(
        collector, events, collector_log, mock_url):
    """JSON can spell a lone surrogate ("\\ud800"), which UTF-8 cannot carry: that item fails with
    the setting and position (it was "an unexpected error occurred (UnicodeEncodeError)"), and
    the others are indexed."""
    url = "%s/records?total=1&wrap=none&group=${id|urlencode}" % mock_url
    c = collector(discover_type="item_list", discover_items=r'["a","b\ud800","c"]', collect_url=url)
    rows = events(c, 2)
    assert sorted(json.loads(r["_raw"])["group"] for r in rows) == ["a", "c"]
    lines = wait_for_line(collector_log, c, "discovered items collected")
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 2, lines
    assert ("item 2 of 3 (id b?): failed: collect_url: position %d: the value is not valid text "
            "(it holds an unpaired surrogate) and cannot be sent" % (url.index("urlencode") + 1)
            ) in errors[0]


def test_discover_over_the_cap_fails_the_run_and_collects_nothing(collector, collector_log, mock_url, search, target):
    """1001 discovered items is more than a run can collect: one ERROR with the count, no collect, no event."""
    c = collector(discover_type="http_request", discover_url="%s/records?total=1001&wrap=none" % mock_url,
                  collect_url="%s/records?total=1&wrap=none&group=${id}" % mock_url)
    lines = wait_for_line(collector_log, c, "discover failed")
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 1 and "discover failed: found 1001 items, more than the 1000 a run can collect" in errors[0]
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    assert rows[0]["count"] == "0"


# ---------------------------------------------------------------- retries

def event_count(search, target, c):
    rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                  earliest="-1h", latest="+1d")
    return rows[0]["count"]


def test_a_failing_endpoint_is_retried_then_leaves_one_error_and_no_event(collector, collector_log, mock_url, search, target):
    """A 503 that never clears: one retry line, then one ERROR that names the request by its
    setting and says it gave up; no part of the address is logged and nothing is indexed."""
    c = collector(collect_url="%s/status/503?%s" % (mock_url, encode(marker="q-secret-31337")),
                  retry_type="static", retry_interval_ms="1000", retry_limit="1")
    lines = wait_for_line(collector_log, c, "gave up after 1 retry", timeout=150)
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 1, lines
    assert ("failed: the server answered HTTP 503 to the collect_url request; gave up after 1 retry"
            in errors[0])
    retries = [line for line in lines if "; retry " in line]
    assert len(retries) == 1 and " INFO " in retries[0]
    assert "the collect_url request was answered HTTP 503; retry 1 of 1 in 1.0 s" in retries[0]
    joined = "\n".join(lines)
    assert "q-secret-31337" not in joined and "/status" not in joined
    assert mock_url.split("//", 1)[1].split("/", 1)[0] not in joined
    assert event_count(search, target, c) == "0"


def test_an_endpoint_that_recovers_is_collected_after_retries(collector, events, collector_log, mock_url):
    """The mock answers 503 for a minute and then like /records: the run waits and retries until
    it succeeds, indexes every record once, logs the retries and no error."""
    until = int(time.time()) + 60
    c = collector(collect_url="%s/status/503?%s" % (mock_url, encode(
        total=3, wrap="none", fail_until=until)),
                  retry_type="static", retry_interval_ms="20000", retry_limit="8")
    rows = events(c, 3, timeout=240)
    assert len(rows) == 3
    lines = wait_for_line(collector_log, c, " retr", timeout=60)
    assert any("; retry " in line and " INFO " in line for line in lines), lines
    assert not [line for line in lines if " ERROR " in line], lines
    assert any("GET 3 records" in line and " retr" in line for line in lines), lines


def test_a_server_that_asks_for_a_long_wait_is_not_waited_for(collector, collector_log, mock_url, search, target):
    """Retry-After: 120 is more than the 20 seconds a run waits: one request, one ERROR that says
    so, nothing indexed."""
    c = collector(collect_url="%s/status/429?retry_after=120" % mock_url)
    lines = wait_for_line(collector_log, c, "the next run tries again", timeout=150)
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 1 and "the server asked to wait 120 s, more than the 20 s a run waits" in errors[0]
    assert not [line for line in lines if "; retry " in line], lines
    assert event_count(search, target, c) == "0"


# -------------------------------------------- the README's troubleshooting entries (item 217)

def test_a_certificate_that_is_not_trusted_is_one_error_line_and_never_retried(collector, collector_log, search,
                                                                                target):
    """README, Troubleshooting, Certificate errors. The dev Splunk's own management port carries
    Splunk's self-signed certificate; a GET to it (no account, so nothing is sent but the request, to the
    Splunk instance the app runs on) must fail verification: one ERROR with the TLS text, no retry line,
    no event, and neither the address, the port nor the path in the log. It depends on the dev Splunk's
    management port carrying a certificate the app does not trust (Splunk's own self-signed one)."""
    c = collector(collect_url="https://127.0.0.1:8089/services/server/info")
    lines = wait_for_line(collector_log, c, "certificate was not trusted", timeout=150)
    errors = [line for line in lines if " ERROR " in line]
    assert len(errors) == 1, lines
    assert ("failed: the TLS connection failed or the server's certificate was not trusted; "
            "check the certificate chain and the host name") in errors[0]
    assert not [line for line in lines if "; retry " in line], lines
    joined = "\n".join(lines)
    assert "127.0.0.1" not in joined and "8089" not in joined and "server/info" not in joined
    assert event_count(search, target, c) == "0"


def test_a_429_with_a_short_retry_after_is_waited_for_and_collected(collector, events, collector_log, mock_url):
    """README, Troubleshooting, 429: the mock answers 429 with Retry-After: 2 until 8 seconds from now.
    With the default retry settings the run waits as asked, retries, indexes the 3 records and logs
    the retry at INFO, naming HTTP 429, and no ERROR."""
    until = int(time.time()) + 8
    c = collector(collect_url="%s/status/429?%s" % (mock_url, encode(retry_after=2, fail_until=until,
                                                                      total=3, wrap="none")))
    rows = events(c, 3, timeout=240)
    assert len(rows) == 3
    lines = wait_for_line(collector_log, c, "GET 3 records", timeout=60)
    retries = [line for line in lines if "; retry " in line]
    assert retries and all(" INFO " in line and "answered HTTP 429" in line for line in retries), lines
    assert "the collect_url request was answered HTTP 429; retry 1 of 5 in 2.0 s" in retries[0], retries
    assert not [line for line in lines if " ERROR " in line], lines


def test_urlencode_in_collect_params_encodes_twice_and_an_unencoded_ampersand_splits_the_url(collector,
                                                                                            events, mock_url):
    """README, Troubleshooting, Encoding only part of a URL. /echo shows the query the mock received:
    a value encoded in the URL arrives whole, one encoded in collect_params arrives encoded twice
    (the app encodes parameters itself), and an unencoded `&` in the URL starts a new parameter."""
    params = json.dumps([{"name": "p", "value": "${'a b&c'|urlencode}"}, {"name": "r", "value": "a b&c"}])
    both = collector(collect_url="%s/echo?q=${'a b&c'|urlencode}" % mock_url, collect_params=params,
                     data_field="query")
    split = collector(collect_url="%s/echo?q=${'a&b'}" % mock_url, data_field="query")
    (row,) = events(both, 1)
    query = json.loads(row["_raw"])
    assert query["q"] == "a b&c"
    assert query["p"] == "a%20b%26c"
    assert query["r"] == "a b&c"
    (row,) = events(split, 1)
    query = json.loads(row["_raw"])
    assert query["q"] == "a" and "b" in query, query
