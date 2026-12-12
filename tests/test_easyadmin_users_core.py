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
    assert row(m, "u")["inherited"] == {"power": "Inherited through admin",
                                        "user": "Inherited through admin"}
    # A role the user holds directly is not shown as inherited.
    m = model({"u": user_content(roles=["admin", "user"])}, roles=roles)
    assert row(m, "u")["inherited"] == {"power": "Inherited through admin"}


def test_model_lists_apps_fields_and_the_caller():
    m = model({"u": user_content()}, apps=["search", "Alpha"], username="alice")
    assert m["apps"] == ["Alpha", "search"]
    assert m["user_name"] == "alice"
    assert [f["name"] for f in m["fields"]] == ["realname", "email", "tz", "defaultApp"]


def test_each_text_field_tells_the_page_how_long_it_may_be():
    """Item 163: the page refuses an over-long value as it is typed, at the length sent here."""
    limits = dict((f["name"], f.get("max_length")) for f in model({})["fields"])
    assert limits == {"realname": 1023, "email": 1023, "tz": 1023, "defaultApp": None}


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


@pytest.mark.parametrize("name", [".", "..", "a\nb"])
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


def test_a_write_that_lands_but_cannot_be_read_back_is_still_audited(caplog):
    class NoReadBack(FakeGateway):
        def get_user(self, name):
            if self.writes:
                raise core.GatewayError("read failed", status=500)
            return super(NoReadBack, self).get_user(name)

    gateway = NoReadBack({"u": user_content()})
    with caplog.at_level("INFO", logger="easyadmin"):
        result = users_core.submit_changes(gateway, [role_change("u", "power")], user="alice")
    assert result["failed"] == 1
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
USER_REFUSAL_LOG = "user=alice action=save refused: request is 18035507 bytes, over the 16777216 byte limit"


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
