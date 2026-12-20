"""Unit tests for a role's default app that the caller cannot change (item 228).

A role's default app is kept in user preferences (the app user-prefs). splunkd says per object
whether the caller can write it (acl.can_write), and, observed on 10.6.1, wrote a request's other
attributes and then answered 403 when the default app was refused. The fake gateway does the same.
"""

import logging

import pytest

import easyadmin_core as core
from test_easyadmin_core import FakeGateway, grant, setting, tab
from test_easyadmin_core_new_roles import CreatingGateway

LOCK = "Only roles that can write user preferences (admin) can change a role's default app."
REASON = "only roles that can write user preferences (admin) can change a role's default app."
ADMIN = {"read": ["*"], "write": ["admin"]}


def pref(role, can_write=False, app="user-prefs", perms=ADMIN, stanza=None):
    acl = {"app": app, "owner": "admin", "sharing": "app", "perms": perms, "can_write": can_write}
    return {"name": stanza or "role_" + role, "acl": acl}


def locked_roles(model):
    values = tab(model, "resources")["values"]
    return {name: fields["defaultApp"]["locked"] for name, fields in values.items()
            if "locked" in fields["defaultApp"]}


# ------------------------------------------------------------------ the pure functions

def test_only_an_exact_false_can_write_locks_a_role():
    entries = [pref("a", False), pref("b", True), pref("c", can_write="false"),
               {"name": "role_d", "acl": {"app": "user-prefs", "perms": ADMIN}},
               {"name": "role_e"}, {"name": "role_f", "acl": "nope"}, "junk", None,
               {"name": None, "acl": {}}]
    assert core.default_app_locks(entries, ["a", "b", "c", "d", "e", "f"]) == {"a": LOCK}


def test_a_stanza_of_another_app_or_for_another_role_locks_nothing():
    entries = [pref("a", app="search"), pref("x"), pref("y", stanza="y")]
    assert core.default_app_locks(entries, ["a", "y"]) == {}


def test_the_stanza_prefix_is_removed_once():
    # A role named role_y has the stanza role_role_y; the stanza role_y belongs to the role y.
    entries = [pref("role_y")]
    assert core.default_app_locks(entries, ["role_y"]) == {"role_y": LOCK}
    assert core.default_app_locks(entries, ["y"]) == {}


def test_no_entries_no_locks():
    assert core.default_app_locks(None, ["a"]) == {}
    assert core.default_app_locks([], ["a"]) == {}


@pytest.mark.parametrize("write, expected", [
    (["admin"], "Only roles that can write user preferences (admin) can change a role's default app."),
    (["admin", "sc_admin"], "Only roles that can write user preferences (admin, sc_admin) can change a role's default app."),
    ("admin", "Only roles that can write user preferences (admin) can change a role's default app."),
    (["*"], "Only roles that can write user preferences can change a role's default app."),
    ([], "Only roles that can write user preferences can change a role's default app."),
    (None, "Only roles that can write user preferences can change a role's default app."),
])
def test_the_lock_text_names_the_roles_splunkd_lists(write, expected):
    assert core.default_app_lock_text({"perms": {"read": ["*"], "write": write}}) == expected


def test_the_lock_text_survives_an_acl_without_perms():
    expected = "Only roles that can write user preferences can change a role's default app."
    assert core.default_app_lock_text({}) == expected
    assert core.default_app_lock_text({"perms": "x"}) == expected


def test_a_long_writer_list_is_cut():
    text = core.default_app_lock_text({"perms": {"write": ["role%03d" % i for i in range(200)]}})
    assert "..." in text and len(text) < 250


# ------------------------------------------------------------------ the model

def test_the_model_marks_the_default_app_of_a_locked_role_only():
    m = core.read_model(FakeGateway({"user": {"defaultApp": "search"}, "power": {"defaultApp": "launcher"},
                                     "bare": {}},
                                    prefs=[pref("user", False), pref("power", True)]))
    assert locked_roles(m) == {"user": LOCK}
    # No other record changes shape.
    values = tab(m, "resources")["values"]
    assert set(values["user"]["srchJobsQuota"]) == {"value", "imported"}
    assert "locked" not in values["power"]["defaultApp"]
    assert "locked" not in values["bare"]["defaultApp"]


def test_a_page_that_cannot_edit_does_not_look_up_user_preferences():
    gateway = FakeGateway({"user": {}}, user_capabilities=("list_users",), prefs=[pref("user")])
    m = core.read_model(gateway)
    assert gateway.list_prefs_calls == 0
    assert locked_roles(m) == {}


def test_a_refused_listing_of_user_preferences_leaves_the_page_editable(caplog):
    gateway = FakeGateway({"user": {"defaultApp": "search"}},
                          prefs_error=core.GatewayError("splunkd is busy", status=503))
    with caplog.at_level(logging.WARNING, logger="easyadmin"):
        m = core.read_model(gateway)
    assert locked_roles(m) == {}
    assert m["can_edit"] is True
    assert "user preferences not listed" in caplog.text


# ------------------------------------------------------------------ a save of existing roles

def test_a_refused_default_app_does_not_hide_the_roles_other_changes():
    gateway = FakeGateway({"user": {"defaultApp": "search", "srchIndexesAllowed": ["main"]}},
                          refuse_default_app=["user"], prefs=[pref("user")])
    summary = core.submit_changes(gateway, [grant("user", "_audit"),
                                            setting("user", "defaultApp", "launcher", "search")])
    assert gateway.writes == [("user", {"srchIndexesAllowed": ["main", "_audit"]})]
    assert gateway.roles["user"]["defaultApp"] == "search"
    assert summary["results"] == [{"role": "user", "status": "error",
                                   "message": "Saved, except its default app: " + REASON}]
    assert (summary["updated"], summary["failed"]) == (0, 1)


def test_a_refused_default_app_alone_is_not_saved():
    gateway = FakeGateway({"user": {"defaultApp": "search"}}, refuse_default_app=["user"],
                          prefs=[pref("user")])
    summary = core.submit_changes(gateway, [setting("user", "defaultApp", "launcher", "search")])
    assert gateway.writes == []
    assert summary["results"][0]["message"] == "Not saved: " + REASON


def test_another_role_in_the_same_save_is_written_as_before():
    gateway = FakeGateway({"user": {"defaultApp": "search"}, "power": {"srchIndexesAllowed": []}},
                          refuse_default_app=["user"], prefs=[pref("user")])
    summary = core.submit_changes(gateway, [setting("user", "defaultApp", "launcher", "search"),
                                            grant("power", "main")])
    assert gateway.roles["power"]["srchIndexesAllowed"] == ["main"]
    assert [r["status"] for r in summary["results"]] == ["error", "updated"]


@pytest.mark.parametrize("prefs, error", [
    ([], None),  # no stanza: nothing to read the permission from
    ([], core.GatewayError("splunkd is busy", status=503)),
    ([pref("user", True)], None),  # the object says it can be written, so the refusal is splunkd's own
])
def test_a_refusal_whose_acl_cannot_be_read_keeps_splunkds_reason(prefs, error):
    gateway = FakeGateway({"user": {"defaultApp": "search"}}, refuse_default_app=["user"],
                          prefs=prefs, prefs_error=error)
    message = core.submit_changes(
        gateway, [setting("user", "defaultApp", "launcher", "search")])["results"][0]["message"]
    assert message.startswith("Not saved: Splunk refused the default app for your account (")
    assert "cannot write: /nobody/user-prefs/user-prefs/role_user" in message
    assert message.endswith("A role's default app is kept in user preferences, which only some roles can write.")


def test_the_reason_is_in_the_message_without_the_management_url():
    gateway = FakeGateway({"user": {"defaultApp": "search"}})

    def update_role(name, fields):
        raise core.GatewayError("[HTTP 403] Client is not authorized; https://127.0.0.1:8089/x", status=403)
    gateway.update_role = update_role
    message = core.submit_changes(
        gateway, [setting("user", "defaultApp", "launcher", "search")])["results"][0]["message"]
    assert "8089" not in message and "Client is not authorized" in message


def test_a_failure_that_is_not_a_refusal_is_reported_as_it_is():
    class Failing(FakeGateway):
        def update_role(self, name, fields):
            if "defaultApp" in fields:
                raise core.GatewayError("splunkd is busy", status=503)
            super(Failing, self).update_role(name, fields)
    gateway = Failing({"user": {"defaultApp": "search", "srchIndexesAllowed": []}})
    summary = core.submit_changes(gateway, [grant("user", "main"),
                                            setting("user", "defaultApp", "launcher", "search")])
    assert summary["results"][0]["message"] == "Saved, except its default app: splunkd is busy"
    assert gateway.roles["user"]["srchIndexesAllowed"] == ["main"]


def test_a_writer_saves_the_default_app_in_a_second_write_and_the_audit_line_names_both(caplog):
    gateway = FakeGateway({"user": {"defaultApp": "search", "srchIndexesAllowed": []}})
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        summary = core.submit_changes(gateway, [grant("user", "main"),
                                                setting("user", "defaultApp", "launcher", "search")],
                                      user="alice")
    assert gateway.writes == [("user", {"srchIndexesAllowed": ["main"]}),
                              ("user", {"defaultApp": "launcher"})]
    assert (summary["updated"], summary["failed"]) == (1, 0)
    line = [r.getMessage() for r in caplog.records if "updated" in r.getMessage()]
    assert len(line) == 1 and "srchIndexesAllowed" in line[0] and "defaultApp" in line[0]


def test_a_default_app_alone_is_one_write():
    gateway = FakeGateway({"user": {"defaultApp": "search"}})
    summary = core.submit_changes(gateway, [setting("user", "defaultApp", "launcher", "search")])
    assert gateway.writes == [("user", {"defaultApp": "launcher"})]
    assert summary["updated"] == 1


# ------------------------------------------------------------------ new roles

def test_a_new_role_is_created_without_its_default_app_which_is_written_after():
    gateway = CreatingGateway({"user": {}})
    summary = core.submit_changes(gateway, [setting("fresh", "defaultApp", "launcher", ""),
                                            grant("fresh", "main")],
                                  raw_new_roles=[{"name": "fresh"}])
    assert "defaultApp" not in gateway.writes[0][1]
    assert gateway.writes[-1] == ("fresh", {"defaultApp": "launcher"})
    assert gateway.roles["fresh"]["defaultApp"] == "launcher"
    assert summary["created"] == 1 and summary["failed"] == 0


def test_a_new_role_whose_default_app_is_refused_is_still_reported_as_created():
    gateway = CreatingGateway({"user": {}}, refuse_default_app=["fresh"], prefs=[])
    summary = core.submit_changes(gateway, [setting("fresh", "defaultApp", "launcher", ""),
                                            grant("fresh", "main")],
                                  raw_new_roles=[{"name": "fresh"}])
    result = summary["results"][0]
    assert result["status"] == "error" and result["created"] is True
    assert result["message"].startswith("Created, but its default app was not saved: Splunk refused it")
    assert "fresh" in gateway.roles
    assert summary["created"] == 0 and summary["failed"] == 1


def test_a_new_role_with_an_empty_default_app_makes_no_second_write():
    gateway = CreatingGateway({"user": {}})
    core.submit_changes(gateway, [setting("fresh", "defaultApp", "", "")],
                        raw_new_roles=[{"name": "fresh"}])
    assert all("defaultApp" not in fields for _name, fields in gateway.writes)
    assert [call for call in gateway.calls if call[0] == "update"] == []
