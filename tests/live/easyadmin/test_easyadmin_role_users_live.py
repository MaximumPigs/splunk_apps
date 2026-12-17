"""Live tests for the per-role user count on Role management (item 182).

Roles and users are throwaway ones made through ``sandbox``. What the endpoint reports is
compared with what splunkd itself says (a ``| rest`` search over the same users), never with the
test's own idea of it.
"""

import easyadmin_live_support as ea


def _holders(document, role):
    """The count and names; the sole holders have their own tests (item 189)."""
    users = next(r for r in document["roles"] if r["name"] == role)["users"]
    return {"count": users["count"], "names": users["names"]}


def test_the_count_is_the_direct_holders_and_the_names_are_listed(splunk, sandbox, search):
    held = sandbox.create_role(label="easyadmin_hold", imported_roles="user")
    inheriting = sandbox.create_role(label="easyadmin_inh", imported_roles=held)
    first, _ = sandbox.create_user(roles=[held], label="easyadmin_h1")
    second, _ = sandbox.create_user(roles=[held, "user"], label="easyadmin_h2")
    sandbox.create_user(roles=[inheriting], label="easyadmin_h3")   # reaches `held` only through a role

    document = ea.model(splunk)
    # The key below is new in this change: a handler still serving old code fails here, not later.
    assert document["users_shown"] is True and document["users_note"] is None
    assert _holders(document, held) == {"count": 2, "names": sorted([first, second], key=str.lower)}
    assert _holders(document, inheriting)["count"] == 1

    # Splunk's own answer, as a search result.
    rows = search('| rest /services/authentication/users count=0 splunk_server=local '
                  '| search roles="%s" | stats count AS holders' % held)
    assert int(rows[0]["holders"]) == 2


def test_a_role_nobody_holds_has_a_zero_count(splunk, sandbox):
    unused = sandbox.create_role(label="easyadmin_none", imported_roles="user")
    assert _holders(ea.model(splunk), unused) == {"count": 0, "names": []}


def test_a_user_without_edit_user_is_not_shown_any_count(splunk, sandbox):
    plain, password = sandbox.create_user(roles=["user"], label="easyadmin_pl")
    document = ea.model(splunk.as_user(plain, password))
    assert document["users_shown"] is False
    assert all(role["users"] is None for role in document["roles"])
    # No names leak either: not even the caller's own.
    assert plain not in str(document["roles"])


def test_the_counts_for_every_saved_role_match_a_search_of_the_users(splunk, search):
    document = ea.model(splunk)
    rows = search('| rest /services/authentication/users count=0 splunk_server=local '
                  '| fields title roles | mvexpand roles | stats count AS holders BY roles')
    expected = dict((row["roles"], int(row["holders"])) for row in rows)
    shown = dict((role["name"], role["users"]["count"]) for role in document["roles"])
    for name, count in expected.items():
        assert shown.get(name) == count, (name, shown.get(name), count)
    assert all(count == 0 for name, count in shown.items() if name not in expected)


def test_what_the_review_note_says_follows_from_the_model_and_splunks_own_answer(splunk, sandbox, search):
    """Review changes (item 205) names the direct holders of a changed role and, without a number,
    the roles that import it, from ``users.count`` and ``imported_roles``. Both are compared here
    with searches of splunkd itself."""
    base = sandbox.create_role(label="easyadmin_rn", imported_roles="user")
    middle = sandbox.create_role(label="easyadmin_rnm", imported_roles=base)
    outer = sandbox.create_role(label="easyadmin_rno", imported_roles=middle)
    sandbox.create_user(roles=[base], label="easyadmin_rn1")
    sandbox.create_user(roles=[middle], label="easyadmin_rn2")
    sandbox.create_user(roles=[outer, "user"], label="easyadmin_rn3")

    roles = dict((r["name"], r) for r in ea.model(splunk)["roles"])
    assert roles[base]["users"]["count"] == 1   # the direct holder only, as the note says
    rows = search('| rest /services/authorization/roles count=0 splunk_server=local '
                  '| search imported_roles="%s" | fields title' % base)
    assert [row["title"] for row in rows] == [middle]
    assert base in roles[middle]["imported_roles"] and middle in roles[outer]["imported_roles"]
    rows = search('| rest /services/authentication/users count=0 splunk_server=local '
                  '| search roles="%s" | stats count AS holders' % base)
    assert int(rows[0]["holders"]) == roles[base]["users"]["count"]
