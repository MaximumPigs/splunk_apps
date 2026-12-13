"""Role sets for the effective-access merge, shared by the Python and the page-script tests.

``tests/test_easyadmin_users_core.py`` asserts what each case must give; ``tests/test_easyadmin_common_helpers.py``
runs the page's ``effectiveAccess`` over the same cases and demands the same answer as
``easyadmin_users_core.effective_access``. A new rule is added here once and checked in both
languages. Role contents are what splunkd sends (strings through ``| rest``, numbers in JSON).
"""

import easyadmin_users_core as users_core


def roles_by_name(contents):
    """The page's lookup, built from a model made of ``contents`` (name -> splunkd content)."""
    entries = [{"name": name, "content": content} for name, content in contents.items()]
    model = users_core.build_model([], entries, [], {})
    return dict((role["name"], role) for role in model["roles"])


CASES = {
    "filters-are-or-ed": (
        ["a", "b"], {"a": {"srchFilter": "sourcetype=x"}, "b": {"srchFilter": "sourcetype=y"}}, ""),
    "a-role-without-a-filter-adds-nothing": (
        ["a", "b"], {"a": {"srchFilter": "sourcetype=x"}, "b": {"srchFilter": ""}}, ""),
    "no-filter-anywhere": (["a"], {"a": {}}, ""),
    "an-imported-filter-counts": (
        ["b"], {"a": {"srchFilter": "sourcetype=x"}, "b": {"srchFilter": "sourcetype=y",
                                                         "imported_roles": ["a"]}}, ""),
    "a-blank-filter-is-none": (["a"], {"a": {"srchFilter": "   "}}, ""),
    "lists-are-unioned-with-every-source": (
        ["a", "b"],
        {"a": {"srchIndexesAllowed": ["main", "_internal"], "srchIndexesDefault": "main",
               "capabilities": ["search", "rest_properties_get"]},
         "b": {"srchIndexesAllowed": "main", "capabilities": ["search"], "imported_roles": "c"},
         "c": {"capabilities": ["edit_user"], "srchIndexesAllowed": ["*"]}}, ""),
    "an-imported-list-names-the-role-it-comes-through": (
        ["a"], {"a": {"imported_roles": ["b"]}, "b": {"imported_roles": ["c"], "capabilities": ["x"]},
                "c": {"capabilities": ["y"]}}, ""),
    "a-lone-string-and-duplicates": (
        ["a"], {"a": {"capabilities": ["x", "x", ""], "srchIndexesAllowed": "main"}}, ""),
    "disallowed-removes-an-exact-name": (
        ["a", "b"], {"a": {"srchIndexesAllowed": ["main", "_audit"]},
                     "b": {"srchIndexesDisallowed": ["_audit"]}}, ""),
    "an-underscore-wildcard-blocks-internal-indexes": (
        ["a", "b"], {"a": {"srchIndexesAllowed": ["_audit", "_internal", "main"],
                           "srchIndexesDefault": ["_internal"]},
                     "b": {"srchIndexesDisallowed": ["_*"]}}, ""),
    "a-star-does-not-block-internal-indexes": (
        ["a", "b"], {"a": {"srchIndexesAllowed": ["_audit", "main"]},
                     "b": {"srchIndexesDisallowed": ["*"]}}, ""),
    "a-wildcard-is-blocked-only-by-itself": (
        ["a", "b"], {"a": {"srchIndexesAllowed": ["*", "ma*"]},
                     "b": {"srchIndexesDisallowed": ["*", "main"]}}, ""),
    "quotas-take-the-highest": (
        ["a", "b"], {"a": {"srchJobsQuota": 1, "rtSrchJobsQuota": 1},
                     "b": {"srchJobsQuota": "3", "rtSrchJobsQuota": 2}}, ""),
    "a-tie-goes-to-the-role-first-by-name": (
        ["b", "a"], {"a": {"srchJobsQuota": 3}, "b": {"srchJobsQuota": 3}}, ""),
    "zero-is-no-limit-and-wins": (
        ["a", "b"], {"a": {"srchJobsQuota": 1, "srchTimeWin": 60},
                     "b": {"srchJobsQuota": 0, "srchTimeWin": 0}}, ""),
    "zero-on-an-imported-role-wins": (
        ["a"], {"a": {"srchTimeEarliest": 3600, "imported_roles": ["b"]},
                "b": {"srchTimeEarliest": 0}}, ""),
    "minus-one-is-ignored": (
        ["a", "b"], {"a": {"srchTimeWin": 60, "srchTimeEarliest": -1},
                     "b": {"srchTimeWin": -1, "srchTimeEarliest": "-1"}}, ""),
    "all-minus-one-is-unset": (
        ["a", "b"], {"a": {"srchTimeWin": -1}, "b": {"srchTimeWin": "-1"}}, ""),
    "imported-limits-count-and-imported-fields-are-ignored": (
        ["a"], {"a": {"srchTimeEarliest": -1, "imported_roles": ["b", "c"],
                      "imported_srchTimeEarliest": -1},
                "b": {"srchTimeEarliest": 3600}, "c": {"srchTimeEarliest": -1}}, ""),
    "a-non-numeric-limit-is-unset": (
        ["a"], {"a": {"srchJobsQuota": "many", "srchTimeWin": True, "srchDiskQuota": 1.5}}, ""),
    "per-role-limits-are-listed-not-combined": (
        ["a", "b"], {"a": {"srchDiskQuota": 100, "cumulativeSrchJobsQuota": 5, "imported_roles": "c"},
                     "b": {"srchDiskQuota": "500", "cumulativeRTSrchJobsQuota": 0},
                     "c": {"srchDiskQuota": 20}}, ""),
    "default-app-is-the-users-own-first": (
        ["a"], {"a": {"defaultApp": "search"}}, "mine"),
    "default-app-is-the-first-held-role-by-name": (
        ["zz", "fb", "fa"], {"fa": {"defaultApp": "search"}, "fb": {"defaultApp": "launcher"},
                             "zz": {}}, ""),
    "default-app-skips-an-empty-role": (
        ["aa", "fa"], {"aa": {"defaultApp": ""}, "fa": {"defaultApp": "search"}}, ""),
    "default-app-is-not-inherited": (
        ["a"], {"a": {"imported_roles": ["b"]}, "b": {"defaultApp": "search"}}, ""),
    "default-app-falls-back-to-the-system": (["a"], {"a": {}}, ""),
    "an-unknown-role-is-listed-not-fatal": (
        ["a", "gone"], {"a": {"imported_roles": ["hidden"], "capabilities": ["x"]}}, ""),
    "a-cycle-ends": (
        ["a"], {"a": {"imported_roles": ["b"], "capabilities": ["x"]},
                "b": {"imported_roles": ["a", "b"], "capabilities": ["y"]}}, ""),
    "a-role-held-and-imported-is-held": (
        ["a", "b"], {"a": {"imported_roles": ["b"]}, "b": {"capabilities": ["x"]}}, ""),
    "no-roles": ([], {"a": {"capabilities": ["x"]}}, ""),
    "markup-is-just-text": (
        ["a"], {"a": {"srchFilter": "<b>x</b>", "capabilities": ["<i>"]}}, ""),
    "names-that-are-object-keys": (
        ["constructor", "__proto__"],
        {"constructor": {"capabilities": ["constructor"], "imported_roles": ["toString"]},
         "__proto__": {"capabilities": ["__proto__"], "srchIndexesAllowed": ["hasOwnProperty"]},
         "toString": {"capabilities": ["valueOf"]}}, ""),
}
