"""The accounts endpoint's script: one handler class, the path name, and JSON in splunkd's shape."""
import importlib
import json
import sys
import types

import pytest


@pytest.fixture
def rest(monkeypatch):
    """restcollector_accounts_rest with stand-ins for the splunk modules it imports at the top."""
    monkeypatch.delitem(sys.modules, "restcollector_accounts_rest", raising=False)
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application"):
        module = types.ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    module = importlib.import_module("restcollector_accounts_rest")
    yield module
    sys.modules.pop("restcollector_accounts_rest", None)


def handle(rest, request):
    return rest.AccountsHandler("", "").handle(json.dumps(request))


def test_the_script_defines_exactly_one_persistent_handler(rest):
    classes = [value for value in vars(rest).values()
               if isinstance(value, type) and value.__module__ == "restcollector_accounts_rest"]
    assert [c.__name__ for c in classes] == ["AccountsHandler"]


@pytest.mark.parametrize("request_keys,expected", [
    ({"path_info": ""}, None), ({"path_info": "orders_api"}, "orders_api"),
    ({"path_info": "/orders_api/"}, "orders_api"),
    ({"rest_path": "/services/restcollector/accounts"}, None),
    ({"rest_path": "/services/restcollector/accounts/orders_api"}, "orders_api"),
    ({"path_info": "restcollector/accounts/orders_api"}, "orders_api"),
    ({}, None), ({"path_info": 5}, None),
])
def test_the_account_name_comes_from_the_path_after_the_match(rest, request_keys, expected):
    assert rest.account_name(request_keys) == expected


def test_a_request_without_a_session_token_is_401_and_builds_no_store(rest, monkeypatch):
    monkeypatch.setattr(rest.account_store, "make_accounts", lambda *a: pytest.fail("no store"))
    for session in ({}, {"authtoken": ""}, None):
        answer = handle(rest, {"method": "GET", "session": session,
                               "server": {"rest_uri": "https://127.0.0.1:8089"}})
        assert answer["status"] == 401
        assert json.loads(answer["payload"])["messages"][0]["type"] == "ERROR"


def test_a_request_without_a_management_url_is_a_500_with_a_fixed_text(rest, monkeypatch):
    monkeypatch.setattr(rest.account_store, "make_accounts", lambda *a: pytest.fail("no store"))
    answer = handle(rest, {"method": "GET", "session": {"authtoken": "t"}})
    assert answer["status"] == 500
    assert json.loads(answer["payload"])["messages"][0]["text"] == rest.UNEXPECTED


def test_the_store_is_made_with_the_callers_own_token_and_the_answer_is_json(rest, monkeypatch):
    seen = []

    class Store:
        def all(self):
            return {}

        def all_secret_names(self):
            return {}

        def caller(self):
            return {"roles": ["admin"], "capabilities": []}

    monkeypatch.setattr(rest.account_store, "make_accounts",
                        lambda uri, token: seen.append((uri, token)) or Store())
    answer = handle(rest, {"method": "GET", "path_info": "",
                           "session": {"authtoken": "caller-token", "user": "alice"},
                           "server": {"rest_uri": "https://127.0.0.1:8089"}})
    assert seen == [("https://127.0.0.1:8089", "caller-token")]
    assert answer["status"] == 200 and answer["headers"] == {"Content-Type": "application/json"}
    payload = json.loads(answer["payload"])
    assert payload["accounts"] == [] and payload["schema"]["types"]


def test_an_unexpected_failure_is_a_500_that_leaks_nothing(rest, monkeypatch):
    def boom(*args):
        raise RuntimeError("secret detail p4ss-w0rd")
    monkeypatch.setattr(rest.account_store, "make_accounts", boom)
    answer = handle(rest, {"method": "POST", "payload": '{"password":"p4ss-w0rd"}',
                           "session": {"authtoken": "t"}, "server": {"rest_uri": "https://h:8089"}})
    assert answer["status"] == 500 and "p4ss-w0rd" not in answer["payload"]
    assert rest.AccountsHandler("", "").handle("not json")["status"] == 500
