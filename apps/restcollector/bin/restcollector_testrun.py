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

"""One test run of a collector: the real authentication, discover and first collect requests of
the input, under small caps, with a record of what was sent and received and nothing written.

It drives the input's own page loop (``restcollector._collect_pages``, ``_discover_items``,
``_collect_items``), so a test shows what a real run would send. What differs is only what is
around that loop, and each difference is a way of writing nothing:

* the writer keeps the first records for the sample instead of indexing them;
* the saved state is read and never written, and no checkpoint or last-run record is touched;
* the log lines of a run are not written: warnings and errors are collected for the answer;
* the whole test has ``TIME_LIMIT`` seconds, every request's timeout shortened to what is left.

Nothing of the secrets leaves this module: the answer is built by restcollector_testruncore from
an in-memory record of the requests, with a redactor that holds every secret of the account.

Must remain valid on Python 3.9 as well as 3.13.
"""

import logging
import time

import restcollector as rc
import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_discovercore as discovercore
import restcollector_http as http
import restcollector_paginationcore as paging
import restcollector_resultscore as resultscore
import restcollector_retrycore as retry
import restcollector_statecore as statecore
import restcollector_testruncore as testcore
from restcollector_statecore import RequestError

# The stanza of a test of a collector that is not saved: it names no real collector's state.
UNSAVED_STANZA = "restcollector://(unsaved test)"
# Seconds a retry must leave at the end of the test to be made.
RETRY_MARGIN = 1


class _Sample(object):
    """The writer of a test: counts every record and keeps the first ``MAX_RECORDS``."""

    def __init__(self):
        self.records = []
        self.total = 0

    def write_event(self, event):
        self.total += 1
        if len(self.records) < testcore.MAX_RECORDS:
            self.records.append(event.data)


class _ReadOnlyStore(object):
    """The KV store as a test sees it: records can be read, never written or deleted. ``store`` is
    None for a collector that is not saved, which has no records yet."""

    def __init__(self, store):
        self._store = store

    def find(self, key):
        return self._store.find(key) if self._store is not None else None

    def save(self, document):
        raise statecore.StateStoreError(0)

    def delete(self, key):
        raise statecore.StateStoreError(0)


class _ReadOnlyTracking(rc._Tracking):  # pylint: disable=protected-access
    """Saved state for a test: read when each collect begins, never written. What each collect
    read against the order a key's rule needs is kept for ``order_notes``."""

    def __init__(self, *args):
        rc._Tracking.__init__(self, *args)  # pylint: disable=protected-access
        # key -> [collects whose values went against its rule, how they did]
        self.unordered = {}
        self.discovered = False

    def finish(self, unit, failed=False):
        self.discovered = unit.identity is not None
        for key, how in unit.observer.out_of_order().items():
            seen = self.unordered.setdefault(key, [0, set()])
            seen[0] += 1
            seen[1].update(how)

    def order_notes(self):
        """One line for each such key, in the order of their names; with discover it says in
        how many items."""
        return [statecore.order_note(key, self.settings.rules[key], how,
                                     count if self.discovered else None)
                for key, (count, how) in sorted(self.unordered.items())]

    def log_skipped(self):
        return None


class _Stop(retry.StopSignal):
    """The stop signal of a test: a stop is also requested when the test's time is up, and a
    wait never lasts past it."""

    def __init__(self, deadline, clock, sleep):
        retry.StopSignal.__init__(self)
        self._deadline = deadline
        self._clock = clock
        self._sleep = sleep or self._event.wait

    @property
    def requested(self):
        return self._event.is_set() or self._clock() >= self._deadline

    def wait(self, seconds):
        left = self._deadline - self._clock()
        if left <= 0:
            return True
        self._sleep(min(seconds, left))
        return self.requested


class _Capture(logging.Handler):
    """The warnings and errors a run would log, for the answer."""

    def __init__(self):
        logging.Handler.__init__(self, logging.WARNING)
        self.lines = []

    def emit(self, record):
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001 - a line that cannot be formatted is not worth a failure
            pass


def _without_prefix(line, name):
    prefix = "collector %s: " % name
    return line[len(prefix):] if line.startswith(prefix) else line


def _count(count, noun):
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


def run_test(stanza, params, earliest, latest, read_account, read_secret, list_secrets,
             write_secret, open_store, previous, opener=None, clock=time.monotonic,
             wall=time.time, now=None, sleep=None, hide_values=False):
    """The answer of a test of the collector ``stanza`` with ``params`` (the answer is the
    JSON-ready dict of ``testruncore.public_result``). ``stanza`` is None for one that is not saved.

    ``read_account(name)``, ``read_secret(name)`` and ``write_secret(name, value)`` are as the
    input's; ``list_secrets()`` names every secret of the collector's account, so each is masked
    whether or not the run uses it. ``open_store()`` returns the KV store, or None when there is
    none to read; ``previous`` is the saved range end (or None). The test writes nothing.
    ``hide_values``: the answer hides values (``testruncore.public_result``).

    Raises ``RequestError`` for a time range that makes no sense; every other failure is a
    result with ``ok`` false.
    """
    started = clock()
    deadline = started + testcore.TIME_LIMIT
    saved = stanza is not None
    stanza = stanza or UNSAVED_STANZA
    name = core.display_name(stanza)
    redactor = auth_core.Redactor(min_length=1)
    stop = _Stop(deadline, clock, sleep)
    sample = _Sample()
    trace = []
    notes = []
    cuts = []  # what stopped the test short of a whole run, in words the page shows as it is
    progress = rc._Progress()  # pylint: disable=protected-access
    limits = rc.Limits(testcore.MAX_PAGES)
    capture = _Capture()
    allowed = frozenset()
    url_settings = {} if hide_values else None
    applier = None
    tracking = None
    ok = False
    message = ""
    span = (None, None)
    # What a real run logs goes to the answer, not to restcollector.log.
    saved_logging = (rc.log.handlers[:], rc.log.propagate, rc.log.level)
    rc.log.handlers[:] = [capture]
    rc.log.propagate = False
    rc.log.setLevel(logging.WARNING)
    try:
        try:
            account = core.parse_account_setting(params)
            auth = rc.resolve_account(account, read_account)
            settings = core.parse_settings(
                params, item_fields=discovercore.discover_type(params) != "none",
                authentication=auth.type, has_account=bool(account))
            pagination = paging.parse_pagination(params)
            auth_core.check_against_collector(auth, settings, pagination)
            discover = discovercore.parse_discover(params, settings, auth)
            if hide_values:
                # The path of a Google token_uri stands in the stored key, in no setting: it is hidden.
                url_settings.update(collect_url=settings.collect_url, login_url=auth.login_url,
                                    refresh_url=auth.refresh_url or auth.login_url)
                if discover.type == "http_request":
                    url_settings["discover_url"] = discover.request.collect_url
            timeout = settings.timeout
            policy = retry.parse_retry(params)
            state_settings = statecore.parse_state(params)
            wanted = resultscore.parse_results(params, item_fields=discover.type != "none")
            allowed = wanted.allowed
            if wanted.capture_headers or wanted.fields:
                applier = resultscore.Applier(wanted)
            now = int(time.time()) if now is None else int(now)
            span = testcore.test_range(earliest, latest, previous, now, settings.interval)
            if state_settings.enabled:
                tracking = _ReadOnlyTracking(
                    stanza, name, state_settings,
                    lambda: _ReadOnlyStore(open_store() if saved else None), wall)
            retried = [0]
            signer = []

            def send(prepared, setting="collect_url", cap=core.MAX_RESPONSE_BYTES, error_cap=0):
                attempts = [0]

                def attempt():
                    # Signed here, as the input does: each attempt has its own signature.
                    request = (signer[0](prepared) if signer and setting in rc.SIGNED_SETTINGS
                               else prepared)
                    attempts[0] += 1
                    exchange = testcore.Exchange(
                        setting, progress.item, progress.page, attempts[0] - 1, request.method,
                        request.url, request.headers, request.body)
                    trace.append(exchange)
                    left = max(deadline - clock(), 0.05)
                    began = clock()
                    try:
                        response = http.fetch(request, min(timeout, left), opener, cap=cap,
                                              setting=setting, error_cap=error_cap,
                                              max_seconds=left)
                    except core.HTTPStatusError as exc:
                        exc.setting = setting
                        exchange.status = exc.status
                        exchange.response_headers = list(exc.headers)
                        exchange.error = core.describe_error(exc)
                        raise
                    except Exception as exc:  # noqa: BLE001 - described by fixed text, re-raised
                        if retry.classify(exc) == "timeout" and clock() >= deadline:
                            # "see request_timeout" would send the person to a setting that did not end it.
                            exc.safe_text = testcore.LIMIT_ERROR
                        exchange.error = core.describe_error(exc)
                        raise
                    finally:
                        exchange.elapsed_ms = int(round((clock() - began) * 1000))
                    exchange.status = response.status
                    exchange.response_headers = list(response.headers or ())
                    return response

                try:
                    # A retry is made when its wait and RETRY_MARGIN more seconds fit in the
                    # test: every request's timeout is cut to what is left anyway, so the
                    # run's rule (a whole request timeout, 30 s by default) would refuse every
                    # retry of a 25-second test.
                    response, used = retry.send_with_retries(
                        attempt, policy, setting, min(timeout, RETRY_MARGIN), deadline,
                        testcore.TIME_LIMIT, clock, wall, stop)
                except Exception as exc:
                    # The retry core's own words name the run's budget; this one is the test's.
                    note = core._own_attr(exc, "retry_note")  # pylint: disable=protected-access
                    if isinstance(note, str) and "time limit" in note:
                        # Said once: a request the limit itself ended already names it.
                        cut = core._own_attr(exc, "safe_text") == testcore.LIMIT_ERROR  # pylint: disable=protected-access
                        exc.retry_note = (None if cut else "not retried: the test's %d-second limit would pass"
                                          % testcore.TIME_LIMIT)
                    raise
                retried[0] += used
                return response

            def unreadable(_name):
                raise auth_core.SecretStoreError(0)

            read = read_secret or unreadable
            # Every secret of the account is registered before the first request, so even one
            # this run never uses cannot appear in what a response echoes back.
            if account:
                for secret_name in sorted(list_secrets()):
                    redactor.add(read(secret_name))
            session = auth_core.AuthSession(auth, account, read, send, redactor, clock=clock,
                                            wall=wall, write_secret=write_secret,
                                            report=lambda level, text: rc.log.log(
                                                level, "collector %s: %s", name, text))
            session.start()
            signer.append(session.sign)
            run = rc._Run(stanza, name, sample, lambda: None, session, send, span[0], span[1],  # pylint: disable=protected-access
                          retried, tracking, limits, redactor, applier)
            run.progress = progress
            run.hide_values = hide_values

            if discover.type == "none":
                progress.stage = "collect"
                rc._collect_unit(run, settings, pagination)  # pylint: disable=protected-access
                ok = True
            else:
                progress.stage = "discover"
                items, skipped = rc._discover_items(run, discover, name)  # pylint: disable=protected-access
                if skipped:
                    rc.log.warning("collector %s: %d discovered record%s had no usable item and "
                                   "%s skipped; check discover_data_field and discover_item_field",
                                   name, skipped, "" if skipped == 1 else "s",
                                   "was" if skipped == 1 else "were")
                if not items:
                    ok = True
                    notes.append("Discover found no items; there was nothing to collect.")
                else:
                    if len(items) > testcore.MAX_ITEMS:
                        cuts.append("Discover found %d items; the test collected the first %d."
                                    % (len(items), testcore.MAX_ITEMS))
                        notes.append(cuts[-1])
                    progress.stage = "collect"
                    failed, total, _records, _pages = rc._collect_items(  # pylint: disable=protected-access
                        run, settings, pagination, discover, items[:testcore.MAX_ITEMS], started,
                        clock)
                    ok = failed == 0
                    if failed:
                        message = "%d of %d discovered items failed" % (failed, total)
        except RequestError:
            raise
        except retry.Stopped:
            message = testcore.LIMIT_NOTE
        except rc._StateFailure as failure:  # pylint: disable=protected-access
            message = str(failure)
        except rc._Fatal as fatal:  # pylint: disable=protected-access
            message = core.describe_error(fatal.cause)
        except Exception as exc:  # noqa: BLE001 - every failure is an answer, none escapes
            where = ("page %d: " % progress.page if progress.paginating and progress.page else "")
            if progress.stage == "discover":
                where = "discover " + where if where else "discover: "
            message = where + core.describe_error(exc)
    finally:
        # Said while the log still goes to the answer.
        if applier:
            for line in applier.warnings():
                rc.log.warning("collector %s: %s", name, line)
        rc.log.handlers[:] = saved_logging[0]
        rc.log.propagate = saved_logging[1]
        rc.log.setLevel(saved_logging[2])

    notes.extend(limits.notes)
    notes.extend(limits.hints)
    if tracking:
        notes.extend(tracking.order_notes())
    cuts.extend(limits.notes)
    if clock() >= deadline and not ok and message != testcore.LIMIT_NOTE:
        notes.append(testcore.LIMIT_NOTE)
    if not ok and (message == testcore.LIMIT_NOTE or testcore.LIMIT_NOTE in notes):
        cuts.append(testcore.LIMIT_NOTE)
    if sample.total > len(sample.records):
        notes.append("%d of %d records are shown." % (len(sample.records), sample.total))
    if ok:
        message = "Test finished: %s, %s." % (_count(len(trace), "request"),
                                               _count(sample.total, "record"))
    messages = [_without_prefix(line, name) for line in capture.lines]
    return testcore.public_result(trace, sample.records, sample.total, notes, messages, ok, message,
                                  span[0], span[1], redactor, allowed,
                                  cut_short=cuts, url_settings=url_settings)
