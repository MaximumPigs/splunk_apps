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

"""Saved state between runs: settings, update and merge rules, the stored
record, and the validation behind the REST endpoint.

No splunklib import, so it is unit tested without Splunk. The KV store calls
are in restcollector_state (the SDK adapter), the endpoint's script is
restcollector_state_rest.

What is kept, per collector (and per discovered item): a small map of
``key -> text or number``. It is stored as JSON *text* in one field, so the KV
store never coerces a value's type. A value is never logged.

Must remain valid on Python 3.9 as well as 3.13.
"""

import hashlib
import json
import math
import re
from collections import namedtuple

import restcollector_core as core
import restcollector_schema as schema
import restcollector_template_core as template

DEFAULT_UPDATE = schema.default("state_update_expression")
DEFAULT_MERGE = schema.default("state_merge_expression")
RULES = ("greatest", "least", "latest_written")
DEFAULT_RULE = "latest_written"
# The rules that keep an extreme, and which value an API has to list first for such a key to be
# safe to save when a collect fails part-way (see Observer.held_back).
LISTED_FIRST = {"greatest": "smallest", "least": "largest"}
TIME_PATH = "_time"
STANZA_PREFIX = "restcollector://"

MAX_KEYS = 24
MAX_VALUE_CHARS = 2048
MAX_RECORD_BYTES = 64 * 1024
MAX_PATH_CHARS = 1024
MAX_INTEGER = 10 ** 18
MAX_REQUEST_BYTES = 128 * 1024
MAX_COLLECTOR_CHARS = 1024
PAGE_SIZE = 100

# What the template language accepts after ``state.``; a name starting with __
# is refused there, and a digit first would read as a list position.
KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}\Z")

StateSettings = namedtuple("StateSettings", ["enabled", "updates", "rules"])
NOT_TRACKED = StateSettings(False, (), {})


class StateStoreError(Exception):
    """The KV store did not do what was asked. ``status`` is the HTTP status
    (0 when there was none); the text never holds a path, key or value."""

    def __init__(self, status=0):
        Exception.__init__(self, "the KV store answered HTTP %d" % status if status
                           else "the KV store could not be reached or answered unreadably")
        self.status = status


class StateTooLarge(Exception):
    """Merging the run's values would put a record over its limits."""


# ----------------------------------------------------------------- settings

def _key_ok(key):
    return bool(KEY_PATTERN.match(key)) and not key.startswith("__")


def _pairs(text, setting, what):
    """``a=b, c=d`` as ``[(a, b), ...]``; every refusal names the setting."""
    pairs = []
    for number, part in enumerate(text.split(","), 1):
        part = part.strip()
        if not part:
            raise core.SettingError(setting, "entry %d is empty; write %s, separated by commas"
                                    % (number, what))
        key, equals, value = part.partition("=")
        key, value = key.strip(), value.strip()
        if not equals or not value or not key:
            raise core.SettingError(setting, "entry %d must be %s" % (number, what))
        if not _key_ok(key):
            raise core.SettingError(
                setting, "entry %d: the key must be 1 to 64 letters, digits, _ or -, starting with "
                         "a letter or _ and not with __" % number)
        if any(pair[0] == key for pair in pairs):
            raise core.SettingError(setting, "the key %s is given twice" % key)
        pairs.append((key, value))
    if len(pairs) > MAX_KEYS:
        raise core.SettingError(setting, "holds %d keys, more than the %d a collector can keep"
                                % (len(pairs), MAX_KEYS))
    return pairs


def _check_path(path, setting, key):
    if len(path) > MAX_PATH_CHARS:
        raise core.SettingError(setting, "%s: the path is longer than %d characters"
                                % (key, MAX_PATH_CHARS))
    if any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise core.SettingError(setting, "%s: the path holds a control character" % key)
    if any(not part.strip() or part != part.strip() for part in path.split(".")):
        raise core.SettingError(setting, "%s: the path must be names separated by single dots, "
                                         "with no empty part or space around one" % key)
    if "=" in path:
        raise core.SettingError(setting, "%s: the path must not contain =" % key)


def parse_state(raw):
    """The state settings of one collector, or ``NOT_TRACKED``.

    Raises ``core.SettingError`` naming the setting. The two expressions are
    checked even with ``state_tracking`` off only when they are set, so a
    form switched off keeps what the admin typed without being refused.
    """
    enabled = core.parse_flag(raw, "state_tracking", False)
    update_text = core._text(raw, "state_update_expression")
    merge_text = core._text(raw, "state_merge_expression")
    if not enabled and not update_text and not merge_text:
        return NOT_TRACKED
    updates = _pairs(update_text or DEFAULT_UPDATE, "state_update_expression",
                     "key=path (for example cursor=data.next)")
    for key, path in updates:
        if path != TIME_PATH:
            _check_path(path, "state_update_expression", key)
    rules = {}
    # The default rule applies only while the default key is one of the keys kept.
    default_merge = DEFAULT_MERGE if any(key == "latestTime" for key, _ in updates) else ""
    for key, rule in (_pairs(merge_text or default_merge, "state_merge_expression",
                             "key=rule (greatest, least or latest_written)")
                      if (merge_text or default_merge) else ()):
        if rule not in RULES:
            raise core.SettingError("state_merge_expression",
                                    "%s: the rule must be one of %s" % (key, ", ".join(RULES)))
        if key not in {k for k, _ in updates}:
            raise core.SettingError("state_merge_expression",
                                    "%s is not a key of state_update_expression" % key)
        rules[key] = rule
    return StateSettings(enabled, tuple(updates), rules)


def state_keys(raw):
    """``(tracking, keys, problem)`` for a collector's state settings (a dict of text).

    ``keys`` is the sorted list of keys its update expression keeps; ``problem`` is the
    text of the setting error when the settings are not valid (then tracking is False
    and there are no keys). The text names the setting and never a value.
    """
    try:
        parsed = parse_state(raw if isinstance(raw, dict) else {})
    except core.SettingError as error:
        return False, [], str(error)
    return parsed.enabled, sorted(key for key, _ in parsed.updates) if parsed.enabled else [], None


# ------------------------------------------------------------------- values

def _encodable(text):
    """False for text holding a lone surrogate: JSON accepts ``"\\ud800"``, but
    UTF-8 cannot carry it, so the record could never be measured or written."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def valid_value(value):
    """True for what state may hold: text of at most 2048 characters with no
    control character but tab and no lone surrogate, or a finite number (not a
    boolean)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return (len(value) <= MAX_VALUE_CHARS
                and not any((ord(c) < 32 and c != "\t") or ord(c) == 127 for c in value)
                and _encodable(value))
    if isinstance(value, int):
        return -MAX_INTEGER <= value <= MAX_INTEGER
    if isinstance(value, float):
        return math.isfinite(value) and abs(value) <= MAX_INTEGER
    return False


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def merge_value(rule, old, new):
    """What a key holds after ``new`` meets ``old``. greatest and least compare
    a number with a number and text with text (by code point); a value of the
    other kind replaces the old one."""
    if rule in ("greatest", "least"):
        same = (_number(old) and _number(new)) or (isinstance(old, str) and isinstance(new, str))
        if same:
            return max(old, new) if rule == "greatest" else min(old, new)
    return new


def fits(state):
    """True when a map is within the record's limits."""
    try:
        check_state(state)
    except StateTooLarge:
        return False
    return True


def merge(stored, observed, rules):
    """``stored`` with the run's ``observed`` values merged in by each key's
    rule. Returns ``(merged, changed, dropped)``; neither argument is changed.

    A key whose value would put the record over its limits is left as it was
    and listed in ``dropped``, so the rest are still saved. Refusing the whole
    write would fail the collector on every run, for good: the range would
    not move and the next run would see the same values. That is reachable:
    24 keys of 2048 characters can pass 64 KB once encoded (a quote counts
    twice, a non-ASCII character up to four times), and keys set through the
    endpoint, or kept from an older update expression, add to the run's own.
    """
    merged = dict(stored)
    dropped = []
    for key, value in observed.items():
        candidate = dict(merged)
        if key in merged:
            candidate[key] = merge_value(rules.get(key, DEFAULT_RULE), merged[key], value)
        else:
            candidate[key] = value
        if fits(candidate):
            merged = candidate
        else:
            dropped.append(key)
    return merged, merged != stored, dropped


class Observer(object):
    """What one collect (the collector's, or one discovered item's) saw.

    ``observe`` is called for each record as it is written; ``flush`` when the
    page holding them was handed to Splunk. Only flushed values reach the
    state, so a record that was written but not flushed (the output failed) is
    never remembered as indexed.
    """

    def __init__(self, settings):
        self.updates = settings.updates
        self.rules = settings.rules
        self.working = {}
        self.flushed = {}
        self.skipped = {}
        # What the records showed about their order: the keys whose merged value moved on
        # (``advanced``; ``proven`` is that as of the last flush) and, in ``unordered``, how
        # values went against the rule: "number" or "text" (the kind of a value that did),
        # "mixed" (number against text). ``held_back`` and ``out_of_order`` read them for the
        # keys of LISTED_FIRST only.
        self.advanced = set()
        self.proven = set()
        self.unordered = {}

    def observe(self, record, event_time):
        for key, path in self.updates:
            if path == TIME_PATH:
                value = event_time
            else:
                value = template.lookup_path(record, path) if record is not None else None
            if value is None:
                continue  # the record has no such value: nothing to remember
            if not valid_value(value):
                self.skipped[key] = self.skipped.get(key, 0) + 1
                continue
            if key in self.working:
                value = self._merge_in_order(key, self.working[key], value)
            self.working[key] = value

    def _merge_in_order(self, key, old, new):
        """``merge_value`` for the next record's value, noting the order it came in."""
        merged = merge_value(self.rules.get(key, DEFAULT_RULE), old, new)
        if _number(old) != _number(new):
            self.unordered.setdefault(key, set()).add("mixed")
        elif merged != new:
            self.unordered.setdefault(key, set()).add("number" if _number(new) else "text")
        elif merged != old:
            self.advanced.add(key)
        return merged

    def flush(self):
        self.flushed = dict(self.working)
        self.proven = set(self.advanced)

    def _timed(self):
        return {key for key, path in self.updates if path == TIME_PATH}

    def held_back(self):
        """The ``greatest`` and ``least`` keys a collect that failed part-way must not save.

        Such a key holds the furthest value indexed, and the next run may ask only for records
        beyond it. That skips nothing only if the records the failed pages never delivered lie
        beyond it too, which asks for an API that lists the smallest first for ``greatest`` and
        the largest first for ``least``. So the indexed records must have shown that order (one
        record, or equal values, show none), and no record read may have gone against it. A key
        read from ``_time`` is never saved then, so it is not counted here."""
        timed = self._timed()
        return sorted(key for key in self.flushed
                      if key not in timed and self.rules.get(key) in LISTED_FIRST
                      and (key in self.unordered or key not in self.proven))

    def out_of_order(self):
        """``{key: how}`` for the ``greatest`` and ``least`` keys whose values went against
        the rule, whether or not their page was flushed. A key read from ``_time`` holds the
        end of the window and not a value of the records, so it is never one of them."""
        timed = self._timed()
        return {key: how for key, how in self.unordered.items()
                if key not in timed and self.rules.get(key) in LISTED_FIRST}

    def after_failure(self):
        """What may be saved when the collect failed part-way: the flushed values but for the
        keys ``held_back`` names and those read from ``_time``. ``_time`` is the end of the whole
        window, and saving it would make the next run skip what the failed pages never delivered."""
        left_out = self._timed().union(self.held_back())
        return {key: value for key, value in self.flushed.items() if key not in left_out}


def order_note(key, rule, how, items=None):
    """What a test run says of a ``greatest`` or ``least`` key whose values went against the
    rule (``how``, of ``Observer.out_of_order``). ``items`` is the number of discovered items
    that happened in, None without discover. It names the key and the rule, never a value."""
    sentences = []
    if "number" in how or "text" in how:
        sentences.append(
            "the records are not in the order %s needs: the %s value first, over all pages. In "
            "another order, a run that fails part-way or stops at a page limit can make the next "
            "run skip records or collect some again. Ask the API for that order, for example "
            "with a sort parameter." % (rule, LISTED_FIRST[rule]))
    if "text" in how:
        # Ids sent as text go against the rule even from an API that lists them in order, and
        # no sort parameter changes that, so this says what does.
        sentences.append("Text is compared character by character, so the text 10 comes before "
                         "the text 9. For numbers sent as text, name a field that holds a number "
                         "in state_update_expression instead.")
    if "mixed" in how:
        sentences.append(
            "%s values change between number and text, which %s cannot compare, so the saved "
            "value can be the wrong one. In state_update_expression, name a field that is "
            "always a number or always text." % ("Its" if sentences else "its", rule))
    found = "" if items is None else " (%d discovered item%s)" % (items, "" if items == 1 else "s")
    return "State key %s%s: %s" % (key, found, " ".join(sentences))


# ------------------------------------------------------------------- records

def stanza_of(collector):
    return STANZA_PREFIX + collector


def collector_of(stanza):
    return stanza[len(STANZA_PREFIX):] if stanza.startswith(STANZA_PREFIX) else stanza


def record_key(stanza, identity=None):
    """The KV store ``_key``: a hash, so no name or item text becomes a path."""
    text = stanza if identity is None else stanza + "\n" + identity
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _json(value, sort=False):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=sort)


MAX_IDENTITY_CHARS = 512


def _bounded(text):
    """A long identity is replaced by its hash, so a big item neither fills the
    record's ``item`` field nor makes the write fail on every run."""
    if len(text) <= MAX_IDENTITY_CHARS:
        return text
    return "#" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def item_identity(item):
    """The text that names a discovered item. Its ``id`` when it has a plain
    one (so an API item whose other fields change keeps its state), else the
    whole item."""
    if isinstance(item, dict):
        plain = item.get("id")
        if isinstance(plain, (str, int, float, bool)):
            return _bounded(_json(plain))
        return _bounded(_json(item, sort=True))
    return _bounded(_json(item, sort=True))


def encode_state(state):
    return _json(state, sort=True)


def encode_record(stanza, identity, state, now):
    """The KV store document for one record."""
    return {"_key": record_key(stanza, identity), "collector": collector_of(stanza),
            "item": identity or "", "state": encode_state(state), "updated": int(now)}


def decode_state(text):
    """``(state, ok)``: the stored map, or ``({}, False)`` when the text is not
    a map the checks accept (it is then treated as empty, and said so)."""
    try:
        value = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return {}, False
    if not isinstance(value, dict) or len(value) > MAX_KEYS:
        return {}, False
    for key, item in value.items():
        if not _key_ok(key) or not valid_value(item):
            return {}, False
    return value, True


def decode_record(document):
    """``(state, ok)`` for a KV store document, or ``({}, True)`` for none."""
    if document is None:
        return {}, True
    return decode_state(document.get("state"))


def check_state(state):
    """Raise ``StateTooLarge`` when a map is over the limits."""
    if len(state) > MAX_KEYS or len(encode_state(state).encode("utf-8")) > MAX_RECORD_BYTES:
        raise StateTooLarge()


# --------------------------------------------------------------- the endpoint

class RequestError(Exception):
    def __init__(self, status, message):
        Exception.__init__(self, message)
        self.status = status
        self.message = message


def error_payload(message):
    """splunkd's own error shape, so every client reads one."""
    return {"messages": [{"type": "ERROR", "text": message}]}


def query_dict(pairs):
    """A persistent handler's query (a list of [name, value] pairs) as a dict;
    the last value wins."""
    query = {}
    for pair in pairs or []:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            query[pair[0]] = pair[1]
    return query


def _check_collector(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_COLLECTOR_CHARS
            or value in (".", "..") or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or not _encodable(value)):
        # A lone surrogate would otherwise fail in the KV store adapter's URL
        # quoting and be reported as a store failure.
        raise RequestError(400, "collector must be the name of a collector: 1 to %d characters "
                                "and no control character." % MAX_COLLECTOR_CHARS)
    return value


def _check_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RequestError(400, "key must be the 64 character key of a saved state record.")
    return value


def validate_state(state):
    """Check a state map from a request; raises ``RequestError`` naming the
    key but never echoing a value."""
    if not isinstance(state, dict):
        raise RequestError(400, "state must be an object of key and value pairs.")
    if len(state) > MAX_KEYS:
        raise RequestError(400, "state holds %d keys; at most %d are kept." % (len(state), MAX_KEYS))
    for key, value in state.items():
        if not _key_ok(key):
            raise RequestError(400, "A state key must be 1 to 64 letters, digits, _ or -, "
                                    "starting with a letter or _ and not with __.")
        if isinstance(value, str) and not _encodable(value):
            raise RequestError(400, "The value of %s is not valid text (it holds an unpaired "
                                    "surrogate); remove it." % key)
        if not valid_value(value):
            raise RequestError(400, "The value of %s must be text of at most %d characters (no "
                                    "control character) or a finite number." % (key, MAX_VALUE_CHARS))
    try:
        check_state(state)
    except StateTooLarge:
        raise RequestError(400, "state is larger than %d KB." % (MAX_RECORD_BYTES // 1024))
    return state


def parse_request(body):
    """The POST body as a dict, or ``RequestError``."""
    if body is None or body == "":
        raise RequestError(400, "Send a JSON object with action and collector.")
    if isinstance(body, bytes):
        size = len(body)
    else:
        size = len(body.encode("utf-8", "replace")) if isinstance(body, str) else 0
    if size > MAX_REQUEST_BYTES:
        raise RequestError(413, "The request is %d bytes; at most %d are accepted. Send fewer "
                                "keys or shorter values." % (size, MAX_REQUEST_BYTES))
    try:
        data = json.loads(body) if isinstance(body, (str, bytes)) else body
    except (ValueError, RecursionError):
        raise RequestError(400, "The request body is not valid JSON.")
    if not isinstance(data, dict):
        raise RequestError(400, "The request body must be a JSON object.")
    return data


def _record_view(document):
    state, _ = decode_record(document)
    return {"key": document.get("_key"), "item": document.get("item") or "", "state": state,
            "updated": document.get("updated")}


def _owned(gateway, key, collector):
    document = gateway.find(key)
    if document is None or document.get("collector") != collector:
        raise RequestError(404, "There is no saved state with that key for collector \"%s\"."
                           % _printable(collector))
    return document


def _printable(text):
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in text)[:100]


def _get(query, gateway, runs, now):
    collector = _check_collector(query.get("collector"))
    try:
        skip = int(query.get("skip") or 0)
    except (TypeError, ValueError):
        skip = -1
    if skip < 0 or skip > 10 ** 9:
        raise RequestError(400, "skip must be a whole number, 0 or more.")
    found = [d for d in gateway.query(collector, skip, PAGE_SIZE + 1) if d.get("collector") == collector]
    answer = {"collector": collector, "records": [_record_view(d) for d in found[:PAGE_SIZE]],
              "more": len(found) > PAGE_SIZE}
    # What the page needs to draw the panel; every refusal is decided again by set and delete.
    info = gateway.collector(collector)
    if info is None:
        answer.update({"exists": False, "can_edit": False, "tracking": False, "discover": False,
                       "keys": [], "running": False, "problem": None})
        return 200, answer
    tracking, keys, problem = state_keys(info.get("settings"))
    answer.update({
        "exists": True, "can_edit": info.get("can_write") is True, "tracking": tracking,
        "discover": bool(info.get("discover")), "keys": keys, "problem": problem,
        "running": _running(runs, collector, info, now)})
    return 200, answer


def _running(runs, collector, info, now):
    """True while a run of this collector is going. A disabled collector is never running:
    a marker left by a process that was stopped must not hold its state."""
    if runs is None or info.get("disabled"):
        return False
    return bool(runs.running(collector, now))


READ_ONLY = ("You can see this saved state but not change it: changing it needs write access to "
             "the collector's input, which your roles do not have.")


def _running_text(collector):
    return ("\"%s\" is running now, so its saved state was not changed. Try again when the run has "
            "ended (Refresh shows when), or disable the collector first." % _printable(collector))


def _whole(value):
    """A stored ``updated`` as a whole number; None for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return int(value) if math.isfinite(value) else None
    except (OverflowError, ValueError):
        return None


def _check_updated(value):
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                              or not 0 <= value <= 10 ** 12):
        raise RequestError(400, "updated must be the number a GET answered, or null.")
    return value


def _check_shape(collector, info, state):
    """Refuse a save the collector's own settings would not use: tracking off, settings
    that do not parse, or a key its update expression does not keep."""
    name = _printable(collector)
    tracking, keys, problem = state_keys(info.get("settings"))
    if problem:
        raise RequestError(400, "The state settings of \"%s\" need attention: %s. Fix them in "
                                "Edit, then try again." % (name, problem))
    if not tracking:
        raise RequestError(400, "Saved state is off for \"%s\" (state_tracking), so a run would "
                                "not use it. Turn on state tracking in Edit to keep state." % name)
    for key in sorted(state):
        if key not in keys:
            raise RequestError(
                400, "%s is not a key this collector keeps (state_update_expression keeps: %s). "
                     "Remove it, or add it to state_update_expression in Edit."
                     % (key, ", ".join(keys)))


def _set(data, gateway, now, audit, runs):
    collector = _check_collector(data.get("collector"))
    state = validate_state(data.get("state"))
    given = _check_updated(data.get("updated")) if "updated" in data else None
    info = gateway.collector(collector)
    if info is None:
        raise RequestError(404, "There is no collector named \"%s\"." % _printable(collector))
    if info.get("can_write") is not True:
        raise RequestError(403, READ_ONLY)
    if data.get("key") is None:
        if info.get("discover"):
            raise RequestError(400, "\"%s\" uses discover_type, so its state is kept per discovered "
                                    "item; choose one of its items." % _printable(collector))
        key, item = record_key(stanza_of(collector)), ""
        current = gateway.find(key)
    else:
        key = _check_key(data.get("key"))
        current = _owned(gateway, key, collector)
        item = current.get("item") or ""
    _check_shape(collector, info, state)
    if _running(runs, collector, info, now):
        raise RequestError(409, _running_text(collector))
    if "updated" in data and given != _whole(current.get("updated") if current else None):
        raise RequestError(409, "The saved state of \"%s\" changed after you opened it (a run or "
                                "someone else wrote it); nothing was saved. Refresh to see the "
                                "current values, then make your change again." % _printable(collector))
    document = {"_key": key, "collector": collector, "item": item, "state": encode_state(state),
                "updated": int(now)}
    gateway.save(document)
    audit("set the saved state of collector \"%s\" (1 record)" % _printable(collector))
    return 200, {"record": _record_view(document)}


def _delete(data, gateway, audit, runs, now):
    collector = _check_collector(data.get("collector"))
    # A collector that no longer exists is not refused: its leftover state is cleared here, and
    # the collection's own permissions decide who may.
    info = gateway.collector(collector)
    if info is not None:
        if info.get("can_write") is not True:
            raise RequestError(403, READ_ONLY)
        if _running(runs, collector, info, now):
            raise RequestError(409, _running_text(collector))
    if data.get("key") is None:
        deleted = 0
        # Every page, so a collector with more than a page of items is cleared.
        for _ in range(1000):  # a bound, in case the store keeps a record it was told to delete
            documents = [d for d in gateway.query(collector, 0, PAGE_SIZE)
                         if d.get("collector") == collector]
            if not documents:
                break
            for document in documents:
                gateway.delete(document["_key"])
                deleted += 1
    else:
        key = _check_key(data.get("key"))
        _owned(gateway, key, collector)
        gateway.delete(key)
        deleted = 1
    audit("deleted the saved state of collector \"%s\" (%d record%s)"
          % (_printable(collector), deleted, "" if deleted == 1 else "s"))
    return 200, {"deleted": deleted}


FORBIDDEN = "You need the admin or sc_admin role to read or change a collector's saved state."
NO_COLLECTION = ("The KV store has no restcollector_state collection yet. Restart Splunk after "
                 "installing or upgrading the app, then try again.")
STATE_ROLES = ("admin", "sc_admin")
# admin_all_objects passes every object's ACL, so its holder can use the collection
# whatever its roles are called (it also covers a role that imports admin, which
# current-context does not list under roles).
ALL_OBJECTS = "admin_all_objects"


def holds_state_access(context):
    """True when ``context`` (the caller's current-context content) may use the
    collection; False for anything malformed."""
    if not isinstance(context, dict):
        return False
    def names(value):
        value = [value] if isinstance(value, str) else value
        return {v for v in value if isinstance(v, str)} if isinstance(value, (list, tuple)) else set()
    return bool(names(context.get("roles")) & set(STATE_ROLES)) or ALL_OBJECTS in names(
        context.get("capabilities"))


def _privileged(gateway):
    """True, False, or None when the caller could not be looked up."""
    try:
        context = gateway.caller()
    except StateStoreError:
        return None
    return holds_state_access(context) if isinstance(context, dict) else None


def handle_request(method, query, body, gateway, user="unknown", now=0, log=None, runs=None):
    """``(status, payload)`` for one request, never raising for a request the
    caller got wrong. ``gateway`` is the KV store (find, query, save, delete,
    collector, caller); ``log(text)`` receives the audit line, never a value;
    ``runs.running(collector, now)`` says whether a run is going (None: never).

    splunkd does not answer a role the collection's ACL leaves out with 403: the
    collection is hidden from it, so a read fails and a record looks missing.
    So when the store fails or something looks missing, the caller is looked up
    and one without admin or sc_admin is told that, whatever the store said.
    """
    def audit(text):
        if log is not None:
            log("state endpoint: %s %s" % (_printable(str(user)), text))
    try:
        if method == "GET":
            return _get(query_dict(query) if not isinstance(query, dict) else query, gateway,
                        runs, now)
        if method == "POST":
            data = parse_request(body)
            action = data.get("action")
            if action == "set":
                return _set(data, gateway, now, audit, runs)
            if action == "delete":
                return _delete(data, gateway, audit, runs, now)
            raise RequestError(400, "action must be set or delete.")
        return 405, error_payload("Use GET to read a collector's saved state and POST to change it.")
    except RequestError as error:
        # A caller who may not read state at all is told so, not that they could read but not
        # change it (READ_ONLY is for those who hold admin_all_objects but not this input's write).
        if (error.status == 404 or error.message == READ_ONLY) and _privileged(gateway) is False:
            audit("was refused: nothing was found and the caller holds neither admin nor sc_admin")
            return 403, error_payload(FORBIDDEN)
        return error.status, error_payload(error.message)
    except StateStoreError as error:
        privileged = True if error.status == 403 else _privileged(gateway)
        if error.status == 403 or privileged is False:
            audit("was refused: the KV store answered HTTP %d and the caller holds neither admin "
                  "nor sc_admin" % error.status)
            return 403, error_payload(FORBIDDEN)
        audit("failed: the KV store answered HTTP %d" % error.status)
        if error.status == 404 and privileged:
            return 503, error_payload(NO_COLLECTION)
        return 503, error_payload("The KV store did not answer%s; check that it is running on this "
                                  "Splunk and try again."
                                  % (" (HTTP %d)" % error.status if error.status else ""))
