"""The pure functions of the Test run section (restcollector_test_panel.js: what Earliest and Latest may
say, what to do about a failed test, which notes are cuts), run in Node on a corpus. Expected times are
worked out here with ``zoneinfo`` (not by the page's own arithmetic), in Europe/London so that a day
with a clock change is in the corpus."""

import datetime
import http.client
import json
import os
import re
import subprocess
import zoneinfo

import pytest

import restcollector_core as core
import restcollector_testruncore as tc
from test_restcollector_page_scripts import STATIC_DIR, REPO_ROOT, node, node_runtime  # noqa: F401

RUNNER = os.path.join(REPO_ROOT, "tests", "js", "restcollector_test_panel_runner.js")
PANEL = os.path.join(STATIC_DIR, "restcollector_test_panel.js")
SCHEMA = os.path.join(STATIC_DIR, "restcollector_collector_schema.json")
LONDON = zoneinfo.ZoneInfo("Europe/London")


def london(*parts):
    return int(datetime.datetime(*parts, tzinfo=LONDON).timestamp())


NOW = london(2026, 12, 21, 10, 30, 15)  # a Monday


def run(node, tmp_path, cases, tz="Europe/London"):
    (tmp_path / "cases.json").write_text(json.dumps(cases))
    env = {k: v for k, v in os.environ.items() if k not in ("NODE_OPTIONS", "NODE_PATH")}
    env["TZ"] = tz
    done = subprocess.run([node, RUNNER, SCHEMA, str(tmp_path / "cases.json"), PANEL, str(tmp_path / "out.json")],
                          capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads((tmp_path / "out.json").read_text())


def parse(node, tmp_path, texts, now=NOW, tz="Europe/London"):
    return run(node, tmp_path, [{"parse": t, "now": now * 1000} for t in texts], tz)


ACCEPTED = [
    ("-1h", NOW - 3600),
    ("-90m", NOW - 5400),
    ("-30s", NOW - 30),
    ("+0s", NOW),
    ("now", NOW),
    ("NOW", NOW),
    ("now-1h", NOW - 3600),
    ("  -1h  ", NOW - 3600),
    ("-1h-30m", NOW - 5400),
    ("-1d", london(2026, 12, 20, 10, 30, 15)),
    ("-7d@d", london(2026, 12, 14)),
    ("@d", london(2026, 12, 21)),
    ("@h", london(2026, 12, 21, 10)),
    ("-1mon@mon", london(2026, 11, 1)),
    ("@y", london(2026, 1, 1)),
    ("@w", london(2026, 12, 20)),    # Sunday, as Splunk's @w0
    ("@w0", london(2026, 12, 20)),
    ("@w1", london(2026, 12, 21)),   # Monday
    ("-1w@w1", london(2026, 12, 14)),
    ("-2days", london(2026, 12, 19, 10, 30, 15)),
    ("1700000000", 1700000000),
    ("0", 0),
    ("2026-12-01", london(2026, 12, 1)),
    ("2026-12-01T09:00", london(2026, 12, 1, 9)),
    ("2026-12-01 09:00:05", london(2026, 12, 1, 9, 0, 5)),
    ("2026-12-01T09:00:05.250", london(2026, 12, 1, 9, 0, 5)),
    ("2026-12-01T09:00Z", london(2026, 12, 1, 9)),
    ("2026-12-01 09:00:00+02:00", london(2026, 12, 1, 7)),
    ("2026-12-01T09:00:00-05:30", london(2026, 12, 1, 14, 30)),
    ("2024-02-29", london(2024, 2, 29)),
]


def test_what_may_be_typed_is_read_as_the_time_it_means(node, tmp_path):
    got = parse(node, tmp_path, [text for text, _ in ACCEPTED])
    assert [g.get("epoch") for g in got] == [epoch for _, epoch in ACCEPTED], got


def test_a_day_is_a_calendar_day_across_a_clock_change(node, tmp_path):
    # 2026-03-29 is when London moves to summer time: midnight is 00:00 GMT, 25 hours before... the next midnight.
    now = london(2026, 3, 29, 12)
    got = parse(node, tmp_path, ["@d", "-1d@d", "+1d@d"], now=now)
    assert [g["epoch"] for g in got] == [london(2026, 3, 29), london(2026, 3, 28), london(2026, 3, 30)]
    assert got[2]["epoch"] - got[0]["epoch"] == 23 * 3600


def test_the_snap_is_to_local_time_in_another_zone(node, tmp_path):
    zone = zoneinfo.ZoneInfo("Asia/Kolkata")
    now = int(datetime.datetime(2026, 12, 21, 23, 0, tzinfo=datetime.timezone.utc).timestamp())  # 04:30 on the 22nd
    got = parse(node, tmp_path, ["@d"], now=now, tz="Asia/Kolkata")
    assert got[0]["epoch"] == int(datetime.datetime(2026, 12, 22, tzinfo=zone).timestamp())


def test_blank_is_blank(node, tmp_path):
    assert parse(node, tmp_path, ["", "   ", "\t\n"]) == [{"blank": True}] * 3


REFUSED = [
    "yesterday", "-5x", "--1h", "1h", "-1h@", "@", "@x", "-1h@d5", "@d1", "@w8", "1e9", "1.5", "+-1h",
    "2026-02-30", "2026-13-01", "2026-00-10", "2026-12-32", "2026-12-01T24:00", "2026-12-01T09:60",
    "2026-12-01T09:00:60", "2026-12-01Z", "2026-12-01T09:00+24:00", "2026-12-01T09:00+02:60",
    "2026-12-01T09", "26-12-01", "2026/12/01", "now now", "nowhere",
    "\uff11\uff12\uff13", "-\uff11h", "0x10", "1_000", "NaN", "Infinity", "null", "undefined",
    "-1h; drop", "<img src=x>", "-1\u0000h", "\ud800",
]


@pytest.mark.parametrize("text", REFUSED, ids=lambda t: repr(t)[:30])
def test_what_cannot_be_read_is_refused_with_the_accepted_forms(node, tmp_path, text):
    got = parse(node, tmp_path, [text])[0]
    assert "epoch" not in got and "blank" not in got
    assert "relative time such as -1h" in got["problem"] and "ISO 8601" in got["problem"] and "epoch seconds" in got["problem"]


OUT_OF_RANGE = ["-99999y", "-999999999y", "+999999999y", "+80y", "5000000000", "4102444801", "9999999999",
                "1969-12-31", "1900-01-01", "2101-01-01", "9999-12-31", "-60y", "-999999999mon", "+999999999w"]


@pytest.mark.parametrize("text", OUT_OF_RANGE)
def test_a_time_before_1970_or_after_2100_is_refused_never_wrapped(node, tmp_path, text):
    got = parse(node, tmp_path, [text])[0]
    assert got == {"problem": "That time is outside the years 1970 to 2100."}, got


def test_the_limits_themselves_are_accepted(node, tmp_path):
    got = parse(node, tmp_path, ["4102444800", "1970-01-01T00:00Z", "2100-01-01T00:00Z"])
    assert [g.get("epoch") for g in got] == [4102444800, 0, 4102444800]


def test_a_very_long_text_is_refused_quickly_without_being_read(node, tmp_path):
    # Linear patterns, and the text is cut before they run: no blow-up on a hostile string.
    texts = ["-1h" * 5000, "-" + "1" * 10000 + "h", "1" * 10000, "@" * 10000, "-1h" + "-1h" * 20 + "x", "a" * 100000,
             "2026-12-01T" + "0" * 10000]
    got = parse(node, tmp_path, texts)
    assert all("problem" in g for g in got)
    # 64 characters is the longest accepted: one more is refused, however it reads.
    ok = "-1h" * 20 + "-10s"
    assert len(ok) == 64
    assert parse(node, tmp_path, [ok])[0].get("epoch") == NOW - 3600 * 20 - 10
    assert "problem" in parse(node, tmp_path, [ok + "-1s"])[0]


def test_a_range_sends_only_what_was_given_and_never_a_backwards_one(node, tmp_path):
    cases = [{"range": e, "now": NOW * 1000} for e in (
        ["-1h", "now"], ["-1h", ""], ["", "now"], ["", ""], ["now", "-1h"], ["-1h", "-1h"], ["yesterday", "now"],
        ["-1h", "tomorrow"], ["yesterday", "tomorrow"], ["-5000y", "now"])]
    got = run(node, tmp_path, cases)
    assert got[0] == {"earliest": NOW - 3600, "latest": NOW}
    assert got[1] == {"earliest": NOW - 3600}
    assert got[2] == {"latest": NOW}
    assert got[3] == {}
    assert got[4] == {"problems": {"earliest": "Earliest must be before Latest."}}
    assert got[5] == {"problems": {"earliest": "Earliest must be before Latest."}}
    assert list(got[6]["problems"]) == ["earliest"]
    assert list(got[7]["problems"]) == ["latest"]
    assert sorted(got[8]["problems"]) == ["earliest", "latest"]
    assert got[9]["problems"]["earliest"] == "That time is outside the years 1970 to 2100."


def test_a_range_with_one_end_is_held_to_what_the_endpoint_accepts(node, tmp_path):
    cases = [{"range": e, "now": NOW * 1000} for e in (["+1h", ""], [str(NOW), ""], [str(NOW - 1), ""], ["", "0"],
                                                       ["", "1"], ["+1h", "+2h"], ["now", "+1h"])]
    got = run(node, tmp_path, cases)
    assert list(got[0]["problems"]) == ["earliest"] and "in the past" in got[0]["problems"]["earliest"]
    assert list(got[1]["problems"]) == ["earliest"]   # now is not before now
    assert got[2] == {"earliest": NOW - 1}
    assert list(got[3]["problems"]) == ["latest"] and "after 1970-01-01" in got[3]["problems"]["latest"]
    assert got[4] == {"latest": 1}
    assert got[5] == {"earliest": NOW + 3600, "latest": NOW + 7200}
    assert got[6] == {"earliest": NOW, "latest": NOW + 3600}


# ------------------------------------------------------------- how to fix

SCHEMA_DATA = json.load(open(SCHEMA, encoding="utf-8"))


def exchange(stage="collect", setting="collect_url", status=200, page=1, error=None, retry=0, item=None):
    response = None if status is None else {"status": status, "elapsed_ms": 5, "headers": [], "truncated": []}
    return {"stage": stage, "setting": setting, "item": item, "page": page, "retry": retry,
            "request": {"method": "GET", "url": "https://x.example/", "headers": [], "body": None, "truncated": []},
            "response": response, "error": error}


def answer(message, *exchanges, ok=False, cut_short=()):
    return {"ok": ok, "message": message, "exchanges": list(exchanges), "cut_short": list(cut_short), "notes": [],
            "records": [], "records_total": 0, "messages": []}


# The server's words for a connection closed before the whole answer, and what the page says to do.
CLOSED = core.describe_error(http.client.IncompleteRead(b""))
CLOSED_FIX = ("The connection closed before the whole answer arrived. Test again; if it keeps happening, check the "
              "API, and any proxy or load balancer between it and Splunk.")

FIXES = [
    # a setting the message names wins over everything else
    (answer("collect_url: must start with https://"), "Correct collect_url in the Collect section, then test again."),
    (answer("discover_url: must be a URL", exchange(status=503)), "Correct discover_url in the Discover section, then test again."),
    (answer("retry_limit: must be 0 to 10", exchange(status=503)), "Correct retry_limit in the Retries section, then test again."),
    # the time ran out, as the message or as a cut
    (answer(tc.LIMIT_NOTE, exchange()),
     "The API did not finish within the test's 25 seconds. Test a shorter range with Earliest and Latest, or check "
     "that the API answers quickly."),
    (answer("the server did not answer in time (see request_timeout)", exchange(status=None, error="x"),
            cut_short=[tc.LIMIT_NOTE]),
     "The API did not finish within the test's 25 seconds. Test a shorter range with Earliest and Latest, or check "
     "that the API answers quickly."),
    # a failed sign-in is about the account
    (answer("the server answered HTTP 401 to the login_url request", exchange("authentication", "login_url", 401, None)),
     'Check the account "shop" on the Configuration page: its credentials and sign-in URL.'),
    # each kind of failing request
    (answer("x", exchange(status=401)), "The API refused the credentials: check the account and the headers in the Collect section."),
    (answer("x", exchange(status=403)), "The API refused the credentials: check the account and the headers in the Collect section."),
    (answer("x", exchange(status=404)), "Check the URL in the Collect section."),
    (answer("x", exchange(status=429)), "The API is busy or failing: test again later, or set retries in the Retries section."),
    (answer("x", exchange(status=503, retry=1)), "The API is busy or failing: test again later, or set retries in the Retries section."),
    (answer("x", exchange(status=400)), "Check the request in the Collect section: the API did not accept it."),
    (answer("x", exchange(status=None, error="could not connect")),
     "Check the URL's host in the Collect section, and that this Splunk server can reach it."),
    (answer("x", exchange("discover", "discover_url", 404, None)), "Check the URL in the Discover section."),
    (answer("x", exchange(status=404, page=2)), "Check the URL in the Pagination section."),
    # a connection that closed early is neither the host's name nor the account's doing
    (answer(CLOSED, exchange(status=None, error=CLOSED)), CLOSED_FIX),
    (answer("the sign-in request failed: " + CLOSED,
            exchange("authentication", "login_url", None, None, CLOSED)), CLOSED_FIX),
    (answer(CLOSED, exchange(status=None, page=3, error=CLOSED)), CLOSED_FIX),
    # ... and only when it is the failure that ended the test
    (answer("x", exchange(status=None, error=CLOSED), exchange(status=404, retry=1)),
     "Check the URL in the Collect section."),
    # the last failing request decides, not the first
    (answer("x", exchange(status=503), exchange(status=503, retry=1), exchange(status=404, retry=2)),
     "Check the URL in the Collect section."),
    # the answer came, but the records could not be read
    (answer("x", exchange(status=200)), "Check how the response is read in the Collect section (for example data_field)."),
    (answer("x", exchange("discover", "discover_url", 200, None), exchange(status=200, page=3)),
     "Check how the response is read in the Pagination section (for example data_field)."),
    # nothing to go on
    (answer("no password stored for the account"), "Check the settings the message names, then test again."),
    (answer(""), "Check the settings the message names, then test again."),
    # a message that only looks like a setting is not one
    (answer("not_a_setting: x", exchange(status=404)), "Check the URL in the Collect section."),
]


@pytest.mark.parametrize("given,fix", FIXES, ids=[str(i) for i in range(len(FIXES))])
def test_how_to_fix_names_the_section_to_look_at(node, tmp_path, given, fix):
    assert run(node, tmp_path, [{"fix": given, "account": "shop"}])[0]["text"] == fix


def test_how_to_fix_without_an_account_name_does_not_quote_an_empty_one(node, tmp_path):
    given = answer("x", exchange("authentication", "login_url", 401, None))
    got = run(node, tmp_path, [{"fix": given}])[0]["text"]
    assert got == "Check the account on the Configuration page: its credentials and sign-in URL."


def test_how_to_fix_survives_answers_of_the_wrong_shape(node, tmp_path):
    cases = [{"fix": {"ok": False, "message": None, "exchanges": [None, 5, "x", [], {"stage": "collect"}]}},
             {"fix": {"ok": False, "exchanges": []}},
             {"fix": {"ok": False, "message": 5, "exchanges": [{"stage": "collect", "response": {"status": "500"}, "error": 7}]}},
             {"cut": {"cut_short": "text"}}, {"cut": {"cut_short": [1, None, "a"]}}, {"cut": None}, {"cut": []},
             {"other": {"notes": None}}, {"other": {"notes": [5, "a"], "cut_short": None}}]
    got = run(node, tmp_path, cases)
    assert got[0]["text"] and got[1]["text"] == "Check the settings the message names, then test again."
    assert got[3] == {"lines": []} and got[4] == {"lines": ["a"]}
    assert got[5] == {"lines": []} and got[6] == {"lines": []}
    assert got[7] == {"lines": []} and got[8] == {"lines": ["a"]}


def test_the_cut_lines_are_not_repeated_among_the_other_notes(node, tmp_path):
    given = {"cut_short": ["Stopped after 2 pages of collect_url: x"],
             "notes": ["Stopped after 2 pages of collect_url: x", "20 of 57 records are shown."]}
    got = run(node, tmp_path, [{"cut": given}, {"other": given}])
    assert got[0]["lines"] == ["Stopped after 2 pages of collect_url: x"]
    assert got[1]["lines"] == ["20 of 57 records are shown."]


def test_the_outcome_line(node, tmp_path):
    got = run(node, tmp_path, [{"outcome": {"ok": True, "message": "Test finished: 3 requests, 57 records."}},
                               {"outcome": {"ok": False, "message": "the server answered HTTP 503"}},
                               {"outcome": {"ok": False, "message": ""}}])
    assert [g["text"] for g in got] == ["Test finished: 3 requests, 57 records.",
                                        "The test failed: the server answered HTTP 503", "The test failed."]


def test_the_page_knows_the_servers_time_limit_sentence(node, tmp_path):
    # The page cannot ask the server which sentence means "the time ran out", so it holds a copy of the
    # pattern: it must keep matching what the server says, and nothing else.
    got = run(node, tmp_path, [{"pattern": tc.LIMIT_NOTE}, {"pattern": "Stopped after 2 pages of collect_url: x"},
                               {"pattern": "The test stopped at its 25-second limit. And more"}])
    assert [g["match"] for g in got] == [True, False, False]
    assert re.search(r"25-second", tc.LIMIT_NOTE)
