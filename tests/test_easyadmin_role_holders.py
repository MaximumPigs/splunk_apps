"""Unit tests for the per-role user count on Role management (easyadmin_core.role_holders)."""

import json

import easyadmin_core as core
from test_easyadmin_core import FakeGateway


class UsersGateway(FakeGateway):
    """FakeGateway that can also list users, and records whether it was asked."""

    def __init__(self, users=None, list_error=None, **kwargs):
        super(UsersGateway, self).__init__(**kwargs)
        self.users = users or []
        self.list_error = list_error
        self.user_requests = 0

    def list_users(self):
        self.user_requests += 1
        if self.list_error:
            raise self.list_error
        return self.users


def user(name, *roles):
    return {"name": name, "content": {"roles": list(roles)}}


ROLES = {"user": {}, "power": {"imported_roles": ["user"]}, "empty": {}}
CAPS = ("edit_roles", "edit_user")


def model(users, caps=CAPS, **kwargs):
    gateway = UsersGateway(users=users, roles=ROLES, user_capabilities=caps, **kwargs)
    return core.read_model(gateway), gateway


def counted(users):
    """The count and names of a role's holders; the sole holders have their own tests."""
    return {"count": users["count"], "names": users["names"]}


def by_name(result):
    return {role["name"]: role for role in result["roles"]}


def test_only_direct_holders_are_counted_not_users_who_inherit_the_role():
    result, _ = model([user("a", "user"), user("b", "user", "power"), user("c", "power")])
    roles = by_name(result)
    assert counted(roles["user"]["users"]) == {"count": 2, "names": ["a", "b"]}
    assert counted(roles["power"]["users"]) == {"count": 2, "names": ["b", "c"]}
    assert result["users_shown"] is True and result["users_note"] is None


def test_a_role_nobody_holds_has_a_zero_count_not_a_missing_one():
    result, _ = model([user("a", "user")])
    assert counted(by_name(result)["empty"]["users"]) == {"count": 0, "names": []}


def test_sixty_holders_give_the_exact_count_and_fifty_names_sorted_ignoring_case():
    users = [user("U%02d" % n if n % 2 else "u%02d" % n, "empty") for n in range(60)]
    result, _ = model(users)
    holders = by_name(result)["empty"]["users"]
    assert holders["count"] == 60
    assert len(holders["names"]) == core.MAX_HOLDER_NAMES == 50
    assert holders["names"] == sorted(holders["names"], key=str.lower)
    assert holders["names"][0] == "u00" and holders["names"][1] == "U01"


def test_a_role_listed_twice_for_one_user_counts_once():
    result, _ = model([user("a", "user", "user")])
    assert counted(by_name(result)["user"]["users"]) == {"count": 1, "names": ["a"]}


def test_nameless_users_unknown_roles_and_a_single_string_are_handled():
    entries = [{"name": None, "content": {"roles": ["user"]}},
               {"name": "", "content": {"roles": ["user"]}},
               user("a", "gone"),
               {"name": "b", "content": {"roles": "user"}},
               {"name": "c", "content": None},
               {"name": "d"}]
    result, _ = model(entries)
    roles = by_name(result)
    assert counted(roles["user"]["users"]) == {"count": 1, "names": ["b"]}
    assert "gone" not in roles


def test_without_edit_user_no_users_request_is_made_and_nothing_is_shown():
    result, gateway = model([user("a", "user")], caps=("edit_roles",))
    assert gateway.user_requests == 0
    assert result["users_shown"] is False
    assert all(role["users"] is None for role in result["roles"])
    assert result["users_note"] is None


def test_a_refused_users_request_still_gives_the_model_with_the_reason():
    refusal = core.GatewayError("Client is not authorized to perform requested action", status=403)
    result, gateway = model([], list_error=refusal)
    assert gateway.user_requests == 1
    assert result["users_shown"] is False
    assert all(role["users"] is None for role in result["roles"])
    assert result["users_note"] == ("User counts are not shown: Splunk did not list the users "
                                    "(Client is not authorized to perform requested action).")
    assert [role["name"] for role in result["roles"]] == ["empty", "power", "user"]


def test_the_model_with_counts_round_trips_through_the_handler():
    gateway = UsersGateway(users=[user("a", "user")], roles=ROLES, user_capabilities=CAPS)
    status, payload = core.handle_request("GET", None, gateway)
    assert status == 200
    sent = json.loads(json.dumps(payload))
    assert sent["users_shown"] is True
    assert {role["name"]: role["users"]["count"] for role in sent["roles"]} == {
        "empty": 0, "power": 0, "user": 1}


def test_role_holders_is_pure_and_covers_every_requested_role():
    assert core.role_holders([], ["x", "y"]) == {
        "x": {"count": 0, "names": [], "sole": 0, "sole_names": []},
        "y": {"count": 0, "names": [], "sole": 0, "sole_names": []}}
