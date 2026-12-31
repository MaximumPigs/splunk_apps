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


def test_a_users_inherited_roles_name_the_role_that_imports_them(splunk, sandbox):
    """A held role is named as a role; one further up with the held role it comes through, and the count."""
    # splunkd keeps imports in name order, and the label is the start of a sandbox role's name.
    top = sandbox.create_role(label="easyadmin_eut", srchIndexesAllowed="main")
    middle = sandbox.create_role(label="easyadmin_eum", imported_roles=top)
    side = sandbox.create_role(label="easyadmin_eus", imported_roles=top)
    first = sandbox.create_role(label="easyadmin_euha", imported_roles=middle)
    second = sandbox.create_role(label="easyadmin_euhb", imported_roles=side)
    name, _password = sandbox.create_user(roles=[second, first], label="easyadmin_eun")
    assert _row(_model(splunk), name)["inherited"] == {
        middle: "Inherited from role %s" % first,
        side: "Inherited from role %s" % second,
        top: "Inherited from imported role %s (through %s) and 1 other" % (middle, first),
    }


def test_a_role_held_and_also_imported_by_a_held_role_is_kept_and_not_called_inherited(splunk, sandbox):
    """What the page's shading of unsaved ticks counts on (item 479): splunkd keeps a granted role that a held
    role imports, and the endpoint then names it for what it brings and not as inherited itself."""
    inner = sandbox.create_role(label="easyadmin_eki", imported_roles="user")
    outer = sandbox.create_role(label="easyadmin_eko", imported_roles=inner)
    name, _password = sandbox.create_user(roles=[outer], label="easyadmin_eku")
    assert _row(_model(splunk), name)["inherited"] == {
        inner: "Inherited from role %s" % outer,
        "user": "Inherited from imported role %s (through %s)" % (inner, outer),
    }
    summary = _submit(splunk, [_grant(name, inner)])
    assert summary["updated"] == 1 and summary["failed"] == 0
    assert _roles(splunk, name) == {outer, inner}
    row = _row(_model(splunk), name)
    assert set(row["roles"]) == {outer, inner}
    assert row["inherited"] == {"user": "Inherited from role %s" % inner}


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


def test_the_model_sends_the_time_zone_names_and_email_rule_the_page_checks_by(splunk):
    """Item 357: the names come from the zone data of Splunk's own Python, not this machine's."""
    fields = {f["name"]: f for f in _model(splunk)["fields"]}
    assert fields["tz"]["pattern"] and fields["email"]["pattern"]
    assert "Europe/London" in fields["tz"]["names"] and "Not/AZone" not in fields["tz"]["names"]
    assert "names" not in fields["email"] and "pattern" not in fields["realname"]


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


@pytest.mark.parametrize("capabilities, reported", [
    (["edit_user", "admin_all_objects"], "easyadmin"), (["edit_user"], None)], ids=["all-objects", "edit-user"])
def test_what_an_account_that_is_not_a_full_admin_is_told_of_anothers_default_app(splunk, sandbox, capabilities,
                                                                                reported):
    """Observed on 10.6.1: neither account is listed a role it may not grant, so the app that role
    gives cannot be worked out. With admin_all_objects Splunk still reports the user's own app as
    their default; with edit_user alone it leaves the key out, although the user has one, and the
    model says null (item 441), which the empty text an unset value has is not."""
    hidden = sandbox.create_role(label="easyadmin_udh", imported_roles="user", defaultApp="search")
    name, _password = sandbox.create_user(roles=[hidden, "user"], label="easyadmin_udh")
    splunk.request("POST", "/services/authentication/users/%s" % name, {"defaultApp": "easyadmin"})
    admins = _row(_model(splunk), name)
    assert (admins["defaultApp"], admins["tz"]) == ("easyadmin", "")

    document = _model(_viewer(splunk, sandbox, capabilities))
    assert hidden not in [r["name"] for r in document["roles"]]
    row = _row(document, name)
    assert hidden in row["roles"]
    assert (row["defaultApp"], row["defaultAppEffective"]) == (reported, reported or "")
    assert row["tz"] == ("" if reported else None)


def _viewer(splunk, sandbox, capabilities):
    """A client signed in as a throwaway account whose role imports user and adds ``capabilities``."""
    role = sandbox.create_role(label="easyadmin_udv", imported_roles="user", capabilities=capabilities)
    account, password = sandbox.create_user(roles=[role], label="easyadmin_udv")
    return splunk.as_user(account, password)


def _user_with_settings(splunk, sandbox):
    """A throwaway user with a time zone and a default app of their own, read back."""
    name, _password = sandbox.create_user(roles=["user"], label="easyadmin_wh")
    splunk.request("POST", "/services/authentication/users/%s" % name,
                   {"tz": "Australia/Sydney", "defaultApp": "search"})
    content = _content(splunk, name)
    assert (content["tz"], content["defaultApp"], content["defaultAppIsUserOverride"]) == (
        "Australia/Sydney", "search", True)
    return name


ALL_BUT_ALL_OBJECTS = "all-but-admin_all_objects"


@pytest.mark.parametrize("capabilities", [
    ["edit_user"], ["edit_user", "edit_roles"], ["edit_user", "list_all_users", "list_all_roles"],
    ["edit_user", "edit_roles_grantable"], ALL_BUT_ALL_OBJECTS],
    ids=["edit-user", "edit-roles", "list-all", "edit-roles-grantable", ALL_BUT_ALL_OBJECTS])
def test_splunk_neither_reports_nor_accepts_anothers_time_zone_and_default_app_without_all_objects(
        splunk, sandbox, capabilities):
    """Why the page locks what it is not told (item 441). Should an account here be refused neither
    write although the keys are missing, the lock takes something from it and is wrong."""
    name = _user_with_settings(splunk, sandbox)
    if capabilities == ALL_BUT_ALL_OBJECTS:
        defined = splunk.request("GET", "/services/authorization/capabilities")
        capabilities = [c for c in defined["entry"][0]["content"]["capabilities"] if c != "admin_all_objects"]
        assert "edit_user" in capabilities and len(capabilities) > 20
    client = _viewer(splunk, sandbox, capabilities)

    one = _content(client, name)
    listed = client.request("GET", "/services/authentication/users", {"count": 0})["entry"]
    in_list = next(e["content"] for e in listed if e["name"] == name)
    for content in (one, in_list):
        assert [k for k in ("tz", "defaultApp", "defaultAppIsUserOverride", "defaultAppSourceRole")
                if k in content] == []
        assert "realname" in content and "email" in content

    path = "/services/authentication/users/%s" % urllib.parse.quote(name, safe="")
    for argument, value in (("tz", "Europe/London"), ("tz", ""), ("defaultApp", "easyadmin"), ("defaultApp", "")):
        with pytest.raises(SplunkError) as refused:
            client.request("POST", path, {argument: value})
        assert refused.value.status == 400
        assert 'Argument "%s" is not supported by this handler.' % argument in str(refused.value)
    content = _content(splunk, name)
    assert (content["tz"], content["defaultApp"]) == ("Australia/Sydney", "search")


def test_an_account_without_all_objects_saves_name_and_email_and_not_a_setting_it_was_not_told(splunk, sandbox):
    name = _user_with_settings(splunk, sandbox)
    client = _viewer(splunk, sandbox, ["edit_user"])
    row = _row(_model(client), name)
    assert (row["tz"], row["defaultApp"], row["realname"]) == (None, None, "")

    summary = _submit(client, [_setting(name, "realname", "Edited", ""),
                               _setting(name, "email", "edited@example.com", "")])
    assert summary["updated"] == 1, summary
    # A change based on a value, from a page loaded while Splunk still reported it: nothing is written.
    summary = _submit(client, [_setting(name, "email", "a@example.com", "edited@example.com"),
                               _setting(name, "tz", "Europe/London", "Australia/Sydney")])
    assert summary["results"][0]["message"] == (
        "Nothing was saved for this user: Splunk no longer reports their time zone to your account.")
    # A direct caller's change based on "not reported" goes to Splunk, which refuses it, the name
    # sent with it too.
    summary = _submit(client, [_setting(name, "realname", "Again", "Edited"),
                               _setting(name, "tz", "Europe/London", None)])
    assert summary["failed"] == 1, summary
    assert 'Argument "tz" is not supported by this handler.' in summary["results"][0]["message"]
    content = _content(splunk, name)
    assert (content["realname"], content["email"], content["tz"], content["defaultApp"]) == (
        "Edited", "edited@example.com", "Australia/Sydney", "search")


@pytest.mark.parametrize("field, value", [("tz", "Europe/London"), ("defaultApp", "easyadmin")])
def test_a_change_based_on_not_reported_is_refused_where_splunk_reports_the_setting(splunk, sandbox, field, value):
    name = _user_with_settings(splunk, sandbox)
    summary = _submit(splunk, [_setting(name, field, value, None)])
    assert summary["failed"] == 1, summary
    assert summary["results"][0]["message"] == (
        "Changed elsewhere since the page loaded: %s. Reload and try again." % field)
    content = _content(splunk, name)
    assert (content["tz"], content["defaultApp"]) == ("Australia/Sydney", "search")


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


# ---------------------------------------------------------------- effective access (item 184)
#
# The panel on User management merges a user's roles in the page (easyadmin_common.js, held to
# its Python twin easyadmin_users_core.effective_access by a unit test). Each rule it applies was
# observed on Splunk 10.6.1 with a user who really searched; these tests pin the rules again, so
# a Splunk that behaves differently fails here instead of the README quietly becoming wrong. The
# merge is asked for its answer from the endpoint's own model, not from a fixture.
#
# The target has no splk_test index, so they search _internal and _audit, which always exist.

import time  # noqa: E402

import easyadmin_users_core as users_core  # noqa: E402

SLOW_SEARCH = ('| makeresults count=1 | eval n=mvrange(0,3000) | mvexpand n '
               '| map maxsearches=3000 search="search index=_internal earliest=-15m | head 1 | stats count"')


def _access_role(sandbox, **attributes):
    """A role that can search _internal, plus whatever the test sets."""
    attributes.setdefault("capabilities", ["search"])
    attributes.setdefault("srchIndexesAllowed", "_internal")
    return sandbox.create_role(label="easyadmin_acc", **attributes)


def _access_user(sandbox, roles):
    return sandbox.create_user(roles=roles, label="easyadmin_acc")


def _merged(splunk, roles, default_app=""):
    """What the merge says for ``roles``, from the endpoint's model as the page receives it."""
    lookup = dict((r["name"], r) for r in _model(splunk)["roles"])
    return users_core.effective_access(roles, lookup, default_app)


def _sourcetypes(client, earliest="-30m"):
    rows = client.oneshot("index=_internal | stats count by sourcetype", earliest=earliest)
    return set(row["sourcetype"] for row in rows)


def _job_messages(client, search, earliest):
    sid = client.request("POST", "/services/search/jobs", {
        "search": search, "earliest_time": earliest, "exec_mode": "blocking"})["sid"]
    content = client.request("GET", "/services/search/jobs/%s" % sid)["entry"][0]["content"]
    return [m["text"] for m in content.get("messages") or []]


def _states(client, sids):
    states = []
    for sid in sids:
        content = client.request("GET", "/services/search/jobs/%s" % sid)["entry"][0]["content"]
        states.append(content.get("dispatchState"))
    return states


def _dispatch_and_count(client, count, **params):
    """Start ``count`` slow searches as ``client``; returns (RUNNING, QUEUED) after a moment.

    Every job is cancelled before returning, whatever happens."""
    sids = []
    stamp = int(time.time() * 1000)
    try:
        for index in range(count):
            # A real-time search's id must start with rt_.
            prefix = "rt_" if params.get("rt") else ""
            # A real-time search never ends by itself, so it needs no slow query.
            query = "search index=_internal" if params.get("rt") else SLOW_SEARCH
            body = {"search": query, "id": "%ssplktest_acc_%d_%d" % (prefix, stamp, index)}
            body.update((k, v) for k, v in params.items() if k != "rt")
            sids.append(client.request("POST", "/services/search/jobs", body)["sid"])
        time.sleep(4)
        states = _states(client, sids)
        return states.count("RUNNING"), states.count("QUEUED")
    finally:
        for sid in sids:
            try:
                client.request("POST", "/services/search/jobs/%s/control" % sid, {"action": "cancel"})
            except SplunkError:
                pass


def test_the_model_sends_each_roles_own_access_values(splunk, sandbox):
    role = _access_role(sandbox, capabilities=["search", "list_inputs"],
                        srchIndexesAllowed=["_internal", "main"], srchIndexesDefault="main",
                        srchIndexesDisallowed="_audit", srchFilter="sourcetype=splunkd",
                        srchJobsQuota=7, rtSrchJobsQuota=2, srchTimeWin=0, srchTimeEarliest=3600,
                        srchDiskQuota=50, defaultApp="search")
    document = _model(splunk)
    entry = next(r for r in document["roles"] if r["name"] == role)
    access = entry["access"]
    # splunkd adds the capabilities a granted one implies (search brings edit_own_objects).
    assert {"list_inputs", "search"} <= set(access["capabilities"])
    assert access["capabilities"] == sorted(access["capabilities"])
    assert access["srchIndexesAllowed"] == ["_internal", "main"]
    assert access["srchIndexesDefault"] == ["main"] and access["srchIndexesDisallowed"] == ["_audit"]
    assert access["srchFilter"] == "sourcetype=splunkd" and access["defaultApp"] == "search"
    assert (access["srchJobsQuota"], access["rtSrchJobsQuota"], access["srchTimeWin"],
            access["srchTimeEarliest"], access["srchDiskQuota"]) == (7, 2, 0, 3600, 50)
    assert [limit["name"] for limit in document["limits"] if limit["combined"]] == [
        "srchJobsQuota", "rtSrchJobsQuota", "srchTimeWin", "srchTimeEarliest"]


def test_the_merged_capabilities_are_what_splunkd_reports_for_the_user(splunk, sandbox):
    inner = _access_role(sandbox, capabilities=["search", "list_inputs"])
    outer = _access_role(sandbox, capabilities=["rtsearch"], imported_roles=inner)
    other = _access_role(sandbox, capabilities=["get_metadata"])
    name, _password = _access_user(sandbox, [outer, other])
    reported = _content(splunk, name).get("capabilities")
    reported = set(reported if isinstance(reported, list) else [reported])
    merged = _merged(splunk, [outer, other])
    assert set(c["name"] for c in merged["capabilities"]) == reported
    assert {"search", "list_inputs", "rtsearch", "get_metadata"} <= reported
    (inherited,) = [c for c in merged["capabilities"] if c["name"] == "list_inputs"]
    assert inherited["sources"] == [{"role": inner, "via": outer}]


def test_search_filters_are_or_ed_and_a_role_without_one_does_not_lift_them(splunk, sandbox):
    first = _access_role(sandbox, srchFilter="sourcetype=splunkd")
    second = _access_role(sandbox, srchFilter="sourcetype=splunkd_access")
    unfiltered = _access_role(sandbox)
    both, both_password = _access_user(sandbox, [first, second])
    lifted, lifted_password = _access_user(sandbox, [first, unfiltered])
    assert _sourcetypes(splunk.as_user(both, both_password)) == {"splunkd", "splunkd_access"}
    assert _sourcetypes(splunk.as_user(lifted, lifted_password)) == {"splunkd"}
    assert sorted(f["filter"] for f in _merged(splunk, [first, second])["filters"]) == [
        "sourcetype=splunkd", "sourcetype=splunkd_access"]
    assert [f["filter"] for f in _merged(splunk, [first, unfiltered])["filters"]] == ["sourcetype=splunkd"]


def test_a_filter_on_an_imported_role_applies_too(splunk, sandbox):
    inner = _access_role(sandbox, srchFilter="sourcetype=splunkd_access")
    outer = _access_role(sandbox, srchFilter="sourcetype=splunkd", imported_roles=inner)
    name, password = _access_user(sandbox, [outer])
    assert _sourcetypes(splunk.as_user(name, password)) == {"splunkd", "splunkd_access"}
    assert sorted(f["filter"] for f in _merged(splunk, [outer])["filters"]) == [
        "sourcetype=splunkd", "sourcetype=splunkd_access"]


def test_a_disallowed_index_is_removed_even_when_another_role_allows_it(splunk, sandbox):
    allows = _access_role(sandbox, srchIndexesAllowed=["_internal", "_audit"])
    removes = _access_role(sandbox, srchIndexesAllowed="_internal", srchIndexesDisallowed="_audit")
    plain, plain_password = _access_user(sandbox, [allows])
    held, held_password = _access_user(sandbox, [allows, removes])
    query = "(index=_internal OR index=_audit) | stats count by index"
    seen = lambda client: set(r["index"] for r in client.oneshot(query, earliest="-24h"))  # noqa: E731
    assert seen(splunk.as_user(plain, plain_password)) == {"_internal", "_audit"}
    assert seen(splunk.as_user(held, held_password)) == {"_internal"}
    merged = _merged(splunk, [allows, removes])
    assert {"name": "_audit", "by": [removes]} in merged["blocked"]
    assert {"name": "_internal", "by": [removes]} not in merged["blocked"]


def test_job_quotas_take_the_highest_value(splunk, sandbox):
    low = _access_role(sandbox, srchJobsQuota=1)
    high = _access_role(sandbox, srchJobsQuota=3)
    name, password = _access_user(sandbox, [low, high])
    running, queued = _dispatch_and_count(splunk.as_user(name, password), 6)
    assert (running, queued) == (3, 3)
    limit = _merged(splunk, [low, high])["limits"]["srchJobsQuota"]
    assert limit == {"value": 3, "source": {"role": high, "via": None}, "no_limit": False}


def test_a_job_quota_of_zero_on_a_role_the_user_imports_is_no_limit(splunk, sandbox):
    # Only a 0 on a held role was observed first; this checks an imported one too.
    unlimited = _access_role(sandbox, srchJobsQuota=0)
    holder = _access_role(sandbox, srchJobsQuota=1, imported_roles=unlimited)
    name, password = _access_user(sandbox, [holder])
    running, queued = _dispatch_and_count(splunk.as_user(name, password), 6)
    assert (running, queued) == (6, 0)
    limit = _merged(splunk, [holder])["limits"]["srchJobsQuota"]
    assert limit == {"value": 0, "source": {"role": unlimited, "via": holder}, "no_limit": True}


def test_real_time_job_quotas_take_the_highest_value_and_zero_is_no_limit(splunk, sandbox):
    rt = {"earliest_time": "rt-1m", "latest_time": "rt", "rt": True}
    low = _access_role(sandbox, capabilities=["search", "rtsearch"], rtSrchJobsQuota=1)
    high = _access_role(sandbox, capabilities=["search", "rtsearch"], rtSrchJobsQuota=2)
    none = _access_role(sandbox, capabilities=["search", "rtsearch"], rtSrchJobsQuota=0)
    capped, capped_password = _access_user(sandbox, [low, high])
    free, free_password = _access_user(sandbox, [low, none])
    assert _dispatch_and_count(splunk.as_user(capped, capped_password), 4, **rt) == (2, 2)
    assert _dispatch_and_count(splunk.as_user(free, free_password), 4, **rt) == (4, 0)
    assert _merged(splunk, [low, high])["limits"]["rtSrchJobsQuota"]["value"] == 2
    assert _merged(splunk, [low, none])["limits"]["rtSrchJobsQuota"]["no_limit"] is True


@pytest.mark.parametrize("other,expected", [(-1, 60), (7200, 7200), (0, None)])
def test_the_time_window_takes_the_highest_set_value_and_ignores_unset(
        splunk, sandbox, other, expected):
    narrow = _access_role(sandbox, srchTimeWin=60)
    second = _access_role(sandbox, srchTimeWin=other)
    name, password = _access_user(sandbox, [narrow, second])
    messages = _job_messages(splunk.as_user(name, password), "search index=_internal | head 1", "-1d")
    restricted = [m for m in messages if "restricted to a time span of" in m]
    if expected is None:
        assert restricted == []
    else:
        assert restricted == ["Your search has been restricted to a time span of %d seconds" % expected]
    limit = _merged(splunk, [narrow, second])["limits"]["srchTimeWin"]
    assert limit["no_limit"] is (expected is None)
    assert limit["value"] == (0 if expected is None else expected)


def test_an_imported_roles_earliest_time_applies_though_splunkd_reports_unset(splunk, sandbox):
    inner = _access_role(sandbox, srchTimeEarliest=3600)
    unset = _access_role(sandbox, srchTimeEarliest=-1)
    # Importing a 3600 role and an unset one: splunkd's own imported_srchTimeEarliest is not a
    # reliable guide here (it said -1 on one run and 3600 on another), the user is held to 3600.
    outer = _access_role(sandbox, srchTimeEarliest=-1, imported_roles=[inner, unset])
    name, password = _access_user(sandbox, [outer])
    client = splunk.as_user(name, password)
    search = "search index=_internal | head 1"
    assert _job_messages(client, search, "-30m") == []   # inside the allowed window
    assert _job_messages(client, search, "-2h") == [
        "Your search has been restricted to an earliest time of 3600 seconds ago"]
    limit = _merged(splunk, [outer])["limits"]["srchTimeEarliest"]
    assert limit == {"value": 3600, "source": {"role": inner, "via": outer}, "no_limit": False}


def test_the_default_app_is_the_first_held_role_by_name(splunk, sandbox):
    first = _access_role(sandbox, defaultApp="search")
    second = _access_role(sandbox, defaultApp="launcher")
    empty = _access_role(sandbox)
    name, _password = _access_user(sandbox, [first, second, empty])
    reported = _content(splunk, name)
    merged = _merged(splunk, [first, second, empty])["default_app"]
    winner = sorted([first, second])[0]
    assert merged == {"value": "search" if winner == first else "launcher", "source": winner,
                      "kind": "role"}
    assert reported["defaultApp"] == merged["value"]
    assert reported["defaultAppSourceRole"] == merged["source"]


def test_a_default_app_on_an_imported_role_is_not_inherited(splunk, sandbox):
    inner = _access_role(sandbox, defaultApp="search")
    outer = _access_role(sandbox, imported_roles=inner)
    name, _password = _access_user(sandbox, [outer])
    reported = _content(splunk, name)
    assert _merged(splunk, [outer])["default_app"] == {
        "value": "launcher", "source": None, "kind": "system"}
    assert reported["defaultApp"] == "launcher" and reported["defaultAppSourceRole"] == "system"


# ------------------------------------------------ last sign-in (item 183)
#
# Observed on 10.6.1.1: a native user who never signed in has no last_successful_login key; after one
# bad sign-in the key holds 0; after a good sign-in (a REST sign-in counts) it holds epoch seconds. Only
# these are asserted: admin's own value changes whenever a UI test signs in, and SAML, LDAP and 9.3
# could not be observed here.

def test_a_user_who_never_signed_in_is_never_in_the_model(splunk, target_user):
    name, _password = target_user
    document = _model(splunk)
    row = _row(document, name)
    assert row["last_login_status"] == "never"
    assert row["last_login"] is None and row["last_login_days"] is None
    # The target's own admin has signed in, so Splunk does report the field here.
    assert document["last_login_reported"] is True
    assert isinstance(document["server_time"], int)


def test_a_failed_sign_in_does_not_count_as_a_sign_in(splunk, target_user):
    name, _password = target_user
    with pytest.raises(SplunkError):
        splunk.as_user(name, "not-the-password")  # one attempt; the account locks after about 8
    assert _row(_model(splunk), name)["last_login_status"] == "never"


def test_a_sign_in_is_shown_with_its_time_and_age(splunk, target_user):
    name, password = target_user
    splunk.as_user(name, password)
    document = _model(splunk)
    row = _row(document, name)
    assert row["last_login_status"] == "signed_in"
    # Against the server's own clock (the handler's), not this host's.
    assert document["server_time"] - 120 <= row["last_login"] <= document["server_time"] + 5
    assert row["last_login_days"] == 0


def test_a_save_leaves_the_sign_in_time_alone(splunk, target_user):
    name, password = target_user
    splunk.as_user(name, password)
    before = _content(splunk, name).get("last_successful_login")
    assert before, "the sign-in left no time to compare"
    summary = _submit(splunk, [_setting(name, "email", "last-login@example.com", "")])
    assert summary["updated"] == 1, summary
    assert _content(splunk, name).get("last_successful_login") == before
    assert _row(_model(splunk), name)["last_login"] == int(before)


def test_splunk_reports_a_users_own_default_app_so_the_page_names_the_roles_default_itself(splunk, sandbox):
    """What the "(role default: ...)" choice rests on (item 231): for a user with an app of their own,
    splunkd's defaultApp is that app, not the one their roles give; the roles' value is in the role list.
    The role's app is not the system default (launcher), so the two cannot be mistaken for each other."""
    role = sandbox.create_role(label="easyadmin_ud", imported_roles="user", defaultApp="search")
    name, _password = sandbox.create_user(roles=[role], label="easyadmin_ud")
    assert _row(_model(splunk), name)["defaultAppEffective"] == "search"

    summary = _submit(splunk, [_setting(name, "defaultApp", "easyadmin", "")])
    assert summary["updated"] == 1, summary
    document = _model(splunk)
    row = _row(document, name)
    assert (row["defaultApp"], row["defaultAppEffective"]) == ("easyadmin", "easyadmin")
    assert next(r for r in document["roles"] if r["name"] == role)["access"]["defaultApp"] == "search"
