"""SplunkdGateway's reads and removal of a role's user-prefs stanza, on splunkd's answers.

The reads feed a courtesy lock on a role's default app (item 228) and, with the DELETE, the removal
of a deleted role's default app (item 294). Whatever splunkd answers, they return or raise a
GatewayError: the page load catches only that, and the others run in a save after writes.
"""

import importlib
import json
import sys
import types

import pytest

import easyadmin_core as core


class Response(object):
    def __init__(self, status):
        self.status = status


@pytest.fixture
def rest(monkeypatch):
    """easyadmin_rest with stand-ins for the splunk modules; ``rest.answer`` is what splunkd says."""
    monkeypatch.delitem(sys.modules, "easyadmin_rest", raising=False)
    stand_ins = {}
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application", "splunk.rest"):
        stand_ins[name] = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, stand_ins[name])
    stand_ins["splunk"].__path__ = []
    stand_ins["splunk.persistconn"].__path__ = []
    stand_ins["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    calls = []
    methods = []

    def simple_request(path, **kwargs):
        calls.append((path, kwargs.get("getargs")))
        methods.append(kwargs.get("method"))
        status, body = module.answer
        return Response(status), body if isinstance(body, (str, bytes)) else json.dumps(body)
    stand_ins["splunk.rest"].simpleRequest = simple_request
    module = importlib.import_module("easyadmin_rest")
    module.answer = (200, {})
    module.calls = calls
    module.methods = methods
    yield module
    sys.modules.pop("easyadmin_rest", None)


ACL = {"app": "user-prefs", "can_write": False, "perms": {"read": ["*"], "write": ["admin"]}}


def test_the_listing_asks_for_the_role_stanzas_only_and_keeps_name_and_acl(rest):
    rest.answer = (200, {"entry": [{"name": "role_a", "acl": ACL, "content": {"default_namespace": "x"}}]})
    assert rest.SplunkdGateway("k").list_role_prefs() == [{"name": "role_a", "acl": ACL}]
    path, getargs = rest.calls[0]
    assert path == "/servicesNS/nobody/user-prefs/configs/conf-user-prefs"
    assert getargs["search"] == "name=role_*" and getargs["count"] == 0


@pytest.mark.parametrize("body, expected", [
    ({}, []),
    ("", []),
    ({"entry": []}, []),
    ({"entry": None}, []),
    ({"entry": ["junk", None, 3, {"name": "role_a"}]}, [{"name": "role_a", "acl": {}}]),
])
def test_an_empty_or_partly_malformed_listing_is_read_as_far_as_it_goes(rest, body, expected):
    rest.answer = (200, body)
    assert rest.SplunkdGateway("k").list_role_prefs() == expected


@pytest.mark.parametrize("body", [[], [{"name": "role_a"}], "null", "3", {"entry": "role_a"}, {"entry": {}},
                                  "not json"])
def test_a_listing_of_another_shape_is_a_gateway_error(rest, body):
    rest.answer = (200, body)
    with pytest.raises(core.GatewayError):
        rest.SplunkdGateway("k").list_role_prefs()


def test_a_malformed_listing_leaves_the_page_editable(rest):
    rest.answer = (200, [])

    class Gateway(rest.SplunkdGateway):
        """The page's other reads, so read_model reaches the user-prefs listing."""
        def current_context(self):
            return {"username": "u", "capabilities": ["edit_roles"], "roles": ["x"]}

        def list_roles(self):
            return [{"name": "power", "content": {"defaultApp": "search"}}]

        def list_indexes(self):
            return []

        def list_capabilities(self):
            return []

        def list_apps(self):
            return [{"name": "search", "content": {}}]

        def list_users(self):
            return []

        def default_role_names(self):
            return []

    model = core.read_model(Gateway("k"))
    assert model["can_edit"] is True
    values = [t for t in model["tabs"] if t["id"] == "resources"][0]["values"]
    assert "locked" not in values["power"]["defaultApp"]


def test_one_roles_acl_is_read_from_its_quoted_stanza(rest):
    rest.answer = (200, {"entry": [{"name": "role_a b", "acl": ACL}]})
    assert rest.SplunkdGateway("k").role_prefs_acl("a b") == ACL
    assert rest.calls[0][0] == "/servicesNS/nobody/user-prefs/configs/conf-user-prefs/role_a%20b"


def test_a_role_without_a_stanza_has_no_acl(rest):
    rest.answer = (404, {"messages": [{"type": "ERROR", "text": "Could not find object id=role_a"}]})
    assert rest.SplunkdGateway("k").role_prefs_acl("a") is None


def test_another_error_reading_one_acl_is_a_gateway_error(rest):
    rest.answer = (503, {"messages": [{"type": "ERROR", "text": "busy"}]})
    with pytest.raises(core.GatewayError) as caught:
        rest.SplunkdGateway("k").role_prefs_acl("a")
    assert caught.value.status == 503


@pytest.mark.parametrize("body", [{}, "", [], [ACL], "null", {"entry": []}, {"entry": "x"}, {"entry": ["x"]},
                                  {"entry": [{"name": "role_a"}]}, {"entry": [{"acl": "x"}]},
                                  {"entry": [{"acl": {}}]}])
def test_one_acl_of_another_shape_is_none(rest, body):
    rest.answer = (200, body)
    assert rest.SplunkdGateway("k").role_prefs_acl("a") is None


def test_one_stanza_is_read_with_its_acl_and_content(rest):
    rest.answer = (200, {"entry": [{"name": "role_a b", "acl": ACL,
                                    "content": {"default_namespace": "launcher"}}]})
    assert rest.SplunkdGateway("k").role_prefs("a b") == {
        "acl": ACL, "content": {"default_namespace": "launcher"}}
    assert rest.calls[0][0] == "/servicesNS/nobody/user-prefs/configs/conf-user-prefs/role_a%20b"
    assert rest.methods == ["GET"]


@pytest.mark.parametrize("content", [None, "", "x", [], ["default_namespace"], 3])
def test_content_of_another_shape_is_empty(rest, content):
    rest.answer = (200, {"entry": [{"acl": ACL, "content": content}]})
    assert rest.SplunkdGateway("k").role_prefs("a") == {"acl": ACL, "content": {}}


@pytest.mark.parametrize("body", [{}, "", [], [ACL], "null", {"entry": []}, {"entry": "x"}, {"entry": ["x"]},
                                  {"entry": [{"name": "role_a"}]}, {"entry": [{"acl": "x"}]},
                                  {"entry": [{"acl": {}}]}])
def test_one_stanza_of_another_shape_is_none(rest, body):
    rest.answer = (200, body)
    assert rest.SplunkdGateway("k").role_prefs("a") is None


def test_a_missing_stanza_is_none_and_another_error_is_raised(rest):
    rest.answer = (404, {"messages": [{"type": "ERROR", "text": "Could not find object id=role_a"}]})
    assert rest.SplunkdGateway("k").role_prefs("a") is None
    rest.answer = (503, {"messages": [{"type": "ERROR", "text": "busy"}]})
    with pytest.raises(core.GatewayError) as caught:
        rest.SplunkdGateway("k").role_prefs("a")
    assert caught.value.status == 503


@pytest.mark.parametrize("role, quoted", [("a b", "role_a%20b"), ("a/b", "role_a%2Fb"),
                                          ("x?y#z", "role_x%3Fy%23z")])
def test_the_stanza_is_deleted_at_its_quoted_path(rest, role, quoted):
    rest.answer = (200, {})
    rest.SplunkdGateway("k").delete_role_prefs(role)
    assert rest.calls[0][0] == "/servicesNS/nobody/user-prefs/configs/conf-user-prefs/" + quoted
    assert rest.methods == ["DELETE"]


def test_a_refused_delete_of_a_stanza_is_a_gateway_error(rest):
    rest.answer = (403, {"messages": [{"type": "ERROR", "text": "no permission"}]})
    with pytest.raises(core.GatewayError) as caught:
        rest.SplunkdGateway("k").delete_role_prefs("a")
    assert caught.value.status == 403 and str(caught.value) == "no permission"
