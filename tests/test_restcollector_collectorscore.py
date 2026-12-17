"""Unit tests of the collectors endpoint's logic (no Splunk): the rows, every
refusal, and the clone/enable/disable/delete calls against a scripted gateway."""
import json
import os
import sys

import pytest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "apps", "restcollector", "bin")
sys.path.insert(0, BIN)
sys.path.insert(0, os.path.join(os.path.dirname(BIN), "lib"))

import restcollector_collectorscore as cs  # noqa: E402
import restcollector_core as core  # noqa: E402

ADMIN = {"roles": ["admin"], "capabilities": []}
PLAIN = {"roles": ["user"], "capabilities": []}


def entry(name, app="search", disabled=False, **content):
    content.setdefault("collect_url", "https://api.example.com/v1/items?apikey=xyz-SECRET")
    content.setdefault("interval", "300")
    content.setdefault("index", "main")
    return {"name": name, "app": app, "disabled": disabled, "content": content, "_entity": object()}


class Gateway:
    def __init__(self, *entries, context=ADMIN):
        self.entries = list(entries)
        self.context = context
        self.calls = []
        self.fail = {}

    def _maybe(self, what):
        if what in self.fail:
            raise cs.CollectorStoreError(self.fail[what])

    def all(self):
        self.calls.append("all")
        self._maybe("all")
        return list(self.entries)

    def read(self, name):
        self.calls.append("read " + name)
        self._maybe("read")
        return next((e for e in self.entries if e["name"] == name), None)

    def enable(self, e):
        self.calls.append("enable " + e["name"])
        self._maybe("enable")
        e["disabled"] = False

    def disable(self, e):
        self.calls.append("disable " + e["name"])
        self._maybe("disable")
        e["disabled"] = True

    def delete(self, e):
        self.calls.append("delete " + e["name"])
        self._maybe("delete")
        self.entries.remove(e)

    def clone(self, source, new, settings):
        self.calls.append("clone %s %s" % (source["name"], new))
        self._maybe("clone")
        made = {"name": new, "app": source["app"], "disabled": True, "content": dict(settings, disabled="1")}
        self.entries.append(made)
        self.cloned_with = settings
        return made

    def caller(self):
        self.calls.append("caller")
        self._maybe("caller")
        return self.context


class Statuses:
    def __init__(self, **records):
        self.records = records
        self.read_names = []
        self.deleted = []

    def read(self, name):
        self.read_names.append(name)
        return self.records.get(name)

    def delete(self, name):
        self.deleted.append(name)
        self.records.pop(name, None)


def run(gateway, method="GET", body=None, statuses=None, log=None):
    if isinstance(body, dict):
        body = json.dumps(body)
    return cs.handle_request(method, body, gateway, statuses or Statuses(), user="alice", log=log)


def post(gateway, action, name, **kwargs):
    return run(gateway, "POST", {"action": action, "name": name}, **kwargs)


def message(payload):
    return payload["messages"][0]["text"]


# ------------------------------------------------------------------ rows

def test_a_row_is_built_from_allowed_keys_only_and_shows_the_host_never_the_query():
    gateway = Gateway(entry("orders", **{"eai:acl": "secret-acl", "collect_headers": '[{"name":"X","value":"HDR-SECRET"}]',
                                          "collect_body": "BODY-SECRET", "python.version": "python3",
                                          "account": "acme", "sourcetype": "rc"}))
    status, payload = run(gateway)
    assert status == 200 and payload["can_edit"] is True
    row, = payload["collectors"]
    assert row == {"name": "orders", "app": "search", "enabled": True, "host": "api.example.com",
                   "interval": 300, "index": "main", "sourcetype": "rc", "account": "acme",
                   "last_run": None}
    text = json.dumps(payload)
    for leaked in ("xyz-SECRET", "SECRET", "/v1/items", "eai:acl", "python.version"):
        assert leaked not in text


@pytest.mark.parametrize("url,host", [
    ("https://api.example.com/v1?apikey=xyz", "api.example.com"),
    ("https://API.Example.com", "api.example.com"),
    ("https://api.example.com:8443/x", "api.example.com:8443"),
    ("https://user:pw-SECRET@api.example.com/x", "api.example.com"),
    ("https://[2001:db8::1]:8443/x", "[2001:db8::1]:8443"),
    ("https://api.example.com#frag", "api.example.com"),
    ("https://${host}/x", None), ("https://${host}.example.com/x", None),
    ("http://api.example.com/x", None), ("", None), (None, None), ("not a url", None),
    ("https://", None), ("https:///x", None), ("https://a b/x", None),
    ("https://" + "a" * 300 + ".com/", None), (5, None),
])
def test_the_host_of_a_url(url, host):
    assert cs.url_host(url) == host


def test_the_userinfo_never_reaches_a_row():
    status, payload = run(Gateway(entry("o", collect_url="https://user:pw-SECRET@api.example.com/x")))
    assert "pw-SECRET" not in json.dumps(payload) and payload["collectors"][0]["host"] == "api.example.com"


@pytest.mark.parametrize("interval,expected", [
    ("300", 300), ("1", 1), ("0 * * * *", None), ("", None), ("-5", None), ("1" * 40, None),
    ("1e3", None), (" 60 ", 60), (None, None)])
def test_the_interval_is_whole_seconds_or_none(interval, expected):
    content = {"interval": interval} if interval is not None else {}
    status, payload = run(Gateway({"name": "o", "app": "a", "disabled": False, "content": content}))
    assert payload["collectors"][0]["interval"] == expected


def test_rows_are_sorted_by_name_ignoring_case_and_a_disabled_one_is_not_enabled():
    status, payload = run(Gateway(entry("b"), entry("A", disabled=True), entry("c")))
    assert [(r["name"], r["enabled"]) for r in payload["collectors"]] == [("A", False), ("b", True), ("c", True)]


def test_last_run_is_read_only_for_listed_collectors_and_decoded():
    good = core.encode_last_run(1700000000, True, 120, 3)
    statuses = Statuses(orders=good, other="not json")
    status, payload = run(Gateway(entry("orders"), entry("nothing")), statuses=statuses)
    assert [r["last_run"] for r in payload["collectors"]] == [None, {
        "finished": 1700000000, "ok": True, "records": 120, "pages": 3, "message": ""}]
    assert sorted(statuses.read_names) == ["nothing", "orders"]  # never "other"


def test_a_status_reader_that_fails_means_not_run_yet():
    class Broken(Statuses):
        def read(self, name):
            raise OSError("disk")
    assert run(Gateway(entry("o")), statuses=Broken())[1]["collectors"][0]["last_run"] is None


def test_the_empty_list_and_a_role_splunkd_hides_the_inputs_from():
    assert run(Gateway()) == (200, {"collectors": [], "can_edit": True})
    gateway = Gateway(context=PLAIN)
    gateway.fail["all"] = 403
    assert run(gateway) == (200, {"collectors": [], "can_edit": False})
    status, payload = run(Gateway(entry("o"), context=PLAIN))
    assert status == 200 and payload["can_edit"] is False and len(payload["collectors"]) == 1


@pytest.mark.parametrize("context,allowed", [
    ({"roles": ["admin"], "capabilities": []}, True), ({"roles": ["sc_admin"]}, True),
    ({"roles": ["user"], "capabilities": ["admin_all_objects"]}, True),
    ({"roles": ["power"], "capabilities": []}, False), ({}, False), ({"roles": 5}, False)])
def test_who_can_edit(context, allowed):
    assert run(Gateway(entry("o"), context=context))[1]["can_edit"] is allowed


def test_a_store_failure_is_503_with_the_status_and_never_splunkds_text():
    gateway = Gateway(entry("o"))
    gateway.fail["all"] = 500
    status, payload = run(gateway)
    assert status == 503 and "HTTP 500" in message(payload)
    gateway = Gateway(entry("o"))
    gateway.fail["caller"] = 500
    assert run(gateway)[0] == 503
    gateway.fail["all"] = 0
    gateway.fail.pop("caller")
    assert run(gateway)[0] == 503 and "HTTP" not in message(run(gateway)[1])


# --------------------------------------------------------------- requests

def test_methods_other_than_get_and_post_are_405():
    for method in ("PUT", "DELETE", "PATCH", None):
        assert run(Gateway(), method)[0] == 405


@pytest.mark.parametrize("body,status", [
    (None, 400), ("", 400), ("not json", 400), ("[]", 400), ("5", 400), (b"\xff\xfe", 400),
    ('{"action": "enable"}', 400), ('{"name": "x"}', 400),
    ('{"action": "explode", "name": "x"}', 400),
    ('{"action": "enable", "name": "x", "extra": 1}', 400),
    ('{"action": "enable", "name": 5}', 400), ('{"action": "enable", "name": ""}', 400),
    ('{"action": "enable", "name": "   "}', 400), ('{"action": "enable", "name": null}', 400),
    ('{"action": "enable", "name": ["x"]}', 400),
    ('{"action": "enable", "name": "a\\u0000b"}', 400), ('{"action": "enable", "name": "a\\ud800b"}', 400),
    ('{"action": "enable", "name": "a\\nb"}', 400), ('{"action": "enable", "name": "a\\u007fb"}', 400),
    ('{"action": "enable", "name": "a\\u0085b"}', 400), ('{"action": "enable", "name": "a\\u2028b"}', 400),
    ('{"action": "enable", "name": "a\\u2029b"}', 400), ('{"action": "enable", "name": "a\\u009fb"}', 400),
    ('{"action": "enable", "name": "x", "\\ud800": 1}', 400),
    ('{"action": "enable", "name": "x", "' + "k" * 100 + '": 1}', 400),
])
def test_a_bad_body_is_400_before_anything_is_asked_of_splunkd(body, status):
    gateway = Gateway(entry("x"))
    got, payload = run(gateway, "POST", body)
    assert got == status and message(payload)
    assert gateway.calls == []


def test_a_bad_key_is_not_echoed_unless_it_is_plain():
    status, payload = run(Gateway(), "POST", '{"action": "enable", "name": "x", "bad\\u0001": 1}')
    assert "\x01" not in message(payload) and "bad" not in message(payload)
    status, payload = run(Gateway(), "POST", '{"action": "enable", "name": "x", "other": 1}')
    assert "other" in message(payload)


def test_name_length_limits_leave_room_for_the_clone_suffix():
    longest = "n" * (cs.MAX_NAME_LENGTH - len(cs.CLONE_SUFFIX))
    assert cs.check_name(longest) == longest
    for size in (cs.MAX_NAME_LENGTH - len(cs.CLONE_SUFFIX) + 1, cs.MAX_NAME_LENGTH, cs.MAX_NAME_LENGTH + 1):
        with pytest.raises(cs.RequestError):
            cs.check_name("n" * size)
    gateway = Gateway(entry(longest))
    status, payload = post(gateway, "clone", longest)
    assert status == 201 and len(payload["collector"]["name"]) == cs.MAX_NAME_LENGTH


def test_the_body_is_capped_at_64_kib():
    base = '{"action": "enable", "name": "%s"}'
    pad = cs.MAX_REQUEST_BYTES - len(base % "")
    assert len((base % ("x" * pad)).encode()) == cs.MAX_REQUEST_BYTES
    status, payload = run(Gateway(), "POST", base % ("x" * (pad + 1)))
    assert status == 413 and str(cs.MAX_REQUEST_BYTES) in message(payload)
    assert run(Gateway(), "POST", (base % ("x" * pad)).encode())[0] != 413


def test_a_user_who_may_not_edit_is_refused_403_before_any_write_with_the_sentence():
    for action in cs.ACTIONS:
        gateway = Gateway(entry("o"), context=PLAIN)
        status, payload = post(gateway, action, "o")
        assert status == 403 and message(payload) == cs.FORBIDDEN
        assert gateway.calls == ["caller"]
    assert cs.FORBIDDEN.startswith("You can see the collectors but not change them: only the admin and sc_admin roles, or a role with the admin_all_objects capability, can add")


def test_splunkd_refusing_a_write_with_403_is_the_same_answer():
    gateway = Gateway(entry("o"))
    gateway.fail["disable"] = 403
    status, payload = post(gateway, "disable", "o")
    assert status == 403 and message(payload) == cs.FORBIDDEN


# ----------------------------------------------------------------- actions

def test_enable_and_disable_act_on_the_entity_and_answer_with_the_row():
    gateway = Gateway(entry("o"))
    status, payload = post(gateway, "disable", "o")
    assert status == 200 and payload["collector"]["enabled"] is False
    status, payload = post(gateway, "enable", "o")
    assert status == 200 and payload["collector"]["enabled"] is True
    assert gateway.calls.count("disable o") == 1 and gateway.calls.count("enable o") == 1


@pytest.mark.parametrize("action", ["enable", "disable", "delete", "clone"])
def test_an_unknown_collector_is_404_and_changes_nothing(action):
    gateway = Gateway(entry("o"))
    status, payload = post(gateway, action, "ghost")
    assert status == 404 and "ghost" in message(payload)
    assert not any(c.split()[0] in ("enable", "disable", "delete", "clone") for c in gateway.calls)


def test_delete_removes_the_collector_and_only_its_last_run_record():
    gateway = Gateway(entry("o"), entry("p"))
    statuses = Statuses(o=core.encode_last_run(1, True), p=core.encode_last_run(1, True))
    status, payload = post(gateway, "delete", "o", statuses=statuses)
    assert (status, payload) == (200, {"deleted": "o"})
    assert statuses.deleted == ["o"] and "p" in statuses.records
    assert [e["name"] for e in gateway.entries] == ["p"]


def test_a_last_run_record_that_cannot_be_removed_does_not_fail_the_delete():
    class Stuck(Statuses):
        def delete(self, name):
            raise OSError("busy")
    assert post(Gateway(entry("o")), "delete", "o", statuses=Stuck())[0] == 200


def test_a_failed_delete_leaves_the_record_alone():
    gateway = Gateway(entry("o"))
    gateway.fail["delete"] = 500
    statuses = Statuses(o=core.encode_last_run(1, True))
    assert post(gateway, "delete", "o", statuses=statuses)[0] == 503
    assert statuses.deleted == []


def test_clone_appends_clone_creates_it_disabled_and_copies_only_the_clone_keys():
    source = entry("orders", collect_url="https://api.example.com/x", account="acme", sourcetype="rc",
                   host="h1", source="src", collect_body="", discover_items="[1]", state_tracking="true",
                   **{"eai:acl": "x", "python.version": "python3", "disabled": "0", "unknown_key": "u",
                      "start_by_shell": "false"})
    gateway = Gateway(source)
    status, payload = post(gateway, "clone", "orders")
    assert status == 201
    assert payload["collector"]["name"] == "orders-CLONE" and payload["collector"]["enabled"] is False
    assert payload["collector"]["last_run"] is None and payload["collector"]["account"] == "acme"
    sent = gateway.cloned_with
    assert sent["collect_url"] == "https://api.example.com/x" and sent["account"] == "acme"
    assert sent["host"] == "h1" and sent["source"] == "src" and sent["index"] == "main"
    assert sent["interval"] == "300" and sent["discover_items"] == "[1]" and sent["state_tracking"] == "true"
    assert "collect_body" not in sent  # blank values are not copied
    for never in ("disabled", "eai:acl", "python.version", "unknown_key", "start_by_shell"):
        assert never not in sent


@pytest.mark.parametrize("existing", ["orders-CLONE", "ORDERS-clone", "Orders-Clone"])
def test_a_clone_whose_name_exists_in_any_case_is_409_and_creates_nothing(existing):
    gateway = Gateway(entry("orders"), entry(existing))
    status, payload = post(gateway, "clone", "orders")
    assert status == 409 and message(payload) == (
        "A collector named \"orders-CLONE\" already exists. Rename or delete it, then clone again.")
    assert not any(c.startswith("clone") for c in gateway.calls)


def test_a_clone_created_in_the_meantime_is_409_too():
    gateway = Gateway(entry("orders"))
    gateway.fail["clone"] = 409
    assert post(gateway, "clone", "orders")[0] == 409


def test_a_clone_can_be_cloned_again_only_under_a_new_name():
    gateway = Gateway(entry("orders"))
    assert post(gateway, "clone", "orders")[0] == 201
    assert post(gateway, "clone", "orders-CLONE")[1]["collector"]["name"] == "orders-CLONE-CLONE"


def test_two_apps_holding_the_name_is_a_409_naming_the_way_out():
    error = cs.CollectorStoreError(409)
    error.ambiguous = True

    class Ambiguous(Gateway):
        def read(self, name):
            raise error
    status, payload = post(Ambiguous(), "disable", "o")
    assert status == 409 and "Settings > Data inputs" in message(payload)


def test_audit_lines_name_the_user_and_the_collector_and_nothing_else():
    lines = []
    gateway = Gateway(entry("orders"))
    post(gateway, "disable", "orders", log=lines.append)
    post(gateway, "clone", "orders", log=lines.append)
    post(gateway, "delete", "orders-CLONE", log=lines.append)
    post(Gateway(entry("o"), context=PLAIN), "delete", "o", log=lines.append)
    assert lines[0] == "collectors endpoint: alice disabled orders"
    assert lines[1] == "collectors endpoint: alice cloned orders as orders-CLONE"
    assert lines[2] == "collectors endpoint: alice deleted orders-CLONE"
    assert "refused" in lines[3] and "xyz-SECRET" not in "".join(lines)


def test_a_store_error_after_a_check_carries_no_sdk_text():
    gateway = Gateway(entry("o"))
    gateway.fail["enable"] = 500
    status, payload = post(gateway, "enable", "o")
    assert status == 503 and message(payload).count("HTTP 500") == 1


# ------------------------------------------------------------- last run

def test_the_clone_keys_are_the_inputs_scheme_arguments_plus_the_common_ones():
    import restcollector as inp
    names = [a.name for a in inp.RestCollector().get_scheme().arguments]
    assert list(cs.SCHEME_SETTINGS) == names
    assert cs.CLONE_KEYS == tuple(names) + ("interval", "index", "sourcetype", "host", "source")


def test_the_status_file_name_is_the_checkpoints_hash_and_holds_no_stanza_text():
    for stanza in ("restcollector://a", "restcollector://../../etc/passwd", "restcollector://\ud800x"):
        name = core.status_name(stanza)
        assert name.endswith(".last_run.json") and "/" not in name and ".." not in name
        assert name != core.checkpoint_name(stanza)
    assert core.status_name("restcollector://a") == core.status_name("restcollector://a")
    assert core.status_name("restcollector://a") != core.status_name("restcollector://b")


def test_a_last_run_round_trips_and_a_hostile_record_is_none():
    text = core.encode_last_run(1700000000.9, False, None, None, "page 2: the server answered HTTP 500")
    assert core.decode_last_run(text) == {"finished": 1700000000, "ok": False, "records": None,
                                          "pages": None, "message": "page 2: the server answered HTTP 500"}
    big = core.encode_last_run(1, True, 5, 2, "m" * 5000)
    assert len(json.loads(big)["message"]) == core.MAX_LAST_RUN_MESSAGE
    assert core.decode_last_run(core.encode_last_run(1, False, message="a\ud800b"))["message"]
    # Every message the encoder is given comes back: non-ASCII at the cap, quotes and backslashes
    # at the cap, and control characters (a NUL above all) as spaces.
    for message in ("\u00e9" * 5000, "\u4e2d" * 5000, '"' * 5000, "\\" * 5000, "\x01" * 5000,
                    "a\x00b\x7fc\x85d\u2028e"):
        text = core.encode_last_run(1700000000, False, 10 ** 12, 10 ** 12, message)
        assert len(text) <= core.MAX_LAST_RUN_BYTES
        found = core.decode_last_run(text)
        assert found is not None, repr(message[:10])
        assert len(found["message"]) == min(len(message), core.MAX_LAST_RUN_MESSAGE)
    assert core.decode_last_run(core.encode_last_run(1, False, message="a\x00b\x7fc\x85d\u2028e"))[
        "message"] == "a b c d e"
    hostile = [
        None, "", "   ", "not json", "[]", "5", "null", '"x"', "{}",
        '{"finished": 1}', '{"finished": 1, "ok": 1}', '{"finished": true, "ok": true}',
        '{"finished": "1", "ok": true}', '{"finished": -1, "ok": true}',
        '{"finished": 1e400, "ok": true}', '{"finished": NaN, "ok": true}', '{"finished": Infinity, "ok": true}',
        '{"finished": 1e12, "ok": true}',
        '{"finished": 1, "ok": true, "records": -1}', '{"finished": 1, "ok": true, "records": true}',
        '{"finished": 1, "ok": true, "records": 1.5}', '{"finished": 1, "ok": true, "records": "5"}',
        '{"finished": 1, "ok": true, "records": 1e30}', '{"finished": 1, "ok": true, "pages": 10000000000000}',
        '{"finished": 1, "ok": true, "message": 5}', '{"finished": 1, "ok": true, "message": "\\ud800"}',
        '{"finished": 1, "ok": true, "message": "a\\u0000b"}',
        '{"finished": 1, "ok": true, "message": "' + "m" * 1025 + '"}',
        '{"finished": 1, "ok": true, "message": "' + "m" * 5000 + '"}',
        "[" * 100000, 7, b"{}",
    ]
    for text in hostile:
        assert core.decode_last_run(text) is None, text if not isinstance(text, str) else text[:60]
    assert core.decode_last_run('{"finished": 1, "ok": true}') == {
        "finished": 1, "ok": True, "records": None, "pages": None, "message": ""}
