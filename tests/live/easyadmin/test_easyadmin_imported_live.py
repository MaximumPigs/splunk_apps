"""What splunkd reports as ``imported_<field>`` for a role's settings, on a real Splunk.

Role management works these values out in the browser from staged imports and values, so the
rules it follows are pinned here against splunkd itself: the hand-made cases the page script is
also held to, and a few random import graphs. See ``tests/easyadmin_imported_cases.py``.
Every role is a throwaway; names are chosen, not random, where their order decides a value.
"""

import random
import urllib.parse

from easyadmin_imported_cases import CASES, LISTS, NOT_REPORTED, RULED, splunkd_imported
from easyadmin_live_support import as_set, text
from splk.sandbox import new_name


def _roles(client):
    entries = client.request("GET", "/services/authorization/roles", {"count": "0"})["entry"]
    return dict((entry["name"], entry["content"]) for entry in entries)


def _reached(roles, name):
    seen, stack = set(), [name]
    while stack:
        current = stack.pop()
        imports = roles.get(current, {}).get("imported_roles") or []
        for other in [imports] if isinstance(imports, str) else imports:
            if other not in seen:
                seen.add(other)
                stack.append(other)
    seen.discard(name)
    return sorted(seen)


def _value(content, field):
    """A role's own value in the shape the app's model holds it."""
    if field in LISTS:
        return sorted(as_set(content.get(field)))
    return text(content.get(field))


def _check(roles, name, field):
    """splunkd's imported_<field> for ``name`` is what the rule gives for the roles it reaches."""
    sources = [(other, _value(roles[other], field)) for other in _reached(roles, name)]
    reported = roles[name].get("imported_" + field)
    got = sorted(as_set(reported)) if field in LISTS else text(reported)
    assert got == splunkd_imported(field, sources), (name, field, sources)


def test_each_hand_made_case_is_what_splunkd_reports(sandbox):
    prefix = new_name("imp")
    importers = {}
    for number, (case, (field, sources, expected)) in enumerate(sorted(CASES.items())):
        # The roles of a case share a prefix, so their names sort as the case's short names do.
        names = []
        for short, value in sources:
            name = "%s_%02d_%s" % (prefix, number, short)
            sandbox.create("role", name=name, **{field: value if value != [] else ""})
            names.append(name)
        importer = "%s_%02d" % (prefix, number)
        attributes = {"imported_roles": names} if names else {}
        sandbox.create("role", name=importer, **attributes)
        importers[case] = (importer, field, expected)
    roles = _roles(sandbox.client)
    for case, (name, field, expected) in sorted(importers.items()):
        reported = roles[name].get("imported_" + field)
        got = sorted(as_set(reported)) if field in LISTS else text(reported)
        assert got == expected, (case, field, reported)


def test_random_import_graphs_report_what_the_rules_give(sandbox):
    """Four graphs of eight roles: imports of imports, every ruled field, names in any order."""
    for seed in range(4):
        chooser = random.Random(seed)
        prefix = new_name("impg")
        # Names that sort differently from the order the roles are made in.
        shorts = chooser.sample(["a", "a-z", "a.z", "a_z", "a1", "b", "m", "z0"], 8)
        names = []
        for short in shorts:
            name = "%s_%s" % (prefix, short)
            attributes = {
                "srchJobsQuota": chooser.choice([0, 1, 5, 20, 20, 7]),
                "rtSrchJobsQuota": chooser.choice([1, 2, 9, 30]),
                "srchDiskQuota": chooser.choice([0, 50, 500, 5000]),
                "srchTimeWin": chooser.choice([-1, -1, 0, 60, 3600]),
                "srchTimeEarliest": chooser.choice([-1, 0, 60, 3600, 86400]),
                "srchFilter": chooser.choice(["", "", "host=b", "host=a", "sourcetype=x"]),
                "srchFederatedProvidersAllowed": chooser.sample(["*", "p1", "p2", "p3"], chooser.randint(1, 2)),
                "srchFederatedProvidersDefault": chooser.sample(["*", "p1", "p2", "p3"], chooser.randint(1, 2)),
                "defaultApp": "search",
                "cumulativeSrchJobsQuota": 3,
                "cumulativeRTSrchJobsQuota": 3,
            }
            # Only earlier roles: splunkd refuses a cycle.
            imports = chooser.sample(names, min(len(names), chooser.choice([0, 1, 1, 2, 3])))
            if imports:
                attributes["imported_roles"] = imports
            sandbox.create("role", name=name, **attributes)
            names.append(name)
        roles = _roles(sandbox.client)
        assert any(len(_reached(roles, name)) > len(roles[name]["imported_roles"]) for name in names), \
            "premise: some role reaches another through an import of an import"
        for name in names:
            for field in RULED:
                _check(roles, name, field)
            for field in NOT_REPORTED:
                assert "imported_" + field not in roles[name], (name, field)


def test_a_change_to_an_imported_role_is_in_the_importers_next_read(sandbox):
    prefix = new_name("impc")
    child, parent = prefix + "_child", prefix + "_parent"
    sandbox.create("role", name=child, srchJobsQuota=4)
    sandbox.create("role", name=parent, imported_roles=child)
    path = "/services/authorization/roles/%s" % urllib.parse.quote(parent, safe="")
    content = sandbox.client.request("GET", path)["entry"][0]["content"]
    assert text(content["imported_srchJobsQuota"]) == "4"
    sandbox.update("role", child, srchJobsQuota=20)
    content = sandbox.client.request("GET", path)["entry"][0]["content"]
    assert text(content["imported_srchJobsQuota"]) == "20"


def test_a_new_role_has_no_filter_until_it_is_given_one(sandbox):
    """The page counts a staged new role's filter as known to be empty before the role exists."""
    name = new_name("impn")
    sandbox.create("role", name=name)
    assert _roles(sandbox.client)[name].get("srchFilter") == ""
