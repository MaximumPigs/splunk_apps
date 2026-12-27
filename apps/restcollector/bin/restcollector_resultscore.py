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

"""What a run adds to each event it indexes: the response's headers and the collector's own
``event_fields``, and the one rule for which header values may be shown.

Both are added to the same place a real run and a test run build their events, so the sample a test
shows is what an index would hold. The rule for a header (every value hidden unless its name is
allowed, the secrets of the account replaced, the text cut) is here once, and the test run's
``testruncore`` uses these same functions: a header that is hidden in a test is hidden in an index.

No splunklib import. Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import re
from collections import namedtuple

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_schema as schema
import restcollector_template_core as template

MASK = auth_core.MASK
MAX_TEXT = 1024
MAX_HEADERS_SHOWN = 50
# The headers whose values are shown. Every other value is hidden, whatever the name.
ALLOWED_HEADERS = frozenset(("accept", "content-length", "content-type", "user-agent", "host"))

MAX_EVENT_FIELDS = schema.max_entries("event_fields")
# The most a rendered ``event_fields`` value may be (the template itself is capped at the same).
MAX_FIELD_VALUE = 8192
# The key the captured headers go under. A configured field may not take it.
RESERVED_FIELD = "response_headers"
EVENT_ROOTS = ("earliest", "latest", "record", "response")

_SURROGATES = re.compile("[\ud800-\udfff]")
_SECRET_REASON = ("a secret cannot be put in an event: everyone who can search the index can read "
                  "an event")
EVENT_REASONS = {
    "secret": "uses ${secret:<name>}; " + _SECRET_REASON,
    "token": "uses ${token}; " + _SECRET_REASON,
    "username": "uses ${username}; " + _SECRET_REASON,
    "password": "uses ${password}; " + _SECRET_REASON,
    "state": "uses ${state.<key>}, which is not available in event_fields",
    "item": "uses ${item.<field>}, which needs discover_type",
    "id": "unknown placeholder; a discovered item's field is ${item.<field>} (the placeholders "
          "are earliest, latest, record, response and item)",
}

ResultSettings = namedtuple("ResultSettings", "capture_headers allowed fields")


# ---------------------------------------------------------- what a header shows

def _clean(text):
    """No unpaired surrogate (JSON accepts ``"\\ud800"``; the text must be encodable)."""
    return _SURROGATES.sub(core.REPLACEMENT, text)


def redact_text(text, redactor):
    """``text`` with every registered secret value replaced, whatever form it appears in."""
    return _clean(redactor.redact(text if isinstance(text, str) else str(text)))


def truncate(text):
    """``(text cut to MAX_TEXT characters, whether it was cut)``."""
    return (text[:MAX_TEXT], True) if len(text) > MAX_TEXT else (text, False)


def _printable(text, limit=100):
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in str(text))[:limit]


def mask_headers(pairs, allowed, redactor):
    """``(headers, cut)``: ``[{"name", "value"}]`` with every value hidden but the allowed
    headers' (and those still pass the secret replacement), at most ``MAX_HEADERS_SHOWN``; ``cut``
    is true when headers or characters were left out."""
    shown = []
    pairs = list(pairs or ())
    cut = len(pairs) > MAX_HEADERS_SHOWN
    for name, value in pairs[:MAX_HEADERS_SHOWN]:
        # Masked before it is cut: the start of a longer secret would not be found.
        name = _printable(redact_text(name, redactor))
        text = MASK
        if name.lower() in ALLOWED_HEADERS or name.lower() in allowed:
            text = redact_text(value if isinstance(value, str) else str(value), redactor)
            text, was_cut = truncate(text)
            cut = cut or was_cut
        shown.append({"name": name, "value": text})
    return shown, cut


class _Headers(dict):
    """The shown headers, keyed by lower-case name, read in any case: HTTP header names are not
    case-sensitive, so ``${response.headers.X-Request-Id}`` must not be silently empty."""

    def get(self, key, default=None):
        return dict.get(self, key.lower() if isinstance(key, str) else key, default)


def response_context(status, headers, allowed, redactor):
    """What ``${response.status}`` and ``${response.headers.<name>}`` read, and what
    ``capture_response_headers`` adds: ``{"status", "headers": {lower-case name: shown value}}``.
    A header that repeats has its values joined with ``", "`` (hidden ones stay one mask)."""
    shown, _cut = mask_headers(headers, allowed, redactor)
    found = {}
    for entry in shown:
        name = entry["name"].lower()
        if name not in found:
            found[name] = entry["value"]
        elif found[name] != MASK:
            # Whether a value is shown depends on the name alone, so a repeated name is all
            # shown or all hidden; a hidden one stays a single mask.
            found[name] = truncate(found[name] + ", " + entry["value"])[0]
    return {"status": status, "headers": _Headers(found)}


# ---------------------------------------------------------- the settings

def parse_results(raw, item_fields=False):
    """The result settings of a collector: ``capture_response_headers``, ``safe_headers`` and
    ``event_fields``. Raises ``SettingError`` naming the setting and the entry, never repeating a
    template. A blank (or ``None``, which is what splunkd sends for an empty one) setting is off
    or empty. ``item_fields``: the collector has a discover type, so ``${item.<field>}`` works."""
    capture = core.parse_flag(raw, "capture_response_headers", False)
    allowed = core.parse_safe_headers(raw.get("safe_headers"))
    text = raw.get("event_fields")
    if text is None:
        text = ""
    if not isinstance(text, str):
        raise core.SettingError("event_fields", "must be text")
    if not text.strip():
        return ResultSettings(capture, allowed, [])
    problem = schema.check_value("event_fields", text)
    if problem:
        raise core.SettingError("event_fields", problem)
    roots = EVENT_ROOTS + (("item",) if item_fields else ())
    context = {"earliest": core.SAMPLE_EARLIEST, "latest": core.SAMPLE_LATEST,
               "record": core._SampleFields(), "item": core._SampleFields(),  # pylint: disable=protected-access
               "response": {"status": 200, "headers": core._SampleFields()}}  # pylint: disable=protected-access
    fields = []
    seen = set()
    entries = json.loads(text)
    for number, entry in enumerate(entries, 1):
        name = entry["name"].strip()
        where = "entry %d (%s)" % (number, name)
        if name == RESERVED_FIELD:
            raise core.SettingError("event_fields", "%s: the name %s is where the captured headers "
                                    "go; use another name" % (where, RESERVED_FIELD))
        if name in seen:
            raise core.SettingError("event_fields", "%s: the name is used twice" % where)
        seen.add(name)
        if _SURROGATES.search(entry["value"]):
            raise core.SettingError("event_fields", "%s: the value is not valid text (it holds an "
                                    "unpaired surrogate)" % where)
        parsed = core.compile_template(entry["value"], "event_fields", where + ": the value",
                                       roots=roots, reasons=EVENT_REASONS)
        try:
            parsed.render(context)
        except template.TemplateError as exc:
            raise core.SettingError("event_fields", "%s: the value: position %d: %s"
                                    % (where, exc.position, exc.reason))
        fields.append((name, parsed))
    return ResultSettings(capture, allowed, fields)


# ---------------------------------------------------------- one run

class Applier(object):
    """Adds the result settings to each record of one run, and counts what it could not add."""

    def __init__(self, settings):
        self.settings = settings
        self.not_objects = 0
        # {field: [events it was left out of, first position, first reason]}
        self.failures = {}

    @property
    def active(self):
        return bool(self.settings.capture_headers or self.settings.fields)

    def not_json(self):
        """Count a response that is not JSON: its text is indexed as one event, unchanged, and the
        run's warning counts it with the records that are not objects."""
        self.not_objects += 1

    def apply(self, record, context):
        """``record`` with the fields added when it is a JSON object, otherwise untouched.
        ``context`` holds earliest, latest, response and (with discover) item. The argument is
        never changed."""
        if not isinstance(record, dict):
            self.not_objects += 1
            return record
        merged = dict(record)
        if self.settings.fields:
            context = dict(context, record=record)
            for name, parsed in self.settings.fields:
                try:
                    value = parsed.render(context)
                    if len(value) > MAX_FIELD_VALUE:
                        raise template.TemplateError(
                            1, "the value is longer than %d characters" % MAX_FIELD_VALUE)
                except template.TemplateError as exc:
                    found = self.failures.setdefault(name, [0, exc.position, exc.reason])
                    found[0] += 1
                    # A configured field replaces the record's own: leaving this one out leaves
                    # the record's value alone.
                    continue
                merged[name] = value
        if self.settings.capture_headers:
            merged[RESERVED_FIELD] = context["response"]["headers"]
        return merged

    def warnings(self):
        """One line per field that was left out of events, and one for records that are not
        objects. Fixed text: a field's name passed the name rule, and no value is ever in it."""
        lines = []
        if self.not_objects:
            lines.append("%d record(s) are not JSON objects, so event_fields and response_headers "
                         "were not added to them" % self.not_objects)
        for name, (count, position, reason) in sorted(self.failures.items()):
            lines.append("event_fields: %s was left out of %d event(s): position %d: %s"
                         % (name, count, position, reason))
        return lines
