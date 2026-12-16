"""Unit tests for easyadmin_indexes_core: the index model and bulk updates.

The module imports nothing from Splunk; splunkd is replaced by FakeGateway, which holds indexes in
memory and records every write. The REST types are the ones observed on 10.6.1 (item 199):
currentDBSizeMB is a string, the sizes are ints, maxDataSize and maxHotBuckets are strings.
"""

import json
import logging

import pytest

import easyadmin_core as core
import easyadmin_indexes_core as ic


def index_content(**extra):
    content = {"datatype": "event", "disabled": False, "isInternal": False, "currentDBSizeMB": "1",
               "totalEventCount": 1200, "minTime": "2026-12-15T14:31:39+0000",
               "maxTime": "2026-12-16T01:00:00+0000", "homePath": "$SPLUNK_DB/x/db",
               "coldPath": "$SPLUNK_DB/x/colddb", "frozenTimePeriodInSecs": 188697600,
               "maxTotalDataSizeMB": 500000, "homePath.maxDataSizeMB": 0, "coldPath.maxDataSizeMB": 0,
               "maxDataSize": "auto", "maxHotBuckets": "3"}
    content.update(extra)
    return content


def entry(name, app="search", can_write=True, **extra):
    return {"name": name, "content": index_content(**extra), "acl": {"app": app, "can_write": can_write}}


class FakeGateway(object):
    """An in-memory stand-in for easyadmin_indexes_rest.IndexesGateway."""

    def __init__(self, entries=None, capabilities=("indexes_edit",), refuse=(), ignore=()):
        entries = entries if entries is not None else [entry("splk_test", app="easyadmin"), entry("main", app="system")]
        self.entries = dict((e["name"], e) for e in entries)
        self.context = {"username": "alice", "capabilities": list(capabilities), "roles": ["admin"]}
        self.refuse = dict(refuse) if not isinstance(refuse, dict) else refuse   # index -> message
        self.ignore = set(ignore)   # fields splunkd accepts and does not apply
        self.writes = []
        self.reads = []

    def list_indexes(self):
        return [dict(e) for e in self.entries.values()]

    def current_context(self):
        return self.context

    def get_index(self, name):
        self.reads.append(name)
        if name not in self.entries:
            raise core.GatewayError("Index %s was not found." % name, status=404)
        return self.entries[name]

    def update_index(self, app, name, postargs):
        if name in self.refuse:
            raise core.GatewayError(self.refuse[name], status=403)
        self.writes.append((app, name, dict(postargs)))
        for field, value in postargs.items():
            if field not in self.ignore:
                self.entries[name]["content"][field] = value


def change(index, field, value, previous):
    return {"index": index, "field": field, "value": value, "previous": previous}


def post(gateway, changes, user="alice"):
    return ic.handle_request("POST", json.dumps({"changes": changes}), gateway, user=user)


# ---------------------------------------------------------------- the model

def test_the_model_normalises_what_splunkd_sends():
    model = ic.build_model([entry("splk_test", app="easyadmin", currentDBSizeMB="12")],
                           {"username": "alice", "capabilities": ["indexes_edit"]}, now=1000)
    row = model["indexes"][0]
    assert row["name"] == "splk_test" and row["app"] == "easyadmin"
    assert row["size_mb"] == 12 and row["events"] == 1200
    assert row["earliest"] == 1797345099 and row["latest"] == 1797382800
    assert row["values"] == {"frozenTimePeriodInSecs": "188697600", "maxTotalDataSizeMB": "500000",
                             "homePath.maxDataSizeMB": "0", "coldPath.maxDataSizeMB": "0",
                             "maxDataSize": "auto", "maxHotBuckets": "3"}
    assert row["home_path"] == "$SPLUNK_DB/x/db" and row["cold_path"] == "$SPLUNK_DB/x/colddb"
    assert model["can_edit"] is True and model["user_name"] == "alice" and model["server_time"] == 1000
    assert [f["name"] for f in model["fields"]] == [
        "frozenTimePeriodInSecs", "maxTotalDataSizeMB", "homePath.maxDataSizeMB",
        "coldPath.maxDataSizeMB", "maxDataSize", "maxHotBuckets"]


def test_an_index_with_no_events_has_no_times():
    row = ic.build_model([entry("empty", minTime="", maxTime="")], {})["indexes"][0]
    assert row["earliest"] is None and row["latest"] is None


@pytest.mark.parametrize("bad", ["yesterday", "2026-12-15", "2026-13-45T00:00:00+0000", None, 5])
def test_a_malformed_time_is_none_not_an_error(bad):
    row = ic.build_model([entry("odd", minTime=bad)], {})["indexes"][0]
    assert row["earliest"] is None


def test_the_model_sorts_by_name_without_regard_to_case():
    names = [r["name"] for r in ic.build_model([entry("b"), entry("A"), entry("_x"), entry("a2")], {})["indexes"]]
    assert names == ["_x", "A", "a2", "b"]


def test_internal_is_the_underscore_or_splunkds_flag():
    rows = {r["name"]: r for r in ic.build_model(
        [entry("_audit"), entry("flagged", isInternal=True), entry("main"), entry("s", isInternal="1")], {})["indexes"]}
    assert [rows[n]["internal"] for n in ("_audit", "flagged", "main", "s")] == [True, True, False, True]


def test_metric_and_disabled_indexes_are_marked():
    rows = {r["name"]: r for r in ic.build_model(
        [entry("m", datatype="metric"), entry("d", disabled=True), entry("e")], {})["indexes"]}
    assert rows["m"]["datatype"] == "metric" and rows["e"]["datatype"] == "event"
    assert rows["d"]["disabled"] is True and rows["e"]["disabled"] is False


def test_the_page_can_edit_only_with_the_capability():
    with_cap = ic.build_model([entry("a")], {"capabilities": ["indexes_edit", "search"]})
    without = ic.build_model([entry("a")], {"capabilities": ["search"]})
    assert with_cap["can_edit"] is True and with_cap["indexes"][0]["editable"] is True
    assert without["can_edit"] is False and without["indexes"][0]["editable"] is False
    assert "indexes_edit" in without["indexes"][0]["reason"]


def test_an_index_the_caller_cannot_write_is_read_only_and_absence_fails_closed():
    context = {"capabilities": ["indexes_edit"]}
    locked = ic.build_model([entry("a", can_write=False)], context)["indexes"][0]
    assert locked["editable"] is False and locked["reason"]
    unknown = {"name": "b", "content": index_content(), "acl": {"app": "search"}}
    assert ic.build_model([unknown], context)["indexes"][0]["editable"] is False
    nothing = {"name": "c", "content": index_content()}
    assert ic.build_model([nothing], context)["indexes"][0]["editable"] is False


def test_a_missing_context_is_read_only():
    assert ic.build_model([entry("a")], None)["can_edit"] is False


def test_text_in_a_numeric_slot_does_not_crash_the_model():
    row = ic.build_model([entry("a", currentDBSizeMB="n/a", totalEventCount=None)], {})["indexes"][0]
    assert row["size_mb"] is None and row["events"] is None


# ---------------------------------------------------------------- parse_changes

KNOWN = ["splk_test", "main"]


def parse(*changes):
    return ic.parse_changes(list(changes), KNOWN)


def test_changes_group_by_index_in_first_seen_order():
    plan = parse(change("main", "maxHotBuckets", "5", "3"), change("splk_test", "maxDataSize", "750", "auto"),
                 change("main", "frozenTimePeriodInSecs", "100", "200"))
    assert list(plan) == ["main", "splk_test"]
    assert plan["main"] == {"maxHotBuckets": ("5", "3"), "frozenTimePeriodInSecs": ("100", "200")}


@pytest.mark.parametrize("raw, message", [
    ("nope", "must be a list"), ({}, "must be a list"), ([], "No changes"), (None, "must be a list"),
    (["x"], "not an object"),
])
def test_a_malformed_list_is_refused(raw, message):
    with pytest.raises(core.EasyAdminError, match=message):
        ic.parse_changes(raw, KNOWN)


def test_too_many_changes_are_refused():
    many = [change("main", "maxHotBuckets", "5", "3")] * (ic.MAX_CHANGES + 1)
    with pytest.raises(core.EasyAdminError, match="Too many changes"):
        ic.parse_changes(many, KNOWN)


@pytest.mark.parametrize("index", ["nope", "..", "main/../x", "", " main", "main\n", 5, None, "MAIN"])
def test_an_index_that_was_not_listed_is_refused(index):
    with pytest.raises(core.EasyAdminError):
        parse(change(index, "maxHotBuckets", "5", "3"))


@pytest.mark.parametrize("field", ["disabled", "homePath", "datatype", "", None, 5, "frozenTimePeriodInSecs "])
def test_a_field_this_app_does_not_edit_is_refused(field):
    with pytest.raises(core.EasyAdminError, match="not an index setting"):
        parse(change("main", field, "5", "3"))


@pytest.mark.parametrize("field, value, message", [
    ("frozenTimePeriodInSecs", "abc", "must be a whole number from 1 to 9,007,199,254,740,991"),
    ("frozenTimePeriodInSecs", "-5", "cannot be negative"),
    ("frozenTimePeriodInSecs", "-0", "cannot be negative"),
    ("frozenTimePeriodInSecs", "0", "must be at least 1"),
    ("frozenTimePeriodInSecs", "1.5", "must be a whole number"),
    ("frozenTimePeriodInSecs", "1e5", "must be a whole number"),
    ("frozenTimePeriodInSecs", "auto", "must be a whole number"),
    ("frozenTimePeriodInSecs", "9007199254740992", "is too large"),
    ("frozenTimePeriodInSecs", "٥", "must be a whole number"),   # an Arabic-Indic digit
    ("frozenTimePeriodInSecs", "5\n", "without surrounding spaces"),
    ("frozenTimePeriodInSecs", " 5", "without surrounding spaces"),
    ("frozenTimePeriodInSecs", "", "non-empty"),
    ("maxTotalDataSizeMB", "0", "must be at least 1"),
    ("homePath.maxDataSizeMB", "-1", "cannot be negative"),
    ("coldPath.maxDataSizeMB", "x", "must be a whole number from 0"),
    ("maxDataSize", "1048577", r"is too large \(at most 1,048,576\)"),
    ("maxDataSize", "0", "must be at least 1"),
    ("maxDataSize", "huge", "or auto, auto_high_volume"),
    ("maxDataSize", "AUTO", "or auto, auto_high_volume"),
    ("maxHotBuckets", "0", "must be at least 1"),
    ("maxHotBuckets", "auto_high_volume", "or auto"),
    ("maxHotBuckets", "-2", "cannot be negative"),
])
def test_a_value_splunkd_would_refuse_is_refused_here(field, value, message):
    with pytest.raises(core.EasyAdminError, match=message) as caught:
        parse(change("main", field, value, "1"))
    # The message says which index and which setting, so one bad value in a long list is found.
    assert "main" in str(caught.value) and "Change 1" in str(caught.value)


@pytest.mark.parametrize("field, value", [
    ("frozenTimePeriodInSecs", "1"), ("frozenTimePeriodInSecs", "9007199254740991"),
    ("maxTotalDataSizeMB", "1"), ("homePath.maxDataSizeMB", "0"), ("coldPath.maxDataSizeMB", "0"),
    ("maxDataSize", "auto"), ("maxDataSize", "auto_high_volume"), ("maxDataSize", "1"),
    ("maxDataSize", "1048576"), ("maxHotBuckets", "auto"), ("maxHotBuckets", "1"),
])
def test_the_edges_of_what_splunkd_takes_are_accepted(field, value):
    assert parse(change("main", field, value, "x"))["main"][field][0] == value


def test_a_leading_zero_is_dropped_so_it_reads_back_the_same():
    assert parse(change("main", "maxHotBuckets", "007", "3"))["main"]["maxHotBuckets"][0] == "7"


def test_previous_must_be_the_text_the_page_loaded():
    for previous in (None, 5, ["3"], "x" * (core.MAX_VALUE_LENGTH + 1)):
        with pytest.raises(core.EasyAdminError, match="previous"):
            parse(change("main", "maxHotBuckets", "5", previous))
    bare = {"index": "main", "field": "maxHotBuckets", "value": "5"}
    with pytest.raises(core.EasyAdminError, match="previous"):
        parse(bare)


def test_the_same_setting_twice_for_one_index_is_refused():
    with pytest.raises(core.EasyAdminError, match="twice"):
        parse(change("main", "maxHotBuckets", "5", "3"), change("main", "maxHotBuckets", "6", "3"))
    # The same setting on two indexes is two changes.
    assert len(parse(change("main", "maxHotBuckets", "5", "3"), change("splk_test", "maxHotBuckets", "5", "3"))) == 2


def test_a_value_that_is_not_a_string_is_refused():
    for value in (5, None, ["5"], {"a": 1}, True):
        with pytest.raises(core.EasyAdminError, match="must be a string"):
            parse(change("main", "maxHotBuckets", value, "3"))


# ---------------------------------------------------------------- submit

def test_a_write_goes_to_the_app_that_defines_the_index_not_one_from_the_page():
    gateway = FakeGateway()
    wire = change("splk_test", "maxHotBuckets", "5", "3")
    wire["app"] = "../../evil"   # a hostile page can send anything; it is never read
    status, body = post(gateway, [wire])
    assert status == 200 and body["updated"] == 1 and body["failed"] == 0
    assert gateway.writes == [("easyadmin", "splk_test", {"maxHotBuckets": "5"})]


def test_one_post_per_index_carries_all_its_settings():
    gateway = FakeGateway()
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "5", "3"),
                                  change("splk_test", "frozenTimePeriodInSecs", "300", "188697600"),
                                  change("main", "maxDataSize", "750", "auto")])
    assert status == 200 and body["updated"] == 2
    assert gateway.writes == [("easyadmin", "splk_test", {"maxHotBuckets": "5", "frozenTimePeriodInSecs": "300"}),
                              ("system", "main", {"maxDataSize": "750"})]
    assert gateway.entries["splk_test"]["content"]["frozenTimePeriodInSecs"] == "300"


def test_an_unchanged_index_is_not_written():
    gateway = FakeGateway()
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "3", "3")])
    assert (status, body["unchanged"], body["updated"]) == (200, 1, 0)
    assert gateway.writes == []
    assert body["results"][0]["status"] == "unchanged"


def test_a_value_changed_elsewhere_since_the_page_loaded_is_refused_for_that_index_only():
    gateway = FakeGateway()
    gateway.entries["main"]["content"]["maxHotBuckets"] = "9"
    status, body = post(gateway, [change("main", "maxHotBuckets", "5", "3"),
                                  change("splk_test", "maxHotBuckets", "5", "3")])
    assert status == 200 and body["updated"] == 1 and body["failed"] == 1
    refused = body["results"][0]
    assert refused["index"] == "main" and refused["status"] == "error"
    assert refused["message"] == "Changed elsewhere since the page loaded: maxHotBuckets. Reload and try again."
    assert gateway.writes == [("easyadmin", "splk_test", {"maxHotBuckets": "5"})]


def test_a_value_someone_else_already_set_to_the_requested_one_is_unchanged_not_a_conflict():
    gateway = FakeGateway()
    gateway.entries["main"]["content"]["maxHotBuckets"] = "5"
    status, body = post(gateway, [change("main", "maxHotBuckets", "5", "3")])
    assert (status, body["unchanged"], body["failed"]) == (200, 1, 0)
    assert gateway.writes == []


def test_an_index_the_caller_may_not_write_is_refused_even_if_the_page_offered_it():
    gateway = FakeGateway([entry("locked", can_write=False), entry("open")])
    status, body = post(gateway, [change("locked", "maxHotBuckets", "5", "3"), change("open", "maxHotBuckets", "5", "3")])
    assert status == 200 and body["failed"] == 1 and body["updated"] == 1
    assert "does not let your account" in body["results"][0]["message"]
    assert [w[1] for w in gateway.writes] == ["open"]


def test_splunkds_own_refusal_is_passed_through_and_does_not_stop_the_rest():
    gateway = FakeGateway(refuse={"splk_test": "You (user=bob) do not have permission to perform this "
                                               "operation (requires capability: indexes_edit)."})
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "5", "3"), change("main", "maxHotBuckets", "5", "3")])
    assert status == 200 and body["failed"] == 1 and body["updated"] == 1
    assert body["results"][0]["message"].endswith("requires capability: indexes_edit).")
    assert gateway.writes == [("system", "main", {"maxHotBuckets": "5"})]


def test_a_setting_splunkd_accepts_but_does_not_apply_is_reported_as_not_applied():
    gateway = FakeGateway(ignore=["maxHotBuckets"])
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "5", "3")])
    assert body["failed"] == 1 and body["updated"] == 0
    assert body["results"][0]["message"] == "Splunk did not apply maxHotBuckets as written."


def test_an_app_splunkd_could_not_have_named_is_not_written_to():
    for app in ("", "../x", "a b", "a/b", "x" * 101):
        gateway = FakeGateway([entry("odd", app=app)])
        status, body = post(gateway, [change("odd", "maxHotBuckets", "5", "3")])
        assert body["failed"] == 1 and gateway.writes == [], app


def test_the_allow_list_is_the_callers_own_list_so_a_hidden_index_is_refused_whole():
    gateway = FakeGateway()
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "5", "3"), change("secret", "maxHotBuckets", "5", "3")])
    assert status == 400 and "no index called" in body["messages"][0]["text"]
    assert gateway.writes == []   # one bad change refuses the whole request


def test_a_bad_value_refuses_the_whole_request_and_writes_nothing():
    gateway = FakeGateway()
    status, body = post(gateway, [change("splk_test", "maxHotBuckets", "5", "3"), change("main", "maxDataSize", "abc", "auto")])
    assert status == 400 and "main" in body["messages"][0]["text"] and "Change 2" in body["messages"][0]["text"]
    assert gateway.writes == []


def test_an_index_that_vanishes_between_the_list_and_the_write_is_reported():
    gateway = FakeGateway()
    original = gateway.get_index

    def gone(name):
        if name == "main":
            raise core.GatewayError("Index main was not found.", status=404)
        return original(name)
    gateway.get_index = gone
    status, body = post(gateway, [change("main", "maxHotBuckets", "5", "3")])
    assert body["failed"] == 1 and body["results"][0]["message"] == "Index main was not found."


def test_a_read_back_that_fails_after_the_write_reports_the_save_not_a_refusal(caplog):
    # The write went through; only the check after it failed. Calling that a refusal told the
    # person their change was not made and put a Not applied row beside the Applied one.
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    original = gateway.get_index

    def fails_after_write(name):
        if gateway.writes:
            raise core.GatewayError("splunkd returned HTTP 503", status=503)
        return original(name)
    gateway.get_index = fails_after_write
    status, body = post(gateway, [change("main", "maxHotBuckets", "5", "3")])
    assert status == 200 and body["updated"] == 1 and body["failed"] == 0
    assert body["results"][0]["status"] == "updated"
    assert body["results"][0]["message"].startswith("Saved, but Splunk could not be asked for the new value")
    assert "HTTP 503" in body["results"][0]["message"]
    lines = log_lines(caplog)
    assert lines[0] == (logging.INFO, 'user=alice action=edit_index app=system name="main" '
                                      'changed={"maxHotBuckets": ["3", "5"]}')
    # The second line is not an audit line, so Recent changes shows only the Applied row.
    assert len(lines) == 2 and not lines[1][1].startswith("user=")
    assert lines[1][0] == logging.WARNING and "could not be read back" in lines[1][1]


# ---------------------------------------------------------------- the audit log

def log_lines(caplog):
    return [(r.levelno, r.getMessage()) for r in caplog.records if r.name == "easyadmin"]


def test_a_save_is_one_audit_line_per_index_with_old_and_new_values(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    post(gateway, [change("splk_test", "maxHotBuckets", "5", "3"), change("splk_test", "maxDataSize", "750", "auto")], user="alice")
    assert log_lines(caplog) == [(logging.INFO,
        'user=alice action=edit_index app=easyadmin name="splk_test" '
        'changed={"maxDataSize": ["auto", "750"], "maxHotBuckets": ["3", "5"]}')]


def test_a_refusal_is_a_warning_with_the_same_lead(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    gateway.entries["main"]["content"]["maxHotBuckets"] = "9"
    post(gateway, [change("main", "maxHotBuckets", "5", "3")], user="alice")
    assert log_lines(caplog) == [(logging.WARNING,
        'user=alice action=edit_index app=system name="main" refused: Changed elsewhere since the page '
        'loaded: maxHotBuckets. Reload and try again.')]


def test_an_unchanged_index_logs_nothing(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    post(FakeGateway(), [change("main", "maxHotBuckets", "3", "3")])
    assert log_lines(caplog) == []


def test_a_name_with_a_quote_cannot_end_the_quoted_name_early(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    nasty = 'a" action=delete "b\\'
    gateway = FakeGateway([entry(nasty)])
    post(gateway, [change(nasty, "maxHotBuckets", "5", "3")])
    line = log_lines(caplog)[0][1]
    assert line.startswith('user=alice action=edit_index app=search name="a\\" action=delete \\"b\\\\" changed=')


def test_text_from_splunkd_cannot_break_the_audit_line(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway([entry("a", app="x\nforged line", can_write=False), entry("b")],
                          refuse={"b": "denied\nuser=root action=edit_index"})
    post(gateway, [change("a", "maxHotBuckets", "5", "3"), change("b", "maxHotBuckets", "5", "3")])
    lines = [m for _l, m in log_lines(caplog)]
    assert len(lines) == 2 and all("\n" not in m for m in lines)
    assert lines[0].startswith('user=alice action=edit_index app=unknown name="a" refused:')


# ---------------------------------------------------------------- handle_request

def test_get_returns_the_model():
    status, payload = ic.handle_request("get", None, FakeGateway())
    assert status == 200 and [r["name"] for r in payload["indexes"]] == ["main", "splk_test"]


def test_get_without_the_capability_is_still_the_list_read_only():
    status, payload = ic.handle_request("GET", None, FakeGateway(capabilities=("search",)))
    assert status == 200 and payload["can_edit"] is False


def test_a_post_over_the_size_cap_is_refused_before_it_is_read(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    body = "x" * (core.MAX_REQUEST_BYTES + 1)
    status, payload = ic.handle_request("POST", body, gateway, user="alice")
    assert status == 413 and gateway.reads == []
    assert "page=indexes" in log_lines(caplog)[0][1]


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "", None])
def test_other_methods_are_refused(method):
    status, payload = ic.handle_request(method, None, FakeGateway())
    assert status == 405


def test_a_listing_splunkd_refuses_is_passed_on():
    gateway = FakeGateway()

    def refuse():
        raise core.GatewayError("denied", status=403)
    gateway.list_indexes = refuse
    assert ic.handle_request("GET", None, gateway) == (403, core.error_payload("denied"))


def test_a_form_encoded_body_works_like_json():
    gateway = FakeGateway()
    from urllib.parse import urlencode
    body = urlencode({"changes": json.dumps([change("main", "maxHotBuckets", "5", "3")])})
    status, payload = ic.handle_request("POST", body, gateway, user="alice")
    assert status == 200 and payload["updated"] == 1
