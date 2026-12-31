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

"""Pure logic of discover: work out a list of items, then collect once per item.

Nothing here imports splunklib or performs I/O. Python 3.9 as well as 3.13.

Discovered values come from an API response (or from the admin), so they are
untrusted input wherever they go:

* they reach a request only as the value of a placeholder, after the host was
  typed out before the first one (``core.check_url_template``) and again after
  rendering (``core.build_request``);
* the names ``earliest``, ``latest``, ``secret``, ``token``, ``state``,
  ``username`` and ``password`` always mean the built-in value;
* a run is bounded: at most ``MAX_ITEMS`` items, each at most
  ``MAX_ITEM_CHARS`` characters as JSON, and XML is read with no DOCTYPE (so no
  entity can expand) and a depth and element limit;
* no message holds a URL, a parameter, a header, a body or a response value.
  The one exception is ``item_label`` (printable ASCII, 64 characters), which
  names the item a failure line is about.
"""

import json
import math
import re
import xml.parsers.expat
from collections import namedtuple

import restcollector_auth_core as auth_core
import restcollector_core as core
import restcollector_paginationcore as paging
import restcollector_schema as schema
import restcollector_template_core as template
from restcollector_core import SettingError

# ---------------------------------------------------------------- limits

DISCOVER_TYPES = schema.choices("discover_type")
FORMATS = schema.choices("discover_response_format")
DEFAULT_FORMAT = schema.default("discover_response_format")
# A run collects one request per item, one after another, so the number of
# items is the number of requests: a fixed ceiling rather than a setting.
MAX_ITEMS = 1000
MAX_ITEM_CHARS = 65536
MAX_STATIC_CHARS = schema.max_length("discover_items")
MAX_REMOVALS = schema.max_entries("remove_discover_fields")
MAX_REMOVAL_LENGTH = 256
MAX_XML_DEPTH = 64
MAX_XML_ELEMENTS = 200000
MAX_LABEL_LENGTH = 64

SETTING_NAMES = (
    "discover_type", "discover_items", "discover_result", "discover_data_field",
    "discover_item_field", "discover_url", "discover_method", "discover_verb",
    "discover_body", "discover_params", "discover_headers", "discover_response_format",
    "remove_discover_fields",
) + tuple("discover_" + name for name in paging.SETTING_NAMES)

# Item fields are always available to the collect templates: every name that is
# not one of these (and, for a scalar item, ``id``).
RESERVED_ROOTS = core.RESERVED_ROOTS

Discover = namedtuple("Discover", [
    "type", "items", "data_field", "item_field", "request", "pagination", "format",
    "removals", "uses",
])


class DiscoverError(core.ResponseError):
    """Discover failed at run time. ``str()`` is fixed text, safe to log."""


# -------------------------------------------------------------- settings

def discover_type(raw):
    """The discover type; the other discover settings are read only for it."""
    kind = core._text(raw, "discover_type").lower() or "none"
    if kind not in DISCOVER_TYPES:
        raise SettingError("discover_type", "must be one of %s" % ", ".join(DISCOVER_TYPES))
    return kind


def _strict_loads(text):
    """``json.loads`` that also refuses NaN and Infinity, which are not JSON."""
    def refuse(_name):
        raise ValueError("not JSON")
    return json.loads(text, parse_constant=refuse)


def _json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _dotted(raw, name):
    return core.parse_data_field(raw, name)


def _static_text(raw, name, kind):
    text = raw.get(name)
    if text is None or (isinstance(text, str) and not text.strip()):
        raise SettingError(name, "is required when discover_type is %s" % kind)
    if not isinstance(text, str):
        raise SettingError(name, "must be text")
    if len(text) > MAX_STATIC_CHARS:
        raise SettingError(name, "must be at most %d characters" % MAX_STATIC_CHARS)
    return text


def compile_removals(text):
    """``remove_discover_fields``: comma-separated names, ``*`` matches any run of
    characters. Returns the names; ``is_removed`` matches them."""
    if text is not None and not isinstance(text, str):
        # A setting is text from the conf or the form; a number or list from a
        # JSON body is refused like every other setting, not crashed on.
        raise SettingError("remove_discover_fields", "must be text")
    text = (text or "").strip()
    if not text:
        return ()
    names = [name.strip() for name in text.split(",")]
    if len(names) > MAX_REMOVALS:
        raise SettingError("remove_discover_fields", "may hold at most %d names" % MAX_REMOVALS)
    for position, name in enumerate(names, 1):
        if not name or len(name) > MAX_REMOVAL_LENGTH:
            raise SettingError("remove_discover_fields", "name %d must be 1 to %d characters, and "
                               "the list has no empty name" % (position, MAX_REMOVAL_LENGTH))
        if any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise SettingError("remove_discover_fields",
                               "name %d must not contain control characters" % position)
    return tuple(names)


def _glob(pattern, text):
    """True when ``text`` matches ``pattern``, where ``*`` is any run of
    characters. Linear in the text per pattern character, with no
    backtracking blow-up: a response chooses the field names."""
    p = t = 0
    star = mark = -1
    while t < len(text):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, t
            p += 1
        elif p < len(pattern) and pattern[p] == text[t]:
            p += 1
            t += 1
        elif star != -1:
            mark += 1
            p, t = star + 1, mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


def is_removed(name, patterns):
    return any(pattern == name or ("*" in pattern and _glob(pattern, name)) for pattern in patterns)


def _unusable(item):
    """True for a record that cannot be an item: missing, null, empty text, a
    list, or a number that is not finite."""
    if item is None or item == "" or isinstance(item, list):
        return True
    return isinstance(item, float) and not math.isfinite(item)


def usable_item(record, item_field):
    """The item a discovered record gives, or ``None``."""
    item = template.lookup(record, item_field.split(".")) if item_field else record
    return None if _unusable(item) else item


class ItemSet(object):
    """The items of one discover: de-duplicated, counted, capped."""

    def __init__(self, item_field=""):
        self.item_field = item_field
        self.items = []
        self.skipped = 0
        self._seen = set()

    def add(self, records):
        for record in records:
            item = usable_item(record, self.item_field)
            if item is None:
                self.skipped += 1
                continue
            text = _json_text(item)
            if len(text) > MAX_ITEM_CHARS:
                raise DiscoverError("an item is longer than %d characters; take one value from each "
                                    "record with discover_item_field" % MAX_ITEM_CHARS)
            if text in self._seen:
                continue
            self._seen.add(text)
            self.items.append(item)

    def check(self, more):
        """Raise when the cap is passed. ``more``: pages remain, so the count
        is a lower bound."""
        if len(self.items) > MAX_ITEMS:
            raise DiscoverError(
                "found %s%d items, more than the %d a run can collect; nothing was collected. "
                "Narrow the discover request (or split it across collectors)."
                % ("at least " if more else "", len(self.items), MAX_ITEMS))


def item_context(item):
    """The values ``${...}`` can name for one item (before the built-ins)."""
    return dict(item) if isinstance(item, dict) else {"id": item}


def missing_fields(item, names):
    """The names in ``names`` the item does not have. A field that is present
    but null counts as present (it renders empty)."""
    have = set(item) if isinstance(item, dict) else {"id"}
    return [name for name in names if name not in have]


def template_uses(settings):
    """``{item field: first collect setting that uses it}`` in order of use."""
    roots = core.roots_for(settings.authentication, settings.state, settings.has_account)
    found = {}

    def look(text, setting):
        parsed = core.compile_template(text, setting, roots=roots, item_fields=True)
        for root, _ in parsed.root_uses:
            if root not in RESERVED_ROOTS:
                found.setdefault(root, setting)

    look(settings.collect_url, "collect_url")
    for name, value in settings.params:
        look(name, "collect_params")
        look(value, "collect_params")
    for _, value in settings.headers:
        look(value, "collect_headers")
    if settings.method in ("post_with_body", "other"):
        look(settings.body, "collect_body")
    return found


def extra_fields(item, removals):
    """The fields of an object item that are added to events."""
    if not isinstance(item, dict):
        return {}
    return {name: value for name, value in item.items() if not is_removed(name, removals)}


def merge_fields(record, extra):
    """``record`` with the item's fields added after its own; a field the
    record has keeps the record's value. Only a JSON object gets any."""
    if not extra or not isinstance(record, dict):
        return record
    merged = dict(record)
    for name, value in extra.items():
        merged.setdefault(name, value)
    return merged


def item_label(item, number, total, redact):
    """Names the item in a failure line: its number, and its id when that is a
    plain value. Printable ASCII and short, so a response cannot fill the log.
    ``redact`` masks the run's secrets, and is given the id whole: cut or with its
    characters replaced, a secret the API answered with would no longer be found."""
    label = "item %d of %d" % (number, total)
    value = item.get("id") if isinstance(item, dict) else item
    if value is None or isinstance(value, (dict, list)):
        return label
    text = "".join(c if 32 <= ord(c) < 127 else "?" for c in redact(template.to_text(value)))
    text = text[:MAX_LABEL_LENGTH]
    return "%s (id %s)" % (label, text) if text else label


class ItemLabel(object):
    """``item_label`` of one item, worked out each time it is written: a run learns some spellings
    of its secrets (a template's filters) only as it renders the item's request."""

    def __init__(self, item, number, total, redact):
        # ``item`` None: a test that hides every value names an item by its number alone.
        self._of = (item, number, total, redact)

    def __str__(self):
        return item_label(*self._of)


# -------------------------------------------------------- parse settings

def _renamed(exc, text, name):
    """The refusal of the discover request's ``${id}``: it runs before any item
    is known, so the collect-side advice would send the admin the wrong way."""
    message = exc.message
    if "which needs state_tracking" in message:
        message = message.replace(
            "which needs state_tracking = true",
            "which the discover request cannot use: state is kept per discovered item")
    if "which needs discover_type" in message:
        message = message.replace(
            "which needs discover_type (see the README's Discover)",
            "which the discover request cannot use: it runs before any item is known")
    return SettingError(exc.setting, message)


def parse_discover(raw, settings, auth=None):
    """Validate every discover setting and return ``Discover``.

    ``settings`` is the collector's (it holds the collect templates), ``auth``
    its authentication. Static items are checked completely here, so a wrong
    list is refused when the input is saved. Raises ``SettingError`` naming the
    setting, never its value.
    """
    removals = compile_removals(raw.get("remove_discover_fields"))
    kind = discover_type(raw)
    empty_pagination = paging.parse_pagination({})
    if kind == "none":
        return Discover(kind, None, "", "", None, empty_pagination, DEFAULT_FORMAT, removals, {})

    uses = template_uses(settings)
    if kind == "item_list":
        items = _static_list(raw)
        _check_static(items, uses)
        return Discover(kind, items, "", "", None, empty_pagination, DEFAULT_FORMAT, removals, uses)

    data_field = _dotted(raw, "discover_data_field")
    item_field = _dotted(raw, "discover_item_field")
    if kind == "json_response":
        items = _static_result(raw, data_field, item_field)
        _check_static(items, uses)
        return Discover(kind, items, data_field, item_field, None, empty_pagination,
                        DEFAULT_FORMAT, removals, uses)

    fmt = core._text(raw, "discover_response_format").lower() or DEFAULT_FORMAT
    if fmt not in FORMATS:
        raise SettingError("discover_response_format", "must be one of %s" % ", ".join(FORMATS))
    if fmt in ("ndjson", "text") and data_field:
        raise SettingError("discover_data_field", "must be blank for %s: each line is already "
                           "one record" % fmt)
    if fmt == "text" and item_field:
        raise SettingError("discover_item_field", "must be blank for text: each line is the item")
    try:
        request = core.parse_settings(raw, item_fields=False, prefix="discover",
                                      authentication=settings.authentication,
                                      has_account=settings.has_account)
    except SettingError as exc:
        raise _renamed(exc, "", "")
    pagination = paging.parse_pagination(raw, "discover_")
    if auth is not None and auth.type != "none":
        taken = {name.lower() for name in auth_core.auth_headers(auth)}
        for name, _ in request.headers:
            if name.lower() in taken:
                shown = [h for h in auth_core.auth_headers(auth) if h.lower() == name.lower()][0]
                raise SettingError("discover_headers", "the %s header is set by authentication; "
                                                       "remove it from the headers" % shown)
        auth_core.refuse_reserved_secrets(auth.type, request)
    return Discover(kind, None, data_field, item_field, request, pagination, fmt, removals, uses)


def _static_list(raw):
    text = _static_text(raw, "discover_items", "item_list")
    shape = "must be a JSON array of text, numbers or objects"
    try:
        values = _strict_loads(text)
    except (ValueError, RecursionError):
        raise SettingError("discover_items", shape)
    if not isinstance(values, list):
        raise SettingError("discover_items", shape)
    if len(values) > MAX_ITEMS:
        raise SettingError("discover_items", "holds %d entries, more than the %d a run can collect"
                           % (len(values), MAX_ITEMS))
    for number, value in enumerate(values, 1):
        if isinstance(value, bool) or value is None or isinstance(value, list):
            raise SettingError("discover_items", "entry %d: %s" % (number, shape))
        if value == "":
            raise SettingError("discover_items", "entry %d: is empty text" % number)
        if len(_json_text(value)) > MAX_ITEM_CHARS:
            raise SettingError("discover_items", "entry %d: is longer than %d characters"
                               % (number, MAX_ITEM_CHARS))
    items = ItemSet()
    items.add(values)
    return items.items


def _static_result(raw, data_field, item_field):
    text = _static_text(raw, "discover_result", "json_response")
    try:
        value = _strict_loads(text)
    except (ValueError, RecursionError):
        raise SettingError("discover_result", "must be valid JSON")
    try:
        records = records_of(value, data_field, "json")
    except core.ResponseError:
        raise SettingError("discover_data_field", "was not found in discover_result")
    if len(records) > MAX_ITEMS:
        raise SettingError("discover_result", "holds %d items, more than the %d a run can collect"
                           % (len(records), MAX_ITEMS))
    items = ItemSet(item_field)
    for number, record in enumerate(records, 1):
        before = items.skipped
        try:
            items.add([record])
        except DiscoverError as exc:
            raise SettingError("discover_item_field" if item_field else "discover_result",
                               "record %d: %s" % (number, exc))
        if items.skipped != before:
            raise SettingError("discover_item_field" if item_field else "discover_result",
                               "record %d has no usable item (missing, null, empty or a list)"
                               % number)
    return items.items


def _check_static(items, uses):
    """A collect template that names a field an item lacks would fail that item
    on every run, so refuse it now."""
    if not uses:
        return
    for number, item in enumerate(items, 1):
        missing = missing_fields(item, list(uses))
        if missing:
            raise SettingError(uses[missing[0]], "item %d: uses ${%s}, which this discovered "
                                                 "item does not have" % (number, missing[0]))


# ------------------------------------------------------------- responses

def _json_error(fmt="json"):
    return DiscoverError("the response is not valid JSON, and discover_response_format is json")


class _XmlRefused(Exception):
    pass


def _local(name):
    return name.rsplit("}", 1)[-1]


def _parse_xml(text):
    """The XML as nested dicts, lists and text (see the README's Discover).

    The parser is expat. A DOCTYPE is refused, which rules out every entity
    (so no expansion and no external fetch), and depth and size are bounded.
    """
    parser = xml.parsers.expat.ParserCreate(namespace_separator="}")
    stack = []
    state = {"root": None, "elements": 0}

    def refuse_doctype(*_args):
        raise _XmlRefused("the XML response has a DOCTYPE declaration, which is refused")

    def start(name, attrs):
        state["elements"] += 1
        if len(stack) >= MAX_XML_DEPTH:
            raise _XmlRefused("the XML response is nested more than %d levels" % MAX_XML_DEPTH)
        if state["elements"] > MAX_XML_ELEMENTS:
            raise _XmlRefused("the XML response has more than %d elements" % MAX_XML_ELEMENTS)
        stack.append({"name": _local(name), "attrs": {_local(k): v for k, v in attrs.items()},
                      "children": [], "text": []})

    def end(_name):
        frame = stack.pop()
        if not frame["attrs"] and not frame["children"]:
            value = "".join(frame["text"]).strip()
        else:
            value = dict(frame["attrs"])
            from_children, lists = set(), set()
            for name, child in frame["children"]:
                if name not in from_children:
                    # A child element of the same name wins over an attribute.
                    value[name] = child
                    from_children.add(name)
                elif name in lists:
                    value[name].append(child)
                else:
                    value[name] = [value[name], child]
                    lists.add(name)
        if stack:
            stack[-1]["children"].append((frame["name"], value))
        else:
            state["root"] = value

    def characters(data):
        if stack:
            stack[-1]["text"].append(data)

    parser.StartDoctypeDeclHandler = refuse_doctype
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    try:
        parser.Parse(text, True)
    except _XmlRefused as exc:
        raise DiscoverError(str(exc))
    except (xml.parsers.expat.ExpatError, ValueError):
        raise DiscoverError("the response is not well-formed XML, and discover_response_format is xml")
    return state["root"]


def _lines(text):
    """The lines of a body, split at \\n, \\r\\n or \\r only. ``str.splitlines``
    also splits at U+2028, U+0085 and form feeds, which a JSON string may hold
    as they are, so it would cut a valid ndjson line in two."""
    return _LINE_BREAK.split(text)


_LINE_BREAK = re.compile(r"\r\n|\r|\n")


def parse_response(body, content_type, fmt):
    """The body as the format says it is, strictly: a body that is not in the
    format fails discover whatever its Content-Type says (the character set
    still comes from it). Returns the JSON value, the root of the XML, or a list
    of lines (ndjson: values, text: strings)."""
    text = core.decode_body(body, content_type)
    if fmt == "json":
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            raise _json_error()
    if fmt == "ndjson":
        records = []
        for number, line in enumerate(_lines(text), 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except (ValueError, RecursionError):
                raise DiscoverError("line %d of the response is not valid JSON, and "
                                    "discover_response_format is ndjson" % number)
        return records
    if fmt == "xml":
        return _parse_xml(text)
    return [line.strip() for line in _lines(text) if line.strip()]


def records_of(value, data_field, fmt):
    """The records in a parsed response: the list under ``data_field``, or the
    one object or value, or none for null."""
    if fmt in ("ndjson", "text"):
        return value
    if data_field:
        value = core._walk(value, data_field, "discover_data_field")
    if value is None:
        return []
    return value if isinstance(value, list) else [value]
