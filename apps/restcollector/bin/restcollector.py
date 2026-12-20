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

"""The restcollector modular input: calls one HTTPS URL on a schedule, follows
its pages and indexes one event per record.

A thin splunklib wrapper. Settings, requests and records are in
restcollector_core, paging in restcollector_paginationcore; the HTTP call is
in restcollector_http. They import nothing from splunklib so they are unit
tested without Splunk.

Must remain valid on Python 3.9 as well as 3.13 (python.required in
default/inputs.conf): no match statements, no "X | Y" annotations.
"""

import logging
import logging.handlers
import os
import re
import signal
import sys
import time
import urllib.parse

# The vendored SDK ships in the app's lib/ directory; Splunk does not provide
# splunklib to apps, so the path is set up before it is imported.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))

from splunklib.modularinput import Argument, Event, Scheme, Script  # noqa: E402

import restcollector_accounts as accounts  # noqa: E402
import restcollector_auth_core as auth_core  # noqa: E402
import restcollector_core as core  # noqa: E402
import restcollector_discovercore as discovercore  # noqa: E402
import restcollector_http as http  # noqa: E402
import restcollector_paginationcore as paging  # noqa: E402
import restcollector_retrycore as retry  # noqa: E402
import restcollector_secrets as secrets  # noqa: E402
import restcollector_settings as settings_store  # noqa: E402
import restcollector_settingscore as settingscore  # noqa: E402
import restcollector_state as state_store  # noqa: E402
import restcollector_statecore as statecore  # noqa: E402

LOGGER_NAME = "restcollector"
LOG_FILE = "restcollector.log"
LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"

log = logging.getLogger(LOGGER_NAME)
# Every secret and token of the run in progress. Cleared when a run starts and
# ends, so one collector's values never mask (or outlive into) another's.
redactor = auth_core.Redactor()
# The requests an HMAC account signs: the collector's own. Its token, sign-in and key requests
# go to a server the account names, which knows nothing of this signature.
SIGNED_SETTINGS = ("collect_url", "discover_url")
# Set when Splunk asks the input to stop (SIGTERM, see stream_events).
STOP = retry.StopSignal()


def setup_logging(log_dir=None):
    """Log to the app's own file under var/log/splunk (searchable in _internal).

    Idempotent: a repeated call replaces the handler rather than adding one.
    Falls back to stderr (which splunkd.log collects) when the file cannot be
    opened, so a failed run is never silent.
    """
    for handler in list(log.handlers):
        log.removeHandler(handler)
        handler.close()
    log.setLevel(logging.INFO)
    log.propagate = False
    if log_dir is None:
        log_dir = os.path.join(os.environ.get("SPLUNK_HOME", ""), "var", "log", "splunk")
    try:
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(log_dir, LOG_FILE), maxBytes=5 * 1024 * 1024, backupCount=2,
            encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(auth_core.RedactingFilter(redactor))
    log.addHandler(handler)


# ------------------------------------------------------------- checkpoint

def read_state(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return core.decode_state(handle.read(4096))
    except (OSError, UnicodeDecodeError):
        return None


def save_state(path, latest):
    """Write the range end atomically: a crash leaves the old file or the new one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(core.encode_state(latest))
    os.replace(temporary, path)


def write_last_run(path, finished, ok, records=None, pages=None, message=""):
    """Write the last-run record (what the Inputs page shows) beside the
    checkpoint, atomically. Raises OSError; the caller never lets that change a
    run's result."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(core.encode_last_run(finished, ok, records, pages, message))
    os.replace(temporary, path)


def apply_log_level(read_level):
    """Set the input's log level from the saved setting. ``read_level()`` returns
    the setting's text. A setting that cannot be read, or holds a value that is
    not a level, leaves INFO and says so once."""
    try:
        level = settingscore.parse_level(read_level())
    except core.SettingError:
        log.warning("the log level setting is not Debug, Info, Warning or Error; using Info "
                    "(change it on the Configuration page, Logging tab)")
        level = settingscore.DEFAULT_LEVEL
    except Exception as exc:  # noqa: BLE001 - the level never stops a run
        log.warning("the log level setting could not be read%s; using Info",
                    " (HTTP %d)" % exc.status if isinstance(getattr(exc, "status", None), int)
                    and exc.status else "")
        level = settingscore.DEFAULT_LEVEL
    log.setLevel(getattr(logging, level))
    return level


# -------------------------------------------------------------- one run

def resolve_account(account, read_account):
    """The account's authentication settings, or ``NO_AUTH`` for a collector
    with none. Raises ``AuthError`` (fixed text, naming the account and never a
    secret) when it does not exist, cannot be read or holds a setting that is
    no longer valid (the stanza was edited by hand)."""
    if not account:
        return auth_core.NO_AUTH
    if read_account is None:
        raise auth_core.AccountStoreError(0, account)
    try:
        raw = read_account(account)
    except auth_core.AccountStoreError as exc:
        raise auth_core.AccountStoreError(exc.status, account) from None
    if raw is None:
        raise auth_core.AccountMissing(account)
    try:
        return auth_core.parse_account(raw)
    except core.SettingError as exc:
        raise auth_core.AuthError("the account %s is not valid: %s" % (account, exc)) from None


def _first_pairs(prepared, settings):
    """The name/value pairs the first request sent, to seed the repeat guard."""
    pairs = urllib.parse.parse_qsl(urllib.parse.urlsplit(prepared.url).query,
                                   keep_blank_values=True)
    if settings.method == "post" and prepared.body:
        pairs += urllib.parse.parse_qsl(prepared.body.decode("utf-8", "replace"),
                                        keep_blank_values=True)
    return pairs


# (name, title, description, required) of every collect, pagination and account setting.
SCHEME_ARGUMENTS = (
        ("collect_url", "URL (collect_url)", "The https:// URL to call. ${...} templates (for example "
         "${earliest|iso8601}) are replaced on each run; see the README. Required; plain http is "
         "refused.", True),
        ("collect_method", "Method (collect_method)", "get (default), post (parameters in the body), "
         "post_with_body (collect_body as the body) or other (the verb in collect_verb).",
         False),
        ("collect_verb", "Verb (collect_verb)", "The HTTP verb when the method is other: GET, POST, PUT, "
         "PATCH, DELETE or OPTIONS.", False),
        ("collect_body", "Request body (collect_body)", "The body for post_with_body and other. "
         "${...} templates are replaced on each run. Up to 65536 characters.", False),
        ("collect_params", "Parameters (collect_params)", 'A JSON array of {"name": "...", "value": "..."} '
         "objects sent as request parameters; ${...} templates are replaced on each run, and "
         "a value that comes out empty is not sent. A name already in the URL keeps the "
         "URL's value.", False),
        ("collect_headers", "Headers (collect_headers)", 'A JSON array of {"name": "...", "value": "..."} '
         "objects sent as request headers; ${...} templates in a value are replaced on each "
         "run, and a value that comes out empty is not sent. Authorization is accepted only "
         "with a ${secret:<name>} (a secret of the collector's account) in its value; "
         "Proxy-Authorization and Cookie are refused.", False),
        ("account", "Account (account)", "The name of an account that holds the credentials "
         "(its authentication type and secrets), defined once and chosen here by name; see the "
         "README's Accounts. Blank: no authentication. ${token} and ${secret:<name>} in the "
         "settings below read this account.", False),
        ("request_timeout", "Timeout in seconds (request_timeout)", "Seconds to wait for the server, 1 to "
         "300. Default 30.", False),
        ("data_field", "Records field (data_field)", "The key, as a dotted path (for example data.items), "
         "that holds the records. Blank: the body itself is the array or the single "
         "record.", False),
        ("pagination_type", "Pagination type (pagination_type)", "none (default: one request), "
         "response_body, response_header, rfc5988, offset_limit or page_size. Each type uses "
         "only the settings below that name it; see the README.", False),
        ("response_attribute", "Next-page attribute (response_attribute)", "response_body: the "
         "dotted path in the body (for example meta.paging.next); response_header: the header "
         "name (for example X-Next-Page). A full https:// URL is followed (same host as "
         "collect_url only); anything else is sent as a parameter named by next_parameter, or "
         "after the last part when that is blank. Required for those two types.", False),
        ("next_parameter", "Next-page parameter (next_parameter)", "response_body and "
         "response_header only, optional: the request parameter that carries a next-page value "
         "that is not a URL (for example cursor, when the API returns next but reads cursor). "
         "Blank: named after the last part of response_attribute. A value that is a URL is "
         "followed and this is not used.", False),
        ("page_limit", "Page limit (page_limit)", "The most pages one run collects, 0 to 1000; 0 "
         "means every page up to 1000. Default 50. Used by every type except none.", False),
        ("last_page_expression", "Last page when (last_page_expression)", "response_body only: a "
         "condition on the response body, such as more == false or meta.next == null; when it "
         "is true the page is the last. Blank: the attribute alone decides.", False),
        ("next_relation", "Next link relation (next_relation)", "rfc5988 only: the Link header "
         "relation to follow. Default next.", False),
        ("current_relation", "Current link relation (current_relation)", "rfc5988 only, "
         "optional: the Link relation that names the page just fetched (for example self). A "
         "next link equal to it stops the run.", False),
        ("offset_field", "Offset parameter (offset_field)", "offset_limit only: the parameter "
         "that carries the offset. Default offset.", False),
        ("starting_offset", "Starting offset (starting_offset)", "offset_limit only: the first "
         "offset. Default 1, or 0 when zero_based_index is on.", False),
        ("limit_field", "Limit parameter (limit_field)", "offset_limit only: the parameter that "
         "carries the page size. Default limit.", False),
        ("record_limit", "Records per page (record_limit)", "offset_limit and page_size: the "
         "number of records asked for per page, 1 to 100000. Default 50. A shorter page is "
         "the last.", False),
        ("total_record_field", "Total records field (total_record_field)", "offset_limit and "
         "page_size: optional dotted path of the total record count in the body; paging stops "
         "when it is reached.", False),
        ("page_field", "Page parameter (page_field)", "page_size only: the parameter that "
         "carries the page number. Default page.", False),
        ("starting_page", "Starting page (starting_page)", "page_size only: the first page. "
         "Default 1, or 0 when zero_based_index is on.", False),
        ("size_field", "Size parameter (size_field)", "page_size only: the parameter that "
         "carries the page size. Default size.", False),
        ("total_page_field", "Total pages field (total_page_field)", "page_size only: optional "
         "dotted path of the total page count in the body; paging stops when it is reached.",
         False),
        ("zero_based_index", "Zero-based index (zero_based_index)", "offset_limit and page_size: "
         "true when the API counts from 0, which makes the default start 0. Default false.",
         False),
        ("stop_on_empty_results", "Stop on empty page (stop_on_empty_results)", "Every type except "
         "none: stop when a page holds no records. Default true.", False),
)


_DISCOVER_ARGUMENTS = (
    ("discover_type", "Discover (discover_type)", "none (default), item_list (discover_items), "
     "json_response (discover_result) or http_request (discover_url). With a type, the run "
     "first works out a list of items and then collects once per item; each item is ${id} "
     "(or its fields ${name}) in the collect settings. At most 1000 items per run.", False),
    ("discover_items", "Items (discover_items)", "item_list: a JSON array of text, numbers or "
     "objects, one collect per entry. Up to 1000 entries and 262144 characters.", False),
    ("discover_result", "Result (discover_result)", "json_response: a hard-coded JSON value that "
     "holds the items (see discover_data_field). Up to 262144 characters.", False),
    ("discover_data_field", "Items field (discover_data_field)", "json_response and http_request: "
     "the dotted path of the items in the result or response. Blank: the value itself is the "
     "array (or the single item). Must be blank for ndjson and text.", False),
    ("discover_item_field", "Item field (discover_item_field)", "json_response and http_request: "
     "a dotted path (for example LogFile) to take from each discovered record as the item. "
     "Blank: the record itself is the item. A record without a usable value is skipped.", False),
    ("discover_url", "Discover URL (discover_url)", "http_request: the https:// URL to call to "
     "find the items. Required then. ${earliest}, ${latest}, ${secret:<name>} and ${token} "
     "are replaced; item fields are not available yet.", False),
    ("discover_method", "Discover method (discover_method)", "get (default), post, post_with_body "
     "or other, as collect_method.", False),
    ("discover_verb", "Discover verb (discover_verb)", "The HTTP verb when discover_method is "
     "other, as collect_verb.", False),
    ("discover_body", "Discover body (discover_body)", "The body for post_with_body and other, "
     "as collect_body. Up to 65536 characters.", False),
    ("discover_params", "Discover parameters (discover_params)", 'A JSON array of {"name": "...", '
     '"value": "..."} objects sent as parameters of the discover request, as collect_params.',
     False),
    ("discover_headers", "Discover headers (discover_headers)", 'A JSON array of {"name": "...", '
     '"value": "..."} objects sent as headers of the discover request, as collect_headers.',
     False),
    ("discover_response_format", "Response format (discover_response_format)", "http_request: "
     "json (default), ndjson, xml or text. The body must be in that format, whatever its "
     "Content-Type says, or discover fails.", False),
    ("remove_discover_fields", "Fields not added to events (remove_discover_fields)", "Comma-"
     "separated names of discovered item fields that are not added to events; * matches any "
     "run of characters. Up to 100 names. The fields can still be used in templates.", False),
)


_RETRY_ARGUMENTS = (
    ("retry_type", "Retry type (retry_type)", "backoff (default: each wait is longer), static (the "
     "same wait every time) or disabled. Applies to every request of the collector.", False),
    ("retry_interval_ms", "Retry interval in ms (retry_interval_ms)", "The first wait before a "
     "retry, 0 to 20000. 0 retries at once. Default 1000.", False),
    ("retry_limit", "Retry limit (retry_limit)", "The most retries of one request, 0 to 20. 0 "
     "means none. Default 5.", False),
    ("retry_multiplier", "Retry multiplier (retry_multiplier)", "backoff only: each wait is the "
     "one before times this, 1 to 10. Default 2.", False),
    ("retry_max_interval_ms", "Longest retry wait in ms (retry_max_interval_ms)", "The longest "
     "single wait, 0 to 900000, at least retry_interval_ms. Default 20000.", False),
    ("retry_codes", "Retry on status codes (retry_codes)", "Comma-separated HTTP status codes "
     "that are retried, for example 429,503 (the default). A 2xx code is refused.", False),
    ("honor_retry_after", "Honour Retry-After (honor_retry_after)", "true (default): wait as long "
     "as the server asks, up to 20 seconds; a longer request is not waited for and the next run "
     "tries again.", False),
    ("retry_after_header", "Retry-After header (retry_after_header)", "The response header that "
     "holds the wait. Default Retry-After.", False),
    ("retry_connection_timeout", "Retry a timeout (retry_connection_timeout)", "true (default): a "
     "request that timed out is retried once.", False),
    ("retry_connection_reset", "Retry a reset (retry_connection_reset)", "true (default): a "
     "connection closed before the response was complete is retried.", False),
)


_STATE_ARGUMENTS = (
    ("state_tracking", "Saved state (state_tracking)", "true or false (default false). When true, "
     "the collector keeps values from its records between runs (in the KV store), and ${state.<key>} "
     "in the collect settings is replaced by them; empty on the first run. See the README.", False),
    ("state_update_expression", "State values (state_update_expression)", "Which value of each "
     "record is kept: comma-separated key=path, where the path is dotted into the record (for "
     "example cursor=data.next), or _time for the event time. Default: latestTime=_time.", False),
    ("state_merge_expression", "State merge (state_merge_expression)", "How a new value replaces "
     "the old one: comma-separated key=rule with the rules greatest, least and latest_written (a "
     "key with no rule is latest_written). Default: latestTime=greatest.", False),
)


def discover_arguments():
    """The discover settings, and discover's own copy of every pagination setting."""
    names = "|".join(sorted(paging.SETTING_NAMES, key=len, reverse=True))
    word = re.compile(r"\b(%s)\b" % names)
    copies = []
    for name, title, description, required in SCHEME_ARGUMENTS:
        if name not in paging.SETTING_NAMES:
            continue
        label = title.split(" (")[0]
        copies.append(("discover_" + name, "Discover %s%s (discover_%s)" % (label[:1].lower(), label[1:], name),
                       "For the discover request. " + word.sub(r"discover_\1", description).replace(
                           "collect_url", "discover_url"), False))
    return _DISCOVER_ARGUMENTS + tuple(copies)


class _Progress(object):
    """Where a run is, so a failure can say which page (and of what) it was on."""

    def __init__(self):
        self.page = 0
        self.paginating = False
        self.stage = "run"


class _Fatal(Exception):
    """A failure that ends the run rather than one discovered item: the output
    cannot be written, or the credentials are refused. Every item would fail the
    same way, so the run does not try them all."""

    def __init__(self, cause):
        Exception.__init__(self, "fatal")
        self.cause = cause


class _Run(object):
    """What one run shares between discover and its collect tasks."""

    def __init__(self, stanza, name, writer, flush, session, send, earliest, latest, retried,
                 tracking=None):
        self.stanza = stanza
        self.name = name
        self.writer = writer
        self.flush = flush
        self.session = session
        self.send = send
        self.earliest = earliest
        self.latest = latest
        self.progress = _Progress()
        # A one-item list: the send function adds to it, every line reads it.
        self.retried = retried
        # Saved state (a _Tracking), or None when state_tracking is off.
        self.tracking = tracking


class _StateFailure(Exception):
    """The saved state could not be read or written. It ends the run: with
    discover every item would fail the same way, and without it collecting on
    would repeat or lose what the state is there to keep."""


def _store_text(exc):
    return "(%s)" % exc


class _Unit(object):
    """The state of one collect: the collector's own, or one discovered item's."""

    def __init__(self, identity, key, values, observer):
        self.identity = identity
        self.key = key
        self.values = values
        self.observer = observer


class _Tracking(object):
    """Saved state for one run: reads each record when its collect begins and
    writes what was indexed when it ends.

    ``open_store()`` returns the KV store (see restcollector_state); it is
    called on first use, so a collector with state_tracking off never reaches
    it. What is written is merged into the record *as it is then*, not as it
    was read, so a change made through the endpoint during the run is kept and
    two discovered items never touch each other's record.
    """

    def __init__(self, stanza, name, settings, open_store, wall):
        self.stanza = stanza
        self.name = name
        self.settings = settings
        self._open = open_store
        self._store = None
        self.wall = wall
        self.saved = 0
        self.skipped = {}
        # key -> how many records (the collector's, or discovered items') it
        # was not saved in because it would not fit.
        self.dropped = {}

    def store(self):
        if self._store is None:
            try:
                if self._open is None:
                    raise statecore.StateStoreError(0)
                self._store = self._open()
            except statecore.StateStoreError:
                raise
            except Exception:  # noqa: BLE001 - nothing of its text is passed on
                raise statecore.StateStoreError(0) from None
        return self._store

    def begin(self, identity=None):
        key = statecore.record_key(self.stanza, identity)
        try:
            document = self.store().find(key)
        except statecore.StateStoreError as exc:
            if exc.status == 404:
                # find() answers None for a record that is not there yet, so a
                # 404 here is the collection itself (see restcollector_state).
                raise _StateFailure("the saved state could not be read: the KV store has no %s "
                                    "collection yet; restart Splunk after installing or upgrading "
                                    "the app. Nothing was collected" % state_store.COLLECTION) from None
            raise _StateFailure("the saved state could not be read %s; nothing was collected"
                                % _store_text(exc)) from None
        values, ok = statecore.decode_record(document)
        if not ok:
            log.warning("collector %s: the saved state of %s could not be read and was ignored",
                        self.name, "this collector" if identity is None else "a discovered item")
        return _Unit(identity, key, values, statecore.Observer(self.settings))

    def finish(self, unit, failed=False):
        """Write what the collect indexed. Raises ``_StateFailure`` unless
        ``failed`` (the collect already failed: the state's own failure is
        logged and the original one goes on)."""
        for key, count in unit.observer.skipped.items():
            self.skipped[key] = self.skipped.get(key, 0) + count
        observed = unit.observer.after_failure() if failed else unit.observer.flushed
        if not observed:
            return
        wrote = False
        try:
            store = self.store()
            stored, _ = statecore.decode_record(store.find(unit.key))
            merged, changed, dropped = statecore.merge(stored, observed, self.settings.rules)
            for key in dropped:
                self.dropped[key] = self.dropped.get(key, 0) + 1
            if changed:
                store.save(statecore.encode_record(self.stanza, unit.identity, merged, self.wall()))
                self.saved += 1
                wrote = True
        except statecore.StateStoreError as exc:
            text = ("the saved state could not be written %s; the next run may collect this "
                    "run's records again" % _store_text(exc))
            if failed:
                log.error("collector %s: %s", self.name, text)
                return
            raise _StateFailure(text) from None
        if wrote and failed and unit.identity is None:
            log.info("collector %s: state saved for what was indexed before the failure", self.name)

    def log_skipped(self):
        for key, count in sorted(self.skipped.items()):
            log.warning("collector %s: state key %s: %s skipped (not text or a number, longer "
                        "than %d characters, or holding a control character)", self.name, key,
                        "1 value was" if count == 1 else "%d values were" % count,
                        statecore.MAX_VALUE_CHARS)
        for key, count in sorted(self.dropped.items()):
            log.warning("collector %s: state key %s was not saved%s: it would put the saved state "
                        "over %d keys or %d KB; the key keeps its old value. Delete the keys this "
                        "collector no longer uses through the state endpoint (see the README's "
                        "Saved state)", self.name, key,
                        " for %d discovered items" % count if count > 1 else "",
                        statecore.MAX_KEYS, statecore.MAX_RECORD_BYTES // 1024)


def _state_text(run, items=False):
    """``"; state saved"`` for the success line of a run that wrote some."""
    saved = run.tracking.saved if run.tracking else 0
    if not saved:
        return ""
    return "; state saved for %s" % _count_text(saved, "item") if items else "; state saved"


def _retry_text(retried):
    """``", 2 retries"`` for the success line of a run that needed some."""
    return ", %s" % retry.retry_count_text(retried[0]) if retried[0] else ""


def _to_sink(call, item, *args):
    """Write to (or flush) the output. A failure there would fail every
    discovered item the same way, so with an item it ends the run (``_Fatal``);
    without discover it is an ordinary run failure, as it always was."""
    try:
        call(*args)
    except Exception as exc:  # noqa: BLE001 - whatever the sink raises
        if item is None:
            raise
        raise _Fatal(exc)


def _collect_pages(run, settings, pagination, item=None, add=None, unit=None):
    """The page loop of one collect request (or of one discovered item's).

    Returns ``(records, pages, method)``. Events are written and flushed page by
    page, so page 1 is indexed before page 2 is asked for.
    """
    progress = run.progress
    progress.page = 0
    paging_on = pagination.type != "none"
    progress.paginating = paging_on
    page = paging.first_page(pagination)
    pager = None
    count = 0
    pages = 0
    while True:
        built = []

        def build(context, page=page):
            built[:] = [core.build_request(settings, run.earliest, run.latest, page, context, item,
                                           unit.values if unit else None)]
            return built[0]

        # Counted before the request, so a failure names the page it was on.
        progress.page += 1
        pages += 1
        # A 401 on any page signs in again and retries that page once.
        response = auth_core.send_with_auth(run.session, build, run.send)
        prepared = built[0]
        if paging_on and pager is None:
            pager = paging.Pager(pagination, prepared.url, _first_pairs(prepared, settings))
        parsed = core.parse_body(response.body, response.content_type)
        headers = response.headers
        response = None
        # An iterator: each record is serialised just before it is written,
        # so only one serialised copy is held at a time.
        records = core.iter_records_from(
            parsed, settings.data_field, add,
            (lambda record: unit.observer.observe(record, run.latest)) if unit else None)
        page_count = 0
        for record in records:
            # Only the sink is fatal for a discovered item: a record that cannot
            # be serialised is this item's problem, and fails this item alone.
            event = Event(data=redactor.redact(record), stanza=run.stanza, time=str(run.latest))
            _to_sink(run.writer.write_event, item, event)
            page_count += 1
        # Flushed per page, so page 1 is indexed before page 2 is asked for,
        # and before the range moves on (a crash can repeat a window but never
        # lose one).
        _to_sink(run.flush or sys.stdout.flush, item)
        # Only now are this page's records handed to Splunk, so only now may
        # the state remember what they held.
        if unit:
            unit.observer.flush()
        count += page_count
        log.debug("collector %s: page %d: %d records", run.name, pages, page_count)
        if pager is None:
            break
        step = pager.advance(prepared.url, parsed.data if parsed.is_json else None,
                             headers, page_count)
        parsed = headers = records = None
        if isinstance(step, paging.Stop):
            if step.warning:
                log.warning("collector %s: %s", run.name, step.reason)
            break
        page = step
    return count, pages, prepared.method


def _collect_unit(run, settings, pagination, item=None, add=None, unit=None):
    """``_collect_pages`` with saved state around it: the state is read before
    the first request, and what was indexed is written when the collect ends,
    whether it succeeded or not."""
    tracking = run.tracking
    if tracking is None:
        return _collect_pages(run, settings, pagination, item, add)
    if unit is None:
        unit = tracking.begin(None if item is None else statecore.item_identity(item))
    try:
        result = _collect_pages(run, settings, pagination, item, add, unit)
    except BaseException:
        tracking.finish(unit, failed=True)
        raise
    tracking.finish(unit)
    return result


def _discover_items(run, discover, name):
    """Run the discover phase; returns ``(items, skipped)``.

    Static types need no request. ``http_request`` follows its own pages with
    the collector's authentication, and stops as soon as the cap is passed.
    """
    if discover.type != "http_request":
        return discover.items, 0
    progress = run.progress
    request, pagination = discover.request, discover.pagination
    fmt = discover.format
    progress.page = 0
    progress.paginating = pagination.type != "none"
    items = discovercore.ItemSet(discover.item_field)
    page = paging.first_page(pagination)
    pager = None

    def send(prepared):
        return run.send(prepared, "discover_url")

    while True:
        built = []

        def build(context, page=page):
            built[:] = [core.build_request(request, run.earliest, run.latest, page, context)]
            return built[0]

        progress.page += 1
        response = auth_core.send_with_auth(run.session, build, send)
        prepared = built[0]
        if progress.paginating and pager is None:
            pager = paging.Pager(pagination, prepared.url, _first_pairs(prepared, request),
                                 url_setting="discover_url", prefix="discover_")
        value = discovercore.parse_response(response.body, response.content_type, fmt)
        headers = response.headers
        response = None
        records = discovercore.records_of(value, discover.data_field, fmt)
        items.add(records)
        if pager is None:
            items.check(False)
            break
        step = pager.advance(prepared.url, value if isinstance(value, dict) else None, headers,
                             len(records))
        more = not isinstance(step, paging.Stop)
        items.check(more)
        value = headers = records = None
        if not more:
            if step.warning:
                log.warning("collector %s: discover: %s", name, step.reason)
            break
        page = step
    return items.items, items.skipped


def _count_text(count, noun):
    return "%d %s%s" % (count, noun, "" if count == 1 else "s")


# The failed items listed one by one; a run of many failures says so once more.
MAX_LISTED_FAILURES = 50


def _collect_items(run, settings, pagination, discover, items, started, clock=time.monotonic):
    """One collect task per discovered item, one after another. Returns
    ``(failed, total, records, pages)``: every task succeeded when ``failed`` is 0."""
    name, progress = run.name, run.progress
    total = len(items)
    removals = discover.removals
    failed = records = pages = 0
    method = "GET"
    for number, item in enumerate(items, 1):
        label = discovercore.item_label(item, number, total)
        try:
            missing = discovercore.missing_fields(item, list(discover.uses))
            if missing:
                raise core.SettingError(discover.uses[missing[0]],
                                        "uses ${%s}, which this discovered item does not have"
                                        % missing[0])
            extra = discovercore.extra_fields(item, removals)
            add = (lambda record, extra=extra: discovercore.merge_fields(record, extra)) if extra else None
            count, used, method = _collect_unit(run, settings, pagination,
                                                discovercore.item_context(item), add)
            records += count
            pages += used
        except (_Fatal, auth_core.AuthError, _StateFailure):
            raise
        except Exception as exc:  # noqa: BLE001 - one item failing is logged, not fatal
            failed += 1
            if failed <= MAX_LISTED_FAILURES:
                where = ("failed on page %d" % progress.page
                         if progress.paginating and progress.page else "failed")
                log.error("collector %s: %s: %s: %s", name, label, where, core.describe_error(exc))
    done = total - failed
    if failed:
        log.error("collector %s: %d of %d discovered items collected, %d failed; %s; the time "
                  "range was not moved, so the next run covers it again for every item%s",
                  name, done, total, failed,
                  _count_text(records, "record") + _state_text(run, True),
                  "; the first %d failures are listed above" % MAX_LISTED_FAILURES
                  if failed > MAX_LISTED_FAILURES else "")
        return failed, total, records, pages
    extra_pages = ", %d pages" % pages if pagination.type != "none" else ""
    log.info("collector %s: %s %s from %s%s%s%s in %.1f s", name, method, _count_text(records, "record"),
             _count_text(total, "discovered item"), extra_pages, _retry_text(run.retried),
             _state_text(run, True), clock() - started)
    return 0, total, records, pages


def collect(stanza, params, checkpoint_dir, writer, opener=None, now=None, flush=None,
            read_secret=None, clock=time.monotonic, wall=time.time, stop=None, open_store=None,
            read_account=None, write_secret=None):
    """One run of one collector. Returns True when it succeeded.

    The collector's ``account`` is resolved first, before any request:
    ``read_account(name)`` returns the account's settings or None, and
    ``read_secret(name)`` a secret of that account or None (called only when the
    run needs one). ``write_secret(name, value)`` saves a rotated refresh token (called
    only by an OAuth account with Rotate refresh token on).

    Never raises: the SDK would write ``str(exception)`` (and a traceback) to
    splunkd.log, and an exception's text can hold the URL.

    Events are written and flushed page by page. A failure part-way keeps the
    pages already indexed and does not move the range, so the next run covers
    it again: a window may be repeated but is never lost.

    With a discover type the run first works out a list of items, then collects
    once per item, one after another. The range moves only when discover and
    every item succeeded.

    Every request is retried as the retry settings say, inside the run's time
    budget. ``clock``, ``wall`` and ``stop`` (what waits, and says when Splunk
    asked the input to stop) are injectable for tests.

    With ``state_tracking`` the run reads its saved state before sending a
    request and writes what it indexed when it ends (also after a failure part
    way), through ``open_store()``. A state that cannot be read or written
    fails the run and leaves the time range where it was.
    """
    name = core.display_name(stanza)
    stop = STOP if stop is None else stop
    started = clock()
    retried = [0]
    progress = _Progress()
    tracking = None
    redactor.clear()

    def record(ok, records=None, pages=None, message=""):
        """Leave the last-run record the Inputs page shows. The message goes
        through the redactor first (it holds the secrets of this run). A record
        that cannot be written is a warning: it never changes the run's result."""
        try:
            write_last_run(os.path.join(checkpoint_dir, core.status_name(stanza)), wall(), ok,
                           records, pages, redactor.redact(message))
        except (OSError, ValueError):
            log.warning("collector %s: the last-run record could not be written; the Inputs page "
                        "will not show this run", name)

    try:
        account = core.parse_account_setting(params)
        auth = resolve_account(account, read_account)
        settings = core.parse_settings(params, item_fields=discovercore.discover_type(params) != "none",
                                       authentication=auth.type, has_account=bool(account))
        pagination = paging.parse_pagination(params)
        auth_core.check_against_collector(auth, settings)
        discover = discovercore.parse_discover(params, settings, auth)
        timeout = settings.timeout
        policy = retry.parse_retry(params)
        state_settings = statecore.parse_state(params)
        if state_settings.enabled:
            tracking = _Tracking(stanza, name, state_settings, open_store, wall)
        budget = retry.run_budget(settings.interval)
        deadline = started + budget

        def on_retry(setting, exc, kind, number, of, seconds):
            # The request is named by its setting, never its URL.
            log.info("collector %s: the %s request %s; retry %d of %d in %.1f s",
                     name, setting, retry.cause_text(exc, kind), number, of, seconds)

        # The session that signs, once it exists (an HMAC account); see ``attempt``.
        signer = []

        def send(prepared, setting="collect_url", cap=core.MAX_RESPONSE_BYTES, error_cap=0):
            def attempt():
                # Signed here, not once per page: every retry of this request is a new
                # attempt, and a stale timestamp or a repeated nonce is what a signed API
                # refuses. Only the collector's own requests are signed (not a token request).
                request = (signer[0](prepared) if signer and setting in SIGNED_SETTINGS
                           else prepared)
                # A stop request raises only while a request is on the wire, so
                # a page being written is always finished.
                stop.in_flight = True
                began = clock()
                try:
                    response = http.fetch(request, timeout, opener, cap=cap, setting=setting,
                                          error_cap=error_cap)
                    # The setting's name, never the URL, a header or a value.
                    log.debug("collector %s: the %s request answered HTTP %d, %d bytes in %.1f s",
                              name, setting, response.status, len(response.body or b""),
                              clock() - began)
                    return response
                finally:
                    stop.in_flight = False

            response, used = retry.send_with_retries(
                attempt, policy, setting, timeout, deadline, budget, clock, wall, stop, on_retry)
            retried[0] += used
            return response

        def unreadable(_name):
            raise auth_core.SecretStoreError(0)

        # Before the first request of any kind, so a store that cannot be read
        # costs nothing but this run (a collector with discover reads per item).
        unit = tracking.begin() if tracking and discover.type == "none" else None
        def say(level, text):
            # What a run says about its token: the session knows no collector name.
            log.log(level, "collector %s: %s", name, text)

        session = auth_core.AuthSession(auth, account, read_secret or unreadable, send, redactor,
                                        clock=clock, wall=wall, write_secret=write_secret,
                                        report=say)
        session.start()
        signer.append(session.sign)
        path = os.path.join(checkpoint_dir, core.checkpoint_name(stanza))
        now = int(time.time()) if now is None else int(now)
        previous = read_state(path)
        if previous is not None and not core.usable_previous(previous, now):
            log.warning("collector %s: the saved time range is not usable; "
                        "covering one interval instead", name)
            previous = None
        earliest, latest = core.time_range(previous, now, settings.interval)
        run = _Run(stanza, name, writer, flush, session, send, earliest, latest, retried, tracking)
        run.progress = progress

        if discover.type == "none":
            progress.stage = "collect"
            count, pages, method = _collect_unit(run, settings, pagination, unit=unit)
            save_state(path, latest)
            extra = ", %d page%s" % (pages, "" if pages == 1 else "s") if progress.paginating else ""
            log.info("collector %s: %s %d records%s%s%s in %.1f s", name, method,
                     count, extra, _retry_text(retried), _state_text(run), clock() - started)
            record(True, count, pages if progress.paginating else None)
            return True

        progress.stage = "discover"
        items, skipped = _discover_items(run, discover, name)
        if skipped:
            log.warning("collector %s: %d discovered record%s had no usable item and %s skipped; "
                        "check discover_data_field and discover_item_field", name, skipped,
                        "" if skipped == 1 else "s", "was" if skipped == 1 else "were")
        if not items:
            save_state(path, latest)
            log.info("collector %s: discover found no items; nothing to collect", name)
            record(True, 0)
            return True
        progress.stage = "collect"
        failed, total, records, pages = _collect_items(run, settings, pagination, discover, items,
                                                       started, clock)
        if failed:
            record(False, records, None, "%d of %d discovered items failed; the first failures "
                   "are in restcollector.log" % (failed, total))
            return False
        save_state(path, latest)
        record(True, records, pages if pagination.type != "none" else None)
        return True
    except retry.Stopped:
        log.warning("collector %s: stopped: Splunk asked the input to stop; the time range was "
                    "not moved", name)
        record(False, message="stopped: Splunk asked the input to stop; the time range was not moved")
        return False
    except _StateFailure as failure:
        log.error("collector %s: failed: %s", name, failure)
        record(False, message=str(failure))
        return False
    except _Fatal as fatal:
        log.error("collector %s: failed: %s", name, core.describe_error(fatal.cause))
        record(False, message=core.describe_error(fatal.cause))
        return False
    except Exception as exc:  # noqa: BLE001 - every failure is logged, none escapes
        where = "failed on page %d" % progress.page if progress.paginating and progress.page else "failed"
        if progress.stage == "discover":
            where = "discover " + where
        log.error("collector %s: %s: %s", name, where, core.describe_error(exc))
        # Said as the page shows it ("Failed: page 2: ..."), from the same text as the log line.
        place = ("page %d: " % progress.page if progress.paginating and progress.page else "")
        if progress.stage == "discover":
            place = "discover " + place if place else "discover: "
        record(False, message=place + core.describe_error(exc))
        return False
    finally:
        stop.in_flight = False
        if tracking:
            tracking.log_skipped()
        redactor.clear()


def validation_account(account, metadata):
    """``(auth, known)`` for saving a collector: the account's settings, read
    with the session the validation was given. A name that does not exist is
    refused. When the session cannot read the accounts at all, the checks that
    need the account's type are dropped (``known`` False: every placeholder is
    allowed) and the run makes them; saying so in the log."""
    if not account:
        return auth_core.NO_AUTH, True
    try:
        reader = accounts.make_account_reader(metadata.get("server_uri"), metadata.get("session_key"))
        raw = reader(account)
    except auth_core.AccountStoreError as exc:
        log.warning("validation could not read the account %s%s; its type was not checked, "
                    "and each run checks it", account, " (HTTP %d)" % exc.status if exc.status else "")
        return auth_core.NO_AUTH._replace(type="login"), False
    if raw is None:
        raise core.SettingError("account", "no account named %s exists; create it first (see the "
                                           "README's Accounts)" % account)
    try:
        return auth_core.parse_account(raw), True
    except core.SettingError as exc:
        raise core.SettingError("account", "the account %s is not valid: %s; change it first"
                                % (account, exc))


class RestCollector(Script):
    def get_scheme(self):
        scheme = Scheme("REST API collector")
        scheme.description = ("Calls an HTTPS URL on a schedule, follows its pages and "
                              "indexes one event per record of the response.")
        scheme.use_external_validation = True
        scheme.use_single_instance = False
        text = Argument.data_type_string
        for name, title, description, required in SCHEME_ARGUMENTS + _RETRY_ARGUMENTS + _STATE_ARGUMENTS + discover_arguments():
            scheme.add_argument(Argument(name, title=title, description=description,
                                         data_type=text, required_on_create=required,
                                         required_on_edit=False))
        return scheme

    def validate_input(self, definition):
        setup_logging()
        try:
            parameters = definition.parameters
            account = core.parse_account_setting(parameters)
            auth, known = validation_account(account, definition.metadata)
            settings = core.parse_settings(
                parameters, item_fields=discovercore.discover_type(parameters) != "none",
                authentication=auth.type, has_account=bool(account))
            paging.parse_pagination(parameters)
            if known:
                auth_core.check_against_collector(auth, settings)
            discovercore.parse_discover(parameters, settings, auth if known else None)
            retry.parse_retry(parameters)
            statecore.parse_state(parameters)
        except core.SettingError as exc:
            # Named like every other line, so the log says which collector it was.
            log.error("collector %s: validation refused it: %s",
                      core.display_name(definition.metadata.get("name") or ""), exc)
            # splunkd shows this text to the person saving the input.
            raise ValueError(str(exc))

    def stream_events(self, inputs, ew):
        setup_logging()
        checkpoint_dir = inputs.metadata.get("checkpoint_dir") or os.path.join(
            os.environ.get("SPLUNK_HOME", ""), "var", "lib", "splunk", "modinputs", "restcollector")
        readers = {}
        account_reader = []

        def read_account(name):
            # Built on first use, so a collector with no account never calls
            # splunkd; one reader (and so one connection) for every collector.
            if not account_reader:
                account_reader.append(accounts.make_account_reader(
                    inputs.metadata.get("server_uri"), inputs.metadata.get("session_key")))
            return account_reader[0](name)

        def secret_reader(account):
            # The secrets of one account: each reader is bound to its realm,
            # so a collector reads no other account's secret.
            def read_secret(name):
                if account not in readers:
                    readers[account] = secrets.make_reader(
                        inputs.metadata.get("server_uri"), inputs.metadata.get("session_key"),
                        account)
                return readers[account](name)
            return read_secret

        writers = {}

        def secret_writer(account):
            # Built on first use: only a rotation that finds a new token calls it.
            def write_secret(name, value):
                if account not in writers:
                    writers[account] = secrets.make_writer(
                        inputs.metadata.get("server_uri"), inputs.metadata.get("session_key"),
                        account)
                return writers[account](name, value)
            return write_secret

        store = []

        def open_store():
            # Built on first use, like the secret reader: a collector that
            # keeps no state never calls the KV store.
            if not store:
                store.append(state_store.make_store(inputs.metadata.get("server_uri"),
                                                    inputs.metadata.get("session_key")))
            return store[0]

        # The saved log level, read once for every collector of this run.
        apply_log_level(lambda: settings_store.make_level_reader(
            inputs.metadata.get("server_uri"), inputs.metadata.get("session_key"))())

        # Splunk stops an input with SIGTERM. Without a handler the process
        # would die mid-page; with one, a wait ends at once, a request on the
        # wire is abandoned, and the page being written is finished.
        STOP.clear()
        previous = None
        if hasattr(signal, "SIGTERM"):
            try:
                previous = signal.signal(signal.SIGTERM, STOP.handler)
            except ValueError:
                # Not the main thread: signals cannot be handled here.
                previous = None
        try:
            for stanza, params in inputs.inputs.items():
                if STOP.requested:
                    break
                account = (params.get("account") or "").strip() if isinstance(params.get("account"), str) else ""
                collect(stanza, params, checkpoint_dir, ew, read_secret=secret_reader(account),
                        read_account=read_account, open_store=open_store,
                        write_secret=secret_writer(account))
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    sys.exit(RestCollector().run(sys.argv))
