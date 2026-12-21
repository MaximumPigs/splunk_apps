"""The state endpoint's script: one handler class, and every answer is JSON in splunkd's shape."""
import importlib
import json
import sys
import types

import pytest

import restcollector_statecore as sc


@pytest.fixture
def rest(monkeypatch):
    """restcollector_state_rest with stand-ins for the splunk modules it imports at the top."""
    monkeypatch.delitem(sys.modules, "restcollector_state_rest", raising=False)
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application"):
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    module = importlib.import_module("restcollector_state_rest")
    yield module
    sys.modules.pop("restcollector_state_rest", None)


def test_the_script_defines_exactly_one_persistent_handler(rest):
    # splunkd refuses a script with more than one subclass of the base class.
    classes = [value for value in vars(rest).values()
               if isinstance(value, type) and value.__module__ == "restcollector_state_rest"]
    assert [c.__name__ for c in classes] == ["StateHandler"]


def handle(rest, request):
    return rest.StateHandler("", "").handle(json.dumps(request))


def test_a_request_without_a_session_token_is_401_and_calls_no_store(rest, monkeypatch):
    def refuse(*args):
        raise AssertionError("the store must not be built")
    monkeypatch.setattr(rest.state_store, "make_store", refuse)
    for session in ({}, {"authtoken": ""}, None):
        answer = handle(rest, {"method": "GET", "query": [["collector", "a"]], "session": session,
                               "server": {"rest_uri": "https://127.0.0.1:8089"}})
        assert answer["status"] == 401
        assert json.loads(answer["payload"])["messages"][0]["type"] == "ERROR"


def test_a_request_without_a_management_url_is_a_logged_500_with_a_fixed_text(rest, monkeypatch):
    monkeypatch.setattr(rest.state_store, "make_store", lambda *a: pytest.fail("no store"))
    answer = handle(rest, {"method": "GET", "session": {"authtoken": "t"}})
    assert answer["status"] == 500
    assert json.loads(answer["payload"])["messages"][0]["text"] == rest.UNEXPECTED


def test_the_store_is_made_with_the_callers_own_token_and_the_answer_is_json(rest, monkeypatch):
    seen = []

    class Store:
        def query(self, collector, skip, limit):
            seen.append((collector, skip, limit))
            return []

        def collector(self, name):
            return None

    monkeypatch.setattr(rest.state_store, "make_store",
                        lambda uri, token: seen.append((uri, token)) or Store())
    answer = handle(rest, {"method": "GET", "query": [["collector", "orders"]],
                           "session": {"authtoken": "caller-token", "user": "alice"},
                           "server": {"rest_uri": "https://127.0.0.1:8089"}})
    assert seen[0] == ("https://127.0.0.1:8089", "caller-token")
    assert answer["status"] == 200 and answer["headers"] == {"Content-Type": "application/json"}
    body = json.loads(answer["payload"])
    assert (body["collector"], body["records"], body["more"], body["exists"]) == ("orders", [], False, False)


def test_an_unexpected_failure_is_a_500_that_leaks_nothing(rest, monkeypatch):
    def boom(*args):
        raise RuntimeError("secret detail /etc/passwd")
    monkeypatch.setattr(rest.state_store, "make_store", boom)
    answer = handle(rest, {"method": "GET", "session": {"authtoken": "t"},
                           "server": {"rest_uri": "https://h:8089"}})
    assert answer["status"] == 500 and "secret" not in answer["payload"]
    answer = rest.StateHandler("", "").handle("not json")
    assert answer["status"] == 500


def test_the_handler_gives_the_endpoint_run_markers_read_from_the_input_checkpoint_directory(
        rest, monkeypatch, tmp_path):
    import restcollector_core as core
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    directory = tmp_path / "var" / "lib" / "splunk" / "modinputs" / "restcollector"
    directory.mkdir(parents=True)
    now = __import__("time").time()
    (directory / core.running_name(sc.stanza_of("orders"))).write_text(
        core.encode_running(now - 5, now + 100, __import__("os").getpid()))

    class Store:
        def query(self, collector, skip, limit):
            return []

        def collector(self, name):
            return {"discover": False, "can_write": True, "disabled": False,
                    "settings": {"state_tracking": "true", "state_update_expression": "",
                                 "state_merge_expression": ""}}

    monkeypatch.setattr(rest.state_store, "make_store", lambda uri, token: Store())
    answer = handle(rest, {"method": "GET", "query": [["collector", "orders"]],
                           "session": {"authtoken": "t", "user": "alice"},
                           "server": {"rest_uri": "https://127.0.0.1:8089"}})
    body = json.loads(answer["payload"])
    assert answer["status"] == 200 and body["running"] is True and body["keys"] == ["latestTime"]
    answer = handle(rest, {"method": "GET", "query": [["collector", "other"]],
                           "session": {"authtoken": "t", "user": "alice"},
                           "server": {"rest_uri": "https://127.0.0.1:8089"}})
    assert json.loads(answer["payload"])["running"] is False
