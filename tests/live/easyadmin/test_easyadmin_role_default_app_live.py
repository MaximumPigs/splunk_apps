"""Live tests for a role's default app that the signed-in account cannot change (item 228).

A role's default app is kept in user preferences (the app user-prefs), whose objects only some roles
can write. Observed on 10.6.1: a user whose role has edit_roles but is not admin gets HTTP 403 for a
default app, and splunkd wrote the request's other attributes first. Every role and user is a
throwaway ``splktest_`` one; what happened is read back from splunkd, never from the app's report.
"""

import easyadmin_live_support as ea
from splk.sandbox import new_name

ENDPOINT = "/services/easyadmin/roles"
REASON = ("only roles that can write user preferences (admin) can change a role's default app.")


def default_app_value(model, role):
    return ea.tab(model, "resources")["values"][role]["defaultApp"]


def editor_client(splunk, sandbox):
    """A signed-in account that holds edit_roles and imports user, with no admin right."""
    role = sandbox.create_role(label="easyadmin_dapp_e", imported_roles="user", capabilities="edit_roles")
    name, password = sandbox.create_user(roles=[role], label="easyadmin_dapp_u")
    return splunk.as_user(name, password)


def test_the_model_locks_the_default_app_for_an_editor_and_not_for_admin(splunk, sandbox):
    target = sandbox.create_role(label="easyadmin_dapp_t", defaultApp="search")
    bare = sandbox.create_role(label="easyadmin_dapp_b")
    editor = editor_client(splunk, sandbox)

    as_editor = ea.model(editor)
    locked = default_app_value(as_editor, target)
    assert locked["value"] == "search"
    assert locked["locked"] == "Only roles that can write user preferences (admin) can change a role's default app."
    # No default app, no user-prefs object to refuse: the field stays editable.
    assert "locked" not in default_app_value(as_editor, bare)

    as_admin = ea.model(splunk)
    assert "locked" not in default_app_value(as_admin, target)


def test_a_refused_default_app_does_not_lose_the_roles_other_changes(splunk, sandbox):
    target = sandbox.create_role(label="easyadmin_dapp_s", defaultApp="search")
    editor = editor_client(splunk, sandbox)
    summary = ea.submit(editor, [ea.grant(target, "_audit"),
                                 ea.setting(target, "defaultApp", "launcher", "search")])
    result = summary["results"][0]
    assert result["status"] == "error"
    assert result["message"] == "Saved, except its default app: " + REASON
    assert (summary["updated"], summary["failed"]) == (0, 1)
    content = ea.role_content(splunk, target)
    assert "_audit" in ea.as_set(content.get("srchIndexesAllowed"))
    assert ea.text(content.get("defaultApp")) == "search"


def test_a_default_app_alone_is_reported_as_not_saved(splunk, sandbox):
    target = sandbox.create_role(label="easyadmin_dapp_n", defaultApp="search")
    editor = editor_client(splunk, sandbox)
    summary = ea.submit(editor, [ea.setting(target, "defaultApp", "launcher", "search")])
    assert summary["results"][0]["message"] == "Not saved: " + REASON
    assert ea.text(ea.role_content(splunk, target).get("defaultApp")) == "search"


def test_a_new_role_is_created_and_not_left_staged_when_its_default_app_is_refused(splunk, sandbox):
    name = new_name("easyadmin_dapp_new")
    sandbox.track("role", name)
    editor = editor_client(splunk, sandbox)
    summary = ea.submit_json(editor, {
        "new_roles": [{"name": name, "clone_of": None}],
        "changes": [ea.grant(name, "main"), ea.setting(name, "defaultApp", "search", "")]})
    result = summary["results"][0]
    assert result["status"] == "error" and result["created"] is True
    assert result["message"].startswith("Created, but its default app was not saved: ")
    content = ea.role_content(splunk, name)
    assert "main" in ea.as_set(content.get("srchIndexesAllowed"))
    assert ea.text(content.get("defaultApp")) == ""


def test_an_admin_saves_a_default_app_with_the_roles_other_changes(splunk, sandbox):
    target = sandbox.create_role(label="easyadmin_dapp_a", defaultApp="search")
    summary = ea.submit(splunk, [ea.grant(target, "_internal"),
                                 ea.setting(target, "defaultApp", "launcher", "search")])
    assert summary["results"] == [{"role": target, "status": "updated", "message": ""}]
    content = ea.role_content(splunk, target)
    assert "_internal" in ea.as_set(content.get("srchIndexesAllowed"))
    assert ea.text(content.get("defaultApp")) == "launcher"


def test_an_admin_creates_a_role_with_its_default_app(splunk, sandbox):
    name = new_name("easyadmin_dapp_adm")
    sandbox.track("role", name)
    summary = ea.submit_json(splunk, {
        "new_roles": [{"name": name, "clone_of": None}],
        "changes": [ea.setting(name, "defaultApp", "search", "")]})
    assert summary["results"] == [{"role": name, "status": "created", "message": ""}]
    assert ea.text(ea.role_content(splunk, name).get("defaultApp")) == "search"
