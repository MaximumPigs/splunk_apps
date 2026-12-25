"""Live tests of restcollector's time limits on the dev Splunk, against an API that is slow to answer:
the mock's ``/delay/<seconds>`` route waits (25 seconds at most) and then answers like ``/records``.

The offline tests hold the same rules with a fake clock. These hold what only real time and a real
socket show: the test run ends at its 25 seconds, before Splunk Web would give up on the call, and
``request_timeout`` and ``retry_connection_timeout`` end and repeat a real request. Collectors are
sandbox (``splktest_``) objects.
"""
import datetime
import time

import pytest

ENDPOINT = "/services/restcollector/testrun"
LATE = "the server did not answer in time (see request_timeout)"
LIMIT_NOTE = "The test stopped at its 25-second limit."
CUT = "the server did not answer before the test's 25-second limit"


def timed_test(splunk, **settings):
    """``(answer, seconds)`` of a test of the unsaved ``settings``, as the caller waited for it."""
    began = time.monotonic()
    answer = splunk.request("POST", ENDPOINT, json_body={"settings": settings})
    return answer, time.monotonic() - began


# -------------------------------------------------------------------- a test run

def test_the_25_seconds_are_the_whole_test_and_the_page_already_read_is_kept(mock_url, splunk):
    """Each page takes 15 s and ``request_timeout`` allows 300: page 1 answers, page 2 gets only the
    time left. Neither request is over its own timeout, so only the test's limit can end it."""
    answer, seconds = timed_test(splunk, collect_url="%s/delay/15?total=10&limit=3" % mock_url,
                                 data_field="items", pagination_type="response_body",
                                 response_attribute="next_url", request_timeout="300")
    # Splunk Web gives up on a call to splunkd after about 30 seconds.
    assert 24 <= seconds < 30, (seconds, answer["message"])
    assert answer["ok"] is False
    assert answer["message"] == "page 2: " + CUT
    assert answer["cut_short"] == [LIMIT_NOTE] and LIMIT_NOTE in answer["notes"]
    first, second = answer["exchanges"]
    assert first["response"]["status"] == 200 and first["response"]["elapsed_ms"] >= 15000
    assert second["page"] == 2 and second["response"] is None and second["error"] == CUT
    assert answer["records_total"] == 3 and len(answer["records"]) == 3


def test_a_test_gives_each_request_its_request_timeout_and_retries_a_timeout_once(mock_url, splunk):
    answer, seconds = timed_test(splunk, collect_url="%s/delay/10?total=2" % mock_url, data_field="items",
                                 request_timeout="2")
    # Two attempts of 2 s with 1 s between them; one attempt left to wait would take 10 s more.
    assert 5 <= seconds < 10, (seconds, answer["message"])
    assert answer["ok"] is False and answer["message"] == LATE + "; gave up after 1 retry"
    assert [(e["retry"], e["response"], e["error"]) for e in answer["exchanges"]] == [
        (0, None, LATE), (1, None, LATE)]
    # The request timeout ended it, not the test's limit.
    assert answer["cut_short"] == [] and LIMIT_NOTE not in answer["notes"]


# -------------------------------------------------------------------- the input

def lines_once(collector_log, c, marker, timeout=180):
    """The collector's log lines once one holds ``marker``."""
    deadline = time.time() + timeout
    lines = []
    while time.time() < deadline:
        lines = collector_log(c)
        if any(marker in line for line in lines):
            return lines
        time.sleep(5)
    pytest.fail("%s: no log line with %r within %d s; lines:\n%s" % (c.stanza, marker, timeout, "\n".join(lines)))


def logged_at(line):
    """The time a restcollector.log line was written (``2026-01-01 12:00:00,000 INFO ...``)."""
    return datetime.datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S,%f")


def test_a_run_gives_up_on_a_slow_answer_after_request_timeout_and_retries_it_once_unless_told_not_to(
        collector, collector_log, events, mock_url, search, target):
    url = "%s/delay/10?total=2" % mock_url
    retried = collector(collect_url=url, data_field="items", request_timeout="2")
    once = collector(collect_url=url, data_field="items", request_timeout="2", retry_connection_timeout="false")
    patient = collector(collect_url=url, data_field="items", request_timeout="20")

    # The same answer is indexed by the collector that waits long enough for it.
    assert len(events(patient, 2)) == 2

    lines = lines_once(collector_log, retried, "gave up after")
    [again] = [line for line in lines if "the collect_url request timed out; retry 1 of 1 in 1.0 s" in line]
    [failed] = [line for line in lines if " ERROR " in line]
    assert failed.endswith("collector %s: failed: %s; gave up after 1 retry" % (retried.stanza, LATE))
    # The 1 s wait and the second attempt's 2 s: not the mock's 10 s, nor the default timeout of 30 s.
    gap = (logged_at(failed) - logged_at(again)).total_seconds()
    assert 2.5 <= gap < 8, (gap, lines)

    lines = lines_once(collector_log, once, " ERROR ")
    [failed] = [line for line in lines if " ERROR " in line]
    assert failed.endswith("collector %s: failed: %s" % (once.stanza, LATE))
    assert not [line for line in lines if "; retry " in line], lines

    for c in (retried, once):
        rows = search('search index=%s source="%s" | stats count' % (target.test_index, c.source),
                      earliest="-1h", latest="+1d")
        assert rows[0]["count"] == "0"
