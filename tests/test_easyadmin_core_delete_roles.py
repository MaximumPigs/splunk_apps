"""Unit tests for deleting roles (item 189): easyadmin_core's delete_roles handling.

The fake gateway behaves like the splunkd observed on 10.6.1: a DELETE removes the role and drops
it from the roles of the users who held it; a user whose only role goes is deleted too.
"""

import json
import logging
from urllib.parse import urlencode

import pytest

import easyadmin_core as core
from test_easyadmin_core import FakeGateway, grant, setting
from test_easyadmin_core_new_roles import new

DEFAULT_ROLES = ("admin", "power", "user", "can_delete")


def user(name, *roles):
    return {"name": name, "content": {"roles": list(roles)}}


class DeletingGateway(FakeGateway):
    """Records every call, lists users, and deletes roles."""

    def __init__(self, roles=None, users=None, delete_error=None, still_there=False,
                 defaults_error=None, **kwargs):
        kwargs.setdefault("user_capabilities", ("edit_roles", "edit_user"))
        kwargs.setdefault("user_roles", ("me",))
        kwargs.setdefault("default_roles", DEFAULT_ROLES)
        roles = dict(roles or {})
        for name in ("me",) + DEFAULT_ROLES:
            roles.setdefault(name, {})
        super(DeletingGateway, self).__init__(roles=roles, **kwargs)
        self.users = list(users or [])
        self.delete_error = delete_error
        self.still_there = still_there
        self.defaults_error = defaults_error
        self.calls = []

    def list_roles(self):
        self.calls.append(("list_roles",))
        return super(DeletingGateway, self).list_roles()

    def list_users(self):
        self.calls.append(("list_users",))
        return self.users

    def default_role_names(self):
        self.calls.append(("defaults",))
        if self.defaults_error:
            raise self.defaults_error
        return super(DeletingGateway, self).default_role_names()

    def get_role(self, name):
        self.calls.append(("get", name))
        return super(DeletingGateway, self).get_role(name)

    def create_role(self, name, fields):
        self.calls.append(("create", name))
        self.roles[name] = dict(fields)

    def update_role(self, name, fields):
        self.calls.append(("update", name))
        super(DeletingGateway, self).update_role(name, fields)

    def delete_role(self, name):
        self.calls.append(("delete", name))
        if self.delete_error:
            if not self.still_there:
                self.roles.pop(name, None)
            raise self.delete_error
        del self.roles[name]
        # What splunkd does: the users lose the role, and a user left with none is deleted.
        kept = []
        for entry in self.users:
            roles = [r for r in entry["content"]["roles"] if r != name]
            if roles:
                entry["content"]["roles"] = roles
                kept.append(entry)
        self.users = kept

    def role_prefs(self, role):
        self.calls.append(("get_prefs", role))
        return super(DeletingGateway, self).role_prefs(role)

    def delete_role_prefs(self, role):
        self.calls.append(("delete_prefs", role))
        super(DeletingGateway, self).delete_role_prefs(role)

    @property
    def deleted(self):
        return [call[1] for call in self.calls if call[0] == "delete"]

    @property
    def writes_made(self):
        return [call for call in self.calls if call[0] in ("create", "update", "delete")]


def delete(gateway, names, **kwargs):
    return core.submit_changes(gateway, [], raw_delete_roles=names, **kwargs)


def result_for(summary, role):
    return next(r for r in summary["results"] if r["role"] == role)


def roles_of(model):
    return dict((role["name"], role) for role in model["roles"])


# ------------------------------------------------------------ validation

@pytest.mark.parametrize("raw, fragment", [
    ("a", "must be a list"),
    ({"a": 1}, "must be a list"),
    ([5], "non-empty string"),
    ([""], "non-empty string"),
    ([" a"], "non-empty string"),
    ([None], "non-empty string"),
    ([".", ], "not a role name"),
    (["..", ], "not a role name"),
    (["a\nb"], "not a role name"),
    (["a\x00"], "not a role name"),
    (["a\ud800"], "not a role name"),
    (["a", "a"], "named twice"),
    (["r%d" % i for i in range(core.MAX_DELETE_ROLES + 1)], "at most 100"),
    (["x" * (core.MAX_VALUE_LENGTH + 1)], "longer than"),
    (["fresh"], "also a new role"),
    (["changed"], "also changed"),
    (["imported"], "makes a role import"),
])
def test_parse_delete_roles_refuses_and_nothing_is_written(raw, fragment):
    gateway = DeletingGateway({"changed": {}, "imported": {}, "other": {}})
    changes = [grant("changed", "main"), grant("other", "imported", field="imported_roles")]
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, changes, raw_new_roles=[new("fresh")], raw_delete_roles=raw)
    assert fragment in str(caught.value)
    assert caught.value.status == 400
    # No create, update or delete, though the creates and edits in the body were valid.
    assert gateway.writes_made == []
    assert gateway.writes == []


def test_parse_delete_roles_accepts_plain_names_and_none():
    assert core.parse_delete_roles(None) == []
    assert core.parse_delete_roles([]) == []
    assert core.parse_delete_roles(["a.b-c_1", "Has Space"]) == ["a.b-c_1", "Has Space"]


def test_a_clone_of_a_role_deleted_in_the_same_save_is_allowed():
    assert core.parse_delete_roles(["old"], {"copy"}, {}) == ["old"]


def test_a_save_of_deletions_alone_is_valid_and_an_empty_one_is_not():
    gateway = DeletingGateway({"gone": {}})
    summary = delete(gateway, ["gone"])
    assert summary["deleted"] == 1 and "gone" not in gateway.roles
    with pytest.raises(core.EasyAdminError) as caught:
        delete(gateway, [])
    assert "No changes were submitted." in str(caught.value)


# --------------------------------------------------------------- routing

def test_extract_request_reads_delete_roles_from_json_and_form_bodies():
    assert core.extract_request(json.dumps({"delete_roles": ["a"]})) == (None, [], ["a"])
    form = urlencode({"delete_roles": json.dumps(["a"])})
    assert core.extract_request(form) == (None, [], ["a"])
    both = core.extract_request(json.dumps({"changes": [grant("a", "main")], "delete_roles": ["b"]}))
    assert both == (None, [grant("a", "main")], ["b"])
    assert core.extract_request(json.dumps({"delete_roles": []})) == (None, None, [])
    with pytest.raises(core.EasyAdminError):
        core.extract_request(urlencode({"delete_roles": "not json"}))


def test_handle_request_post_deletes_a_role():
    gateway = DeletingGateway({"gone": {}})
    status, payload = core.handle_request(
        "POST", json.dumps({"delete_roles": ["gone"]}), gateway, user="alice")
    assert status == 200 and payload["deleted"] == 1
    assert payload["results"] == [{"role": "gone", "status": "deleted", "message": ""}]
    status, payload = core.handle_request(
        "POST", json.dumps({"delete_roles": "gone"}), gateway, user="alice")
    assert status == 400 and "must be a list" in payload["messages"][0]["text"]


# ---------------------------------------------------------- role_holders

def test_role_holders_counts_users_whose_only_role_it_is():
    users = [user("a", "x"), user("b", "x", "y"), user("c", "x", "x"), user("D", "y")]
    holders = core.role_holders(users, ["x", "y", "z"])
    assert holders["x"] == {"count": 3, "names": ["a", "b", "c"], "sole": 2,
                            "sole_names": ["a", "c"]}
    assert holders["y"]["sole"] == 1 and holders["y"]["sole_names"] == ["D"]
    assert holders["z"] == {"count": 0, "names": [], "sole": 0, "sole_names": []}


def test_sole_names_are_cut_like_the_holder_names():
    users = [user("u%03d" % i, "x") for i in range(core.MAX_HOLDER_NAMES + 5)]
    holders = core.role_holders(users, ["x"])["x"]
    assert holders["sole"] == core.MAX_HOLDER_NAMES + 5
    assert len(holders["sole_names"]) == core.MAX_HOLDER_NAMES


# ---------------------------------------------------- default_role_names

def test_default_role_names_reads_role_stanzas_only():
    text = u"﻿[default]\nx = 1\n\n[role_power]\nimportRoles = user\n\n[capability::edit_x]\n" \
           u"a = b\n[tokens_auth]\ny = 1\n[role_user]\nsrchIndexesAllowed = a;\\\nb\n[role_]\nz = 1\n"
    assert core.default_role_names([text]) == {"power", "user"}
    assert core.default_role_names({("system", "default"): text,
                                    ("app", "default"): "[role_other]\n"}) == {"power", "user", "other"}
    assert core.default_role_names([]) == set()


# ------------------------------------------------------- the page's model

def model(gateway):
    return core.read_model(gateway)


def test_a_built_in_role_has_no_delete_and_a_local_one_may_be_deleted():
    gateway = DeletingGateway({"local": {}})
    roles = roles_of(model(gateway))
    for name in DEFAULT_ROLES:
        assert roles[name]["delete"] is None
    assert roles["local"]["delete"] == {"allowed": True, "reason": None}


def test_a_page_that_cannot_edit_roles_shows_no_delete():
    gateway = DeletingGateway({"local": {}}, user_capabilities=("edit_user",))
    assert all(role["delete"] is None for role in model(gateway)["roles"])


def test_the_model_carries_the_sole_holder_counts():
    gateway = DeletingGateway({"local": {}}, users=[user("a", "local"), user("b", "local", "user")])
    assert roles_of(model(gateway))["local"]["users"]["sole"] == 1


def test_a_role_the_caller_holds_is_refused_with_the_lock_out_reason():
    gateway = DeletingGateway({"mine": {}}, user_roles=("mine",))
    delete_state = roles_of(model(gateway))["mine"]["delete"]
    assert delete_state == {"allowed": False,
                            "reason": "You hold mine yourself. Deleting it could lock you out."}


def test_a_role_the_caller_holds_through_a_chain_of_imports_is_refused_naming_the_held_role():
    roles = {"top": {"imported_roles": ["mid"]}, "mid": {"imported_roles": ["base"]}, "base": {}}
    gateway = DeletingGateway(roles, user_roles=("top",))
    state = roles_of(model(gateway))
    assert state["base"]["delete"]["reason"] == \
        "You hold base through top. Deleting it could lock you out."
    assert state["mid"]["delete"]["reason"] == \
        "You hold mid through top. Deleting it could lock you out."


def test_a_role_that_is_the_only_role_of_a_user_is_refused_naming_them():
    users = [user("zed", "solo"), user("amy", "solo"), user("ok", "solo", "user")]
    state = roles_of(model(DeletingGateway({"solo": {}}, users=users)))["solo"]["delete"]
    assert state["allowed"] is False
    assert state["reason"].startswith("2 users hold only solo (amy, zed).")
    assert "does not bring them back" in state["reason"]
    assert "User management" in state["reason"]
    one = roles_of(model(DeletingGateway({"solo": {}}, users=[user("amy", "solo")])))["solo"]["delete"]
    assert one["reason"].startswith("1 user holds only solo (amy).")


def test_a_long_list_of_sole_holders_is_cut_in_the_reason():
    users = [user("u%02d" % i, "solo") for i in range(12)]
    reason = roles_of(model(DeletingGateway({"solo": {}}, users=users)))["solo"]["delete"]["reason"]
    assert reason.startswith("12 users hold only solo (u00, u01, u02, u03, u04, and 7 more).")


def test_without_edit_user_every_local_role_is_refused_with_the_capability_reason():
    gateway = DeletingGateway({"local": {}}, user_capabilities=("edit_roles",))
    state = roles_of(model(gateway))
    assert state["local"]["delete"] == {"allowed": False, "reason":
                                        "Deleting a role needs the edit_user capability, so the page "
                                        "can check that no user is left without a role."}
    assert state["power"]["delete"] is None


def test_a_refused_user_list_refuses_the_same_way_and_the_page_still_loads():
    class Refusing(DeletingGateway):
        def list_users(self):
            raise core.GatewayError("not allowed", status=403)

    result = model(Refusing({"local": {}}))
    assert "edit_user capability" in roles_of(result)["local"]["delete"]["reason"]
    assert result["users_shown"] is False


def test_a_limited_admin_may_delete_only_the_roles_it_may_grant():
    roles = {"limited": {"grantable_roles": ["g"], "imported_roles": ["via"]},
             "via": {"grantable_roles": ["h"]}, "g": {}, "h": {}, "o": {}}
    gateway = DeletingGateway(roles, user_capabilities=("edit_roles_grantable", "edit_user"),
                              user_roles=("limited",))
    state = roles_of(model(gateway))
    assert state["g"]["delete"] == {"allowed": True, "reason": None}
    assert state["h"]["delete"] == {"allowed": True, "reason": None}   # granted by an imported role
    assert state["o"]["delete"] == {"allowed": False, "reason": "o is not one of the roles you may grant."}


def test_an_admin_with_edit_roles_is_not_limited_by_grantable_roles():
    roles = {"limited": {"grantable_roles": ["g"]}, "g": {}, "o": {}}
    gateway = DeletingGateway(roles, user_roles=("limited",))
    assert roles_of(model(gateway))["o"]["delete"]["allowed"] is True


def test_an_unreadable_default_file_fails_closed_and_the_model_still_loads(caplog):
    gateway = DeletingGateway({"local": {}}, defaults_error=OSError("denied"))
    with caplog.at_level(logging.WARNING, logger="easyadmin"):
        result = model(gateway)
    reasons = set(role["delete"]["reason"] for role in result["roles"])
    assert reasons == {"Easy Admin could not read Splunk's default authorize.conf, so it cannot "
                       "tell built-in roles from your own."}
    assert all(role["delete"]["allowed"] is False for role in result["roles"])
    assert "denied" in caplog.text


# ----------------------------------------------- the save and its re-check

def test_the_order_is_creates_then_edits_then_deletes_and_a_clone_reads_its_source_first():
    gateway = DeletingGateway({"old": {"srchIndexesAllowed": ["main"]}, "edit": {}})
    summary = core.submit_changes(
        gateway, [grant("edit", "main")], raw_new_roles=[new("copy", clone_of="old")],
        raw_delete_roles=["old"])
    kinds = [call[0] for call in gateway.calls if call[0] in ("create", "update", "delete")]
    assert kinds == ["create", "update", "delete"]
    names = [call for call in gateway.calls if call[0] in ("get", "create", "delete")]
    assert names.index(("get", "old")) < names.index(("create", "copy")) < names.index(("delete", "old"))
    assert summary["created"] == 1 and summary["updated"] == 1 and summary["deleted"] == 1
    assert summary["failed"] == 0
    assert "old" not in gateway.roles and "copy" in gateway.roles


def test_a_delete_leaves_the_other_users_roles_alone():
    gateway = DeletingGateway({"a": {}}, users=[user("u", "a", "user"), user("v", "user")])
    summary = delete(gateway, ["a"])
    assert summary["deleted"] == 1 and summary["failed"] == 0
    assert gateway.users[0]["content"]["roles"] == ["user"] and len(gateway.users) == 2


@pytest.mark.parametrize("name, fragment, setup", [
    ("power", "built-in role", {}),
    ("mine", "You hold mine yourself", {"roles": {"mine": {}}, "user_roles": ("mine",)}),
    ("solo", "1 user holds only solo (amy)", {"roles": {"solo": {}}, "users": [user("amy", "solo")]}),
    ("local", "edit_user capability", {"roles": {"local": {}}, "user_capabilities": ("edit_roles",)}),
    ("local", "needs the edit_roles or edit_roles_grantable capability",
     {"roles": {"local": {}}, "user_capabilities": ("edit_user",)}),
    ("outside", "not one of the roles you may grant",
     {"roles": {"outside": {}}, "user_capabilities": ("edit_roles_grantable", "edit_user")}),
])
def test_the_server_checks_every_refusal_again_and_never_asks_splunkd(name, fragment, setup, caplog):
    gateway = DeletingGateway(**setup)
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, [name], user="alice")
    result = result_for(summary, name)
    assert result["status"] == "error"
    assert result["message"].startswith("Not deleted: ") and fragment in result["message"]
    assert gateway.deleted == []
    assert name in gateway.roles
    assert summary["failed"] == 1 and summary["deleted"] == 0
    assert "role=%s delete refused" % name in caplog.text
    assert "amy" not in caplog.text            # no user name in the log


def test_a_hand_made_delete_of_a_built_in_role_never_reaches_splunkd():
    gateway = DeletingGateway()
    summary = delete(gateway, list(DEFAULT_ROLES))
    assert summary["failed"] == len(DEFAULT_ROLES) and gateway.deleted == []


def test_with_an_unreadable_default_file_nothing_is_deleted():
    gateway = DeletingGateway({"local": {}}, defaults_error=OSError("denied"))
    summary = delete(gateway, ["local"])
    assert "default authorize.conf" in result_for(summary, "local")["message"]
    assert gateway.deleted == []


def test_two_roles_that_leave_a_user_with_none_stop_at_the_second():
    gateway = DeletingGateway({"a": {}, "b": {}}, users=[user("u", "a", "b")])
    summary = delete(gateway, ["a", "b"])
    assert result_for(summary, "a")["status"] == "deleted"
    assert result_for(summary, "b")["status"] == "error"
    assert "1 user holds only b (u)" in result_for(summary, "b")["message"]
    assert "b" in gateway.roles and len(gateway.users) == 1


def test_a_role_deleted_elsewhere_since_the_page_loaded_is_reported():
    gateway = DeletingGateway()
    summary = delete(gateway, ["ghost"])
    assert result_for(summary, "ghost") == {
        "role": "ghost", "status": "error",
        "message": "Not deleted: Splunk has no role named ghost; it may have been deleted elsewhere."}
    assert gateway.deleted == []


def test_splunkd_refusing_the_delete_while_the_role_stays_is_an_error_with_its_text():
    gateway = DeletingGateway({"a": {}}, delete_error=core.GatewayError("not allowed", status=403),
                              still_there=True)
    summary = delete(gateway, ["a"])
    assert result_for(summary, "a")["message"] == "Not deleted: not allowed"
    assert result_for(summary, "a")["status"] == "error" and "a" in gateway.roles


def test_an_error_answer_to_a_delete_that_did_delete_is_reported_as_deleted(caplog):
    gateway = DeletingGateway({"a": {}}, delete_error=core.GatewayError(
        "got request for grantable roles of non-existing role=a", status=400))
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["a"], user="alice")
    assert result_for(summary, "a")["status"] == "deleted" and summary["deleted"] == 1
    assert "role=a deleted" in caplog.text and "non-existing role=a" in caplog.text


def test_a_failed_read_before_the_deletes_refuses_every_one():
    class Broken(DeletingGateway):
        def list_roles(self):
            raise core.GatewayError("splunkd is down", status=502)

    gateway = Broken({"a": {}})
    summary = delete(gateway, ["a"])
    assert result_for(summary, "a")["message"] == "Not deleted: splunkd is down"
    assert gateway.deleted == []


def test_one_set_of_reads_serves_a_save_with_several_deletes():
    gateway = DeletingGateway({"a": {}, "b": {}})
    delete(gateway, ["a", "b"])
    assert [c for c in gateway.calls if c[0] == "list_roles"] == [("list_roles",)]
    assert [c for c in gateway.calls if c[0] == "defaults"] == [("defaults",)]


def test_the_log_lines_hold_no_user_name(caplog):
    gateway = DeletingGateway({"a": {}}, users=[user("secret-person", "user", "a")])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        delete(gateway, ["a"], user="alice")
    lines = [r.getMessage() for r in caplog.records if "role=a" in r.getMessage()]
    assert lines == ["user=alice role=a deleted"]
    assert "secret-person" not in caplog.text


# ------------------------------------- the deleted role's default app (item 294)
# splunkd keeps [role_<name>] in user-prefs after the role is deleted, and a role created again
# under that name gets the default app back (observed on 10.6.1).

def stanza(role, app="launcher", can_write=True, writers=("admin",), in_app="user-prefs"):
    content = {} if app is None else {"default_namespace": app}
    return {"name": "role_" + role, "content": content,
            "acl": {"app": in_app, "can_write": can_write,
                    "perms": {"read": ["*"], "write": list(writers)}}}


def prefs_calls(gateway):
    return [call for call in gateway.calls if call[0] in ("get_prefs", "delete_prefs")]


def log_lines(caplog, role):
    return [r for r in caplog.records if "role=%s " % role in r.getMessage() + " "]


TAIL = (' A new role named "%s" would start with it, so check its default app if you create one.')
LEFT = ('Deleted, but its default app ("%s") is still in Splunk\'s user preferences: ')


def test_the_default_app_is_removed_after_the_role_and_the_result_says_so(caplog):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r")])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["r"], user="alice")
    assert result_for(summary, "r") == {"role": "r", "status": "deleted", "message": "",
                                        "default_app": "removed"}
    order = [call for call in gateway.calls if call[0] in ("delete", "get_prefs", "delete_prefs")]
    assert order == [("delete", "r"), ("get_prefs", "r"), ("delete_prefs", "r")]
    assert gateway.prefs == []
    (line,) = log_lines(caplog, "r")
    assert line.levelno == logging.INFO
    assert line.getMessage() == \
        'user=alice role=r deleted (default app "launcher" removed from user preferences)'


def test_a_role_without_a_stanza_is_reported_and_logged_as_before(caplog):
    gateway = DeletingGateway({"r": {}})
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["r"], user="alice")
    assert result_for(summary, "r") == {"role": "r", "status": "deleted", "message": ""}
    assert ("delete_prefs", "r") not in gateway.calls
    assert [r.getMessage() for r in log_lines(caplog, "r")] == ["user=alice role=r deleted"]


@pytest.mark.parametrize("app", [None, ""])
def test_a_stanza_with_no_default_app_is_removed_without_a_word(app, caplog):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", app=app)])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["r"], user="alice")
    assert result_for(summary, "r") == {"role": "r", "status": "deleted", "message": ""}
    assert gateway.prefs == []
    assert [r.getMessage() for r in log_lines(caplog, "r")] == ["user=alice role=r deleted"]


def test_an_account_that_cannot_write_preferences_sends_no_delete_and_is_told(caplog):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", can_write=False)])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["r"], user="alice")
    assert result_for(summary, "r") == {
        "role": "r", "status": "deleted", "default_app": "left",
        "message": LEFT % "launcher" + "only roles that can write user preferences (admin) can "
                   "remove it." + TAIL % "r"}
    assert summary["deleted"] == 1 and summary["failed"] == 0
    assert ("delete_prefs", "r") not in gateway.calls and len(gateway.prefs) == 1
    (line,) = log_lines(caplog, "r")
    assert line.levelno == logging.INFO
    assert line.getMessage() == ('user=alice role=r deleted (default app "launcher" left in user '
                                 'preferences: no write permission)')


@pytest.mark.parametrize("app", [None, ""])
def test_a_stanza_with_no_default_app_that_cannot_be_written_is_not_mentioned(app):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", app=app, can_write=False)])
    summary = delete(gateway, ["r"])
    assert result_for(summary, "r") == {"role": "r", "status": "deleted", "message": ""}
    assert ("delete_prefs", "r") not in gateway.calls


@pytest.mark.parametrize("writers", [[], ["*"]])
def test_without_a_writer_role_to_name_the_parenthesis_is_left_out(writers):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", can_write=False, writers=writers)])
    message = result_for(delete(gateway, ["r"]), "r")["message"]
    assert "only roles that can write user preferences can remove it." in message


@pytest.mark.parametrize("status, text", [
    (403, "[HTTP 403] You (user=u) do not have permission to perform this operation "
          "(requires capability: admin_all_objects)."),
    (503, "busy; https://127.0.0.1:8089/servicesNS/nobody/user-prefs?output_mode=json"),
])
def test_a_refused_removal_leaves_the_role_deleted_and_the_next_one_is_still_done(status, text, caplog):
    class Refusing(DeletingGateway):
        def delete_role_prefs(self, role):
            if role == "a":
                self.prefs_delete_error = core.GatewayError(text, status=status)
            else:
                self.prefs_delete_error = None
            super(Refusing, self).delete_role_prefs(role)

    gateway = Refusing({"a": {}, "b": {}}, prefs=[stanza("a"), stanza("b", app="search")])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["a", "b"], user="alice")
    said = core.plain_refusal(text).rstrip(".")
    assert result_for(summary, "a") == {
        "role": "a", "status": "deleted", "default_app": "left",
        "message": LEFT % "launcher" + "Splunk did not remove it (%s)." % said + TAIL % "a"}
    assert "127.0.0.1" not in result_for(summary, "a")["message"] and "127.0.0.1" not in caplog.text
    assert result_for(summary, "b")["default_app"] == "removed"
    assert summary["deleted"] == 2 and summary["failed"] == 0
    (line,) = log_lines(caplog, "a")
    assert line.levelno == logging.INFO
    assert line.getMessage() == ('user=alice role=a deleted (default app "launcher" left in user '
                                 'preferences: status=%d %s)' % (status, core.plain_refusal(text)))


def test_a_stanza_already_gone_when_removed_counts_as_removed():
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r")])
    gateway.prefs_delete_error = core.GatewayError("Could not find object id=role_r", status=404)
    assert result_for(delete(gateway, ["r"]), "r")["default_app"] == "removed"


def test_a_failed_removal_of_an_empty_stanza_is_not_mentioned():
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", app="")])
    gateway.prefs_delete_error = core.GatewayError("busy", status=503)
    assert result_for(delete(gateway, ["r"]), "r") == {"role": "r", "status": "deleted", "message": ""}


def test_a_stanza_that_cannot_be_read_is_reported_and_the_next_role_is_still_deleted(caplog):
    class Unreadable(DeletingGateway):
        def role_prefs(self, role):
            if role == "a":
                raise core.GatewayError("busy.", status=503)
            return super(Unreadable, self).role_prefs(role)

    gateway = Unreadable({"a": {}, "b": {}}, prefs=[stanza("b")])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["a", "b"], user="alice")
    assert result_for(summary, "a") == {
        "role": "a", "status": "deleted", "default_app": "left",
        "message": "Deleted, but Easy Admin could not check whether Splunk still keeps its default "
                   "app (busy). If it does, a new role named \"a\" would start with it, so check its "
                   "default app if you create one."}
    assert result_for(summary, "b")["default_app"] == "removed"
    assert summary["deleted"] == 2 and summary["failed"] == 0
    assert [r.getMessage() for r in log_lines(caplog, "a")] == [
        "user=alice role=a deleted (default app not checked in user preferences: status=503 busy.)"]


def test_a_stanza_shared_from_another_app_is_left_alone():
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", in_app="myapp")])
    assert result_for(delete(gateway, ["r"]), "r") == {"role": "r", "status": "deleted", "message": ""}
    assert ("delete_prefs", "r") not in gateway.calls


@pytest.mark.parametrize("value", [
    "x" * 5000, u'a "quoted"\nname caf\u00e9', u"\ud800", ["a", "b"] * 500, {"a": "b" * 500}, 7,
])
@pytest.mark.parametrize("can_write", [True, False])
def test_a_hostile_default_app_stays_short_and_on_one_log_line(value, can_write, caplog):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r", app=value, can_write=can_write)])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = delete(gateway, ["r"], user="alice")
    result = result_for(summary, "r")
    assert result["status"] == "deleted"
    assert len(result["message"]) < 500
    (line,) = log_lines(caplog, "r")
    text = line.getMessage()
    assert len(text) < 300 and "\n" not in text
    text.encode("ascii")   # json.dumps escapes what a log file could choke on


def test_splunks_own_text_is_cut_and_kept_on_one_line(caplog):
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r")])
    gateway.prefs_delete_error = core.GatewayError(
        "no\nuser=mallory role=admin deleted " + "y" * 5000, status=500)
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        result = result_for(delete(gateway, ["r"]), "r")
    assert result["default_app"] == "left" and len(result["message"]) < 700
    assert "y...). A new role named" in result["message"]   # a cut reason does not look complete
    (line,) = log_lines(caplog, "r")
    assert "\n" not in line.getMessage() and len(line.getMessage()) < 500


@pytest.mark.parametrize("where", ["delete_error", "prefs_error", "prefs_delete_error"])
def test_the_audit_line_reaches_the_file_whatever_splunk_said(where, tmp_path):
    # A lone surrogate, which JSON can carry, made the handler drop the role's only audit line.
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r")])
    setattr(gateway, where, core.GatewayError(u"bad \ud800 caf\u00e9", status=500))
    path = tmp_path / "easyadmin.log"
    handler = logging.FileHandler(str(path), encoding="utf-8")
    handler.setFormatter(core.AuditFormatter("%(asctime)s %(levelname)s %(message)s"))
    logger = logging.getLogger("easyadmin")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        summary = delete(gateway, ["r"], user="alice")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        handler.close()
    assert result_for(summary, "r")["status"] == "deleted"
    (line,) = path.read_text(encoding="utf-8").splitlines()
    assert " INFO user=alice role=r deleted (" in line and u"bad ? caf\u00e9" in line


def test_the_clean_up_follows_a_delete_that_answered_an_error_but_deleted():
    gateway = DeletingGateway({"r": {}}, prefs=[stanza("r")], delete_error=core.GatewayError(
        "got request for grantable roles of non-existing role=r", status=400))
    result = result_for(delete(gateway, ["r"]), "r")
    assert result["status"] == "deleted" and result["default_app"] == "removed"
    assert gateway.prefs == []


@pytest.mark.parametrize("name, setup", [
    ("power", {}),
    ("ghost", {}),
    ("solo", {"roles": {"solo": {}}, "users": [user("amy", "solo")]}),
    ("kept", {"roles": {"kept": {}}, "still_there": True,
              "delete_error": core.GatewayError("no", status=403)}),
])
def test_a_role_that_is_not_deleted_keeps_its_default_app(name, setup):
    gateway = DeletingGateway(prefs=[stanza(name)], **setup)
    summary = delete(gateway, [name])
    assert result_for(summary, name)["status"] == "error"
    assert "default_app" not in result_for(summary, name)
    assert prefs_calls(gateway) == [] and len(gateway.prefs) == 1


def test_a_rename_keeps_the_clones_default_app_and_removes_only_the_old_one():
    gateway = DeletingGateway({"old": {}}, prefs=[stanza("old"), stanza("new_name"), stanza("older")])
    core.submit_changes(gateway, [], raw_new_roles=[new("new_name", clone_of="old")],
                        raw_delete_roles=["old"])
    assert [entry["name"] for entry in gateway.prefs] == ["role_new_name", "role_older"]
