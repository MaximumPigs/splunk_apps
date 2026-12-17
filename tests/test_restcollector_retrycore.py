"""Unit tests of restcollector_retrycore: a fake clock, a scripted attempt, no network."""
import email.utils
import http.client
import socket
import ssl
import urllib.error

import pytest

import restcollector_core as core
import restcollector_retrycore as retry

WALL = 1_700_000_000.0


class FakeTime:
    """A clock that moves only when the run waits; records each wait."""

    def __init__(self):
        self.now = 0.0
        self.waits = []
        self.requested = False

    def clock(self):
        return self.now

    def wall(self):
        return WALL + self.now

    stop_in_wait = False

    def wait(self, seconds):
        self.waits.append(seconds)
        if self.requested or self.stop_in_wait:
            return True
        self.now += seconds
        return False


def policy(**raw):
    return retry.parse_retry({key: str(value) for key, value in raw.items()})


def status(code, **headers):
    return core.HTTPStatusError(code, list(headers.items()))


def go(script, fake=None, timeout=30, deadline=10 ** 6, **settings):
    """Run ``send_with_retries`` over ``script`` (a list of answers or exceptions)."""
    fake = fake or FakeTime()
    answers = list(script)
    calls = []
    events = []

    def attempt():
        calls.append(fake.now)
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    try:
        result = retry.send_with_retries(
            attempt, policy(**settings), "collect_url", timeout, deadline, 270, fake.clock,
            fake.wall, fake, lambda *event: events.append(event))
    except BaseException as exc:  # noqa: BLE001 - the tests look at what was raised (Stopped too)
        return exc, calls, fake, events
    return result, calls, fake, events


# --------------------------------------------------------------- settings

def test_the_defaults():
    p = retry.parse_retry({})
    assert (p.type, p.interval_ms, p.limit, p.multiplier, p.max_interval_ms) == (
        "backoff", 1000, 5, 2.0, 20000)
    assert p.codes == (429, 503) and p.honor_after and p.after_header == "Retry-After"
    assert p.on_timeout and p.on_reset


def test_blank_values_are_the_defaults():
    assert retry.parse_retry({name: "  " for name in retry.SETTING_NAMES}) == retry.parse_retry({})


def test_every_setting_can_be_set():
    p = policy(retry_type="Static", retry_interval_ms=0, retry_limit=20, retry_multiplier="1.5",
               retry_max_interval_ms=900000, retry_codes="500, 502,500", honor_retry_after="no",
               retry_after_header="X-Wait", retry_connection_timeout="false",
               retry_connection_reset="0")
    assert (p.type, p.interval_ms, p.limit, p.multiplier, p.max_interval_ms) == (
        "static", 0, 20, 1.5, 900000)
    assert p.codes == (500, 502) and not p.honor_after and p.after_header == "X-Wait"
    assert not p.on_timeout and not p.on_reset


@pytest.mark.parametrize("raw,name", [
    ({"retry_type": "linear"}, "retry_type"),
    ({"retry_interval_ms": "20001"}, "retry_interval_ms"),
    ({"retry_interval_ms": "-1"}, "retry_interval_ms"),
    ({"retry_interval_ms": "1.5"}, "retry_interval_ms"),
    ({"retry_limit": "21"}, "retry_limit"),
    ({"retry_limit": "many"}, "retry_limit"),
    ({"retry_multiplier": "0.5"}, "retry_multiplier"),
    ({"retry_multiplier": "11"}, "retry_multiplier"),
    ({"retry_multiplier": "abc"}, "retry_multiplier"),
    ({"retry_multiplier": "nan"}, "retry_multiplier"),
    ({"retry_multiplier": "inf"}, "retry_multiplier"),
    ({"retry_multiplier": "1.2345"}, "retry_multiplier"),
    ({"retry_max_interval_ms": "900001"}, "retry_max_interval_ms"),
    ({"retry_interval_ms": "5000", "retry_max_interval_ms": "4000"}, "retry_max_interval_ms"),
    ({"retry_codes": "99"}, "retry_codes"),
    ({"retry_codes": "600"}, "retry_codes"),
    ({"retry_codes": "5xx"}, "retry_codes"),
    ({"retry_codes": "429,,503"}, "retry_codes"),
    ({"retry_codes": ",".join(str(400 + n) for n in range(51))}, "retry_codes"),
    ({"honor_retry_after": "maybe"}, "honor_retry_after"),
    ({"retry_after_header": "Retry After"}, "retry_after_header"),
    ({"retry_after_header": "X" * 257}, "retry_after_header"),
    ({"retry_connection_timeout": "2"}, "retry_connection_timeout"),
    ({"retry_connection_reset": "x"}, "retry_connection_reset"),
])
def test_a_wrong_setting_is_refused_naming_it_and_not_its_value(raw, name):
    with pytest.raises(core.SettingError) as info:
        retry.parse_retry(raw)
    assert info.value.setting == name
    value = next(iter(raw.values())) if len(raw) == 1 else ""
    assert not value or value not in str(info.value) or value.isdigit()


@pytest.mark.parametrize("code", [200, 204, 299])
def test_a_2xx_code_is_refused_by_name(code):
    with pytest.raises(core.SettingError) as info:
        retry.parse_retry({"retry_codes": "503, %d" % code})
    assert info.value.setting == "retry_codes"
    assert "a 2xx answer is never retried; remove %d" % code in str(info.value)


def test_a_setting_that_is_not_text_is_refused():
    with pytest.raises(core.SettingError):
        retry.parse_retry({"retry_limit": 5})


def test_the_limits_are_checked_even_when_retries_are_disabled():
    with pytest.raises(core.SettingError):
        retry.parse_retry({"retry_type": "disabled", "retry_limit": "99"})


def test_the_run_budget_is_below_the_interval_and_never_over_the_ceiling():
    assert retry.run_budget(300) == pytest.approx(270)
    assert retry.run_budget(1) == pytest.approx(0.9)
    assert retry.run_budget(86400) == 3600


# ---------------------------------------------------------------- waits

def test_backoff_doubles_up_to_the_maximum():
    p = policy(retry_interval_ms=1000, retry_multiplier=2, retry_max_interval_ms=5000)
    assert [retry.wait_ms(p, n) for n in range(1, 7)] == [1000, 2000, 4000, 5000, 5000, 5000]


def test_backoff_accepts_a_fractional_multiplier():
    p = policy(retry_interval_ms=1000, retry_multiplier="1.5")
    assert [retry.wait_ms(p, n) for n in (1, 2, 3)] == [1000, 1500, 2250]


def test_static_waits_the_interval_every_time():
    p = policy(retry_type="static", retry_interval_ms=700)
    assert [retry.wait_ms(p, n) for n in (1, 2, 9)] == [700, 700, 700]


def test_a_zero_interval_retries_at_once():
    result, calls, fake, _ = go([status(503), status(503), "ok"], retry_interval_ms=0)
    assert result == ("ok", 2) and fake.waits == [0, 0]


def test_the_largest_settings_do_not_overflow():
    p = policy(retry_interval_ms=20000, retry_multiplier=10, retry_limit=20,
               retry_max_interval_ms=900000)
    assert retry.wait_ms(p, 20) == 900000


# -------------------------------------------------- status codes and limit

def test_a_status_in_the_codes_is_retried_with_the_backoff_waits():
    result, calls, fake, events = go([status(503), status(429), "ok"])
    assert result == ("ok", 2)
    assert fake.waits == [1.0, 2.0] and calls == [0.0, 1.0, 3.0]
    assert [(e[1].status, e[3], e[4]) for e in events] == [(503, 1, 5), (429, 2, 5)]
    assert [e[0] for e in events] == ["collect_url"] * 2


def test_the_limit_ends_the_retries_and_says_so():
    exc, calls, fake, _ = go([status(503)] * 4, retry_limit=3, retry_type="static",
                             retry_interval_ms=100)
    assert isinstance(exc, core.HTTPStatusError) and exc.status == 503
    assert len(calls) == 4 and fake.waits == [0.1, 0.1, 0.1]
    assert exc.retry_note == "gave up after 3 retries"
    assert exc.setting == "collect_url"


def test_one_retry_is_not_plural():
    exc, _, _, _ = go([status(503)] * 2, retry_limit=1)
    assert exc.retry_note == "gave up after 1 retry"


def test_a_limit_of_zero_means_no_retries_and_no_note():
    exc, calls, _, _ = go([status(503)], retry_limit=0)
    assert len(calls) == 1 and not hasattr(exc, "retry_note")


def test_disabled_never_retries_anything():
    for failure in (status(503), TimeoutError(), ConnectionResetError()):
        exc, calls, _, _ = go([failure], retry_type="disabled")
        assert exc is failure and len(calls) == 1 and not hasattr(exc, "retry_note")


def test_a_status_not_in_the_codes_is_not_retried():
    exc, calls, _, _ = go([status(500)])
    assert exc.status == 500 and len(calls) == 1 and not hasattr(exc, "retry_note")


def test_the_codes_can_be_changed():
    result, _, _, _ = go([status(500), status(502), "ok"], retry_codes="500,502")
    assert result == ("ok", 2)
    exc, calls, _, _ = go([status(503)], retry_codes="500")
    assert len(calls) == 1


def test_a_2xx_is_never_retried():
    result, calls, _, _ = go(["a 200 answer"])
    assert result == ("a 200 answer", 0) and len(calls) == 1


# ------------------------------------------------------------ Retry-After

def test_retry_after_in_seconds_replaces_the_wait():
    result, _, fake, _ = go([status(503, **{"Retry-After": "3"}), "ok"])
    assert result == ("ok", 1) and fake.waits == [3.0]


def test_retry_after_as_an_http_date_replaces_the_wait():
    when = email.utils.formatdate(WALL + 5, usegmt=True)
    result, _, fake, _ = go([status(503, **{"Retry-After": when}), "ok"])
    assert result == ("ok", 1) and fake.waits == [pytest.approx(5.0, abs=1)]


def test_retry_after_of_exactly_twenty_seconds_is_honoured():
    result, _, fake, _ = go([status(429, **{"retry-after": "20"}), "ok"])
    assert result == ("ok", 1) and fake.waits == [20.0]


def test_retry_after_of_zero_retries_at_once():
    _, _, fake, _ = go([status(503, **{"Retry-After": "0"}), "ok"])
    assert fake.waits == [0.0]


def test_retry_after_over_twenty_seconds_is_not_waited_for():
    exc, calls, fake, _ = go([status(503, **{"Retry-After": "21"}), "ok"])
    assert len(calls) == 1 and fake.waits == []
    assert exc.retry_note == ("not retried: the server asked to wait 21 s, more than the 20 s "
                              "a run waits; the next run tries again")


def test_a_huge_retry_after_is_not_waited_for_and_stays_readable():
    exc, _, _, _ = go([status(503, **{"Retry-After": "9999999999"})])
    assert "asked to wait" in exc.retry_note


@pytest.mark.parametrize("value", ["99999999999", "9" * 5000], ids=["11 digits", "5000 digits"])
def test_a_retry_after_with_more_digits_is_a_long_wait_not_a_malformed_one(value):
    exc, calls, fake, _ = go([status(503, **{"Retry-After": value}), "ok"])
    assert len(calls) == 1 and fake.waits == []
    assert "the server asked to wait 1000000000 s" in exc.retry_note


def test_a_date_far_ahead_is_not_waited_for():
    when = email.utils.formatdate(WALL + 3600, usegmt=True)
    exc, calls, _, _ = go([status(503, **{"Retry-After": when})])
    assert len(calls) == 1 and "the server asked to wait 3600 s" in exc.retry_note


@pytest.mark.parametrize("value", ["soon", "", "-5", "1.5", "5 seconds", "Mon, 99 Foo 2020",
                                   "0x10", "١٢"])
def test_a_malformed_retry_after_falls_back_to_the_normal_wait(value):
    result, _, fake, _ = go([status(503, **{"Retry-After": value}), "ok"])
    assert result == ("ok", 1) and fake.waits == [1.0]


def test_a_date_that_has_passed_falls_back_to_the_normal_wait():
    when = email.utils.formatdate(WALL - 60, usegmt=True)
    _, _, fake, _ = go([status(503, **{"Retry-After": when}), "ok"])
    assert fake.waits == [1.0]


def test_a_date_without_a_zone_is_utc():
    moment = email.utils.formatdate(WALL + 8, usegmt=False)  # ends in -0000
    assert moment.endswith("-0000")
    assert retry.retry_after_seconds([("Retry-After", moment)], "Retry-After", WALL) == pytest.approx(8, abs=1)


def test_retry_after_is_ignored_when_honouring_is_off():
    result, _, fake, _ = go([status(503, **{"Retry-After": "120"}), "ok"], honor_retry_after="false")
    assert result == ("ok", 1) and fake.waits == [1.0]


def test_a_custom_header_name_is_read_and_the_default_one_is_not():
    result, _, fake, _ = go([status(503, **{"X-Wait": "4", "Retry-After": "9"}), "ok"],
                            retry_after_header="x-wait")
    assert fake.waits == [4.0]


def test_retry_after_on_a_status_that_is_not_retried_changes_nothing():
    exc, calls, _, _ = go([status(500, **{"Retry-After": "1"})])
    assert len(calls) == 1 and not hasattr(exc, "retry_note")


# ------------------------------------------------------ connection errors

def test_a_timeout_is_retried_once_even_with_a_high_limit():
    exc, calls, fake, events = go([socket.timeout("t"), TimeoutError("t"), "ok"], retry_limit=5)
    assert isinstance(exc, TimeoutError) and len(calls) == 2
    assert exc.retry_note == "gave up after 1 retry"
    assert [(e[3], e[4]) for e in events] == [(1, 1)]


def test_a_timeout_after_other_retries_never_reads_as_over_its_bound():
    _, _, _, events = go([ConnectionResetError(), ConnectionResetError(), TimeoutError(), "ok"])
    assert [(e[3], e[4]) for e in events] == [(1, 5), (2, 5), (3, 5)]


def test_a_timeout_that_clears_is_a_retry():
    result, _, fake, _ = go([TimeoutError(), "ok"])
    assert result == ("ok", 1) and fake.waits == [1.0]


def test_a_timeout_is_not_retried_when_switched_off():
    exc, calls, _, _ = go([TimeoutError()], retry_connection_timeout="false")
    assert len(calls) == 1 and not hasattr(exc, "retry_note")


@pytest.mark.parametrize("failure", [
    ConnectionResetError(), ConnectionAbortedError(), BrokenPipeError(),
    http.client.RemoteDisconnected("gone"), http.client.IncompleteRead(b"x")])
def test_a_reset_is_retried_up_to_the_limit(failure):
    exc, calls, fake, _ = go([failure] * 3, retry_limit=2)
    assert exc is failure and len(calls) == 3 and exc.retry_note == "gave up after 2 retries"
    assert fake.waits == [1.0, 2.0]


def test_a_reset_that_clears_is_a_retry():
    result, _, _, _ = go([ConnectionResetError(), BrokenPipeError(), "ok"])
    assert result == ("ok", 2)


def test_a_reset_is_not_retried_when_switched_off():
    exc, calls, _, _ = go([ConnectionResetError()], retry_connection_reset="false")
    assert len(calls) == 1


def test_a_timeout_and_a_reset_share_the_limit():
    result, calls, _, _ = go([TimeoutError(), ConnectionResetError(), status(503), "ok"],
                             retry_limit=3)
    assert result == ("ok", 3)
    exc, calls, _, _ = go([TimeoutError(), ConnectionResetError(), status(503), "ok"],
                          retry_limit=2)
    assert isinstance(exc, core.HTTPStatusError) and exc.retry_note == "gave up after 2 retries"


@pytest.mark.parametrize("failure,kind", [
    (urllib.error.URLError(socket.timeout("t")), "timeout"),
    (urllib.error.URLError(TimeoutError("t")), "timeout"),
    (urllib.error.URLError(ConnectionResetError()), "reset"),
    (urllib.error.URLError(urllib.error.URLError(BrokenPipeError())), "reset"),
    (socket.timeout("t"), "timeout"),
    (core.HTTPStatusError(500), "status"),
])
def test_classify_sees_through_a_wrapped_error(failure, kind):
    assert retry.classify(failure) == kind


@pytest.mark.parametrize("failure", [
    ssl.SSLError("handshake"), ssl.SSLCertVerificationError("bad certificate"),
    urllib.error.URLError(ssl.SSLCertVerificationError("bad certificate")),
    socket.gaierror("no such host"), urllib.error.URLError(socket.gaierror("x")),
    ConnectionRefusedError(), urllib.error.URLError(ConnectionRefusedError()),
    core.RedirectRefused(), core.ResponseTooLarge(), core.SettingError("collect_url", "bad"),
    core.ResponseError("x"), RuntimeError("x"), OSError("x"), ValueError("x"),
    urllib.error.URLError("plain text reason"),
])
def test_what_retrying_cannot_fix_is_never_retried(failure):
    exc, calls, fake, _ = go([failure, "ok"])
    assert exc is failure and len(calls) == 1 and fake.waits == []


def test_a_setting_error_keeps_its_own_setting_name():
    failure = core.SettingError("collect_url", "bad")
    exc, _, _, _ = go([failure])
    assert exc.setting == "collect_url" and exc.message == "bad"


# ------------------------------------------------------------ run budget

def test_a_retry_whose_wait_and_request_would_pass_the_deadline_is_not_made():
    # Waits 1, 2, 4: at 7 s the next wait (8) plus a 30 s request passes 40 s.
    exc, calls, fake, _ = go([status(503)] * 10, retry_limit=20, deadline=40, timeout=30)
    assert fake.waits == [1.0, 2.0, 4.0] and len(calls) == 4
    assert exc.retry_note == ("not retried: the run's time limit of 270 s (90% of interval, "
                              "at most 3600 s) would pass")


def test_the_whole_request_timeout_counts_not_only_the_wait():
    # The wait alone (1 s) fits in 10 s; the wait plus a 30 s request does not.
    exc, calls, fake, _ = go([status(503)] * 2, deadline=10, timeout=30)
    assert len(calls) == 1 and fake.waits == []
    assert "time limit" in exc.retry_note


def test_a_retry_that_just_fits_is_made():
    result, _, _, _ = go([status(503), "ok"], deadline=31, timeout=30)
    assert result == ("ok", 1)


# ------------------------------------------------------------------ stop

def test_a_stop_during_a_wait_raises_stopped_without_another_attempt():
    fake = FakeTime()
    fake.stop_in_wait = True
    exc, calls, _, _ = go([status(503), "never"], fake=fake)
    assert isinstance(exc, BaseException) and isinstance(exc, retry.Stopped)
    assert len(calls) == 1


def test_a_stop_requested_before_a_request_stops_it():
    fake = FakeTime()
    fake.requested = True
    exc, calls, _, _ = go(["never"], fake=fake)
    assert isinstance(exc, retry.Stopped) and calls == []


def test_stopped_is_not_an_exception():
    assert not issubclass(retry.Stopped, Exception)


def test_the_stop_signal_wakes_a_wait_and_raises_only_in_flight():
    signal_ = retry.StopSignal()
    assert not signal_.requested
    signal_.handler(15, None)  # not in flight: only records the request
    assert signal_.requested and signal_.wait(60) is True
    signal_.clear()
    signal_.in_flight = True
    with pytest.raises(retry.Stopped):
        signal_.handler(15, None)
    assert signal_.requested
    signal_.clear()
    assert not signal_.requested and not signal_.in_flight and signal_.wait(0) is False
