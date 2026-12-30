"""Unit tests for easyadmin_core: the role model and bulk updates.

The module imports nothing from Splunk; splunkd is replaced by FakeGateway,
which holds roles in memory and records every write.
"""

import json

import pytest

import easyadmin_core as core


class FakeGateway(object):
    """An in-memory stand-in for easyadmin_rest.SplunkdGateway."""

    def __init__(self, roles=None, indexes=None, capabilities=(),
                 user_capabilities=("edit_roles",), user_roles=("admin",), refuse=(),
                 default_roles=(), apps=("search", "launcher"), apps_error=None,
                 prefs=(), prefs_error=None, refuse_default_app=()):
        self.roles = {name: dict(content) for name, content in (roles or {}).items()}
        self.indexes = list(indexes or [])
        self.capabilities = list(capabilities)
        self.context = {"capabilities": list(user_capabilities), "roles": list(user_roles)}
        self.refuse = set(refuse)  # role names splunkd will not let us write
        self.writes = []
        self.default_roles = set(default_roles)  # roles a default authorize.conf defines
        self.apps = list(apps)
        self.apps_error = apps_error
        self.list_apps_calls = 0
        # user-prefs stanzas as list_role_prefs returns them, [{"name": "role_x", "acl": {...}}].
        self.prefs = list(prefs)
        self.prefs_error = prefs_error
        self.prefs_delete_error = None
        self.list_prefs_calls = 0
        # Roles whose defaultApp splunkd refuses with 403. Like splunkd (observed on 10.6.1) the
        # other attributes of the same request are written first and the refusal comes after.
        self.refuse_default_app = set(refuse_default_app)

    def list_role_prefs(self):
        self.list_prefs_calls += 1
        if self.prefs_error:
            raise self.prefs_error
        return list(self.prefs)

    def role_prefs_acl(self, role):
        if self.prefs_error:
            raise self.prefs_error
        for entry in self.prefs:
            if entry["name"] == "role_" + role:
                return entry["acl"]
        return None

    # One stanza with its content, as SplunkdGateway.role_prefs returns it; an entry of
    # ``prefs`` without "content" is a stanza that sets nothing.
    def role_prefs(self, role):
        if self.prefs_error:
            raise self.prefs_error
        for entry in self.prefs:
            if entry["name"] == "role_" + role:
                return {"acl": entry["acl"], "content": entry.get("content", {})}
        return None

    def delete_role_prefs(self, role):
        if self.prefs_delete_error:
            raise self.prefs_delete_error
        self.prefs = [entry for entry in self.prefs if entry["name"] != "role_" + role]

    def list_roles(self):
        return [{"name": name, "content": content} for name, content in self.roles.items()]

    def list_indexes(self):
        return [{"name": name, "content": {"datatype": "event", "disabled": False}}
                for name in self.indexes]

    def list_capabilities(self):
        return self.capabilities

    def list_apps(self):
        self.list_apps_calls += 1
        if self.apps_error:
            raise self.apps_error
        return [{"name": name, "content": {}} for name in self.apps]

    def current_context(self):
        return self.context

    def get_role(self, name):
        if name not in self.roles:
            raise core.GatewayError("Role %s was not found." % name, status=404)
        return self.roles[name]

    def default_role_names(self):
        return set(self.default_roles)

    def update_role(self, name, fields):
        if name in self.refuse:
            raise core.GatewayError("You do not have permission to edit %s." % name, status=403)
        refused = "defaultApp" in fields and name in self.refuse_default_app
        written = {key: value for key, value in fields.items() if not refused or key != "defaultApp"}
        if written:
            self.writes.append((name, dict(written)))
            self.roles[name].update(written)
        if refused:
            raise core.GatewayError("User 'u' cannot write: /nobody/user-prefs/user-prefs/role_%s "
                                    "{ read : [ * ], write : [ admin ] }" % name, status=403)


def grant(role, item, on=True, field="srchIndexesAllowed"):
    return {"role": role, "field": field, "item": item, "grant": on}


def setting(role, field, value, previous):
    return {"role": role, "field": field, "value": value, "previous": previous}


def tab(model, tab_id):
    return next(t for t in model["tabs"] if t["id"] == tab_id)


def model(roles, indexes=(), capabilities=(), **context):
    return core.read_model(FakeGateway(roles, indexes, capabilities, **context))


# ------------------------------------------------------------------ helpers

@pytest.mark.parametrize("value, expected", [
    (None, []),
    ("", []),
    ("main", ["main"]),  # splunkd sends a lone value as a bare string
    (["main", "", None, "web"], ["main", "web"]),
])
def test_as_list_normalises_rest_values(value, expected):
    assert core.as_list(value) == expected


@pytest.mark.parametrize("value, expected", [
    (None, ""), ("", ""), ("10", "10"), (10, "10"), (True, "1"), (["a", "b"], "a,b"),
])
def test_as_text_normalises_rest_values(value, expected):
    assert core.as_text(value) == expected


@pytest.mark.parametrize("pattern, index, expected", [
    ("main", "main", True),
    ("main", "main2", False),
    ("*", "main", True),
    ("web*", "web_prod", True),
    ("web*", "myweb", False),
    ("*_prod", "web_prod", True),
    # Splunk's rule: a pattern must itself start with _ to reach internal indexes.
    ("*", "_internal", False),
    ("_*", "_internal", True),
    ("_*", "main", False),
    # Regex metacharacters in a name are literal.
    ("a.c*", "abc", False),
    ("a.c*", "a.c1", True),
])
def test_pattern_matches(pattern, index, expected):
    assert core.pattern_matches(pattern, index) is expected


# -------------------------------------------------------------------- model

def test_model_has_every_tab_in_order():
    m = model({"user": {}})
    assert [(t["id"], t["type"]) for t in m["tabs"]] == [
        ("indexes", "matrix"), ("capabilities", "matrix"), ("inheritance", "matrix"),
        ("providers", "settings"), ("restrictions", "settings"), ("resources", "settings"),
    ]
    assert [f["name"] for f in tab(m, "indexes")["fields"]] == [
        "srchIndexesAllowed", "srchIndexesDefault"]


def test_every_edited_attribute_appears_once():
    names = list(core.MATRIX_FIELDS) + list(core.SETTING_KINDS)
    assert len(names) == len(set(names))
    # Exactly what Splunk Web's role editor can change on 10.6.1 (observed tab
    # by tab; see the README). Anything else must be refused.
    assert set(names) == EDITOR_ATTRIBUTES


# What Settings > Roles > Edit Role exposes on 10.6.1, by editor tab.
EDITOR_ATTRIBUTES = {
    "imported_roles",                                                # Inheritance
    "capabilities",                                                  # Capabilities
    "srchIndexesAllowed", "srchIndexesDefault",                      # Indexes
    "srchFederatedProvidersAllowed", "srchFederatedProvidersDefault",  # Providers
    "srchFilter",                                                    # Restrictions
    "defaultApp", "cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota",  # Resources
    "srchJobsQuota", "rtSrchJobsQuota", "srchTimeWin", "srchTimeEarliest", "srchDiskQuota",
}

# Writable through authorization/roles, but not offered by the role editor.
NOT_IN_EDITOR = (
    "srchIndexesDisallowed", "deleteIndexesAllowed", "grantable_roles", "queuedSearchQuota",
    "srchMinScheduleInterval", "srchAllowAdvancedCron", "federatedProviders",
    "fieldFilterExemption", "kvstore_create.deny_list", "kvstore_create.implicit_deny_list",
    "kvstore_update.deny_list", "kvstore_update.implicit_deny_list",
    "kvstore_delete.deny_list", "kvstore_delete.implicit_deny_list",
)


@pytest.mark.parametrize("field", NOT_IN_EDITOR)
def test_attributes_the_role_editor_lacks_are_refused(field):
    """The app never does more than Splunk Web's role editor, as a grant or a setting."""
    for change in (grant("user", "x", field=field), setting("user", field, "1", "0"),
                   setting("user", field, ["x"], [])):
        with pytest.raises(core.EasyAdminError) as caught:
            core.parse_changes([change])
        assert "not a role attribute this app edits" in str(caught.value)
        assert caught.value.status == 400


def test_attributes_the_role_editor_lacks_are_not_shown():
    m = model({"user": {field: "x" for field in NOT_IN_EDITOR}})
    shown = [f["name"] for t in m["tabs"] for f in t["fields"]]
    assert not set(shown) & set(NOT_IN_EDITOR)


def test_index_tab_columns_include_wildcards_and_unknown_names():
    """Entries a role holds that are not real indexes still get a column to untick."""
    t = tab(model({"power": {"srchIndexesAllowed": ["*", "retired_idx", "main"]}},
                  ["main", "_internal"]), "indexes")
    assert [(c["name"], c["kind"]) for c in t["columns"]] == [
        ("*", "wildcard"), ("main", "known"), ("_internal", "known"), ("retired_idx", "unknown")]
    assert t["columns"][2]["internal"] is True
    assert t["cells"]["power"]["srchIndexesAllowed"]["explicit"] == ["*", "retired_idx", "main"]


def test_index_tab_explains_wildcard_and_inherited_access():
    t = tab(model({
        "analyst": {
            "srchIndexesAllowed": ["web*"],
            "imported_srchIndexesAllowed": ["main", "_*"],
            "imported_roles": ["user"],
        },
        "user": {"srchIndexesAllowed": ["main", "_*"]},
    }, ["main", "web_prod", "_internal", "secure"]), "indexes")
    assert t["cells"]["analyst"]["srchIndexesAllowed"]["effective"] == {
        "main": "Inherited from imported role user",
        "_*": "Inherited from imported role user",
        "web_prod": "Matched by wildcard web* on this role",
        "_internal": "Matched by wildcard _* inherited from imported role user",
    }


def reasons(roles, role, field="capabilities", indexes=(), capabilities=()):
    """The reasons one role's cells give, on the tab that holds ``field``."""
    name = "capabilities" if field == "capabilities" else "indexes"
    return tab(model(roles, list(indexes), capabilities=list(capabilities)), name)["cells"][role][field]["effective"]


def test_the_reason_names_the_listing_role_and_the_import_it_comes_through():
    """admin -> power -> can_delete: can_delete is where the capability is taken away."""
    roles = {
        "admin": {"imported_roles": ["power"], "imported_capabilities": ["delete_by_keyword"]},
        "power": {"imported_roles": "can_delete", "imported_capabilities": ["delete_by_keyword"]},
        "can_delete": {"capabilities": ["delete_by_keyword"]},
    }
    assert reasons(roles, "admin") == {
        "delete_by_keyword": "Inherited from imported role can_delete (through power)"}
    assert reasons(roles, "power") == {"delete_by_keyword": "Inherited from imported role can_delete"}


def test_a_direct_import_is_named_without_a_route_although_another_import_reaches_it_too():
    roles = {
        "a": {"imported_roles": ["b", "c"], "imported_capabilities": ["x"]},
        "b": {"imported_roles": ["c"], "imported_capabilities": ["x"]},
        "c": {"capabilities": ["x"]},
    }
    assert reasons(roles, "a") == {"x": "Inherited from imported role c"}


def test_several_listing_roles_are_counted_and_direct_imports_come_first():
    # aa is further up and sorts first: the direct imports are still named before it.
    roles = {
        "r": {"imported_roles": ["c", "d", "e"],
              "imported_capabilities": ["one", "two", "three"]},
        "c": {"imported_roles": ["aa"], "capabilities": ["two"]},
        "d": {"capabilities": ["two", "three"]},
        "e": {"capabilities": ["three"]},
        "aa": {"capabilities": ["one", "two", "three"]},
    }
    assert reasons(roles, "r") == {
        "one": "Inherited from imported role aa (through c)",
        "two": "Inherited from imported role c and 2 others",
        "three": "Inherited from imported role d and 2 others",
    }
    del roles["aa"]["capabilities"][1]  # aa no longer lists "two"
    assert reasons(roles, "r")["two"] == "Inherited from imported role c and 1 other"


def test_the_first_import_listed_gives_the_route():
    roles = {
        "r": {"imported_roles": ["b", "c"], "imported_capabilities": ["x"]},
        "b": {"imported_roles": ["deep"]},
        "c": {"imported_roles": ["deep"]},
        "deep": {"capabilities": ["x"]},
    }
    assert reasons(roles, "r") == {"x": "Inherited from imported role deep (through b)"}


def test_a_wildcard_reason_counts_only_the_roles_that_list_that_wildcard():
    roles = {
        "a": {"imported_roles": ["b", "c", "d"], "imported_srchIndexesAllowed": ["w*", "web*"]},
        "b": {"srchIndexesAllowed": ["web*"]},
        "c": {"srchIndexesAllowed": ["web*"]},
        "d": {"srchIndexesAllowed": ["w*"]},
    }
    got = reasons(roles, "a", "srchIndexesAllowed", indexes=["web_prod"])
    # web* is b's, the first import: it is tried before w*, which splunkd lists first.
    assert got["web_prod"] == "Matched by wildcard web* inherited from imported role b and 1 other"
    assert got["w*"] == "Inherited from imported role d"


def test_a_role_listed_or_imported_twice_is_counted_once():
    roles = {
        "a": {"imported_roles": ["b", "b"], "imported_capabilities": ["x"]},
        "b": {"capabilities": ["x", "x"]},
    }
    assert reasons(roles, "a") == {"x": "Inherited from imported role b"}


def test_a_cycle_back_to_the_role_does_not_count_the_role_itself():
    roles = {
        "a": {"imported_roles": ["b"], "imported_capabilities": ["x", "y"]},
        "b": {"imported_roles": ["a"], "capabilities": ["y"]},
    }
    roles["a"]["capabilities"] = []
    assert reasons(roles, "a", capabilities=["x"]) == {
        "x": "Inherited from an imported role", "y": "Inherited from imported role b"}


def test_a_role_that_imports_itself_is_not_named_as_the_imported_role():
    roles = {"a": {"imported_roles": ["a"], "imported_capabilities": ["x"], "capabilities": []}}
    assert reasons(roles, "a", capabilities=["x"]) == {"x": "Inherited from an imported role"}


def test_an_inherited_entry_no_listed_role_holds_names_no_role():
    """splunkd reports it, but the role that lists it is not one this account is given."""
    roles = {"analyst": {"imported_roles": ["hidden"], "imported_srchIndexesAllowed": ["main", "web*"]}}
    assert reasons(roles, "analyst", "srchIndexesAllowed", indexes=["main", "web_prod"]) == {
        "main": "Inherited from an imported role",
        "web*": "Inherited from an imported role",
        "web_prod": "Matched by wildcard web* inherited from an imported role",
    }


def test_only_what_splunk_reports_as_imported_shades_a_cell():
    # b lists web*, but splunkd does not report it on a: nothing of a's is shaded by it.
    roles = {
        "a": {"imported_roles": ["b"], "imported_srchIndexesAllowed": []},
        "b": {"srchIndexesAllowed": ["web*"]},
    }
    assert reasons(roles, "a", "srchIndexesAllowed", indexes=["web_prod"]) == {}


def test_a_wildcard_with_a_listing_role_is_tried_before_one_no_listed_role_holds():
    roles = {
        "a": {"imported_roles": ["b", "hidden"], "imported_srchIndexesAllowed": ["*", "web*"]},
        "b": {"srchIndexesAllowed": ["web*"]},
    }
    got = reasons(roles, "a", "srchIndexesAllowed", indexes=["web_prod", "main"])
    assert got["web_prod"] == "Matched by wildcard web* inherited from imported role b"
    assert got["main"] == "Matched by wildcard * inherited from an imported role"


def test_capabilities_tab_lists_every_capability_and_marks_imported_ones():
    t = tab(model({"power": {"capabilities": ["schedule_search"],
                             "imported_roles": ["user"],
                             "imported_capabilities": ["search"]},
                   "user": {"capabilities": ["search"]}},
                  capabilities=["search", "schedule_search", "edit_roles"]), "capabilities")
    assert [c["name"] for c in t["columns"]] == ["edit_roles", "schedule_search", "search"]
    cell = t["cells"]["power"]["capabilities"]
    assert cell["explicit"] == ["schedule_search"]
    assert cell["effective"] == {"search": "Inherited from imported role user"}


def test_capabilities_tab_does_not_treat_names_as_wildcards():
    t = tab(model({"r": {"capabilities": ["*"]}}, capabilities=["search"]), "capabilities")
    assert ("*", "unknown") in [(c["name"], c["kind"]) for c in t["columns"]]
    assert t["cells"]["r"]["capabilities"]["effective"] == {}


def test_inheritance_tab_walks_the_import_chain():
    """admin -> power -> user: admin reaches user through power."""
    t = tab(model({
        "admin": {"imported_roles": ["power"]},
        "power": {"imported_roles": "user"},  # a lone value arrives as a string
        "user": {},
    }), "inheritance")
    assert [c["name"] for c in t["columns"]] == ["admin", "power", "user"]
    assert t["cells"]["admin"]["imported_roles"] == {
        "explicit": ["power"], "effective": {"user": "Inherited from imported role power"}}
    assert t["cells"]["power"]["imported_roles"]["effective"] == {}


def importers(roles, role):
    """The reasons one role's cells give on the Inheritance tab."""
    return tab(model(roles), "inheritance")["cells"][role]["imported_roles"]["effective"]


def test_the_inheritance_tab_names_the_role_that_imports_a_shaded_role_and_the_route_to_it():
    """lead -> analyst -> power -> user: the import of user is taken away on power, not on analyst."""
    roles = {"lead": {"imported_roles": ["analyst"]}, "analyst": {"imported_roles": ["power"]},
             "power": {"imported_roles": "user"}, "user": {}}
    assert importers(roles, "lead") == {
        "power": "Inherited from imported role analyst",
        "user": "Inherited from imported role power (through analyst)",
    }


def test_the_inheritance_tab_counts_the_other_importers_and_names_a_direct_import_first():
    # aa is further up and sorts first: the direct imports are still named before it.
    roles = {
        "r": {"imported_roles": ["c", "d"]},
        "c": {"imported_roles": ["aa", "one"]},
        "d": {"imported_roles": ["one", "two"]},
        "aa": {"imported_roles": ["two", "one"]},
        "one": {}, "two": {},
    }
    assert importers(roles, "r") == {
        "aa": "Inherited from imported role c",
        "one": "Inherited from imported role c and 2 others",
        "two": "Inherited from imported role d and 1 other",
    }


def test_the_inheritance_tab_counts_each_importing_role_once():
    # c is reached through a and through b, and a lists it twice.
    roles = {
        "r": {"imported_roles": ["a", "b"]},
        "a": {"imported_roles": ["c", "c"]},
        "b": {"imported_roles": ["c"]},
        "c": {"imported_roles": ["x"]},
        "x": {},
    }
    assert importers(roles, "r") == {
        "c": "Inherited from imported role a and 1 other",
        "x": "Inherited from imported role c (through a)",
    }


def test_the_inheritance_tab_leaves_a_role_in_a_cycle_unshaded_on_its_own_row():
    roles = {"a": {"imported_roles": ["b"]}, "b": {"imported_roles": ["c"]}, "c": {"imported_roles": ["a"]}}
    assert importers(roles, "a") == {"c": "Inherited from imported role b"}


def test_the_inheritance_tab_neither_names_nor_counts_a_role_the_account_cannot_see():
    # hidden is imported by lead but not listed, so what it imports is not known.
    roles = {"lead": {"imported_roles": ["hidden", "analyst"]}, "analyst": {"imported_roles": ["user"]},
             "user": {}}
    assert importers(roles, "lead") == {"user": "Inherited from imported role analyst"}


def test_inheritance_chain_tolerates_a_cycle():
    t = tab(model({"a": {"imported_roles": ["b"]}, "b": {"imported_roles": ["a"]}}), "inheritance")
    assert t["cells"]["a"]["imported_roles"]["effective"] == {}


def test_settings_tab_reports_value_and_imported_value():
    t = tab(model({"power": {"srchJobsQuota": "10", "imported_srchJobsQuota": "3",
                             "srchFilter": ""}}), "resources")
    values = t["values"]["power"]
    assert values["srchJobsQuota"] == {"value": "10", "imported": "3"}
    assert values["defaultApp"] == {"value": "", "imported": None}
    assert {f["name"]: f["kind"] for f in t["fields"]}["defaultApp"] == "app"
    restrictions = tab(model({"power": {"srchFilter": ""}}), "restrictions")
    assert restrictions["values"]["power"]["srchFilter"] == {"value": "", "imported": None}


def test_resources_tab_explains_its_sentinel_values():
    m = model({"user": {}})
    assert tab(m, "resources")["note"] ==         "A search job limit of 0 means no limit. A time limit of -1 is unset."
    assert tab(m, "providers")["note"] is None


def test_list_settings_are_lists():
    t = tab(model({"admin": {"srchFederatedProvidersAllowed": "*",
                             "imported_srchFederatedProvidersAllowed": ["a", "b"]}}), "providers")
    assert t["values"]["admin"]["srchFederatedProvidersAllowed"] == {"value": ["*"], "imported": ["a", "b"]}


@pytest.mark.parametrize("capabilities, expected", [
    (["search"], False),
    (["edit_roles"], True),
    (["search", "edit_roles_grantable"], True),  # what sc_admin holds on Splunk Cloud
])
def test_model_reports_whether_user_can_edit(capabilities, expected):
    assert model({}, user_capabilities=capabilities)["can_edit"] is expected


def test_model_has_no_theme_field():
    """The pages read the preference from user-prefs themselves; the model must not carry it."""
    gateway = FakeGateway({})
    gateway.context["theme"] = "dark"
    assert "theme" not in core.read_model(gateway)
    assert "theme" not in model({})


def test_model_reports_the_users_own_roles_and_sorts_roles():
    m = model({"zeta": {}, "Alpha": {}, "beta": {}}, user_roles=["beta"])
    assert [r["name"] for r in m["roles"]] == ["Alpha", "beta", "zeta"]
    assert m["user_roles"] == ["beta"]


# ------------------------------------------------------------------ parsing

def test_parse_changes_groups_by_role():
    plan = core.parse_changes([
        grant("user", "main"),
        grant("user", "web", on=False),
        grant("user", "search", field="capabilities"),
        setting("user", "srchJobsQuota", "5", "3"),
        grant("power", "web"),
        grant("user", "main"),  # exact repeat is applied once
    ])
    assert list(plan) == ["user", "power"]
    assert plan["user"]["matrix"] == {
        "srchIndexesAllowed": {"grant": ["main"], "revoke": ["web"]},
        "capabilities": {"grant": ["search"], "revoke": []},
    }
    assert plan["user"]["settings"] == {"srchJobsQuota": ("5", "3")}


@pytest.mark.parametrize("raw, fragment", [
    ("not a list", "must be a list"),
    ([], "No changes"),
    (["x"], "not an object"),
    ([grant("", "main")], "role must be"),
    ([grant("user", " main")], "item must be"),
    ([grant("user", "main", field="srchIndexesAllowedX")], "not a role attribute"),
    ([grant("user", "main", field="imported_capabilities")], "not a role attribute"),
    ([{"role": "user", "field": "capabilities", "item": "x", "grant": "yes"}], "grant must be"),
    ([grant("user", "main"), grant("user", "main", on=False)], "both grants and revokes"),
    ([grant("user", "x" * 5000)], "longer than"),
    ([setting("user", "srchJobsQuota", "ten", "3")], "whole number"),
    ([setting("user", "srchJobsQuota", "", "3")], "must be non-empty"),
    ([setting("user", "srchFederatedProvidersAllowed", "a,b", [])], "takes a list"),
    ([setting("user", "srchJobsQuota", "5", None)], "previous must be"),
    ([setting("user", "srchJobsQuota", "5", "3"), setting("user", "srchJobsQuota", "6", "3")], "twice"),
])
def test_parse_changes_rejects_malformed_input(raw, fragment):
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes(raw)
    assert fragment in str(caught.value)
    assert caught.value.status == 400


def test_parse_changes_accepts_valid_settings():
    plan = core.parse_changes([
        setting("r", "srchTimeWin", "-1", "0"),
        setting("r", "srchFilter", "", "host=a"),
        setting("r", "srchFederatedProvidersAllowed", ["a", "b", "a"], ["a"]),
    ])
    assert plan["r"]["settings"] == {
        "srchTimeWin": ("-1", "0"),
        "srchFilter": ("", "host=a"),
        "srchFederatedProvidersAllowed": (["a", "b"], ["a"]),
    }


def test_parse_changes_enforces_the_size_cap():
    raw = [grant("user", "idx%d" % n) for n in range(core.MAX_CHANGES + 1)]
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes(raw)
    assert "Too many changes" in str(caught.value)


def test_apply_delta_preserves_order_and_drops_duplicates():
    assert core.apply_delta(["a", "b", "c"], ["d", "a"], ["b"]) == ["a", "c", "d"]
    assert core.apply_delta(["a"], [], ["a"]) == []
    assert core.apply_delta([], ["a", "a"], []) == ["a"]


# ------------------------------------------- list caps, linear de-duplication

PROVIDERS = "srchFederatedProvidersAllowed"


class CountingText(str):
    """A str that counts equality checks, to tell a set from a list scan."""

    comparisons = 0
    __hash__ = str.__hash__

    def __eq__(self, other):
        CountingText.comparisons += 1
        return str.__eq__(self, other)

    def __ne__(self, other):
        return not self.__eq__(other)


def test_list_setting_over_the_value_cap_is_refused():
    values = ["p%d" % n for n in range(core.MAX_LIST_VALUES + 1)]
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes([setting("user", PROVIDERS, values, [])])
    message = str(caught.value)
    assert caught.value.status == 400
    assert str(core.MAX_LIST_VALUES + 1) in message and str(core.MAX_LIST_VALUES) in message
    assert PROVIDERS in message


def test_list_setting_at_the_cap_is_accepted_in_order_without_duplicates():
    unique = ["p%d" % n for n in range(core.MAX_LIST_VALUES - 3)]
    values = unique + ["p0", "p1"] + ["last"]
    assert len(values) == core.MAX_LIST_VALUES
    plan = core.parse_changes([setting("user", PROVIDERS, values, [])])
    wanted, _previous = plan["user"]["settings"][PROVIDERS]
    assert wanted == unique + ["last"]


def test_list_dedup_compares_in_linear_time():
    CountingText.comparisons = 0
    values = [CountingText("v%d" % n) for n in range(core.MAX_LIST_VALUES)]
    plan = core.parse_changes([setting("user", PROVIDERS, values, [])])
    assert len(plan["user"]["settings"][PROVIDERS][0]) == core.MAX_LIST_VALUES
    # A list scan needs about 500,000 comparisons here; a set needs about one per value.
    assert CountingText.comparisons < 10 * core.MAX_LIST_VALUES


def test_apply_delta_compares_in_linear_time():
    CountingText.comparisons = 0
    grants = [CountingText("v%d" % n) for n in range(core.MAX_LIST_VALUES)]
    assert len(core.apply_delta([], grants, [])) == core.MAX_LIST_VALUES
    assert CountingText.comparisons < 10 * core.MAX_LIST_VALUES


def _padded_body(total):
    """A valid change plus padding, so the old code would apply it."""
    head = json.dumps({"changes": [grant("user", "_internal")], "pad": ""})[:-2]
    return head + "x" * (total - len(head) - 2) + '"}'


def test_post_over_the_cap_is_refused_before_parsing_and_touches_nothing():
    gateway = FakeGateway(roles={"user": {"srchIndexesAllowed": ["main"]}})
    body = _padded_body(core.MAX_REQUEST_BYTES + 1)
    status, result = core.handle_request("POST", body, gateway)
    assert status == 413
    text = result["messages"][0]["text"]
    assert "16 MB" in text and "smaller batches" in text
    assert gateway.writes == []


ROLE_REFUSAL = "This save is 17.2 MB, and one save can send at most 16 MB. Save the changes in smaller batches."
ROLE_REFUSAL_LOG = "user=alice action=save page=roles refused: request is 18035507 bytes, over the 16777216 byte limit"


def test_the_role_refusal_message_and_log_line_are_exact(caplog):
    # Pins the wording byte for byte: the apps page shares this check with
    # another action word, and a slip in capitalisation would pass the looser tests.
    body = _padded_body(int(17.2 * 1024 * 1024))
    assert core.request_size(body) == 18035507
    with caplog.at_level("WARNING", logger="easyadmin"):
        status, result = core.handle_request("POST", body, FakeGateway(), user="alice")
    assert status == 413
    assert result["messages"][0]["text"] == ROLE_REFUSAL
    assert [record.getMessage() for record in caplog.records] == [ROLE_REFUSAL_LOG]


def test_check_request_size_defaults_to_the_role_wording(caplog):
    body = _padded_body(int(17.2 * 1024 * 1024))
    with caplog.at_level("WARNING", logger="easyadmin"):
        with pytest.raises(core.EasyAdminError) as caught:
            core.check_request_size(body, user="alice", page="roles")
    assert str(caught.value) == ROLE_REFUSAL and caught.value.status == 413
    assert [record.getMessage() for record in caplog.records] == [ROLE_REFUSAL_LOG]


def test_the_page_goes_into_the_log_line_only_never_into_the_message(caplog):
    # Item 197: Recent changes could not tell which page a refused save came from. The key is
    # log-only because the person reads "This save is ..." and "save roles" would change it.
    body = _padded_body(int(17.2 * 1024 * 1024))
    with caplog.at_level("WARNING", logger="easyadmin"):
        with pytest.raises(core.EasyAdminError) as with_page:
            core.check_request_size(body, user="alice", page="users")
        with pytest.raises(core.EasyAdminError) as without:
            core.check_request_size(body, user="alice")
    assert str(with_page.value) == str(without.value) == ROLE_REFUSAL
    assert [record.getMessage() for record in caplog.records] == [
        ROLE_REFUSAL_LOG.replace("page=roles", "page=users"),
        ROLE_REFUSAL_LOG.replace("page=roles", "page=unknown")]
    assert core.check_request_size("{}") == 2


def test_check_request_size_takes_the_action_word_as_written(caplog):
    body = _padded_body(int(17.2 * 1024 * 1024))
    with caplog.at_level("WARNING", logger="easyadmin"):
        with pytest.raises(core.EasyAdminError) as caught:
            core.check_request_size(body, user="alice", action="Apply")
    assert str(caught.value) == ("This Apply is 17.2 MB, and one Apply can send at most 16 MB. "
                                 "Apply the changes in smaller batches.")
    assert [record.getMessage() for record in caplog.records] == [
        ROLE_REFUSAL_LOG.replace("action=save page=roles", "action=apply page=unknown")]


def test_check_request_size_takes_a_lead_and_closing_advice(caplog):
    body = _padded_body(int(17.2 * 1024 * 1024))
    with caplog.at_level("WARNING", logger="easyadmin"):
        with pytest.raises(core.EasyAdminError) as caught:
            core.check_request_size(body, user="alice", action="export", lead="Nothing was exported. ",
                                    advice="Export fewer objects at a time.")
    assert str(caught.value) == ("Nothing was exported. This export is 17.2 MB, and one export can send at "
                                 "most 16 MB. Export fewer objects at a time.")
    assert caught.value.status == 413
    assert [record.getMessage() for record in caplog.records] == [
        ROLE_REFUSAL_LOG.replace("action=save page=roles", "action=export page=unknown")]


def test_query_dict_keeps_the_last_value_and_skips_malformed_pairs():
    pairs = [["a", "1"], ["a", "2"], ("b", "3"), ["bad"], ["x", "y", "z"], "xx", None]
    assert core.query_dict(pairs) == {"a": "2", "b": "3"}
    assert core.query_dict(None) == {}
    assert core.query_dict([]) == {}


def test_post_exactly_at_the_cap_is_not_refused_for_size():
    head = '{"changes": [], "pad": "'
    body = head + "x" * (core.MAX_REQUEST_BYTES - len(head) - 2) + '"}'
    assert core.request_size(body) == core.MAX_REQUEST_BYTES
    status, result = core.handle_request("POST", body, FakeGateway())
    assert status == 400
    assert "no changes" in result["messages"][0]["text"].lower()


def test_the_role_cap_is_in_bytes_and_covers_form_bodies():
    over = _padded_body(core.MAX_REQUEST_BYTES + 1)
    assert core.handle_request("POST", over.encode("utf-8"), FakeGateway())[0] == 413
    assert core.handle_request("POST", "changes=" + "x" * core.MAX_REQUEST_BYTES, FakeGateway())[0] == 413


def test_both_pages_share_one_request_cap():
    import easyadmin_apps_core as apps
    assert apps.MAX_REQUEST_BYTES == core.MAX_REQUEST_BYTES == 16 * 1024 * 1024


# ------------------------------------------------------------------- submit

def test_submit_writes_each_role_once_across_tabs():
    gateway = FakeGateway({
        "user": {"srchIndexesAllowed": ["main"], "capabilities": ["search"], "srchJobsQuota": "3"},
        "power": {"srchIndexesAllowed": ["main", "web"]},
    })
    summary = core.submit_changes(gateway, [
        grant("user", "web"),
        grant("user", "main", on=False),
        grant("user", "schedule_search", field="capabilities"),
        setting("user", "srchJobsQuota", "5", "3"),
        grant("power", "web", on=False),
    ], user="alice")

    assert gateway.writes == [
        ("user", {"srchIndexesAllowed": ["web"], "capabilities": ["search", "schedule_search"],
                  "srchJobsQuota": "5"}),
        ("power", {"srchIndexesAllowed": ["main"]}),
    ]
    assert summary["updated"] == 2 and summary["failed"] == 0 and summary["unchanged"] == 0


def test_submit_applies_deltas_to_current_state_not_the_page_snapshot():
    """An item added to the role elsewhere since page load is not clobbered."""
    gateway = FakeGateway({"user": {"srchIndexesAllowed": ["main", "added_elsewhere"]}})
    core.submit_changes(gateway, [grant("user", "web")])
    assert gateway.writes == [("user", {"srchIndexesAllowed": ["main", "added_elsewhere", "web"]})]


def test_submit_refuses_a_setting_changed_since_the_page_loaded():
    gateway = FakeGateway({"user": {"srchJobsQuota": "7", "srchIndexesAllowed": []}})
    summary = core.submit_changes(gateway, [
        setting("user", "srchJobsQuota", "5", "3"),
        grant("user", "main"),
    ])
    assert gateway.writes == []  # the whole role is held back, not half-written
    assert summary["results"][0]["status"] == "error"
    assert "Changed elsewhere since the page loaded: srchJobsQuota" in summary["results"][0]["message"]


def test_an_unknown_default_app_is_refused_before_anything_is_written():
    gateway = FakeGateway({"user": {"defaultApp": "search"}, "power": {"srchIndexesAllowed": []}})
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [
            grant("power", "main"),
            setting("user", "defaultApp", "nosuchapp", "search"),
        ])
    assert caught.value.status == 400
    assert str(caught.value) == ('Change 2: default app "nosuchapp" for role user is not an app '
                                 'your account can see.')
    assert gateway.writes == []


def test_a_default_app_is_matched_exactly():
    gateway = FakeGateway({"user": {"defaultApp": "search"}})
    with pytest.raises(core.EasyAdminError):
        core.submit_changes(gateway, [setting("user", "defaultApp", "Search", "search")])
    assert gateway.writes == []


def test_a_known_or_empty_default_app_is_written():
    gateway = FakeGateway({"user": {"defaultApp": "search"}, "power": {"defaultApp": "search"}})
    summary = core.submit_changes(gateway, [
        setting("user", "defaultApp", "launcher", "search"),
        setting("power", "defaultApp", "", "search"),
    ])
    assert summary["updated"] == 2
    assert gateway.writes == [("user", {"defaultApp": "launcher"}), ("power", {"defaultApp": ""})]
    assert gateway.list_apps_calls == 1  # asked once for both


def test_a_default_app_equal_to_the_loaded_value_is_not_checked():
    gateway = FakeGateway({"user": {"defaultApp": "gone"}})
    summary = core.submit_changes(gateway, [setting("user", "defaultApp", "gone", "gone")])
    assert summary["unchanged"] == 1
    assert gateway.writes == []
    assert gateway.list_apps_calls == 0


def test_a_save_without_a_default_app_change_does_not_list_apps():
    gateway = FakeGateway({"user": {"srchJobsQuota": "3"}})
    core.submit_changes(gateway, [setting("user", "srchJobsQuota", "4", "3")])
    assert gateway.list_apps_calls == 0


def test_a_save_is_refused_when_the_apps_cannot_be_listed():
    gateway = FakeGateway({"user": {"defaultApp": "search"}},
                          apps_error=core.GatewayError("splunkd is busy", status=503))
    with pytest.raises(core.GatewayError):
        core.submit_changes(gateway, [setting("user", "defaultApp", "launcher", "search")])
    assert gateway.writes == []


def test_a_new_role_with_an_unknown_default_app_is_not_created():
    gateway = FakeGateway({})
    with pytest.raises(core.EasyAdminError):
        core.submit_changes(gateway, [setting("fresh", "defaultApp", "nosuchapp", "")],
                            raw_new_roles=[{"name": "fresh"}])
    assert gateway.writes == []
    assert "fresh" not in gateway.roles


def test_a_new_role_cannot_skip_the_default_app_check_by_claiming_it_was_loaded():
    """A new role has no loaded value (its previous is ignored when it is created), so a
    hand-crafted previous equal to the value must not let an unknown app through: splunkd would
    refuse the create, and every role importing it would go unwritten too."""
    gateway = FakeGateway({"user": {}})
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [setting("fresh", "defaultApp", "nosuchapp", "nosuchapp"),
                                      grant("user", "fresh", field="imported_roles")],
                            raw_new_roles=[{"name": "fresh"}])
    assert "not an app your account can see" in str(caught.value)
    assert gateway.writes == []
    assert "fresh" not in gateway.roles


def test_the_page_still_loads_when_the_apps_cannot_be_listed():
    m = model({"user": {"defaultApp": "search"}},
              apps_error=core.GatewayError("splunkd is busy", status=503))
    assert m["apps"] == []
    assert tab(m, "resources")["values"]["user"]["defaultApp"]["value"] == "search"
    # Said, or every saved default app would read as not found.
    assert m["apps_shown"] is False
    assert m["apps_note"] == ("Default app offers only each role's saved value: Splunk did not "
                              "list the apps (splunkd is busy). Reload the page to choose another.")


def test_the_model_lists_the_apps_sorted_without_case_and_without_repeats():
    m = model({"user": {}}, apps=("search", "Zeta", "alpha", "search", ""))
    assert m["apps"] == ["alpha", "search", "Zeta"]
    assert m["apps_shown"] is True and m["apps_note"] is None


def test_submit_compares_list_settings_as_sets():
    """splunkd stores lists sorted; a reordered previous value is not a conflict."""
    gateway = FakeGateway({"user": {"srchFederatedProvidersAllowed": ["a", "b"]}})
    summary = core.submit_changes(gateway, [
        setting("user", "srchFederatedProvidersAllowed", ["c"], ["b", "a"])])
    assert summary["updated"] == 1
    assert gateway.writes == [("user", {"srchFederatedProvidersAllowed": ["c"]})]


def test_submit_skips_a_role_already_in_the_requested_state():
    gateway = FakeGateway({"user": {"srchIndexesAllowed": ["main"], "srchJobsQuota": "3"}})
    summary = core.submit_changes(gateway, [
        grant("user", "main"), grant("user", "web", on=False),
        setting("user", "srchJobsQuota", "3", "3"),
    ])
    assert gateway.writes == []
    assert summary["results"][0]["status"] == "unchanged"


def test_submit_can_empty_a_list():
    gateway = FakeGateway({"user": {"srchIndexesAllowed": ["main"]}})
    core.submit_changes(gateway, [grant("user", "main", on=False)])
    assert gateway.writes == [("user", {"srchIndexesAllowed": []})]


def test_submit_reports_failures_per_role_and_carries_on():
    gateway = FakeGateway({"locked": {}, "user": {}}, refuse=["locked"])
    summary = core.submit_changes(gateway, [
        grant("locked", "main"),
        grant("missing", "main"),
        grant("user", "main"),
    ])
    statuses = {r["role"]: r["status"] for r in summary["results"]}
    assert statuses == {"locked": "error", "missing": "error", "user": "updated"}
    assert summary["failed"] == 2 and summary["updated"] == 1
    assert "permission" in summary["results"][0]["message"]
    assert gateway.writes == [("user", {"srchIndexesAllowed": ["main"]})]


def test_submit_with_invalid_payload_writes_nothing():
    gateway = FakeGateway({"user": {}})
    with pytest.raises(core.EasyAdminError):
        core.submit_changes(gateway, [grant("user", "main"), {"role": "user"}])
    assert gateway.writes == []


# ------------------------------------------------------- whole numbers (item 173)

NON_NEGATIVE = ("cumulativeSrchJobsQuota", "cumulativeRTSrchJobsQuota", "srchJobsQuota",
                "rtSrchJobsQuota", "srchDiskQuota")
SIGNED = ("srchTimeWin", "srchTimeEarliest")
BIGGEST = 9007199254740991


@pytest.mark.parametrize("field", NON_NEGATIVE)
@pytest.mark.parametrize("text", ["-1", "-0", "-100"])
def test_a_negative_whole_number_is_refused_for_a_limit_field(field, text):
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes([setting("r", field, text, "5")])
    assert "%s must be 0 or more." % field in str(caught.value)
    assert text not in str(caught.value).replace(field, "")  # never echoes the value
    assert caught.value.status == 400


@pytest.mark.parametrize("field", SIGNED)
@pytest.mark.parametrize("text", ["-1", "-0", "-3600"])
def test_a_time_field_still_takes_a_negative_number(field, text):
    assert core.parse_changes([setting("r", field, text, "0")])["r"]["settings"] == {
        field: (text, "0")}


@pytest.mark.parametrize("field", NON_NEGATIVE + SIGNED)
def test_a_whole_number_is_capped_at_what_splunkd_reads_back_exactly(field):
    ok = core.parse_changes([setting("r", field, str(BIGGEST), "0")])
    assert ok["r"]["settings"][field][0] == str(BIGGEST)
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes([setting("r", field, str(BIGGEST + 1), "0")])
    assert "%s must be at most %d." % (field, BIGGEST) in str(caught.value)


@pytest.mark.parametrize("field", SIGNED)
def test_a_time_field_is_floored_at_minus_the_cap(field):
    core.parse_changes([setting("r", field, str(-BIGGEST), "0")])
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes([setting("r", field, str(-BIGGEST - 1), "0")])
    assert "%s must be at least %d." % (field, -BIGGEST) in str(caught.value)


def test_leading_zeros_and_a_plus_sign():
    assert core.parse_changes([setting("r", "srchJobsQuota", "0" * 20 + "7", "5")])[
        "r"]["settings"]["srchJobsQuota"][0] == "0" * 20 + "7"
    with pytest.raises(core.EasyAdminError) as caught:
        core.parse_changes([setting("r", "srchJobsQuota", "+5", "5")])
    assert "must be a whole number." in str(caught.value)


def test_the_non_negative_fields_are_whole_number_fields():
    assert set(NON_NEGATIVE) == set(core.NON_NEGATIVE_FIELDS)
    assert all(core.SETTING_KINDS[name] == "int" for name in core.NON_NEGATIVE_FIELDS)
    assert core.whole_number_range("srchJobsQuota") == (0, BIGGEST)
    assert core.whole_number_range("srchTimeWin") == (-BIGGEST, BIGGEST)


def test_a_negative_limit_writes_nothing_not_even_the_other_changes():
    gateway = FakeGateway({"a": {"srchIndexesAllowed": []}, "b": {"srchJobsQuota": "3"}})
    with pytest.raises(core.EasyAdminError) as caught:
        core.submit_changes(gateway, [grant("a", "main"), setting("b", "srchJobsQuota", "-1", "3")])
    assert "Change 2: srchJobsQuota must be 0 or more." in str(caught.value)
    assert gateway.writes == []


def test_the_resources_tab_tells_the_page_each_whole_number_range():
    fields = {f["name"]: f for f in tab(model({"user": {}}), "resources")["fields"]}
    for name in NON_NEGATIVE:
        assert (fields[name]["minimum"], fields[name]["maximum"]) == (0, BIGGEST)
    for name in SIGNED:
        assert (fields[name]["minimum"], fields[name]["maximum"]) == (-BIGGEST, BIGGEST)
    assert "minimum" not in fields["defaultApp"] and "maximum" not in fields["defaultApp"]
    lists = tab(model({"user": {}}), "providers")["fields"]
    assert all("minimum" not in f and "maximum" not in f for f in lists)


# ------------------------------------------------------------------ routing

def test_extract_changes_from_json_and_form_bodies():
    changes = [grant("user", "main")]
    assert core.extract_changes(json.dumps({"changes": changes})) == changes
    assert core.extract_changes(json.dumps({"changes": changes}).encode("utf-8")) == changes
    from urllib.parse import urlencode
    assert core.extract_changes(urlencode({"output_mode": "json",
                                           "changes": json.dumps(changes)})) == changes


@pytest.mark.parametrize("body, fragment", [
    ("", "empty"),
    (None, "empty"),
    ("{not json", "not valid JSON"),
    ("output_mode=json", "no 'changes' field"),
    ("changes=nope", "not valid JSON"),
])
def test_extract_changes_rejects_bad_bodies(body, fragment):
    with pytest.raises(core.EasyAdminError) as caught:
        core.extract_changes(body)
    assert fragment in str(caught.value)


def test_handle_request_get_returns_the_model():
    status, payload = core.handle_request("get", None, FakeGateway({"user": {}}, ["main"]))
    assert status == 200
    assert [r["name"] for r in payload["roles"]] == ["user"]


def test_handle_request_post_applies_changes():
    gateway = FakeGateway({"user": {}})
    body = json.dumps({"changes": [grant("user", "main")]})
    status, payload = core.handle_request("POST", body, gateway, user="alice")
    assert status == 200
    assert payload["updated"] == 1
    assert gateway.roles["user"]["srchIndexesAllowed"] == ["main"]


def test_handle_request_maps_errors_to_status_and_splunk_style_messages():
    gateway = FakeGateway({"user": {}})
    status, payload = core.handle_request("POST", json.dumps({"changes": []}), gateway)
    assert status == 400
    assert payload == {"messages": [{"type": "ERROR", "text": "No changes were submitted."}]}

    status, payload = core.handle_request("DELETE", None, gateway)
    assert status == 405

    class Forbidden(FakeGateway):
        def list_roles(self):
            raise core.GatewayError("insufficient permission", status=403)

    status, payload = core.handle_request("GET", None, Forbidden())
    assert status == 403
    assert payload["messages"][0]["text"] == "insufficient permission"


# ------------------------------------------------------------ file responses
# A download is sent as the file itself, not as base64 inside JSON (item 174).

def _result(**kw):
    values = {"filename": "demo-1.0.spl", "data": b"\x1f\x8b\x00\xff", "content_type": "application/gzip",
              "summary": {"filename": "demo-1.0.spl", "bytes": 4, "excluded": []}}
    values.update(kw)
    return core.FileResult(values["filename"], values["data"], values["content_type"], values["summary"])


def test_file_response_sends_the_bytes_with_download_headers():
    headers, body = core.file_response(_result())
    assert body == b"\x1f\x8b\x00\xff"
    assert headers["Content-Type"] == "application/gzip"
    assert headers["Content-Disposition"] == 'attachment; filename="demo-1.0.spl"'
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert json.loads(headers["X-EasyAdmin-Export"])["filename"] == "demo-1.0.spl"


@pytest.mark.parametrize("name", ['a\r\nX: y', 'a"b', "", "../x", "a b", "a;b", ".hidden", "x" * 200])
def test_file_response_refuses_a_filename_that_could_alter_a_header(name):
    with pytest.raises(core.EasyAdminError) as caught:
        core.file_response(_result(filename=name))
    assert caught.value.status == 500


def test_the_summary_header_is_ascii_json():
    headers, _ = core.file_response(_result(summary={"filename": "a.spl", "not_exported": [{"name": u"café ☃"}]}))
    headers["X-EasyAdmin-Export"].encode("ascii")
    assert json.loads(headers["X-EasyAdmin-Export"])["not_exported"][0]["name"] == u"café ☃"


def test_a_long_summary_list_is_cut_to_the_header_cap_and_counted():
    summary = {"filename": "a.spl", "excluded": ["local/file-%05d.conf" % n for n in range(2000)],
               "from_default": [{"name": "n%d" % n} for n in range(10)]}
    headers, _ = core.file_response(_result(summary=summary))
    text = headers["X-EasyAdmin-Export"]
    assert len(text.encode("ascii")) <= core.MAX_SUMMARY_HEADER
    sent = json.loads(text)
    assert sent["excluded_more"] + len(sent["excluded"]) == 2000
    assert sent["excluded_more"] > 0 and sent["excluded"][0] == "local/file-00000.conf"
    assert "from_default_more" not in sent and len(sent["from_default"]) == 10
    assert len(summary["excluded"]) == 2000   # the caller's summary is not changed


def test_a_short_summary_is_sent_whole():
    sent = json.loads(core.file_response(_result(summary={"filename": "a.spl", "excluded": ["x"]}))[0]["X-EasyAdmin-Export"])
    assert sent == {"filename": "a.spl", "excluded": ["x"]}
