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
    def make(**settings):
        settings.setdefault("interval", "3600")
        stanza = sandbox.create_modinput(APP, SCHEME, label="rc", index=target.test_index, **settings)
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
