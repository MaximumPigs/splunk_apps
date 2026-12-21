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

"""The one definition of a collector's settings: names, sections, labels, help
text, defaults, allowed values, ranges, the type each setting belongs to and the
typed rules (required, whole number, range, choice, flag, length, pattern).

The definition is the JSON file ``appserver/static/restcollector_collector_schema.json``.
The collector form in the browser loads that same file and checks what is typed
with the same rules (``restcollector_collector_form.js``), so a rule exists once.
This module reads it, hands the input's scheme its labels and help, gives the
parsers their allowed values, ranges and defaults, and checks a value the way
the browser does.

No splunklib import and no import of another restcollector module: the parsers
import this one. Must remain valid on Python 3.9 as well as 3.13.
"""

import json
import os
import re

SCHEMA_FILE = "restcollector_collector_schema.json"
SCHEMA_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "appserver", "static",
                           SCHEMA_FILE)

KINDS = ("text", "textarea", "url", "choice", "whole", "decimal", "flag", "pairs", "json", "codes",
         "account", "index")
# Settings the input's own scheme does not declare: Splunk supplies them to every input.
COMMON_SETTINGS = ("interval", "index", "sourcetype", "host", "source")

TRUE_WORDS = ("1", "true", "yes", "t", "on")
FALSE_WORDS = ("0", "false", "no", "f", "off")

# What Python's str.strip() removes, written out so the browser strips exactly the same characters
# (JavaScript's trim() differs on U+001C-U+001F, U+0085 and U+FEFF).
WHITESPACE = "".join(chr(code) for code in range(0x110000) if chr(code).isspace())

PAIR_SHAPE = 'must be a JSON array of {"name": "...", "value": "..."} objects'
MAX_PAIR_NAME = 256
MAX_PAIR_VALUE = 8192
MAX_CODES_MESSAGE = ("must be a comma-separated list of HTTP status codes from 100 to 599, for example "
                     "429,503")
_CODE = re.compile(r"[0-9]{3}")


class SchemaError(RuntimeError):
    """The settings file is missing or damaged. The text names the file."""


_cache = {}


def _fail(why):
    return SchemaError("the app's collector settings file %s %s; reinstall the app" % (SCHEMA_FILE, why))


def _check_shape(data):
    if not isinstance(data, dict) or not isinstance(data.get("settings"), list) \
            or not isinstance(data.get("sections"), list) or not isinstance(data.get("name"), dict):
        raise _fail("is not in the expected shape")
    sections = set()
    for section in data["sections"]:
        if not isinstance(section, dict) or not isinstance(section.get("id"), str):
            raise _fail("has a section with no id")
        sections.add(section["id"])
    seen = set()
    for item in data["settings"]:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise _fail("has a setting with no name")
        name = item["name"]
        if name in seen:
            raise _fail("lists %s twice" % name)
        seen.add(name)
        if item.get("kind") not in KINDS or item.get("section") not in sections \
                or not isinstance(item.get("label"), str) or not isinstance(item.get("help"), str):
            raise _fail("describes %s wrongly" % name)
    for item in data["settings"]:
        for key in ("when", "required_when"):
            for other, values in (item.get(key) or {}).items():
                if other not in seen or not isinstance(values, list):
                    raise _fail("has %s of %s naming a setting that does not exist" % (key, item["name"]))


def load(path=None):
    """The parsed file, read once. Raises ``SchemaError`` naming the file."""
    path = path or SCHEMA_PATH
    if path in _cache:
        return _cache[path]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise _fail("is missing")
    except (OSError, ValueError):
        raise _fail("could not be read")
    _check_shape(data)
    data["_by_name"] = {item["name"]: item for item in data["settings"]}
    _cache[path] = data
    return data


def setting(name):
    return load()["_by_name"][name]


def names():
    return [item["name"] for item in load()["settings"]]


def choices(name):
    return tuple(setting(name)["choices"])


def default(name):
    return setting(name).get("default", "")


def bounds(name):
    item = setting(name)
    return item["min"], item["max"]


def max_length(name):
    return setting(name)["max_length"]


def max_entries(name):
    return setting(name)["max_entries"]


def rule(name):
    return setting(name)["rule"]


def scheme_arguments():
    """``(name, title, description, required)`` for each setting the input's scheme declares."""
    found = []
    for item in load()["settings"]:
        if item["name"] in COMMON_SETTINGS:
            continue
        found.append((item["name"], "%s (%s)" % (item["label"], item["name"]), item["help"],
                      bool(item.get("required"))))
    return found


# ------------------------------------------------------------------ values

def strip(text):
    return text.strip()


def _normal(item, text):
    """A value as the conditions read it: stripped, in the setting's case, blank meaning the
    default, a flag as true or false."""
    value = strip(text) if isinstance(text, str) else ""
    kind = item["kind"]
    if kind == "choice":
        case = item.get("case")
        value = value.upper() if case == "upper" else value.lower()
    elif kind == "flag":
        value = value.lower()
        if value in TRUE_WORDS:
            value = "true"
        elif value in FALSE_WORDS:
            value = "false"
    if not value and item.get("default") is not None and kind in ("choice", "flag"):
        value = item["default"]
    return value


def _holds(conditions, raw):
    for other, allowed in (conditions or {}).items():
        if _normal(setting(other), raw.get(other)) not in allowed:
            return False
    return True


def shown(raw):
    """The names, in the form's order, of the settings that apply to these values: those whose
    type conditions hold. A setting that does not apply is not saved."""
    return [item["name"] for item in load()["settings"] if _holds(item.get("when"), raw)]


def required(item, raw):
    return bool(item.get("required")) or (bool(item.get("required_when")) and _holds(item["required_when"], raw))


def _strict_loads(text):
    def refuse(_name):
        raise ValueError("not JSON")
    return json.loads(text, parse_constant=refuse)


def _length(text):
    return len(text)


def _bad_char(text, how, surrogate):
    for char in text:
        code = ord(char)
        if code < 32 or code == 127:
            return True
        if how == "c0c1" and 127 <= code <= 159:
            return True
        if surrogate and 0xD800 <= code <= 0xDFFF:
            return True
    return False


def _whole(item, text):
    if not re.fullmatch(r"[0-9]{1,%d}" % item.get("digits", 13), text):
        return item["rule"]
    number = int(text)
    if not item["min"] <= number <= item["max"]:
        return item["rule"]
    return ""


def _decimal(item, text):
    if not re.fullmatch(item["pattern"], text):
        return item["rule"]
    number = float(text)
    return "" if item["min"] <= number <= item["max"] else item["rule"]


def _pairs(item, text):
    try:
        entries = _strict_loads(text)
    except (ValueError, RecursionError):
        return PAIR_SHAPE
    if not isinstance(entries, list):
        return PAIR_SHAPE
    if len(entries) > item["max_entries"]:
        return "may hold at most %d entries" % item["max_entries"]
    for position, entry in enumerate(entries, 1):
        where = "entry %d" % position
        if not isinstance(entry, dict) or set(entry) != {"name", "value"}:
            return "%s: %s" % (where, PAIR_SHAPE)
        name, value = entry["name"], entry["value"]
        if not isinstance(name, str) or not isinstance(value, str):
            return '%s: "name" and "value" must both be text (put numbers in quotes)' % where
        name = name.strip()
        if item.get("headers"):
            value = value.strip()
        if not name or _length(name) > MAX_PAIR_NAME:
            return "%s: the name must be 1 to %d characters" % (where, MAX_PAIR_NAME)
        if _length(value) > MAX_PAIR_VALUE:
            return "%s: the value must be at most %d characters" % (where, MAX_PAIR_VALUE)
        for part, label in ((name, "the name"), (value, "the value")):
            if any(char in "\r\n\x00" for char in part):
                return "%s: %s must not contain a line break or NUL character" % (where, label)
        if item.get("name_pattern") and not re.fullmatch(item["name_pattern"], name):
            return "%s: %s" % (where, item["name_rule"])
    return ""


def _codes(item, text):
    parts = [part.strip() for part in text.split(",")]
    if len(parts) > item["max_entries"]:
        return "must list at most %d status codes" % item["max_entries"]
    for part in parts:
        if not _CODE.fullmatch(part) or not 100 <= int(part) <= 599:
            return MAX_CODES_MESSAGE
        if 200 <= int(part) <= 299:
            return "a 2xx answer is never retried; remove %d" % int(part)
    return ""


def _names_list(item, text):
    names = [part.strip() for part in text.split(",")]
    if len(names) > item["max_entries"]:
        return "may hold at most %d names" % item["max_entries"]
    for position, name in enumerate(names, 1):
        if not name or _length(name) > 256:
            return "name %d must be 1 to 256 characters, and the list has no empty name" % position
        if any(ord(char) < 32 or ord(char) == 127 for char in name):
            return "name %d must not contain control characters" % position
    return ""


def _text(item, text):
    limit = item.get("max_length")
    if limit and _length(text) > limit:
        return item["length_message"]
    if item.get("names_list"):
        return _names_list(item, text)
    how = item.get("control")
    if (how or item.get("surrogate")) and _bad_char(text, how or "c0", bool(item.get("surrogate"))):
        return item["control_message"]
    if item.get("name_chars"):
        for char in text:
            code = ord(char)
            if char.isspace() or char in "=&" or code < 32 or 127 <= code <= 159 or 0xD800 <= code <= 0xDFFF:
                return item["rule"]
    if item.get("dotted") and any(not part for part in text.split(".")):
        return item["dotted_message"]
    if item.get("pattern") and not re.fullmatch(item["pattern"], text):
        return item["rule"]
    return ""


def check_value(name, text, raw=None):
    """The problem with one setting's text as a sentence that follows its name, or ''. ``raw`` is
    every value of the form, for the rules that depend on another setting (required when the
    method is other). Only what a person can fix by looking at the one value is checked: the
    rules that need the server (templates, conditions, the account) are not."""
    item = setting(name)
    kind = item["kind"]
    if not isinstance(text, str):
        return "must be text"
    if kind == "textarea":
        if _length(text) > item["max_length"]:
            return item["length_message"]
        if "\x00" in text:
            return item["nul_message"]
        return item["surrogate_message"] if any(0xD800 <= ord(char) <= 0xDFFF for char in text) else ""
    value = strip(text)
    if not value:
        if required(item, raw if raw is not None else {}):
            return item.get("required_message", "is required")
        return ""
    if kind == "choice":
        value = value.upper() if item.get("case") == "upper" else value.lower()
        return "" if value in item["choices"] else item["rule"]
    if kind == "flag":
        return "" if value.lower() in TRUE_WORDS + FALSE_WORDS else item["rule"]
    if kind == "whole":
        return _whole(item, value)
    if kind == "decimal":
        return _decimal(item, value)
    if kind == "pairs":
        return _pairs(item, value)
    if kind == "codes":
        return _codes(item, value)
    if kind == "json":
        if _length(text) > item["max_length"]:
            return item["length_message"]
        try:
            parsed = _strict_loads(value)
        except (ValueError, RecursionError):
            return item["rule"]
        return item["rule"] if item.get("json_shape") == "array" and not isinstance(parsed, list) else ""
    if kind == "url":
        if _length(value) > item["max_length"]:
            return item["length_message"]
        return "" if value[:8].lower() == "https://" else item["rule"]
    if kind in ("account", "index"):
        return "" if re.fullmatch(item["pattern"], value) else item["rule"]
    return _text(item, value)


def check_name(text):
    """The problem with a new collector's name, or ''."""
    rule_ = load()["name"]
    if not isinstance(text, str) or not text:
        return "is required"
    return "" if re.fullmatch(rule_["pattern"], text) else rule_["rule"]


def first_problem(raw):
    """``(name, message)`` of the first applicable setting, in the form's order, whose typed check
    fails, or ``None``."""
    applicable = set(shown(raw))
    for item in load()["settings"]:
        if item["name"] not in applicable:
            continue
        value = raw.get(item["name"])
        # splunkd sends a setting with no value as None; that is blank, as in the form.
        message = check_value(item["name"], "" if value is None else value, raw)
        if message:
            return item["name"], message
    return None
