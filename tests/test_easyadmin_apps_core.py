"""Unit tests for easyadmin_apps_core: the app model and staged object changes.

splunkd is replaced by FakeGateway, which keeps objects in memory under their
REST paths and copies the behaviour observed on 10.6.1 and pinned by
tests/live/easyadmin/test_easyadmin_apps_live.py: an object in default/
has no move or remove link and splunkd refuses to move or delete it; a move
keeps the owner and sharing; an acl POST without ``sharing`` is a 400.
"""

import json
import threading
import time

import pytest

import easyadmin_apps_core as apps
from easyadmin_core import GatewayError, megabytes

HOST = "https://127.0.0.1:8089"


def entry(type_id, name, app, owner="nobody", sharing="app", ns=None, local=True,
          read=("*",), write=("admin",), can_change_perms=True, content=None, fields=None, can_write=True,
          toggle=True):
    ns = ns or (owner if sharing == "user" else "nobody")
    links = {"edit": "x", "list": "x"}
    if local:
        links.update({"move": "x", "remove": "x"})
    # splunkd lists the action that would change the state: disable when enabled, enable when disabled.
    # ``toggle=False`` is an object that offers neither (a shipped dashboard, a props object).
    if toggle:
        links["enable" if (content or {}).get("disabled") else "disable"] = "x"
    return {
        "name": name,
        "id": HOST + apps.object_path(type_id, ns, app, name),
        "acl": {"app": app, "owner": owner, "sharing": sharing,
                "perms": None if sharing == "user" else {"read": list(read), "write": list(write)},
                "can_change_perms": can_change_perms, "can_share_app": True,
                "can_share_global": True, "removable": local, "can_write": can_write},
        "links": links,
        "fields": fields or {},
        "content": dict(content or {"disabled": False}),
    }


# What apps/local reports for an ordinary app (observed on 10.6.1).
DEFAULT_APP_ACL = {"app": "system", "owner": "nobody", "sharing": "app",
                   "perms": {"read": "*", "write": ["admin", "power"]},
                   "can_change_perms": True, "can_share_app": True, "can_share_global": True}


class FakeGateway(object):
    def __init__(self, objects=(), app_names=("search", "myapp", "other"), refuse_acl=(),
                 refuse_create=None, restart=False, capabilities=("edit_local_apps",), app_acls=None,
                 refuse_app_acl=None):
        self.app_names = list(app_names)
        # app name -> the acl splunkd reports for it (eai:acl); a bare string role is
        # what REST JSON gives for a one-role list.
        self.app_acls = {name: dict(DEFAULT_APP_ACL) for name in self.app_names}
        for name, acl in (app_acls or {}).items():
            self.app_acls[name] = dict(DEFAULT_APP_ACL, **acl)
        self.refuse_app_acl = dict(refuse_app_acl or {})  # app name -> HTTP status splunkd answers
        self.refuse_create = dict(refuse_create or {})   # app name -> HTTP status splunkd answers
        self.restart = restart                           # True, False or a GatewayError to raise
        self.capabilities = list(capabilities)
        self.objects = {}   # path -> (type_id, entry)
        for type_id, item in objects:
            self.objects[self._path(type_id, item)] = (type_id, item)
        self.refuse_acl = set(refuse_acl)
        self.refuse_toggle = {}   # path -> the text splunkd refuses a disable or enable with
        self.ignore_toggle = set()  # paths that answer 200 and change nothing
        self.calls = []
        # Kept apart from calls: some tests assert calls exactly. Which of the
        # two context reads ran matters: capability checks must use the narrow
        # caller_capabilities, only the page model reads the full context.
        self.context_reads = []

    @staticmethod
    def _path(type_id, item):
        ns, app = apps.namespace_of(item["id"])
        return apps.object_path(type_id, ns, app, item["name"])

    def list_apps(self):
        return [{"name": name, "acl": self.app_acls.get(name) or dict(DEFAULT_APP_ACL),
                 "content": {"label": name.title(), "core": name in ("search", "launcher", "SplunkEnterpriseSecuritySuite"),
                             "visible": True, "disabled": False, "version": "1.0"}}
                for name in self.app_names]

    def get_app(self, name):
        self.calls.append(("get_app", name))
        if name not in self.app_names:
            raise GatewayError("Not found.", status=404)
        return next(a for a in self.list_apps() if a["name"] == name)

    def set_app_acl(self, name, postargs):
        self.calls.append(("app_acl", name, dict(postargs)))
        if name in self.refuse_app_acl:
            raise GatewayError("Permission denied.", status=self.refuse_app_acl[name])
        acl = self.app_acls[name]
        acl["sharing"] = postargs["sharing"]
        acl["perms"] = {"read": postargs["perms.read"], "write": postargs["perms.write"]}

    def list_objects(self, endpoint):
        if endpoint == "datamodel/model":
            raise GatewayError("You do not have permission.", status=403)
        return [item for type_id, item in self.objects.values()
                if apps.TYPES[type_id]["endpoint"] == endpoint]

    def list_role_names(self):
        return ["user", "admin", "power"]

    def list_user_names(self):
        return ["admin", "alice"]

    def current_context(self):
        self.context_reads.append("current_context")
        return {"username": "admin", "theme": "dark", "capabilities": self.capabilities}

    def caller_capabilities(self):
        self.context_reads.append("caller_capabilities")
        return list(self.capabilities)

    def read_local_conf(self, conf, app):
        return None   # no local files here; LocalGateway supplies some

    def create_app(self, args):
        self.calls.append(("create_app", dict(args)))
        if args["name"] in self.refuse_create:
            raise GatewayError("App '%s' already exists. Nothing was created." % args["name"],
                               status=self.refuse_create[args["name"]])
        self.app_names.append(args["name"])

    def restart_required(self):
        if isinstance(self.restart, Exception):
            raise self.restart
        return self.restart

    def get_object(self, path, full=False):
        self.calls.append(("get", path))
        if path not in self.objects:
            raise GatewayError("Object not found.", status=404)
        return self.objects[path][1]

    def move_object(self, path, app, user):
        self.calls.append(("move", path, app, user))
        type_id, item = self.objects[path]
        if "move" not in item["links"]:
            raise GatewayError("Object id=%s cannot be deleted and thus it cannot be moved" % item["name"],
                               status=400)
        del self.objects[path]
        item = json.loads(json.dumps(item))
        item["acl"]["app"] = app
        item["id"] = HOST + apps.object_path(type_id, user, app, item["name"])
        self.objects[self._path(type_id, item)] = (type_id, item)

    def set_acl(self, path, postargs):
        self.calls.append(("acl", path, dict(postargs)))
        if "sharing" not in postargs:
            raise GatewayError("The following required arguments are missing: sharing.", status=400)
        if path in self.refuse_acl:
            raise GatewayError("Permission denied.", status=403)
        if path not in self.objects:
            return   # a copy made through a conf file: nothing to update here
        type_id, item = self.objects[path]
        item["acl"]["sharing"] = postargs["sharing"]
        item["acl"]["owner"] = postargs["owner"]
        # A private object lives in its owner's namespace, a shared one in nobody's: the
        # path changes with the sharing (observed on 10.6.1).
        new_ns = postargs["owner"] if postargs["sharing"] == "user" else "nobody"
        new_path = apps.object_path(type_id, new_ns, item["acl"]["app"], item["name"])
        if new_path != path:
            del self.objects[path]
            item["id"] = HOST + new_path
            self.objects[new_path] = (type_id, item)

    def set_enabled(self, path, disabled):
        # Observed on 10.6.1: /disable and /enable on an object that is already in that state
        # answer 200 and change nothing; the links swap; the owner and sharing are kept; a path
        # in the wrong namespace answers 404.
        self.calls.append(("set_enabled", path, disabled))
        if path in self.refuse_toggle:
            raise GatewayError(self.refuse_toggle[path], status=400)
        if path not in self.objects:
            raise GatewayError("Object not found.", status=404)
        if path in self.ignore_toggle:
            return
        type_id, item = self.objects[path]
        item["content"]["disabled"] = bool(disabled)
        item["links"].pop("disable" if disabled else "enable", None)
        item["links"]["enable" if disabled else "disable"] = "x"

    def create_object(self, collection, args):
        self.calls.append(("create", collection, dict(args)))
        type_id = next(t for t, spec in apps.TYPES.items() if collection.endswith("/" + spec["endpoint"]))
        ns, app = apps.namespace_of(HOST + collection)
        item = entry(type_id, args["name"], app, ns=ns)
        self.objects[apps.object_path(type_id, ns, app, args["name"])] = (type_id, item)

    def delete_object(self, path):
        self.calls.append(("delete", path))
        del self.objects[path]


def change(type_id, name, app, ns="nobody", **edits):
    out = {"type": type_id, "ns": ns, "app": app, "name": name}
    out.update(edits)
    return out


# ------------------------------------------------------------------ model

def test_namespace_of_reads_user_and_app_from_the_id():
    assert apps.namespace_of(HOST + "/servicesNS/admin/search/admin/macros/x") == ("admin", "search")
    assert apps.namespace_of(HOST + "/servicesNS/nobody/my%20app/saved/searches/a%20b") == ("nobody", "my app")
    assert apps.namespace_of("") == (None, None)
    assert apps.namespace_of(HOST + "/services/apps/local/x") == (None, None)


def test_object_path_quotes_every_part():
    path = apps.object_path("savedsearch", "nobody", "search", "a/b ../c")
    assert path == "/servicesNS/nobody/search/saved/searches/a%2Fb%20..%2Fc"


def test_build_object_reads_what_splunkd_allows_from_links():
    local = apps.build_object("macro", entry("macro", "m1", "search"))
    shipped = apps.build_object("macro", entry("macro", "m2", "search", local=False))
    assert (local["movable"], local["removable"]) == (True, True)
    assert (shipped["movable"], shipped["removable"]) == (False, False)
    assert local["read"] == ["*"] and local["write"] == ["admin"]


def test_private_object_lives_in_its_owners_namespace():
    item = apps.build_object("macro", entry("macro", "mine", "search", owner="alice", sharing="user"))
    assert item["ns"] == "alice"
    assert item["read"] == [] and item["write"] == []
    assert item["key"] == apps.object_key("macro", "alice", "search", "mine")


def test_model_sorts_apps_and_objects_and_reports_unlistable_types():
    gateway = FakeGateway([
        ("macro", entry("macro", "zeta", "search")),
        ("savedsearch", entry("savedsearch", "Alpha", "search")),
        ("view", entry("view", "home", "myapp")),
        ("macro", entry("macro", "sysmacro", "system", local=False)),
        ("macro", entry("macro", "ghost", "hidden_app")),
    ], app_names=("search", "Myapp_b", "myapp"))
    model = apps.read_model(gateway)
    # By label (the fake titles each name; system is "System (etc/system)"), then name.
    assert [a["label"] for a in model["apps"]] == ["hidden_app", "Myapp", "Myapp_B", "Search",
                                                   "System (etc/system)"]
    by_name = {a["name"]: a for a in model["apps"]}
    # Splunk marks search as core, but it is where users keep their objects.
    assert by_name["search"]["builtin"] is False
    assert by_name["system"]["target"] is False and by_name["system"]["builtin"] is True
    assert by_name["hidden_app"]["target"] is False
    # Within an app: type order of the legend (reports before macros), then name.
    assert [o["name"] for o in model["objects"] if o["app"] == "search"] == ["Alpha", "zeta"]
    assert model["warnings"] == ["Data model could not be listed: You do not have permission."]
    assert model["roles"] == ["admin", "power", "user"]
    assert model["user"] == "admin" and "theme" not in model
    assert [t["id"] for t in model["types"]] == list(apps.TYPES)
    common = {t["id"] for t in model["types"] if t["common"]}
    assert {"savedsearch", "view", "macro", "lookupfile", "lookupdef"} <= common
    assert not common & {"panel", "timerange", "nav", "alertaction"}


class SlowListGateway(FakeGateway):
    """A gateway whose list calls take a moment, to see how many run at once."""

    def __init__(self, *args, **kwargs):
        FakeGateway.__init__(self, *args, **kwargs)
        self.lock = threading.Lock()
        self.running = 0
        self.most_running = 0

    def list_objects(self, endpoint):
        with self.lock:
            self.running += 1
            self.most_running = max(self.most_running, self.running)
        try:
            time.sleep(0.02)
            return FakeGateway.list_objects(self, endpoint)
        finally:
            with self.lock:
                self.running -= 1


def test_read_model_lists_types_concurrently():
    # Both slow lists wait for each other: one after another, the barrier breaks. The wait is long so
    # that a second worker that is slow to get a CPU is not taken for a serial one.
    barrier = threading.Barrier(2, timeout=20)

    class MeetingGateway(FakeGateway):
        def list_objects(self, endpoint):
            if endpoint in ("saved/searches", "data/ui/views"):
                barrier.wait()
            return FakeGateway.list_objects(self, endpoint)

    gateway = MeetingGateway([("savedsearch", entry("savedsearch", "s", "search")),
                              ("view", entry("view", "v", "search"))])
    model = apps.read_model(gateway)
    assert sorted(o["name"] for o in model["objects"]) == ["s", "v"]


def test_read_model_never_runs_more_lists_at_once_than_the_cap():
    gateway = SlowListGateway([("macro", entry("macro", "m", "search"))])
    apps.read_model(gateway)
    assert 1 < gateway.most_running <= apps.MAX_PARALLEL_LISTS


def test_read_model_concurrent_failures_are_still_reported():
    class FailingGateway(FakeGateway):
        def list_objects(self, endpoint):
            if endpoint == "saved/searches":
                raise GatewayError("Forbidden.", status=403)
            return FakeGateway.list_objects(self, endpoint)

        def list_role_names(self):
            raise GatewayError("no roles", status=403)

    gateway = FailingGateway([("macro", entry("macro", "m", "search")),
                              ("view", entry("view", "v", "search"))])
    model = apps.read_model(gateway)
    assert model["warnings"] == ["Report or alert could not be listed: Forbidden.",
                                 "Data model could not be listed: You do not have permission."]
    assert sorted(o["name"] for o in model["objects"]) == ["m", "v"]
    assert model["roles"] == []


def test_read_model_lets_a_context_failure_through():
    class NoContext(FakeGateway):
        def current_context(self):
            raise GatewayError("denied", status=401)

    with pytest.raises(GatewayError):
        apps.read_model(NoContext())


def test_model_reports_server_ms():
    model = apps.read_model(FakeGateway())
    assert isinstance(model["server_ms"], int) and model["server_ms"] >= 0


def test_search_and_enterprise_security_are_not_hidden_as_built_in():
    gateway = FakeGateway(app_names=("search", "launcher", "SplunkEnterpriseSecuritySuite", "myapp"))
    by_name = {a["name"]: a for a in apps.read_model(gateway)["apps"]}
    assert by_name["launcher"]["builtin"] is True
    assert by_name["search"]["builtin"] is False
    assert by_name["SplunkEnterpriseSecuritySuite"]["builtin"] is False
    assert by_name["myapp"]["builtin"] is False


def test_details_list_settings_and_shorten_long_values():
    item = entry("view", "big", "search", content={"eai:data": "x" * (apps.MAX_DETAIL_VALUE + 10),
                                                   "eai:acl": {"app": "search"}, "disabled": False,
                                                   "isDashboard": True})
    details = apps.build_details("view", item)
    names = [s["name"] for s in details["settings"]]
    assert names == ["disabled", "eai:data", "isDashboard"]
    data = details["settings"][1]
    assert data["truncated"] is True and len(data["value"]) == apps.MAX_DETAIL_VALUE
    assert details["settings"][0]["value"] == "0"


def test_get_with_an_object_returns_its_details():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", content={"definition": "index=x"}))])
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search",
                                                     "name": "m1"}, gateway)
    assert status == 200
    assert body["settings"] == [{"name": "definition", "value": "index=x", "truncated": False}]


def test_get_for_a_missing_object_is_a_404():
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search",
                                                     "name": "nope"}, FakeGateway())
    assert status == 404


def test_get_rejects_an_unknown_type():
    status, body = apps.handle_request("GET", None, {"type": "../authorization/roles", "ns": "nobody",
                                                     "app": "search", "name": "x"}, FakeGateway())
    assert status == 400
    assert "unknown object type" in body["messages"][0]["text"]


# -------------------------------------------------------------- validation

@pytest.mark.parametrize("raw, message", [
    ("nope", "must be a list"),
    ([], "no changes"),
    ([{"type": "bogus", "ns": "nobody", "app": "a", "name": "n", "delete": True}], "unknown object type"),
    ([change("macro", "", "search", delete=True)], "name must be a non-empty string"),
    ([change("macro", "m\n", "search", delete=True)], "control characters"),
    ([change("macro", "m\ud800", "search", delete=True)], "not valid text"),
    ([change("macro", "..", "search", delete=True)], "not a valid name"),
    ([change("macro", "m", "..", delete=True)], "not a valid name"),
    ([change("macro", "m", "search", ns=".", delete=True)], "not a valid name"),
    ([change("macro", "m", "search", delete="yes")], "'delete' must be true"),
    ([change("macro", "m", "search", delete=True, move_to="other")], "cannot also be moved"),
    ([change("macro", "m", "search", move_to="search")], 'already in "search"'),
    ([change("macro", "m", "search", move_to="system")], "not an app that objects can be moved to"),
    ([change("macro", "m", "search", move_to="../etc")], "not an app that objects can be moved to"),
    ([change("macro", "m", "search", acl={"sharing": "everyone", "owner": "a"})], "sharing must be one of"),
    ([change("macro", "m", "search", acl={"sharing": "app", "owner": ""})], "owner must be a non-empty"),
    ([change("macro", "m", "search", acl={"sharing": "app", "owner": "a", "read": "*"})], "list of role names"),
    ([change("macro", "m", "search", acl={"sharing": "app", "owner": "a", "read": ["a,b"]})], "cannot contain a comma"),
    ([change("macro", "m", "search")], "changes nothing"),
    ([change("macro", "m", "search", delete=True), change("macro", "m", "search", delete=True)], "repeats an object"),
])
def test_parse_changes_rejects(raw, message):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes(raw)
    assert message in str(caught.value)


def test_parse_changes_limits_the_batch():
    raw = [change("macro", "m%d" % i, "search", delete=True) for i in range(apps.MAX_CHANGES + 1)]
    with pytest.raises(apps.EasyAdminError):
        apps.parse_changes(raw)


def test_private_acl_drops_role_lists():
    parsed = apps.parse_changes([change("macro", "m", "search", acl={
        "sharing": "user", "owner": "alice", "read": ["*"], "write": ["admin"]})])
    assert parsed[0]["acl"] == {"sharing": "user", "owner": "alice"}
    assert apps.acl_postargs(parsed[0]["acl"]) == {"sharing": "user", "owner": "alice"}


def test_acl_postargs_always_send_sharing_and_join_roles():
    args = apps.acl_postargs({"sharing": "global", "owner": "nobody", "read": ["*"], "write": ["admin", "sc_admin"]})
    assert args == {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin,sc_admin"}
    assert apps.acl_postargs({"sharing": "app", "owner": "a", "read": [], "write": []})["perms.write"] == ""


# ----------------------------------------------------------------- applying

def test_move_keeps_namespace_and_reports_new_app():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", move_to="myapp")], user="admin")
    assert result["applied"] == 1 and result["failed"] == 0
    assert result["results"][0]["moved_to"] == "myapp"
    assert ("move", "/servicesNS/nobody/search/admin/macros/m1", "myapp", "nobody") in gateway.calls
    assert "/servicesNS/nobody/myapp/admin/macros/m1" in gateway.objects


def test_private_object_moves_within_its_owners_namespace():
    gateway = FakeGateway([("macro", entry("macro", "mine", "search", owner="alice", sharing="user"))])
    apps.submit_changes(gateway, [change("macro", "mine", "search", ns="alice", move_to="myapp")])
    assert ("move", "/servicesNS/alice/search/admin/macros/mine", "myapp", "alice") in gateway.calls


def test_object_in_default_is_neither_moved_nor_deleted():
    gateway = FakeGateway([("macro", entry("macro", "shipped", "search", local=False))])
    result = apps.submit_changes(gateway, [change("macro", "shipped", "search", move_to="myapp")])
    assert result["failed"] == 1
    assert "default folder" in result["results"][0]["message"]
    result = apps.submit_changes(gateway, [change("macro", "shipped", "search", delete=True)])
    assert result["failed"] == 1
    assert not [c for c in gateway.calls if c[0] in ("move", "delete")]


def test_object_in_default_can_still_be_repermissioned():
    gateway = FakeGateway([("macro", entry("macro", "shipped", "search", local=False))])
    result = apps.submit_changes(gateway, [change("macro", "shipped", "search", acl={
        "sharing": "global", "owner": "nobody", "read": ["*"], "write": ["admin"]})])
    assert result["applied"] == 1
    assert gateway.objects["/servicesNS/nobody/search/admin/macros/shipped"][1]["acl"]["sharing"] == "global"


def test_move_then_acl_writes_acl_at_the_new_location():
    gateway = FakeGateway([("savedsearch", entry("savedsearch", "Report A", "search"))])
    result = apps.submit_changes(gateway, [change("savedsearch", "Report A", "search", move_to="myapp", acl={
        "sharing": "global", "owner": "admin", "read": ["*"], "write": ["admin"]})])
    assert result["applied"] == 1
    acl_calls = [c for c in gateway.calls if c[0] == "acl"]
    assert acl_calls[0][1] == "/servicesNS/nobody/myapp/saved/searches/Report%20A"
    assert acl_calls[0][2]["perms.read"] == "*"


def test_acl_failure_after_move_reports_both():
    path = "/servicesNS/nobody/myapp/admin/macros/m1"
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))], refuse_acl=[path])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", move_to="myapp", acl={
        "sharing": "app", "owner": "admin", "read": ["*"], "write": []})])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and outcome["moved_to"] == "myapp"
    assert outcome["message"].startswith('Moved to "myapp", but its permissions were not changed')


def test_object_without_permission_rights_is_refused_before_writing():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", can_change_perms=False))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", acl={
        "sharing": "app", "owner": "admin", "read": ["*"], "write": []})])
    assert result["failed"] == 1
    assert "cannot change the permissions" in result["results"][0]["message"]
    assert not [c for c in gateway.calls if c[0] == "acl"]


def test_missing_object_is_reported_and_others_still_apply():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    result = apps.submit_changes(gateway, [
        change("macro", "gone", "search", delete=True),
        change("macro", "m1", "search", delete=True),
    ])
    assert (result["applied"], result["failed"]) == (1, 1)
    assert 'no longer in "search"' in result["results"][0]["message"]
    assert gateway.objects == {}


def test_post_accepts_json_and_form_bodies():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search")), ("macro", entry("macro", "m2", "search"))])
    body = json.dumps({"changes": [change("macro", "m1", "search", delete=True)]})
    status, result = apps.handle_request("POST", body, {}, gateway)
    assert status == 200 and result["applied"] == 1
    form = "changes=" + json.dumps([change("macro", "m2", "search", delete=True)])
    status, result = apps.handle_request("POST", form, {}, gateway)
    assert status == 200 and result["applied"] == 1


@pytest.mark.parametrize("body, status", [("", 400), ("[1]", 400), ("{not json", 400), ("a=b", 400)])
def test_post_rejects_malformed_bodies(body, status):
    assert apps.handle_request("POST", body, {}, FakeGateway())[0] == status


def test_other_methods_are_refused():
    assert apps.handle_request("DELETE", None, {}, FakeGateway())[0] == 405


# ------------------------------------------------------------------- copying

MACRO_FIELDS = {"required": ["definition"], "optional": ["args", "description", "iseval", "disabled"],
                "wildcard": []}


def test_copy_args_send_only_writable_fields_as_text():
    item = entry("savedsearch", "Report", "search", content={
        "search": "index=x", "is_scheduled": False, "dispatch.earliest_time": "-1h", "cron_schedule": "",
        "max_concurrent": 1, "eai:acl": {"app": "search"}, "eai:appName": "search", "next_scheduled_time": "x",
        "embed.enabled": None}, fields={"required": [], "optional": ["search", "is_scheduled", "cron_schedule",
                                                                    "max_concurrent", "embed.enabled"],
                                         "wildcard": ["dispatch\\..*"]})
    assert apps.copy_args(item) == {"name": "Report", "search": "index=x", "is_scheduled": "0",
                                    "dispatch.earliest_time": "-1h", "cron_schedule": "",
                                    "max_concurrent": "1"}


def test_copy_args_ignore_an_invalid_wildcard_pattern():
    item = entry("savedsearch", "Report", "search", content={"dispatch.x": "1", "other": "2"},
                 fields={"required": [], "optional": [], "wildcard": ["[", "dispatch\\..*"]})
    assert apps.copy_args(item) == {"name": "Report", "dispatch.x": "1"}


def test_copy_args_keep_a_dashboards_source():
    item = entry("view", "home", "search", content={"eai:data": "<dashboard/>", "isDashboard": True},
                 fields={"required": ["eai:data"], "optional": [], "wildcard": []})
    assert apps.copy_args(item) == {"name": "home", "eai:data": "<dashboard/>"}


def test_copy_creates_the_object_in_the_target_with_the_sources_permissions():
    source = entry("macro", "m1", "search", sharing="global", read=("*",), write=("admin", "power"),
                   content={"definition": "index=x", "disabled": False}, fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", source)])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp")], user="admin")
    assert result["applied"] == 1, result
    assert 'Copied search macro "m1" to "myapp".' == result["results"][0]["message"]
    create = [c for c in gateway.calls if c[0] == "create"][0]
    assert create[1] == "/servicesNS/nobody/myapp/admin/macros"
    assert create[2] == {"name": "m1", "definition": "index=x", "disabled": "0"}
    acl = [c for c in gateway.calls if c[0] == "acl"][0]
    assert acl[1] == "/servicesNS/nobody/myapp/admin/macros/m1"
    assert acl[2] == {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin,power"}
    # The original stays where it was.
    assert "/servicesNS/nobody/search/admin/macros/m1" in gateway.objects


def test_an_object_in_default_can_be_copied():
    source = entry("macro", "shipped", "search", local=False, content={"definition": "x"}, fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", source)])
    result = apps.submit_changes(gateway, [change("macro", "shipped", "search", copy_to="myapp")])
    assert result["applied"] == 1, result


def test_private_copy_stays_in_its_owners_namespace():
    source = entry("macro", "mine", "search", owner="alice", sharing="user", content={"definition": "x"},
                   fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", source)])
    apps.submit_changes(gateway, [change("macro", "mine", "search", ns="alice", copy_to="myapp")])
    assert [c[1] for c in gateway.calls if c[0] == "create"] == ["/servicesNS/alice/myapp/admin/macros"]
    assert not [c for c in gateway.calls if c[0] == "acl"]


def test_copy_refuses_to_overwrite_an_object_in_the_target():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", fields=MACRO_FIELDS)),
                           ("macro", entry("macro", "m1", "myapp"))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp")])
    assert result["failed"] == 1
    assert 'already exists in "myapp"' in result["results"][0]["message"]
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_copy_and_a_permission_change_on_the_original():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", content={"definition": "x"},
                                           fields=MACRO_FIELDS))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp", acl={
        "sharing": "global", "owner": "nobody", "read": ["*"], "write": []})])
    assert result["applied"] == 1
    assert "changed the original's permissions" in result["results"][0]["message"]
    assert gateway.objects["/servicesNS/nobody/search/admin/macros/m1"][1]["acl"]["sharing"] == "global"


@pytest.mark.parametrize("raw, message", [
    ([change("macro", "m", "search", copy_to="other", move_to="myapp")], "either moved or copied"),
    ([change("macro", "m", "search", copy_to="other", delete=True)], "cannot also be moved, copied"),
    ([change("alertaction", "email", "search", copy_to="other")], "cannot be copied"),
    ([change("macro", "m", "search", copy_to="search")], 'already in "search"'),
    ([change("macro", "m", "search", copy_to="system")], "not an app that objects can be copied to"),
])
def test_copy_requests_are_validated(raw, message):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes(raw)
    assert message in str(caught.value)


@pytest.mark.parametrize("type_id, name", [
    ("lookupfile", "a.csv"), ("nav", "default"), ("extraction", "st : EXTRACT-x"), ("tag", "eventtype=web"),
    ("fieldalias", "st : FIELDALIAS-x"), ("calcfield", "st : EVAL-x"), ("autolookup", "st : LOOKUP-x"),
    ("sourcetyperename", "st")])
def test_every_type_but_alert_actions_is_accepted_for_copying(type_id, name):
    changes = apps.parse_changes([change(type_id, name, "search", copy_to="other")])
    assert changes[0]["copy_to"] == "other"


def test_model_says_which_objects_can_be_copied():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search")),
                           ("lookupfile", entry("lookupfile", "a.csv", "search"))])
    by_type = {o["type"]: o for o in apps.read_model(gateway)["objects"]}
    assert by_type["macro"]["copyable"] is True
    assert by_type["lookupfile"]["copyable"] is True


class VisibleGateway(FakeGateway):
    """splunkd's visibility: a global object answers under every app's namespace."""

    def get_object(self, path, full=False):
        self.calls.append(("get", path))
        if path in self.objects:
            return self.objects[path][1]
        ns, app = apps.namespace_of(HOST + path)
        name = path.rsplit("/", 1)[1]
        for type_id, item in self.objects.values():
            if item["acl"]["sharing"] == "global" and path.endswith(
                    "/%s/%s" % (apps.TYPES[type_id]["endpoint"], name)):
                return item
        raise GatewayError("Object not found.", status=404)


def test_a_global_object_seen_from_the_target_app_is_not_a_clash():
    source = entry("macro", "m1", "search", sharing="global", content={"definition": "x"}, fields=MACRO_FIELDS)
    gateway = VisibleGateway([("macro", source)])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp")])
    assert result["applied"] == 1, result


def test_a_change_never_lands_on_another_apps_object_of_the_same_name():
    # m1 is no longer in myapp; a global m1 in search is still visible from
    # there, and must not be deleted in its place.
    gateway = VisibleGateway([("macro", entry("macro", "m1", "search", sharing="global"))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "myapp", delete=True)])
    assert result["failed"] == 1 and 'no longer in "myapp"' in result["results"][0]["message"]
    assert not [c for c in gateway.calls if c[0] == "delete"]


def test_details_of_an_object_in_another_app_are_not_returned():
    gateway = VisibleGateway([("macro", entry("macro", "m1", "search", sharing="global"))])
    status, _ = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "myapp",
                                                  "name": "m1"}, gateway)
    assert status == 404


def test_a_copy_whose_permissions_cannot_be_set_is_removed_again():
    source = entry("savedsearch", "Runs as owner", "search", owner="alice", sharing="global",
                   content={"search": "index=x"}, fields={"required": [], "optional": ["search"], "wildcard": []})
    gateway = FakeGateway([("savedsearch", source)],
                          refuse_acl=["/servicesNS/nobody/myapp/saved/searches/Runs%20as%20owner"])
    result = apps.submit_changes(gateway, [change("savedsearch", "Runs as owner", "search", copy_to="myapp")])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and outcome["copied_to"] is None
    assert 'was not copied to "myapp"' in outcome["message"] and "removed again" in outcome["message"]
    assert ("delete", "/servicesNS/nobody/myapp/saved/searches/Runs%20as%20owner") in gateway.calls
    assert "/servicesNS/nobody/myapp/saved/searches/Runs%20as%20owner" not in gateway.objects


def test_copy_done_but_original_permissions_refused_reports_the_copy():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", content={"definition": "x"},
                                           fields=MACRO_FIELDS))],
                          refuse_acl=["/servicesNS/nobody/search/admin/macros/m1"])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp", acl={
        "sharing": "global", "owner": "nobody", "read": ["*"], "write": []})])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and outcome["copied_to"] == "myapp"
    assert outcome["message"].startswith('Copied to "myapp", but the original\'s permissions were not changed')
    assert "/servicesNS/nobody/myapp/admin/macros/m1" in gateway.objects


# ------------------------------------------------------------------ clone

def test_clone_creates_a_second_object_in_the_same_app_with_the_sources_permissions():
    source = entry("macro", "m1", "search", sharing="global", read=("*",), write=("admin", "power"),
                   content={"definition": "index=x", "disabled": False}, fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", source)])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", clone_as="m1_clone1")], user="admin")
    assert result["applied"] == 1, result
    outcome = result["results"][0]
    assert outcome["message"] == 'Cloned search macro "m1" as "m1_clone1" in "search".'
    assert outcome["key"] == apps.object_key("macro", "nobody", "search", "m1_clone1")
    assert outcome["copied_to"] is None and outcome["moved_to"] is None
    create = [c for c in gateway.calls if c[0] == "create"][0]
    assert create[1] == "/servicesNS/nobody/search/admin/macros"
    assert create[2] == {"name": "m1_clone1", "definition": "index=x", "disabled": "0"}
    acl = [c for c in gateway.calls if c[0] == "acl"][0]
    assert acl[1] == "/servicesNS/nobody/search/admin/macros/m1_clone1"
    assert acl[2] == {"sharing": "global", "owner": "nobody", "perms.read": "*", "perms.write": "admin,power"}
    # The original is untouched.
    assert "/servicesNS/nobody/search/admin/macros/m1" in gateway.objects
    assert not [c for c in gateway.calls if c[0] in ("delete", "move")]


def test_private_clone_stays_in_its_owners_namespace():
    source = entry("macro", "mine", "search", owner="alice", sharing="user", content={"definition": "x"},
                   fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", source)])
    result = apps.submit_changes(gateway, [change("macro", "mine", "search", ns="alice", clone_as="mine_clone1")])
    assert result["applied"] == 1, result
    assert [c[1] for c in gateway.calls if c[0] == "create"] == ["/servicesNS/alice/search/admin/macros"]
    assert not [c for c in gateway.calls if c[0] == "acl"]
    assert result["results"][0]["key"] == apps.object_key("macro", "alice", "search", "mine_clone1")


def test_clone_refuses_a_name_the_app_already_has():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", fields=MACRO_FIELDS)),
                           ("macro", entry("macro", "m1_clone1", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", clone_as="m1_clone1")])
    assert result["failed"] == 1
    assert result["results"][0]["message"] == '"m1_clone1" already exists in "search", so "m1" was not cloned.'
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_two_clones_of_one_object_in_one_request():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", content={"definition": "x"},
                                           fields=MACRO_FIELDS))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", clone_as="m1_clone1"),
                                           change("macro", "m1", "search", clone_as="m1_clone2")])
    assert result["applied"] == 2, result
    assert [r["key"] for r in result["results"]] == [apps.object_key("macro", "nobody", "search", n)
                                                     for n in ("m1_clone1", "m1_clone2")]
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes([change("macro", "m1", "search", clone_as="m1_clone1"),
                            change("macro", "m1", "search", clone_as="m1_clone1")])
    assert "repeats an object" in str(caught.value)


@pytest.mark.parametrize("edit", [{"delete": True}, {"move_to": "myapp"}])
def test_clones_run_before_other_changes_to_the_source(edit):
    gateway = FakeGateway([("macro", entry("macro", "m1", "search", content={"definition": "x"},
                                           fields=MACRO_FIELDS))])
    # The delete or move is listed first; the clone must still copy the source as it was.
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", **edit),
                                           change("macro", "m1", "search", clone_as="m1_clone1")])
    assert result["applied"] == 2, result
    kinds = [c[0] for c in gateway.calls if c[0] in ("create", "delete", "move")]
    assert kinds == ["create", "delete" if "delete" in edit else "move"]
    assert result["results"][0]["key"] == apps.object_key("macro", "nobody", "search", "m1_clone1")


def test_a_clone_whose_permissions_cannot_be_set_is_removed_again():
    source = entry("savedsearch", "Report", "search", owner="alice", sharing="global",
                   content={"search": "index=x"}, fields={"required": [], "optional": ["search"], "wildcard": []})
    gateway = FakeGateway([("savedsearch", source)],
                          refuse_acl=["/servicesNS/nobody/search/saved/searches/Report_clone1"])
    result = apps.submit_changes(gateway, [change("savedsearch", "Report", "search", clone_as="Report_clone1")])
    outcome = result["results"][0]
    assert outcome["status"] == "error"
    assert 'was not cloned as "Report_clone1"' in outcome["message"] and "removed again" in outcome["message"]
    assert ("delete", "/servicesNS/nobody/search/saved/searches/Report_clone1") in gateway.calls
    assert "/servicesNS/nobody/search/saved/searches/Report_clone1" not in gateway.objects


def _copy_lines(caplog):
    return [r.getMessage() for r in caplog.records if "action=copy" in r.getMessage() or "action=clone" in r.getMessage()]


def test_a_refused_copy_or_clone_logs_no_applied_line_only_the_warning(caplog):
    # Recent changes reads the INFO line as an applied change: logged before the
    # permissions step, a refused copy showed as Applied and then as Not applied.
    source = entry("savedsearch", "Report", "search", owner="alice", sharing="global",
                   content={"search": "index=x"}, fields={"required": [], "optional": ["search"], "wildcard": []})
    gateway = FakeGateway([("savedsearch", source)],
                          refuse_acl=["/servicesNS/nobody/search/saved/searches/Report_clone1",
                                      "/servicesNS/nobody/myapp/saved/searches/Report"])
    with caplog.at_level("INFO", logger="easyadmin"):
        apps.submit_changes(gateway, [change("savedsearch", "Report", "search", clone_as="Report_clone1")], user="admin")
        apps.submit_changes(gateway, [change("savedsearch", "Report", "search", copy_to="myapp")], user="admin")
    assert _copy_lines(caplog) == []
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2 and all("permissions refused" in w for w in warnings)


def test_a_refused_copy_that_cannot_be_removed_logs_no_applied_line_either(caplog):
    source = entry("savedsearch", "Report", "search", owner="alice", sharing="global",
                   content={"search": "index=x"}, fields={"required": [], "optional": ["search"], "wildcard": []})
    path = "/servicesNS/nobody/search/saved/searches/Report_clone1"
    gateway = FakeGateway([("savedsearch", source)], refuse_acl=[path])

    def refuse_delete(target):
        raise apps.GatewayError(403, "no")
    gateway.delete_object = refuse_delete
    with caplog.at_level("INFO", logger="easyadmin"):
        result = apps.submit_changes(gateway, [change("savedsearch", "Report", "search", clone_as="Report_clone1")])
    assert result["results"][0]["status"] == "error" and "still in" in result["results"][0]["message"]
    assert _copy_lines(caplog) == []
    assert [r.getMessage().split(":")[0].split(" ", 1)[1] for r in caplog.records if r.levelname == "WARNING"] == [
        'clone of "Report" as "Report_clone1" in search left behind',
        'clone of "Report" as "Report_clone1" in search']


def test_a_shared_and_a_private_copy_each_log_one_line_once_made(caplog):
    shared = entry("macro", "m1", "search", sharing="global", content={"definition": "x"}, fields=MACRO_FIELDS)
    private = entry("macro", "mine", "search", owner="alice", sharing="user", content={"definition": "x"},
                    fields=MACRO_FIELDS)
    gateway = FakeGateway([("macro", shared), ("macro", private)])
    with caplog.at_level("INFO", logger="easyadmin"):
        apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="myapp"),
                                      change("macro", "m1", "search", clone_as="m1_clone1"),
                                      change("macro", "mine", "search", ns="alice", clone_as="mine_clone1")],
                            user="admin")
    # Clones run before copies in a request.
    assert _copy_lines(caplog) == [
        'user=admin action=clone type=macro app=search to=search owner_ns=nobody name="m1" as="m1_clone1"',
        'user=admin action=clone type=macro app=search to=search owner_ns=alice name="mine" as="mine_clone1"',
        'user=admin action=copy type=macro app=search to=myapp owner_ns=nobody name="m1" as="m1"',
    ]


def test_clone_of_an_object_that_has_gone_is_reported():
    gateway = FakeGateway([])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", clone_as="m1_clone1")])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and 'no longer in "search"' in outcome["message"]
    assert not [c for c in gateway.calls if c[0] == "create"]


@pytest.mark.parametrize("raw, message", [
    ([change("macro", "m", "search", clone_as="m_clone1", move_to="myapp")], "staged on its own"),
    ([change("macro", "m", "search", clone_as="m_clone1", copy_to="myapp")], "staged on its own"),
    ([change("macro", "m", "search", clone_as="m_clone1", delete=True)], "staged on its own"),
    ([change("macro", "m", "search", clone_as="m_clone1",
             acl={"sharing": "app", "owner": "nobody", "read": [], "write": []})], "staged on its own"),
    ([change("macro", "m", "search", clone_as="m_clone1",
             settings=[{"name": "definition", "value": "x", "previous": "y"}])], "staged on its own"),
    ([change("macro", "m", "search", clone_as="")], "must be a non-empty string"),
    ([change("macro", "m", "search", clone_as="m")], "must differ"),
    ([change("macro", "m", "search", clone_as=" m_clone1")], "leading or trailing spaces"),
    ([change("macro", "m", "search", clone_as="m_clone1 ")], "leading or trailing spaces"),
    ([change("macro", "m", "search", clone_as="m\n_clone1")], "control characters"),
    ([change("macro", "m", "search", clone_as=5)], "must be a non-empty string"),
    ([change("tag", "eventtype=web", "search", clone_as="x_clone1")], "cannot be cloned"),
    ([change("lookupfile", "a.csv", "search", clone_as="b.csv")], "cannot be cloned"),
    ([change("nav", "default", "search", clone_as="default_clone1")], "cannot be cloned"),
    ([change("extraction", "st : EXTRACT-x", "search", clone_as="x_clone1")], "cannot be cloned"),
])
def test_clone_requests_are_validated(raw, message):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes(raw)
    assert message in str(caught.value)


# ------------------------------------------------------- explicit settings

def test_explicit_settings_merge_the_objects_own_layers():
    files = {
        "default": "[default]\ndispatch.earliest_time = -24h\n[Report]\nsearch = index=a\ndescription = old\n",
        "local": "[Report]\ndescription = new\ncron_schedule = 0 * * * *\n[Other]\nsearch = index=b\n",
        "user": None,
    }
    settings = apps.explicit_settings({k: v for k, v in files.items() if v}, "Report")
    assert [(s["name"], s["value"], s["layer"]) for s in settings] == [
        ("cron_schedule", "0 * * * *", "local"),
        ("description", "new", "local"),
        ("search", "index=a", "default"),
    ]


def test_explicit_settings_mask_secrets_and_ignore_the_default_stanza():
    settings = apps.explicit_settings({"local": "[a]\npassword = hunter2\n[default]\nx = 1\n"}, "a")
    assert settings == [{"name": "password", "layer": "local", "value": "********", "truncated": False,
                         "secret": True, "overrides": []}]


def test_private_object_settings_come_from_the_owners_folder():
    settings = apps.explicit_settings({"local": "[m]\ndefinition = shared\n", "user": "[m]\ndefinition = mine\n"}, "m")
    assert settings == [{"name": "definition", "layer": "user", "value": "mine", "truncated": False,
                         "secret": False, "overrides": [{"layer": "local", "value": "shared", "truncated": False}]}]


class ConfGateway(FakeGateway):
    def __init__(self, objects=(), capabilities=("admin_all_objects",), files=None):
        FakeGateway.__init__(self, objects, capabilities=capabilities)
        self.files = files or {}
        self.reads = []

    def read_own_conf(self, conf, app, user, must_read=None):
        self.reads.append((conf, app, user))
        return self.files


def test_details_include_the_objects_own_settings_for_admins():
    gateway = ConfGateway([("macro", entry("macro", "m1", "search", content={"definition": "x", "iseval": False}))],
                          files={"local": "[m1]\ndefinition = x\n"})
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search", "name": "m1"},
                                       gateway)
    assert status == 200
    assert body["explicit"] == [{"name": "definition", "layer": "local", "value": "x", "truncated": False,
                                 "secret": False, "overrides": []}]
    assert body["explicit_conf"] == "macros" and body["explicit_note"] is None
    assert gateway.reads == [("macros", "search", None)]
    assert len(body["settings"]) == 2   # the full list is still there, for "show all"


def test_private_objects_also_read_the_owners_folder():
    gateway = ConfGateway([("macro", entry("macro", "mine", "search", owner="alice", sharing="user"))])
    apps.handle_request("GET", None, {"type": "macro", "ns": "alice", "app": "search", "name": "mine"}, gateway)
    assert gateway.reads == [("macros", "search", "alice")]


def test_without_admin_all_objects_no_files_are_read():
    gateway = ConfGateway([("macro", entry("macro", "m1", "search"))], capabilities=("search",))
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search", "name": "m1"},
                                       gateway)
    assert status == 200 and body["explicit"] is None and body["explicit_note"] == "capability"
    assert gateway.reads == []


def test_types_without_a_stanza_say_so():
    gateway = ConfGateway([("view", entry("view", "home", "search"))])
    status, body = apps.handle_request("GET", None, {"type": "view", "ns": "nobody", "app": "search", "name": "home"},
                                       gateway)
    assert body["explicit"] is None and body["explicit_note"] == "kind" and gateway.reads == []


# -------------------------------------------- objects in default with links

def _shipped_report(name="Shipped report"):
    # As splunkd lists a saved search from a default folder: move and remove
    # links, but acl.removable false (observed on 10.6.1).
    item = entry("savedsearch", name, "search", content={"search": "index=x"},
                 fields={"required": [], "optional": ["search"], "wildcard": []})
    item["acl"]["removable"] = False
    return item


def test_a_link_without_removable_does_not_make_an_object_movable():
    obj = apps.build_object("savedsearch", _shipped_report())
    assert obj["movable"] is False and obj["removable"] is False and obj["copyable"] is True


def test_moving_it_is_refused_before_splunkd_and_a_copy_is_offered():
    gateway = FakeGateway([("savedsearch", _shipped_report())])
    result = apps.submit_changes(gateway, [change("savedsearch", "Shipped report", "search", move_to="myapp")])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and outcome["copy_instead"] is True
    assert outcome["message"] == ('"Shipped report" ships in the "search" app\'s default folder, '
                                  'so it cannot be moved. Copy it instead.')
    assert not [c for c in gateway.calls if c[0] == "move"]


def test_splunkds_own_refusal_reads_plainly_and_offers_a_copy():
    class Refusing(FakeGateway):
        def move_object(self, path, app, user):
            raise GatewayError("This saved search failed to handle move request due to Object id=x cannot "
                               "be deleted and thus it cannot be moved in config=savedsearches", status=400)
    gateway = Refusing([("macro", entry("macro", "m1", "search"))])
    outcome = apps.submit_changes(gateway, [change("macro", "m1", "search", move_to="myapp")])["results"][0]
    assert outcome["copy_instead"] is True
    assert outcome["message"].startswith('"m1" ships in the "search" app\'s default folder, so splunkd will not')


def test_deleting_it_is_refused_too():
    gateway = FakeGateway([("savedsearch", _shipped_report())])
    outcome = apps.submit_changes(gateway, [change("savedsearch", "Shipped report", "search",
                                                   delete=True)])["results"][0]
    assert outcome["status"] == "error" and "cannot be deleted" in outcome["message"]
    assert not [c for c in gateway.calls if c[0] == "delete"]


# ------------------------------------------------------------- creating apps

def new_app(name="my_app", **fields):
    spec = {"name": name, "label": "My App"}
    spec.update(fields)
    return spec


def test_new_app_sends_exactly_the_allowed_postargs():
    gateway = FakeGateway()
    result = apps.submit_changes(gateway, None, user="admin", raw_apps=[
        new_app(description="Notes", author="alice", visible=False, version="2.1")])
    assert gateway.calls == [("create_app", {"name": "my_app", "template": "barebones", "label": "My App",
                                             "visible": "0", "version": "2.1", "description": "Notes",
                                             "author": "alice"})]
    assert result["apps"] == [{"name": "my_app", "status": "applied", "message": 'Created the app "my_app".'}]
    assert (result["applied"], result["failed"], result["results"]) == (1, 0, [])


def test_new_app_defaults_to_version_1_0_0_and_omits_empty_text():
    gateway = FakeGateway()
    apps.submit_changes(gateway, [], raw_apps=[new_app(description="", author="  ")])
    assert gateway.calls[0][1] == {"name": "my_app", "template": "barebones", "label": "My App",
                                   "visible": "1", "version": "1.0.0"}


@pytest.mark.parametrize("spec, text", [
    (new_app(filename="/tmp/x.tgz"), "filename"),
    (new_app(template="sample_app"), "template"),
    (new_app("has space"), "not a valid app ID"),
    (new_app("a/b"), "not a valid app ID"),
    (new_app(".."), "not a valid app ID"),
    (new_app("-lead"), "not a valid app ID"),
    (new_app("x" * 101), "longer than 100"),
    (new_app(""), "needs an app ID"),
    (new_app("system"), "already exists"),
    (new_app("myapp"), "already exists"),
    (new_app("MyApp"), "already exists"),
    (new_app(label="abcd"), "at least 5"),
    (new_app(label="x" * 81), "longer than 80"),
    (new_app(label="Splunk for Things"), "Splunk for"),
    (new_app(label="splunk FOR things"), "Splunk for"),
    (new_app(label="    "), "label is required"),
    (new_app(label=5), "must be text"),
    (new_app(description="a\x00b"), "control characters"),
    (new_app(author="a\nb"), "control characters"),
    (new_app(version="1.0 beta"), "not a valid version"),
    (new_app(version="../1"), "not a valid version"),
    (new_app(visible="yes"), "true or false"),
    ("my_app", "must be an object"),
])
def test_new_app_refusals_create_nothing(spec, text):
    gateway = FakeGateway()
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.submit_changes(gateway, None, raw_apps=[spec])
    assert text in str(caught.value) and caught.value.status == 400
    assert not [c for c in gateway.calls if c[0] == "create_app"]


def test_new_apps_must_be_a_short_list_of_distinct_names():
    gateway = FakeGateway()
    with pytest.raises(apps.EasyAdminError, match="must be a list"):
        apps.submit_changes(gateway, None, raw_apps={"name": "x"})
    with pytest.raises(apps.EasyAdminError, match="At most 20"):
        apps.submit_changes(gateway, None, raw_apps=[new_app("a%d" % n) for n in range(21)])
    with pytest.raises(apps.EasyAdminError, match="named twice"):
        apps.submit_changes(gateway, None, raw_apps=[new_app("one"), new_app("ONE")])
    assert not [c for c in gateway.calls if c[0] == "create_app"]


def test_creating_apps_needs_one_of_the_two_capabilities():
    gateway = FakeGateway(capabilities=("search",))
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.submit_changes(gateway, None, raw_apps=[new_app()])
    assert caught.value.status == 403 and not [c for c in gateway.calls if c[0] == "create_app"]
    for cap in apps.CREATE_APP_CAPS:
        gateway = FakeGateway(capabilities=(cap,))
        assert apps.submit_changes(gateway, None, raw_apps=[new_app()])["applied"] == 1


def test_changes_alone_need_no_create_capability():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))], capabilities=())
    assert apps.submit_changes(gateway, [change("macro", "m1", "search", delete=True)])["applied"] == 1


def test_a_request_with_neither_apps_nor_changes_is_refused():
    for changes, new in ((None, None), ([], []), ([], None)):
        with pytest.raises(apps.EasyAdminError):
            apps.submit_changes(FakeGateway(), changes, raw_apps=new)


def test_apps_are_created_before_objects_are_copied_into_them():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="my_app")],
                                 raw_apps=[new_app()])
    kinds = [c[0] for c in gateway.calls]
    assert kinds.index("create_app") < kinds.index("create")
    assert result["results"][0]["status"] == "applied" and result["failed"] == 0 and result["applied"] == 2


def test_a_change_into_an_app_that_was_not_created_is_not_attempted():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search")), ("macro", entry("macro", "m2", "search"))],
                          refuse_create={"my_app": 409})
    result = apps.submit_changes(gateway, [change("macro", "m1", "search", copy_to="my_app"),
                                           change("macro", "m2", "search", move_to="my_app")],
                                 raw_apps=[new_app()])
    assert result["apps"][0]["status"] == "error"
    assert result["apps"][0]["message"] == 'An app called "my_app" already exists, so it was not created.'
    assert [r["message"] for r in result["results"]] == [
        '"m1" was not copied: the app "my_app" was not created.',
        '"m2" was not moved: the app "my_app" was not created.']
    assert [r["status"] for r in result["results"]] == ["error", "error"]
    assert (result["applied"], result["failed"]) == (0, 3)
    assert not [c for c in gateway.calls if c[0] in ("create", "move")]


def test_another_refusal_is_reported_per_app_and_the_rest_go_on():
    gateway = FakeGateway(refuse_create={"first": 403})
    result = apps.submit_changes(gateway, None, raw_apps=[new_app("first"), new_app("second")])
    assert [a["status"] for a in result["apps"]] == ["error", "applied"]
    assert result["apps"][0]["message"].startswith('The app "first" was not created: ')
    assert "second" in gateway.app_names


def test_restart_required_is_read_from_splunkd_after_everything_ran():
    assert apps.submit_changes(FakeGateway(restart=True), None, raw_apps=[new_app()])["restart_required"] is True
    assert apps.submit_changes(FakeGateway(restart=False), None, raw_apps=[new_app()])["restart_required"] is False


def test_a_failed_restart_check_never_fails_the_apply():
    gateway = FakeGateway(restart=GatewayError("no", status=403))
    result = apps.submit_changes(gateway, None, raw_apps=[new_app()])
    assert result["restart_required"] is False and result["applied"] == 1


def test_post_carries_apps_and_changes_in_one_json_document():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    body = json.dumps({"apps": [new_app()], "changes": [change("macro", "m1", "search", copy_to="my_app")]})
    status, result = apps.handle_request("POST", body, {}, gateway)
    assert status == 200 and result["applied"] == 2
    status, result = apps.handle_request("POST", json.dumps({"apps": [new_app("other_two")]}), {}, gateway)
    assert status == 200 and result["applied"] == 1
    status, result = apps.handle_request("POST", json.dumps({"apps": [new_app("third")]}), {},
                                         FakeGateway(capabilities=()))
    assert status == 403


def test_model_says_whether_the_caller_can_create_apps():
    for caps, expected in (((), False), (("search",), False), (("edit_local_apps",), True),
                           (("admin_all_objects",), True)):
        assert apps.read_model(FakeGateway(capabilities=caps))["can_create_apps"] is expected


def test_model_says_whether_the_caller_can_export_apps():
    for caps, expected in (((), False), (("edit_local_apps",), False), (("admin_all_objects",), True)):
        assert apps.read_model(FakeGateway(capabilities=caps))["can_export"] is expected


def test_model_says_whether_the_users_list_is_complete():
    # splunkd lists only the caller without edit_user, and only grantable users with edit_user alone,
    # so only a full administrator's list can say that an owner no longer exists.
    for caps, expected in (((), False), (("edit_user",), False), (("admin_all_objects",), False),
                           (("edit_user", "admin_all_objects"), True)):
        assert apps.read_model(FakeGateway(capabilities=caps))["users_complete"] is expected


def test_a_users_list_that_failed_is_never_complete():
    class NoUsers(FakeGateway):
        def list_user_names(self):
            raise GatewayError("You do not have permission.", status=403)

    model = apps.read_model(NoUsers(capabilities=("edit_user", "admin_all_objects")))
    assert model["users"] == [] and model["users_complete"] is False


def test_build_model_defaults_to_an_incomplete_users_list():
    model = apps.build_model([], {}, {}, [], ["admin"], {"username": "admin", "capabilities": []})
    assert model["users_complete"] is False


def test_a_get_with_export_returns_the_package_and_not_the_model():
    class ExportGateway(FakeGateway):
        def read_app_files(self, app, folders=None):
            self.calls.append(("read_app_files", app))
            return [("default/app.conf", b"[launcher]\nversion = 2.0\n", 0o644)]

    gateway = ExportGateway(capabilities=("admin_all_objects",))
    status, body = apps.handle_request("GET", None, {"export": "myapp", "merge": "0"}, gateway, user="alice")
    assert status == 200 and body.filename == "myapp-2.0.spl" and body.summary["filename"] == "myapp-2.0.spl"
    assert ("read_app_files", "myapp") in gateway.calls


def test_a_get_with_contents_and_format_names_the_package_tgz():
    # New in item 148: before it, the name stayed .spl whatever the query said.
    class ExportGateway(FakeGateway):
        def read_app_files(self, app, folders=None):
            self.calls.append(("read_app_files", app, folders))
            return [("default/app.conf", b"[launcher]\nversion = 2.0\n", 0o644)]

    gateway = ExportGateway(capabilities=("admin_all_objects",))
    query = {"export": "myapp", "contents": "config", "format": "tgz"}
    status, body = apps.handle_request("GET", None, query, gateway, user="alice")
    assert status == 200 and body.filename == "myapp-2.0.tgz" and body.summary["contents"] == "config"
    assert ("read_app_files", "myapp", ("default", "local", "metadata", "lookups")) in gateway.calls


def test_export_errors_come_back_as_their_status():
    status, body = apps.handle_request("GET", None, {"export": "myapp"}, FakeGateway(capabilities=("search",)))
    assert status == 403 and body["messages"][0]["type"] == "ERROR"
    status, _body = apps.handle_request("GET", None, {"export": "../x"}, FakeGateway(capabilities=("admin_all_objects",)))
    assert status == 400


# -------------------------------------- capability checks read only the capabilities

def test_a_details_click_reads_only_the_capabilities():
    gateway = ConfGateway([("macro", entry("macro", "m1", "search", content={"definition": "x"}))],
                          files={"local": "[m1]\ndefinition = x\n"})
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search", "name": "m1"},
                                       gateway)
    assert status == 200 and body["explicit"] is not None
    assert gateway.context_reads == ["caller_capabilities"]


def test_a_details_click_without_admin_all_objects_still_reads_the_context_once():
    gateway = ConfGateway([("macro", entry("macro", "m1", "search"))], capabilities=("search",))
    status, body = apps.handle_request("GET", None, {"type": "macro", "ns": "nobody", "app": "search", "name": "m1"},
                                       gateway)
    assert status == 200 and body["explicit_note"] == "capability"
    assert gateway.context_reads == ["caller_capabilities"]


def test_the_model_reads_the_full_context_and_has_no_theme():
    gateway = FakeGateway()
    assert "theme" not in apps.read_model(gateway)
    assert gateway.context_reads == ["current_context"]


def test_creating_apps_reads_only_the_capabilities():
    gateway = FakeGateway(capabilities=("edit_local_apps",))
    apps.submit_changes(gateway, None, raw_apps=[new_app()])
    assert gateway.context_reads == ["caller_capabilities"]


# ----------------------------------------------------------- request size cap
#
# Neither Splunk Web nor splunkd stopped a 64 MB body (probed on 10.6.1), so
# the app caps the whole POST body itself, before parsing.

def _padded_body(total_bytes):
    """A JSON body of exactly ``total_bytes`` bytes with no changes in it."""
    head = '{"changes": [], "pad": "'
    tail = '"}'
    return head + "x" * (total_bytes - len(head) - len(tail)) + tail


def test_request_size_counts_utf8_bytes():
    assert apps.request_size(None) == 0
    assert apps.request_size("") == 0
    assert apps.request_size("abc") == 3
    assert apps.request_size(u"\u00e9" * 10) == 20      # two bytes each, not one character
    assert apps.request_size(b"\xff" * 7) == 7          # bytes are counted as they are
    assert apps.request_size(u"\u20ac") == 3


@pytest.mark.parametrize("count, text", [
    (16 * 1024 * 1024, "16 MB"),
    (1024 * 1024, "1 MB"),
    (int(17.2 * 1024 * 1024), "17.2 MB"),
    (16 * 1024 * 1024 + 1, "16 MB"),
    (0, "0 MB"),
    (1536 * 1024, "1.5 MB"),
])
def test_megabytes_text(count, text):
    assert megabytes(count) == text


def test_cap_is_16_mb():
    assert apps.MAX_REQUEST_BYTES == 16 * 1024 * 1024


def test_post_over_the_cap_is_refused_before_parsing_and_touches_nothing():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    body = _padded_body(apps.MAX_REQUEST_BYTES + 1)
    status, result = apps.handle_request("POST", body, {}, gateway)
    assert status == 413
    text = result["messages"][0]["text"]
    assert "16 MB" in text and "smaller batches" in text
    assert gateway.calls == [] and gateway.context_reads == []
    assert len(gateway.objects) == 1


def test_refusal_names_both_sizes():
    body = _padded_body(int(17.2 * 1024 * 1024))
    status, result = apps.handle_request("POST", body, {}, FakeGateway())
    assert status == 413
    text = result["messages"][0]["text"]
    assert "17.2 MB" in text and "16 MB" in text


def test_the_apply_refusal_message_and_log_line_are_exact(caplog):
    # Pins the wording byte for byte: this check is shared with the role page,
    # which says "save"; the Apply wording and the lower-case log word must survive.
    body = _padded_body(int(17.2 * 1024 * 1024))
    assert apps.request_size(body) == 18035507
    with caplog.at_level("WARNING", logger="easyadmin"):
        status, result = apps.handle_request("POST", body, {}, FakeGateway(), user="alice")
    assert status == 413
    assert result["messages"][0]["text"] == (
        "This Apply is 17.2 MB, and one Apply can send at most 16 MB. Apply the changes in smaller batches.")
    assert [record.getMessage() for record in caplog.records] == [
        "user=alice action=apply page=apps refused: request is 18035507 bytes, over the 16777216 byte limit"]


EXPORT_REFUSAL = ("Nothing was exported. This export is 17.2 MB, and one export can send at most 16 MB. "
                  "Export fewer objects at a time.")
EXPORT_REFUSAL_LOG = "user=alice action=export page=apps refused: request is 18035507 bytes, over the 16777216 byte limit"


def _padded_export(total_bytes, head='{"export_objects": [], "pad": "', tail='"}', as_bytes=False):
    body = head + "x" * (total_bytes - len(head) - len(tail)) + tail
    return body.encode("utf-8") if as_bytes else body


def test_the_export_refusal_message_and_log_line_are_exact(caplog):
    # The person was exporting, so the message must not tell them to Apply.
    body = _padded_export(int(17.2 * 1024 * 1024))
    assert apps.request_size(body) == 18035507
    gateway = FakeGateway()
    with caplog.at_level("WARNING", logger="easyadmin"):
        status, result = apps.handle_request("POST", body, {}, gateway, user="alice")
    assert status == 413
    assert result["messages"][0]["text"] == EXPORT_REFUSAL
    assert [record.getMessage() for record in caplog.records] == [EXPORT_REFUSAL_LOG]
    assert gateway.calls == [] and gateway.context_reads == []


@pytest.mark.parametrize("head, as_bytes", [
    ('{"mode": "local", "files": "bundle", "export_objects": [], "pad": "', False),
    ('{"export_objects":[],"pad":"', False),
    ('{"export_objects" :   [], "pad": "', False),
    ('{"export_objects"\n:\n[], "pad": "', False),
    ('{"export_objects": [], "pad": "', True),
])
def test_an_export_body_is_recognised_by_its_key_wherever_it_sits(head, as_bytes):
    body = _padded_export(int(17.2 * 1024 * 1024), head=head, as_bytes=as_bytes)
    assert apps.request_size(body) == 18035507
    status, result = apps.handle_request("POST", body, {}, FakeGateway(), user="alice")
    assert status == 413
    assert result["messages"][0]["text"] == EXPORT_REFUSAL


def test_text_that_only_mentions_export_objects_keeps_the_apply_wording():
    # json.dumps escapes the quotes inside a string value, so the key pattern cannot match it.
    body = json.dumps({"changes": [], "note": '"export_objects": 1', "pad": "x" * apps.MAX_REQUEST_BYTES})
    status, result = apps.handle_request("POST", body, {}, FakeGateway(), user="alice")
    assert status == 413
    assert result["messages"][0]["text"].startswith("This Apply is ")
    assert "export" not in result["messages"][0]["text"].lower()


def test_an_export_body_at_the_cap_is_not_refused_for_size():
    body = _padded_export(apps.MAX_REQUEST_BYTES)
    status, result = apps.handle_request("POST", body, {}, FakeGateway(), user="alice")
    assert status != 413


def test_the_server_export_refusal_matches_the_page():
    """easyadmin_apps.js says the same sentence before sending (exportRefusal); they must not drift."""
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "apps", "easyadmin", "appserver", "static", "easyadmin_apps.js")
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    for piece in ("'Nothing was exported. This export is '", "', and one export can send at most '",
                  "'. Export fewer objects at a time.'"):
        assert piece in source
    assert EXPORT_REFUSAL == ("Nothing was exported. This export is " + "17.2 MB"
                              + ", and one export can send at most " + "16 MB"
                              + ". Export fewer objects at a time.")


def test_post_over_the_cap_is_refused_for_bytes_and_form_bodies_too():
    over = _padded_body(apps.MAX_REQUEST_BYTES + 1)
    assert apps.handle_request("POST", over.encode("utf-8"), {}, FakeGateway())[0] == 413
    assert apps.handle_request("POST", "changes=" + "x" * apps.MAX_REQUEST_BYTES, {}, FakeGateway())[0] == 413


def test_post_exactly_at_the_cap_is_not_refused_for_size():
    status, result = apps.handle_request("POST", _padded_body(apps.MAX_REQUEST_BYTES), {}, FakeGateway())
    assert status == 400
    assert "no changes" in result["messages"][0]["text"].lower()


def test_the_cap_is_in_bytes_not_characters():
    # 8 MiB of two-byte characters is 8 Mi characters but 16 MiB of bytes.
    half = apps.MAX_REQUEST_BYTES // 2
    head = '{"changes": [], "pad": "'
    exact = head + u"\u00e9" * ((apps.MAX_REQUEST_BYTES - len(head) - 4) // 2) + 'xx"}'
    assert apps.request_size(exact) == apps.MAX_REQUEST_BYTES
    assert len(exact) < half + 100            # far fewer characters than the cap
    assert apps.handle_request("POST", exact, {}, FakeGateway())[0] == 400
    assert apps.handle_request("POST", exact + " ", {}, FakeGateway())[0] == 413


def test_the_page_caps_at_the_same_size():
    """easyadmin_apps.js refuses at staging with the server's number (kept in easyadmin_common.js,
    which it takes the cap from); they must not drift."""
    import os
    static = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "apps", "easyadmin", "appserver", "static")
    with open(os.path.join(static, "easyadmin_common.js"), encoding="utf-8") as handle:
        shared = handle.read()
    with open(os.path.join(static, "easyadmin_apps.js"), encoding="utf-8") as handle:
        source = handle.read()
    assert "var MAX_REQUEST_BYTES = 16 * 1024 * 1024;" in shared
    assert "var MAX_REQUEST_BYTES = common.MAX_REQUEST_BYTES;" in source
    assert apps.MAX_REQUEST_BYTES == 16 * 1024 * 1024


# ------------------------------------------------- locked objects with local changes
# Splunk refuses every delete of an object that ships in a default folder, and no
# REST call removes only its local layer (probed on 10.6.1, see the README), so
# the page names the local file instead of offering a delete.

def test_local_stanzas_counts_only_stanzas_that_set_a_key():
    text = "[alpha]\ndescription = x\n\n[alpha_two]\n\n# [ghost]\n[beta]\ndisabled = 1\n"
    assert apps.local_stanzas(text) == {"alpha", "beta"}
    assert apps.local_stanzas("") == set()


def locked(type_id, name, app="search"):
    return entry(type_id, name, app, local=False)


class LocalGateway(ConfGateway):
    def __init__(self, objects=(), capabilities=("admin_all_objects",), local=None):
        ConfGateway.__init__(self, objects, capabilities=capabilities)
        self.local = local or {}
        self.local_reads = []

    def read_local_conf(self, conf, app):
        self.local_reads.append((conf, app))
        return self.local.get((conf, app))


def test_mark_local_changes_names_the_file_for_a_locked_object_with_a_local_stanza():
    objects = [apps.build_object("savedsearch", locked("savedsearch", "Shipped")),
               apps.build_object("macro", locked("macro", "plain"))]
    reads = []

    def read_local(conf, app):
        reads.append((conf, app))
        return "[Shipped]\ndescription = x\n" if conf == "savedsearches" else "[other]\na = b\n"

    apps.mark_local_changes(objects, read_local)
    assert objects[0]["local_file"] == "etc/apps/search/local/savedsearches.conf"
    assert objects[1]["local_file"] is None
    assert sorted(reads) == [("macros", "search"), ("savedsearches", "search")]


def test_mark_local_changes_skips_what_can_be_removed_and_what_is_not_a_stanza():
    objects = [apps.build_object("savedsearch", entry("savedsearch", "mine", "search")),
               apps.build_object("extraction", locked("extraction", "EXTRACT-a")),
               apps.build_object("view", locked("view", "home"))]
    reads = []
    apps.mark_local_changes(objects, lambda conf, app: reads.append((conf, app)))
    assert reads == []
    assert [o["local_file"] for o in objects] == [None, None, None]


def test_mark_local_changes_reads_each_file_once_and_names_the_system_file():
    objects = [apps.build_object("savedsearch", locked("savedsearch", "a")),
               apps.build_object("savedsearch", locked("savedsearch", "b")),
               apps.build_object("macro", locked("macro", "m", app="system"))]
    reads = []

    def read_local(conf, app):
        reads.append((conf, app))
        return "[a]\nx = 1\n[m]\ny = 2\n"

    apps.mark_local_changes(objects, read_local)
    assert sorted(reads) == [("macros", "system"), ("savedsearches", "search")]
    assert [o["local_file"] for o in objects] == ["etc/apps/search/local/savedsearches.conf", None,
                                                  "etc/system/local/macros.conf"]


def test_mark_local_changes_survives_an_unreadable_file():
    objects = [apps.build_object("savedsearch", locked("savedsearch", "a"))]
    apps.mark_local_changes(objects, lambda conf, app: None)
    assert objects[0]["local_file"] is None


def test_every_object_has_the_local_file_key():
    assert apps.build_object("macro", entry("macro", "m", "search"))["local_file"] is None


def test_the_model_marks_local_changes_for_admins_without_a_second_context_read():
    gateway = LocalGateway([("savedsearch", locked("savedsearch", "Shipped")),
                            ("macro", entry("macro", "mine", "search"))],
                           local={("savedsearches", "search"): "[Shipped]\ndisabled = 1\n"})
    model = apps.read_model(gateway)
    by_name = {o["name"]: o for o in model["objects"]}
    assert by_name["Shipped"]["local_file"] == "etc/apps/search/local/savedsearches.conf"
    assert by_name["mine"]["local_file"] is None
    assert gateway.context_reads == ["current_context"]


def test_the_model_reads_no_files_without_admin_all_objects():
    gateway = LocalGateway([("savedsearch", locked("savedsearch", "Shipped"))],
                           capabilities=("edit_local_apps",),
                           local={("savedsearches", "search"): "[Shipped]\ndisabled = 1\n"})
    model = apps.read_model(gateway)
    assert gateway.local_reads == []
    assert [o["local_file"] for o in model["objects"]] == [None]


# ------------------------------------------------------- app permissions

def app_acl(app="myapp", sharing="app", read=("*",), write=("admin",)):
    return {"app": app, "sharing": sharing, "read": list(read), "write": list(write)}


def test_model_lists_each_apps_permissions_and_what_splunkd_allows():
    gateway = FakeGateway(app_acls={
        "myapp": {"sharing": "global", "owner": "alice", "perms": {"read": "*", "write": ["admin", "sc_admin"]}},
        "other": {"can_change_perms": False, "can_share_global": False, "perms": {"read": ["admin"], "write": "admin"}},
    }, objects=[("macro", entry("macro", "ghost", "hidden_app")),
                         ("macro", entry("macro", "sysmacro", "system", local=False))])
    by_name = {a["name"]: a for a in apps.read_model(gateway)["apps"]}
    mine = by_name["myapp"]
    assert (mine["sharing"], mine["owner"], mine["read"], mine["write"]) == (
        "global", "alice", ["*"], ["admin", "sc_admin"])
    assert (mine["can_change_perms"], mine["can_share_app"], mine["can_share_global"]) == (True, True, True)
    other = by_name["other"]
    assert (other["read"], other["write"]) == (["admin"], ["admin"])
    assert (other["can_change_perms"], other["can_share_global"]) == (False, False)
    # An app splunkd did not list, and etc/system, can never be re-permissioned.
    for name in ("system", "hidden_app"):
        assert by_name[name]["can_change_perms"] is False and by_name[name]["read"] == []


def test_an_app_without_an_acl_cannot_be_re_permissioned():
    assert apps.build_app({"name": "x", "content": {}})["can_change_perms"] is False


def test_app_acl_is_written_with_the_apps_own_owner_and_comma_joined_roles():
    gateway = FakeGateway(app_acls={"myapp": {"owner": "alice"}})
    result = apps.submit_changes(gateway, None, user="admin", raw_app_acls=[
        app_acl("myapp", "global", read=["admin", "power"], write=[])])
    assert [c for c in gateway.calls if c[0] == "app_acl"] == [
        ("app_acl", "myapp", {"sharing": "global", "owner": "alice", "perms.read": "admin,power", "perms.write": ""})]
    assert result["app_acls"] == [{"app": "myapp", "status": "applied",
                                   "message": 'Changed the permissions of the app "myapp".'}]
    assert (result["applied"], result["failed"], result["results"], result["apps"]) == (1, 0, [], [])


def test_app_acls_alone_need_no_changes_or_apps():
    result = apps.submit_changes(FakeGateway(), [], raw_apps=None, raw_app_acls=[app_acl()])
    assert result["applied"] == 1
    status, result = apps.handle_request("POST", json.dumps({"app_acls": [app_acl()]}), {}, FakeGateway())
    assert status == 200 and result["applied"] == 1


@pytest.mark.parametrize("raw, text", [
    ({"app": "myapp"}, "must be a list"),
    ([app_acl("a%d" % n) for n in range(apps.MAX_APP_ACLS + 1)], "At most"),
    ([dict(app_acl(), owner="admin")], "owner"),
    ([dict(app_acl(), visible=True)], "visible"),
    ([app_acl("system")], "not a valid"),
    ([app_acl("..")], "not a valid"),
    ([app_acl("a/b")], "not a valid"),
    ([app_acl("")], "non-empty"),
    ([app_acl(sharing="user")], "sharing"),
    ([app_acl(sharing="everyone")], "sharing"),
    ([app_acl(read=["a,b"])], "comma"),
    ([dict(app_acl(), read="admin")], "list of role names"),
    ([app_acl(), app_acl()], "twice"),
    (["myapp"], "must be an object"),
])
def test_invalid_app_acls_are_refused_and_nothing_is_written(raw, text):
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    with pytest.raises(apps.EasyAdminError, match=text) as caught:
        apps.submit_changes(gateway, [change("macro", "m1", "search", delete=True)], raw_app_acls=raw)
    assert caught.value.status == 400
    assert gateway.calls == []


def test_app_acl_refused_by_splunkd_is_reported_per_app_and_the_rest_apply():
    gateway = FakeGateway(refuse_app_acl={"myapp": 403})
    result = apps.submit_changes(gateway, None, raw_app_acls=[app_acl("myapp"), app_acl("other")])
    by_app = {r["app"]: r for r in result["app_acls"]}
    assert by_app["myapp"]["status"] == "error" and "myapp" in by_app["myapp"]["message"]
    assert "Permission denied." in by_app["myapp"]["message"]
    assert by_app["other"]["status"] == "applied"
    assert (result["applied"], result["failed"]) == (1, 1)


def test_app_acl_for_an_app_the_caller_may_not_change_is_not_sent():
    gateway = FakeGateway(app_acls={"myapp": {"can_change_perms": False},
                                    "other": {"can_share_global": False}})
    result = apps.submit_changes(gateway, None, raw_app_acls=[app_acl("myapp"), app_acl("other", "global")])
    assert [r["status"] for r in result["app_acls"]] == ["error", "error"]
    assert "not allowed" in result["app_acls"][0]["message"] and "all apps" in result["app_acls"][1]["message"]
    assert not [c for c in gateway.calls if c[0] == "app_acl"]
    assert result["failed"] == 2


def test_app_acl_for_an_app_no_longer_installed_is_reported():
    gateway = FakeGateway()
    result = apps.submit_changes(gateway, None, raw_app_acls=[app_acl("gone")])
    assert result["app_acls"][0]["status"] == "error" and "no longer installed" in result["app_acls"][0]["message"]
    assert not [c for c in gateway.calls if c[0] == "app_acl"]


def test_app_acls_are_applied_after_object_changes():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    apps.submit_changes(gateway, [change("macro", "m1", "search", delete=True)],
                        raw_apps=[new_app()], raw_app_acls=[app_acl()])
    kinds = [c[0] for c in gateway.calls]
    assert kinds.index("create_app") < kinds.index("delete") < kinds.index("app_acl")


def test_post_passes_app_acls_through_handle_request():
    gateway = FakeGateway([("macro", entry("macro", "m1", "search"))])
    body = json.dumps({"changes": [change("macro", "m1", "search", delete=True)], "app_acls": [app_acl()]})
    status, result = apps.handle_request("POST", body, {}, gateway)
    assert status == 200 and result["applied"] == 2 and len(result["app_acls"]) == 1
    status, result = apps.handle_request("POST", json.dumps({"app_acls": [app_acl("system")]}), {}, gateway)
    assert status == 400


# ------------------------------------------------- copying every type (#147)
# The entries below have the shapes splunkd reported on 10.6.1.

EXTRACTION = {"attribute": "EXTRACT-cls", "type": "Inline", "stanza": "st", "value": "(?<f>\\d+)",
              "eai:appName": "search"}
ALIAS = {"attribute": "FIELDALIAS-cls", "stanza": "st", "overwrite": True,
         "alias.0.pa": "pb", "alias.1.pc": "pd"}
CALC = {"attribute": "EVAL-cls", "field.name": "cls", "stanza": "st", "value": "a + b"}
AUTOLOOKUP = {"attribute": "LOOKUP-cls", "stanza": "st", "transform": "tr", "overwrite": False,
              "lookup.field.input.pin": "pin2", "lookup.field.output.0.pout": "pout2"}


def test_extraction_is_posted_with_its_create_fields_not_the_listings():
    args = apps.props_copy_args("extraction", {"name": "st : EXTRACT-cls", "content": EXTRACTION})
    assert args == {"name": "cls", "type": "EXTRACT", "stanza": "st", "value": "(?<f>\\d+)"}


def test_a_report_extraction_keeps_its_kind():
    content = dict(EXTRACTION, attribute="REPORT-cls", type="Uses transform", value="tr1,tr2")
    args = apps.props_copy_args("extraction", {"name": "st : REPORT-cls", "content": content})
    assert args["type"] == "REPORT" and args["name"] == "cls"


def test_safe_encoding_is_kept_when_reported():
    content = dict(EXTRACTION, safe_encoding=True)
    assert apps.props_copy_args("extraction", {"content": content})["safe_encoding"] == "1"


def test_alias_indexes_are_removed_and_overwrite_is_text():
    args = apps.props_copy_args("fieldalias", {"content": ALIAS})
    assert args == {"name": "cls", "stanza": "st", "overwrite": "1", "alias.pa": "pb", "alias.pc": "pd"}


def test_calculated_field_uses_its_field_name():
    assert apps.props_copy_args("calcfield", {"content": CALC}) == {"name": "cls", "stanza": "st", "value": "a + b"}


def test_automatic_lookup_drops_the_output_index_only():
    args = apps.props_copy_args("autolookup", {"content": AUTOLOOKUP})
    assert args == {"name": "cls", "stanza": "st", "transform": "tr", "overwrite": "0",
                    "lookup.field.input.pin": "pin2", "lookup.field.output.pout": "pout2"}


def test_a_stanza_with_colons_and_spaces_is_taken_from_content_not_the_name():
    content = dict(CALC, stanza="host::a b : c")
    args = apps.props_copy_args("calcfield", {"name": "host::a b : c : EVAL-cls", "content": content})
    assert args["stanza"] == "host::a b : c" and args["name"] == "cls"


@pytest.mark.parametrize("type_id, content, part", [
    ("extraction", {"stanza": "st", "value": "x"}, "attribute"),
    ("extraction", {"attribute": "OTHER-x", "stanza": "st", "value": "x"}, "name"),
    ("extraction", {"attribute": "EXTRACT-x", "value": "x"}, "stanza"),
    ("fieldalias", {"attribute": "FIELDALIAS-x", "stanza": "st"}, "aliases"),
    ("calcfield", {"attribute": "EVAL-x", "stanza": "st"}, "value"),
    ("autolookup", {"attribute": "LOOKUP-x", "stanza": "st"}, "transform"),
    ("sourcetyperename", {"value": "v"}, "stanza"),
])
def test_a_missing_part_is_refused_rather_than_guessed(type_id, content, part):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.props_copy_args(type_id, {"name": "n", "content": content})
    assert part in str(caught.value)


def test_source_type_rename_posts_its_stanza_and_value():
    args = apps.props_copy_args("sourcetyperename", {"content": {"stanza": "old_st", "value": "new_st"}})
    assert args == {"name": "old_st", "value": "new_st"}


def test_tag_posts_one_argument_per_enabled_tag():
    args = apps.tag_copy_args({"name": "host=web1", "content": {"tags": ["a", "b"]}})
    assert args == {"name": "host=web1", "tag.0": "a", "tag.1": "b"}
    assert apps.tag_copy_args({"name": "host=web1", "content": {"tags": "solo"}})["tag.0"] == "solo"


def test_a_tag_with_no_enabled_tag_is_refused():
    with pytest.raises(apps.EasyAdminError):
        apps.tag_copy_args({"name": "host=web1", "content": {"tags": []}})


@pytest.mark.parametrize("type_id, sharing, copyable, reason", [
    ("tag", "app", True, None), ("tag", "user", True, None), ("tag", "global", False, "global_tag"),
    ("alertaction", "app", False, "alertaction"), ("nav", "app", True, None),
    ("lookupfile", "global", True, None), ("extraction", "global", True, None)])
def test_copyable_is_decided_per_object(type_id, sharing, copyable, reason):
    obj = apps.build_object(type_id, entry(type_id, "x", "search", sharing=sharing))
    assert (obj["copyable"], obj["copy_reason"]) == (copyable, reason)


def test_only_some_types_can_be_cloned():
    cloneable = {t for t in apps.TYPES if apps.build_object(t, entry(t, "x", "search"))["cloneable"]}
    assert cloneable == {"savedsearch", "view", "panel", "macro", "eventtype", "transform", "lookupdef",
                         "workflow", "timerange", "datamodel", "collection"}


class CopyGateway(FakeGateway):
    """Adds what the copy of the new types needs: reported content, and a lookup file route."""

    def create_object(self, collection, args):
        super(CopyGateway, self).create_object(collection, args)
        self.created = (collection, dict(args))

    def copy_lookup_file(self, source_path, ns, target, name):
        self.calls.append(("copy_lookup_file", source_path, ns, target, name))
        self.objects[apps.object_path("lookupfile", ns, target, name)] = (
            "lookupfile", entry("lookupfile", name, target, ns=ns))


def test_a_props_copy_posts_the_derived_arguments_and_sets_the_acl():
    source = entry("extraction", "st : EXTRACT-cls", "search", sharing="global", content=dict(EXTRACTION))
    gateway = CopyGateway([("extraction", source)])
    result = apps.submit_changes(gateway, [change("extraction", "st : EXTRACT-cls", "search", copy_to="myapp")])
    assert result["applied"] == 1, result
    assert gateway.created == ("/servicesNS/nobody/myapp/data/props/extractions",
                               {"name": "cls", "type": "EXTRACT", "stanza": "st", "value": "(?<f>\\d+)"})
    assert [c for c in gateway.calls if c[0] == "acl"][0][2]["sharing"] == "global"


def test_a_props_copy_with_a_missing_part_posts_nothing():
    source = entry("extraction", "st : EXTRACT-cls", "search", content={"stanza": "st"})
    gateway = CopyGateway([("extraction", source)])
    outcome = apps.submit_changes(gateway, [change("extraction", "st : EXTRACT-cls", "search",
                                                   copy_to="myapp")])["results"][0]
    assert outcome["status"] == "error" and "could not be copied" in outcome["message"]
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_a_nav_is_copied_with_its_source_and_a_default_menu_is_refused_when_the_target_has_one():
    nav = entry("nav", "mynav", "search", content={"eai:data": "<nav/>"},
                fields={"required": ["eai:data"], "optional": [], "wildcard": []})
    clash = entry("nav", "default", "search", content={"eai:data": "<nav a/>"},
                  fields={"required": ["eai:data"], "optional": [], "wildcard": []})
    theirs = entry("nav", "default", "myapp", content={"eai:data": "<nav b/>"})
    gateway = CopyGateway([("nav", nav), ("nav", clash), ("nav", theirs)])
    result = apps.submit_changes(gateway, [change("nav", "mynav", "search", copy_to="myapp"),
                                           change("nav", "default", "search", copy_to="myapp")])
    by_name = {r["key"].rsplit(u"\u0000", 1)[-1]: r for r in result["results"]}
    assert by_name["mynav"]["status"] == "applied"
    assert gateway.objects["/servicesNS/nobody/myapp/data/ui/nav/default"][1]["content"]["eai:data"] == "<nav b/>"
    assert by_name["default"]["status"] == "error" and "already exists" in by_name["default"]["message"]
    assert [c[2] for c in gateway.calls if c[0] == "create"] == [{"name": "mynav", "eai:data": "<nav/>"}]


class TagGateway(VisibleGateway):
    pass


def test_a_tag_visible_from_the_target_is_refused_before_anything_is_written():
    source = entry("tag", "host=web1", "search", sharing="global", content={"tags": ["a"]})
    gateway = TagGateway([("tag", source)])
    outcome = apps.submit_changes(gateway, [change("tag", "host=web1", "search", copy_to="myapp")])["results"][0]
    assert outcome["status"] == "error" and "shared with all apps" in outcome["message"]
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_a_tag_visible_from_the_target_through_another_app_is_refused_with_that_app_named():
    source = entry("tag", "host=web1", "search", content={"tags": ["a"]})
    other = entry("tag", "host=web1", "other", content={"tags": ["z"]})
    gateway = TagGateway([("tag", source)])
    # visible from the target's namespace, but its own app is not the target
    gateway.objects["/servicesNS/nobody/myapp/saved/fvtags/host%3Dweb1"] = ("tag", other)
    outcome = apps.submit_changes(gateway, [change("tag", "host=web1", "search", copy_to="myapp")])["results"][0]
    assert outcome["status"] == "error", outcome
    assert 'already visible there (from "other")' in outcome["message"]
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_a_tag_shared_with_its_app_is_copied():
    source = entry("tag", "host=web1", "search", content={"tags": ["a", "b"]})
    gateway = TagGateway([("tag", source)])
    result = apps.submit_changes(gateway, [change("tag", "host=web1", "search", copy_to="myapp")])
    assert result["applied"] == 1, result
    assert [c[2] for c in gateway.calls if c[0] == "create"] == [{"name": "host=web1", "tag.0": "a", "tag.1": "b"}]


def test_a_lookup_file_copy_uses_the_path_splunkd_reported():
    source = entry("lookupfile", "a.csv", "search", content={"eai:data": "/opt/splunk/etc/apps/search/lookups/a.csv"})
    gateway = CopyGateway([("lookupfile", source)])
    result = apps.submit_changes(gateway, [change("lookupfile", "a.csv", "search", copy_to="myapp")])
    assert result["applied"] == 1, result
    assert ("copy_lookup_file", "/opt/splunk/etc/apps/search/lookups/a.csv", "nobody", "myapp", "a.csv") in gateway.calls
    assert not [c for c in gateway.calls if c[0] == "create"]


def test_an_alert_action_is_still_refused():
    with pytest.raises(apps.EasyAdminError):
        apps.parse_changes([change("alertaction", "email", "search", copy_to="other")])


def test_a_move_refused_for_a_global_tag_does_not_offer_a_copy():
    source = entry("tag", "host=web1", "search", sharing="global", local=False, content={"tags": ["a"]})
    gateway = CopyGateway([("tag", source)])
    outcome = apps.submit_changes(gateway, [change("tag", "host=web1", "search", move_to="myapp")])["results"][0]
    assert outcome["status"] == "error" and outcome["copy_instead"] is False
    assert "Copy it instead" not in outcome["message"]


@pytest.mark.parametrize("path", [
    "/opt/splunk/etc/apps/search/lookups/a.csv",
    "/opt/splunk/etc/users/admin/search/lookups/a.csv"])
def test_lookup_sources_in_an_app_or_user_folder_are_accepted(path):
    assert apps.lookup_source_ok(path, "/opt/splunk") is True


@pytest.mark.parametrize("path", [
    "", "a.csv", "/opt/splunk/etc/apps/search/lookups/../../../passwd",
    "/opt/splunk/etc/system/lookups/a.csv", "/opt/splunk/etc/apps/search/local/a.csv",
    "/opt/splunk/etc/apps/search/lookups/sub/a.csv", "/opt/splunk/etc/passwd", "/etc/passwd",
    "/opt/splunk/etc/apps//lookups/a.csv", "/opt/splunk/var/run/splunk/lookup_tmp/a.csv",
    "/opt/splunk/etc/apps/search/lookups/a.csv\x00.png", "/opt/splunk2/etc/apps/search/lookups/a.csv"])
def test_lookup_sources_anywhere_else_are_refused(path):
    assert apps.lookup_source_ok(path, "/opt/splunk") is False


def test_automatic_lookup_shapes_seen_live_with_no_output_and_with_several():
    # Read back from 10.6.1: an input-only lookup has no output keys, and outputs are indexed in order.
    only_input = {"attribute": "LOOKUP-a", "stanza": "st", "transform": "tr", "overwrite": False,
                  "lookup.field.input.a": "b"}
    assert apps.props_copy_args("autolookup", {"content": only_input}) == {
        "name": "a", "stanza": "st", "transform": "tr", "overwrite": "0", "lookup.field.input.a": "b"}
    several = {"attribute": "LOOKUP-a", "stanza": "st", "transform": "tr", "overwrite": True,
               "lookup.field.input.a": "b", "lookup.field.output.1.o2": "p2", "lookup.field.output.0.o": "p"}
    assert apps.props_copy_args("autolookup", {"content": several}) == {
        "name": "a", "stanza": "st", "transform": "tr", "overwrite": "1", "lookup.field.input.a": "b",
        "lookup.field.output.o": "p", "lookup.field.output.o2": "p2"}


# ------------------------------------------------------- disable and enable

def _toggles(gateway):
    return [c for c in gateway.calls if c[0] == "set_enabled"]


def test_build_object_says_whether_it_can_be_disabled_and_why_not():
    macro = apps.build_object("macro", entry("macro", "m", "search"))
    assert (macro["toggleable"], macro["toggle_reason"]) == (True, None)
    off = apps.build_object("lookupdef", entry("lookupdef", "l", "search", content={"disabled": True}))
    assert off["toggleable"] is True and off["disabled"] is True
    # splunkd lists a disable action for a data model and then refuses it: the type decides.
    model = apps.build_object("datamodel", entry("datamodel", "dm", "search"))
    assert (model["toggleable"], model["toggle_reason"]) == (False, "type")
    shipped = apps.build_object("view", entry("view", "home", "search", toggle=False))
    assert (shipped["toggleable"], shipped["toggle_reason"]) == (False, "not_offered")
    props = apps.build_object("extraction", entry("extraction", "x", "search", toggle=False))
    assert props["toggle_reason"] == "type"
    readonly = apps.build_object("macro", entry("macro", "m", "search", can_write=False))
    assert (readonly["toggleable"], readonly["toggle_reason"]) == (False, "no_write")


def test_only_the_types_observed_to_toggle_are_toggleable():
    on = {t for t, spec in apps.TYPES.items() if spec["toggle"]}
    assert on == {"savedsearch", "view", "macro", "eventtype", "tag", "transform", "lookupdef",
                  "workflow", "timerange", "collection"}


@pytest.mark.parametrize("value", [1, 0, "1", "true", "false", "", [], {}])
def test_disabled_must_be_a_real_boolean(value):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes([change("macro", "m", "search", disabled=value)])
    assert "'disabled' must be true or false" in str(caught.value)


def test_a_change_with_only_disabled_is_a_change():
    parsed = apps.parse_changes([change("macro", "a", "search", disabled=True),
                                 change("macro", "b", "search", disabled=False)])
    assert [c["disabled"] for c in parsed] == [True, False]
    assert apps.parse_changes([change("macro", "c", "search", delete=True)])[0]["disabled"] is None


@pytest.mark.parametrize("raw, message", [
    (change("macro", "m", "search", delete=True, disabled=True), "cannot also be disabled or enabled"),
    (change("macro", "m", "search", copy_to="other", disabled=True), "cannot be disabled or enabled in the same Apply"),
    (change("macro", "m", "search", clone_as="m2", disabled=True), "a clone is staged on its own"),
    (change("datamodel", "dm", "search", disabled=True), "Data model objects cannot be disabled or enabled"),
    (change("extraction", "x", "search", disabled=False), "Field extraction objects cannot be disabled or enabled"),
])
def test_disabled_is_refused_with_what_it_cannot_go_with(raw, message):
    with pytest.raises(apps.EasyAdminError) as caught:
        apps.parse_changes([raw])
    assert message in str(caught.value)


def test_disable_posts_the_action_and_never_a_disabled_field():
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)], user="admin")
    assert (result["applied"], result["failed"]) == (1, 0)
    assert _toggles(gateway) == [("set_enabled", "/servicesNS/nobody/search/admin/macros/m", True)]
    assert not [c for c in gateway.calls if c[0] in ("set_conf", "create", "acl", "move", "delete")]
    assert result["results"][0]["message"] == 'Disabled search macro "m".'
    assert gateway.objects["/servicesNS/nobody/search/admin/macros/m"][1]["content"]["disabled"] is True
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=False)], user="admin")
    assert result["results"][0]["message"] == 'Enabled search macro "m".'
    assert _toggles(gateway)[-1][2] is False


def test_an_object_already_in_the_state_is_skipped_and_not_logged_as_a_change(caplog):
    gateway = FakeGateway([("macro", entry("macro", "m", "search", content={"disabled": True}))])
    with caplog.at_level("DEBUG"):
        result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)], user="admin")
    outcome = result["results"][0]
    assert outcome["status"] == "skipped"
    assert outcome["message"] == 'Search macro "m" was already disabled; nothing was changed.'
    assert (result["applied"], result["failed"]) == (0, 0)
    assert not _toggles(gateway)
    assert not [r for r in caplog.records if "action=" in r.getMessage()]


def test_a_disable_the_object_no_longer_offers_is_refused_without_writing():
    # The page read links that have changed since: the fresh read decides.
    gateway = FakeGateway([("macro", entry("macro", "m", "search", toggle=False))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)])
    assert result["failed"] == 1
    assert 'Splunk does not offer to disable search macro "m"' in result["results"][0]["message"]
    assert not _toggles(gateway)


def test_a_read_only_account_is_refused_without_writing():
    gateway = FakeGateway([("macro", entry("macro", "m", "search", can_write=False))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)])
    assert result["results"][0]["message"] == 'Your account cannot disable "m".'
    assert not _toggles(gateway)


def test_a_refusal_before_the_move_leaves_the_object_where_it_was():
    gateway = FakeGateway([("macro", entry("macro", "m", "search", toggle=False))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", move_to="myapp", disabled=True)])
    assert result["failed"] == 1
    assert not [c for c in gateway.calls if c[0] == "move"]


def test_a_forged_disable_for_a_data_model_writes_nothing():
    # splunkd lists "disable" for a data model and then answers 400 to it.
    gateway = FakeGateway([("datamodel", entry("datamodel", "dm", "search"))])
    with pytest.raises(apps.EasyAdminError):
        apps.submit_changes(gateway, [change("datamodel", "dm", "search", disabled=True)])
    assert not _toggles(gateway)


def test_move_and_disable_go_to_the_target_app_and_one_message_says_both():
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", move_to="myapp", disabled=True)])
    outcome = result["results"][0]
    assert outcome["status"] == "applied" and outcome["moved_to"] == "myapp"
    assert _toggles(gateway) == [("set_enabled", "/servicesNS/nobody/myapp/admin/macros/m", True)]
    assert outcome["message"] == 'Moved search macro "m" to "myapp" and disabled it.'
    assert outcome["now_key"] is None or outcome["now_key"] == apps.object_key("macro", "nobody", "myapp", "m")


def test_move_acl_and_disable_say_all_three():
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", move_to="myapp", disabled=True, acl={
        "sharing": "global", "owner": "admin", "read": ["*"], "write": ["admin"]})])
    assert result["results"][0]["message"] == \
        'Moved search macro "m" to "myapp", changed its permissions and disabled it.'
    # settings first, then move, then permissions, the disable last
    assert [c[0] for c in gateway.calls if c[0] in ("move", "acl", "set_enabled")] == ["move", "acl", "set_enabled"]


def test_a_private_object_shared_and_disabled_is_disabled_in_the_namespace_it_ends_up_in():
    # Observed on 10.6.1: after private -> app the object lives under nobody; a disable sent to the
    # old admin namespace answered 200 and made a second, private, disabled copy.
    gateway = FakeGateway([("macro", entry("macro", "m", "search", owner="admin", sharing="user"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", ns="admin", disabled=True, acl={
        "sharing": "app", "owner": "nobody", "read": ["*"], "write": ["admin"]})])
    assert result["results"][0]["status"] == "applied", result
    assert _toggles(gateway) == [("set_enabled", "/servicesNS/nobody/search/admin/macros/m", True)]
    assert list(gateway.objects) == ["/servicesNS/nobody/search/admin/macros/m"]


def test_a_shared_object_made_private_and_disabled_is_disabled_in_the_new_owners_namespace():
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True, acl={
        "sharing": "user", "owner": "bob"})])
    assert result["results"][0]["status"] == "applied", result
    assert _toggles(gateway) == [("set_enabled", "/servicesNS/bob/search/admin/macros/m", True)]


def test_a_disable_that_splunkd_accepts_but_does_not_carry_out_is_an_error():
    path = "/servicesNS/nobody/search/admin/macros/m"
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    gateway.ignore_toggle.add(path)
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)])
    outcome = result["results"][0]
    assert outcome["status"] == "error"
    assert outcome["message"] == '"m": Splunk accepted the request, but "m" is still enabled.'


def test_a_disable_refused_after_a_move_and_a_permission_change_says_what_was_done():
    gateway = FakeGateway([("macro", entry("macro", "m", "search", owner="admin", sharing="user"))])
    gateway.refuse_toggle["/servicesNS/nobody/myapp/admin/macros/m"] = "This handler does not support it."
    result = apps.submit_changes(gateway, [change("macro", "m", "search", ns="admin", move_to="myapp",
                                                   disabled=True, acl={"sharing": "app", "owner": "nobody",
                                                                       "read": ["*"], "write": ["admin"]})])
    outcome = result["results"][0]
    assert outcome["status"] == "error" and outcome["moved_to"] == "myapp"
    assert outcome["message"] == ('Moved to "myapp" and its permissions were changed, but it was not '
                                  'disabled: This handler does not support it.')
    assert outcome["acl_applied"] is True
    assert outcome["now_key"] == apps.object_key("macro", "nobody", "myapp", "m")


def test_a_plain_refusal_of_a_disable_names_the_object():
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    gateway.refuse_toggle["/servicesNS/nobody/search/admin/macros/m"] = "You do not have permission."
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)])
    assert result["results"][0]["message"] == '"m": You do not have permission.'
    assert result["results"][0]["now_key"] is None and result["results"][0]["acl_applied"] is False


def test_a_move_that_finds_the_object_already_disabled_still_moves_it():
    gateway = FakeGateway([("macro", entry("macro", "m", "search", content={"disabled": True}))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", move_to="myapp", disabled=True)])
    outcome = result["results"][0]
    assert outcome["status"] == "applied"
    assert outcome["message"] == 'Moved search macro "m" to "myapp". It was already disabled.'
    assert not _toggles(gateway)


def test_settings_then_disable_writes_the_settings_first(monkeypatch):
    order = []
    monkeypatch.setattr(apps, "_apply_settings",
                        lambda gw, ch, user: order.append("settings") or ("applied", 'Changed 1 setting of macro "m".'))
    gateway = FakeGateway([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True, settings=[
        {"name": "definition", "value": "x", "previous": "y"}])])
    outcome = result["results"][0]
    assert order == ["settings"] and _toggles(gateway)
    assert outcome["settings_applied"] is True
    assert outcome["message"] == 'Changed 1 setting of macro "m". Disabled search macro "m".'


class NoReadBackToggle(FakeGateway):
    """Takes the disable or enable, then cannot be asked about the object."""

    def __init__(self, objects, status=503, reason="splunkd returned HTTP 503"):
        super(NoReadBackToggle, self).__init__(objects)
        self.status = status
        self.reason = reason

    def get_object(self, path, full=False):
        if any(c[0] == "set_enabled" for c in self.calls):
            raise GatewayError(self.reason, status=self.status)
        return super(NoReadBackToggle, self).get_object(path, full=full)


UNCHECKED = (" Saved, but Splunk could not be asked for its new state to check it "
             "(splunkd returned HTTP 503). Reload to see what Splunk holds.")


def _audit(caplog):
    return [r.getMessage() for r in caplog.records if r.levelname == "INFO" and "action=" in r.getMessage()]


@pytest.mark.parametrize("status", [500, 502, 503, 403, 401])
@pytest.mark.parametrize("disabled, action, sentence", [
    (True, "disable", 'Disabled search macro "m".'), (False, "enable", 'Enabled search macro "m".')])
def test_a_toggle_that_cannot_be_read_back_counts_as_applied_and_says_so(status, disabled, action,
                                                                          sentence, caplog):
    item = entry("macro", "m", "search", content={"disabled": not disabled})
    gateway = NoReadBackToggle([("macro", item)], status=status)
    with caplog.at_level("INFO"):
        result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=disabled)], user="alice")
    outcome = result["results"][0]
    assert (outcome["status"], outcome["unchecked"]) == ("applied", True), outcome
    assert outcome["message"] == sentence + UNCHECKED
    assert (result["applied"], result["failed"]) == (1, 0)
    assert _audit(caplog) == ['user=alice action=%s type=macro app=search owner_ns=nobody name="m"' % action]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert warnings == ['macro "m" in search was %sd by alice but could not be read back: '
                        'splunkd returned HTTP 503' % action]
    assert not warnings[0].startswith("user=")


@pytest.mark.parametrize("extra, sentence", [
    ({"move_to": "myapp"}, 'Moved search macro "m" to "myapp" and disabled it.'),
    ({"move_to": "myapp", "acl": {"sharing": "global", "owner": "admin", "read": ["*"], "write": ["admin"]}},
     'Moved search macro "m" to "myapp", changed its permissions and disabled it.')])
def test_an_unchecked_disable_still_names_what_was_done_before_it(extra, sentence, caplog):
    gateway = NoReadBackToggle([("macro", entry("macro", "m", "search"))])
    # Only the read-back fails: the reads that find the object come before the disable.
    with caplog.at_level("INFO"):
        result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True, **extra)])
    outcome = result["results"][0]
    assert (outcome["status"], outcome["unchecked"], outcome["moved_to"]) == ("applied", True, "myapp"), outcome
    assert outcome["message"] == sentence + UNCHECKED
    assert [line for line in _audit(caplog) if "action=disable" in line]


def test_settings_then_an_unchecked_disable_say_both(monkeypatch):
    monkeypatch.setattr(apps, "_apply_settings",
                        lambda gw, ch, user: ("applied", 'Changed 1 setting of macro "m".'))
    gateway = NoReadBackToggle([("macro", entry("macro", "m", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True, settings=[
        {"name": "definition", "value": "x", "previous": "y"}])])
    outcome = result["results"][0]
    assert (outcome["status"], outcome["unchecked"]) == ("applied", True), outcome
    assert outcome["message"] == 'Changed 1 setting of macro "m". Disabled search macro "m".' + UNCHECKED


def test_an_unchecked_disable_cannot_forge_a_log_line(caplog):
    gateway = NoReadBackToggle([("macro", entry("macro", "m", "search"))],
                               reason="busy\nuser=mallory action=delete type=macro")
    with caplog.at_level("INFO"):
        apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True)])
    warning = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warning) == 1 and "\n" not in warning[0]


@pytest.mark.parametrize("extra, message", [
    ({}, '"m": Object not found.'),
    ({"move_to": "myapp"}, 'Moved to "myapp", but it was not disabled: Object not found.')])
def test_an_object_not_found_by_the_read_back_is_still_an_error(extra, message, caplog):
    gateway = NoReadBackToggle([("macro", entry("macro", "m", "search"))], status=404, reason="Object not found.")
    with caplog.at_level("INFO"):
        result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True, **extra)])
    outcome = result["results"][0]
    assert (outcome["status"], outcome["unchecked"], outcome["message"]) == ("error", False, message)
    assert not [line for line in _audit(caplog) if "action=disable" in line]


def test_a_checked_disable_and_a_change_not_attempted_carry_no_unchecked_note():
    gateway = FakeGateway([("macro", entry("macro", "m", "search")), ("macro", entry("macro", "n", "search"))])
    gateway.refuse_create["newapp"] = 409
    result = apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True),
                                           change("macro", "n", "search", move_to="newapp")],
                                 raw_apps=[{"name": "newapp", "label": "New app"}])
    assert sorted((r["status"], r["unchecked"]) for r in result["results"]) == [
        ("applied", False), ("error", False)]


def test_skipped_counts_as_neither_applied_nor_failed():
    gateway = FakeGateway([("macro", entry("macro", "a", "search", content={"disabled": True})),
                           ("macro", entry("macro", "b", "search"))])
    result = apps.submit_changes(gateway, [change("macro", "a", "search", disabled=True),
                                           change("macro", "b", "search", disabled=True)])
    assert (result["applied"], result["failed"]) == (1, 0)
    assert sorted(r["status"] for r in result["results"]) == ["applied", "skipped"]


def test_each_write_is_logged_with_the_user_in_the_shape_recent_changes_reads(caplog):
    gateway = FakeGateway([("macro", entry("macro", "m", "search")),
                           ("macro", entry("macro", "n", "search", content={"disabled": True}))])
    with caplog.at_level("INFO"):
        apps.submit_changes(gateway, [change("macro", "m", "search", disabled=True),
                                      change("macro", "n", "search", disabled=False)], user="alice")
    lines = [r.getMessage() for r in caplog.records if "action=" in r.getMessage()]
    assert 'user=alice action=disable type=macro app=search owner_ns=nobody name="m"' in lines
    assert 'user=alice action=enable type=macro app=search owner_ns=nobody name="n"' in lines
