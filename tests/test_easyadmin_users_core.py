"""Unit tests for easyadmin_users_core: the user model and bulk updates.

The module imports nothing from Splunk; splunkd is replaced by FakeGateway,
which holds users and roles in memory and records every write.
"""

import json
import urllib.parse

import pytest

import easyadmin_core as core
import easyadmin_users_core as users_core


def user_content(roles=("user",), **extra):
    content = {"type": "Splunk", "roles": roles if isinstance(roles, str) else list(roles), "realname": "", "email": "",
               "tz": "", "defaultApp": "launcher", "defaultAppIsUserOverride": False,
               "defaultAppSourceRole": "system", "locked-out": False}
    content.update(extra)
    return content


class FakeGateway(object):
    """An in-memory stand-in for easyadmin_users_rest.UsersGateway."""

    def __init__(self, users=None, roles=None, apps=("search", "launcher"),
                 user_capabilities=("edit_user",), username="alice", refuse=(),
                 drop_roles=()):
        self.users = dict((name, dict(content)) for name, content in (users or {}).items())
        self.roles = dict((name, dict(content)) for name, content in (
            roles if roles is not None else {"user": {}, "power": {}, "admin": {}}).items())
        self.apps = list(apps)
        self.context = {"username": username, "capabilities": list(user_capabilities),
                        "roles": ["admin"]}
        self.refuse = set(refuse)      # users splunkd will not let us write
        self.drop_roles = set(drop_roles)  # roles splunkd silently ignores
        self.writes = []

    def list_users(self):
        return [{"name": n, "content": c} for n, c in self.users.items()]

    def list_roles(self):
        return [{"name": n, "content": c} for n, c in self.roles.items()]

    def list_apps(self):
        return [{"name": n, "content": {}} for n in self.apps]

    def current_context(self):
        return self.context

    def get_user(self, name):
        if name not in self.users:
            raise core.GatewayError("User %s was not found." % name, status=404)
        return self.users[name]

    def update_user(self, name, postargs):
        if name in self.refuse:
            raise core.GatewayError("Role=admin is not grantable", status=403)
        self.writes.append((name, dict(postargs)))
        content = self.users[name]
        for field, value in postargs.items():
            if field == "roles":
                content["roles"] = [r for r in value if r not in self.drop_roles]
            elif field == "locked-out":
                content["locked-out"] = value in ("1", True)
            elif field == "force-change-pass":
                pass  # splunkd never reports it back
            else:
                content[field] = value


def role_change(user, item, grant=True):
    return {"user": user, "field": "roles", "item": item, "grant": grant}


def setting(user, field, value, previous):
    return {"user": user, "field": field, "value": value, "previous": previous}


def action(user, name):
    return {"user": user, "action": name}


def model(users, **kwargs):
    return users_core.read_model(FakeGateway(users, **kwargs))


def row(m, name):
    return next(u for u in m["users"] if u["name"] == name)


# -------------------------------------------------------------------- model

def test_model_sorts_users_and_roles_case_insensitively():
    m = model({"bob": user_content(), "Alice": user_content(), "carol": user_content()},
              roles={"user": {}, "Power": {}, "admin": {}})
    assert [u["name"] for u in m["users"]] == ["Alice", "bob", "carol"]
    assert [r["name"] for r in m["roles"]] == ["admin", "Power", "user"]


def test_model_normalises_a_lone_role_string_and_locked_out_values():
    m = model({"a": user_content(roles="user", **{"locked-out": True}),
               "b": user_content(**{"locked-out": "1"}),
               "c": user_content(**{"locked-out": "0"})})
    assert row(m, "a")["roles"] == ["user"]
    assert row(m, "a")["locked_out"] is True
    assert row(m, "b")["locked_out"] is True
    assert row(m, "c")["locked_out"] is False


def test_default_app_is_the_users_own_only_when_it_is_an_override():
    m = model({
        "inherits": user_content(defaultApp="launcher", defaultAppIsUserOverride=False,
                                 defaultAppSourceRole="system"),
        "own": user_content(defaultApp="search", defaultAppIsUserOverride=True,
                            defaultAppSourceRole="user"),
    })
    assert row(m, "inherits")["defaultApp"] == ""
    assert row(m, "inherits")["defaultAppEffective"] == "launcher"
    assert row(m, "inherits")["defaultAppSource"] == "system"
    assert row(m, "own")["defaultApp"] == "search"


def test_model_names_the_roles_a_user_reaches_through_imports():
    roles = {"user": {}, "power": {"imported_roles": ["user"]},
             "admin": {"imported_roles": "power"}}
    m = model({"u": user_content(roles=["admin"])}, roles=roles)
    assert row(m, "u")["inherited"] == {"power": "Inherited from role admin",
                                        "user": "Inherited from imported role power (through admin)"}
    # A role the user holds directly is not shown as inherited.
    m = model({"u": user_content(roles=["admin", "user"])}, roles=roles)
    assert row(m, "u")["inherited"] == {"power": "Inherited from role admin"}


CHAIN = {"user": {}, "power": {"imported_roles": ["user"]}, "analyst": {"imported_roles": ["power"]},
         "lead": {"imported_roles": ["analyst"]}}


def reasons_of(held, roles):
    return row(model({"u": user_content(roles=held)}, roles=roles), "u")["inherited"]


def test_a_users_reason_names_the_importing_role_and_does_not_call_a_held_role_imported():
    assert reasons_of(["lead"], CHAIN) == {
        "analyst": "Inherited from role lead",
        "power": "Inherited from imported role analyst (through lead)",
        "user": "Inherited from imported role power (through lead)",
    }


@pytest.mark.parametrize("held", [["a", "b"], ["b", "a"]])
def test_of_two_held_roles_the_first_by_name_is_named_in_whatever_order_splunk_lists_them(held):
    roles = {"a": {"imported_roles": ["user"]}, "b": {"imported_roles": ["user"]}, "user": {}}
    assert reasons_of(held, roles) == {"user": "Inherited from role a and 1 other"}


def test_a_held_role_the_account_cannot_see_is_neither_named_nor_counted():
    assert reasons_of(["hidden"], CHAIN) == {}
    assert reasons_of(["hidden", "power"], CHAIN) == {"user": "Inherited from role power"}


def test_model_lists_apps_fields_and_the_caller():
    m = model({"u": user_content()}, apps=["search", "Alpha"], username="alice")
    assert m["apps"] == ["Alpha", "search"]
    assert m["user_name"] == "alice"
    assert [f["name"] for f in m["fields"]] == ["realname", "email", "tz", "defaultApp"]


def test_each_text_field_tells_the_page_how_long_it_may_be():
    """Item 163: the page refuses an over-long value as it is typed, at the length sent here."""
    limits = dict((f["name"], f.get("max_length")) for f in model({})["fields"])
    assert limits == {"realname": 1023, "email": 1023, "tz": 1023, "defaultApp": None}


def test_the_time_zone_and_email_fields_tell_the_page_what_is_accepted(monkeypatch):
    """Item 357: the page marks a value the server would refuse as the field is left."""
    monkeypatch.setattr(users_core, "_TIME_ZONES", [frozenset(("Europe/London", "Asia/Tokyo", "UTC"))])
    fields = dict((f["name"], f) for f in model({})["fields"])
    assert sorted(n for n, f in fields.items() if "pattern" in f) == ["email", "tz"]
    assert fields["tz"]["names"] == ["Asia/Tokyo", "Europe/London", "UTC"]
    assert [n for n, f in fields.items() if "names" in f] == ["tz"]


def test_no_time_zone_names_are_sent_when_the_host_knows_none(monkeypatch):
    monkeypatch.setattr(users_core, "_TIME_ZONES", [frozenset()])
    tz = [f for f in model({})["fields"] if f["name"] == "tz"][0]
    assert "names" not in tz and tz["pattern"]


def test_can_edit_needs_the_edit_user_capability():
    assert model({}, user_capabilities=("edit_user",))["can_edit"] is True
    assert model({}, user_capabilities=("list_all_users",))["can_edit"] is False


@pytest.mark.parametrize("kind", ["LDAP", "SAML", "ldap", "Scripted", "something-new"])
def test_users_that_do_not_sign_in_natively_are_read_only_with_a_reason(kind):
    m = model({"x": user_content(type=kind)})
    assert row(m, "x")["editable"] is False
    assert kind in row(m, "x")["reason"]
    assert "group mappings" in row(m, "x")["reason"]


@pytest.mark.parametrize("kind", ["Splunk", "splunk", None])
def test_native_users_are_editable(kind):
    content = user_content()
    if kind is None:
        del content["type"]
    else:
        content["type"] = kind
    m = model({"x": content})
    assert row(m, "x")["editable"] is True
    assert row(m, "x")["reason"] is None


# ------------------------------------------------------------ parse_changes

KNOWN = ["user", "power", "admin"]


def refused(raw, match, known=KNOWN):
    with pytest.raises(core.EasyAdminError) as error:
        users_core.parse_changes(raw, known)
    assert match in str(error.value)
    return error.value


def test_model_has_no_theme_field():
    assert "theme" not in model({})


@pytest.mark.parametrize("field", ["password", "oldpassword", "theme", "createrole",
                                   "force-change-pass", "locked-out", "capabilities"])
def test_fields_the_page_does_not_edit_are_refused(field):
    refused([setting("u", field, "x", "y")], "not a user attribute")


def test_an_unknown_action_is_refused():
    refused([action("u", "lock")], "not an action")


def test_a_change_must_be_a_field_or_an_action_not_both_or_neither():
    refused([{"user": "u"}], "field or an action")
    refused([{"user": "u", "field": "tz", "value": "", "previous": "", "action": "unlock"}],
            "field or an action")


def test_a_granted_role_must_exist_but_a_revoke_need_not():
    refused([role_change("u", "nosuchrole")], "nosuchrole")
    plan = users_core.parse_changes([role_change("u", "gone", grant=False)], KNOWN)
    assert plan["u"]["roles"]["revoke"] == ["gone"]


def test_the_same_cell_cannot_be_granted_and_revoked():
    refused([role_change("u", "power"), role_change("u", "power", grant=False)],
            "both grants and revokes")


def test_an_exact_repeat_is_applied_once():
    plan = users_core.parse_changes([role_change("u", "power"), role_change("u", "power")], KNOWN)
    assert plan["u"]["roles"]["grant"] == ["power"]


def test_a_setting_cannot_be_set_twice():
    refused([setting("u", "realname", "A", ""), setting("u", "realname", "B", "")], "twice")


def test_a_setting_needs_the_value_the_page_loaded():
    refused([{"user": "u", "field": "realname", "value": "A"}], "previous")


@pytest.mark.parametrize("value", ["Not a zone", "../etc/passwd", "America//New_York",
                                   "Not/AZone", "-x"])
def test_a_bad_time_zone_is_refused(value):
    refused([setting("u", "tz", value, "")], "time zone")


def test_a_time_zone_with_a_trailing_newline_is_refused():
    # "$" would match before the newline; the check uses \Z.
    assert not users_core.TZ_RE.match("UTC\n")
    with pytest.raises(core.EasyAdminError):
        users_core.parse_changes([setting("u", "tz", "UTC\n", "")], KNOWN)


@pytest.mark.parametrize("value", ["", "UTC", "Australia/Sydney", "America/Argentina/Buenos_Aires"])
def test_a_good_time_zone_is_accepted(value):
    plan = users_core.parse_changes([setting("u", "tz", value, "x")], KNOWN)
    assert plan["u"]["settings"]["tz"] == (value, "x")


@pytest.mark.parametrize("value", ["not an email", "a@", "@b", "a b@c", "a@b\n", "a@b@c"])
def test_a_bad_email_is_refused(value):
    refused([setting("u", "email", value, "")], "email")


@pytest.mark.parametrize("value", ["", "a@b", "first.last@example.com"])
def test_a_good_email_is_accepted(value):
    users_core.parse_changes([setting("u", "email", value, "x")], KNOWN)


def test_control_characters_are_refused_in_text_settings():
    refused([setting("u", "realname", "A\nB", "")], "control")


def test_default_app_may_be_cleared_to_inherit():
    plan = users_core.parse_changes([setting("u", "defaultApp", "", "search")], KNOWN)
    assert plan["u"]["settings"]["defaultApp"] == ("", "search")


def test_actions_are_grouped_per_user_once():
    plan = users_core.parse_changes(
        [action("u", "unlock"), action("u", "unlock"), action("u", "force_password_change")], KNOWN)
    assert plan["u"]["actions"] == ["unlock", "force_password_change"]


def test_too_many_changes_and_non_lists_are_refused(monkeypatch):
    monkeypatch.setattr(users_core, "MAX_CHANGES", 2)
    refused([action("u", "unlock")] * 3, "Too many")
    refused({"a": 1}, "must be a list")
    refused([], "No changes")
    refused(["x"], "not an object")


def test_user_names_must_be_clean_strings():
    refused([action(" u", "unlock")], "user")
    refused([action(5, "unlock")], "user")


# ----------------------------------------------------------- submit_changes

def test_grant_and_revoke_are_one_write_that_replaces_the_list():
    gateway = FakeGateway({"u": user_content(roles=["user"])})
    result = users_core.submit_changes(
        gateway, [role_change("u", "power"), role_change("u", "user", grant=False)], user="alice")
    assert gateway.writes == [("u", {"roles": ["power"]})]
    assert result["updated"] == 1 and result["failed"] == 0
    assert result["results"][0] == {"user": "u", "status": "updated", "message": ""}


def test_roles_are_re_read_so_a_concurrent_edit_is_kept():
    gateway = FakeGateway({"u": user_content(roles=["user", "admin"])})
    users_core.submit_changes(gateway, [role_change("u", "power")])
    assert sorted(gateway.writes[0][1]["roles"]) == ["admin", "power", "user"]


def test_one_post_per_user_carries_all_of_its_changes():
    gateway = FakeGateway({"u": user_content(), "v": user_content()})
    result = users_core.submit_changes(gateway, [
        role_change("u", "power"), setting("u", "realname", "Una", ""),
        action("u", "force_password_change"), setting("v", "email", "v@example.com", "")])
    assert len(gateway.writes) == 2
    first = dict(gateway.writes)["u"]
    assert first["realname"] == "Una"
    assert first["force-change-pass"] == "1"
    assert sorted(first["roles"]) == ["power", "user"]
    assert result["updated"] == 2


def test_a_setting_changed_elsewhere_is_refused_with_no_write():
    gateway = FakeGateway({"u": user_content(realname="Someone else")})
    result = users_core.submit_changes(gateway, [setting("u", "realname", "New", "Old")])
    assert gateway.writes == []
    assert result["failed"] == 1
    assert "realname" in result["results"][0]["message"]
    assert "Changed elsewhere" in result["results"][0]["message"]


def test_a_setting_that_already_matches_is_unchanged():
    gateway = FakeGateway({"u": user_content(realname="Una")})
    result = users_core.submit_changes(gateway, [setting("u", "realname", "Una", "Una")])
    assert gateway.writes == []
    assert result["unchanged"] == 1


def test_default_app_previous_is_the_users_own_value_not_the_inherited_one():
    gateway = FakeGateway({"u": user_content(defaultApp="launcher", defaultAppIsUserOverride=False)})
    result = users_core.submit_changes(gateway, [setting("u", "defaultApp", "search", "")])
    assert gateway.writes == [("u", {"defaultApp": "search"})]
    assert result["updated"] == 1


def test_removing_the_last_role_is_refused_without_a_write():
    gateway = FakeGateway({"u": user_content(roles=["user"])})
    result = users_core.submit_changes(gateway, [role_change("u", "user", grant=False)])
    assert gateway.writes == []
    assert result["failed"] == 1
    assert "at least one role" in result["results"][0]["message"]


def test_a_role_change_that_already_holds_is_unchanged():
    gateway = FakeGateway({"u": user_content(roles=["user"])})
    result = users_core.submit_changes(gateway, [role_change("u", "user")])
    assert gateway.writes == []
    assert result["unchanged"] == 1


def test_unlock_writes_only_for_a_locked_out_user():
    gateway = FakeGateway({"locked": user_content(**{"locked-out": True}), "fine": user_content()})
    result = users_core.submit_changes(gateway, [action("locked", "unlock"), action("fine", "unlock")])
    assert gateway.writes == [("locked", {"locked-out": "0"})]
    statuses = dict((r["user"], r["status"]) for r in result["results"])
    assert statuses == {"locked": "updated", "fine": "unchanged"}


def test_force_password_change_posts_the_dashed_field_as_one():
    gateway = FakeGateway({"u": user_content()})
    result = users_core.submit_changes(gateway, [action("u", "force_password_change")])
    assert gateway.writes == [("u", {"force-change-pass": "1"})]
    assert result["updated"] == 1


def test_a_read_only_user_is_refused_even_when_the_page_said_editable():
    gateway = FakeGateway({"ldap": user_content(type="LDAP")})
    result = users_core.submit_changes(gateway, [role_change("ldap", "power")])
    assert gateway.writes == []
    assert result["failed"] == 1
    assert "LDAP" in result["results"][0]["message"]


def test_a_missing_user_is_an_error_and_the_next_user_still_goes():
    gateway = FakeGateway({"v": user_content()})
    result = users_core.submit_changes(
        gateway, [role_change("ghost", "power"), role_change("v", "power")])
    assert [r["status"] for r in result["results"]] == ["error", "updated"]
    assert "ghost" in result["results"][0]["message"]


def test_a_refusal_by_splunkd_does_not_stop_the_next_user():
    gateway = FakeGateway({"u": user_content(), "v": user_content()}, refuse=["u"])
    result = users_core.submit_changes(
        gateway, [role_change("u", "admin"), role_change("v", "power")])
    assert [r["status"] for r in result["results"]] == ["error", "updated"]
    assert "not grantable" in result["results"][0]["message"]
    assert result["failed"] == 1 and result["updated"] == 1


def test_a_silently_dropped_role_is_reported_as_an_error():
    # Observed on 10.6.1: an unknown role in the list is dropped with a 200.
    gateway = FakeGateway({"u": user_content()}, drop_roles=["power"])
    result = users_core.submit_changes(gateway, [role_change("u", "power")])
    assert result["failed"] == 1
    assert "power" in result["results"][0]["message"]
    assert "did not apply" in result["results"][0]["message"]


def test_a_non_text_field_is_a_400_not_a_crash():
    refused([{"user": "u", "field": ["x"]}], "must be a name")
    refused([{"user": "u", "field": {"a": 1}}], "must be a name")


@pytest.mark.parametrize("name", [".", "..", "a\nb", "a\ud800"])
def test_user_names_that_climb_a_path_or_break_a_log_line_are_refused(name):
    refused([action(name, "unlock")], "user")


def test_a_bad_value_message_names_the_user_and_the_field():
    error = refused([setting("alice", "tz", "Europe/Londn", "")], "time zone")
    assert "alice" in str(error)
    error = refused([setting("bob", "email", "nope", "")], "email")
    assert "bob" in str(error)


def test_the_zone_list_is_read_once_for_many_changes(monkeypatch):
    calls = []
    monkeypatch.setattr(users_core, "_TIME_ZONES", [])
    import zoneinfo
    real = zoneinfo.available_timezones
    monkeypatch.setattr(zoneinfo, "available_timezones", lambda: calls.append(1) or real())
    users_core.parse_changes([setting("u%d" % i, "tz", "UTC", "") for i in range(50)], KNOWN)
    assert len(calls) == 1


class NoReadBack(FakeGateway):
    """Takes the write, then cannot be asked about the user it wrote."""

    def __init__(self, users, status=503, reason="splunkd returned HTTP 503", unread=None):
        super(NoReadBack, self).__init__(users)
        self.status = status
        self.reason = reason
        self.unread = unread   # the users that cannot be read back; None: all of them

    def get_user(self, name):
        written = [target for target, _ in self.writes]
        if name in written and (self.unread is None or name in self.unread):
            raise core.GatewayError(self.reason, status=self.status)
        return super(NoReadBack, self).get_user(name)


@pytest.mark.parametrize("status", [500, 502, 503, 403, 401])
def test_a_write_that_lands_but_cannot_be_read_back_is_still_audited(status, caplog):
    # Splunk accepted the write: calling it a failure would tell the admin the role was not granted.
    gateway = NoReadBack({"u": user_content()}, status=status)
    with caplog.at_level("INFO", logger="easyadmin"):
        result = users_core.submit_changes(gateway, [role_change("u", "power")], user="alice")
    assert (result["updated"], result["failed"]) == (1, 0)
    assert result["results"] == [{"user": "u", "status": "updated", "message": (
        "Saved, but Splunk could not be asked for the user's roles to check them "
        "(splunkd returned HTTP 503). Reload to see what Splunk holds.")}]
    lines = [(r.levelname, r.getMessage()) for r in caplog.records]
    assert [l for level, l in lines if level == "INFO" and "target=u updated" in l]
    warnings = [l for level, l in lines if level == "WARNING"]
    assert warnings == ['The user "u" was saved by alice but could not be read back: splunkd returned HTTP 503']
    # "user=..." is the audit shape: Recent changes would add a row beside the applied one.
    assert not warnings[0].startswith("user=")


def test_the_users_after_an_unchecked_one_are_still_written_and_checked():
    gateway = NoReadBack({"a": user_content(), "b": user_content()}, unread=("a",))
    result = users_core.submit_changes(gateway, [role_change("a", "power"), role_change("b", "power")])
    assert [(r["user"], r["status"], bool(r["message"])) for r in result["results"]] == [
        ("a", "updated", True), ("b", "updated", False)]
    assert [name for name, _ in gateway.writes] == ["a", "b"]


def test_an_unchecked_save_cannot_forge_a_log_line(caplog):
    gateway = NoReadBack({"u": user_content()}, reason="busy\nuser=mallory target=root updated {}")
    with caplog.at_level("INFO", logger="easyadmin"):
        users_core.submit_changes(gateway, [role_change("u", "power")], user="alice")
    warning = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warning) == 1 and "\n" not in warning[0]


def test_a_user_not_found_by_the_read_back_is_still_an_error(caplog):
    # "not found" is an answer, not a check that could not be made.
    gateway = NoReadBack({"u": user_content()}, status=404, reason="User u was not found.")
    with caplog.at_level("INFO", logger="easyadmin"):
        result = users_core.submit_changes(gateway, [role_change("u", "power")], user="alice")
    assert result["results"] == [{"user": "u", "status": "error", "message": "User u was not found."}]
    assert (result["updated"], result["failed"]) == (0, 1)
    assert any("target=u updated" in r.getMessage() for r in caplog.records)


def test_a_role_that_is_there_but_was_not_written_is_reported():
    class AddsOne(FakeGateway):
        def update_user(self, name, postargs):
            super(AddsOne, self).update_user(name, postargs)
            self.users[name]["roles"] = list(self.users[name]["roles"]) + ["admin"]

    gateway = AddsOne({"u": user_content()})
    result = users_core.submit_changes(gateway, [role_change("u", "power")])
    assert result["failed"] == 1
    assert "not expected: admin" in result["results"][0]["message"]


def test_the_audit_line_names_roles_and_fields_but_never_values(caplog):
    gateway = FakeGateway({"u": user_content()})
    with caplog.at_level("INFO", logger="easyadmin"):
        users_core.submit_changes(gateway, [
            role_change("u", "power"), setting("u", "email", "secret@example.com", ""),
            action("u", "force_password_change")], user="alice")
    lines = [r.getMessage() for r in caplog.records]
    assert any("user=alice" in l and "target=u" in l and "power" in l and "email" in l
               for l in lines)
    assert not any("secret@example.com" in l for l in lines)


@pytest.mark.parametrize("field, value", [("tz", "Europe/Lundon"), ("tz", "europe/london"), ("email", "nope")])
def test_a_bad_time_zone_or_email_sent_past_the_page_is_refused_with_400_and_nothing_written(field, value,
                                                                                         monkeypatch):
    """Item 357: the page's check is a convenience; the endpoint refuses the whole save itself."""
    monkeypatch.setattr(users_core, "_TIME_ZONES", [frozenset(("Europe/London",))])
    gateway = FakeGateway({"u": user_content()})
    body = json.dumps({"changes": [role_change("u", "power"), setting("u", field, value, "")]})
    status, payload = users_core.handle_request("POST", body, gateway, user="alice")
    assert status == 400 and "u" in payload["messages"][0]["text"]
    assert gateway.writes == []


def test_nothing_is_written_when_any_change_is_malformed():
    gateway = FakeGateway({"u": user_content()})
    with pytest.raises(core.EasyAdminError):
        users_core.submit_changes(gateway, [role_change("u", "power"), setting("u", "password", "x", "")])
    assert gateway.writes == []


# ----------------------------------------------------------- handle_request

def test_handle_request_get_returns_the_model():
    status, payload = users_core.handle_request("get", None, FakeGateway({"u": user_content()}))
    assert status == 200
    assert [u["name"] for u in payload["users"]] == ["u"]


def test_handle_request_post_applies_changes_from_json_and_from_a_form():
    gateway = FakeGateway({"u": user_content()})
    body = json.dumps({"changes": [role_change("u", "power")]})
    status, payload = users_core.handle_request("POST", body, gateway, user="alice")
    assert status == 200 and payload["updated"] == 1
    gateway = FakeGateway({"u": user_content()})
    form = urllib.parse.urlencode({"changes": json.dumps([role_change("u", "power")])})
    status, payload = users_core.handle_request("POST", form, gateway)
    assert status == 200 and payload["updated"] == 1


def test_handle_request_maps_errors_to_status_and_splunk_style_messages():
    gateway = FakeGateway({"u": user_content()})
    status, payload = users_core.handle_request("POST", json.dumps({"changes": []}), gateway)
    assert status == 400
    assert payload == {"messages": [{"type": "ERROR", "text": "No changes were submitted."}]}
    assert users_core.handle_request("DELETE", None, gateway)[0] == 405

    class Forbidden(FakeGateway):
        def list_users(self):
            raise core.GatewayError("insufficient permission", status=403)

    status, payload = users_core.handle_request("GET", None, Forbidden())
    assert status == 403
    assert payload["messages"][0]["text"] == "insufficient permission"


# ----------------------------------------------------------- request-size cap (item 153)

class TouchNothing(FakeGateway):
    """Any splunkd call fails the test: an oversized body is refused before anything is read."""

    def _no(self, *args, **kwargs):
        raise AssertionError("the gateway was used for a refused request")

    list_users = list_roles = list_apps = current_context = get_user = update_user = _no


def _padded_body(total, change=None):
    """A valid change plus padding, so code with no cap would apply it."""
    head = json.dumps({"changes": [change or role_change("u", "power")], "pad": ""})[:-2]
    return head + "x" * (total - len(head) - 2) + '"}'


USER_REFUSAL = "This save is 17.2 MB, and one save can send at most 16 MB. Save the changes in smaller batches."
USER_REFUSAL_LOG = "user=alice action=save page=users refused: request is 18035507 bytes, over the 16777216 byte limit"


def test_post_over_the_cap_is_refused_before_anything_is_read_or_written():
    body = _padded_body(users_core.MAX_REQUEST_BYTES + 1)
    status, payload = users_core.handle_request("POST", body, TouchNothing({"u": user_content()}))
    assert status == 413
    text = payload["messages"][0]["text"]
    assert "one save can send at most 16 MB" in text and "smaller batches" in text


def test_a_refused_post_writes_nothing():
    gateway = FakeGateway({"u": user_content()})
    status, _payload = users_core.handle_request(
        "POST", _padded_body(users_core.MAX_REQUEST_BYTES + 1), gateway)
    assert status == 413 and gateway.writes == []


def test_the_user_refusal_message_and_log_line_are_exact(caplog):
    body = _padded_body(int(17.2 * 1024 * 1024))
    with caplog.at_level("WARNING", logger="easyadmin"):
        status, payload = users_core.handle_request("POST", body, TouchNothing(), user="alice")
    assert status == 413
    assert payload["messages"][0]["text"] == USER_REFUSAL
    assert [record.getMessage() for record in caplog.records] == [USER_REFUSAL_LOG]


def test_post_exactly_at_the_cap_is_not_refused_for_size():
    head = '{"changes": [], "pad": "'
    body = head + "x" * (users_core.MAX_REQUEST_BYTES - len(head) - 2) + '"}'
    assert core.request_size(body) == users_core.MAX_REQUEST_BYTES
    status, payload = users_core.handle_request("POST", body, FakeGateway())
    assert status == 400 and payload["messages"][0]["text"] == "No changes were submitted."
    assert users_core.handle_request(
        "POST", _padded_body(users_core.MAX_REQUEST_BYTES + 1, role_change("u", "power")),
        FakeGateway())[0] == 413


def test_the_user_cap_is_in_bytes_and_covers_form_bodies():
    over = _padded_body(users_core.MAX_REQUEST_BYTES + 1)
    assert users_core.handle_request("POST", over.encode("utf-8"), TouchNothing())[0] == 413
    form = "changes=" + "x" * users_core.MAX_REQUEST_BYTES
    assert users_core.handle_request("POST", form, TouchNothing())[0] == 413


def test_the_user_page_shares_the_one_request_cap():
    assert users_core.MAX_REQUEST_BYTES == core.MAX_REQUEST_BYTES == 16 * 1024 * 1024


# ------------------------------------------- value length counted as the page counts it (item 163)

def test_a_setting_holds_1023_characters_counted_as_splunk_does():
    """splunkd stores at most 1023 characters in realname, email and tz, counted as characters
    (1023 emoji are stored; 1024 is refused with HTTP 400, observed on 10.6.1). The endpoint
    refuses a longer value for the whole save, before anything is written, and says the length;
    the page counts the same way. Failed before the endpoint had its own 1023 limit."""
    for text in ("\U0001f600" * 1023, "A" * 1023):
        plan = users_core.parse_changes([setting("u", "realname", text, "")], KNOWN)
        assert plan["u"]["settings"]["realname"][0] == text
    for text in ("\U0001f600" * 1024, "A" * 1024):
        refused([setting("u", "realname", text, "")], "is 1024 characters; Splunk stores at most 1023")


@pytest.mark.parametrize("field, value", [
    ("email", "a" * 1012 + "@example.com"),   # 1024: told its length, not that it is no address
    ("tz", "Europe/" + "A" * 1017),           # 1024: likewise, not that it is no zone name
], ids=["email", "tz"])
def test_an_email_or_time_zone_over_1023_characters_is_refused_for_its_length(field, value):
    assert len(value) == 1024
    refused([setting("u", field, value, "")], "is 1024 characters; Splunk stores at most 1023")
    # One character shorter is judged on its format, as before.
    shorter = value[:-1] if field == "tz" else value[1:]
    try:
        users_core.parse_changes([setting("u", field, shorter, "")], KNOWN)
    except core.EasyAdminError as error:
        assert "characters" not in str(error)


# ---------------------------------------------------------------- effective access (item 184)

import time  # noqa: E402

from easyadmin_access_cases import CASES, roles_by_name  # noqa: E402


def merged(case):
    names, contents, own_default = CASES[case]
    return users_core.effective_access(names, roles_by_name(contents), own_default)


def names_of(items):
    return [item["name"] for item in items]


def source(role, via=None):
    return {"role": role, "via": via}


def test_role_access_keeps_own_values_and_ignores_every_imported_field():
    access = users_core.role_access({
        "srchTimeEarliest": 3600, "imported_srchTimeEarliest": -1, "imported_capabilities": ["x"],
        "imported_srchIndexesAllowed": ["main"], "srchFilter": "f", "imported_srchFilter": "g"})
    assert access["srchTimeEarliest"] == 3600
    assert access["capabilities"] == [] and access["srchIndexesAllowed"] == []
    assert access["srchFilter"] == "f"


def test_role_access_normalises_lists_numbers_and_text():
    access = users_core.role_access({
        "capabilities": "search", "srchIndexesAllowed": ["b", "a", "a"], "srchIndexesDefault": None,
        "srchJobsQuota": "3", "rtSrchJobsQuota": 6, "srchTimeWin": "-1", "srchTimeEarliest": None,
        "srchDiskQuota": "lots", "cumulativeSrchJobsQuota": True, "cumulativeRTSrchJobsQuota": 2.0,
        "defaultApp": None})
    assert access["capabilities"] == ["search"]
    assert access["srchIndexesAllowed"] == ["a", "b"] and access["srchIndexesDefault"] == []
    assert (access["srchJobsQuota"], access["rtSrchJobsQuota"], access["srchTimeWin"]) == (3, 6, -1)
    assert access["srchTimeEarliest"] is None and access["srchDiskQuota"] is None
    assert access["cumulativeSrchJobsQuota"] is None and access["cumulativeRTSrchJobsQuota"] == 2
    assert access["defaultApp"] == "" and access["srchFilter"] == ""


def test_role_access_bounds_a_huge_number():
    assert users_core.role_access({"srchJobsQuota": "9" * 40})["srchJobsQuota"] is None
    assert users_core.role_access({"srchJobsQuota": 10 ** 20})["srchJobsQuota"] is None


def test_the_model_sends_each_roles_access_and_the_limit_labels():
    model = users_core.build_model(
        [], [{"name": "analyst", "content": {"capabilities": ["search"], "srchJobsQuota": "3",
                                             "imported_roles": "user"}}], [], {})
    (role,) = model["roles"]
    assert role["imported_roles"] == ["user"]
    assert role["access"]["capabilities"] == ["search"] and role["access"]["srchJobsQuota"] == 3
    labels = dict((name, label) for tab in core.SETTINGS_TABS for name, label, _kind in tab["fields"])
    assert [(l["name"], l["label"]) for l in model["limits"]] == [
        (l["name"], labels[l["name"]]) for l in model["limits"]]
    assert [l["name"] for l in model["limits"] if l["combined"]] == [
        "srchJobsQuota", "rtSrchJobsQuota", "srchTimeWin", "srchTimeEarliest"]
    assert [l["name"] for l in model["limits"] if not l["combined"]] == [
        "srchDiskQuota", "cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota"]


def test_filters_are_or_ed_and_a_role_without_one_adds_nothing():
    both = merged("filters-are-or-ed")["filters"]
    assert [(f["filter"], f["source"]) for f in both] == [
        ("sourcetype=x", source("a")), ("sourcetype=y", source("b"))]
    only = merged("a-role-without-a-filter-adds-nothing")["filters"]
    assert [f["filter"] for f in only] == ["sourcetype=x"]
    assert merged("no-filter-anywhere")["filters"] == []
    assert merged("a-blank-filter-is-none")["filters"] == []


def test_an_imported_filter_is_included_with_the_role_it_comes_through():
    filters = merged("an-imported-filter-counts")["filters"]
    assert [(f["filter"], f["source"]) for f in filters] == [
        ("sourcetype=x", source("a", "b")), ("sourcetype=y", source("b"))]


def test_lists_are_unioned_and_every_source_is_named():
    got = merged("lists-are-unioned-with-every-source")
    allowed = dict((e["name"], e["sources"]) for e in got["indexes_allowed"])
    assert names_of(got["indexes_allowed"]) == ["*", "_internal", "main"]
    assert allowed["main"] == [source("a"), source("b")]
    assert allowed["*"] == [source("c", "b")]
    assert got["indexes_default"] == [{"name": "main", "sources": [source("a")]}]
    caps = dict((e["name"], e["sources"]) for e in got["capabilities"])
    assert list(caps) == ["edit_user", "rest_properties_get", "search"]
    assert caps["search"] == [source("a"), source("b")]
    assert caps["edit_user"] == [source("c", "b")]


def test_roles_are_listed_held_first_then_reached_through_imports():
    got = merged("an-imported-list-names-the-role-it-comes-through")
    assert got["roles"] == [{"name": "a", "via": None}, {"name": "b", "via": "a"},
                            {"name": "c", "via": "a"}]
    caps = dict((e["name"], e["sources"]) for e in got["capabilities"])
    assert caps == {"x": [source("b", "a")], "y": [source("c", "a")]}


def test_a_role_that_is_held_and_imported_counts_as_held():
    got = merged("a-role-held-and-imported-is-held")
    assert got["roles"] == [{"name": "a", "via": None}, {"name": "b", "via": None}]


def test_repeats_and_empty_entries_appear_once():
    got = merged("a-lone-string-and-duplicates")
    assert got["capabilities"] == [{"name": "x", "sources": [source("a")]}]
    assert names_of(got["indexes_allowed"]) == ["main"]


def test_disallowed_removes_an_exact_name_even_when_another_role_allows_it():
    got = merged("disallowed-removes-an-exact-name")
    assert got["blocked"] == [{"name": "_audit", "by": ["b"]}]
    assert names_of(got["indexes_disallowed"]) == ["_audit"]


def test_an_underscore_wildcard_blocks_internal_indexes_and_a_star_does_not():
    got = merged("an-underscore-wildcard-blocks-internal-indexes")
    assert got["blocked"] == [{"name": "_audit", "by": ["b"]}, {"name": "_internal", "by": ["b"]}]
    assert merged("a-star-does-not-block-internal-indexes")["blocked"] == [
        {"name": "main", "by": ["b"]}]


def test_a_wildcard_entry_is_blocked_only_by_the_same_entry():
    # "ma*" is only partly covered by "*": the page cannot list concrete indexes, so it says nothing.
    got = merged("a-wildcard-is-blocked-only-by-itself")
    assert got["blocked"] == [{"name": "*", "by": ["b"]}]


def test_quotas_take_the_highest_and_name_the_role():
    limits = merged("quotas-take-the-highest")["limits"]
    assert limits["srchJobsQuota"] == {"value": 3, "source": source("b"), "no_limit": False}
    assert limits["rtSrchJobsQuota"] == {"value": 2, "source": source("b"), "no_limit": False}


def test_a_tie_goes_to_the_role_first_by_name():
    assert merged("a-tie-goes-to-the-role-first-by-name")["limits"]["srchJobsQuota"]["source"] == \
        source("a")


def test_zero_is_no_limit_and_wins_even_on_an_imported_role():
    limits = merged("zero-is-no-limit-and-wins")["limits"]
    assert limits["srchJobsQuota"] == {"value": 0, "source": source("b"), "no_limit": True}
    assert limits["srchTimeWin"]["no_limit"] is True
    assert merged("zero-on-an-imported-role-wins")["limits"]["srchTimeEarliest"] == {
        "value": 0, "source": source("b", "a"), "no_limit": True}


def test_minus_one_is_ignored_and_all_minus_one_is_unset():
    limits = merged("minus-one-is-ignored")["limits"]
    assert limits["srchTimeWin"] == {"value": 60, "source": source("a"), "no_limit": False}
    assert limits["srchTimeEarliest"] == {"value": None, "source": None, "no_limit": False}
    assert merged("all-minus-one-is-unset")["limits"]["srchTimeWin"]["value"] is None


def test_an_imported_limit_counts_though_the_imported_field_says_otherwise():
    # splunkd reported imported_srchTimeEarliest = -1 for a role whose user was held to 3600.
    limit = merged("imported-limits-count-and-imported-fields-are-ignored")["limits"]["srchTimeEarliest"]
    assert limit == {"value": 3600, "source": source("b", "a"), "no_limit": False}


def test_a_non_numeric_limit_counts_as_unset():
    got = merged("a-non-numeric-limit-is-unset")
    assert got["limits"]["srchJobsQuota"]["value"] is None
    assert got["limits"]["srchTimeWin"]["value"] is None
    assert got["per_role"]["srchDiskQuota"] == []


def test_the_limits_nobody_observed_are_listed_per_role_and_not_combined():
    got = merged("per-role-limits-are-listed-not-combined")
    assert got["per_role"]["srchDiskQuota"] == [
        {"role": "a", "via": None, "value": 100}, {"role": "b", "via": None, "value": 500},
        {"role": "c", "via": "a", "value": 20}]
    assert got["per_role"]["cumulativeSrchJobsQuota"] == [{"role": "a", "via": None, "value": 5}]
    assert got["per_role"]["cumulativeRTSrchJobsQuota"] == [{"role": "b", "via": None, "value": 0}]
    assert "srchDiskQuota" not in got["limits"]


def test_default_app_follows_the_observed_rule():
    assert merged("default-app-is-the-users-own-first")["default_app"] == {
        "value": "mine", "source": None, "kind": "user"}
    assert merged("default-app-is-the-first-held-role-by-name")["default_app"] == {
        "value": "search", "source": "fa", "kind": "role"}
    assert merged("default-app-skips-an-empty-role")["default_app"]["source"] == "fa"
    assert merged("default-app-is-not-inherited")["default_app"] == {
        "value": "launcher", "source": None, "kind": "system"}
    assert merged("default-app-falls-back-to-the-system")["default_app"]["kind"] == "system"


def test_a_role_the_model_does_not_hold_is_listed_and_adds_nothing():
    got = merged("an-unknown-role-is-listed-not-fatal")
    assert got["unknown_roles"] == ["gone", "hidden"]
    assert got["roles"] == [{"name": "a", "via": None}]
    assert names_of(got["capabilities"]) == ["x"]


def test_an_import_cycle_ends():
    got = merged("a-cycle-ends")
    assert got["roles"] == [{"name": "a", "via": None}, {"name": "b", "via": "a"}]
    assert names_of(got["capabilities"]) == ["x", "y"]


def test_a_user_with_no_roles_gets_empty_sections():
    got = merged("no-roles")
    assert got["roles"] == [] and got["capabilities"] == [] and got["filters"] == []
    assert got["limits"]["srchJobsQuota"]["value"] is None
    assert got["default_app"]["kind"] == "system"


def test_markup_and_object_key_names_are_just_text():
    assert merged("markup-is-just-text")["filters"][0]["filter"] == "<b>x</b>"
    got = merged("names-that-are-object-keys")
    assert names_of(got["capabilities"]) == ["__proto__", "constructor", "valueOf"]
    assert [r["name"] for r in got["roles"]] == ["__proto__", "constructor", "toString"]


def test_the_result_is_plain_json():
    for name in CASES:
        assert json.loads(json.dumps(merged(name))) == json.loads(json.dumps(merged(name)))


def test_fifty_roles_of_two_hundred_capabilities_merge_quickly():
    contents = dict(("role%03d" % i, {"capabilities": ["cap%d" % n for n in range(200)],
                                      "srchIndexesAllowed": ["idx%d" % n for n in range(50)],
                                      "srchJobsQuota": i, "imported_roles": ["role%03d" % (i + 1)]})
                    for i in range(500))
    lookup = roles_by_name(contents)
    # CPU time, not the clock: a busy host that keeps the test waiting for a core is not a slow merge.
    began = time.process_time()
    got = users_core.effective_access(["role%03d" % i for i in range(0, 500, 10)], lookup)
    assert time.process_time() - began < 1.0
    assert len(got["capabilities"]) == 200 and len(got["roles"]) == 500


# ------------------------------------------------------------ last sign-in
#
# What splunkd reports for last_successful_login was observed on 10.6.1.1 (item 183): the key is
# absent for a native user who never signed in, 0 after only a failed sign-in, epoch seconds after a
# sign-in (an int in JSON, a string through "| rest"). SAML, LDAP and 9.3 were not observable.

NOW = 1797260000
DAY = 86400


def login_model(users, now=NOW):
    return users_core.build_model(
        [{"name": n, "content": c} for n, c in users.items()], [], [], {}, now=now)


def test_a_sign_in_time_gives_the_epoch_status_and_whole_days_on_the_servers_clock():
    m = login_model({"a": user_content(last_successful_login=NOW - 40 * DAY - 1),
                     "b": user_content(last_successful_login=NOW - 40 * DAY + 1)})
    assert row(m, "a")["last_login"] == NOW - 40 * DAY - 1
    assert row(m, "a")["last_login_status"] == "signed_in"
    assert row(m, "a")["last_login_days"] == 40
    assert row(m, "b")["last_login_days"] == 39
    assert m["server_time"] == NOW


def test_a_sign_in_time_sent_as_text_by_rest_reads_the_same():
    m = login_model({"a": user_content(last_successful_login=str(NOW - 5 * DAY))})
    assert row(m, "a")["last_login"] == NOW - 5 * DAY
    assert row(m, "a")["last_login_status"] == "signed_in"
    assert row(m, "a")["last_login_days"] == 5


def test_a_native_user_with_no_key_or_zero_has_never_signed_in():
    m = login_model({"seen": user_content(last_successful_login=NOW),
                     "absent": user_content(), "zero": user_content(last_successful_login=0),
                     "zero_text": user_content(last_successful_login="0")})
    for name in ("absent", "zero", "zero_text"):
        assert row(m, name)["last_login"] is None
        assert row(m, name)["last_login_status"] == "never"
        assert row(m, name)["last_login_days"] is None


def test_a_user_who_does_not_sign_in_natively_is_never_called_never():
    m = login_model({"seen": user_content(last_successful_login=NOW),
                     "saml_absent": user_content(type="SAML"),
                     "ldap_zero": user_content(type="LDAP", last_successful_login=0),
                     "saml_seen": user_content(type="SAML", last_successful_login=NOW - DAY)})
    assert row(m, "saml_absent")["last_login_status"] == "not_reported"
    assert row(m, "ldap_zero")["last_login_status"] == "not_reported"
    assert row(m, "saml_seen")["last_login_status"] == "signed_in"
    assert row(m, "saml_seen")["last_login_days"] == 1


@pytest.mark.parametrize("value", ["abc", -5, True, 1.5, 253402300800, "", "1e3", [1], {"a": 1}])
def test_a_malformed_sign_in_time_is_not_reported_and_never_raises(value):
    m = login_model({"seen": user_content(last_successful_login=NOW),
                     "u": user_content(last_successful_login=value)})
    assert row(m, "u")["last_login"] is None
    assert row(m, "u")["last_login_status"] == "not_reported"
    assert row(m, "u")["last_login_days"] is None


def test_the_latest_time_a_page_can_draw_is_still_a_sign_in():
    m = login_model({"u": user_content(last_successful_login=253402300799)})
    assert row(m, "u")["last_login_status"] == "signed_in"


def test_when_no_user_carries_the_key_nobody_is_called_never():
    m = login_model({"a": user_content(), "b": user_content()})
    assert m["last_login_reported"] is False
    assert [u["last_login_status"] for u in m["users"]] == ["not_reported", "not_reported"]
    # One user with a 0 is enough to say Splunk reports the field.
    m = login_model({"a": user_content(), "b": user_content(last_successful_login=0)})
    assert m["last_login_reported"] is True
    assert row(m, "a")["last_login_status"] == "never"


def test_a_sign_in_in_the_future_is_zero_days_ago():
    m = login_model({"u": user_content(last_successful_login=NOW + 3 * DAY)})
    assert row(m, "u")["last_login_days"] == 0


def test_the_model_uses_the_clock_when_no_time_is_given():
    m = users_core.build_model([], [], [], {})
    assert abs(m["server_time"] - __import__("time").time()) < 5


def test_the_sign_in_time_is_never_written_back(monkeypatch):
    # Characterisation: passes before and after the feature.
    gateway = FakeGateway({"u": user_content(last_successful_login=NOW)})
    result = users_core.submit_changes(gateway, [setting("u", "email", "u@example.com", "")])
    assert gateway.writes == [("u", {"email": "u@example.com"})]
    assert result["updated"] == 1
    with pytest.raises(core.EasyAdminError, match="is not a user attribute this app edits"):
        users_core.parse_changes([setting("u", "last_successful_login", "1", "")], {"user"})


# ------------------------------------------- settings Splunk does not report

def withheld_content(**extra):
    """Another user's record as an account without admin_all_objects was given it (10.6.1): no time
    zone, default app, override flag or source role, whatever the user has set."""
    content = user_content(**extra)
    for key in ("tz", "defaultApp", "defaultAppIsUserOverride", "defaultAppSourceRole"):
        del content[key]
    return content


def test_a_time_zone_and_default_app_splunk_does_not_report_are_null_and_an_empty_one_is_not():
    m = model({"own": user_content(tz="", defaultApp="search", defaultAppIsUserOverride=True),
               "unset": user_content(), "hidden": withheld_content()})
    assert (row(m, "hidden")["tz"], row(m, "hidden")["defaultApp"]) == (None, None)
    assert (row(m, "hidden")["defaultAppEffective"], row(m, "hidden")["defaultAppSource"]) == ("", "")
    assert (row(m, "unset")["tz"], row(m, "unset")["defaultApp"]) == ("", "")
    assert (row(m, "own")["tz"], row(m, "own")["defaultApp"]) == ("", "search")


@pytest.mark.parametrize("sent", [("tz",), ("defaultApp",), ("defaultAppIsUserOverride",),
                                  ("defaultApp", "defaultAppIsUserOverride")],
                         ids=["only-tz", "only-default-app", "only-the-flag", "no-time-zone"])
def test_one_missing_key_does_not_make_a_setting_unreported(sent):
    # The three go together when Splunk withholds them; a version that merely leaves out an unset
    # time zone must not lock the fields for a full admin.
    content = withheld_content()
    values = {"tz": "", "defaultApp": "launcher", "defaultAppIsUserOverride": False}
    content.update((key, values[key]) for key in sent)
    m = model({"u": content})
    assert (row(m, "u")["tz"], row(m, "u")["defaultApp"]) == ("", "")


@pytest.mark.parametrize("field", ["tz", "defaultApp"])
def test_a_change_may_be_based_on_a_setting_that_was_not_reported(field):
    plan = users_core.parse_changes([setting("u", field, "", None)], KNOWN)
    assert plan["u"]["settings"][field] == ("", None)


@pytest.mark.parametrize("field", ["realname", "email"])
def test_only_the_time_zone_and_default_app_can_have_been_unreported(field):
    refused([setting("u", field, "", None)], "previous")


@pytest.mark.parametrize("field", ["tz", "defaultApp"])
def test_leaving_previous_out_is_not_saying_the_setting_was_unreported(field):
    refused([{"user": "u", "field": field, "value": ""}], "previous")


@pytest.mark.parametrize("field,now", [("tz", ""), ("tz", "Europe/London"), ("defaultApp", ""),
                                       ("defaultApp", "search")])
def test_a_change_based_on_unreported_is_refused_once_splunk_reports_the_setting(field, now):
    extra = {field: now, "defaultAppIsUserOverride": bool(field == "defaultApp" and now)}
    gateway = FakeGateway({"u": user_content(**extra), "v": user_content()})
    result = users_core.submit_changes(gateway, [
        setting("u", field, "UTC" if field == "tz" else "launcher", None), setting("u", "realname", "Una", ""),
        setting("v", "realname", "Vee", "")])
    assert gateway.writes == [("v", {"realname": "Vee"})]
    assert result["results"][0] == {"user": "u", "status": "error", "message":
                                    "Changed elsewhere since the page loaded: %s. Reload and try again." % field}


@pytest.mark.parametrize("fields,words", [
    (("tz",), "time zone"), (("defaultApp",), "default app"), (("defaultApp", "tz"), "default app and time zone")])
def test_a_change_based_on_a_value_splunk_no_longer_reports_saves_nothing_for_that_user(fields, words):
    gateway = FakeGateway({"u": withheld_content(), "v": user_content()})
    # "" is what the page loaded for an unset setting: without the refusal Splunk's own error answers.
    changes = [setting("u", field, "UTC" if field == "tz" else "search", "") for field in fields]
    result = users_core.submit_changes(gateway, changes + [
        role_change("u", "power"), setting("u", "realname", "Una", ""), setting("v", "realname", "Vee", "")])
    assert gateway.writes == [("v", {"realname": "Vee"})]
    assert result["results"][0] == {
        "user": "u", "status": "error", "message":
        "Nothing was saved for this user: Splunk no longer reports their %s to your account." % words}
    assert (result["updated"], result["failed"]) == (1, 1)


@pytest.mark.parametrize("field,value", [("tz", "UTC"), ("tz", ""), ("defaultApp", "search"),
                                         ("defaultApp", "")])
def test_a_change_based_on_unreported_goes_to_splunk_while_it_is_still_unreported(field, value):
    # There is nothing to compare with, so it is never "unchanged", an empty value included.
    gateway = FakeGateway({"u": withheld_content()})
    result = users_core.submit_changes(gateway, [setting("u", field, value, None),
                                                 setting("u", "realname", "Una", "")])
    assert gateway.writes == [("u", {field: value, "realname": "Una"})]
    assert (result["updated"], result["unchanged"]) == (1, 0)


def test_splunks_refusal_of_an_unreported_setting_is_the_users_result():
    class NoSuchArgument(FakeGateway):
        def update_user(self, name, postargs):
            raise core.GatewayError('Argument "tz" is not supported by this handler.', status=400)

    result = users_core.submit_changes(NoSuchArgument({"u": withheld_content()}),
                                       [setting("u", "tz", "UTC", None)])
    assert result["results"][0]["message"] == 'Argument "tz" is not supported by this handler.'
    assert result["failed"] == 1
