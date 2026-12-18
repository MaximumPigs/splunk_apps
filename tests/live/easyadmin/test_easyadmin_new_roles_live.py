"""Live tests for creating and cloning roles through /services/easyadmin/roles (item 181).

Every role is a throwaway ``splktest_`` role. Roles the endpoint creates are tracked with the
sandbox *before* the POST, so a role splunkd made is deleted even when an assertion fails. What
landed is read back from splunkd's own authorization/roles, never from the app's report.
"""

import pytest

import easyadmin_core as core
import easyadmin_live_support as ea
from splk.rest import SplunkError
from splk.sandbox import new_name

DEFAULTS = {"edit_own_objects", "list_all_objects", "run_collect", "run_mcollect", "schedule_rtsearch"}


def create(client, sandbox, new_roles, changes=()):
    """POST a save with ``new_roles``; every name is tracked first."""
    for entry in new_roles:
        sandbox.track("role", entry["name"])
    return ea.submit_json(client, {"new_roles": list(new_roles), "changes": list(changes)})


def test_the_endpoint_serves_the_new_code(splunk):
    """The persist handler can answer from old code after a deploy: prove which code runs first."""
    document = ea.model(splunk)
    assert "srchIndexesDisallowed" in document["clone_copies"], document.get("clone_copies")


def test_a_new_role_is_created_with_its_staged_values(splunk, sandbox):
    name = new_name("easyadmin_new")
    summary = create(splunk, sandbox, [{"name": name, "clone_of": None}], [
        ea.grant(name, "search", field="capabilities"),
        ea.grant(name, "main"),
        ea.setting(name, "srchJobsQuota", "5", ""),
        ea.setting(name, "srchFilter", "index=main", ""),
    ])
    assert summary["results"] == [{"role": name, "status": "created", "message": ""}]
    assert summary["created"] == 1 and summary["failed"] == 0
    content = ea.role_content(splunk, name)
    # Splunk adds its five default capabilities to a new role; the staged one comes with them.
    assert ea.as_set(content["capabilities"]) == DEFAULTS | {"search"}
    assert ea.as_set(content["srchIndexesAllowed"]) == {"main"}
    assert str(content["srchJobsQuota"]) == "5" and content["srchFilter"] == "index=main"
    # And the endpoint lists it.
    assert name in [r["name"] for r in ea.model(splunk)["roles"]]


def test_a_new_role_alone_needs_no_changes(splunk, sandbox):
    name = new_name("easyadmin_bare")
    sandbox.track("role", name)
    summary = ea.submit_json(splunk, {"new_roles": [{"name": name, "clone_of": None}]})
    assert summary["created"] == 1
    assert ea.as_set(ea.role_content(splunk, name)["capabilities"]) == DEFAULTS


@pytest.mark.parametrize("bad", ["Bad", "a:b", "a b", "x" * 101])
def test_a_malformed_new_role_is_a_400_and_writes_nothing(splunk, sandbox, bad):
    before = [r["name"] for r in ea.model(splunk)["roles"]]
    with pytest.raises(SplunkError) as error:
        ea.submit_json(splunk, {"new_roles": [{"name": bad, "clone_of": None}]})
    assert error.value.status == 400
    assert [r["name"] for r in ea.model(splunk)["roles"]] == before


def _page_clone_changes(document, source, name):
    """What the page stages for a clone: the source's own ticks, as grants on ``name``."""
    changes = []
    for tab in document["tabs"]:
        if tab["type"] != "matrix":
            continue
        for field, cell in tab["cells"][source].items():
            for item in cell["explicit"]:
                changes.append(ea.grant(name, item, field=field))
    return changes


def test_a_clone_is_exactly_its_source_with_the_hidden_attributes(splunk, sandbox):
    imported = sandbox.create_role(label="easyadmin_imp")
    source = sandbox.create_role(
        label="easyadmin_src", srchIndexesAllowed="main", imported_roles=imported,
        srchJobsQuota="4", srchIndexesDisallowed="_audit", grantable_roles="user",
        **{"kvstore_create.deny_list": "foo"})
    # Replace the five defaults splunkd gave it, as stock power and admin lack them.
    splunk.request("POST", "/services/authorization/roles/%s" % source, {"capabilities": "schedule_search"})
    before = ea.role_content(splunk, source)
    assert ea.as_set(before["capabilities"]) == {"schedule_search"}

    name = new_name("easyadmin_clone")
    document = ea.model(splunk)
    changes = _page_clone_changes(document, source, name) + [ea.setting(name, "srchJobsQuota", "6", "")]
    summary = create(splunk, sandbox, [{"name": name, "clone_of": source}], changes)
    assert summary["results"] == [{"role": name, "status": "created", "message": ""}], summary

    clone = ea.role_content(splunk, name)
    assert ea.as_set(clone["capabilities"]) == {"schedule_search"}   # no defaults added
    assert ea.as_set(clone["srchIndexesAllowed"]) == {"main"}
    assert ea.as_set(clone["imported_roles"]) == {imported}
    assert str(clone["srchJobsQuota"]) == "6"
    assert ea.as_set(clone["srchIndexesDisallowed"]) == {"_audit"}
    assert ea.as_set(clone["grantable_roles"]) == {"user"}
    assert ea.as_set(clone["kvstore_create.deny_list"]) == {"foo"}
    # The source is untouched.
    assert ea.role_content(splunk, source) == before


def test_a_clone_of_a_role_that_is_gone_creates_nothing(splunk, sandbox):
    name = new_name("easyadmin_orphan")
    summary = create(splunk, sandbox, [{"name": name, "clone_of": "splktest_no_such_role"}])
    assert summary["failed"] == 1
    assert summary["results"][0]["message"] == \
        "Not created: the role it copies, splktest_no_such_role, was not found."
    assert name not in [r["name"] for r in ea.model(splunk)["roles"]]


def test_a_new_role_and_an_existing_role_importing_it_in_one_save(splunk, sandbox):
    importer = sandbox.create_role(label="easyadmin_importer")
    fresh = new_name("easyadmin_fresh")
    summary = create(splunk, sandbox, [{"name": fresh, "clone_of": None}], [
        ea.grant(fresh, "user", field="imported_roles"),
        ea.grant(importer, fresh, field="imported_roles"),
    ])
    assert {r["role"]: r["status"] for r in summary["results"]} == {fresh: "created", importer: "updated"}
    assert ea.as_set(ea.role_content(splunk, fresh)["imported_roles"]) == {"user"}
    assert ea.as_set(ea.role_content(splunk, importer)["imported_roles"]) == {fresh}


def test_two_new_roles_that_import_each_other_in_a_chain(splunk, sandbox):
    first, second = new_name("easyadmin_first"), new_name("easyadmin_second")
    summary = create(splunk, sandbox, [{"name": first, "clone_of": None}, {"name": second, "clone_of": None}],
                     [ea.grant(first, second, field="imported_roles")])
    assert summary["created"] == 2 and summary["failed"] == 0, summary
    assert ea.as_set(ea.role_content(splunk, first)["imported_roles"]) == {second}


def test_a_name_that_exists_leaves_that_role_alone_and_blocks_importers(splunk, sandbox):
    taken = sandbox.create_role(label="easyadmin_taken", srchIndexesAllowed="main")
    importer = sandbox.create_role(label="easyadmin_blocked")
    other = sandbox.create_role(label="easyadmin_other")
    before = {name: ea.role_content(splunk, name) for name in (taken, importer)}

    summary = create(splunk, sandbox, [{"name": taken, "clone_of": None}], [
        ea.grant(taken, "web"),
        ea.setting(taken, "srchJobsQuota", "9", ""),
        ea.grant(importer, taken, field="imported_roles"),
        ea.grant(other, "main"),
    ])
    by_role = {r["role"]: r for r in summary["results"]}
    assert by_role[taken]["status"] == "error"
    assert by_role[taken]["message"].startswith("Not created: ")
    assert "already exists" in by_role[taken]["message"]
    assert by_role[importer]["message"] == "Not saved: it would import %s, which could not be created." % taken
    assert by_role[other]["status"] == "updated"
    # Byte for byte: nothing staged for the name reached the role that holds it.
    assert {name: ea.role_content(splunk, name) for name in (taken, importer)} == before


def test_the_defaults_a_refusal_lists_last_are_what_splunk_gives_a_new_role(splunk, sandbox):
    """Item 229: NEW_ROLE_DEFAULTS is what a role created bare reads back, on this Splunk."""
    name = new_name("easyadmin_bare_defaults")
    sandbox.track("role", name)
    assert ea.submit_json(splunk, {"new_roles": [{"name": name, "clone_of": None}]})["created"] == 1
    content = ea.role_content(splunk, name)
    for field, value in core.NEW_ROLE_DEFAULTS.items():
        assert core.as_text(content.get(field)) == value, (field, content.get(field))


def test_a_user_who_may_only_grant_can_clone_a_role_whose_copies_are_all_defaults(splunk, sandbox):
    """Item 229: the refusal says the default values cannot be the cause; here they are sent alone."""
    source = sandbox.create_role(label="easyadmin_plainsrc", imported_roles="user")
    copied = core._clone_fields(ea.role_content(splunk, source))
    # The clone sends copied values, and every one of them is a new role's default.
    assert copied and all(core.NEW_ROLE_DEFAULTS.get(k) == core.as_text(v) for k, v in copied.items()), copied
    grantor = sandbox.create_role(label="easyadmin_grantor", imported_roles="user",
                                  capabilities="edit_roles_grantable", grantable_roles="user")
    splunk.request("POST", "/services/authorization/roles/%s" % grantor,
                   {"grantable_roles": ["user", source]})
    user, password = sandbox.create_user(roles=[grantor], label="easyadmin_grantor")
    name = new_name("easyadmin_defclone")
    summary = create(splunk.as_user(user, password), sandbox, [{"name": name, "clone_of": source}],
                     [ea.grant(name, "user", field="imported_roles")])
    # Only the create is the claim: splunkd accepted the copied defaults from this user.
    assert not summary["results"][0]["message"].startswith("Not created"), summary
    assert name in [r["name"] for r in ea.model(splunk)["roles"]], summary


def test_a_user_who_may_only_grant_cannot_clone_a_role_that_denies_an_index(splunk, sandbox):
    """Splunk's own checks decide: the clone's hidden deny list is not silently dropped."""
    source = sandbox.create_role(label="easyadmin_deny", imported_roles="user", srchIndexesDisallowed="_audit")
    grantor = sandbox.create_role(label="easyadmin_grantor", imported_roles="user",
                                  capabilities="edit_roles_grantable", grantable_roles="user")
    # The grantor must see the source to clone it: let it import-grant the source.
    splunk.request("POST", "/services/authorization/roles/%s" % grantor,
                   {"grantable_roles": ["user", source]})
    user, password = sandbox.create_user(roles=[grantor], label="easyadmin_grantor")
    client = splunk.as_user(user, password)
    name = new_name("easyadmin_denied")
    summary = create(client, sandbox, [{"name": name, "clone_of": source}],
                     [ea.grant(name, "user", field="imported_roles")])
    assert summary["failed"] == 1 and summary["created"] == 0, summary
    message = summary["results"][0]["message"]
    assert message.startswith('Not created: Splunk refused to create the clone of "%s".' % source), summary
    # Item 194: the refusal names the copied hidden attribute and keeps splunkd's own words.
    assert "srchIndexesDisallowed=_audit" in message, summary
    assert "Ask someone with edit_roles" in message and "Splunk said: " in message, summary
    # Item 229: the values every new role already has come after the one that can be the cause.
    own, _, defaults = message.partition("every new role already has")
    assert "srchIndexesDisallowed=_audit" in own and "queuedSearchQuota" not in own, summary
    assert "queuedSearchQuota=0" in defaults and "srchAllowAdvancedCron=1" in defaults, summary
    assert name not in [r["name"] for r in ea.model(splunk)["roles"]]
    # What it may do works: a plain role importing user.
    plain = new_name("easyadmin_plain")
    done = create(client, sandbox, [{"name": plain, "clone_of": None}],
                  [ea.grant(plain, "user", field="imported_roles")])
    assert done["results"][0]["status"] == "created", done
