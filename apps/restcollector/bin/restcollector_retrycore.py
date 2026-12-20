# coding=utf-8
#
# Copyright 2026 MaximumPigs - https://github.com/maximumpigs
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may not
# use this file except in compliance with the License. You may obtain a copy of
# the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations under
# the License.

"""Retries of the restcollector input's outbound requests: the settings, which
failures are retried, how long to wait, and the loop that does it.

Pure logic, no splunklib import: the clock, the wall clock and the wait are
injected so unit tests run with a fake clock and a scripted transport.

Every request of a collector (collect, discover, sign-in) goes through
``send_with_retries``, so they share one policy. Nothing here ever holds a URL,
a header value or a body: the texts it writes name the request by its setting.

Must remain valid on Python 3.9 as well as 3.13.
"""

import datetime
import email.utils
import http.client
import re
import socket
import ssl
import threading
import urllib.error
from collections import namedtuple

import restcollector_core as core
import restcollector_paginationcore as paging
import restcollector_schema as schema
from restcollector_core import SettingError

RETRY_TYPES = schema.choices("retry_type")
DEFAULT_TYPE = schema.default("retry_type")
DEFAULT_INTERVAL_MS = int(schema.default("retry_interval_ms"))
MAX_INTERVAL_MS = schema.bounds("retry_interval_ms")[1]
DEFAULT_LIMIT = int(schema.default("retry_limit"))
MAX_LIMIT = schema.bounds("retry_limit")[1]
DEFAULT_MULTIPLIER = float(schema.default("retry_multiplier"))
MAX_MULTIPLIER = schema.bounds("retry_multiplier")[1]
DEFAULT_MAX_INTERVAL_MS = int(schema.default("retry_max_interval_ms"))
MAX_MAX_INTERVAL_MS = schema.bounds("retry_max_interval_ms")[1]
DEFAULT_CODES = tuple(int(code) for code in schema.default("retry_codes").split(","))
MAX_CODES = schema.max_entries("retry_codes")
DEFAULT_AFTER_HEADER = schema.default("retry_after_header")
# The longest a server may ask a run to wait. A longer request is not waited
# for: the next scheduled run tries again instead.
MAX_RETRY_AFTER_SECONDS = 20
# A retried timeout is retried once whatever retry_limit says.
MAX_TIMEOUT_RETRIES = 1
# The run's time budget: this share of the input's interval, never more than
# the ceiling (also what a very long interval gets).
BUDGET_SHARE = 0.9
BUDGET_CEILING_SECONDS = 3600

SETTING_NAMES = (
    "retry_type", "retry_interval_ms", "retry_limit", "retry_multiplier",
    "retry_max_interval_ms", "retry_codes", "honor_retry_after", "retry_after_header",
    "retry_connection_timeout", "retry_connection_reset",
)

RetryPolicy = namedtuple("RetryPolicy", [
    "type", "interval_ms", "limit", "multiplier", "max_interval_ms", "codes",
    "honor_after", "after_header", "on_timeout", "on_reset",
])

_MULTIPLIER = re.compile(r"[0-9]{1,2}(\.[0-9]{1,3})?")
_DELAY_SECONDS = re.compile(r"[0-9]+")
# More digits than this is a wait of centuries: read as this many seconds
# rather than converted (a long digit string is slow to convert, and refused by
# Python 3.11+ past 4300 digits).
_MAX_DELAY_DIGITS = 10
_CODE = re.compile(r"[0-9]{3}")


# --------------------------------------------------------------- settings

def _codes(raw):
    text = core._text(raw, "retry_codes")
    if not text:
        return DEFAULT_CODES
    parts = [part.strip() for part in text.split(",")]
    if len(parts) > MAX_CODES:
        raise SettingError("retry_codes", "must list at most %d status codes" % MAX_CODES)
    codes = []
    for part in parts:
        if not _CODE.fullmatch(part) or not 100 <= int(part) <= 599:
            raise SettingError("retry_codes", "must be a comma-separated list of HTTP status "
                                              "codes from 100 to 599, for example 429,503")
        code = int(part)
        if 200 <= code <= 299:
            raise SettingError("retry_codes", "a 2xx answer is never retried; remove %d" % code)
        if code not in codes:
            codes.append(code)
    return tuple(codes)


def _multiplier(raw):
    text = core._text(raw, "retry_multiplier")
    if not text:
        return DEFAULT_MULTIPLIER
    message = "must be a number from 1 to %d with at most 3 decimals" % MAX_MULTIPLIER
    if not _MULTIPLIER.fullmatch(text):
        raise SettingError("retry_multiplier", message)
    number = float(text)
    if not 1 <= number <= MAX_MULTIPLIER:
        raise SettingError("retry_multiplier", message)
    return number


def _header(raw):
    text = core._text(raw, "retry_after_header")
    if not text:
        return DEFAULT_AFTER_HEADER
    if len(text) > paging.MAX_FIELD_NAME_LENGTH or not core.HEADER_NAME.fullmatch(text):
        raise SettingError("retry_after_header", "must be an HTTP header name, for example "
                                                 "Retry-After")
    return text


def parse_retry(raw):
    """Validate the retry settings of one collector and return ``RetryPolicy``.

    Raises ``SettingError`` naming the setting, never its value. A setting left
    blank has its default. Every setting is checked even when ``retry_type`` is
    disabled, so a typo is found when it is saved and not the day retries are
    switched on.
    """
    kind = core._text(raw, "retry_type").lower() or DEFAULT_TYPE
    if kind not in RETRY_TYPES:
        raise SettingError("retry_type", "must be one of %s" % ", ".join(RETRY_TYPES))
    interval = paging._whole(raw, "retry_interval_ms", 0, MAX_INTERVAL_MS, DEFAULT_INTERVAL_MS)
    limit = paging._whole(raw, "retry_limit", 0, MAX_LIMIT, DEFAULT_LIMIT)
    multiplier = _multiplier(raw)
    ceiling = paging._whole(raw, "retry_max_interval_ms", 0, MAX_MAX_INTERVAL_MS,
                            DEFAULT_MAX_INTERVAL_MS)
    if ceiling < interval:
        raise SettingError("retry_max_interval_ms", "must be at least retry_interval_ms")
    return RetryPolicy(
        kind, interval, limit, multiplier, ceiling, _codes(raw),
        paging._flag(raw, "honor_retry_after", True), _header(raw),
        paging._flag(raw, "retry_connection_timeout", True),
        paging._flag(raw, "retry_connection_reset", True))


def retries_enabled(policy):
    return policy.type != "disabled" and policy.limit > 0


def run_budget(interval):
    """Seconds one run may take, retries included: below the input's interval
    so runs cannot pile up, and never more than the documented ceiling."""
    return min(BUDGET_SHARE * interval, BUDGET_CEILING_SECONDS)


def wait_ms(policy, retry_number):
    """Milliseconds to wait before retry ``retry_number`` (1 is the first)."""
    if policy.type == "static":
        wait = policy.interval_ms
    else:
        wait = policy.interval_ms * policy.multiplier ** (retry_number - 1)
    return min(wait, policy.max_interval_ms)


# ------------------------------------------------------- what is retried

def _unwrap(exc):
    # urllib wraps a socket failure in URLError; its reason is the real one.
    for _ in range(4):
        if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
            exc = exc.reason
        else:
            break
    return exc


def classify(exc):
    """``"status"``, ``"timeout"`` or ``"reset"`` for a failure that may be
    retried, else None.

    Never retried, because retrying cannot fix them: TLS and certificate
    errors (which may also mean an attack), a host name that does not resolve,
    a refused connection, a refused redirect, a response over the size limit,
    a bad setting and everything unforeseen.
    """
    if isinstance(exc, core.HTTPStatusError):
        return "status"
    exc = _unwrap(exc)
    # An SSLError is an OSError (and a timeout inside TLS can be one), so it is
    # ruled out first.
    if isinstance(exc, (ssl.SSLError, socket.gaierror, ConnectionRefusedError)):
        return None
    # socket.timeout is not a TimeoutError before Python 3.10.
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                        http.client.RemoteDisconnected, http.client.IncompleteRead)):
        return "reset"
    return None


def cause_text(exc, kind):
    """What happened, for the retry log line. Fixed text: no URL, no header."""
    if kind == "status":
        return "was answered HTTP %d" % exc.status
    if kind == "timeout":
        return "timed out"
    return "lost its connection"


def retry_after_seconds(headers, name, wall_now):
    """Seconds the server asked to wait, or None.

    ``headers`` is a sequence of (name, value). The value is either whole
    seconds or an HTTP date. A malformed value, or a date that is not in the
    future, is None (the caller then uses its normal wait).
    """
    value = None
    wanted = name.lower()
    for key, text in headers:
        if isinstance(key, str) and key.lower() == wanted:
            value = text
            break
    if not isinstance(value, str):
        return None
    value = value.strip()
    if _DELAY_SECONDS.fullmatch(value):
        # Any number of digits is a valid delay (RFC 9110), so a very long one
        # is a very long wait, never a malformed value retried at once.
        if len(value) > _MAX_DELAY_DIGITS:
            return float(10 ** _MAX_DELAY_DIGITS)
        return float(int(value))
    try:
        moment = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError, IndexError):
        return None
    if moment is None:
        return None
    if moment.tzinfo is None:
        # "-0000" means UTC with no local zone given.
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    seconds = moment.timestamp() - wall_now
    return seconds if seconds > 0 else None


# ----------------------------------------------------------------- stop

class Stopped(BaseException):
    """Splunk asked the input to stop. A BaseException so that no
    ``except Exception`` between here and the run's end turns it into a
    failed item."""


class StopSignal(object):
    """Set when Splunk asks the input to stop (SIGTERM).

    ``wait`` sleeps and wakes at once on a stop. While ``in_flight`` (a request
    is on the wire) the handler also raises ``Stopped`` in the main thread, so
    a slow server cannot hold the input up; anywhere else it only records the
    request, and the next request or wait notices.
    """

    def __init__(self):
        self._event = threading.Event()
        self.in_flight = False

    @property
    def requested(self):
        return self._event.is_set()

    def request(self):
        self._event.set()

    def clear(self):
        self._event.clear()
        self.in_flight = False

    def wait(self, seconds):
        """True when a stop was requested (during or before the wait)."""
        return self._event.wait(seconds)

    def handler(self, _signum, _frame):
        self._event.set()
        if self.in_flight:
            raise Stopped()


# ------------------------------------------------------------- the loop

def retry_count_text(count):
    return "%d retr%s" % (count, "y" if count == 1 else "ies")


def send_with_retries(attempt, policy, setting, timeout, deadline, budget, clock, wall, stop,
                      on_retry=None):
    """Call ``attempt()`` until it answers or may not be retried.

    Returns ``(response, retries)``. A failure that ends the request is raised
    again with ``exc.setting`` (the request's setting, for its message) and,
    when retrying was in play, ``exc.retry_note`` (what retrying did).

    ``deadline`` is on ``clock``'s scale; ``budget`` is the seconds it stands
    for, for the message. A retry is made only if its wait plus one more
    request timeout still ends before the deadline.
    ``on_retry(setting, exc, kind, number, of, seconds)`` is told before each wait.
    """
    retries = 0
    timeouts = 0
    while True:
        if stop.requested:
            raise Stopped()
        try:
            return attempt(), retries
        except Exception as exc:  # noqa: BLE001 - classified; the rest is re-raised
            kind = classify(exc)
            # Only the status error carries it: a SettingError's own ``setting``
            # is the name of the setting it refused.
            if isinstance(exc, core.HTTPStatusError):
                exc.setting = setting
            note, seconds = _decide(exc, kind, policy, retries, timeouts, timeout, deadline,
                                    budget, clock, wall)
            if seconds is None:
                if note:
                    exc.retry_note = note
                raise
            retries += 1
            if kind == "timeout":
                timeouts += 1
            if on_retry is not None:
                # A timeout as the first retry is the only one it gets; after
                # other retries, the limit is still the bound ("retry 3 of 1"
                # would read as an error).
                of = (min(policy.limit, MAX_TIMEOUT_RETRIES) if kind == "timeout" and retries == 1
                      else policy.limit)
                on_retry(setting, exc, kind, retries, of, seconds)
            if stop.wait(seconds):
                raise Stopped()


def _decide(exc, kind, policy, retries, timeouts, timeout, deadline, budget, clock, wall):
    """``(note, seconds)``: seconds to wait before the next try, or None to
    give up with ``note`` (None when retrying never came into it)."""
    if kind is None or not retries_enabled(policy):
        return None, None
    if kind == "status" and exc.status not in policy.codes:
        return None, None
    if kind == "timeout" and not policy.on_timeout:
        return None, None
    if kind == "reset" and not policy.on_reset:
        return None, None
    if retries >= policy.limit or (kind == "timeout" and timeouts >= MAX_TIMEOUT_RETRIES):
        return "gave up after %s" % retry_count_text(retries), None
    seconds = wait_ms(policy, retries + 1) / 1000.0
    if kind == "status" and policy.honor_after:
        asked = retry_after_seconds(getattr(exc, "headers", ()), policy.after_header, wall())
        if asked is not None:
            if asked > MAX_RETRY_AFTER_SECONDS:
                return ("not retried: the server asked to wait %d s, more than the %d s a run "
                        "waits; the next run tries again"
                        % (min(int(asked), 10 ** 9), MAX_RETRY_AFTER_SECONDS)), None
            seconds = asked
    if clock() + seconds + timeout > deadline:
        return ("not retried: the run's time limit of %d s (90%% of interval, at most %d s) "
                "would pass" % (budget, BUDGET_CEILING_SECONDS)), None
    return None, seconds
