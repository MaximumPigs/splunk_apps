"""Fixtures for restcollector's UI tests, on top of the shared ones in tests/ui/conftest.py.

A collector is a modular input stanza created through ``sandbox`` (a ``splktest_`` name, deleted
after the test whatever happens). Its URL is on the ``.invalid`` top-level domain, which never
resolves, so a collector that runs (interval 3600 runs once on creation) fails at once and sends
nothing anywhere; the query holds a marker the page must never show.

An account the page creates is removed again through the app's own endpoint, which also removes
its secrets; anything left behind fails the test (and the environment guard would remove it).
"""

import secrets
import urllib.parse

import pytest

from restcollector_ui_helpers import (
    ACCOUNT_CONF, ACCOUNTS, APP, PASSWORDS, REALM_PREFIX, SCHEME, input_content)


@pytest.fixture(scope="session")
def scheme_registered(sandbox_client):
    """The input scheme is known to splunkd (the app is deployed and, the first time, restarted)."""
    from splk.rest import SplunkError
    try:
        sandbox_client.request("GET", "/services/data/modular-inputs/%s" % SCHEME)
    except SplunkError as exc:
        pytest.fail("The %s input scheme is not registered on the target (HTTP %s): deploy the app "
                    "(`splk deploy %s --restart`) and try again." % (SCHEME, exc.status, APP))


class Collector(object):
    def __init__(self, stanza, marker):
        self.stanza = stanza
        self.marker = marker


@pytest.fixture
def collector(sandbox, target, scheme_registered):
    """``make(**settings)`` creates a collector (hourly, into the test index) and returns it."""
    def make(**settings):
        marker = "mk" + secrets.token_hex(6)
        settings.setdefault("collect_url", "https://splktest.invalid/v1/items?apikey=%s" % marker)
        settings.setdefault("interval", "3600")
        settings.setdefault("index", target.test_index)
        stanza = sandbox.create_modinput(APP, SCHEME, label="rcui", **settings)
        return Collector(stanza, marker)
    return make


@pytest.fixture
def inputs(sandbox):
    """``(stanza) -> content | None``: a collector as splunkd holds it."""
    return lambda stanza: input_content(sandbox.client, stanza)


class UiAccounts(object):
    """Accounts a UI test makes through the page (or the endpoint): removed afterwards."""

    def __init__(self, client, sandbox):
        self.client = client
        self.sandbox = sandbox
        self.made = []

    def track(self, name):
        if name not in self.made:
            self.made.append(name)

    def create(self, name=None, **body):
        """Create an account through the endpoint as the admin and track it."""
        from splk.sandbox import new_name
        name = name or new_name("acct")
        self.client.request("POST", ACCOUNTS, json_body=dict(body, action="create", name=name))
        self.track(name)
        return name

    def secret_names(self, name):
        answer = self.client.request("GET", PASSWORDS, {"count": 0})
        return sorted(e["content"]["username"] for e in answer.get("entry", [])
                      if e["content"].get("realm") == REALM_PREFIX + name)

    def stanza(self, name):
        """The account's stanza content, or None when there is none."""
        from splk.rest import SplunkError
        try:
            return self.client.request("GET", "%s/%s" % (ACCOUNT_CONF, urllib.parse.quote(name, safe="")))[
                "entry"][0]["content"]
        except SplunkError as exc:
            if exc.status == 404:
                return None
            raise

    def forget_identity(self, name):
        """Blank which service account and key are recorded, where the app records it
        (``sandbox.update`` would post to the creator's own namespace, which the app never reads)."""
        self.client.request("POST", "%s/%s" % (ACCOUNT_CONF, urllib.parse.quote(name, safe="")),
                            {"service_account_email": "", "service_account_key_id": ""})

    def delete(self, name):
        return self.client.request("POST", "%s/%s" % (ACCOUNTS, urllib.parse.quote(name, safe="")),
                                   json_body={"action": "delete"})

    def cleanup(self):
        """Delete every account this test made, through the endpoint (which removes its secrets).
        A collector that still names one is deleted first, as the sandbox would at its own cleanup:
        this runs before it."""
        import json
        from splk.rest import SplunkError
        problems = []
        for name in self.made:
            for _ in range(2):
                try:
                    self.delete(name)
                    break
                except SplunkError as exc:
                    if exc.status == 404:
                        break
                    try:
                        users = json.loads(exc.body or "{}").get("collectors", []) if exc.status == 409 else []
                    except ValueError:
                        users = []
                    if not users:
                        problems.append("%s: could not be deleted (HTTP %s)" % (name, exc.status))
                        break
                    for stanza in users:
                        self.sandbox.delete_modinput(SCHEME, stanza)
            if self.stanza(name) is not None:
                problems.append("the stanza of %s was left" % name)
            if self.secret_names(name):
                problems.append("a secret of %s was left" % name)
        return problems


@pytest.fixture
def accounts(sandbox):
    ledger = UiAccounts(sandbox.client, sandbox)
    yield ledger
    problems = ledger.cleanup()
    assert not problems, problems


@pytest.fixture
def reader_page(sandbox, web):
    """A tab signed in as a throwaway user who may open the app but holds no admin role."""
    def open_as_reader(label="rcui_ro"):
        role = sandbox.create_role(label=label, imported_roles="user")
        name, password = sandbox.create_user(roles=[role], label=label)
        current = sandbox.client.request("GET", "/services/apps/local/%s" % APP)["entry"][0]["acl"]
        readers = list((current.get("perms") or {}).get("read") or [])
        if "*" not in readers:
            sandbox.set_app_permissions(APP, read=readers + [role])
        return web.new_user_page(name, password)
    return open_as_reader
