"""The ledger that removes the indexes easyadmin's live and UI tests create, against a fake splunkd.

The live and UI tests rely on it to leave no ``splktest_`` index behind, pass or fail, so what it
deletes (and what it must never delete) is proven here, offline.
"""

import urllib.parse

import pytest

import easyadmin_index_sandbox as ixs

PREFIX = "splktest_"


class FakeError(Exception):
    def __init__(self, message, status=None):
        super(FakeError, self).__init__(message)
        self.status = status


class FakeSplunk(object):
    """Indexes by name -> app. ``refuse_delete`` names fail their DELETE; ``sticky`` ones stay listed."""

    def __init__(self, indexes, refuse_delete=(), sticky=(), list_fails=False):
        self.indexes = dict(indexes)
        self.refuse_delete = set(refuse_delete)
        self.sticky = set(sticky)
        self.list_fails = list_fails
        self.calls = []

    def request(self, method, path, params=None):
        self.calls.append((method, path))
        if method == "GET" and path == ixs.LIST_PATH:
            if self.list_fails:
                raise FakeError("splunkd is down", status=503)
            assert params == {"count": 0, "datatype": "all"}
            return {"entry": [{"name": n} for n in sorted(self.indexes)]}
        if method == "GET" and path.startswith("/servicesNS/-/-/data/indexes/"):
            name = urllib.parse.unquote(path.rsplit("/", 1)[1])
            if name not in self.indexes:
                raise FakeError("not found", status=404)
            return {"entry": [{"name": name, "acl": {"app": self.indexes[name]}}]}
        if method == "DELETE":
            parts = path.split("/")
            app, name = urllib.parse.unquote(parts[3]), urllib.parse.unquote(parts[-1])
            assert parts[:3] == ["", "servicesNS", "nobody"] and parts[4:6] == ["data", "indexes"]
            if name in self.refuse_delete:
                raise FakeError("In handler 'indexes': refused", status=500)
            if self.indexes.get(name) != app:
                raise FakeError("The sourceApp doesn't equal callerApp", status=404)
            if name not in self.sticky:
                del self.indexes[name]
            return {}
        raise AssertionError("unexpected request %s %s" % (method, path))

    def deletes(self):
        return [path for method, path in self.calls if method == "DELETE"]


def _ledger(client):
    return ixs.IndexLedger(client, PREFIX, FakeError)


@pytest.mark.parametrize("name", ["main", "splk_test", "", PREFIX, None, ["splktest_a"], "Splktest_a", "x_splktest_a"])
def test_only_a_name_with_the_prefix_can_be_tracked(name):
    with pytest.raises(ValueError):
        _ledger(FakeSplunk({})).track(name)


def test_a_ledger_without_a_prefix_is_refused():
    with pytest.raises(ValueError):
        ixs.IndexLedger(FakeSplunk({}), "", FakeError)


def test_cleanup_deletes_each_tracked_index_in_its_own_app_newest_first_and_nothing_else():
    splunk = FakeSplunk({"main": "system", "splk_test": "search", "splktest_a": "search",
                         "splktest_b": "easyadmin", "splktest_other": "search"})
    ledger = _ledger(splunk)
    assert ledger.track("splktest_a") == "splktest_a"
    ledger.track("splktest_b")
    ledger.track("splktest_a")                      # tracked twice: deleted once
    assert ledger.names == ("splktest_a", "splktest_b")
    ledger.cleanup()
    assert splunk.deletes() == ["/servicesNS/nobody/easyadmin/data/indexes/splktest_b",
                                "/servicesNS/nobody/search/data/indexes/splktest_a"]
    assert set(splunk.indexes) == {"main", "splk_test", "splktest_other"}
    assert ledger.names == ()


def test_a_tracked_index_that_was_never_created_is_not_an_error():
    splunk = FakeSplunk({"main": "system"})
    ledger = _ledger(splunk)
    ledger.track("splktest_never")
    ledger.cleanup()
    assert splunk.deletes() == []


def test_an_untouched_ledger_makes_no_request():
    splunk = FakeSplunk({"splktest_a": "search"})
    _ledger(splunk).cleanup()
    assert splunk.calls == []


def test_a_failed_delete_does_not_stop_the_others_and_is_reported():
    splunk = FakeSplunk({"splktest_a": "search", "splktest_b": "search"}, refuse_delete={"splktest_b"})
    ledger = _ledger(splunk)
    ledger.track("splktest_a")
    ledger.track("splktest_b")
    with pytest.raises(ixs.IndexSandboxError) as error:
        ledger.cleanup()
    assert "splktest_a" not in splunk.indexes
    assert "could not delete splktest_b" in str(error.value)
    assert "still listed after the delete: splktest_b" in str(error.value)
    # Emptied either way: a second cleanup does not repeat the work or the report.
    ledger.cleanup()


def test_an_index_still_listed_after_its_delete_fails_the_cleanup():
    splunk = FakeSplunk({"splktest_a": "search"}, sticky={"splktest_a"})
    ledger = _ledger(splunk)
    ledger.track("splktest_a")
    with pytest.raises(ixs.IndexSandboxError) as error:
        ledger.cleanup()
    assert str(error.value).endswith("still listed after the delete: splktest_a")


def test_a_listing_that_fails_after_the_deletes_is_reported_not_taken_as_gone():
    splunk = FakeSplunk({"splktest_a": "search"}, list_fails=True)
    ledger = _ledger(splunk)
    ledger.track("splktest_a")
    with pytest.raises(ixs.IndexSandboxError) as error:
        ledger.cleanup()
    assert "could not list the indexes to check the deletes" in str(error.value)


def test_an_unexpected_error_reading_the_index_is_reported_not_swallowed():
    class Broken(FakeSplunk):
        def request(self, method, path, params=None):
            if method == "GET" and path.startswith("/servicesNS/-/-/"):
                raise FakeError("server error", status=500)
            return FakeSplunk.request(self, method, path, params)
    ledger = _ledger(Broken({"splktest_a": "search"}))
    ledger.track("splktest_a")
    with pytest.raises(ixs.IndexSandboxError) as error:
        ledger.cleanup()
    assert "could not delete splktest_a: server error" in str(error.value)


def test_delete_index_refuses_a_name_without_the_prefix():
    splunk = FakeSplunk({"main": "system"})
    with pytest.raises(ValueError):
        ixs.delete_index(splunk, "main", PREFIX, FakeError)
    assert splunk.calls == []


def test_a_name_is_quoted_into_its_own_path_segment():
    splunk = FakeSplunk({"splktest_a b/../c": "my app"})
    ixs.delete_index(splunk, "splktest_a b/../c", PREFIX, FakeError)
    assert splunk.deletes() == ["/servicesNS/nobody/my%20app/data/indexes/splktest_a%20b%2F..%2Fc"]


def test_sweep_deletes_every_test_index_and_only_those():
    splunk = FakeSplunk({"main": "system", "splk_test": "search", "_internal": "system",
                         "splktest_left": "search", "splktest_also": "easyadmin", "splktest_stuck": "search"},
                        refuse_delete={"splktest_stuck"})
    deleted, problems = ixs.sweep(splunk, PREFIX, FakeError)
    assert deleted == ["splktest_also", "splktest_left"]
    assert problems == ["could not delete splktest_stuck: In handler 'indexes': refused"]
    assert set(splunk.indexes) == {"main", "splk_test", "_internal", "splktest_stuck"}


def test_sweep_of_a_clean_target_deletes_nothing():
    splunk = FakeSplunk({"main": "system"})
    assert ixs.sweep(splunk, PREFIX, FakeError) == ([], [])
    assert splunk.deletes() == []
