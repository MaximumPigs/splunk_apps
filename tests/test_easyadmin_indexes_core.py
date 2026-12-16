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

    def __init__(self, entries=None, capabilities=("indexes_edit",), refuse=(), ignore=(), apps=None,
                 refuse_create=None):
        entries = entries if entries is not None else [entry("splk_test", app="easyadmin"), entry("main", app="system")]
        # apps: what /services/apps/local gives (name, content.label, content.disabled, acl.can_write)
        self.apps = list(apps) if apps is not None else [
            app_entry("search"), app_entry("easyadmin", label="Easy Admin"),
            app_entry("dmc", disabled=True), app_entry("launcher", can_write=False)]
        self.refuse_create = dict(refuse_create or {})   # index -> (status, message)
        self.creates = []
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

    def list_apps(self):
        return [dict(a) for a in self.apps]

    def create_index(self, app, postargs):
        name = postargs["name"]
        if name in self.refuse_create:
            status, message = self.refuse_create[name]
            raise core.GatewayError(message, status=status)
        if name.lower() in [n.lower() for n in self.entries]:
            raise core.GatewayError("An index with name=%s already exists" % name.lower(), status=409)
        self.creates.append((app, dict(postargs)))
        content = index_content(homePath="$SPLUNK_DB/%s/db" % name, coldPath="$SPLUNK_DB/%s/colddb" % name,
                                frozenTimePeriodInSecs=188697600, maxTotalDataSizeMB=500000,
                                maxHotBuckets="auto", maxDataSize="auto", totalEventCount=0,
                                currentDBSizeMB="0", minTime="", maxTime="")
        content["homePath.maxDataSizeMB"] = 0
        content["coldPath.maxDataSizeMB"] = 0
        for field, value in postargs.items():
            if field != "name" and field not in self.ignore:
                content[field] = int(value) if value.isdigit() and field in (
                    "frozenTimePeriodInSecs", "maxTotalDataSizeMB") else value
        self.entries[name] = {"name": name, "content": content, "acl": {"app": app, "can_write": True}}

    def update_index(self, app, name, postargs):
        if name in self.refuse:
            raise core.GatewayError(self.refuse[name], status=403)
        self.writes.append((app, name, dict(postargs)))
        for field, value in postargs.items():
            if field not in self.ignore:
                self.entries[name]["content"][field] = value


def app_entry(name, label=None, disabled=False, can_write=True):
    return {"name": name, "content": {"label": label or name, "disabled": disabled},
            "acl": {"can_write": can_write}}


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


# ================================================================ create and clone (item 200)
#
# What splunkd does was observed on 10.6.1 while planning this item: a create takes effect at once
# (no restart message), names are compared case-insensitively (409 for an existing one), `default`
# is accepted and rewrites the defaults of every index in that app, `kvstore` is reserved, 255
# characters are accepted and 256 refused, a disabled app answers 404.

def new_index(name, **extra):
    record = {"name": name, "datatype": "event", "app": "search", "clone_of": None, "values": {}}
    record.update(extra)
    return record


def post_new(gateway, new_indexes, changes=None, user="alice"):
    body = {"new_indexes": new_indexes}
    if changes is not None:
        body["changes"] = changes
    return ic.handle_request("POST", json.dumps(body), gateway, user=user)


def parse_new(raw, gateway=None):
    gateway = gateway or FakeGateway()
    return ic.parse_new_indexes(raw, gateway.list_indexes(), ic.creatable_apps(gateway.list_apps()))


# ---------------------------------------------------------------- the model offers apps

def test_the_model_offers_only_enabled_apps_the_caller_can_write_sorted_by_label():
    apps = FakeGateway().list_apps()
    model = ic.build_model([entry("a")], {"capabilities": ["indexes_edit"]}, apps=ic.creatable_apps(apps))
    assert model["apps"] == [{"name": "easyadmin", "label": "Easy Admin"}, {"name": "search", "label": "search"}]
    assert model["default_app"] == "search"
    assert model["max_new"] == 100 and model["name_max"] == 100


def test_an_app_with_no_can_write_is_not_offered_and_absence_fails_closed():
    apps = [app_entry("a"), {"name": "b", "content": {"label": "b", "disabled": False}, "acl": {}},
            {"name": "c", "content": {"label": "c"}}]
    assert [a["name"] for a in ic.creatable_apps(apps)] == ["a"]


def test_an_app_name_splunkd_could_not_have_given_is_not_offered():
    assert ic.creatable_apps([app_entry("a b"), app_entry("../x"), app_entry("ok-1.2")]) == [
        {"name": "ok-1.2", "label": "ok-1.2"}]


def test_the_default_app_is_search_else_the_first_offered_else_none():
    context = {"capabilities": ["indexes_edit"]}
    only = ic.build_model([], context, apps=[{"name": "zeta", "label": "Zeta"}])
    assert only["default_app"] == "zeta"
    none = ic.build_model([], context, apps=[])
    assert none["default_app"] is None and none["apps"] == []


def test_a_caller_who_cannot_edit_is_offered_no_app():
    model = ic.build_model([entry("a")], {"capabilities": ["search"]}, apps=[{"name": "search", "label": "s"}])
    assert model["apps"] == [] and model["default_app"] is None


def test_get_lists_apps_only_for_a_caller_who_can_edit():
    status, payload = ic.handle_request("GET", None, FakeGateway())
    assert status == 200 and [a["name"] for a in payload["apps"]] == ["easyadmin", "search"]
    status, payload = ic.handle_request("GET", None, FakeGateway(capabilities=("search",)))
    assert payload["apps"] == []


def test_an_app_list_that_fails_leaves_the_page_working_with_a_reason():
    gateway = FakeGateway()

    def refuse():
        raise core.GatewayError("denied by splunkd", status=403)
    gateway.list_apps = refuse
    status, payload = ic.handle_request("GET", None, gateway)
    assert status == 200 and payload["apps"] == [] and payload["indexes"]
    assert "denied by splunkd" in payload["apps_error"]


# ---------------------------------------------------------------- the name rules

@pytest.mark.parametrize("name", ["a", "0", "9lives", "my_index", "my-index", "a" * 100, "kvstore2", "xdefault",
                                  "splktest_ab-1"])
def test_names_splunkd_takes_are_accepted(name):
    assert parse_new([new_index(name)])[0]["name"] == name


@pytest.mark.parametrize("name, message", [
    ("", "must be a non-empty string"),
    ("a" * 101, "at most 100 characters"),
    ("Main2", "lower case"),
    ("MAIN", "lower case"),
    ("_x", "start with"),
    ("-x", "start with"),
    ("x.y", "lower-case letters, digits"),
    ("x y", "lower-case letters, digits"),
    ("x/y", "lower-case letters, digits"),
    ("x:y", "lower-case letters, digits"),
    ("\u00e9t\u00e9", "lower-case letters, digits"),
    ("x\n", "lower-case letters, digits"),
    ("default", "reserved"),
    ("kvstore", "reserved"),
])
def test_a_name_splunkd_refuses_or_would_misuse_is_refused_here(name, message):
    gateway = FakeGateway([entry("splk_test", app="easyadmin"),
                           entry("main", app="system", homePath="$SPLUNK_DB/defaultdb/db",
                                 coldPath="$SPLUNK_DB/defaultdb/colddb")])
    with pytest.raises(core.EasyAdminError) as caught:
        parse_new([new_index(name)], gateway)
    assert caught.value.status == 400 and message in str(caught.value)
    assert str(caught.value).startswith("New index 1:")


def test_a_name_in_use_is_that_indexs_refusal_not_the_requests():
    gateway = FakeGateway([entry("splk_test", app="easyadmin"),
                           entry("main", app="system", homePath="$SPLUNK_DB/defaultdb/db",
                                 coldPath="$SPLUNK_DB/defaultdb/colddb"), entry("Mixed")])
    parsed = parse_new([new_index("main"), new_index("fine"), new_index("mixed"), new_index("defaultdb")], gateway)
    assert parsed[0]["refuse"] == 'An index named "main" already exists.'
    assert "refuse" not in parsed[1]
    assert parsed[2]["refuse"] == 'An index named "mixed" already exists.'   # whatever the case
    assert parsed[3]["refuse"] == ('Splunk would keep this index in the folder $SPLUNK_DB/defaultdb, '
                                   'which index "main" already uses.')


def test_creating_a_name_in_use_fails_that_one_without_asking_splunkd_and_the_rest_are_created(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    status, body = post_new(gateway, [new_index("splk_test"), new_index("fresh")])
    assert status == 200
    assert body["results"][0] == {"index": "splk_test", "status": "error", "created": False,
                                  "message": 'Not created: An index named "splk_test" already exists.'}
    assert body["results"][1]["status"] == "created" and body["created"] == 1 and body["failed"] == 1
    assert [c[1]["name"] for c in gateway.creates] == ["fresh"]
    assert [lvl for lvl, _m in log_lines(caplog)] == [logging.WARNING, logging.INFO]


@pytest.mark.parametrize("name", [[1], {"a": 1}, 5, None, True, 1.5])
def test_a_name_that_is_not_text_is_a_400_not_a_crash(name):
    with pytest.raises(core.EasyAdminError, match="non-empty string") as caught:
        parse_new([new_index(name)])
    assert caught.value.status == 400
    status, body = post_new(FakeGateway(), [new_index(name)])
    assert status == 400


def test_a_name_twice_in_one_request_is_refused():
    with pytest.raises(core.EasyAdminError, match="named twice"):
        parse_new([new_index("one"), new_index("one")])


def test_name_problem_is_empty_for_a_good_name():
    assert ic.name_problem("fine", set(), []) == ""
    assert "already exists" in ic.name_problem("fine", {"fine"}, [])


def test_folder_owner_names_the_index_that_keeps_its_data_in_a_folder():
    rows = [entry("main", homePath="$SPLUNK_DB/defaultdb/db", coldPath="$SPLUNK_DB/defaultdb/colddb"),
            entry("other", homePath="$SPLUNK_DB/other/db", coldPath="/cold/audit/colddb")]
    assert ic.folder_owner("defaultdb", rows) == "main"
    assert ic.folder_owner("other2", rows) is None
    assert ic.folder_owner("audit", rows) is None   # only $SPLUNK_DB folders are the default's


# ---------------------------------------------------------------- the rest of a new index

def test_a_clone_and_a_new_index_parse_to_the_same_shape():
    parsed = parse_new([new_index("fresh", datatype="metric", app="easyadmin", values={"maxHotBuckets": "5"}),
                    new_index("copy", datatype=None, clone_of="splk_test", values={"frozenTimePeriodInSecs": "0086400"})])
    assert parsed[0] == {"name": "fresh", "datatype": "metric", "app": "easyadmin", "clone_of": None,
                         "values": {"maxHotBuckets": "5"}}
    assert parsed[1]["clone_of"] == "splk_test" and parsed[1]["datatype"] is None
    assert parsed[1]["values"] == {"frozenTimePeriodInSecs": "86400"}


def test_a_missing_list_is_no_new_indexes_and_a_malformed_one_is_refused():
    assert ic.parse_new_indexes(None, [], []) == []
    for raw in ("x", {"name": "a"}, [3], [None], ["a"]):
        with pytest.raises(core.EasyAdminError):
            ic.parse_new_indexes(raw, [], [])


def test_more_than_the_limit_of_new_indexes_are_refused():
    raw = [new_index("n%d" % i) for i in range(101)]
    with pytest.raises(core.EasyAdminError, match="Too many new indexes"):
        parse_new(raw)
    assert len(parse_new(raw[:100])) == 100


@pytest.mark.parametrize("extra, message", [
    ({"datatype": "nonsense"}, "datatype"),
    ({"datatype": None}, "datatype"),
    ({"datatype": 5}, "datatype"),
    ({"app": "dmc"}, "app"),            # disabled
    ({"app": "launcher"}, "app"),       # the caller cannot write it
    ({"app": "nosuch"}, "app"),
    ({"app": "../search"}, "app"),
    ({"app": None}, "app"),
    ({"clone_of": "nosuch"}, "clone_of"),
    ({"clone_of": 3}, "clone_of"),
    ({"clone_of": "splk_test"}, "datatype"),         # a clone takes the source's datatype
    ({"values": {"homePath": "/tmp/x"}}, "not an index setting"),
    ({"values": {"coldPath": "/tmp/x"}}, "not an index setting"),
    ({"values": {"maxHotBuckets": ""}}, "non-empty"),
    ({"values": {"maxHotBuckets": "0"}}, "at least 1"),
    ({"values": {"maxHotBuckets": "x"}}, "whole number"),
    ({"values": {"frozenTimePeriodInSecs": "-1"}}, "negative"),
    ({"values": {"frozenTimePeriodInSecs": "1\n2"}}, "control character"),
    ({"values": {"frozenTimePeriodInSecs": 5}}, "string"),
    ({"values": ["a"]}, "values"),
    ({"surprise": 1}, "not a new index field"),
])
def test_every_other_field_of_a_new_index_is_validated(extra, message):
    with pytest.raises(core.EasyAdminError, match=message) as caught:
        parse_new([new_index("fresh", **extra)])
    assert caught.value.status == 400


def test_a_clone_may_not_send_a_datatype_but_a_new_index_must():
    parse_new([new_index("copy", datatype=None, clone_of="splk_test")])
    with pytest.raises(core.EasyAdminError, match="datatype"):
        parse_new([new_index("fresh", datatype=None)])


# ---------------------------------------------------------------- creating

def test_a_new_index_is_created_with_its_datatype_and_settings_and_read_back(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway()
    status, body = post_new(gateway, [new_index("fresh", datatype="metric", app="easyadmin",
                                                values={"maxHotBuckets": "7", "frozenTimePeriodInSecs": "86400"})])
    assert status == 200
    assert body["created"] == 1 and body["failed"] == 0 and body["updated"] == 0
    assert body["results"] == [{"index": "fresh", "status": "created", "created": True, "message": ""}]
    app, postargs = gateway.creates[0]
    assert app == "easyadmin"
    assert postargs == {"name": "fresh", "datatype": "metric", "frozenTimePeriodInSecs": "86400", "maxHotBuckets": "7"}
    assert gateway.entries["fresh"]["acl"]["app"] == "easyadmin"
    assert log_lines(caplog) == [(logging.INFO,
        'user=alice action=create_index app=easyadmin name="fresh" datatype=metric clone_of=null '
        'values={"frozenTimePeriodInSecs": "86400", "maxHotBuckets": "7"}')]


def test_a_new_index_with_no_settings_sends_none_so_splunk_uses_its_defaults():
    gateway = FakeGateway()
    post_new(gateway, [new_index("fresh")])
    assert gateway.creates[0][1] == {"name": "fresh", "datatype": "event"}


def test_creates_go_before_edits_and_both_are_counted():
    gateway = FakeGateway()
    order = []
    create, update = gateway.create_index, gateway.update_index
    gateway.create_index = lambda app, args: (order.append("create"), create(app, args))[1]
    gateway.update_index = lambda app, name, args: (order.append("update"), update(app, name, args))[1]
    status, body = post_new(gateway, [new_index("fresh")],
                            changes=[change("main", "maxHotBuckets", "5", "3")])
    assert order == ["create", "update"]
    assert body["created"] == 1 and body["updated"] == 1 and body["failed"] == 0


def test_a_save_of_new_indexes_alone_needs_no_changes_but_an_empty_save_is_still_refused():
    status, body = post_new(FakeGateway(), [new_index("fresh")])
    assert status == 200
    status, body = ic.handle_request("POST", json.dumps({"changes": []}), FakeGateway())
    assert status == 400 and "No changes" in body["messages"][0]["text"]


def test_an_existing_name_found_at_save_time_fails_that_index_only():
    # Made elsewhere after the page loaded: the list the request was checked against was fresh,
    # so this is the race between that read and the write.
    gateway = FakeGateway(refuse_create={"b": (409, "An index with name=b already exists")})
    status, body = post_new(gateway, [new_index("a"), new_index("b"), new_index("c")])
    assert status == 200
    assert [r["status"] for r in body["results"]] == ["created", "error", "created"]
    assert body["results"][1]["created"] is False
    assert body["results"][1]["message"] == "Not created: An index with name=b already exists"
    assert body["created"] == 2 and body["failed"] == 1
    assert sorted(c[1]["name"] for c in gateway.creates) == ["a", "c"]


def test_splunkds_refusal_is_passed_on_and_logged_as_a_warning_with_the_same_lead(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway(refuse_create={"b": (403, "You do not have permission\nuser=root action=delete_index")})
    status, body = post_new(gateway, [new_index("b")])
    assert body["results"][0]["message"].startswith("Not created: You do not have permission")
    lines = log_lines(caplog)
    assert len(lines) == 1 and lines[0][0] == logging.WARNING and "\n" not in lines[0][1]
    assert lines[0][1].startswith('user=alice action=create_index app=search name="b" refused: ')


def test_a_name_with_a_quote_cannot_break_the_create_line(caplog):
    # A name like this is refused before it is logged; clone_of is an existing index and may carry one.
    caplog.set_level(logging.INFO, logger="easyadmin")
    nasty = 'a" action=delete "b\\'
    gateway = FakeGateway([entry(nasty, app="easyadmin")])
    post_new(gateway, [new_index("copy", datatype=None, clone_of=nasty)])
    line = log_lines(caplog)[0][1]
    assert line.startswith('user=alice action=create_index app=search name="copy" datatype=event '
                           'clone_of="a\\" action=delete \\"b\\\\" values=')


def test_a_clone_reads_its_source_at_save_time_and_takes_its_datatype():
    gateway = FakeGateway([entry("src", app="easyadmin", datatype="metric"), entry("main", app="system")])
    status, body = post_new(gateway, [new_index("src_copy", datatype=None, clone_of="src", app="easyadmin",
                                                values={"maxHotBuckets": "4"})])
    assert body["created"] == 1
    assert gateway.creates[0][1] == {"name": "src_copy", "datatype": "metric", "maxHotBuckets": "4"}
    assert "src" in gateway.reads


def test_a_clone_whose_source_has_gone_is_not_created():
    gateway = FakeGateway()
    original = gateway.get_index

    def gone(name):
        if name == "splk_test":
            raise core.GatewayError("Index splk_test was not found.", status=404)
        return original(name)
    gateway.get_index = gone
    status, body = post_new(gateway, [new_index("splk_test_copy", datatype=None, clone_of="splk_test")])
    assert body["failed"] == 1 and gateway.creates == []
    assert body["results"][0]["message"] == 'Not created: the index it copies, "splk_test", was not found.'


def test_a_setting_splunkd_accepts_and_does_not_apply_is_reported_though_the_index_exists(caplog):
    caplog.set_level(logging.INFO, logger="easyadmin")
    gateway = FakeGateway(ignore=("maxHotBuckets",))
    status, body = post_new(gateway, [new_index("fresh", values={"maxHotBuckets": "7"})])
    result = body["results"][0]
    assert result["status"] == "error" and result["created"] is True
    assert result["message"] == "Created, but Splunk did not apply maxHotBuckets as written."
    assert "fresh" in gateway.entries
    # The create itself is the audit line, so Recent changes shows it as applied.
    assert log_lines(caplog)[0][1].startswith('user=alice action=create_index app=search name="fresh"')


def test_a_read_back_that_fails_after_the_create_reports_it_as_created():
    gateway = FakeGateway()
    original = gateway.get_index

    def fails_after_create(name):
        if gateway.creates and name == "fresh":
            raise core.GatewayError("splunkd returned HTTP 503", status=503)
        return original(name)
    gateway.get_index = fails_after_create
    status, body = post_new(gateway, [new_index("fresh", values={"maxHotBuckets": "7"})])
    result = body["results"][0]
    assert result["status"] == "created" and result["created"] is True
    assert "could not be asked" in result["message"] and "HTTP 503" in result["message"]
    assert body["created"] == 1 and body["failed"] == 0


def test_a_bad_new_index_refuses_the_whole_request_and_writes_nothing():
    gateway = FakeGateway()
    status, body = post_new(gateway, [new_index("good"), new_index("Bad")],
                            changes=[change("main", "maxHotBuckets", "5", "3")])
    assert status == 400 and gateway.creates == [] and gateway.writes == []
    status, body = post_new(gateway, [new_index("good")], changes=[change("main", "maxHotBuckets", "x", "3")])
    assert status == 400 and gateway.creates == [] and gateway.writes == []


def test_the_apps_are_listed_once_and_only_when_something_is_created():
    gateway = FakeGateway()
    calls = []
    original = gateway.list_apps
    gateway.list_apps = lambda: (calls.append(1), original())[1]
    post(gateway, [change("main", "maxHotBuckets", "5", "3")])
    assert calls == []
    post_new(gateway, [new_index("a"), new_index("b")])
    assert calls == [1]


def test_an_app_list_that_fails_at_save_time_refuses_the_request_not_a_guess():
    gateway = FakeGateway()

    def refuse():
        raise core.GatewayError("denied", status=403)
    gateway.list_apps = refuse
    status, body = post_new(gateway, [new_index("a")])
    assert status == 403 and gateway.creates == []


def test_new_indexes_in_a_form_encoded_body_are_read_like_json():
    from urllib.parse import urlencode
    gateway = FakeGateway()
    body = urlencode({"new_indexes": json.dumps([new_index("fresh")])})
    status, payload = ic.handle_request("POST", body, gateway, user="alice")
    assert status == 200 and payload["created"] == 1
    body = urlencode({"new_indexes": json.dumps([new_index("fresh2")]),
                      "changes": json.dumps([change("main", "maxHotBuckets", "5", "3")])})
    status, payload = ic.handle_request("POST", body, gateway, user="alice")
    assert payload["created"] == 1 and payload["updated"] == 1


def test_a_body_with_neither_field_is_refused():
    assert ic.handle_request("POST", "{}", FakeGateway())[0] == 400
    assert ic.handle_request("POST", "a=b", FakeGateway())[0] == 400
    assert ic.handle_request("POST", "", FakeGateway())[0] == 400


@pytest.mark.parametrize("body", ['{"new_indexes": []}', "new_indexes=%5B%5D", '{"changes": [], "new_indexes": []}'])
def test_a_save_with_nothing_to_create_or_change_says_so(body):
    """An empty new_indexes list alone is an empty save, not a malformed 'changes'."""
    gateway = FakeGateway()
    assert ic.handle_request("POST", body, gateway, user="alice") == (
        400, core.error_payload("No changes were submitted."))
    assert gateway.creates == []
