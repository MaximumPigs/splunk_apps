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

    monkeypatch.setattr(rest.state_store, "make_store",
                        lambda uri, token: seen.append((uri, token)) or Store())
    answer = handle(rest, {"method": "GET", "query": [["collector", "orders"]],
                           "session": {"authtoken": "caller-token", "user": "alice"},
                           "server": {"rest_uri": "https://127.0.0.1:8089"}})
    assert seen[0] == ("https://127.0.0.1:8089", "caller-token")
    assert answer["status"] == 200 and answer["headers"] == {"Content-Type": "application/json"}
    assert json.loads(answer["payload"]) == {"collector": "orders", "records": [], "more": False}


def test_an_unexpected_failure_is_a_500_that_leaks_nothing(rest, monkeypatch):
    def boom(*args):
        raise RuntimeError("secret detail /etc/passwd")
    monkeypatch.setattr(rest.state_store, "make_store", boom)
    answer = handle(rest, {"method": "GET", "session": {"authtoken": "t"},
                           "server": {"rest_uri": "https://h:8089"}})
    assert answer["status"] == 500 and "secret" not in answer["payload"]
    answer = rest.StateHandler("", "").handle("not json")
    assert answer["status"] == 500
