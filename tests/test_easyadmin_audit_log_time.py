"""easyadmin.log's time is UTC with its offset, whatever zone the request ran in.

splunkd runs a request in its user's time zone. The log used local time, so once the owner's admin
was set to Australia/Sydney its lines carried the Sydney clock, Splunk indexed them 11 hours ahead
and every Recent changes row, and every search up to now, left them out (23 live tests red on
2026-12-19, the base commit of item 230 among them).
"""

import calendar
import importlib
import logging
import re
import sys
import time
import types

import pytest

import easyadmin_core as core

LINE = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d,\d{3}\+0000) (INFO|WARNING) user=\S+ ")


@pytest.fixture
def zone(monkeypatch):
    """Run the process in the named IANA zone, as splunkd does for the requesting user."""
    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield use
    monkeypatch.undo()
    time.tzset()


def record(created):
    made = logging.LogRecord("easyadmin", logging.INFO, __file__, 1, "user=admin role=r updated {}", None, None)
    made.created = created
    made.msecs = (created % 1) * 1000
    return made


@pytest.mark.parametrize("name", ["UTC", "Australia/Sydney", "America/Los_Angeles", "Asia/Kolkata",
                                  "Pacific/Chatham"])
def test_the_time_is_utc_whatever_zone_the_process_runs_in(zone, name):
    zone(name)
    epoch = 1797731875.25  # 2026-12-20 01:57:55.250 UTC
    formatter = core.AuditFormatter("%(asctime)s %(levelname)s %(message)s")
    assert formatter.format(record(epoch)) == "2026-12-20 01:57:55,250+0000 INFO user=admin role=r updated {}"


def test_the_line_keeps_the_shape_props_conf_reads(zone):
    """Date, then time (with its offset), then the level: the two words every expression skips."""
    zone("Australia/Sydney")
    text = core.AuditFormatter("%(asctime)s %(levelname)s %(message)s").format(record(1797731875.0))
    assert LINE.match(text)
    assert re.match(r"^\S+ \S+ [A-Z]+ user=\S", text)


def test_the_millisecond_field_never_has_four_digits(zone):
    zone("UTC")
    made = record(1797731875.9996)
    made.msecs = 999.6
    assert core.AuditFormatter("%(asctime)s").format(made).endswith(",999+0000")


@pytest.fixture
def rest(monkeypatch):
    monkeypatch.delitem(sys.modules, "easyadmin_rest", raising=False)
    for name in ("splunk", "splunk.persistconn", "splunk.persistconn.application", "splunk.rest"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    sys.modules["splunk"].__path__ = []
    sys.modules["splunk.persistconn"].__path__ = []
    sys.modules["splunk.persistconn.application"].PersistentServerConnectionApplication = object
    module = importlib.import_module("easyadmin_rest")
    yield module
    sys.modules.pop("easyadmin_rest", None)


def test_the_file_the_app_writes_is_in_utc_for_a_user_in_another_zone(rest, zone, tmp_path, monkeypatch):
    """The handler as splunkd runs it: its own log file, a request in Sydney's zone."""
    monkeypatch.setenv("SPLUNK_HOME", str(tmp_path))
    (tmp_path / "var" / "log" / "splunk").mkdir(parents=True)
    log = logging.getLogger("easyadmin")
    saved_handlers, saved_level = list(log.handlers), log.level
    log.handlers[:] = []
    try:
        rest._configure_logging()
        zone("Australia/Sydney")
        before = time.time()
        log.info("user=admin role=r updated {}")
        after = time.time()
        for handler in log.handlers:
            handler.flush()
        written = (tmp_path / "var" / "log" / "splunk" / "easyadmin.log").read_text(encoding="utf-8")
    finally:
        for handler in log.handlers:
            handler.close()
        log.handlers[:] = saved_handlers
        log.setLevel(saved_level)
    found = LINE.match(written)
    assert found, written
    stamp = time.strptime(found.group(1) + " " + found.group(2).split(",")[0], "%Y-%m-%d %H:%M:%S")
    assert before - 2 <= calendar.timegm(stamp) <= after + 1
