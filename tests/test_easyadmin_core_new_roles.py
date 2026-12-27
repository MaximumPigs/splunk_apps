"""Unit tests for creating and cloning roles (item 181): easyadmin_core's new_roles handling.

The fake gateway behaves like the splunkd observed on 10.6.1: a create adds the five
capabilities Splunk gives every new role, and a name already held is refused with a 409.
"""

import json
import logging

import pytest

import easyadmin_core as core
from test_easyadmin_core import FakeGateway, grant, setting

DEFAULTS = ["edit_own_objects", "list_all_objects", "run_collect", "run_mcollect", "schedule_rtsearch"]


class CreatingGateway(FakeGateway):
    def __init__(self, *args, **kwargs):
        self.refuse_create = set(kwargs.pop("refuse_create", ()))
        self.hidden_hold = set(kwargs.pop("hold", ()))  # names splunkd holds that the caller cannot see
        # {name: app}: the default app a deleted role of that name left in user preferences. splunkd
        # gives it to a role created again with no default app (observed on 10.6.1, item 360).
        self.leftover = dict(kwargs.pop("leftover", {}))
        super(CreatingGateway, self).__init__(*args, **kwargs)
        self.calls = []

    def get_role(self, name):
        self.calls.append(("get", name))
        return super(CreatingGateway, self).get_role(name)

    def update_role(self, name, fields):
        self.calls.append(("update", name))
        super(CreatingGateway, self).update_role(name, fields)

    def create_role(self, name, fields):
        self.calls.append(("create", name))
        if name in self.roles or name in self.hidden_hold:
            raise core.GatewayError("Role '%s' already exists. Keeping original role" % name, status=409)
        if name in self.refuse_create:
            raise core.GatewayError("Current user doesn't have permission to add index _audit", status=403)
        content = dict(fields)
        content["capabilities"] = DEFAULTS + [c for c in core.as_list(fields.get("capabilities"))
                                              if c not in DEFAULTS]
        if name in self.leftover and not fields.get("defaultApp"):
            content["defaultApp"] = self.leftover[name]
        self.writes.append((name, dict(fields)))
        self.roles[name] = content


def new(name, clone_of=None):
    return {"name": name, "clone_of": clone_of}


# ------------------------------------------------------------ validation

@pytest.mark.parametrize("raw, fragment", [
    ([new("Bad")], "lower case"),
    ([new("a:b")], "lower-case letters"),
    ([new("a b")], "lower-case letters"),
    ([new("")], "name"),
    ([new("_x")], "lower-case letters"),
    ([new("x" * 101)], "at most 100"),
    ([new("a"), new("a")], "twice"),
    ([new("a", clone_of=5)], "clone_of"),
    ([new("a", clone_of="b"), new("b")], "another new role"),
    ([new("a", clone_of=" x")], "clone_of"),
    ([new("a", clone_of="x\ny")], "control characters"),
    ([new("a", clone_of="")], "clone_of"),
    ([{"name": "a", "clone_of": None, "extra": 1}], "not a new role field"),
    (["a"], "not an object"),
    ("a", "must be a list"),
    ([new("n%d" % i) for i in range(core.MAX_NEW_ROLES + 1)], "at most 100 new roles"),
])
def test_parse_new_roles_refuses(raw, fragment):
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_new_roles(raw)
    assert fragment in str(caught.value)
    assert caught.value.status == 400


def test_parse_new_roles_accepts_the_allowed_characters():
    assert core.parse_new_roles([new("a.b-c_1"), new("0x", "user")]) == [new("a.b-c_1"), new("0x", "user")]
    assert core.parse_new_roles(None) == []
    assert core.parse_new_roles([new("x" * 100)])[0]["name"] == "x" * 100


def test_a_request_of_new_roles_with_no_changes_is_valid_and_both_empty_is_not():
    gateway = CreatingGateway({"user": {}})
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("fresh")])
    assert summary["created"] == 1 and "fresh" in gateway.roles
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [], raw_new_roles=[])
    assert "No changes were submitted." in str(caught.value)


def test_a_revoke_on_a_new_role_is_refused_and_nothing_is_written():
    gateway = CreatingGateway({"user": {}})
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [grant("fresh", "main", on=False)], raw_new_roles=[new("fresh")])
    assert "revoke" in str(caught.value) and caught.value.status == 400
    assert gateway.calls == []


def test_a_hidden_attribute_in_changes_is_still_refused():
    gateway = CreatingGateway({"user": {}})
    with pytest.raises(core.EasyAdminError):
        core.submit_changes(gateway, [grant("fresh", "_audit", field="srchIndexesDisallowed")],
                            raw_new_roles=[new("fresh")])
    assert gateway.calls == []


# --------------------------------------------------------------- routing

def test_extract_request_reads_new_roles_from_json_and_form_bodies():
    body = {"new_roles": [new("a")], "changes": [grant("a", "main")]}
    assert core.extract_request(json.dumps(body)) == ([new("a")], [grant("a", "main")], None)
    from urllib.parse import urlencode
    form = urlencode({"new_roles": json.dumps([new("a")]), "changes": json.dumps([grant("a", "main")])})
    assert core.extract_request(form) == ([new("a")], [grant("a", "main")], None)
    # No changes field at all is fine when roles are being created.
    assert core.extract_request(json.dumps({"new_roles": [new("a")]})) == ([new("a")], [], None)
    assert core.extract_request(json.dumps({"changes": [grant("a", "main")]})) == (None, [grant("a", "main")], None)


def test_handle_request_post_creates_a_role():
    gateway = CreatingGateway({"user": {}})
    body = json.dumps({"new_roles": [new("fresh")], "changes": [grant("fresh", "main")]})
    status, payload = core.handle_request("POST", body, gateway, user="alice")
    assert status == 200
    assert payload["created"] == 1
    assert gateway.roles["fresh"]["srchIndexesAllowed"] == ["main"]


def test_the_model_lists_what_a_clone_copies():
    model = core.read_model(FakeGateway({"user": {}}))
    assert model["clone_copies"] == list(core.CLONE_COPIES)
    assert "srchIndexesDisallowed" in model["clone_copies"]
    assert not any(name.startswith("imported_") or "implicit" in name for name in core.CLONE_COPIES)


# ----------------------------------------------------------------- apply

def test_creates_come_first_then_finishes_then_existing_roles():
    gateway = CreatingGateway({"user": {"srchIndexesAllowed": ["main"]}})
    summary = core.submit_changes(gateway, [
        grant("user", "web"), grant("a", "main"), grant("b", "main")],
        raw_new_roles=[new("a"), new("b")])
    order = [(kind, name) for kind, name in gateway.calls if kind in ("create", "update")]
    assert order == [("create", "a"), ("create", "b"), ("update", "user")]
    assert [r["role"] for r in summary["results"]] == ["a", "b", "user"]
    assert [r["status"] for r in summary["results"]] == ["created", "created", "updated"]
    assert summary["created"] == 2 and summary["updated"] == 1 and summary["failed"] == 0


def test_a_plain_new_role_is_created_with_its_staged_values_and_keeps_splunks_defaults():
    gateway = CreatingGateway({"user": {}})
    core.submit_changes(gateway, [
        grant("fresh", "search", field="capabilities"),
        grant("fresh", "main"),
        setting("fresh", "srchJobsQuota", "5", ""),
        setting("fresh", "srchFederatedProvidersAllowed", [], []),
    ], raw_new_roles=[new("fresh")])
    assert gateway.writes == [("fresh", {
        "capabilities": ["search"], "srchIndexesAllowed": ["main"],
        "srchJobsQuota": "5", "srchFederatedProvidersAllowed": []})]
    assert gateway.roles["fresh"]["capabilities"] == DEFAULTS + ["search"]


def test_a_clone_ends_with_exactly_the_staged_capabilities():
    gateway = CreatingGateway({"power": {"capabilities": ["search"]}})
    core.submit_changes(gateway, [grant("copy", "search", field="capabilities")],
                        raw_new_roles=[new("copy", "power")])
    assert gateway.roles["copy"]["capabilities"] == ["search"]
    assert gateway.roles["power"]["capabilities"] == ["search"]


def test_a_clone_with_no_staged_capabilities_ends_with_none():
    gateway = CreatingGateway({"power": {}})
    core.submit_changes(gateway, [grant("copy", "main")], raw_new_roles=[new("copy", "power")])
    assert gateway.roles["copy"]["capabilities"] == []


def test_a_clone_create_carries_the_sources_hidden_attributes_read_at_save_time():
    source = {
        "srchIndexesDisallowed": ["_audit"], "grantable_roles": ["user"],
        "kvstore_create.deny_list": ["foo"], "kvstore_update.deny_list": [],
        "queuedSearchQuota": "0", "srchAllowAdvancedCron": True,
        "federatedProviders": [],
        "imported_srchIndexesAllowed": ["main"], "kvstore_create.implicit_deny_list": ["x"],
        "imported_roles": ["user"], "eai:acl": {}, "srchJobsQuota": "9",
    }
    gateway = CreatingGateway({"power": source})
    # The source changes between the page load and the save: the later value is the one sent.
    gateway.roles["power"]["srchIndexesDisallowed"] = ["_audit", "_internal"]
    core.submit_changes(gateway, [grant("copy", "user", field="imported_roles")],
                        raw_new_roles=[new("copy", "power")])
    sent = dict(gateway.writes[0][1])
    assert sent["srchIndexesDisallowed"] == ["_audit", "_internal"]
    assert sent["grantable_roles"] == ["user"]
    assert sent["kvstore_create.deny_list"] == ["foo"]
    assert sent["queuedSearchQuota"] == "0" and sent["srchAllowAdvancedCron"] == "1"
    assert sent["imported_roles"] == ["user"]
    for never in ("federatedProviders", "kvstore_update.deny_list", "imported_srchIndexesAllowed",
                  "kvstore_create.implicit_deny_list", "eai:acl", "srchJobsQuota"):
        assert never not in sent


def test_a_source_that_has_gone_stops_the_clone_and_nothing_is_created():
    gateway = CreatingGateway({"user": {}})
    summary = core.submit_changes(gateway, [grant("copy", "main")], raw_new_roles=[new("copy", "gone")])
    assert "copy" not in gateway.roles
    assert summary["results"] == [{
        "role": "copy", "status": "error",
        "message": "Not created: the role it copies, gone, was not found."}]
    assert summary["failed"] == 1 and summary["created"] == 0


def test_a_new_role_that_imports_another_new_role_gets_the_import_after_both_exist():
    gateway = CreatingGateway({"user": {}})
    core.submit_changes(gateway, [
        grant("a", "b", field="imported_roles"), grant("a", "user", field="imported_roles")],
        raw_new_roles=[new("a"), new("b")])
    created_a = next(fields for name, fields in gateway.writes if name == "a")
    assert created_a["imported_roles"] == ["user"]
    assert sorted(gateway.roles["a"]["imported_roles"]) == ["b", "user"]


def test_an_existing_role_can_import_a_role_created_in_the_same_save():
    gateway = CreatingGateway({"user": {}})
    core.submit_changes(gateway, [grant("user", "fresh", field="imported_roles")],
                        raw_new_roles=[new("fresh")])
    assert [kind for kind, _ in gateway.calls if kind in ("create", "update")] == ["create", "update"]
    assert gateway.roles["user"]["imported_roles"] == ["fresh"]


def test_a_409_writes_nothing_to_the_role_that_holds_the_name_and_blocks_its_importers():
    gateway = CreatingGateway({"user": {}, "other": {"srchIndexesAllowed": ["main"]}}, hold=["taken"])
    summary = core.submit_changes(gateway, [
        grant("taken", "web"),
        grant("user", "taken", field="imported_roles"),
        grant("other", "web"),
    ], raw_new_roles=[new("taken")])
    by_role = {r["role"]: r for r in summary["results"]}
    assert by_role["taken"]["status"] == "error"
    assert by_role["taken"]["message"] == "Not created: Role 'taken' already exists. Keeping original role"
    assert by_role["user"]["status"] == "error"
    assert by_role["user"]["message"] == "Not saved: it would import taken, which could not be created."
    assert by_role["other"]["status"] == "updated"
    assert "taken" not in gateway.roles
    assert gateway.roles["user"] == {}
    assert [name for name, _ in gateway.writes] == ["other"]


def test_the_other_new_roles_are_still_created_when_one_is_refused():
    gateway = CreatingGateway({"user": {}}, refuse_create=["bad"])
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("bad"), new("good")])
    assert [r["status"] for r in summary["results"]] == ["error", "created"]
    assert "good" in gateway.roles and "bad" not in gateway.roles
    assert "doesn't have permission to add index _audit" in summary["results"][0]["message"]


def test_a_new_role_importing_a_role_that_could_not_be_created_is_flagged_but_still_made():
    gateway = CreatingGateway({"user": {}}, refuse_create=["bad"])
    summary = core.submit_changes(gateway, [grant("good", "bad", field="imported_roles")],
                                  raw_new_roles=[new("good"), new("bad")])
    by_role = {r["role"]: r for r in summary["results"]}
    assert by_role["good"]["status"] == "error" and by_role["good"]["created"] is True
    assert "bad" in by_role["good"]["message"] and "good" in gateway.roles
    assert "imported_roles" not in gateway.roles["good"] or "bad" not in gateway.roles["good"]["imported_roles"]


def test_a_finish_failure_is_an_error_marked_created():
    class Failing(CreatingGateway):
        def update_role(self, name, fields):
            raise core.GatewayError("update refused", status=403)

    gateway = Failing({"power": {}})
    summary = core.submit_changes(gateway, [grant("copy", "main")], raw_new_roles=[new("copy", "power")])
    result = summary["results"][0]
    assert result["status"] == "error" and result["created"] is True
    assert result["message"].startswith("Created, but not everything was saved: update refused")
    assert "Settings > Roles" in result["message"]
    assert summary["failed"] == 1 and summary["created"] == 0


def test_each_create_and_refusal_is_logged(caplog):
    gateway = CreatingGateway({"power": {}}, refuse_create=["bad"])
    with caplog.at_level(logging.INFO, logger="easyadmin"):
        core.submit_changes(gateway, [grant("copy", "main")],
                            raw_new_roles=[new("copy", "power"), new("bad"), new("plain")], user="alice")
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "user=alice role=copy created (clone of power)" in text
    assert "user=alice role=plain created {}" in text
    assert "user=alice role=bad create refused: status=403" in text


@pytest.mark.parametrize("raw, expected", [
    ("[HTTP 403] Client is not authorized to perform requested action; "
     "https://127.0.0.1:8089/services/authorization/roles?output_mode=json",
     "[HTTP 403] Client is not authorized to perform requested action"),
    ("Role x was not found.", "Role x was not found."),
    ("see https://example.com/docs for more; it failed", "see https://example.com/docs for more; it failed"),
    ("a; http://x b", "a; http://x b"),
    ("refused; http://x/y", "refused"),
    ("; http://x" * 2000, "; http://x" * 1999),
])
def test_plain_refusal_drops_the_management_url_only(raw, expected):
    assert core.plain_refusal(raw) == expected


# --------------------------------------------- role names that would leave their path segment

@pytest.mark.parametrize("bad", [".", "..", "a\ud800"])
def test_a_clone_of_dot_or_dot_dot_is_refused_before_any_request(bad):
    """quote(safe="") leaves "." and ".." alone, so they would climb out of roles/<name>."""
    gateway = CreatingGateway({"user": {}})
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [], raw_new_roles=[new("fresh", clone_of=bad)])
    assert "is not a role name" in str(caught.value) and caught.value.status == 400
    assert gateway.calls == []


@pytest.mark.parametrize("bad, words", [
    (".", "is not a role name"), ("..", "is not a role name"), ("user\nrole=admin", "is not a role name"),
    ("a\x7fb", "is not a role name"),
    # Half a surrogate pair is refused by the check every value of a change gets, before the name's own.
    ("a\ud800", "Change 2: role contains a character that is not valid text."),
])
def test_a_change_to_a_role_named_dot_dot_or_with_a_control_character_is_refused(bad, words):
    gateway = CreatingGateway({"user": {}})
    for change in (grant(bad, "main"), setting(bad, "srchJobsQuota", "3", "")):
        with pytest.raises(core.EasyAdminError) as caught:
            core.submit_changes(gateway, [grant("user", "main"), change])
        assert words in str(caught.value) and caught.value.status == 400
    assert gateway.calls == []


# ------------------------------------------- item 194: a refused clone names what it copied

GENERIC_403 = "[HTTP 403] Client is not authorized to perform requested action"


class RefusingGateway(CreatingGateway):
    """create_role answers the generic 403 splunkd gave a grant-only user (observed on 10.6.1)."""

    def create_role(self, name, fields):
        self.calls.append(("create", name))
        raise core.GatewayError(GENERIC_403, status=403)


def test_a_403_on_a_clone_names_the_copied_attributes_and_what_to_do():
    gateway = RefusingGateway({"deny": {"srchIndexesDisallowed": ["_audit"], "grantable_roles": ["user"],
                                        "srchJobsQuota": "9"}})
    summary = core.submit_changes(gateway, [grant("copy", "user", field="imported_roles")],
                                  raw_new_roles=[new("copy", "deny")])
    message = summary["results"][0]["message"]
    assert summary["results"][0]["status"] == "error"
    assert message.startswith('Not created: Splunk refused to create the clone of "deny".')
    assert 'more permissive than "deny".' in message  # names are quoted inside the sentence
    assert "srchIndexesDisallowed=_audit" in message and "grantable_roles=user" in message
    assert "srchJobsQuota" not in message  # not a copied attribute
    assert "edit_roles" in message and "new role" in message
    assert message.endswith("Splunk said: " + GENERIC_403)
    # Nothing is sent again without the copied attributes: one create, no weaker clone.
    assert [kind for kind, _ in gateway.calls if kind == "create"] == ["create"]
    assert "copy" not in gateway.roles


def test_a_403_on_a_clone_lists_values_every_new_role_has_after_the_others():
    # Item 229: the three values a fresh role already holds cannot be why Splunk refused.
    gateway = RefusingGateway({"deny": {
        "srchIndexesDisallowed": ["_audit"], "queuedSearchQuota": "0",
        "srchMinScheduleInterval": "0", "srchAllowAdvancedCron": "1"}})
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("copy", "deny")])
    message = summary["results"][0]["message"]
    first, _, rest = message.partition("every new role already has")
    assert "srchIndexesDisallowed=_audit" in first
    for name in ("queuedSearchQuota=0", "srchMinScheduleInterval=0", "srchAllowAdvancedCron=1"):
        assert name not in first and name in rest, message
    assert rest.index("queuedSearchQuota=0") < rest.index("Splunk said: ")
    assert message.endswith("Splunk said: " + GENERIC_403)
    assert [kind for kind, _ in gateway.calls if kind == "create"] == ["create"]


def test_a_default_looking_name_with_another_value_is_listed_with_the_others():
    message = core.clone_refusal_message(
        "deny", OrderedDictOf(queuedSearchQuota="5", srchMinScheduleInterval="0", srchAllowAdvancedCron="0"),
        GENERIC_403)
    head = message.split("every new role already has")[0]
    assert "queuedSearchQuota=5" in head and "srchAllowAdvancedCron=0" in head
    assert "srchMinScheduleInterval=0" not in head
    assert "srchMinScheduleInterval=0" in message


def test_when_every_copied_value_is_a_default_they_are_all_listed_as_before():
    copied = OrderedDictOf(queuedSearchQuota="0", srchMinScheduleInterval="0", srchAllowAdvancedCron="1")
    message = core.clone_refusal_message("deny", copied, GENERIC_403)
    assert "every new role already has" not in message
    assert ("copies these hidden attributes from it: queuedSearchQuota=0; srchMinScheduleInterval=0; "
            "srchAllowAdvancedCron=1.") in message


def test_without_a_default_among_them_the_message_has_no_second_list():
    message = core.clone_refusal_message("deny", OrderedDictOf(grantable_roles=["user"]), GENERIC_403)
    assert "every new role already has" not in message and "grantable_roles=user" in message


def test_the_defaults_are_only_attributes_a_clone_copies():
    assert set(core.NEW_ROLE_DEFAULTS) <= set(core.CLONE_COPIES)


def test_a_403_on_a_clone_with_nothing_copied_keeps_the_plain_message():
    gateway = RefusingGateway({"plain": {"srchJobsQuota": "9"}})
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("copy", "plain")])
    assert summary["results"][0]["message"] == "Not created: " + GENERIC_403


def test_a_refusal_other_than_403_on_a_clone_keeps_the_plain_message():
    gateway = CreatingGateway({"deny": {"srchIndexesDisallowed": ["_audit"]}}, hold=["copy"])
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("copy", "deny")])
    assert summary["results"][0]["message"] == \
        "Not created: Role 'copy' already exists. Keeping original role"


def test_a_403_on_a_plain_new_role_keeps_the_plain_message():
    gateway = RefusingGateway({"user": {}})
    summary = core.submit_changes(gateway, [], raw_new_roles=[new("fresh")])
    assert summary["results"][0]["message"] == "Not created: " + GENERIC_403


def test_a_403_while_reading_the_source_keeps_the_plain_message():
    class NoRead(CreatingGateway):
        def get_role(self, name):
            raise core.GatewayError(GENERIC_403, status=403)

    summary = core.submit_changes(NoRead({"deny": {}}), [], raw_new_roles=[new("copy", "deny")])
    assert summary["results"][0]["message"] == "Not created: " + GENERIC_403


def test_long_copied_values_are_shortened_in_the_refusal():
    many = ["index_%03d" % number for number in range(200)]
    message = core.clone_refusal_message("deny", OrderedDictOf(srchIndexesDisallowed=many), GENERIC_403)
    assert "srchIndexesDisallowed=index_000" in message
    assert "index_199" not in message and "..." in message
    assert len(message) < 1500


def OrderedDictOf(**fields):
    return core.OrderedDict(fields)
