"""Live tests of capture_response_headers and event_fields: real events indexed from the owner's
mock API, read back with SPL.

The mock answers /records with Content-Type, Cache-Control and Link, and X-Next-Cursor while more
pages remain. Collectors are sandbox (``splktest_``) objects.
"""
import json

import pytest

from splk.rest import SplunkError

COLLECTORS = "/services/restcollector/collectors"
MASK = "********"
SHOWN = ("accept", "content-length", "content-type", "user-agent", "host", "x-next-cursor")
FIELDS = ["response_headers.content-type", "response_headers.link", "response_headers.cache-control",
          "response_headers.x-next-cursor", "rc_status", "rc_id", "rc_end", "rc_ctype"]


def test_captured_headers_and_event_fields_are_indexed_and_no_unlisted_value_is(collector, events, collector_log, mock_url):
    c = collector(
        collect_url="%s/records?total=5&limit=3" % mock_url, data_field="items",
        pagination_type="response_header", response_attribute="X-Next-Cursor", next_parameter="cursor",
        safe_headers="X-Next-Cursor", capture_response_headers="true",
        event_fields=json.dumps([
            {"name": "rc_status", "value": "${response.status}"},
            {"name": "rc_id", "value": "id-${record.id}"},
            {"name": "rc_end", "value": "${latest|iso8601}"},
            # A header placeholder reads the name in any case, as HTTP does.
            {"name": "rc_ctype", "value": "${response.headers.Content-Type}"}]))
    rows = events(c, 5, fields=FIELDS)
    assert len(rows) == 5
    for row in rows:
        event = json.loads(row["_raw"])
        headers = event["response_headers"]
        assert headers["content-type"].startswith("application/json")
        assert row["response_headers.content-type"].startswith("application/json")
        assert row["response_headers.link"] == MASK and row["response_headers.cache-control"] == MASK
        # Whatever else the gateway added: only the allowed and listed names show a value.
        assert {name: value for name, value in headers.items() if name not in SHOWN} == \
            {name: MASK for name in headers if name not in SHOWN}
        assert row["rc_status"] == "200" and row["rc_id"] == "id-%s" % event["id"]
        assert row["rc_end"].endswith("Z")
        assert row["rc_ctype"].startswith("application/json")
    # Page 1 answered with a cursor; the cursor is listed, so it is shown.
    # A row has no such field when its page answered without a cursor, so read it with get.
    assert sum(1 for row in rows if row.get("response_headers.x-next-cursor") not in ("", None)) == 3
    assert all(json.loads(row["_raw"])["response_headers"]["x-next-cursor"] != MASK
               for row in rows if "x-next-cursor" in json.loads(row["_raw"])["response_headers"])
    assert not [line for line in collector_log(c) if " ERROR " in line]


def test_off_by_default_nothing_is_added(collector, events, mock_url):
    c = collector(collect_url="%s/records?total=2" % mock_url, data_field="items")
    for row in events(c, 2):
        assert "response_headers" not in json.loads(row["_raw"])


def test_item_fields_reach_event_fields_and_a_failing_template_leaves_only_its_field_out(
        collector, events, collector_log, mock_url):
    c = collector(
        discover_type="item_list", discover_items='[{"grp":"a"}]',
        collect_url="%s/records?total=2&group=${grp}" % mock_url, data_field="items",
        event_fields=json.dumps([{"name": "rc_group", "value": "${item.grp}"},
                                 {"name": "rc_bad", "value": "${record.group|iso8601}"}]))
    rows = events(c, 2, fields=("rc_group", "rc_bad"))
    assert [row["rc_group"] for row in rows] == ["a", "a"]
    assert all(not row.get("rc_bad") for row in rows)
    assert any("event_fields: rc_bad was left out of 2 event(s): position" in line
               for line in collector_log(c, wait=60))


def test_a_save_refuses_a_secret_in_event_fields_naming_the_setting_not_the_template(splunk, sandbox, mock_url):
    from splk.sandbox import modinput_name, new_name
    name = new_name("rcres")
    sandbox.track("modinput", modinput_name("restcollector", name.lower()))
    with pytest.raises(SplunkError) as info:
        splunk.request("POST", COLLECTORS, json_body={"action": "create", "name": name, "settings": {
            "collect_url": mock_url + "/records", "interval": "3600",
            "event_fields": json.dumps([{"name": "x", "value": "${secret:LEAKMARK}"}])}})
    assert info.value.status == 400
    body = info.value.body or ""
    assert "event_fields: entry 1 (x)" in body and "LEAKMARK" not in body
