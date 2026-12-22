"""Live tests for deleting roles through /services/easyadmin/roles (item 189).

Every role and user is a throwaway ``splktest_`` one made through the sandbox, which deletes what is
left at the end (a role the endpoint already deleted counts as gone). What happened is read back from
splunkd's own authorization/roles and authentication/users, never from the app's report.

The audit line of a delete is checked with the other Recent changes tests
(test_easyadmin_recent_changes_live.py).

Built-in roles are only ever *read* here: a bug in the check must never delete a real role of the
instance that runs these tests. The server's refusal of a built-in role is unit-tested.
"""

import time
import urllib.parse

import pytest

import easyadmin_live_support as ea
from splk.rest import SplunkError
from splk.sandbox import new_name, role_prefs_path

BUILT_IN = ("admin", "power", "user", "can_delete")


def q(value):
    return urllib.parse.quote(value, safe="")


def delete(client, *names):
    return ea.submit_json(client, {"delete_roles": list(names)})


def role_names(client):
    return [role["name"] for role in client.request("GET", "/services/authorization/roles",
                                                    {"count": 0})["entry"]]


def user_roles(client, user):
    content = client.request("GET", "/services/authentication/users/%s" % q(user))["entry"][0]["content"]
    return ea.as_set(content["roles"])


def user_exists(client, user):
    try:
        client.request("GET", "/services/authentication/users/%s" % q(user))
    except SplunkError as error:
        assert error.status == 404, error
        return False
    return True


def delete_state(document, name):
    return next(role for role in document["roles"] if role["name"] == name)["delete"]


def role_prefs(client, role):
    """The role's user-prefs stanza as splunkd holds it (its default app), or None without one."""
    try:
        return client.request("GET", role_prefs_path(role))["entry"][0]["content"]
    except SplunkError as error:
        assert error.status == 404, error
        return None


def default_app_of_a_new_role(splunk, name):
    """Create ``name`` again through splunkd, naming no default app, and say which one it has.

    The name is already in the sandbox's ledger, so the role is cleaned up with the rest.
    """
    splunk.request("POST", "/services/authorization/roles", {"name": name})
    return ea.role_content(splunk, name).get("defaultApp") or ""


@pytest.fixture
def macro(splunk):
    """A throwaway macro in the search app whose read and write permissions name roles."""
    made = []

    def make(read, write):
        name = "splktest_%d_%d" % (int(time.time() * 1000), len(made))
        splunk.request("POST", "/servicesNS/nobody/search/admin/macros",
                       {"name": name, "definition": "index=_internal"})
        made.append(name)
        splunk.request("POST", "/servicesNS/nobody/search/admin/macros/%s/acl" % q(name),
                       {"sharing": "app", "owner": "nobody",
                        "perms.read": ",".join(read), "perms.write": ",".join(write)})
        return name

    yield make
    for name in made:
        try:
            splunk.request("DELETE", "/servicesNS/nobody/search/admin/macros/%s" % q(name))
        except SplunkError as error:
            assert error.status == 404, error


def test_the_endpoint_serves_the_new_code(splunk):
    """The persist handler can answer from old code after a deploy: prove which code runs first."""
    document = ea.model(splunk)
    assert all("delete" in role for role in document["roles"]), document["roles"][:1]
    assert all("sole" in role["users"] for role in document["roles"] if role["users"])


def test_built_in_roles_have_no_delete_in_the_model(splunk):
    """Read only: the model names no Delete for a role a default authorize.conf defines."""
    document = ea.model(splunk)
    shown = dict((role["name"], role["delete"]) for role in document["roles"])
    for name in BUILT_IN:
        if name in shown:
            assert shown[name] is None, name


def test_a_local_role_is_deleted_and_what_splunk_does_to_its_users_and_importers_is_pinned(
        splunk, sandbox, macro):
    victim = sandbox.create_role(label="easyadmin_del")
    importer = sandbox.create_role(label="easyadmin_delimp", imported_roles=victim)
    user, _password = sandbox.create_user(roles=[victim, "user"], label="easyadmin_delu")
    name = macro(read=["admin", victim], write=[victim])

    document = ea.model(splunk)
    assert delete_state(document, victim) == {"allowed": True, "reason": None}
    holders = next(role for role in document["roles"] if role["name"] == victim)["users"]
    assert holders["count"] == 1 and holders["sole"] == 0

    summary = delete(splunk, victim)
    assert summary["results"] == [{"role": victim, "status": "deleted", "message": ""}], summary
    assert summary["deleted"] == 1 and summary["failed"] == 0

    # What splunkd left (observed on 10.6.1): the role is gone, its holder keeps the other role,
    # the importer stops importing it, and the macro's permissions keep the name.
    assert victim not in role_names(splunk)
    assert user_roles(splunk, user) == {"user"}
    assert victim not in ea.as_set(ea.role_content(splunk, importer).get("imported_roles"))
    acl = splunk.request("GET", "/servicesNS/nobody/search/admin/macros/%s" % q(name))["entry"][0]["acl"]
    assert ea.as_set(acl["perms"]["read"]) == {"admin", victim}
    assert ea.as_set(acl["perms"]["write"]) == {victim}
    # The app lists it no more.
    assert victim not in [role["name"] for role in ea.model(splunk)["roles"]]


def test_a_save_creates_then_edits_then_deletes_and_a_clone_reads_its_source_first(splunk, sandbox):
    """Renaming is a clone and a delete in one save."""
    source = sandbox.create_role(label="easyadmin_ren", srchIndexesAllowed="main", srchJobsQuota="3")
    other = sandbox.create_role(label="easyadmin_other")
    copy = new_name("easyadmin_renamed")
    sandbox.track("role", copy)
    document = ea.model(splunk)
    changes = [ea.grant(copy, "main"), ea.setting(copy, "srchJobsQuota", "3", ""),
               ea.grant(other, "main")]
    summary = ea.submit_json(splunk, {"new_roles": [{"name": copy, "clone_of": source}],
                                      "changes": changes, "delete_roles": [source]})
    statuses = dict((r["role"], r["status"]) for r in summary["results"])
    assert statuses == {copy: "created", other: "updated", source: "deleted"}, summary
    assert summary["created"] == 1 and summary["updated"] == 1 and summary["deleted"] == 1
    assert source not in role_names(splunk)
    assert ea.as_set(ea.role_content(splunk, copy)["srchIndexesAllowed"]) == {"main"}
    assert document  # the model was readable before the save


def test_a_user_whose_only_role_it_is_blocks_the_delete_and_nobody_is_lost(splunk, sandbox):
    solo = sandbox.create_role(label="easyadmin_solo")
    user, _password = sandbox.create_user(roles=[solo], label="easyadmin_solou")
    state = delete_state(ea.model(splunk), solo)
    assert state["allowed"] is False
    assert state["reason"].startswith("1 user holds only %s (%s)." % (solo, user)), state
    summary = delete(splunk, solo)
    assert summary["results"][0]["status"] == "error", summary
    assert summary["results"][0]["message"].startswith("Not deleted: 1 user holds only")
    assert summary["deleted"] == 0
    # The role and the account are both still there.
    assert solo in role_names(splunk) and user_exists(splunk, user)


def test_two_roles_that_would_leave_a_user_with_none_stop_at_the_second(splunk, sandbox):
    first = sandbox.create_role(label="easyadmin_first")
    second = sandbox.create_role(label="easyadmin_second")
    user, _password = sandbox.create_user(roles=[first, second], label="easyadmin_bothu")
    summary = delete(splunk, first, second)
    statuses = dict((r["role"], r["status"]) for r in summary["results"])
    assert statuses == {first: "deleted", second: "error"}, summary
    assert second in role_names(splunk) and first not in role_names(splunk)
    assert user_roles(splunk, user) == {second}


def test_the_callers_own_role_is_refused_and_stays(splunk, sandbox):
    own = sandbox.create_role(label="easyadmin_own", capabilities=["edit_roles", "edit_user"])
    user, password = sandbox.create_user(roles=[own], label="easyadmin_ownu")
    client = splunk.as_user(user, password)
    state = delete_state(ea.model(client), own)
    assert state == {"allowed": False,
                     "reason": "You hold %s yourself. Deleting it could lock you out." % own}
    summary = delete(client, own)
    assert summary["results"][0]["status"] == "error"
    assert summary["results"][0]["message"] == "Not deleted: " + state["reason"]
    assert own in role_names(splunk) and user_exists(splunk, user)


def test_a_role_held_through_an_import_is_refused_naming_the_role_held(splunk, sandbox):
    base = sandbox.create_role(label="easyadmin_base")
    held = sandbox.create_role(label="easyadmin_held", imported_roles=base,
                               capabilities=["edit_roles", "edit_user"])
    user, password = sandbox.create_user(roles=[held], label="easyadmin_heldu")
    state = delete_state(ea.model(splunk.as_user(user, password)), base)
    assert state["reason"] == "You hold %s through %s. Deleting it could lock you out." % (base, held)


def test_a_limited_admin_may_delete_only_the_roles_it_may_grant(splunk, sandbox):
    granted = sandbox.create_role(label="easyadmin_granted")
    outside = sandbox.create_role(label="easyadmin_outside")
    limited = sandbox.create_role(label="easyadmin_limited", grantable_roles=granted,
                                  capabilities=["edit_roles_grantable", "edit_user"])
    user, password = sandbox.create_user(roles=[limited], label="easyadmin_limu")
    client = splunk.as_user(user, password)
    document = ea.model(client)
    assert delete_state(document, granted) == {"allowed": True, "reason": None}
    assert delete_state(document, outside) == {
        "allowed": False, "reason": "%s is not one of the roles you may grant." % outside}
    # A hand-made request for the one outside the list is refused by the app, though splunkd allowed it.
    refused = delete(client, outside)
    assert refused["results"][0]["message"] == "Not deleted: " + delete_state(document, outside)["reason"]
    assert outside in role_names(splunk)
    done = delete(client, granted)
    assert done["results"] == [{"role": granted, "status": "deleted", "message": ""}], done
    assert granted not in role_names(splunk)


def test_without_edit_user_the_delete_is_refused_with_the_capability_reason(splunk, sandbox):
    target = sandbox.create_role(label="easyadmin_noedit")
    editor = sandbox.create_role(label="easyadmin_editor", capabilities=["edit_roles"])
    user, password = sandbox.create_user(roles=[editor], label="easyadmin_editoru")
    client = splunk.as_user(user, password)
    reason = ("Deleting a role needs the edit_user capability, so the page can check that no user "
              "is left without a role.")
    assert delete_state(ea.model(client), target) == {"allowed": False, "reason": reason}
    summary = delete(client, target)
    assert summary["results"][0]["message"] == "Not deleted: " + reason
    assert target in role_names(splunk)


@pytest.mark.parametrize("body, fragment", [
    ({"delete_roles": "x"}, "must be a list"),
    ({"delete_roles": [5]}, "non-empty string"),
    ({"delete_roles": ["a", "a"]}, "named twice"),
    ({"delete_roles": [".."]}, "not a role name"),
    ({"delete_roles": ["x" * 5000]}, "longer than"),
])
def test_a_malformed_delete_is_a_400_and_writes_nothing(splunk, sandbox, body, fragment):
    created = new_name("easyadmin_nowrite")
    sandbox.track("role", created)
    before = role_names(splunk)
    with pytest.raises(SplunkError) as error:
        ea.submit_json(splunk, dict(body, new_roles=[{"name": created, "clone_of": None}]))
    assert error.value.status == 400 and fragment in str(error.value)
    # The valid create sent with it was not made either.
    assert role_names(splunk) == before


def test_deleting_a_role_that_a_change_of_the_same_save_names_is_a_400(splunk, sandbox):
    role = sandbox.create_role(label="easyadmin_clash")
    with pytest.raises(SplunkError) as error:
        ea.submit_json(splunk, {"changes": [ea.grant(role, "main")], "delete_roles": [role]})
    assert error.value.status == 400 and "also changed" in str(error.value)
    assert role in role_names(splunk)


def test_a_role_deleted_elsewhere_is_reported_not_deleted(splunk, sandbox):
    gone = sandbox.create_role(label="easyadmin_gone")
    splunk.request("DELETE", "/services/authorization/roles/%s" % q(gone))
    summary = delete(splunk, gone)
    assert summary["results"] == [{
        "role": gone, "status": "error",
        "message": "Not deleted: Splunk has no role named %s; it may have been deleted elsewhere." % gone}]


def test_splunk_keeps_a_deleted_roles_default_app_and_gives_it_to_a_new_role_of_the_name(splunk, sandbox):
    """Why the app removes it, pinned against splunkd itself (observed on 10.6.1)."""
    role = sandbox.create_role(label="easyadmin_inherit", defaultApp="launcher")
    splunk.request("DELETE", "/services/authorization/roles/%s" % q(role))
    assert role_prefs(splunk, role)["default_namespace"] == "launcher"
    assert default_app_of_a_new_role(splunk, role) == "launcher"


def test_deleting_a_role_removes_its_default_app_so_a_new_role_of_the_name_starts_without(splunk, sandbox):
    role = sandbox.create_role(label="easyadmin_defapp", defaultApp="launcher")
    assert role_prefs(splunk, role)["default_namespace"] == "launcher"
    summary = delete(splunk, role)
    assert summary["results"] == [{"role": role, "status": "deleted", "message": "",
                                   "default_app": "removed"}], summary
    assert role_prefs(splunk, role) is None
    assert default_app_of_a_new_role(splunk, role) == ""


def test_an_account_that_cannot_write_preferences_deletes_the_role_and_is_told_what_is_left(splunk, sandbox):
    editor = sandbox.create_role(label="easyadmin_prefed", capabilities=["edit_roles", "edit_user"])
    user, password = sandbox.create_user(roles=[editor], label="easyadmin_prefu")
    role = sandbox.create_role(label="easyadmin_defleft", defaultApp="launcher")
    summary = delete(splunk.as_user(user, password), role)
    assert summary["results"] == [{
        "role": role, "status": "deleted", "default_app": "left",
        "message": "Deleted, but its default app (\"launcher\") is still in Splunk's user preferences: "
                   "only roles that can write user preferences (admin) can remove it. A new role named "
                   "\"%s\" would start with it, so check its default app if you create one." % role}], summary
    assert summary["deleted"] == 1 and summary["failed"] == 0
    assert role not in role_names(splunk)
    assert role_prefs(splunk, role)["default_namespace"] == "launcher"
