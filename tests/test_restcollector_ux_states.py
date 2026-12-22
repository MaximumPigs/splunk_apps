"""The UX audit opens the account form of every authentication type.

`splk ux` scans only the states ux.toml lists, so a type without one is never checked by axe
in either theme. This holds the list to the types the app has."""
import os

import pytest

import restcollector_accountscore as accounts
import restcollector_core as core

# Python 3.11 and later; CI also runs the suite on 3.9.
tomllib = pytest.importorskip("tomllib")

UX_TOML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "restcollector", "ux.toml")
ADD = "#restcollector-configuration .rc-add"
CHOOSER = "#rc-f-authentication"
DEFAULT_TYPE = "none"


def _account_states():
    """The Configuration view's states that open the new-account form, by the type they choose."""
    with open(UX_TOML, "rb") as handle:
        states = tomllib.load(handle)["views"]["configuration"]["states"]
    chosen = {}
    for state in states:
        if state.get("click") == [ADD]:
            kind = dict(state.get("select", [])).get(CHOOSER, DEFAULT_TYPE)
            chosen.setdefault(kind, []).append(state)
    return chosen


def _fields(kind):
    """The ids of the fields the form draws for this type."""
    schema = next(t for t in accounts.account_schema()["types"] if t["id"] == kind)
    return {"#rc-f-" + item["name"] for item in schema["settings"] + schema["secrets"]}


def test_the_default_form_is_audited():
    assert DEFAULT_TYPE in _account_states()


@pytest.mark.parametrize("kind", [k for k in core.AUTH_TYPES if k != DEFAULT_TYPE])
def test_the_form_of_each_authentication_type_is_audited(kind):
    states = _account_states().get(kind)
    assert states, "ux.toml has no account form state for the type %r" % kind
    # The default form draws none of a type's fields, so waiting for one shows the choice took.
    assert any(state.get("ready") in _fields(kind) for state in states), (
        "no %r state waits for a field of that type" % kind)
