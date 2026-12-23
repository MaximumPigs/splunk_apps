"""The restcollector live tests' ``indexed_ids`` waits for the events it reads.

Indexing is asynchronous, so a run's end line can be searchable in ``_internal``
before its events are searchable in the test index. A helper that searched once
then failed with ``[] == [1, 2, ...]`` on code that was right. That race cannot be
staged on a real Splunk, so it is staged here with a search that answers late.
"""
import importlib.util
import inspect
import os
import sys
import types

import pytest

LIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live", "restcollector")


@pytest.fixture
def live(monkeypatch):
    """The live test module and its conftest, loaded without ``splk`` (which plain pytest
    does not have), on a clock that only ``sleep`` moves."""
    splk = types.ModuleType("splk")
    splk.rest = types.ModuleType("splk.rest")
    splk.rest.SplunkError = type("SplunkError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "splk", splk)
    monkeypatch.setitem(sys.modules, "splk.rest", splk.rest)

    def load(filename, name):
        spec = importlib.util.spec_from_file_location(name, os.path.join(LIVE, filename))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    tests = load("test_restcollector_live.py", "restcollector_live_tests_under_test")
    conftest = load("conftest.py", "restcollector_live_conftest_under_test")
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(conftest, "time", types.SimpleNamespace(time=lambda: now[0], sleep=sleep))
    return tests, conftest


def events_over(conftest, answers):
    """The ``events`` fixture over a search whose index answers ``answers`` in turn (lists of
    ids, the last one from then on). The collector's log holds one line."""
    pending = list(answers)

    def search(spl, **_times):
        if "index=_internal" in spl:
            return [{"_raw": "collector splktest_rc: the end of run line"}]
        ids = pending.pop(0) if len(pending) > 1 else pending[0]
        return [{"id": str(i)} for i in ids]

    target = types.SimpleNamespace(test_index="splk_test")
    return inspect.unwrap(conftest.events)(search, target)


def test_events_that_are_not_searchable_yet_are_waited_for(live):
    tests, conftest = live
    events = events_over(conftest, [[], [2, 1], [3, 1, 2]])
    assert tests.indexed_ids(events, conftest.Collector("splktest_rc"), 3) == [1, 2, 3]


def test_events_that_never_arrive_fail_with_the_count_found_and_the_log(live):
    tests, conftest = live
    events = events_over(conftest, [[], [1, 2]])
    with pytest.raises(pytest.fail.Exception) as info:
        tests.indexed_ids(events, conftest.Collector("splktest_rc"), 3)
    message = str(info.value)
    assert "2 of 3 expected events indexed" in message
    assert "the end of run line" in message
