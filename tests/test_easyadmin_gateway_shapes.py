"""Every splunkd read of every gateway, on answers of the wrong shape.

A gateway read returns or raises a GatewayError, whatever splunkd answers: the callers catch
nothing else, so any other exception is a 500 that loses a save's other results. It also refuses
rather than reading on, because a save applies deltas to these answers, a deletion counts a role's
users from them and a 404 means "gone".

The reads are found by introspection and checked against the tables below, so a method added
later fails until it is classified, and a read is then swept without a test of its own.
"""

import ast
import importlib
import inspect
import json
import logging
import os
import sys
import textwrap
import types

import pytest

import easyadmin_core as core
import easyadmin_indexes_core as indexes_core
import easyadmin_users_core as users_core

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "apps", "easyadmin", "bin")
MODULES = sorted(name[:-3] for name in os.listdir(BIN)
                 if name.startswith("easyadmin_") and name.endswith("rest.py"))

# Per class, what it adds to its parent. A read goes in READS with arguments to call it with.
READS = {
    "SplunkdGateway": {
        "list_roles": (), "list_apps": (), "list_users": (), "list_indexes": (), "list_capabilities": (),
        "caller_capabilities": (), "current_context": (), "get_role": ("r",), "list_role_prefs": (),
        "role_prefs": ("r",), "role_prefs_acl": ("r",),
    },
    "AppsGateway": {
        "get_app": ("a",), "list_objects": ("saved/searches",), "list_objects_full": ("saved/searches",),
        "list_role_names": (), "list_user_names": (),
        "get_object": ("/servicesNS/nobody/a/saved/searches/s",), "restart_required": (),
    },
    "IndexesGateway": {"get_index": ("main",)},
    "UsersGateway": {"get_user": ("bob",)},
}
WRITES = {
    "SplunkdGateway": {"update_role", "create_role", "delete_role", "delete_role_prefs"},
    "AppsGateway": {"set_app_acl", "move_object", "set_acl", "set_conf", "set_enabled", "delete_object",
                    "create_app", "copy_lookup_file", "create_object"},
    "IndexesGateway": {"create_index", "update_index"},
    "UsersGateway": {"update_user"},
}
# These read files under etc/, not splunkd.
FILE_READS = {
    "SplunkdGateway": {"default_role_names"},
    "AppsGateway": {"read_local_conf", "read_own_conf", "read_object_file", "read_lookup_file",
                    "read_own_meta", "read_app_files"},
}

# Lenient on purpose (see test_easyadmin_rest_role_prefs): a courtesy lock and a clean-up, which read
# what they can. restart_required looks only at the status.
LENIENT = {"list_role_prefs", "role_prefs", "role_prefs_acl", "restart_required"}

GOOD = {"name": "r", "content": {}, "acl": {}, "links": {}}


def _with(**changes):
    return {"entry": [dict(GOOD, **changes)]}


WRONG_SHAPES = {
    "list": [],
    "string": "x",
    "null": None,
    "number": 3,
    "no entry": {},
    "entry null": {"entry": None},
    "entry string": {"entry": "abc"},
    "entry object": {"entry": {}},
    "entry number": {"entry": 5},
    "null entry": {"entry": [None]},
    "null after a good entry": {"entry": [GOOD, None]},
    "content only": {"entry": [{"content": "x"}]},
    "no name": {"entry": [{"content": {}}]},
    "empty name": _with(name=""),
    "number name": _with(name=5),
    "no content": {"entry": [{"name": "r"}]},
    "content null": _with(content=None),
    "content string": _with(content="x"),
    "content list": _with(content=[]),
    "acl string": _with(acl="x"),
    "links list": _with(links=[]),
    "fields number": _with(fields=3),
    # Half a surrogate pair: json.loads accepts it, and quoting it into a path raises.
    "name not valid text": _with(name="a\ud800"),
    "id number": _with(id=5),
    "perms string": _with(acl={"perms": "x"}),
    "required number": _with(fields={"required": 5}),
    "optional of objects": _with(fields={"optional": [{}]}),
    "optional of nulls": _with(fields={"optional": [None]}),
    "wildcard string": _with(fields={"wildcard": "x"}),
}


class Response(object):
    def __init__(self, status):
        self.status = status


@pytest.fixture
def rest(monkeypatch):
    """The REST modules over stand-in splunk modules; ``rest["splunkd"]`` answers simpleRequest."""
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    stand_ins = {}
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application", "splunk.rest"):
        stand_ins[name] = types.ModuleType(name)
        monkeypatch.setitem(sys.modules, name, stand_ins[name])
    stand_ins["splunk"].__path__ = []
    stand_ins["splunk.persistconn"].__path__ = []
    stand_ins["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    loaded = {}

    def simple_request(path, **kwargs):
        status, body = loaded["splunkd"](kwargs.get("method"), path, kwargs.get("postargs"))
        return Response(status), json.dumps(body)
    stand_ins["splunk.rest"].simpleRequest = simple_request
    for name in MODULES:
        loaded[name] = importlib.import_module(name)
    monkeypatch.setattr(loaded["easyadmin_rest"], "_configure_logging", lambda: None)
    yield loaded
    for name in MODULES:
        sys.modules.pop(name, None)


def gateway_classes(rest):
    base = rest["easyadmin_rest"].SplunkdGateway
    found = set(value for name in MODULES for value in vars(rest[name]).values()
                if isinstance(value, type) and issubclass(value, base))
    return sorted(found, key=lambda cls: cls.__name__)


def declared(table, cls):
    """What ``table`` says of ``cls`` and the classes it inherits from."""
    names = {}
    for parent in reversed(cls.__mro__):
        entry = table.get(parent.__name__, {})
        names.update(entry if isinstance(entry, dict) else dict.fromkeys(entry))
    return names


def calls_of(method, name):
    """The ``self.<name>(...)`` calls in a method's source."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
    return [node for node in ast.walk(tree) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == name]


def test_every_public_gateway_method_is_a_read_a_write_or_a_file_read(rest):
    classes = gateway_classes(rest)
    assert {cls.__name__ for cls in classes} >= set(READS)
    for cls in classes:
        public = {name for name, _value in inspect.getmembers(cls, callable) if not name.startswith("_")}
        tables = [set(declared(table, cls)) for table in (READS, WRITES, FILE_READS)]
        known = set().union(*tables)
        assert public == known, ("%s: add %s to READS (swept here), WRITES or FILE_READS; %s no longer exist"
                                 % (cls.__name__, sorted(public - known), sorted(known - public)))
        assert sum(len(table) for table in tables) == len(known), "%s: a method is in two tables" % cls.__name__


def test_a_read_cannot_be_filed_as_a_write_or_a_file_read(rest):
    for cls in gateway_classes(rest):
        for name in declared(WRITES, cls):
            method = getattr(cls, name)
            requests = calls_of(method, "_request")
            assert requests and not calls_of(method, "_read"), "%s.%s is not a write" % (cls.__name__, name)
            for call in requests:
                methods = [k.value.value for k in call.keywords
                           if k.arg == "method" and isinstance(k.value, ast.Constant)]
                assert methods and methods[0] != "GET", "%s.%s reads splunkd" % (cls.__name__, name)
        for name in declared(FILE_READS, cls):
            method = getattr(cls, name)
            assert not calls_of(method, "_request") + calls_of(method, "_read"), \
                "%s.%s reads splunkd" % (cls.__name__, name)


@pytest.mark.parametrize("shape", sorted(WRONG_SHAPES))
def test_every_read_refuses_a_wrong_shape_with_a_gateway_error(rest, shape):
    failures = []
    for cls in gateway_classes(rest):
        for name, args in sorted(declared(READS, cls).items()):
            gateway = cls("k")
            paths = []

            def request(path, **_kwargs):
                paths.append(path)
                return WRONG_SHAPES[shape]
            gateway._request = request
            what = "%s.%s" % (cls.__name__, name)
            try:
                result = getattr(gateway, name)(*args)
            except core.GatewayError as error:
                if name not in LENIENT and (error.status, str(error)) != (
                        502, "splunkd returned an unexpected answer for %s; "
                             "see easyadmin.log on the search head" % paths[-1]):
                    failures.append("%s: GatewayError %s %s" % (what, error.status, error))
            except Exception as error:  # pylint: disable=broad-except
                failures.append("%s: %r" % (what, error))
            else:
                if name not in LENIENT:
                    failures.append("%s: returned %r" % (what, result))
    assert not failures, "\n".join(failures)


LISTS = {"list_roles": [], "list_apps": [], "list_users": [], "list_indexes": [], "list_capabilities": [],
         "caller_capabilities": [], "current_context": {}, "list_role_names": [], "list_user_names": [],
         "list_objects": [], "list_objects_full": [], "list_role_prefs": []}
SINGLES = {"get_role", "get_app", "get_object", "get_index", "get_user"}


def test_an_empty_answer_is_still_an_empty_list_or_not_found(rest):
    for cls in gateway_classes(rest):
        for name, args in declared(READS, cls).items():
            gateway = cls("k")
            gateway._request = lambda path, **_kwargs: {"entry": []}
            if name in SINGLES:
                with pytest.raises(core.GatewayError) as caught:
                    getattr(gateway, name)(*args)
                assert caught.value.status == 404, name
            elif name == "current_context" and cls.__name__ == "AppsGateway":
                # This one has always given its two keys, empty.
                assert getattr(gateway, name)() == {"username": None, "capabilities": []}
            elif name in LISTS:
                assert getattr(gateway, name)(*args) == LISTS[name], name


ENTRY = {"name": "thing", "id": "https://127.0.0.1:8089/x/thing", "updated": "1970-01-01T00:00:00+00:00",
         "author": "system", "content": {"roles": ["user"]}, "acl": {"app": "search"},
         "links": {"edit": "/x/thing"}, "fields": {"optional": ["a"]}}


def test_a_real_entry_is_read_as_before(rest):
    def gateway(module, cls, entry=ENTRY):
        made = getattr(rest[module], cls)("k")
        made._request = lambda path, **_kwargs: {"entry": [entry]}
        return made
    plain = {"name": "thing", "content": {"roles": ["user"]}}
    with_acl = dict(plain, acl={"app": "search"})
    full = dict(with_acl, id=ENTRY["id"], links=ENTRY["links"], fields=ENTRY["fields"])
    assert gateway("easyadmin_rest", "SplunkdGateway").list_roles() == [plain]
    assert gateway("easyadmin_users_rest", "UsersGateway").get_user("thing") == plain["content"]
    assert gateway("easyadmin_apps_rest", "AppsGateway").list_apps() == [with_acl]
    assert gateway("easyadmin_indexes_rest", "IndexesGateway").list_indexes() == [with_acl]
    assert gateway("easyadmin_apps_rest", "AppsGateway").list_objects("saved/searches") == [full]
    # splunkd may leave out or null what an object has none of.
    bare = {"name": "thing", "content": {}, "acl": None, "id": None}
    assert gateway("easyadmin_apps_rest", "AppsGateway", bare).list_objects("saved/searches") == [
        {"name": "thing", "id": None, "acl": {}, "links": {}, "fields": {}, "content": {}}]
    # A private object has no perms.
    private = dict(bare, acl={"perms": None}, fields={"required": [], "optional": None})
    assert gateway("easyadmin_apps_rest", "AppsGateway", private).list_objects("saved/searches") == [
        {"name": "thing", "id": None, "acl": private["acl"], "links": {}, "fields": private["fields"],
         "content": {}}]


@pytest.mark.parametrize("shape", ["list", "content string", "number name", "links list"])
def test_a_refusal_logs_what_was_wrong_and_no_value_from_the_answer(rest, caplog, shape):
    marker = "s3cr3t-marker"
    answer = {"list": [marker], "content string": _with(name=marker, content=marker),
              "number name": _with(name=5, content={"key": marker}),
              "links list": _with(name=marker, links=[marker])}[shape]
    gateway = rest["easyadmin_rest"].SplunkdGateway("k")
    gateway._request = lambda path, **_kwargs: answer
    with caplog.at_level(logging.DEBUG, logger="easyadmin"):
        with pytest.raises(core.GatewayError) as caught:
            gateway.list_roles()
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    line = caplog.records[0].getMessage()
    assert "/services/authorization/roles" in line
    # Recent changes reads lines that start "user=" as changes.
    assert not line.startswith("user=")
    assert marker not in line and marker not in str(caught.value)


HANDLERS = [("easyadmin_rest", "RolesHandler"), ("easyadmin_apps_rest", "AppsHandler"),
            ("easyadmin_indexes_rest", "IndexesHandler"), ("easyadmin_users_rest", "UsersHandler"),
            ("easyadmin_conf_rest", "ConfHandler")]


@pytest.mark.parametrize("shape", ["list", "entry string", "null entry", "content only", "number name"])
@pytest.mark.parametrize("module, handler", HANDLERS)
def test_a_page_load_answers_502_and_names_the_path(rest, module, handler, shape):
    rest["splunkd"] = lambda method, path, postargs: (200, WRONG_SHAPES[shape])
    request = {"method": "GET", "query": [], "session": {"authtoken": "k", "user": "u"}}
    response = getattr(rest[module], handler)(None, None).handle(json.dumps(request))
    message = json.loads(response["payload"])["messages"][0]["text"]
    assert response["status"] == 502, message
    assert message.startswith("splunkd returned an unexpected answer for /services")


# ------------------------------------------------------------------ saves

ROLES = "/services/authorization/roles"
USERS = "/services/authentication/users"
CONTEXT = "/services/authentication/current-context"


def _list(*entries):
    return {"entry": list(entries)}


def _entry(name, **content):
    return {"name": name, "content": content}


def _splunkd(rest, answers):
    """Answer each (method, path) from ``answers``; returns the list of calls that were not GETs."""
    writes = []

    def answer(method, path, postargs):
        if method != "GET":
            writes.append((method, path, postargs))
        return answers.get((method, path), (200, {}))
    rest["splunkd"] = answer
    return writes


def test_a_grant_to_a_role_that_cannot_be_read_writes_nothing_for_it_and_saves_the_next(rest):
    writes = _splunkd(rest, {
        ("GET", ROLES + "/a"): (200, _list({"name": "a", "content": "x"})),
        ("GET", ROLES + "/b"): (200, _list(_entry("b", capabilities=["search"]))),
    })
    changes = [{"role": role, "field": "capabilities", "item": "edit_user", "grant": True} for role in "ab"]
    outcome = core.submit_changes(rest["easyadmin_rest"].SplunkdGateway("k"), changes)
    assert [path for _method, path, _args in writes] == [ROLES + "/b"]
    assert [(r["role"], r["status"]) for r in outcome["results"]] == [("a", "error"), ("b", "updated")]
    assert "unexpected answer for %s/a" % ROLES in outcome["results"][0]["message"]


def test_a_grant_to_a_user_who_cannot_be_read_writes_nothing_for_them_and_saves_the_next(rest):
    writes = _splunkd(rest, {
        ("GET", ROLES): (200, _list(_entry("power"), _entry("user"))),
        ("GET", USERS + "/bob"): (200, _list({"name": "bob", "content": "x"})),
        ("GET", USERS + "/carol"): (200, _list(_entry("carol", roles=["power", "user"]))),
    })
    changes = [{"user": "bob", "field": "roles", "item": "power", "grant": True},
               {"user": "carol", "field": "roles", "item": "user", "grant": False}]
    outcome = users_core.submit_changes(rest["easyadmin_users_rest"].UsersGateway("k"), changes)
    assert [path for _method, path, _args in writes] == [USERS + "/carol"]
    assert [(r["user"], r["status"]) for r in outcome["results"]][0] == ("bob", "error")
    assert "unexpected answer for %s/bob" % USERS in outcome["results"][0]["message"]


def test_a_change_to_an_index_that_cannot_be_read_writes_nothing_for_it_and_saves_the_next(rest):
    indexes = "/services/data/indexes"

    def index(name, size, **extra):
        return dict({"name": name, "content": {"maxTotalDataSizeMB": size},
                     "acl": {"app": "search", "can_write": True}}, **extra)
    writes = _splunkd(rest, {
        ("GET", indexes): (200, _list(index("a", "100"), index("b", "100"))),
        ("GET", indexes + "/a"): (200, _list(index("a", "100", content="x"))),
        ("GET", indexes + "/b"): (200, _list(index("b", "100"))),
    })
    changes = [{"index": name, "field": "maxTotalDataSizeMB", "value": "200", "previous": "100"}
               for name in "ab"]
    outcome = indexes_core.submit_changes(rest["easyadmin_indexes_rest"].IndexesGateway("k"), changes)
    assert [path for _method, path, _args in writes] == ["/servicesNS/nobody/search/data/indexes/b"]
    assert outcome["results"][0]["status"] == "error"
    assert "unexpected answer for %s/a" % indexes in outcome["results"][0]["message"]


def _delete_a(rest, users, extra=None):
    """Delete role "a", which only "bob" may hold; returns (writes, the one result)."""
    answers = {
        ("GET", ROLES): (200, _list(_entry("a"), _entry("admin"))),
        ("GET", CONTEXT): (200, _list(_entry("context", username="me", roles=["admin"],
                                             capabilities=["edit_roles", "edit_user"]))),
        ("GET", USERS): (200, users),
    }
    answers.update(extra or {})
    writes = _splunkd(rest, answers)
    gateway = rest["easyadmin_rest"].SplunkdGateway("k")
    gateway.default_role_names = lambda: set(["admin"])
    outcome = core.submit_changes(gateway, [], raw_delete_roles=["a"])
    return writes, outcome["results"][0]


@pytest.mark.parametrize("bob", [{"name": "bob", "content": "x"}, None])
def test_a_role_is_not_deleted_when_its_users_cannot_be_read(rest, bob):
    writes, result = _delete_a(rest, _list(_entry("me", roles=["admin"]), bob))
    assert writes == []
    assert result["status"] == "error" and result["message"].startswith("Not deleted: ")


def test_a_role_is_not_reported_deleted_when_it_cannot_be_read_back(rest):
    writes, result = _delete_a(rest, _list(_entry("me", roles=["admin"])), {
        ("DELETE", ROLES + "/a"): (500, {"messages": [{"text": "boom"}]}),
        ("GET", ROLES + "/a"): (200, {"entry": [None]}),
    })
    assert [(method, path) for method, path, _args in writes] == [("DELETE", ROLES + "/a")]
    assert (result["status"], result["message"]) == ("error", "Not deleted: boom")


@pytest.mark.parametrize("module, handler, context, bad, where", [
    ("easyadmin_rest", "RolesHandler", ["edit_user"], USERS, "users_note"),
    ("easyadmin_rest", "RolesHandler", [], "/services/apps/local", "apps_note"),
    ("easyadmin_apps_rest", "AppsHandler", [], "/servicesNS/-/-/saved/searches", "warnings"),
    ("easyadmin_indexes_rest", "IndexesHandler", ["indexes_edit"], "/services/apps/local", "apps_error"),
])
@pytest.mark.parametrize("entry", [None, dict(GOOD, acl={"perms": "x"})])
def test_a_page_that_copes_with_a_failed_list_still_loads_and_says_why(rest, module, handler, context,
                                                                       bad, where, entry):
    def answer(method, path, postargs):
        if path == bad:
            return 200, {"entry": [entry]}
        if path == CONTEXT:
            return 200, _list(_entry("context", username="me", capabilities=context))
        return 200, _list()
    rest["splunkd"] = answer
    request = {"method": "GET", "query": [], "session": {"authtoken": "k", "user": "u"}}
    response = getattr(rest[module], handler)(None, None).handle(json.dumps(request))
    assert response["status"] == 200
    assert "unexpected answer for %s" % bad in json.dumps(json.loads(response["payload"])[where])
