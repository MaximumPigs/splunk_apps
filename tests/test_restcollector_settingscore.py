"""Unit tests of the log level setting: its parsing (shared with the input), the
endpoint's answers, and the two new endpoint scripts' handlers."""
import importlib
import json
import os
import sys
import types

import pytest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "apps", "restcollector", "bin")
sys.path.insert(0, BIN)
sys.path.insert(0, os.path.join(os.path.dirname(BIN), "lib"))

import restcollector_collectorscore as cs  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_settingscore as ss  # noqa: E402

ADMIN = {"roles": ["admin"], "capabilities": []}
PLAIN = {"roles": ["user"], "capabilities": []}


class Gateway:
    def __init__(self, level="INFO", context=ADMIN):
        self.level, self.context, self.writes, self.fail = level, context, [], {}

    def _maybe(self, what):
        if what in self.fail:
            raise cs.CollectorStoreError(self.fail[what])

    def read_level(self):
        self._maybe("read")
        return self.level

    def write_level(self, level):
        self._maybe("write")
        self.writes.append(level)
        self.level = level

    def caller(self):
        self._maybe("caller")
        return self.context


def run(gateway, method="GET", body=None, log=None):
    if isinstance(body, dict):
        body = json.dumps(body)
    return ss.handle_request(method, body, gateway, user="alice", log=log)


@pytest.mark.parametrize("text,level", [
    ("DEBUG", "DEBUG"), ("debug", "DEBUG"), (" Info ", "INFO"), ("warning", "WARNING"),
    ("Error", "ERROR"), ("", "INFO"), ("   ", "INFO"), (None, "INFO")])
def test_a_level_in_any_case_and_blank_means_the_default(text, level):
    assert ss.parse_level(text) == level


@pytest.mark.parametrize("text", ["verbose", "TRACE", "CRITICAL", "10", "DEBUG,INFO", "info\x00", "\ud800",
                                  "x" * 10000, 5, True, ["INFO"], {"a": 1}])
def test_anything_else_is_a_setting_error_that_never_holds_the_text(text):
    with pytest.raises(core.SettingError) as info:
        ss.parse_level(text)
    assert "loglevel" in str(info.value) and "verbose" not in str(info.value) and "xxx" not in str(info.value)


def test_get_answers_with_the_level_and_whether_the_caller_may_change_it():
    assert run(Gateway("DEBUG")) == (200, {"logging": {"loglevel": "DEBUG"}, "can_edit": True})
    assert run(Gateway("WARNING", context=PLAIN))[1]["can_edit"] is False


@pytest.mark.parametrize("saved", [None, "", "loud", "\ud800"])
def test_a_missing_or_unreadable_saved_level_is_shown_as_info(saved):
    assert run(Gateway(saved))[1]["logging"]["loglevel"] == "INFO"


def test_post_changes_the_level_and_answers_like_get():
    gateway = Gateway()
    lines = []
    assert run(gateway, "POST", {"loglevel": "debug"}, lines.append) == (
        200, {"logging": {"loglevel": "DEBUG"}, "can_edit": True})
    assert gateway.writes == ["DEBUG"]
    assert lines == ["settings endpoint: alice set the log level to DEBUG"]


@pytest.mark.parametrize("body,text", [
    ({"loglevel": "verbose"}, "Debug, Info, Warning, Error"), ({"loglevel": ""}, "loglevel"),
    ({"loglevel": 5}, "loglevel"), ({"loglevel": None}, "loglevel"), ({}, "loglevel"),
    ({"loglevel": "INFO", "other": 1}, "other"), ({"level": "INFO"}, "level"),
    ({"loglevel": "a\ud800"}, "loglevel"), ("not json", "JSON"), ("[]", "object"), (None, "JSON"),
])
def test_anything_but_a_valid_level_is_400_naming_what_is_allowed_and_writes_nothing(body, text):
    gateway = Gateway()
    status, payload = run(gateway, "POST", body)
    assert status == 400 and text in payload["messages"][0]["text"]
    assert gateway.writes == []


def test_the_body_is_capped():
    status, payload = run(Gateway(), "POST", json.dumps({"loglevel": "INFO", "pad": "x" * 5000}))
    assert status == 413


def test_a_user_who_may_not_change_it_is_403_and_nothing_is_written():
    gateway = Gateway(context=PLAIN)
    status, payload = run(gateway, "POST", {"loglevel": "DEBUG"})
    assert status == 403 and payload["messages"][0]["text"] == ss.FORBIDDEN and gateway.writes == []
    gateway = Gateway()
    gateway.fail["write"] = 403
    assert run(gateway, "POST", {"loglevel": "DEBUG"})[0] == 403


def test_other_methods_are_405_and_store_failures_503_with_the_status_only():
    assert run(Gateway(), "PUT")[0] == 405 and run(Gateway(), "DELETE")[0] == 405
    for what in ("read", "caller", "write"):
        gateway = Gateway()
        gateway.fail[what] = 500
        status, payload = run(gateway, "GET" if what != "write" else "POST", None if what != "write" else {"loglevel": "INFO"})
        # An unreadable caller is reported without a status (it is not the store's answer).
        assert status == 503 and ("HTTP 500" in payload["messages"][0]["text"]) == (what != "caller")


# ----------------------------------------------------- the two scripts

@pytest.fixture
def scripts(monkeypatch):
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application"):
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    loaded = {n: importlib.import_module(n) for n in ("restcollector_collectors_rest", "restcollector_settings_rest")}
    yield loaded
    for name in loaded:
        sys.modules.pop(name, None)


def handler(scripts, which):
    module = scripts[which]
    return module, getattr(module, "CollectorsHandler" if "collectors" in which else "SettingsHandler")("", "")


@pytest.mark.parametrize("which,cls", [("restcollector_collectors_rest", "CollectorsHandler"),
                                       ("restcollector_settings_rest", "SettingsHandler")])
def test_each_script_defines_exactly_one_persistent_handler(scripts, which, cls):
    module = scripts[which]
    classes = [v for v in vars(module).values() if isinstance(v, type) and v.__module__ == which]
    assert [c.__name__ for c in classes] == [cls]


@pytest.mark.parametrize("which", ["restcollector_collectors_rest", "restcollector_settings_rest"])
def test_no_session_is_401_no_url_is_500_and_a_crash_leaks_nothing(scripts, which, monkeypatch):
    module, h = handler(scripts, which)
    request = {"method": "GET", "server": {"rest_uri": "https://127.0.0.1:8089"}}
    for session in ({}, {"authtoken": ""}, None):
        assert h.handle(json.dumps(dict(request, session=session)))["status"] == 401
    answer = h.handle(json.dumps({"method": "GET", "session": {"authtoken": "t"}}))
    assert answer["status"] == 500 and json.loads(answer["payload"])["messages"][0]["text"] == module.UNEXPECTED
    assert h.handle("not json")["status"] == 500
    maker = "make_collectors" if "collectors" in which else "make_settings"
    store_module = module.collector_store if "collectors" in which else module.settings_store
    monkeypatch.setattr(store_module, maker, lambda *a: (_ for _ in ()).throw(RuntimeError("p4ss-w0rd")))
    answer = h.handle(json.dumps(dict(request, session={"authtoken": "t"}, payload='{"password":"p4ss-w0rd"}')))
    assert answer["status"] == 500 and "p4ss-w0rd" not in answer["payload"]


def test_the_collectors_script_uses_the_callers_token_and_reads_records_from_the_modinput_directory(scripts, monkeypatch, tmp_path):
    module, h = handler(scripts, "restcollector_collectors_rest")
    seen = []

    class Store(Gateway):
        def all(self):
            return []

    monkeypatch.setattr(module.collector_store, "make_collectors", lambda uri, token: seen.append((uri, token)) or Store())
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    assert module.status_directory() == os.path.join(str(tmp_path), "var", "lib", "splunk", "modinputs", "restcollector")
    answer = h.handle(json.dumps({"method": "GET", "session": {"authtoken": "caller-token", "user": "alice"},
                                  "server": {"rest_uri": "https://127.0.0.1:8089"}}))
    assert seen == [("https://127.0.0.1:8089", "caller-token")]
    assert answer["status"] == 200 and answer["headers"] == {"Content-Type": "application/json"}
    assert json.loads(answer["payload"]) == {"collectors": [], "can_edit": True}


def test_the_settings_script_answers_json_with_the_callers_token(scripts, monkeypatch):
    module, h = handler(scripts, "restcollector_settings_rest")
    seen = []
    monkeypatch.setattr(module.settings_store, "make_settings", lambda uri, token: seen.append(token) or Gateway("ERROR"))
    answer = h.handle(json.dumps({"method": "GET", "session": {"authtoken": "tok", "user": "u"},
                                  "server": {"rest_uri": "https://127.0.0.1:8089"}}))
    assert seen == ["tok"] and json.loads(answer["payload"]) == {"logging": {"loglevel": "ERROR"}, "can_edit": True}
