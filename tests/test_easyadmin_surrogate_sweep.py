"""Half a surrogate pair in any text of a save is refused before anything is written.

JSON can carry half of a character that needs two parts ("\\ud800", a cut-off emoji), and such text
cannot be written as UTF-8. It passed the length, space and control-character checks, so a save
failed part way through, after other rows had been written.

A valid save of each page goes through the real handler, against a stand-in splunkd that keeps
what is written, once unchanged and then once for each text in it with the character appended.
"""

import ast
import copy
import json
import os
from urllib.parse import unquote, urlencode

import pytest

import easyadmin_apps_core as apps_core
import easyadmin_core as core
import easyadmin_indexes_core as indexes_core
import easyadmin_users_core as users_core
from test_easyadmin_gateway_shapes import BIN, rest  # noqa: F401  (a fixture)

# Built at run time, so this file, the test ids and a failing assert stay printable text.
HALF = chr(0xD800)
EMOJI = "\U0001F600"
CAPABILITIES = ["admin_all_objects", "edit_local_apps", "edit_roles", "edit_user", "indexes_edit"]
CONTEXT = "/services/authentication/current-context"
ROLES = "/services/authorization/roles"
USERS = "/services/authentication/users"
INDEXES = "/services/data/indexes"
APPS = "/services/apps/local"


def _macro(name):
    return {"type": "macro", "ns": "nobody", "app": "search", "name": name}


def _role_setting(field, value, previous):
    return {"role": "power", "field": field, "value": value, "previous": previous}


def _cell(role, field, item, grant):
    return {"role": role, "field": field, "item": item, "grant": grant}


def _user_setting(field, value, previous):
    return {"user": "bob", "field": field, "value": value, "previous": previous}


INT_SETTINGS = [name for name, kind in core.SETTING_KINDS.items() if kind == "int"]
INDEX_VALUES = {field["name"]: "200" for field in indexes_core.FIELDS}

# One valid save of each page, naming every field the page can send.
SAVES = {
    "roles": ("easyadmin_rest", "RolesHandler", {
        "new_roles": [{"name": "fresh", "clone_of": "power"}, {"name": "plain", "clone_of": None}],
        "changes": [
            _cell("user", "capabilities", "schedule_search", True),
            _cell("user", "capabilities", "search", False),
            _cell("user", "srchIndexesAllowed", "web", True),
            _cell("user", "srchIndexesAllowed", "old_index", False),
            _cell("user", "srchIndexesDefault", "web", True),
            _cell("user", "srchIndexesDefault", "old_index", False),
            _cell("user", "imported_roles", "power", True),
            _cell("user", "imported_roles", "base", False),
            _cell("fresh", "capabilities", "edit_user", True),
            _role_setting("srchFilter", "host=b", "host=a"),
            _role_setting("srchFederatedProvidersAllowed", ["one", "two"], ["one"]),
            _role_setting("srchFederatedProvidersDefault", ["one", "two"], ["one"]),
            _role_setting("defaultApp", "search", ""),
        ] + [_role_setting(name, "4", "3") for name in INT_SETTINGS],
        "delete_roles": ["old"]}),
    "users": ("easyadmin_users_rest", "UsersHandler", {"changes": [
        {"user": "bob", "field": "roles", "item": "power", "grant": True},
        {"user": "bob", "field": "roles", "item": "user", "grant": False},
        _user_setting("realname", "Robert", "Bob"),
        _user_setting("email", "robert@example.com", "bob@example.com"),
        _user_setting("tz", "Europe/London", ""),
        _user_setting("defaultApp", "search", ""),
        {"user": "bob", "action": "unlock"},
        {"user": "bob", "action": "force_password_change"}]}),
    "indexes": ("easyadmin_indexes_rest", "IndexesHandler", {
        "new_indexes": [
            {"name": "brand_new", "datatype": "event", "app": "search", "clone_of": None,
             "values": INDEX_VALUES},
            {"name": "copy_of_web", "datatype": None, "app": "search", "clone_of": "web",
             "values": {}}],
        "changes": [{"index": "web", "field": name, "value": value, "previous": "100"}
                    for name, value in INDEX_VALUES.items()]}),
    "apps": ("easyadmin_apps_rest", "AppsHandler", {
        "apps": [{"name": "newapp", "label": "New app", "visible": True, "description": "What it does",
                  "author": "Someone", "version": "1.0.0"}],
        "app_acls": [{"app": "target", "sharing": "app", "read": ["*"], "write": ["admin"]}],
        "changes": [
            dict(_macro("m1"), move_to="target",
                 acl={"sharing": "app", "owner": "admin", "read": ["*"], "write": ["admin"]}),
            dict(_macro("m2"), settings=[{"name": "definition", "value": "index=b", "previous": "index=a"},
                                         {"name": "description", "value": "Note", "previous": None}]),
            dict(_macro("m3"), copy_to="target"),
            dict(_macro("m4"), clone_as="m4copy"),
            dict(_macro("m5"), delete=True)]}),
}


def _entry(name, content, **more):
    return dict({"name": name, "content": content, "acl": {}, "links": {}}, **more)


def _acl(app):
    return {"app": app, "sharing": "app", "owner": "nobody", "can_write": True, "can_change_perms": True,
            "can_share_app": True, "can_share_global": True, "removable": True,
            "perms": {"read": ["*"], "write": ["admin"]}}


class FakeSplunkd(object):
    """Enough of splunkd to take every save above: what is written is what is read back."""

    def __init__(self):
        role = {"srchFilter": "host=a", "capabilities": ["search"], "imported_roles": ["base"],
                "srchIndexesAllowed": ["old_index"], "srchIndexesDefault": ["old_index"],
                "srchFederatedProvidersAllowed": ["one"], "srchFederatedProvidersDefault": ["one"]}
        role.update((name, "3") for name in INT_SETTINGS)
        self.roles = dict((name, copy.deepcopy(role)) for name in ("admin", "user", "power", "base", "old"))
        self.users = {"bob": {"roles": ["user"], "realname": "Bob", "email": "bob@example.com", "tz": "",
                              "defaultApp": "", "type": "Splunk", "locked-out": True}}
        self.indexes = {"web": dict({"datatype": "event"}, **{name: "100" for name in INDEX_VALUES})}
        self.apps = {"search": {"label": "Search"}, "target": {"label": "Target"}}
        self.macros = {}
        for name in ("m1", "m2", "m3", "m4", "m5"):
            self._add_macro("nobody", "search", name, {"definition": "index=a"})
        self.conf = {"m2": {"definition": "index=a"}}
        self.writes = []

    def _add_macro(self, ns, app, name, content):
        path = "/servicesNS/%s/%s/admin/macros/%s" % (ns, app, name)
        self.macros[path] = _entry(
            name, content, acl=_acl(app), id="https://127.0.0.1:8089" + path,
            links={"move": path, "remove": path},
            fields={"required": ["name"], "optional": ["definition", "description"], "wildcard": []})

    def answer(self, method, path, postargs):
        if method == "GET":
            return self._get(path)
        # As splunkd's client library does before it sends the form.
        urlencode(postargs or {}, doseq=True)
        self.writes.append((method, path, dict(postargs or {})))
        self._write(method, path, dict(postargs or {}))
        return 200, {}

    def _get(self, path):
        lists = {
            CONTEXT: [_entry("context", {"username": "admin", "roles": ["admin"], "capabilities": CAPABILITIES})],
            ROLES: [_entry(name, content) for name, content in self.roles.items()],
            "/services/authorization/capabilities": [_entry("capabilities", {"capabilities": ["search"]})],
            USERS: [_entry(name, content) for name, content in self.users.items()],
            INDEXES: [_entry(name, content, acl=_acl("search")) for name, content in self.indexes.items()],
            APPS: [_entry(name, content, acl=_acl(name)) for name, content in self.apps.items()],
            "/servicesNS/nobody/user-prefs/configs/conf-user-prefs": [],
        }
        if path in lists:
            return 200, {"entry": lists[path]}
        if path in self.macros:
            return 200, {"entry": [self.macros[path]]}
        folder, name = path.rsplit("/", 1)
        if folder in (ROLES, USERS, INDEXES, APPS):
            found = [entry for entry in lists[folder] if entry["name"] == unquote(name)]
            if found:
                return 200, {"entry": found}
        return 404, {"messages": [{"text": "not found"}]}

    def _write(self, method, path, args):
        folder, last = path.rsplit("/", 1)
        if path == ROLES:
            # splunkd adds capabilities of its own to every new role.
            name = args.pop("name")
            self.roles[name] = dict(args, capabilities=list(args.get("capabilities", [])) + ["run_collect"])
        elif folder == ROLES and method == "DELETE":
            del self.roles[last]
        elif folder == ROLES:
            self.roles[last].update(args)
        elif folder == USERS:
            self.users[last].update(args)
            if "defaultApp" in args:
                self.users[last]["defaultAppIsUserOverride"] = True
        elif path.endswith("/data/indexes"):
            self.indexes[args.pop("name")] = args
        elif folder.endswith("/data/indexes"):
            self.indexes[last].update(args)
        elif path == APPS:
            self.apps[args["name"]] = {"label": args["label"]}
        elif path.startswith(APPS):
            pass
        elif "/configs/conf-macros/" in path:
            self.conf.setdefault(last, {}).update(args)
        elif path.endswith("/admin/macros"):
            _empty, _services, ns, app = folder.split("/")[:4]
            self._add_macro(ns, app, args.pop("name"), args)
        elif method == "DELETE":
            del self.macros[path]
        elif last == "move":
            entry = self.macros.pop(folder)
            self._add_macro(args["user"], args["app"], entry["name"], entry["content"])
        else:
            assert last == "acl" and folder in self.macros, "a write the stand-in does not know: %s" % path

    def own_conf(self, conf, app, user, must_read=None):
        return {"local": "".join(
            "[%s]\n%s\n" % (stanza, "".join("%s = %s\n" % item for item in values.items()))
            for stanza, values in self.conf.items())}


@pytest.fixture
def splunkd(rest, monkeypatch):  # noqa: F811
    fake = FakeSplunkd()
    rest["splunkd"] = fake.answer
    monkeypatch.setattr(rest["easyadmin_rest"].SplunkdGateway, "default_role_names",
                        lambda self: {"admin", "user", "power", "base"})
    monkeypatch.setattr(rest["easyadmin_apps_rest"].AppsGateway, "read_own_conf",
                        lambda self, *args, **kwargs: fake.own_conf(*args, **kwargs))
    return fake


def _save(rest, page, document):  # noqa: F811
    module, handler, _valid = SAVES[page]
    request = {"method": "POST", "payload": json.dumps(document), "query": [],
               "session": {"authtoken": "k", "user": "admin"}}
    response = getattr(rest[module], handler)(None, None).handle(json.dumps(request))
    return response["status"], json.loads(response["payload"])


def _texts(node, at=()):
    """Where each text value of a document is, as a tuple of keys and positions."""
    if isinstance(node, str):
        yield at
    elif isinstance(node, (list, dict)):
        for key, value in (node.items() if isinstance(node, dict) else enumerate(node)):
            for found in _texts(value, at + (key,)):
                yield found


def _appended(document, at, extra):
    """``document`` with ``extra`` appended to the text at ``at``."""
    document = copy.deepcopy(document)
    node = document
    for key in at[:-1]:
        node = node[key]
    node[at[-1]] += extra
    return document


MACROS = "/servicesNS/nobody/search/admin/macros"
TARGET_MACROS = "/servicesNS/nobody/target/admin/macros"
# What each valid save writes: a write lost on the way would leave the sweep refusing less than it says.
WRITTEN = {
    # "power" twice: its default app is written on its own.
    "roles": [ROLES, ROLES, ROLES + "/fresh", ROLES + "/user", ROLES + "/power", ROLES + "/power",
              ROLES + "/old"],
    "users": [USERS + "/bob"],
    "indexes": ["/servicesNS/nobody/search/data/indexes", "/servicesNS/nobody/search/data/indexes",
                "/servicesNS/nobody/search/data/indexes/web"],
    "apps": [APPS, MACROS, MACROS + "/m1/move", TARGET_MACROS + "/m1/acl",
             "/servicesNS/nobody/search/configs/conf-macros/m2", TARGET_MACROS, TARGET_MACROS + "/m3/acl",
             MACROS + "/m4copy/acl", MACROS + "/m5", APPS + "/target/acl"],
}


@pytest.mark.parametrize("page", sorted(SAVES))
def test_the_save_the_sweep_starts_from_is_valid(rest, splunkd, page):  # noqa: F811
    status, payload = _save(rest, page, SAVES[page][2])
    assert status == 200, payload
    results = payload.get("results", []) + payload.get("apps", []) + payload.get("app_acls", [])
    assert [r for r in results if r["status"] == "error"] == []
    assert results
    assert sorted(path for _method, path, _args in splunkd.writes) == sorted(WRITTEN[page])


def _field_names(entries, key="field"):
    return set(entry[key] for entry in entries if key in entry)


def test_the_saves_name_every_field_a_page_can_send():
    """A field added to the app fails here until a save above, and so the sweep, carries it."""
    roles, users = SAVES["roles"][2]["changes"], SAVES["users"][2]["changes"]
    indexes, apps = SAVES["indexes"][2], SAVES["apps"][2]
    for grant in (True, False):
        cells = [c for c in roles if c.get("grant") is grant]
        assert set(core.MATRIX_FIELDS) - _field_names(cells) == set()
    assert set(core.SETTING_KINDS) - _field_names(roles) == set()
    assert set(users_core.SETTING_KINDS) - _field_names(users) == set()
    assert set(users_core.ACTIONS) - _field_names(users, "action") == set()
    assert set(indexes_core.FIELD_BY_NAME) - _field_names(indexes["changes"]) == set()
    assert set(indexes_core.FIELD_BY_NAME) - set(indexes["new_indexes"][0]["values"]) == set()
    assert set(indexes_core.NEW_INDEX_FIELDS) - set(indexes["new_indexes"][0]) == set()
    assert set(apps_core.NEW_APP_KEYS) - set(apps["apps"][0]) == set()
    assert set(apps_core.APP_ACL_KEYS) - set(apps["app_acls"][0]) == set()


SWEEP = [(page, at) for page in sorted(SAVES) for at in _texts(SAVES[page][2])]


@pytest.mark.parametrize("page, at", SWEEP, ids=["%s-%s" % (page, ".".join(map(str, at))) for page, at in SWEEP])
def test_half_a_surrogate_pair_in_any_text_refuses_the_save(rest, splunkd, page, at):  # noqa: F811
    status, payload = _save(rest, page, _appended(SAVES[page][2], at, HALF))
    assert splunkd.writes == []
    assert status == 400, payload
    (message,) = [m["text"] for m in payload["messages"]]
    assert "codec" not in message and "UnicodeEncodeError" not in message


NOT_TEXT = " contains a character that is not valid text."


@pytest.mark.parametrize("page, change, what", [
    ("roles", _cell("user", "capabilities", "search", True), "item of capabilities for role user"),
    ("roles", _cell("user", "imported_roles", "base", False), "item of imported_roles for role user"),
    ("roles", _role_setting("srchFilter", "host=b", "host=a"), "srchFilter for role power"),
    ("roles", _role_setting("srchFederatedProvidersDefault", ["one", "two"], ["one"]),
     "srchFederatedProvidersDefault value for role power"),
    ("users", {"user": "bob", "field": "roles", "item": "power", "grant": True}, "item of roles for user bob"),
    ("users", _user_setting("realname", "Robert", "Bob"), "full name for user bob"),
    ("indexes", {"index": "web", "field": "maxTotalDataSizeMB", "value": "200", "previous": "100"},
     "max total size for index web"),
])
def test_the_refusal_names_the_change_and_the_field(rest, splunkd, page, change, what):  # noqa: F811
    good = copy.deepcopy(SAVES[page][2]["changes"][0])
    bad = copy.deepcopy(change)
    key = "item" if "item" in bad else "value"
    bad[key] = bad[key][:-1] + [bad[key][-1] + HALF] if isinstance(bad[key], list) else bad[key] + HALF
    status, payload = _save(rest, page, {"changes": [good, bad]} if good != change else {"changes": [bad]})
    position = 2 if good != change else 1
    assert payload["messages"][0]["text"] == "Change %d: %s%s" % (position, what, NOT_TEXT)
    assert status == 400 and splunkd.writes == []


@pytest.mark.parametrize("page, change, what", [
    ("roles", _role_setting("srchFilter", "host=b", "host=a" + HALF), "srchFilter for role power"),
    ("roles", _role_setting("srchFederatedProvidersAllowed", ["two"], ["one", "x" + HALF]),
     "srchFederatedProvidersAllowed for role power"),
    ("users", _user_setting("email", "robert@example.com", HALF), "email for user bob"),
    ("indexes", {"index": "web", "field": "maxHotBuckets", "value": "200", "previous": HALF},
     "max hot buckets for index web"),
])
def test_the_refusal_of_a_loaded_value_says_so(rest, splunkd, page, change, what):  # noqa: F811
    status, payload = _save(rest, page, {"changes": [change]})
    assert payload["messages"][0]["text"] == "Change 1: the previous value of %s%s" % (what, NOT_TEXT)
    assert status == 400 and splunkd.writes == []


@pytest.mark.parametrize("part, what", [
    ("name", "Change 1: a setting's name"),
    ("value", 'Change 1: the value of "definition"'),
    ("previous", 'Change 1: the previous value of "definition"'),
])
def test_the_refusal_of_an_objects_setting_names_it(rest, splunkd, part, what):  # noqa: F811
    setting = {"name": "definition", "value": "index=b", "previous": "index=a"}
    setting[part] += HALF
    status, payload = _save(rest, "apps", {"changes": [dict(_macro("m2"), settings=[setting])]})
    assert payload["messages"][0]["text"] == what + NOT_TEXT
    assert status == 400 and splunkd.writes == []


# Every free text of the saves: splunkd's own rules hold the others to digits, names or a list.
FREE_TEXT = {
    "roles": [("changes", 0, "item"), ("changes", 9, "value"), ("changes", 10, "value", 1)],
    "users": [("changes", 2, "value")],
    "apps": [("apps", 0, "label"), ("apps", 0, "description"), ("apps", 0, "author"),
             ("changes", 1, "settings", 0, "value")],
}


@pytest.mark.parametrize("page, at", [(page, at) for page in sorted(FREE_TEXT) for at in FREE_TEXT[page]],
                         ids=lambda value: str(value))
def test_a_whole_emoji_is_still_saved_as_it_is(rest, splunkd, page, at):  # noqa: F811
    document = _appended(SAVES[page][2], at, " " + EMOJI)
    node = document
    for key in at:
        node = node[key]
    status, payload = _save(rest, page, document)
    assert status == 200, payload
    sent = []
    for _method, _path, postargs in splunkd.writes:
        for value in postargs.values():
            sent.extend(value if isinstance(value, list) else [value])
    assert node in sent


def test_text_splunk_cannot_be_sent_is_a_plain_gateway_error(rest):  # noqa: F811
    def answer(method, path, postargs):
        urlencode({"value": HALF})
    rest["splunkd"] = answer
    with pytest.raises(core.GatewayError) as caught:
        rest["easyadmin_rest"].SplunkdGateway("k").update_role("power", {"srchFilter": "x"})
    assert (caught.value.status, str(caught.value)) == (
        400, "a value holds a character that is not valid text, so it was not sent to Splunk")


def test_a_clone_whose_source_holds_one_fails_alone(rest, splunkd):  # noqa: F811
    """The source's hidden attributes come from splunkd, after the save has started."""
    splunkd.roles["power"]["srchIndexesDisallowed"] = [HALF]
    status, payload = _save(rest, "roles", {
        "new_roles": [{"name": "fresh", "clone_of": "power"}],
        "changes": [_cell("user", "capabilities", "schedule_search", True)]})
    assert status == 200, payload
    assert [(r["role"], r["status"]) for r in payload["results"]] == [("fresh", "error"), ("user", "updated")]
    assert payload["results"][0]["message"] == (
        "Not created: a value holds a character that is not valid text, so it was not sent to Splunk")
    assert [path for _method, path, _args in splunkd.writes] == [ROLES + "/user"]


def test_a_user_whose_roles_hold_one_fails_alone(rest, splunkd):  # noqa: F811
    """A role grant sends the user's other roles back as splunkd reported them."""
    splunkd.users["alice"] = dict(copy.deepcopy(splunkd.users["bob"]), roles=["user", "x" + HALF])
    status, payload = _save(rest, "users", {"changes": [
        {"user": name, "field": "roles", "item": "power", "grant": True} for name in ("alice", "bob")]})
    assert status == 200, payload
    assert [(r["user"], r["status"]) for r in payload["results"]] == [("alice", "error"), ("bob", "updated")]
    assert payload["results"][0]["message"] == (
        "a value holds a character that is not valid text, so it was not sent to Splunk")
    assert [path for _method, path, _args in splunkd.writes] == [USERS + "/bob"]


def test_a_copy_whose_source_holds_one_fails_alone(rest, splunkd):  # noqa: F811
    splunkd.macros[MACROS + "/m3"]["content"]["definition"] = "x" + HALF
    status, payload = _save(rest, "apps", {"changes": [
        dict(_macro("m3"), copy_to="target"), dict(_macro("m5"), delete=True)]})
    assert status == 200, payload
    assert [r["status"] for r in payload["results"]] == ["error", "applied"]
    assert payload["results"][0]["message"] == (
        '"m3": a value holds a character that is not valid text, so it was not sent to Splunk')
    assert [path for _method, path, _args in splunkd.writes] == [MACROS + "/m5"]


def test_what_an_endpoint_ignores_is_not_checked_and_not_sent(rest, splunkd):  # noqa: F811
    """The README's exception: a private object's role lists, and a key no endpoint knows."""
    private = {"sharing": "user", "owner": "admin", "read": ["a" + HALF], "write": ["a" + HALF]}
    status, payload = _save(rest, "apps", {"changes": [dict(_macro("m1"), acl=private, unknown=HALF)]})
    assert status == 200, payload
    assert splunkd.writes == [("POST", MACROS + "/m1/acl", {"sharing": "user", "owner": "admin"})]


def test_path_part_quotes_one_segment_and_refuses_half_a_pair():
    assert core.path_part("a/b c?d#e%" + EMOJI) == "a%2Fb%20c%3Fd%23e%25%F0%9F%98%80"
    with pytest.raises(core.GatewayError) as caught:
        core.path_part("a" + HALF)
    assert (caught.value.status, str(caught.value)) == (
        400, "a name holds a character that is not valid text, so Splunk was not asked")


def test_only_path_part_quotes_text_into_a_path():
    """A new quote(...) in bin/ would raise UnicodeEncodeError where path_part refuses in words."""
    found = []
    for name in sorted(os.listdir(BIN)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(BIN, name), encoding="utf-8") as source:
            tree = ast.parse(source.read())
        for function in ast.walk(tree):
            if not isinstance(function, (ast.Module, ast.FunctionDef)):
                continue
            stack = list(function.body)
            while stack:
                node = stack.pop()
                if isinstance(node, ast.FunctionDef):
                    continue
                if isinstance(node, ast.Call):
                    called = getattr(node.func, "id", getattr(node.func, "attr", None))
                    if called in ("quote", "quote_plus"):
                        found.append((name, getattr(function, "name", "<module>")))
                stack.extend(ast.iter_child_nodes(node))
    assert found == [("easyadmin_core.py", "path_part")]
