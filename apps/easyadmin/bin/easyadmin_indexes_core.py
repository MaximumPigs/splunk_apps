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

"""Pure logic for Easy Admin index management.

Nothing here imports from Splunk, so all of it is unit tested without a Splunk
install. Everything that talks to splunkd goes through a *gateway* object the
caller supplies (see easyadmin_indexes_rest.IndexesGateway); tests pass a fake one.

A gateway provides:

    list_indexes()          -> [{"name": str, "content": dict, "acl": dict}, ...]
    get_index(name)         -> {"name": str, "content": dict, "acl": dict}
    update_index(app, name, {field: "value"})
    current_context()       -> {"username": str, "capabilities": [...], "roles": [...]}

and raises GatewayError when splunkd refuses a call.

What splunkd does with each setting was observed on 10.6.1 (item 199, on the index splk_test,
put back afterwards):

* All six editable settings apply at once: the write is answered 200, the next read shows the
  new value and ``/services/messages/restart_required`` stays absent.
* A write must go to the app that defines the index (``acl.app`` of its entry): the plain
  ``/services/data/indexes/<name>`` path answered 404 "The sourceApp=... doesn't equal
  callerApp=search". The app is read from splunkd at save time and never taken from the page.
* ``maxDataSize`` takes ``auto``, ``auto_high_volume`` or a whole number from 1 to 1048576 (splunkd's
  own message names exactly those). ``maxHotBuckets`` takes ``auto`` or a whole number above 0.
  The other four take a whole number, and splunkd refused a negative one and text.
  4294967296000 was accepted for the retention and the total size, so there is no 32-bit cap.
* 0 for the retention and the total size was NOT tried (it could have frozen the test data), so it
  is refused here: stricter than splunkd may be, and allowing it later is a one-line change.
* REST types: the sizes and counts are ints, ``currentDBSizeMB`` is a string, ``maxDataSize`` and
  ``maxHotBuckets`` are strings, ``isInternal`` and ``disabled`` are booleans, ``minTime`` and
  ``maxTime`` are "2026-12-15T14:31:39+0000" or "" for an index with no events.

Must remain valid on Python 3.9 as well as 3.13: no match statements, no
"X | Y" annotations.
"""

import json
import logging
import re
import time
from collections import OrderedDict
from datetime import datetime

import easyadmin_core as core
from easyadmin_core import (  # noqa: F401  (re-exported: the REST script and tests use them)
    EasyAdminError, GatewayError, MAX_VALUE_LENGTH, as_list, as_text, error_payload,
    extract_changes)

logger = logging.getLogger("easyadmin")

# Holding this lets a user edit indexes. splunkd checks it on every write, so the page only uses
# it to draw itself read-only.
EDIT_CAPABILITY = "indexes_edit"

# One submit carries the whole page's pending edits; see easyadmin_core.
MAX_CHANGES = core.MAX_CHANGES

MAX_WHOLE_NUMBER = core.MAX_WHOLE_NUMBER
# splunkd's own ceiling for a bucket size, in MB (observed).
MAX_BUCKET_MB = 1048576

# The editable settings, in the order the table shows them. ``kind`` is "int" (a whole number from
# ``minimum`` to ``maximum``) or "int_or_word" (the same, or one of ``words``).
FIELDS = (
    {"name": "frozenTimePeriodInSecs", "label": "Retention (seconds)", "kind": "int",
     "minimum": 1, "maximum": MAX_WHOLE_NUMBER, "words": ()},
    {"name": "maxTotalDataSizeMB", "label": "Max total size (MB)", "kind": "int",
     "minimum": 1, "maximum": MAX_WHOLE_NUMBER, "words": ()},
    {"name": "homePath.maxDataSizeMB", "label": "Max home size (MB)", "kind": "int",
     "minimum": 0, "maximum": MAX_WHOLE_NUMBER, "words": ()},
    {"name": "coldPath.maxDataSizeMB", "label": "Max cold size (MB)", "kind": "int",
     "minimum": 0, "maximum": MAX_WHOLE_NUMBER, "words": ()},
    {"name": "maxDataSize", "label": "Max bucket size", "kind": "int_or_word",
     "minimum": 1, "maximum": MAX_BUCKET_MB, "words": ("auto", "auto_high_volume")},
    {"name": "maxHotBuckets", "label": "Max hot buckets", "kind": "int_or_word",
     "minimum": 1, "maximum": MAX_WHOLE_NUMBER, "words": ("auto",)},
)
FIELD_BY_NAME = OrderedDict((f["name"], f) for f in FIELDS)

# Digits only, ASCII only (str.isdigit accepts other scripts), and \Z not $ so a trailing newline
# is not let through (knowledge/lessons/security-secret-name-match-anchored.md).
_DIGITS_RE = re.compile(r"^[0-9]+\Z")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# The app is written into a log line unquoted and into a URL path (quoted): a name splunkd could
# not have given an app is refused rather than escaped.
_APP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,99}\Z")

_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S%z"
# 31 Dec 9999: the latest time a JavaScript Date can show.
_TIME_MAX = 253402300799


def field_problem(field, text):
    """Why ``text`` is not a value splunkd takes for ``field`` (a record of FIELDS), or ''."""
    if _DIGITS_RE.match(text):
        number = int(text)
        if number > field["maximum"]:
            return "is too large (at most %s)" % format(field["maximum"], ",")
        if number < field["minimum"]:
            return "must be at least %d" % field["minimum"]
        return ""
    if text in field["words"]:
        return ""
    if text.startswith("-") and _DIGITS_RE.match(text[1:]):
        return "cannot be negative"
    if field["words"]:
        words = ", ".join(field["words"])
        return "must be a whole number from %d to %s, or %s" % (
            field["minimum"], format(field["maximum"], ","), words)
    return "must be a whole number from %d to %s" % (field["minimum"], format(field["maximum"], ","))


def canonical(field, text):
    """The text splunkd reports for a valid value: leading zeros dropped, words as they are."""
    return str(int(text)) if _DIGITS_RE.match(text) else text


def _setting_text(value):
    """A setting as the text the page shows: splunkd sends ints and strings by setting."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    text = str(value).strip()
    return str(int(text)) if _DIGITS_RE.match(text) else text


def _whole(value):
    """An int, or None when absent or not a whole number (splunkd sends strings and ints)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        return int(value) if value.is_integer() and 0 <= value < 10 ** 15 else None
    text = str(value).strip()
    return int(text) if _DIGITS_RE.match(text) and len(text) <= 15 else None


def _event_time(value):
    """Epoch seconds of a minTime / maxTime text, or None for an empty or malformed one."""
    text = as_text(value).strip()
    if not text:
        return None
    try:
        epoch = int(datetime.strptime(text, _TIME_FORMAT).timestamp())
    except ValueError:
        return None
    return epoch if 0 < epoch <= _TIME_MAX else None


def _can_write(entry):
    """True only when splunkd says the caller may write this index: absent means no."""
    acl = entry.get("acl") or {}
    return core._is_true(acl.get("can_write")) if "can_write" in acl else False


def read_only_reason(entry, can_edit):
    """Why an index cannot be edited here, or None."""
    if not can_edit:
        return ("Your roles do not have the %s capability." % EDIT_CAPABILITY)
    if not _can_write(entry):
        return "Splunk does not let your account change this index."
    return None


def _index_row(entry, can_edit):
    content = entry.get("content") or {}
    acl = entry.get("acl") or {}
    name = entry["name"]
    reason = read_only_reason(entry, can_edit)
    datatype = as_text(content.get("datatype")).strip().lower()
    return {
        "name": name,
        "app": as_text(acl.get("app")),
        "datatype": "metric" if datatype == "metric" else "event",
        "internal": name.startswith("_") or core._is_true(content.get("isInternal")),
        "disabled": core._is_true(content.get("disabled")),
        "editable": reason is None,
        "reason": reason,
        "size_mb": _whole(content.get("currentDBSizeMB")),
        "events": _whole(content.get("totalEventCount")),
        "earliest": _event_time(content.get("minTime")),
        "latest": _event_time(content.get("maxTime")),
        "home_path": as_text(content.get("homePath")),
        "cold_path": as_text(content.get("coldPath")),
        "values": OrderedDict((f["name"], _setting_text(content.get(f["name"]))) for f in FIELDS),
    }


def build_model(entries, context, now=None):
    """Shape the index entries into the payload the page renders."""
    context = context or {}
    can_edit = EDIT_CAPABILITY in as_list(context.get("capabilities"))
    named = sorted((e for e in entries if e.get("name")), key=lambda e: e["name"].lower())
    return {
        "can_edit": can_edit,
        "user_name": as_text(context.get("username")),
        "server_time": int(time.time() if now is None else now),
        "fields": [dict(f, words=list(f["words"])) for f in FIELDS],
        "indexes": [_index_row(e, can_edit) for e in named],
    }


def read_model(gateway):
    return build_model(gateway.list_indexes(), gateway.current_context())


# ------------------------------------------------------------------ changes

def parse_changes(raw, known_indexes):
    """Validate a submitted change list and group it by index.

    Each change is ``{"index", "field", "value", "previous"}``, ``previous`` being the value the
    page showed when it loaded. Returns ``OrderedDict(index -> OrderedDict(field -> (value,
    previous)))`` in first-seen order. Raises EasyAdminError on anything malformed, so a bad
    payload changes nothing at all.
    """
    if not isinstance(raw, list):
        raise EasyAdminError("'changes' must be a list.")
    if not raw:
        raise EasyAdminError("No changes were submitted.")
    if len(raw) > MAX_CHANGES:
        raise EasyAdminError("Too many changes in one submit (%d, limit %d)."
                             % (len(raw), MAX_CHANGES))
    known = set(known_indexes)
    plan = OrderedDict()
    for position, change in enumerate(raw, 1):
        if not isinstance(change, dict):
            raise EasyAdminError("Change %d is not an object." % position)
        index = core._clean_string(change.get("index"), "index", position)
        # An allow-list: only an index splunkd listed for this caller. It also keeps a path that
        # climbs, or a line break, out of the URL and the audit log.
        if index not in known:
            raise EasyAdminError("Change %d: there is no index called %s that you can see."
                                 % (position, json.dumps(index)[:120]))
        name = change.get("field")
        if not isinstance(name, str) or name not in FIELD_BY_NAME:
            raise EasyAdminError("Change %d: %s is not an index setting this app edits."
                                 % (position, json.dumps(name)[:120]))
        field = FIELD_BY_NAME[name]
        label = "%s for index %s" % (field["label"].split(" (")[0].lower(), index)
        value = core._clean_string(change.get("value"), label, position)
        if CONTROL_RE.search(value):
            raise EasyAdminError("Change %d: %s contains a control character." % (position, label))
        problem = field_problem(field, value)
        if problem:
            raise EasyAdminError("Change %d: %s %s." % (position, label, problem))
        previous = change.get("previous")
        if not isinstance(previous, str) or len(previous) > MAX_VALUE_LENGTH:
            raise EasyAdminError("Change %d: previous must be the value the page loaded." % position)
        per_index = plan.setdefault(index, OrderedDict())
        if name in per_index:
            raise EasyAdminError("Change %d sets %s on index %s twice." % (position, name, index))
        per_index[name] = (canonical(field, value), previous)
    return plan


def _audit_changed(changed):
    return json.dumps(OrderedDict((f, [old, new]) for f, (old, new) in changed.items()),
                      sort_keys=True)


def _refuse(caller, index, app, reason):
    # The index name goes in through json.dumps, so a quote or backslash in it cannot end the
    # quoted name early or forge a second key in the line.
    # The reason can be splunkd's own text and the app comes from splunkd: neither may break the
    # line, or a second line could pose as another change.
    logger.warning("user=%s action=edit_index app=%s name=%s refused: %s",
                   caller, CONTROL_RE.sub(" ", app) if _APP_RE.match(app or "") else "unknown",
                   json.dumps(index), CONTROL_RE.sub(" ", reason))
    return {"index": index, "status": "error", "message": reason}


def _submit_one(gateway, index, settings, caller):
    """Apply one index's changes; returns the result dict."""
    app = ""
    try:
        entry = gateway.get_index(index)
        content = entry.get("content") or {}
        app = as_text((entry.get("acl") or {}).get("app"))
        # Read again here: a page that says "editable" is not trusted.
        if not _can_write(entry):
            return _refuse(caller, index, app, "Splunk does not let your account change this index.")
        if not _APP_RE.match(app):
            return _refuse(caller, index, "", "Splunk did not say which app defines index %s, "
                           "so it cannot be saved." % index)
        # A value someone else already set to what was asked for is not a conflict: it is unchanged.
        conflicts = [f for f, (new, previous) in settings.items()
                     if _setting_text(content.get(f)) not in (previous, new)]
        if conflicts:
            return _refuse(caller, index, app, "Changed elsewhere since the page loaded: %s. "
                           "Reload and try again." % ", ".join(conflicts))
        changed = OrderedDict((f, (_setting_text(content.get(f)), new))
                              for f, (new, _previous) in settings.items()
                              if _setting_text(content.get(f)) != new)
        if not changed:
            return {"index": index, "status": "unchanged",
                    "message": "Index already matched the requested state."}
        postargs = OrderedDict((f, new) for f, (_old, new) in changed.items())
        try:
            gateway.update_index(app, index, postargs)
        except GatewayError as error:
            return _refuse(caller, index, app, str(error))
        # Written as soon as the write has gone through, before the read-back, so a failed
        # read-back cannot leave a change unrecorded. Index settings are not personal data, so the
        # old and new values are logged.
        logger.info("user=%s action=edit_index app=%s name=%s changed=%s",
                    caller, app, json.dumps(index), _audit_changed(changed))
        try:
            after = gateway.get_index(index).get("content") or {}
        except GatewayError as error:
            # The write went through: reporting it as refused would tell the person their change
            # was not made, and a "refused" line would add a Not applied row to Recent changes
            # beside the Applied one. The note is kept out of the audit shape on purpose.
            logger.warning("Index %s was saved by %s but could not be read back: %s",
                           json.dumps(index), caller, CONTROL_RE.sub(" ", str(error)))
            return {"index": index, "status": "updated", "message":
                    "Saved, but Splunk could not be asked for the new value to check it (%s). "
                    "Reload to see what Splunk holds." % error}
        wrong = [f for f, (_old, new) in changed.items() if _setting_text(after.get(f)) != new]
        if wrong:
            logger.warning("user=%s action=edit_index app=%s name=%s refused: not applied as written: %s",
                           caller, app, json.dumps(index), ", ".join(wrong))
            return {"index": index, "status": "error", "message":
                    "Splunk did not apply %s as written." % ", ".join(wrong)}
    except GatewayError as error:
        return _refuse(caller, index, app, str(error))
    return {"index": index, "status": "updated", "message": ""}


def submit_changes(gateway, raw_changes, user="unknown"):
    """Apply a validated change list, one write per index.

    Each index is re-read just before its write, and a change carries the value the page loaded:
    it is refused for that index if the value has changed since. splunkd has no transaction
    across indexes, so every index is attempted and reported on its own.
    """
    plan = parse_changes(raw_changes, [e["name"] for e in gateway.list_indexes()])
    results = [_submit_one(gateway, index, settings, user) for index, settings in plan.items()]
    return {
        "results": results,
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "unchanged": sum(1 for r in results if r["status"] == "unchanged"),
        "failed": sum(1 for r in results if r["status"] == "error"),
    }


def handle_request(method, body, gateway, user="unknown"):
    """Route one REST call. Returns ``(http_status, json_serialisable_payload)``."""
    method = (method or "").upper()
    try:
        if method == "GET":
            return 200, read_model(gateway)
        if method == "POST":
            # Before anything is read or parsed: any signed-in user can reach this endpoint.
            core.check_request_size(body, user=user, page="indexes")
            return 200, submit_changes(gateway, extract_changes(body), user=user)
        return 405, error_payload("Method %s is not supported." % method)
    except EasyAdminError as error:
        return error.status, error_payload(str(error))
    except GatewayError as error:
        return error.status, error_payload(str(error))
