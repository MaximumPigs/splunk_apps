"""Checks, without a Splunk, of helpers the restcollector live tests lean on.

``indexed_ids`` waits for the events it reads. Indexing is asynchronous, so a run's
end line can be searchable in ``_internal`` before its events are searchable in the
test index. A helper that searched once then failed with ``[] == [1, 2, ...]`` on
code that was right. That race cannot be staged on a real Splunk, so it is staged
here with a search that answers late.

``when_idle`` calls the saved state endpoint again while a run holds the state, and only then:
the endpoint answers 409 for other refusals too, which a test expects at once.
"""
import importlib.util
import inspect
import os
import sys
import types

import pytest

import restcollector_statecore as statecore

LIVE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live", "restcollector")


class SplunkError(Exception):
    """What the live helpers read of ``splk.rest.SplunkError``: its message and status."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status
        self.body = None


@pytest.fixture
def load_live(monkeypatch):
    """``load(filename)`` imports a live test file without ``splk`` (which plain pytest
    does not have)."""
    splk = types.ModuleType("splk")
    splk.rest = types.ModuleType("splk.rest")
    splk.rest.SplunkError = SplunkError
    monkeypatch.setitem(sys.modules, "splk", splk)
    monkeypatch.setitem(sys.modules, "splk.rest", splk.rest)

    def load(filename):
        name = "restcollector_live_%s_under_test" % filename[:-len(".py")]
        spec = importlib.util.spec_from_file_location(name, os.path.join(LIVE, filename))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    return load


def fake_clock(monkeypatch, module):
    """Puts ``module`` on a clock that only ``sleep`` moves; the list holds its time."""
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(module, "time", types.SimpleNamespace(time=lambda: now[0], sleep=sleep))
    return now


@pytest.fixture
def live(monkeypatch, load_live):
    """The live test module and its conftest, on the fake clock."""
    tests = load_live("test_restcollector_live.py")
    conftest = load_live("conftest.py")
    fake_clock(monkeypatch, conftest)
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


@pytest.fixture
def state_live(monkeypatch, load_live):
    """The saved state live test module, and the time on its fake clock."""
    module = load_live("test_restcollector_state_live.py")
    return module, fake_clock(monkeypatch, module)


def endpoint(refusals):
    """A call that raises each of ``refusals`` in turn, as (status, text), then answers "done".
    ``made`` counts the calls."""
    pending = list(refusals)

    def call():
        call.made += 1
        if not pending:
            return "done"
        status, message = pending.pop(0)
        raise SplunkError("POST /services/restcollector/state failed: HTTP %s %s" % (status, message), status)
    call.made = 0
    return call


# The product's own words: a reword that ``when_idle`` no longer knows turns this red here,
# not in a live run that happens to meet a collector still running.
RUNNING = statecore._running_text("splktest_rc")


def test_when_idle_tries_again_while_the_collector_is_running(state_live):
    module, now = state_live
    call = endpoint([(409, RUNNING), (409, RUNNING)])
    assert module.when_idle(call) == "done"
    assert call.made == 3 and now[0] > 0


@pytest.mark.parametrize("status,message", [
    (409, 'The saved state of "splktest_rc" changed after you opened it (a run or someone else '
          "wrote it); nothing was saved."),
    (500, RUNNING),
], ids=["another-409", "running-text-without-409"])
def test_when_idle_hands_on_any_other_refusal_at_once(state_live, status, message):
    module, now = state_live
    call = endpoint([(status, message)])
    with pytest.raises(SplunkError) as info:
        module.when_idle(call)
    assert info.value.status == status and message in str(info.value)
    assert call.made == 1 and now[0] == 0


def test_when_idle_gives_up_on_a_collector_that_never_stops_running(state_live):
    module, now = state_live
    call = endpoint([(409, RUNNING)] * 1000)
    with pytest.raises(SplunkError) as info:
        module.when_idle(call, timeout=30)
    assert RUNNING in str(info.value)
    assert 30 < now[0] <= 40
