"""Fixtures for the restcollector live tests.

A collector is a modular input stanza, created through ``sandbox`` (which
deletes it, and any leftover ``splktest_`` stanza, whatever happens). The
tests that need an HTTPS API use the owner's mock; its address and test
credentials come from the process environment (the loop's .env, loaded by the
``target`` fixture) and never appear in the repository, in SPL or in a log.
Searches use ``source="restcollector://<stanza>"``, never the URL.
"""
import os
import time
import urllib.parse

import pytest

APP = "restcollector"
SCHEME = "restcollector"
MOCK_VARIABLE = "RESTCOLLECTOR_MOCK_URL"


@pytest.fixture(scope="session")
def mock_url(target):
    """The mock API's base URL (``https://...``, no trailing slash)."""
    url = os.environ.get(MOCK_VARIABLE, "").strip().rstrip("/")
    if not url.startswith("https://"):
        pytest.fail(
            "%s is not set (or does not start with https://). The restcollector live tests "
            "that call the mock API need its base URL in the development loop's environment "
            "(the instance .env, from the owner's `terraform output -raw test_settings`). "
            "This is a failure, not a skip: the behaviour was not observed." % MOCK_VARIABLE)
    return url


@pytest.fixture(scope="session")
def scheme_registered(splunk):
    """The input scheme is known to splunkd (the app is deployed and, the first
    time, splunkd restarted)."""
    from splk.rest import SplunkError
    try:
        splunk.request("GET", "/services/data/modular-inputs/%s" % SCHEME)
    except SplunkError as exc:
        pytest.fail("The %s input scheme is not registered on the target (HTTP %s): deploy the app "
                    "(`splk deploy %s --restart`) and try again." % (SCHEME, exc.status, APP))


class Collector:
    def __init__(self, stanza):
        self.stanza = stanza
        self.source = "%s://%s" % (SCHEME, stanza)


@pytest.fixture
def collector(sandbox, target, scheme_registered):
    """``make(**settings)`` creates a collector writing into the test index."""
    def make(stanza=None, **settings):
        settings.setdefault("interval", "3600")
        stanza = sandbox.create_modinput(APP, SCHEME, stanza=stanza, label="rc",
                                         index=target.test_index, **settings)
        return Collector(stanza)
    return make


@pytest.fixture
def events(search, target):
    """``wait(collector, count)`` polls until the collector has indexed ``count`` events,
    then returns them (oldest first) with ``epoch`` = ``_time`` and ``_raw``."""
    def wait(collector, count, timeout=180, fields=()):
        spl = ('search index=%s source="%s" | sort 0 _time | eval epoch=_time '
               '| table epoch _raw sourcetype source %s'
               % (target.test_index, collector.source, " ".join('"%s"' % f for f in fields)))
        deadline = time.time() + timeout
        rows = []
        while time.time() < deadline:
            rows = search(spl, earliest="-1h", latest="+1d")
            if len(rows) >= count:
                return rows
            time.sleep(5)
        pytest.fail("%s: %d of %d expected events indexed within %d s; the collector's log lines:\n%s"
                    % (collector.stanza, len(rows), count, timeout, "\n".join(log_lines(search, collector))))
    return wait


def log_lines(search, collector, wait=0):
    """The collector's lines in restcollector.log, searched in _internal."""
    spl = ('search index=_internal source=*restcollector.log "collector %s:" | sort 0 _time | table _raw'
           % collector.stanza)
    deadline = time.time() + wait
    while True:
        rows = search(spl, earliest="-1h", latest="+1d")
        if rows or time.time() >= deadline:
            return [row["_raw"] for row in rows]
        time.sleep(5)


@pytest.fixture
def collector_log(search):
    return lambda collector, wait=0: log_lines(search, collector, wait)


# ------------------------------------------------------------- accounts

ACCOUNTS = "/services/restcollector/accounts"
REALM_PREFIX = "restcollector_account_"
PASSWORDS = "/servicesNS/nobody/%s/storage/passwords" % APP
ACCOUNT_CONF = "/servicesNS/nobody/%s/configs/conf-restcollector_accounts" % APP


def secret_path(account, name):
    """The entity path of one secret of an account (realm:name:, URL-quoted)."""
    return "%s/%s" % (PASSWORDS, urllib.parse.quote("%s%s:%s:" % (REALM_PREFIX, account, name), safe=""))


def realm_secrets(splunk, account):
    """The names of the secrets in an account's realm, read as admin (the values are
    in the answer and are dropped here)."""
    answer = splunk.request("GET", PASSWORDS, {"count": 0})
    return sorted(e["content"]["username"] for e in answer.get("entry", [])
                  if e["content"].get("realm") == REALM_PREFIX + account)


class Accounts:
    """The accounts endpoint as the admin client sees it, and the cleanup of what a test made."""

    def __init__(self, client, sandbox):
        self.client = client
        self.sandbox = sandbox
        self.made = []

    @staticmethod
    def secret_path(name, field):
        return secret_path(name, field)

    @staticmethod
    def conf_path(name):
        return "%s/%s" % (ACCOUNT_CONF, urllib.parse.quote(name, safe=""))

    def create(self, name=None, **body):
        from splk.sandbox import new_name
        name = name or new_name("acct")
        answer = self.client.request("POST", ACCOUNTS, json_body=dict(body, action="create", name=name))
        self.made.append(name)
        return name, answer

    def update(self, name, **body):
        return self.client.request("POST", "%s/%s" % (ACCOUNTS, name), json_body=dict(body, action="update"))

    def get(self, name):
        return self.client.request("GET", "%s/%s" % (ACCOUNTS, name))

    def delete(self, name):
        return self.client.request("POST", "%s/%s" % (ACCOUNTS, name), json_body={"action": "delete"})

    def cleanup(self):
        """Delete every account this test made: through the endpoint, then whatever it left
        (an account whose stanza the test removed by hand leaves its secrets). A collector that
        still uses one is deleted first, as the sandbox would at its own cleanup."""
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
                        problems.append("%s: %s" % (name, exc))
                        break
                    for stanza in users:
                        self.sandbox.delete_modinput(SCHEME, stanza)
            for field in realm_secrets(self.client, name):
                problems.append("a secret of %s was left (%s); deleted" % (name, field))
                try:
                    self.client.request("DELETE", secret_path(name, field))
                except SplunkError:
                    pass
            try:
                self.client.request("GET", "%s/%s" % (ACCOUNT_CONF, name))
            except SplunkError as exc:
                if exc.status != 404:
                    problems.append("%s: the stanza could not be checked (HTTP %s)" % (name, exc.status))
            else:
                problems.append("the stanza of %s was left; deleted" % name)
                try:
                    self.client.request("DELETE", "%s/%s" % (ACCOUNT_CONF, name))
                except SplunkError:
                    pass
        return problems


@pytest.fixture
def account(splunk, sandbox):
    """``accounts.create(name=None, **settings)`` makes an account through the endpoint (a
    ``splktest_`` name); every one is deleted afterwards, with its secrets, even when the test
    fails, and a test that leaves anything behind fails."""
    accounts = Accounts(splunk, sandbox)
    yield accounts
    problems = accounts.cleanup()
    assert not problems, problems


@pytest.fixture(scope="session")
def mock_credentials(mock_url):
    """(user name, password) the mock accepts, from the environment; never printed."""
    user = os.environ.get("RESTCOLLECTOR_MOCK_USERNAME", "")
    password = os.environ.get("RESTCOLLECTOR_MOCK_PASSWORD", "")
    if not user or not password:
        pytest.fail("RESTCOLLECTOR_MOCK_USERNAME and RESTCOLLECTOR_MOCK_PASSWORD are not set; "
                    "this is a failure, not a skip: authentication was not observed.")
    return user, password



@pytest.fixture(scope="session")
def mock_client(mock_url):
    """(client id, client secret) the mock's OAuth token endpoint accepts, from the
    environment; never printed."""
    client_id = os.environ.get("RESTCOLLECTOR_MOCK_CLIENT_ID", "")
    secret = os.environ.get("RESTCOLLECTOR_MOCK_CLIENT_SECRET", "")
    if not client_id or not secret:
        pytest.fail("RESTCOLLECTOR_MOCK_CLIENT_ID and RESTCOLLECTOR_MOCK_CLIENT_SECRET are not set; "
                    "this is a failure, not a skip: OAuth was not observed.")
    return client_id, secret


@pytest.fixture(scope="session")
def mock_hmac_secret(mock_url):
    """The key the mock's /auth/hmac route verifies signatures with, from the environment;
    never printed."""
    key = os.environ.get("RESTCOLLECTOR_MOCK_HMAC_SECRET", "")
    if not key:
        pytest.fail("RESTCOLLECTOR_MOCK_HMAC_SECRET is not set; this is a failure, not a skip: "
                    "HMAC signing was not observed.")
    return key
