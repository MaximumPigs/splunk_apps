"""Live tests for easyadmin's user management endpoint on a real Splunk instance.

The unit suite proves the model and the write rules against a fake gateway;
these prove the handler's real calls to splunkd read and write users
correctly, and pin the splunkd behaviour the design rests on (observed on
10.6.1, see the README): an unknown role is dropped silently, ``locked-out=0``
unlocks, ``force-change-pass`` is write-only.

Writes only ever touch throwaway users and roles created through the
``sandbox`` fixture, never the owner's accounts; the environment guard checks
that every other user and role is exactly as it was.
"""

import json
import urllib.parse

import pytest

from splk.rest import SplunkError

ENDPOINT = "/services/easyadmin/users"
LOCKOUT_ATTEMPTS = 10  # splunkd locked an account after 8 bad sign-ins when observed


def _grant(user, role, on=True):
    return {"user": user, "field": "roles", "item": role, "grant": on}


def _setting(user, field, value, previous):
    return {"user": user, "field": field, "value": value, "previous": previous}


def _action(user, name):
    return {"user": user, "action": name}


def _submit(client, changes):
    # Form-encoded with the list as JSON in one field: one of the two body
    # shapes the endpoint accepts (the page sends JSON).
    return client.request("POST", ENDPOINT, {"changes": json.dumps(changes)})


def _model(client):
    return client.request("GET", ENDPOINT)


def _row(document, name):
    return next(u for u in document["users"] if u["name"] == name)


def _content(splunk, user):
    path = "/services/authentication/users/%s" % urllib.parse.quote(user, safe="")
    return splunk.request("GET", path)["entry"][0]["content"]


def _roles(splunk, user):
    value = _content(splunk, user).get("roles")
    return set(value) if isinstance(value, list) else {value} if value else set()


@pytest.fixture
def role_a(sandbox):
    return sandbox.create_role(label="easyadmin_ua", imported_roles="user")


@pytest.fixture
def target_user(sandbox):
    name, password = sandbox.create_user(roles=["user"], label="easyadmin_u")
    return name, password


def test_model_lists_a_sandbox_user_with_its_roles(splunk, target_user):
    name, _password = target_user
    document = _model(splunk)
    row = _row(document, name)
    assert row["roles"] == ["user"]
    assert row["type"] == "Splunk"
    assert row["editable"] is True and row["reason"] is None
    assert row["locked_out"] is False
    assert document["can_edit"] is True
    assert "user" in [r["name"] for r in document["roles"]]
    assert document["apps"], "the page needs the app list for the default app choice"
    assert document["user_name"] == splunk.request(
        "GET", "/services/authentication/current-context")["entry"][0]["content"]["username"]


def test_grant_and_revoke_in_one_submit_read_back_as_a_set(splunk, target_user, role_a):
    name, _password = target_user
    summary = _submit(splunk, [_grant(name, role_a), _grant(name, "user", on=False)])
    assert summary["updated"] == 1 and summary["failed"] == 0
    assert _roles(splunk, name) == {role_a}
    assert _row(_model(splunk), name)["roles"] == [role_a]


def test_an_unknown_role_is_refused_and_the_user_is_unchanged(splunk, target_user):
    """splunkd drops an unknown role silently with a 200; the endpoint must not."""
    name, _password = target_user
    with pytest.raises(SplunkError) as error:
        _submit(splunk, [_grant(name, "splktest_no_such_role")])
    assert error.value.status == 400
    assert _roles(splunk, name) == {"user"}


def test_removing_the_last_role_is_an_error_and_changes_nothing(splunk, target_user):
    name, _password = target_user
    summary = _submit(splunk, [_grant(name, "user", on=False)])
    assert summary["failed"] == 1 and summary["updated"] == 0
    assert "at least one role" in summary["results"][0]["message"]
    assert _roles(splunk, name) == {"user"}


def test_settings_round_trip_and_default_app_can_be_reset(splunk, target_user):
    name, _password = target_user
    before = _row(_model(splunk), name)
    summary = _submit(splunk, [
        _setting(name, "realname", "Test Person", before["realname"]),
        _setting(name, "email", "person@example.com", before["email"]),
        _setting(name, "tz", "Australia/Sydney", before["tz"]),
        _setting(name, "defaultApp", "search", before["defaultApp"]),
    ])
    assert summary["updated"] == 1, summary
    content = _content(splunk, name)
    assert content["realname"] == "Test Person"
    assert content["email"] == "person@example.com"
    assert content["tz"] == "Australia/Sydney"
    assert content["defaultApp"] == "search"
    assert content["defaultAppIsUserOverride"] is True
    row = _row(_model(splunk), name)
    assert (row["realname"], row["email"], row["tz"], row["defaultApp"]) == (
        "Test Person", "person@example.com", "Australia/Sydney", "search")

    # An empty default app hands the choice back to the roles.
    summary = _submit(splunk, [_setting(name, "defaultApp", "", "search")])
    assert summary["updated"] == 1, summary
    content = _content(splunk, name)
    assert content["defaultAppIsUserOverride"] is False
    assert _row(_model(splunk), name)["defaultApp"] == ""


def test_a_missing_default_app_is_a_per_user_error_with_splunkds_text(splunk, target_user):
    name, _password = target_user
    summary = _submit(splunk, [_setting(name, "defaultApp", "splktest_no_such_app", "")])
    assert summary["failed"] == 1
    assert "does not exist" in summary["results"][0]["message"]


def test_a_stale_previous_value_is_refused(splunk, target_user):
    name, _password = target_user
    summary = _submit(splunk, [_setting(name, "realname", "New", "what the page thought")])
    assert summary["failed"] == 1
    assert "Changed elsewhere" in summary["results"][0]["message"]
    assert _content(splunk, name).get("realname") in (None, "")


def test_an_unknown_field_is_refused_before_splunkd(splunk, target_user):
    name, _password = target_user
    for field in ("password", "theme", "force-change-pass"):
        with pytest.raises(SplunkError) as error:
            _submit(splunk, [_setting(name, field, "x", "")])
        assert error.value.status == 400, field


def test_a_bad_time_zone_and_email_are_refused(splunk, target_user):
    name, _password = target_user
    for field, value in (("tz", "Not/AZone"), ("email", "not an email")):
        with pytest.raises(SplunkError) as error:
            _submit(splunk, [_setting(name, field, value, "")])
        assert error.value.status == 400, field


def test_a_value_splunk_cannot_store_is_refused_before_anything_is_written(splunk, target_user, role_a):
    """splunkd stores at most 1023 characters in realname, email and tz, counted as characters
    (item 163). The endpoint refuses a longer one for the whole save, with the length in the
    message, so a role granted in the same save is not written either; 1023 emoji are stored."""
    name, _password = target_user
    with pytest.raises(SplunkError) as error:
        _submit(splunk, [_grant(name, role_a), _setting(name, "realname", "A" * 1024, "")])
    assert error.value.status == 400
    assert "is 1024 characters; Splunk stores at most 1023" in str(error.value)
    assert _roles(splunk, name) == {"user"}
    assert _content(splunk, name).get("realname") in (None, "")
    # The most Splunk stores, counted as characters: 1023 emoji are 2046 UTF-16 units.
    longest = "\U0001f600" * 1023
    assert _submit(splunk, [_setting(name, "realname", longest, "")])["updated"] == 1
    assert _content(splunk, name)["realname"] == longest
    assert _row(_model(splunk), name)["realname"] == longest


def _lock_out(splunk, name):
    for _attempt in range(LOCKOUT_ATTEMPTS):
        try:
            splunk.as_user(name, "definitely-wrong-password")
        except SplunkError:
            pass
        if _content(splunk, name).get("locked-out") is True:
            return
    pytest.fail("%s was not locked out after %d bad sign-ins" % (name, LOCKOUT_ATTEMPTS))


def test_unlock_lets_the_user_sign_in_again(splunk, target_user):
    name, password = target_user
    _lock_out(splunk, name)
    assert _row(_model(splunk), name)["locked_out"] is True
    with pytest.raises(SplunkError):
        splunk.as_user(name, password)  # locked: even the right password is refused

    summary = _submit(splunk, [_action(name, "unlock")])
    assert summary["updated"] == 1, summary
    assert _row(_model(splunk), name)["locked_out"] is False
    splunk.as_user(name, password)  # raises when the sign-in is still refused


def test_unlock_on_an_account_that_is_not_locked_is_unchanged(splunk, target_user):
    name, _password = target_user
    summary = _submit(splunk, [_action(name, "unlock")])
    assert summary["unchanged"] == 1 and summary["updated"] == 0


def test_force_password_change_makes_the_next_sign_in_ask_for_a_new_password(splunk, target_user):
    name, password = target_user
    summary = _submit(splunk, [_action(name, "force_password_change")])
    assert summary["updated"] == 1, summary
    # splunkd reports nothing about it in the user's fields (observed), so the
    # model cannot show it; what is observable is the sign-in being refused.
    assert "force-change-pass" not in _content(splunk, name)
    with pytest.raises(SplunkError) as error:
        splunk.as_user(name, password)
    assert error.value.status == 401
    assert "change your password" in str(error.value)


def test_a_non_admin_editor_sees_and_grants_only_what_it_may(splunk, sandbox, target_user):
    """Observed on 10.6.1: edit_user without more lists only the roles (and users) the
    editor may grant, so a role it cannot grant is refused by the app as unknown, and
    splunkd itself refuses it too when asked directly."""
    name, _password = target_user
    editor_role = sandbox.create_role(label="easyadmin_ue", imported_roles="user",
                                      capabilities="edit_user")
    editor, editor_password = sandbox.create_user(roles=[editor_role], label="easyadmin_ue")
    client = splunk.as_user(editor, editor_password)
    document = _model(client)
    assert document["can_edit"] is True
    assert "admin" not in [r["name"] for r in document["roles"]]
    assert name in [u["name"] for u in document["users"]]
    assert "admin" not in [u["name"] for u in document["users"]]

    with pytest.raises(SplunkError) as error:
        _submit(client, [_grant(name, "admin")])
    assert error.value.status == 400
    path = "/services/authentication/users/%s" % urllib.parse.quote(name, safe="")
    with pytest.raises(SplunkError) as direct:
        client.request("POST", path, {"roles": ["user", "admin"]})
    assert direct.value.status == 403 and "not grantable" in str(direct.value)
    assert _roles(splunk, name) == {"user"}

    # What it may do still works.
    summary = _submit(client, [_setting(name, "realname", "Edited", "")])
    assert summary["updated"] == 1, summary
    assert _content(splunk, name)["realname"] == "Edited"


def test_a_user_without_edit_user_sees_only_themself_read_only(splunk, sandbox):
    plain, plain_password = sandbox.create_user(roles=["user"], label="easyadmin_pl")
    client = splunk.as_user(plain, plain_password)
    document = _model(client)
    assert document["can_edit"] is False
    assert [u["name"] for u in document["users"]] == [plain]
    assert document["user_name"] == plain


def test_a_user_without_edit_user_cannot_write_anything_through_the_endpoint(splunk, sandbox, target_user):
    """The endpoint adds no privilege: splunkd refuses every write made with a plain user's session."""
    name, _password = target_user
    plain, plain_password = sandbox.create_user(roles=["user"], label="easyadmin_pl")
    client = splunk.as_user(plain, plain_password)
    attempts = [
        [_grant(plain, "admin")],                       # escalate itself
        [_grant(name, "admin")],                        # escalate another user
        [_setting(name, "realname", "Hijacked", "")],
        [_action(name, "force_password_change")],
    ]
    for changes in attempts:
        try:
            summary = _submit(client, changes)
        except SplunkError as error:
            assert error.status in (400, 403, 404), (changes, error)
            continue
        assert summary["updated"] == 0 and summary["failed"] == 1, (changes, summary)
        assert summary["results"][0]["status"] == "error"
    assert _roles(splunk, plain) == {"user"}
    assert _roles(splunk, name) == {"user"}
    assert _content(splunk, name).get("realname") in (None, "")
    # And force_password_change did not take: the target still signs in.
    splunk.as_user(name, _password)


# One save may carry at most 16 MB; the unit suite proves the check, these prove the deployed
# handler enforces it for the caller's own session, before it reads or writes anything.
CAP = 16 * 1024 * 1024


def _oversized(change):
    return {"changes": [change], "pad": "x" * (CAP + 1024)}


def test_a_plain_user_cannot_make_the_handler_take_an_oversized_body(splunk, sandbox, target_user, role_a):
    """The endpoint has no capability line, so any signed-in user reaches it: the size is refused for them too."""
    name, _password = target_user
    plain, plain_password = sandbox.create_user(roles=["user"], label="easyadmin_pl")
    client = splunk.as_user(plain, plain_password)
    with pytest.raises(SplunkError) as error:
        client.request("POST", ENDPOINT, json_body=_oversized(_grant(name, role_a)))
    assert error.value.status == 413
    assert "one save can send at most 16 MB" in str(error.value)
    assert _roles(splunk, name) == {"user"}


def test_an_oversized_save_is_refused_and_changes_nothing(splunk, target_user, role_a):
    name, _password = target_user
    with pytest.raises(SplunkError) as error:
        splunk.request("POST", ENDPOINT, json_body=_oversized(_grant(name, role_a)))
    assert error.value.status == 413
    assert "smaller batches" in str(error.value)
    assert _roles(splunk, name) == {"user"}
    # The same change in a body that fits is applied: the refusal was about size only.
    assert _submit(splunk, [_grant(name, role_a)])["updated"] == 1
    assert _roles(splunk, name) == {"user", role_a}
