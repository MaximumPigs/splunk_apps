"""Indexes that easyadmin's live and UI tests create, tracked and removed in one place.

The splk sandbox holds the settings of existing indexes but never creates or deletes one. Index
management's tests create throwaway ``splktest_`` indexes, so this ledger does for them what the
sandbox does for users and roles:

* ``IndexLedger.track(name)`` records a name *before* the create is sent, so an index whose
  create timed out or failed half-way is still found and deleted.
* ``IndexLedger.cleanup()`` runs after every test, pass or fail: it deletes each tracked index in
  the app that defines it, carries on past a delete that fails, then asks splunkd for its index
  list and fails the test if any tracked index is still there.
* ``sweep`` deletes every ``splktest_`` index a killed or interrupted run left behind. It runs at
  the start and the end of a session while the session holds the target (``splk.targetlock``),
  so it cannot delete an index another run is using. ``PREFIX`` is reserved for test objects, so
  nothing else is ever touched.

Only a name with the sandbox prefix can be tracked or deleted. No test creates an index called
``default`` (observed to rewrite the defaults of every index in its app).

The pure ledger takes the client and its error type, so the offline suite covers it with a fake
splunkd (tests/test_easyadmin_index_sandbox.py); the fixtures import splk only when they run.
Not a test module: no test_ prefix. Imported by tests/live/easyadmin/conftest.py and
tests/ui/easyadmin/conftest.py.
"""

import logging
import urllib.parse

import pytest

log = logging.getLogger("splk.live.easyadmin")

LIST_PATH = "/services/data/indexes"


class IndexSandboxError(Exception):
    """A test index could not be removed, or is still listed after its delete."""


def _quote(name):
    return urllib.parse.quote(name, safe="")


def is_test_index(name, prefix):
    """True for ``<prefix><something>``: the only names a test may create or delete."""
    return isinstance(name, str) and name.startswith(prefix) and len(name) > len(prefix)


def listed_names(client):
    """Every index splunkd lists for the client, events and metrics, enabled or not."""
    document = client.request("GET", LIST_PATH, {"count": 0, "datatype": "all"}) or {}
    return {e.get("name") for e in document.get("entry") or [] if e.get("name")}


def delete_index(client, name, prefix, error_type):
    """Delete one test index in the app that defines it. False when splunkd has no such index."""
    if not is_test_index(name, prefix):
        raise ValueError("only %s indexes may be deleted by a test: %r" % (prefix, name))
    try:
        entry = client.request("GET", "/servicesNS/-/-/data/indexes/%s" % _quote(name))["entry"][0]
    except error_type as error:
        if getattr(error, "status", None) == 404:
            return False
        raise
    # A write (and a delete) must go to the app that defines the index (observed, item 199).
    app = (entry.get("acl") or {}).get("app")
    if not app:
        raise error_type("index %s has no app in its listing, so it cannot be deleted" % name)
    client.request("DELETE", "/servicesNS/nobody/%s/data/indexes/%s" % (_quote(app), _quote(name)))
    log.info("Deleted test index %s (app %s)", name, app)
    return True


def sweep(client, prefix, error_type):
    """Delete every test index splunkd lists. Returns ``(deleted, problems)``."""
    deleted, problems = [], []
    for name in sorted(n for n in listed_names(client) if is_test_index(n, prefix)):
        try:
            if delete_index(client, name, prefix, error_type):
                deleted.append(name)
        except error_type as error:
            problems.append("could not delete %s: %s" % (name, error))
    return deleted, problems


class IndexLedger(object):
    """The indexes one test creates. ``track`` each name before the create; ``cleanup`` after."""

    def __init__(self, client, prefix, error_type):
        if not prefix:
            raise ValueError("a prefix is needed: without one every index would be a test's")
        self.client = client
        self.prefix = prefix
        self.error_type = error_type
        self._names = []

    @property
    def names(self):
        return tuple(self._names)

    def track(self, name):
        """Record ``name`` for deletion after the test; returns it. Refuses any other name."""
        if not is_test_index(name, self.prefix):
            raise ValueError("a test may only create indexes named %s...: %r" % (self.prefix, name))
        if name not in self._names:
            self._names.append(name)
        return name

    def cleanup(self):
        """Delete every tracked index, newest first, and prove splunkd no longer lists any.

        Every delete is attempted even when one fails; then one IndexSandboxError names all that
        went wrong. The ledger is emptied either way, so a second call does not repeat the work.
        """
        names, self._names = list(self._names), []
        problems = []
        for name in reversed(names):
            try:
                delete_index(self.client, name, self.prefix, self.error_type)
            except self.error_type as error:
                problems.append("could not delete %s: %s" % (name, error))
        if names:
            try:
                left = listed_names(self.client) & set(names)
            except self.error_type as error:
                problems.append("could not list the indexes to check the deletes: %s" % error)
            else:
                if left:
                    problems.append("still listed after the delete: %s" % ", ".join(sorted(left)))
        if problems:
            raise IndexSandboxError("indexes the test created were not all removed: "
                                    + "; ".join(problems))


# ----------------------------------------------------------------- fixtures

def _splk():
    # Imported here, not at the top: the offline suite imports this module without tools/ on its path.
    from splk.rest import SplunkError
    from splk.sandbox import PREFIX
    return PREFIX, SplunkError


@pytest.fixture(scope="session", autouse=True)
def _index_sweep(_sandbox_session, sandbox_client):
    """Remove test indexes a killed run left, and any this session leaves (then fail the run).

    After ``_sandbox_session``, so the target is held before anything is deleted.
    """
    prefix, error_type = _splk()
    deleted, problems = sweep(sandbox_client, prefix, error_type)
    for name in deleted:
        log.warning("Swept test index %s left behind by an earlier run", name)
    for problem in problems:
        log.error("Sweeping test indexes: %s", problem)
    yield
    deleted, problems = sweep(sandbox_client, prefix, error_type)
    if deleted or problems:
        pytest.fail("Test indexes were left at the end of the run (deleted now): %s"
                    % "; ".join(deleted + problems), pytrace=False)


@pytest.fixture
def index_sandbox(sandbox_client):
    """An ``IndexLedger``: ``index_sandbox.track(name)`` before creating ``name``; deleted after."""
    prefix, error_type = _splk()
    ledger = IndexLedger(sandbox_client, prefix, error_type)
    yield ledger
    try:
        ledger.cleanup()
    except IndexSandboxError as error:
        pytest.fail(str(error), pytrace=False)
