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

"""The restcollector template and condition language.

``${...}`` placeholders in a collector's settings, and the conditions that
later features (pagination, saved state) test. Parsed here by a small
recursive-descent parser; nothing the admin types is ever handed to the
interpreter, to ``str.format`` or to ``%`` formatting, and paths are looked up
only in the JSON dicts and lists of the context (never as attributes).

Pure logic: no splunklib, no I/O. Python 3.9 as well as 3.13.

Rules that run through the module:

* An error holds a 1-based character position and a fixed reason, never the
  text that was typed or an unknown name: a URL template can hold a token.
* Every bound is explicit: a placeholder is at most 4096 characters, 32 levels
  deep and 256 nodes, a text at most 256 placeholders. Parsing and evaluating
  are linear in the text, and nesting is counted so a hostile ``((((`` is a
  ``TemplateError``, never a ``RecursionError``. The search a path setting makes
  for a key with a dot in its name stops at 1024 keys (``read_path``).
* A secret, ``${token}`` or ``${password}`` that goes through ``urlencode``, ``base64`` or ``json``
  has each output reported to the context's secret resolver (``encoded``), when it has one, so a run
  can mask the encoded text.
* Root names (``earliest``, ``token``, ...) are not checked here: the caller
  knows which ones its feature supplies, and gets each use with its position
  in ``root_uses``.
"""

import base64
import datetime
import json
import math
import re
import urllib.parse

# ---------------------------------------------------------------- limits

MAX_PLACEHOLDER_LENGTH = 4096
MAX_DEPTH = 32
MAX_NODES = 256
MAX_PLACEHOLDERS = 256
MAX_PATTERN_LENGTH = 64
MAX_NUMBER_LENGTH = 32
MAX_SECRET_NAME_LENGTH = 128
# Year 9999: the last second datetime can format.
MAX_EPOCH = 253402300799
# What one filter may produce. Each base64 makes its input a third longer, so
# a chain of them would otherwise grow without bound (200 of them on one
# character exhaust memory); 65536 is the longest setting, the body.
MAX_RENDERED_LENGTH = 65536
# Where read_path's search for keys that hold dots stops: the keys one read has
# asked for, which is enough for every way of joining up to 10 parts into names.
# The response chooses which keys exist, so without a limit each further part
# doubles the work. Reading level by level costs one key a part and is not cut.
MAX_PATH_TRIES = 1024
# What read_path returns when the path leads nowhere: None is a value it finds.
MISSING = object()

FILTERS = ("urlencode", "base64", "json", "epoch", "epoch_ms", "iso8601", "strftime", "default")
# The filters that take one quoted argument.
ARGUMENT_FILTERS = ("strftime", "default")
# Only directives that give the same text on every platform and never follow
# the server's local time zone (%s and %c do, %-d and %e are not portable).
STRFTIME_DIRECTIVES = "YymdjHIMSfpaAbBzZ%"
KEYWORDS = ("if", "then", "else", "and", "or", "not", "true", "false", "null")
LITERAL_WORDS = {"true": True, "false": False, "null": None}

_WORD = re.compile(r"[A-Za-z0-9_-]+")
_NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_OPERATOR = re.compile(r"===|==|!==|!=|<=|<|>=|>")
_SECRET_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_EPOCH_TEXT = re.compile(r"[0-9]{1,12}")
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# A lone surrogate (an API can send "\ud800") is valid in a Python string and
# in JSON text but cannot be written as UTF-8, so the json filter spells it out
# and everything else refuses it by position: unchecked, it failed the request
# with "an unexpected error occurred (UnicodeEncodeError)".
_SURROGATE = re.compile("[\ud800-\udfff]")
_SURROGATE_REASON = "the value is not valid text (it holds an unpaired surrogate) and cannot be sent"


class TemplateError(ValueError):
    """A template or condition cannot be parsed or evaluated.

    ``str()`` is ``position N: reason`` (N counts characters from 1 in the
    text given). Neither part ever repeats that text.
    """

    def __init__(self, position, reason):
        ValueError.__init__(self, "position %d: %s" % (position, reason))
        self.position = position
        self.reason = reason


# ------------------------------------------------------------- evaluation

def _json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def to_text(value):
    """A JSON value as the text a placeholder puts in a setting."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    return _json_text(value)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def equal(left, right):
    """Equality of two JSON values, as the language defines it.

    A bool is never a number (Python's ``True == 1`` must not leak through),
    ``null`` equals only ``null``, and a scalar compared with a string compares
    its JSON text (``false == 'false'``, ``5 == '5'``), because APIs return
    flags and numbers as strings inconsistently.
    """
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        if isinstance(left, bool) and isinstance(right, bool):
            return left is right
        other = right if isinstance(left, bool) else left
        flag = left if isinstance(left, bool) else right
        return isinstance(other, str) and other == _json_text(flag)
    if _is_number(left) and _is_number(right):
        return left == right
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, str) and _is_number(right):
        return left == _json_text(right)
    if isinstance(right, str) and _is_number(left):
        return right == _json_text(left)
    if isinstance(left, (dict, list)) and isinstance(right, (dict, list)):
        return (type(left) is type(right)
                and json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True))
    return False


def ordered(left, right, op):
    """``<``, ``<=``, ``>``, ``>=``: numbers with numbers, strings with
    strings; any other pairing is false, not an error."""
    both_numbers = _is_number(left) and _is_number(right)
    both_strings = isinstance(left, str) and isinstance(right, str)
    if not (both_numbers or both_strings):
        return False
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    return left >= right


def _step(value, name):
    """The member ``name`` of a dict or the element of a list at that position,
    else ``MISSING``."""
    if isinstance(value, dict):
        return value.get(name, MISSING)
    if isinstance(value, list) and name.isascii() and name.isdigit() and int(name) < len(value):
        return value[int(name)]
    return MISSING


def read_path(value, path):
    """The value a dotted path *setting* names in a response, or ``MISSING``.

    Read level by level first, each dot one level down. Only when that leads
    nowhere are keys that hold dots themselves tried (``@odata.nextLink``), at
    each level, the longest name first, going back from a choice that leads
    nowhere. Templates and conditions do not read this way (``lookup``): a
    condition that is true today, ``a.b == null``, would turn false.
    """
    parts = path.split(".")
    # levels[n]: the value n parts down, read level by level.
    levels = [value]
    for part in parts:
        found = _step(levels[-1], part)
        if found is MISSING:
            break
        levels.append(found)
    else:
        return levels[-1]
    tries = len(levels)  # what the loop above asked for
    # Each entry: a value, the parts already used to reach it, and how many of the
    # next ones to join into one name. The last is tried first; no recursion,
    # as a path may have hundreds of parts.
    stack = [(value, 0, len(parts))]
    while stack:
        value, used, size = stack.pop()
        if size > 1:
            stack.append((value, used, size - 1))
        if size == 1 and used < len(levels) and value is levels[used]:
            # Asked for already, on the way down.
            found = levels[used + 1] if used + 1 < len(levels) else MISSING
        elif tries < MAX_PATH_TRIES:
            tries += 1
            found = _step(value, ".".join(parts[used:used + size]))
        else:
            return MISSING
        if found is MISSING:
            continue
        if used + size == len(parts):
            return found
        stack.append((found, used + size, len(parts) - used - size))
    return MISSING


def lookup_path(value, path):
    """``read_path``, with ``None`` for a path that leads nowhere."""
    found = read_path(value, path)
    return None if found is MISSING else found


def lookup(value, segments):
    """A path of the template and condition language: through dicts and lists
    only, one level for each part; anything missing is ``None``. A number picks
    a list element."""
    for segment in segments:
        if isinstance(value, dict):
            value = value.get(segment)
        elif (isinstance(value, list) and segment.isascii() and segment.isdigit()
              and int(segment) < len(value)):
            value = value[int(segment)]
        else:
            return None
    return value


class _Literal:
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value

    def evaluate(self, context):
        return self.value


class _Path:
    __slots__ = ("root", "segments")

    def __init__(self, root, segments):
        self.root = root
        self.segments = segments

    def evaluate(self, context):
        return lookup(context.get(self.root), self.segments)


class _Secret:
    __slots__ = ("name", "position")

    def __init__(self, name, position):
        self.name = name
        self.position = position

    def evaluate(self, context):
        resolver = context.get("secret")
        if not callable(resolver):
            raise TemplateError(self.position, "a secret cannot be read here")
        value = resolver(self.name)
        if not isinstance(value, str):
            raise TemplateError(self.position, "the secret has no value")
        return value


def _epoch_seconds(value, name, position):
    seconds = None
    if _is_number(value):
        if math.isfinite(value):
            seconds = value
    elif isinstance(value, str) and _EPOCH_TEXT.fullmatch(value):
        seconds = int(value)
    if seconds is None or not 0 <= seconds <= MAX_EPOCH:
        raise TemplateError(position, "%s needs a time in epoch seconds" % name)
    return seconds


def _sendable(text, position):
    """``text``, refused when it holds a lone surrogate that UTF-8 cannot carry."""
    if _SURROGATE.search(text):
        raise TemplateError(position, _SURROGATE_REASON)
    return text


def _json_escape(text):
    """The inside of a JSON string for ``text``: the quotes are not included.

    Only ``"``, ``\\`` and control characters are escaped; other characters
    stay as they are, except a lone surrogate, which could not be sent.
    """
    inner = json.dumps(text, ensure_ascii=False)[1:-1]
    return _SURROGATE.sub(lambda match: "\\u%04x" % ord(match.group()), inner)


class _Filter:
    __slots__ = ("name", "argument", "position")

    def __init__(self, name, argument, position):
        self.name = name
        self.argument = argument
        self.position = position

    def apply(self, value):
        name = self.name
        if name == "default":
            return self.argument if to_text(value) == "" else value
        if name == "urlencode":
            return urllib.parse.quote(_sendable(to_text(value), self.position), safe="")
        if name == "base64":
            text = _sendable(to_text(value), self.position)
            return base64.b64encode(text.encode("utf-8")).decode("ascii")
        if name == "json":
            return _json_escape(to_text(value))
        seconds = _epoch_seconds(value, name, self.position)
        if name == "epoch":
            return str(int(seconds))
        if name == "epoch_ms":
            # Rounded, not truncated: 1.001 * 1000 is 1000.9999... in binary.
            return str(int(round(seconds * 1000)))
        moment = datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
        try:
            if name == "iso8601":
                return moment.strftime(_TIME_FORMAT)
            return moment.strftime(self.argument)
        except (ValueError, OverflowError):
            raise TemplateError(self.position, "the time cannot be formatted")


# The roots that hold a secret when used alone: a login or OAuth token, and the account's password.
# ${username}, ${signature} and ${state.*} are not secrets, and masking them would blank plain text.
SECRET_ROOTS = ("token", "password")
# The filters whose output is still the secret's own text in another spelling. Any other filter
# (a time filter; ``default`` when it gives its own text) makes text that is not the secret, so a
# chain stops being reported there.
ENCODING_FILTERS = ("urlencode", "base64", "json")


class _Value:
    """An operand and the filters applied to it, left to right."""
    __slots__ = ("operand", "filters", "position")

    def __init__(self, operand, filters, position):
        self.operand = operand
        self.filters = filters
        # Of the operand, for an error about the text the whole placeholder gives.
        self.position = position

    def _holds_a_secret(self):
        operand = self.operand
        return isinstance(operand, _Secret) or (
            isinstance(operand, _Path) and operand.root in SECRET_ROOTS and not operand.segments)

    def render(self, context):
        value = self.operand.evaluate(context)
        # The resolver of a run takes each encoding of a secret (``encoded``), so an API that
        # echoes ${secret:k|base64|base64|base64} is masked: the redactor cannot guess a chain.
        report = None
        if self._holds_a_secret():
            try:
                report = context.get("secret").encoded
            except AttributeError:
                pass  # a plain function (the save-time sample, a test): nothing to tell
        for item in self.filters:
            before = value
            value = item.apply(value)
            if isinstance(value, str) and len(value) > MAX_RENDERED_LENGTH:
                raise TemplateError(item.position, "the value is longer than %d characters "
                                    "after this filter" % MAX_RENDERED_LENGTH)
            if report is not None:
                if item.name == "default" and value is before:
                    pass  # the secret was not empty: default left it as it was
                elif item.name not in ENCODING_FILTERS:
                    report = None
                elif callable(report) and isinstance(value, str):
                    report(value)
        return _sendable(to_text(value), self.position)


class _If:
    __slots__ = ("condition", "then", "otherwise")

    def __init__(self, condition, then, otherwise):
        self.condition = condition
        self.then = then
        self.otherwise = otherwise

    def render(self, context):
        if self.condition.test(context):
            return self.then.render(context)
        return self.otherwise.render(context) if self.otherwise is not None else ""


class _Compare:
    __slots__ = ("left", "op", "right")

    def __init__(self, left, op, right):
        self.left = left
        self.op = op
        self.right = right

    def test(self, context):
        left = self.left.evaluate(context)
        right = self.right.evaluate(context)
        if self.op in ("==", "==="):
            return equal(left, right)
        if self.op in ("!=", "!=="):
            return not equal(left, right)
        return ordered(left, right, self.op)


class _Not:
    __slots__ = ("item",)

    def __init__(self, item):
        self.item = item

    def test(self, context):
        return not self.item.test(context)


class _All:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = items

    def test(self, context):
        return all(item.test(context) for item in self.items)


class _Any:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = items

    def test(self, context):
        return any(item.test(context) for item in self.items)


# ---------------------------------------------------------------- parser

class _Parser:
    """One placeholder or one standalone condition, from ``start``."""

    def __init__(self, text, start, closing):
        self.text = text
        self.pos = start
        self.begin = start
        # True inside ${...}: the end of the text means an unclosed placeholder.
        self.closing = closing
        self.nodes = 0
        self.depth = 0
        self.uses = []
        # [(root, position)] of each path with a field after the root, so a
        # caller can refuse one on a root that has no fields (a number).
        self.field_uses = []
        # [(root, position)] of each path with more than one field after the
        # root, for a root whose values have no fields of their own.
        self.deep_uses = []
        self.secret_names = []

    # -- helpers

    def fail(self, reason, at=None):
        raise TemplateError((self.pos if at is None else at) + 1, reason)

    def at_end(self):
        return self.pos >= len(self.text)

    def node(self):
        self.nodes += 1
        if self.nodes > MAX_NODES:
            self.fail("too many parts; a placeholder holds at most %d" % MAX_NODES)

    def enter(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            self.fail("nested more than %d levels deep" % MAX_DEPTH)

    def leave(self):
        self.depth -= 1

    def space(self):
        text, pos = self.text, self.pos
        while pos < len(text) and text[pos] in " \t":
            pos += 1
        self.pos = pos
        if pos - self.begin > MAX_PLACEHOLDER_LENGTH:
            self.fail("longer than %d characters" % MAX_PLACEHOLDER_LENGTH, self.begin)

    def need(self):
        """Skip space; fail when the text has ended."""
        self.space()
        if self.at_end():
            if self.closing:
                self.fail("the placeholder is not closed; end it with }", self.begin)
            self.fail("the condition is incomplete")

    def keyword(self, word):
        self.space()
        match = _WORD.match(self.text, self.pos)
        if match and match.group() == word:
            self.pos = match.end()
            return True
        return False

    def expect(self, char, reason):
        self.need()
        if self.text[self.pos] != char:
            self.fail(reason)
        self.pos += 1

    # -- strings

    def string(self):
        """A quoted string; returns the text and each character's position."""
        text = self.text
        quote = text[self.pos]
        start = self.pos
        self.pos += 1
        chars, where = [], []
        while True:
            if self.pos >= len(text):
                self.fail("the quoted text is not closed", start)
            if self.pos - start > MAX_PLACEHOLDER_LENGTH:
                self.fail("longer than %d characters" % MAX_PLACEHOLDER_LENGTH, self.begin)
            char = text[self.pos]
            if char == quote:
                self.pos += 1
                return "".join(chars), where
            if ord(char) < 32 or ord(char) == 127:
                self.fail("quoted text must not hold a line break or control character")
            if char == "\\":
                nxt = text[self.pos + 1:self.pos + 2]
                if nxt not in ("\\", "'", '"') or nxt == "":
                    self.fail("a backslash must be followed by \\, ' or \"")
                where.append(self.pos)
                chars.append(nxt)
                self.pos += 2
                continue
            where.append(self.pos)
            chars.append(char)
            self.pos += 1

    # -- operands

    def operand(self, allow_secret=True):
        self.need()
        self.node()
        text = self.text
        char = text[self.pos]
        start = self.pos
        if char in "'\"":
            value, _ = self.string()
            return _Literal(value)
        if char.isascii() and (char.isdigit() or char == "-"):
            match = _NUMBER.match(text, self.pos)
            if not match:
                self.fail("not a valid number")
            if len(match.group()) > MAX_NUMBER_LENGTH:
                self.fail("the number is longer than %d characters" % MAX_NUMBER_LENGTH)
            self.pos = match.end()
            literal = match.group()
            return _Literal(float(literal) if "." in literal else int(literal))
        if not (char.isascii() and (char.isalpha() or char == "_")):
            self.fail("expected a value here")
        word = _WORD.match(text, self.pos).group()
        if word in LITERAL_WORDS:
            self.pos += len(word)
            return _Literal(LITERAL_WORDS[word])
        if word in KEYWORDS:
            self.fail("this word is reserved and cannot be a name")
        named_secret = word == "secret" and text[self.pos + 6:self.pos + 7] == ":"
        if word == "secret" and not named_secret and self.closing:
            # Inside ${...} the root secret is always the secret resolver, so a
            # bare ${secret} (or ${secret.x}) read the function as a value,
            # which passed saving and failed every run. A standalone condition
            # (last_page_expression) is evaluated on a response body, where
            # secret is an ordinary field name and keeps working.
            self.fail("a secret needs a name: write ${secret:<name>}", start)
        if named_secret:
            if not allow_secret:
                self.fail("a secret cannot be used in a condition")
            self.pos += 7
            match = _SECRET_NAME.match(text, self.pos)
            if not match or len(match.group()) > MAX_SECRET_NAME_LENGTH:
                self.fail("a secret name is 1 to %d letters, digits, . _ or -"
                          % MAX_SECRET_NAME_LENGTH)
            self.pos = match.end()
            self.uses.append(("secret", start + 1))
            self.secret_names.append(match.group())
            return _Secret(match.group(), start + 1)
        segments = []
        self.pos += len(word)
        root = word
        if root.startswith("__"):
            self.fail("a name must not start with __", start)
        while self.pos < len(text) and text[self.pos] == ".":
            self.pos += 1
            match = _WORD.match(text, self.pos)
            if not match:
                self.fail("expected a name after the dot")
            if match.group().startswith("__"):
                self.fail("a name must not start with __")
            segments.append(match.group())
            self.pos = match.end()
        self.uses.append((root, start + 1))
        if segments:
            self.field_uses.append((root, start + 1))
        if len(segments) > 1:
            self.deep_uses.append((root, start + 1))
        return _Path(root, tuple(segments))

    def value(self):
        position = self.pos + 1
        operand = self.operand()
        filters = []
        while True:
            self.space()
            if self.at_end() or self.text[self.pos] != "|":
                break
            self.pos += 1
            self.need()
            self.node()
            filters.append(self.filter())
        return _Value(operand, filters, position)

    def filter(self):
        start = self.pos
        match = _WORD.match(self.text, self.pos)
        name = match.group() if match else ""
        if name not in FILTERS:
            self.fail("unknown filter; the filters are urlencode, base64, json, epoch, epoch_ms, "
                      "iso8601, strftime and default")
        self.pos = match.end()
        self.space()
        opens = not self.at_end() and self.text[self.pos] == "("
        if name not in ARGUMENT_FILTERS:
            if opens:
                self.fail("%s takes no argument" % name)
            return _Filter(name, None, start + 1)
        if not opens:
            self.fail('%s needs a quoted argument, for example %s("...")' % (name, name))
        self.pos += 1
        self.need()
        if self.text[self.pos] not in "'\"":
            self.fail("the argument must be quoted text")
        argument, where = self.string()
        self.expect(")", "expected ) after the argument")
        if name == "strftime":
            self.check_pattern(argument, where)
        return _Filter(name, argument, start + 1)

    def check_pattern(self, pattern, where):
        if len(pattern) > MAX_PATTERN_LENGTH:
            self.fail("the pattern is longer than %d characters" % MAX_PATTERN_LENGTH, where[0])
        index = 0
        while index < len(pattern):
            if pattern[index] == "%":
                follower = pattern[index + 1:index + 2]
                if not follower or follower not in STRFTIME_DIRECTIVES:
                    self.fail("this time directive is not supported; use one of %s"
                              % " ".join("%" + c for c in STRFTIME_DIRECTIVES), where[index])
                index += 2
            else:
                index += 1

    # -- conditions

    def condition(self):
        items = [self.conjunction()]
        while self.keyword("or"):
            items.append(self.conjunction())
        return items[0] if len(items) == 1 else _Any(items)

    def conjunction(self):
        items = [self.negation()]
        while self.keyword("and"):
            items.append(self.negation())
        return items[0] if len(items) == 1 else _All(items)

    def negation(self):
        self.need()
        self.node()
        if self.keyword("not"):
            self.enter()
            item = _Not(self.negation())
            self.leave()
            return item
        if self.text[self.pos] == "(":
            self.pos += 1
            self.enter()
            item = self.condition()
            self.expect(")", "expected ) to close the bracket")
            self.leave()
            return item
        return self.comparison()

    def comparison(self):
        self.node()
        start = self.pos
        left = self.operand(allow_secret=False)
        self.space()
        match = _OPERATOR.match(self.text, self.pos)
        if not match:
            if self.text[self.pos:self.pos + 1] == "=":
                self.fail("use == to compare")
            self.fail("expected a comparison such as x == null", start)
        self.pos = match.end()
        return _Compare(left, match.group(), self.operand(allow_secret=False))

    # -- placeholder

    def placeholder(self):
        """Parse ``${...}`` at ``self.pos``; returns the node."""
        self.pos += 2
        self.need()
        self.node()
        if self.keyword("if"):
            condition = self.condition()
            if not self.keyword("then"):
                self.fail("expected then after the condition")
            then = self.value()
            otherwise = self.value() if self.keyword("else") else None
            node = _If(condition, then, otherwise)
        else:
            node = self.value()
        self.need()
        if self.text[self.pos] != "}":
            self.fail("expected } to end the placeholder")
        self.pos += 1
        return node


# ------------------------------------------------------------- public API

class Template:
    """A parsed text with placeholders. ``render(context)`` returns text."""

    def __init__(self, parts, root_uses, field_uses=(), deep_uses=(), secret_names=()):
        self.parts = parts
        # The <name> of every ${secret:<name>}, a branch no run has taken included.
        self.secret_names = frozenset(secret_names)
        self.deep_uses = list(deep_uses)
        # [(root name, 1-based position)] in the order they appear, so a
        # caller can refuse a root with the position of its first use.
        self.root_uses = root_uses
        self.roots = {name for name, _ in root_uses}
        self.field_uses = list(field_uses)
        self.has_placeholders = any(not isinstance(p, str) for p in parts)

    def render(self, context):
        return "".join(part if isinstance(part, str) else part.render(context)
                       for part in self.parts)

    def literal_prefix(self):
        """The literal text before the first placeholder."""
        return self.parts[0] if self.parts and isinstance(self.parts[0], str) else ""

    def with_placeholders_as(self, fill):
        """The text with each placeholder replaced by ``fill``, for the checks
        that apply to the shape of the text (a URL) rather than its values."""
        return "".join(part if isinstance(part, str) else fill for part in self.parts)


class Condition:
    """A parsed condition. ``evaluate(context)`` returns True or False."""

    def __init__(self, node, root_uses, field_uses=()):
        self.node = node
        self.root_uses = root_uses
        self.roots = {name for name, _ in root_uses}
        self.field_uses = list(field_uses)

    def evaluate(self, context):
        return self.node.test(context)


def parse_template(text):
    """Parse a text with ``${...}`` placeholders; raises ``TemplateError``.

    ``$${`` is a literal ``${``; a ``$`` not followed by ``{`` is literal text,
    so existing URLs with a ``$`` in them are unchanged.
    """
    parts, literal, uses, field_uses, deep_uses, secret_names = [], [], [], [], [], []
    count = 0
    index = 0
    while index < len(text):
        found = text.find("$", index)
        if found < 0:
            literal.append(text[index:])
            break
        literal.append(text[index:found])
        if text.startswith("$${", found):
            literal.append("${")
            index = found + 3
        elif text.startswith("${", found):
            count += 1
            if count > MAX_PLACEHOLDERS:
                raise TemplateError(found + 1, "more than %d placeholders" % MAX_PLACEHOLDERS)
            if literal:
                parts.append("".join(literal))
                literal = []
            parser = _Parser(text, found, closing=True)
            parts.append(parser.placeholder())
            uses.extend(parser.uses)
            field_uses.extend(parser.field_uses)
            deep_uses.extend(parser.deep_uses)
            secret_names.extend(parser.secret_names)
            index = parser.pos
        else:
            literal.append("$")
            index = found + 1
    if literal:
        parts.append("".join(literal))
    return Template([p for p in parts if p != ""], uses, field_uses, deep_uses, secret_names)


def parse_condition(text):
    """Parse a standalone condition such as ``state.more == false and n < 5``."""
    if len(text) > MAX_PLACEHOLDER_LENGTH:
        raise TemplateError(MAX_PLACEHOLDER_LENGTH + 1,
                            "longer than %d characters" % MAX_PLACEHOLDER_LENGTH)
    parser = _Parser(text, 0, closing=False)
    node = parser.condition()
    parser.space()
    if not parser.at_end():
        parser.fail("unexpected text after the condition")
    return Condition(node, parser.uses, parser.field_uses)
