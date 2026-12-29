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

"""The test run of a collector, without the Splunk parts: what the request may say, what the
answer may show, and how a secret is kept out of it.

A test run sends the collector's real requests and shows what was sent and received. Everything it
shows passes through this module on the server, before it leaves splunkd: the browser is never
trusted to hide anything. No splunklib import, so it is unit tested without Splunk; the run
itself is in restcollector_testrun and the endpoint's script in restcollector_testrun_rest.

The rule for every text shown (a URL, a header value, a request body, a sample record, a message):
the values of the account's secrets are replaced first, then the fields whose *names* say they hold
a secret, then the text is cut to ``MAX_TEXT`` characters. In that order, so a secret that straddles
the cut can never be shown in part. In all but a header value the names include those of the
parameters of a link held in the text: a third party's token in a next-page URL is a secret the
account does not store. In a request body and a sample record they are also those of XML elements
and attributes, and a string of a JSON text is read for all of these, and for the JSON and the
"name: value" pairs in it, up to ``MAX_STRINGS_DEEP`` strings deep.

Must remain valid on Python 3.9 as well as 3.13.
"""

import bisect
import json
import re
import urllib.parse

import restcollector_accountscore as accountscore
import restcollector_auth_core as auth_core
import restcollector_collectorscore as collectorscore
import restcollector_core as core
import restcollector_resultscore as resultscore
import restcollector_validation as validation
from restcollector_statecore import RequestError, error_payload

MASK = auth_core.MASK
# Shared with the events a real run indexes (restcollector_resultscore): one rule for what a header
# shows, so a test run and an index can never disagree about it.
ALLOWED_HEADERS = resultscore.ALLOWED_HEADERS
MAX_TEXT = resultscore.MAX_TEXT
MAX_HEADERS_SHOWN = resultscore.MAX_HEADERS_SHOWN
_clean = resultscore._clean
redact_text = resultscore.redact_text
truncate = resultscore.truncate
_printable = resultscore._printable
mask_headers = resultscore.mask_headers
# The whole test, from the first secret read to the last request: Splunk Web gives up on a splunkd
# call after about 30 seconds, and a longer test would fail without a clear message.
TIME_LIMIT = 25
MAX_ITEMS = 3
MAX_PAGES = 2
MAX_RECORDS = 20
MAX_EXCHANGES = 40
MAX_MESSAGES = 20
MAX_EPOCH = 4102444800  # 2100-01-01: far enough, and small enough for every converter
ENDPOINT_KEYS = ("name", "settings", "earliest", "latest")

# A field (of a body, a query string, a link held in a value, or a sample record) whose name holds
# one of these, ignoring case and treating - as _, is hidden: a secret the account does not store is
# still a secret.
SENSITIVE_PARTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization")

HIDDEN_DEPTH = "(hidden: too deeply nested to be checked for secrets)"
FORBIDDEN = ("You can see the collectors but not test them: only the admin and sc_admin roles, or "
             "a role with the admin_all_objects capability, can test collectors.")
NO_SESSION = "Sign in to Splunk to test a collector."
LIMIT_NOTE = "The test stopped at its %d-second limit." % TIME_LIMIT
# The failure of a request the test's limit ended: request_timeout did not, so it is not named.
LIMIT_ERROR = "the server did not answer before the test's %d-second limit" % TIME_LIMIT

STAGES = {"login_url": "authentication", "token_uri": "authentication",
          "refresh_url": "authentication", "discover_url": "discover"}


def stage_of(setting):
    """``authentication``, ``discover`` or ``collect``: which part of a run a request belongs to."""
    return STAGES.get(setting, "collect")


# ---------------------------------------------------------------- request

def parse_time(value, field):
    """An epoch second from a request: a whole number (or its digits as text) from 0 to
    ``MAX_EPOCH``. Anything else is refused by name; never a float, ``1e3``, a sign, a space or a
    digit that is not ASCII."""
    if isinstance(value, bool) or not (isinstance(value, int) or (
            isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value))):
        raise RequestError(400, "%s must be a whole number of seconds since 1970 (epoch time)." % field)
    number = int(value)
    if not 0 <= number <= MAX_EPOCH:
        raise RequestError(400, "%s must be between 0 and %d seconds since 1970 (epoch time)."
                           % (field, MAX_EPOCH))
    return number


def parse_request(body):
    """``(name, settings, earliest, latest)`` from a POST body, or ``RequestError``. ``name`` and
    ``settings`` are each None when absent; at least one is there."""
    if body is None or body == "":
        raise RequestError(400, "Send a JSON object with the collector's name, its settings, or both.")
    data = accountscore.parse_body(body, collectorscore.MAX_SAVE_BYTES)
    for key in data:
        if not isinstance(key, str) or key not in ENDPOINT_KEYS:
            # The key is the caller's own text: print only what is safe to show.
            shown = key if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key) else "A key"
            raise RequestError(400, "%s is not accepted: send only name, settings, earliest and latest."
                               % shown)
    name = data.get("name")
    settings = data.get("settings")
    if name is None and settings is None:
        raise RequestError(400, "Send the collector's name (a saved collector), its settings (one "
                                "not saved yet), or both.")
    if name is not None:
        collectorscore.check_name(name)
    if settings is not None and not isinstance(settings, dict):
        raise RequestError(400, "settings must be an object of setting names and text values.")
    earliest = parse_time(data["earliest"], "earliest") if data.get("earliest") is not None else None
    latest = parse_time(data["latest"], "latest") if data.get("latest") is not None else None
    return name, settings, earliest, latest


def test_range(earliest, latest, previous, now, interval):
    """``(earliest, latest)`` the test asks for. Both given: as given. Only earliest: up to now.
    Only latest: one interval back from it. Neither: what the collector's next run would cover
    (from its checkpoint, ``previous``, or one interval ending now)."""
    now = int(now)
    if earliest is not None and latest is not None:
        if earliest >= latest:
            raise RequestError(400, "earliest must be before latest.")
        return earliest, latest
    if earliest is not None:
        if earliest >= now:
            raise RequestError(400, "earliest must be before now when latest is not given.")
        return earliest, now
    if latest is not None:
        if latest <= 0:
            # Nothing comes before 1970: the range would be empty.
            raise RequestError(400, "latest must be after 0 (1970-01-01) when earliest is not given.")
        return max(0, latest - int(interval)), latest
    return core.time_range(previous, now, interval)


# -------------------------------------------------------------- redaction

# ``"key": value``, ``'key': value``, ``key: value`` or ``key=value`` of text that is not valid
# JSON or a query string (a near miss a template built, a plain-text or XML answer, a string of a
# JSON document). The value is a
# quoted string; or, after ``:``, the rest of the line up to the next separator, so ``Authorization:
# Bearer abc`` hides both words; or, after ``=``, the run of characters up to the next space or
# separator. A password may hold a separator too: ``_separator_spans`` hides what stands behind one.
# Each quoted form stops at its own closing quote and a bare key cannot start inside a word, so the
# scan stays linear on hostile text.
_PAIR_HEAD = (r'(?P<head>(?:"(?P<dkey>(?:[^"\\]|\\.){1,200})"'
              r"|'(?P<skey>(?:[^'\\]|\\.){1,200})'"
              r'|(?<![\w.-])(?P<bkey>[A-Za-z_][\w.-]{0,199}))'
              r'\s*(?:(?P<colon>:)|=)[ \t]*)')
_PAIR_VALUE = (r'(?P<quoted>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'
               r'|(?(colon)[^,;&}\]<>\r\n]+|[^\s,;&}\]<>]+)')
_PAIR = re.compile(_PAIR_HEAD + "(?P<value>" + _PAIR_VALUE + ")")
# The same, and a pair with nothing before the separator: ``password=&abc``.
_PAIR_OR_NONE = re.compile(_PAIR_HEAD + "(?P<value>" + _PAIR_VALUE + r"|(?=[,;&}\]<>]))")
# The name alone, and a value in quotes that ends.
_NAME = re.compile(_PAIR_HEAD)
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
# What ``_whole_spans`` looks for behind a name: a list or an object (``Token(id=5)`` and a tuple too), a string
# in quotes, also with the prefix Python prints (``b'...'``), or a value as Ruby, Perl and PHP print it: ``"name" => "value"``.
# Nothing stands between the name of an object and its bracket: ``token=abc (code=401)`` is a value and a remark.
_CALL_HEAD = r"[\w.$\\]*\("
# As Java prints one: ``Token[id=5, key=x]``, ``Token{id=5}``.
_JAVA_HEAD = r"[\w.$]+[{\[](?=[A-Za-z_$][\w$]*=)"
_PREFIX = r"(?:[bB][rR]?|[rR][bB]?|[uU])"
_WHOLE = re.compile(r"[:=][ \t]*(?:[{\[]|(?i:array)\s*\(|" + _CALL_HEAD + "|" + _JAVA_HEAD + "|" + _PREFIX
                    + r"""?["'])|=[ \t]*>""")
_ARROW = re.compile(r">\s*")
# A bracket begins an object only before what one holds: a password may hold a ``(`` too.
_CALL = re.compile(_CALL_HEAD + r"""(?=\s*(?:[{\[(]|[\w.+-]*[ \t]?[,='"(]))|""" + _JAVA_HEAD)
_PREFIXED = re.compile(_PREFIX + r"""(?=["'])""")
# What stands before the bracket of a list or an object of PHP: ``Array``, ``User Object``, ``array(2)``. Its
# var_dump puts a ``&`` before the type of a value that is a reference.
_PHP_OPEN = re.compile(r"&?(?:array(?:\(\d+\))?|[\w\\]+ Object|object\([^()\r\n]{1,200}\)#\d+ \(\d+\))\s*(?=[({])",
                       re.IGNORECASE)
# The line such a list or object ends on, behind its closing bracket.
_PHP_CLOSED = re.compile(r"[,;]?[ \t]*(?:[\r\n]|\Z)")
# ``[name] => value`` of PHP's print_r, and ``["name"]=>`` with the value on the next line of its var_dump.
_PHP_NAME = re.compile(r"\[(?P<key>[^\[\]\r\n]{1,400})\][ \t]*=>[ \t]*"
                       r"(?:\r?\n[ \t]*(?=&?(?:string|int|float|bool|enum|array|object)\())?")
# What it adds to the name of a field that is not public: ``[name:protected]``, ``[name:Class:private]``.
_PHP_SCOPE = re.compile(r":(?:protected|[^:]*:private)\Z")
_PHP_TEXT = re.compile(r'&?string\(\d+\) "')
_PHP_TEXT_END = re.compile(r'"[ \t]*(?=[\r\n]|\Z)')
_LINE_END = re.compile(r"[\r\n]|\Z")
# The name before it. One whose quote is escaped is read where its string is, by _json_string_spans.
_WHOLE_NAME = re.compile(r"""(?!(?<=\\)["'])""" + _PAIR_HEAD)
_WHOLE_QUOTED = re.compile(r""""(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""", re.DOTALL)
# ``name:`` or ``name=``, the name in quotes or bare: after a separator it says that another field
# begins. The name is at most 200 characters, as a key of ``_PAIR`` is.
_NEXT_FIELD = r"""\s*(?:"(?:[^"\\]|\\.){1,200}"|'(?:[^'\\]|\\.){1,200}'|[A-Za-z_][\w.-]{0,199})\s*[:=]"""
# A closing tag, or a line break of HTML. Other opening tags are not listed: a password may hold ``<``.
_END_TAG = r"<(?:/[^\W\d][\w.:-]{0,199}\s*|[bB][rR]\s*/?)>"
# Where a value may end besides a line break (or, after ``=``, white space): at a ``,``, ``;`` or
# ``&`` (also as XML writes it) before another field, at such a tag, or in a ``run`` of closing
# brackets, which ``_value_stop`` looks into. A run is one match, so ``}}}}`` is read once.
_STOP = (r"[,;&](?=(?:(?<=&)(?:amp|#38|#[xX]26);)?" + _NEXT_FIELD + r")"
         r"|(?=" + _END_TAG + r")<"
         r"""|(?P<run>[}\]>][}\])"'>]*)""")
_STOPS = {":": re.compile(r"[\r\n]|" + _STOP), None: re.compile(r"\s|" + _STOP)}
# What follows the run of a ``}`` or ``]`` that closes something, rather than standing in a password.
_AFTER_BRACKET = re.compile(r"[,;.]?(?:\s|\Z)|" + _END_TAG + r"|[,;&](?:[{\[]|" + _NEXT_FIELD + ")")
# The brackets counted before a name. A ``<`` counts only where a tag can begin.
_BRACKET = re.compile(r"[{}\[\]>]|<(?=[/?A-Za-z_])")
_OPENER = {"}": "{", "]": "[", ">": "<"}
# A word that makes a name sensitive, wherever ``sensitive`` would see one.
_SENSITIVE_WORD = re.compile("(?=%s)" % "|".join(part.replace("_", "[_-]") for part in SENSITIVE_PARTS), re.IGNORECASE)
# ``<password>value</password>`` (any namespace prefix, any attributes) of an XML or HTML text; what
# of such an element is hidden is in ``_element_spans``.
# A name may begin with any letter, as a JSON field's may. A tag is read however long its attributes
# are: a long ``password="..."`` in it is shortened to the mask, and what follows would then show
# within ``MAX_TEXT``. A run of anything but ``<`` and ``>`` is read once, so that stays linear.
_ELEMENT_NAME = r"[^\W\d][\w.:-]{0,199}"
_ELEMENT_CLOSE = re.compile(r"</(?P<closes>" + _ELEMENT_NAME + r")\s*>")
_ELEMENT_TAG = re.compile(r"<(?P<tag>" + _ELEMENT_NAME + r")(?:\s[^<>]*|/)?>|" + _ELEMENT_CLOSE.pattern)
# An opening tag as the other rules leave it: ``<token:Value a="1">`` reads as a pair, and is
# ``<token:********>`` by the time ``_unended_spans`` sees it.
_ELEMENT_OPEN = re.compile(r"<(?:(?P<tag>[A-Za-z_][\w.:-]{0,199})(?:\s[^<>]{0,2000})?"
                           r"|[A-Za-z_][\w.-]{0,199}:" + re.escape(MASK) + r"[^<>]{0,2000})>")
_CDATA = "<![CDATA["
# What the search for an element's own closing tag stops at: a CDATA section, comment or instruction,
# whose end it then looks for, and a tag. An opening tag is only its name here: whatever its
# attributes hold, it opens an element unless ``_ELEMENT_EMPTY`` says otherwise.
_SKIPPED = {_CDATA: "]]>", "<!--": "-->", "<?": "?>"}
_SKIP = re.compile("|".join(re.escape(opener) for opener in _SKIPPED))
_ELEMENT_INNER = re.compile(r"(?P<skip>" + _SKIP.pattern + r")|<(?P<tag>" + _ELEMENT_NAME + r")(?=[\s/>])|"
                            + _ELEMENT_CLOSE.pattern)
# ``<token/>``, ``<token a="1>2" />``: a ``>`` or ``/>`` in quotes does not end the tag.
_ELEMENT_EMPTY = re.compile("<" + _ELEMENT_NAME + r"""(?:\s(?:[^<>"']|"[^"<]*"|'[^'<]*'){0,2000})?/>""")
# A tag that can have attributes. White space must follow the name: ``<https://h/x?token=abc>`` is a link.
_TAG = re.compile(r"<\??" + _ELEMENT_NAME + r"(?=\s)")
_TAG_PART = re.compile(r"""[^<>"']+|"[^"]*"|'[^']*'""")
_TAG_END = re.compile(r"[<>]|\Z")
_ATTRIBUTE = re.compile(r"""(?<![^\s"'])(?P<name>[^\s=<>"'/?&#;]+)\s*=\s*"""
                        r"""(?:(?P<quote>["'])|(?P<bare>[^\s<>"'][^\s<>]*))""")
# What ends a JSON string, or starts an escape in it.
_JSON_STOP = re.compile(r'["\\]')
# What follows the closing quote of a field's name, a value that is neither a string nor a list or an object,
# and what is looked at to find the end of one of those.
_JSON_COLON = re.compile(r"\s*:\s*")
_JSON_SCALAR = re.compile(r"[^\s,}\]]*")
_JSON_PART = re.compile(r"""["'\\{}\[\]()]""")
_JSON_CLOSER = {"{": "}", "[": "]"}
_CLOSER = dict(_JSON_CLOSER, **{"(": ")"})
# An apostrophe opens a string, as Python writes one, only where a name or a value can begin (not in ``it's``), and
# behind the prefix of one there: ``b'...'``. A look back has one length, so each length has its own.
_BEGINS = r"(?<=[ \t\r\n{\[(,:=>]"
_STRING_OPEN = re.compile("(?:" + _BEGINS + ")|" + _BEGINS + "[bBrRuU])|" + _BEGINS + "(?:[bB][rR]|[rR][bB])))'")
# How many JSON texts, each in a string of the one before, are read: a string that holds more is hidden.
MAX_STRINGS_DEEP = 8
# A string holds no name with a value, no link, no tag and no other text to read unless one of these
# stands in it with something behind it: ``?token=``, cut at the quote of its value, has nothing to hide.
_JSON_HOLDS = re.compile(r"[=:<%\\](?=[\s\S])")
# One character of a JSON string that is written as several.
_JSON_ESCAPE = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.")
# The escapes of two characters that do not stand for the second of them.
_JSON_SHORT = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
# A quote behind a backslash does not end a value, as in ``_PAIR``.
_ATTRIBUTE_END = {'"': re.compile(r'(?<!\\)"'), "'": re.compile(r"(?<!\\)'")}
_FORM = re.compile(r"[^=&\s]+=[^&\s]*(?:&[^=&\s]+=[^&\s]*)*")
# The start of a field of such a text whose value is in quotes, whatever its name is made of
# (``a[token]``, ``pass%77ord``: no key of ``_PAIR``). The value is only looked at, so that a
# harmless one does not take the next field with it.
_FORM_QUOTED = re.compile(r"(?<![^&;])(?P<key>[^=&;]*=|[^=:&;]*:)"
                          r"""(?=(?P<value>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'))""")
_FORM_END = re.compile(r"[&;]|\Z")

# The parameters of a link inside any text: a URL in a JSON value, an XML attribute, plain text, or
# encoded inside another parameter. The link itself is not parsed: it may be relative, a fragment,
# or part of a text that is no URL at all. A parameter starts at ``?``, ``&``, ``;`` or ``#``, as
# the character itself, percent-encoded (``%3F``, ``%253F``: up to nine times over, a bound that
# keeps the regex engine's memory small), or written as a JSON ``\u00xx`` escape.
_SEPARATOR = r"(?:[?&;#]|%(?:25){0,8}(?:3[Ff]|26|23|3[Bb])|\\u00(?:3[Ff]|26|23|3[Bb]))"
# ``name=``. A name cannot hold a separator, so each one is read once and the scan stays linear. It
# is at most 200 characters, as a key of ``_PAIR`` is: the regex engine keeps state for each one,
# hundreds of megabytes for a response that is one long run with no ``=``.
# ``level`` says how often the ``=`` was percent-encoded (None: not at all). Some HTML escapers write
# ``=`` as a character reference.
_LINK_HEAD = re.compile(
    # A value can also be a bare query string, "access_token=abc&page=2".
    r"(?:" + _SEPARATOR + r"|\A(?=[\w.\[\]%+-]+=))"
    r"(?P<name>(?:(?!" + _SEPARATOR + r"|%(?:25){0,8}3[Dd]|\\u003[Dd])[^\s\"<>=]){1,200})"
    r"(?:=|%(?P<level>(?:25){0,8})3[Dd]|\\u003[Dd]|&#(?:61|[xX]3[dD]);)")
# Where a parameter's value stops. ``?``, ``/``, ``=`` and ``,`` do not end one (all are legal in a
# query), and an apostrophe only where it closes a quoted attribute or string, a ``)`` only as the
# last of a word, ``]]>`` as the end of a CDATA section. An encoded ``&``, ``#`` or ``;`` (``level``
# is its depth) ends only a value whose ``=`` was encoded as often or more: in ``token=ab%26cd`` it
# is part of the token. ``part`` is no end: a ``/``, ``=`` or ``+`` of the value that an HTML escaper
# wrote as a character reference.
_LINK_END = re.compile(
    r"(?P<part>&#(?:4[37]|61|[xX](?:2[bBfF]|3[dD]));)"
    r"""|[\s&;#"<>]|\\"|\\u00(?:26|23|3[Bb])|'(?=[\s>}\]]|,\s|/>|\Z)|\)(?=:?(?:\s|\Z))|\]\]>"""
    r"|%(?P<level>(?:25){0,8})(?:26|23|3[Bb])")

# A parameter's value in double quotes, which no URL holds as they are: ``/x?token="abc"``. A quote
# before one of these characters closes the string the link stands in: ``href="/x?token=" id="a"``.
_LINK_QUOTED = re.compile(r"""(?P<open>\\?")(?![\s"',:;&)}\]\\])[^"\r\n<>]*?(?P=open)""")


def sensitive(name):
    """True when a field's name says it holds a secret."""
    if not isinstance(name, str):
        return False
    text = name.lower().replace("-", "_")
    return any(part in text for part in SENSITIVE_PARTS)


def _mask_pairs(text):
    """``a=1&token=2`` (or ``a=1;token=2``, the older separator a server may still read) with the
    value of every sensitive name replaced, the rest as it was."""
    parts = []
    for part in re.split(r"([&;])", text):
        key, sep, _value = part.partition("=")
        if sep and sensitive(urllib.parse.unquote_plus(key)):
            part = key + sep + MASK
        parts.append(part)
    return "".join(parts)


def _mask_quoted(text):
    """A text that may be a form, with every field of a sensitive name and a quoted value replaced: a
    secret in quotes may hold a ``&``, where ``_mask_pairs`` would cut it and show its end."""
    parts = []
    done = 0
    for field in _FORM_QUOTED.finditer(text):
        if field.start() >= done and sensitive(urllib.parse.unquote_plus(field.group("key"))):
            parts.extend((text[done:field.end()], MASK))
            # What follows the closing quote is part of the field, as it is to ``_mask_pairs``.
            done = _FORM_END.search(text, field.end("value")).start()
    parts.append(text[done:])
    return "".join(parts)


def _decoded(name):
    """A parameter's name as a server would read it, however often it was percent-encoded."""
    for _round in range(5):
        plain = urllib.parse.unquote_plus(name)
        if plain == name:
            break
        name = plain
    return name


def _value_end(text, start, level):
    """Where the parameter value that begins at ``start`` stops; ``level`` as in ``_LINK_HEAD``."""
    # finditer, not a pattern for the value: it stops at the first end, however long the text is.
    for stop in _LINK_END.finditer(text, start):
        depth = stop.group("level")
        if stop.group("part"):
            continue
        # Encoded less often, it belongs to a link around this one, and ends this one too.
        if depth is None or (level is not None and len(depth) <= len(level)):
            return stop.start()
    return len(text)


def _replaced(text, spans):
    """``text`` with each ``(start, end)`` of ``spans``, which are in order, replaced by the mask."""
    parts = []
    done = 0
    for start, end in spans:
        parts.extend((text[done:start], MASK))
        done = end
    parts.append(text[done:])
    return "".join(parts)


def _joined(spans):
    """``spans`` in order, those that touch or overlap made one."""
    joined = []
    for start, end in sorted(spans):
        if joined and start <= joined[-1][1]:
            start, end = joined[-1][0], max(end, joined.pop()[1])
        joined.append((start, end))
    return joined


def _also(spans, more):
    """``spans``, which are joined, with those of ``more`` joined to them."""
    starts = [start for start, _end in spans]
    found = []
    for start, end in more:
        index = bisect.bisect_right(starts, start) - 1
        if index < 0 or end > spans[index][1]:
            found.append((start, end))
    return _joined(spans + found) if found else spans


def _carried(spans, earlier):
    """``spans`` of a text in which each of ``earlier`` had become the mask, as they stand in the text
    before that. A place inside a mask is given as where what it stands for begins: the caller joins
    these spans with ``earlier``, which hides the rest of it."""
    width = len(MASK)
    places = []
    gone = 0
    for start, end in earlier:
        places.append(start - gone)
        gone += end - start - width

    def before(position):
        index = bisect.bisect_right(places, position) - 1
        if index < 0:
            return position
        inside = position - places[index]
        if inside < width:
            return earlier[index][0]
        return earlier[index][1] + inside - width
    return [(before(start), before(end)) for start, end in spans]


def _link_spans(text):
    """``(start, end)`` of the value of every parameter of a sensitive name, wherever in the text a
    link holds one."""
    spans = []
    at = 0
    while True:
        head = _LINK_HEAD.search(text, at)
        if head is None:
            return spans
        # A harmless name keeps its value unread: that may be a link with a token of its own.
        at = head.end()
        if not sensitive(_decoded(head.group("name"))):
            continue
        start = at
        level = head.group("level")
        end = _value_end(text, start, level)
        if end > start and text[start] == "'":
            # token='abc': the opening quote stays, as the closing one does.
            start += 1
            end = _value_end(text, start, level)
        elif end == start:
            quoted = _LINK_QUOTED.match(text, start)
            if quoted:
                start, end = quoted.end("open"), quoted.end() - len(quoted.group("open"))
        # An empty value hides nothing, and ``token="a b"`` must not gain a mask before its quote.
        if end > start:
            spans.append((start, end))
            at = end


def _mask_links(text):
    """``text`` with the value of every parameter of a sensitive name replaced, wherever in the
    text a link holds one; the rest of each link stays readable."""
    return _replaced(text, _link_spans(text))


def _sections_end(text, at):
    """Where the run of CDATA sections, and plain text between and after them, that begins at
    ``at`` stops: at the next tag. A section that is never closed runs to the end of the text."""
    while text.startswith(_CDATA, at):
        closed = text.find("]]>", at + len(_CDATA))
        at = text.find("<", closed + 3) if closed >= 0 else -1
        if at < 0:
            return len(text)
    return at


def _element_close(text, opened):
    """The closing tag of the element whose opening tag is the match ``opened``, elements of the same
    name inside it counted, or None when the text has none."""
    depth, at = 1, opened.end()
    while True:
        found = _ELEMENT_INNER.search(text, at)
        if found is None:
            return None
        at = found.end()
        if found.group("skip"):
            # Tags in a CDATA section, a comment or an instruction are text.
            at = text.find(_SKIPPED[found.group("skip")], at)
            if at < 0:
                return None
        elif found.group("closes") == opened.group("tag"):
            depth -= 1
            if not depth:
                return found
        elif found.group("tag") == opened.group("tag") and not _ELEMENT_EMPTY.match(text, found.start()):
            depth += 1


def _skipped_parts(text):
    """``(starts, ends, unclosed)``: where every CDATA section, comment and instruction of the text
    begins and ends, up to the first that is never closed, and where that one begins (the end of the
    text when there is none). All behind it stands inside it."""
    starts, ends = [], []
    at = 0
    while True:
        found = _SKIP.search(text, at)
        if found is None:
            return starts, ends, len(text)
        end = text.find(_SKIPPED[found.group()], found.end())
        if end < 0:
            return starts, ends, found.start()
        starts.append(found.start())
        ends.append(end)
        at = end


def _add_span(spans, start, end):
    """Add ``(start, end)``, which ends behind every span there is, joined with those it overlaps."""
    while spans and spans[-1][1] > start:
        start = min(start, spans.pop()[0])
    spans.append((start, end))


def _element_spans(text, form):
    """``(start, end)`` of all that stands inside each XML element of a sensitive name, from its
    opening tag to its own closing tag, or to the end of the text when it is never closed: that cannot
    be told from an answer that was cut off. An opening tag is one wherever it stands, in a comment or
    a CDATA section too. ``form``: the text was read as a form."""
    spans = []
    # ``<token/>`` holds nothing, but HTML reads ``<token />abc</token>`` as an element: where those of
    # each name end, in order, until a closing tag that no opening tag accounts for. Well-formed XML has
    # one only as text of a comment, a CDATA section or an instruction. There it ends one that stands in
    # the same part (HTML embedded in a section), and none before that part.
    empty = {}
    skipped = None
    first, last = len(text) - len(text.lstrip()), len(text.rstrip())
    at = 0
    while True:
        # Each element is read once and the search goes on behind it, so the scan stays linear.
        opened = _ELEMENT_TAG.search(text, at)
        if opened is None:
            return spans
        at = start = opened.end()
        tag = opened.group("tag")
        if tag is None:
            begins = empty.get(opened.group("closes"))
            if not begins:
                continue
            if skipped is None:
                skipped = _skipped_parts(text)
            starts, ends, unclosed = skipped
            part = bisect.bisect_right(starts, opened.start()) - 1
            first_open = 0
            if part >= 0 and opened.start() < ends[part]:
                first_open = bisect.bisect_right(begins, starts[part])
                if first_open == len(begins):
                    continue
            begin = begins[first_open]
            # Those behind it are hidden with it. In a part that is never closed this closing tag may be
            # text, and a later one the element's own: hidden up to the last.
            if opened.start() < unclosed:
                del begins[first_open:]
            if begin < opened.start():
                _add_span(spans, begin, opened.start())
            continue
        if not sensitive(tag.rpartition(":")[2]):
            continue
        # A form that begins ``<token>=abc&page=2`` has had its value hidden.
        if form and opened.start() == first and text.startswith("=", start):
            continue
        if _ELEMENT_EMPTY.match(text, opened.start()):
            empty.setdefault(tag, []).append(start)
            continue
        closed = _element_close(text, opened)
        if closed is not None:
            end, at = closed.start(), closed.end()
        else:
            end = at = len(text)
            for other in _ELEMENT_CLOSE.finditer(text, start):
                start = min([start] + empty.get(other.group("closes"), [])[:1])
        # Only white space up to the end of the text is no value.
        if end > start and start < last:
            _add_span(spans, start, end)


def _element_spans_in_pairs(text, form):
    """``_element_spans`` of a text whose pairs are hidden as well. The text need not be well formed."""
    spans = []
    pair = _PAIR.search(text)
    for start, end in _element_spans(text, form):
        begin = start
        # A quoted value the element stands in, and whose closing quote it takes, is hidden with it:
        # without that quote the pair rule would show the value up to the element.
        while pair is not None and pair.start() < start and pair.end() <= end:
            if pair.end() > start and sensitive(_pair_key(pair)):
                begin = min(begin, pair.start("value") + 1)
            pair = _PAIR.search(text, pair.end())
        if pair is not None and start <= pair.start() < end:
            pair = _PAIR.search(text, end)
        _add_span(spans, begin, end)
    return spans


def _tag_areas(text):
    """``(start, end)`` of where the attributes of each tag stand, read in two ways: up to the next ``<``
    or ``>``, and past those in quotes (``<r a="1>2" password="x">``). Text that is not well formed can
    fit only the first: a quote never closed would take the next tag with it. A tag the text stops in is
    read too."""
    for tag in _TAG.finditer(text):
        yield tag.end(), _TAG_END.search(text, tag.end()).start()
    tag = _TAG.search(text)
    while tag:
        # Part by part, not one pattern: that would keep state for each quoted value.
        at = tag.end()
        part = _TAG_PART.match(text, at)
        while part:
            at = part.end()
            part = _TAG_PART.match(text, at)
        # The quote that is never closed belongs to it.
        yield tag.end(), at + 1
        tag = _TAG.search(text, at)


def _attribute_spans(text):
    """``(start, end)`` of the value of every attribute of a sensitive name in an XML or HTML tag, to
    the end of the text when its quote is never closed. In no order, and some may be there twice."""
    spans = []
    for at, stop in _tag_areas(text):
        while True:
            found = _ATTRIBUTE.search(text, at, stop)
            if found is None:
                break
            at = found.end()
            prefix, _colon, name = found.group("name").rpartition(":")
            quote = found.group("quote")
            # ``xmlns:token="urn:x"`` names a namespace.
            if sensitive(name) and prefix != "xmlns":
                start, end = found.span("bare")
                if quote:
                    closed = _ATTRIBUTE_END[quote].search(text, at)
                    start, end = at, closed.start() if closed else len(text)
                    at = end + 1
                spans.append((start, end))
            elif quote:
                # Never closed in this tag, its text is read like the rest of the tag.
                at = text.find(quote, at, stop) + 1 or at
    return spans


def _unended_spans(text):
    """``(start, end)`` of everything after the opening tag of a sensitive XML element when the text
    stops before the element's value does, as an answer that was cut off: in its plain text, in
    a CDATA section, or inside the tag that follows them."""
    # Where the value read last stops, and whether the text stops there too. An element that begins
    # inside a value ends with it, so no part is read twice, however many elements hostile text opens.
    end, cut = 0, False
    # Only white space after the tag is no value: ``<token:Value/>`` and a line break is a whole text,
    # and has lost its ``/`` to the pair rule.
    first, last = len(text) - len(text.lstrip()), len(text.rstrip())
    for opened in _ELEMENT_OPEN.finditer(text):
        tag, start = opened.group("tag"), opened.end()
        if tag is not None and not sensitive(tag.rpartition(":")[2]):
            continue
        # ``<token />`` holds nothing, and a text that is ``<token>=abc&page=2`` was a form: its value is
        # hidden by now. After another tag it is XML, where a ``;`` or ``&`` is part of the value.
        if text[start - 2] == "/" or (opened.start() == first and text.startswith("=" + MASK, start)):
            continue
        if start >= end:
            end = text.find("<", start)
            end = _sections_end(text, end) if end >= 0 else len(text)
            cut = text.find(">", end) < 0
        if cut and start < last:
            return [(start, len(text))]
    return []


def _pair_key(match):
    return match.group("dkey") or match.group("skey") or match.group("bkey")


def _pair_spans(text):
    """``(start, end)`` of the value of every ``key: value`` / ``key=value`` pair of a sensitive name."""
    spans = []
    for match in _PAIR.finditer(text):
        if sensitive(_pair_key(match)):
            start, end = match.span("value")
            if text[start] in "\"'":
                # Without a closing quote, all behind the opening one is the value.
                end -= end - start > 1 and text[end - 1] == text[start]
                start += 1
            spans.append((start, end))
    return spans


def _value_stop(text, start, colon, opened):
    """Where the value that goes on at ``start`` ends; ``colon`` is the pair's ``:`` (None after
    ``=``) and ``opened`` how many brackets of each kind stand open before its name. Where it is
    unclear whether a character belongs to the value or ends it, it belongs to it: a password shown
    in part behind a mask looks hidden."""
    for stop in _STOPS[colon].finditer(text, start):
        run = stop.group("run")
        if not run:
            return stop.start()
        closes = _AFTER_BRACKET.match(text, stop.end())
        for place, mark in enumerate(run):
            # Only a bracket with one of its kind open closes anything, and a ``}`` or ``]`` only
            # when what follows the run can follow a closed object or list. A ``>`` ends the tag
            # the name stands in, whatever follows.
            if opened.get(_OPENER.get(mark)) and (mark == ">" or closes):
                return stop.start() + place
    return len(text)


def _count_brackets(text, start, end, opened):
    """Bring ``opened``, how many brackets of each kind stand open, from ``start`` to ``end``."""
    for found in _BRACKET.finditer(text, start, end):
        mark = found.group()
        if mark == ">":
            # It ends the tag, however many ``<`` stand before it: those were text.
            opened["<"] = 0
        elif mark in opened:
            opened[mark] += 1
        else:
            opened[_OPENER[mark]] = max(0, opened[_OPENER[mark]] - 1)


def _separator_spans(text):
    """``(start, end)`` of the value of every pair of a sensitive name that is not in quotes, taken
    past the separators it holds or begins with, at which ``_PAIR`` stops."""
    spans = []
    opened = {"{": 0, "[": 0, "<": 0}
    at = 0  # up to here the brackets are counted, and the search for the next pair goes on
    counted = 0
    # Behind the last sensitive word there is no such pair, and hostile text full of quotes is slow to search.
    last = max((found.start() for found in _SENSITIVE_WORD.finditer(text)), default=-1)
    while at <= last:
        match = _PAIR_OR_NONE.search(text, at)
        if match is None:
            break
        at = match.end()
        if match.group("quoted") is not None or not sensitive(_pair_key(match)):
            continue
        # Those inside the value of an earlier sensitive pair are part of a password, not counted.
        _count_brackets(text, counted, match.start() + 1, opened)
        start = match.start("value")
        # A quote that is never closed stays, as ``_pair_spans`` leaves it.
        start += text[start] in "\"'"
        end = _value_stop(text, match.end("value"), match.group("colon"), opened)
        counted = at = end
        if end > start:
            spans.append((start, end))
    return spans


def _named_spans(text):
    """``(start, end)`` of the value of every pair of a sensitive name, also of one that stands in the value of
    another (``Error: password: abc``), which the rules for pairs above step over."""
    opened = {"{": 0, "[": 0, "<": 0}
    at = counted = 0
    last = max((found.start() for found in _SENSITIVE_WORD.finditer(text)), default=-1)
    while at <= last:
        name = _NAME.search(text, at)
        if name is None:
            break
        begin, at = name.start(), name.end()
        if not sensitive(_pair_key(name)):
            # What is in double quotes is read as a text of its own (_json_string_spans).
            quoted = _QUOTED.match(text, at)
            if quoted:
                at = quoted.end()
            continue
        # With "=", the parameter of a link ends where the rule for links says, and ``xmlns:token="urn:x"``
        # names a namespace.
        if begin and not name.group("colon") and (text[begin - 1] in "?&#" or text.endswith("xmlns:", 0, begin)):
            continue
        _count_brackets(text, counted, begin + 1, opened)
        match = _PAIR_OR_NONE.match(text, begin)
        if match is None:
            counted = begin + 1
            continue
        start, end = match.span("value")
        if match.group("quoted") is not None:
            start, end, at = start + 1, end - 1, end
        else:
            start += text[start] in "\"'"
            end = at = _value_stop(text, match.end("value"), match.group("colon"), opened)
        counted = at
        if end > start or match.group("quoted") is not None:
            yield start, end


def _php_end(text, opener):
    """Where the list or object of PHP whose bracket is at ``opener`` ends. Its strings are printed as they are,
    brackets and quotes included, so with a line for each field it is the indent of the closing bracket that counts."""
    if not _PHP_CLOSED.match(text, opener + 1):
        return _json_value(text, opener, _CLOSER)[1]
    line = text.rfind("\n", 0, opener) + 1
    indent = text[line:opener]
    indent = indent[:len(indent) - len(indent.lstrip(" \t"))]
    # One this deep is hostile: a long text to search for makes the search slow.
    at = text.find("\n" + indent + _CLOSER[text[opener]], opener) if len(indent) <= 400 else -1
    while at >= 0:
        end = at + len(indent) + 2
        if _PHP_CLOSED.match(text, end):
            return end
        at = text.find("\n" + indent + _CLOSER[text[opener]], end)
    return len(text)


def _php_spans(text):
    """``(start, end)`` of the value of every sensitive name in square brackets, as PHP's print_r and var_dump print
    it: a list or an object whole, else to the end of the line, or of the text in quotes that goes on behind it."""
    name = _PHP_NAME.search(text)
    while name:
        at = start = name.end()
        if sensitive(_PHP_SCOPE.sub("", name.group("key"))):
            opens, quoted = _PHP_OPEN.match(text, start), _PHP_TEXT.match(text, start)
            at = _LINE_END.search(text, start).start()
            if opens:
                at = max(at, _php_end(text, opens.end()))
            elif quoted:
                closes = _PHP_TEXT_END.search(text, quoted.end())
                at = closes.end() if closes else len(text)
            if at > start:
                yield start, at
        name = _PHP_NAME.search(text, at)


def _printed_end(text, start):
    """Where what begins at ``start`` ends when it is a tuple, an object as Python or Java prints it (``Token(id=5)``,
    ``Token[id=5]``) or a list or an object of PHP; None when it is none of these."""
    opens = _PHP_OPEN.match(text, start)
    if opens:
        return _php_end(text, opens.end())
    opens = _CALL.match(text, start)
    return _json_value(text, opens.end() - 1, _CLOSER)[1] if opens else None


def _whole_spans(text):
    """``(start, end)`` of every list or object behind a sensitive name, also one that is no JSON
    (``{'token': {'a': 'b'}}``), of a string there that Python prints with a prefix or that is never closed, and of
    every value behind such a name and ``=>``. The rules for pairs stop inside these, and show what follows
    behind a mask."""
    if not _WHOLE.search(text):
        return
    yield from _php_spans(text)
    at = 0
    printed = 0  # the end of the last of ``_printed_end``: names in it are read, but no such value again
    last = max((found.start() for found in _SENSITIVE_WORD.finditer(text)), default=-1)
    while at <= last:
        name = _WHOLE_NAME.search(text, at)
        if name is None:
            break
        at = start = name.end()
        if not sensitive(_pair_key(name)):
            continue
        # The rule for links says where a parameter of one ends, as in _named_spans.
        if not name.group("colon") and text[name.start() - 1:name.start()] in ("?", "&", "#"):
            continue
        arrow = None if name.group("colon") else _ARROW.match(text, start)
        value = arrow.end() if arrow else start
        end = _printed_end(text, value) if value >= printed else None
        if end is not None:
            # Behind ``=>`` at least to where any value ends, in text whose line breaks are escapes too.
            printed = max(end, _value_stop(text, value, ":", {})) if arrow else end
            yield start, printed
            continue
        prefix = _PREFIXED.match(text, value)
        quote = prefix.end() if prefix else value
        begins = text[quote:quote + 1]
        if begins in ("{", "["):
            at = _json_value(text, value)[1]
            yield start, at
        elif begins in ("'", '"'):
            # Never closed, its text is all that follows: an answer that was cut off.
            quoted = _WHOLE_QUOTED.match(text, quote)
            end = quoted.end() if quoted else len(text)
            if arrow:
                # What looks like a prefix can be the start of a password: then to where any value ends.
                at = end = max(end, _value_stop(text, value, ":", {})) if prefix else end
            if arrow or prefix:
                yield start, end
            elif not quoted and not name.group("bkey"):
                # The rules for pairs keep the quotes of such a value, and read one behind a bare name
                # (``token: 'tis``) to the end of its line.
                yield start + 1, end
        elif arrow:
            at = _value_stop(text, value, ":", {})
            yield start, at


def _loose_spans(text, form=False, named=True):
    """What to hide of text that is neither JSON nor a form, and of a form after ``_mask_pairs``
    (``form``): all that an XML element of a sensitive name holds, and the value of every pair and of
    every parameter of a link of such a name. ``named``: also of a pair that stands in the value of
    another."""
    spans = _element_spans_in_pairs(text, form)
    # Links after the pairs: before them, ``token='a b'`` would lose its opening quote and show ``b'``.
    # Then what is cut off behind a tag the pairs rewrote: ``<token:Value>`` is no element by its
    # name, ``Value``, and reads as a pair. The values that hold a separator come last: a longer value
    # hidden before that would take such a tag with it.
    for rule in (_pair_spans, _link_spans, _unended_spans, _separator_spans) + ((_named_spans,) if named else ()):
        spans = _joined(spans + _carried(rule(_replaced(text, spans)), spans))
    return spans


def _is_document(text, start="{["):
    """True for the text of one JSON object or list (``start``: what it may begin with)."""
    if text.lstrip()[:1] not in tuple(start):
        return False
    try:
        json.loads(text)
        return True
    except (ValueError, RecursionError):
        return False


def _string_spans(text, deep=1):
    """What to hide of a string of a JSON document, the ``deep``-th string inside another: the
    sensitive parameters of its links, what sensitive XML elements and attributes hold, the values of
    its pairs, and the same of the JSON in it."""
    spans = _link_spans(text)
    if "<" in text:
        spans += _element_spans(text, False) + _attribute_spans(text)
    # Joined as they come: a long text can have very many, and each rule finds much the same ones.
    spans = _joined(spans)
    if not _is_document(text):
        spans = _also(_also(spans, _named_spans(text)), _whole_spans(text))
    if '"' in text:
        spans = _also(spans, _json_string_spans(text, deep))
    return spans


def _mask_string(text, redactor):
    """A string of a JSON document, a field's name included, ready to show."""
    # The secrets first: a link's value is cut at a space or a ``&``, and a secret that holds one
    # would no longer be found whole, so the rest of it would show.
    text = redact_text(text, redactor)
    return _replaced(text, _string_spans(text))


def _mask_json(value, redactor):
    """A parsed JSON value with the value of every sensitive field replaced, and in every string and
    field's name what ``_string_spans`` finds."""
    if isinstance(value, dict):
        shown = {}
        numbers = {}  # the next number for a name, so many equal names stay linear
        for key, item in value.items():
            name = base = _mask_string(key, redactor)
            # Two links can differ in the token alone; both fields are still shown.
            while name in shown:
                number = numbers.get(base, 2)
                numbers[base] = number + 1
                name = "%s (%d)" % (base, number)
            shown[name] = MASK if sensitive(key) else _mask_json(item, redactor)
        return shown
    if isinstance(value, list):
        return [_mask_json(item, redactor) for item in value]
    if isinstance(value, str):
        return _mask_string(value, redactor)
    return value


def _json_strings(text):
    """``(start, end)`` of what stands between each two quotes of the text that no backslash is before,
    and behind the last."""
    begin = at = 0
    while True:
        found = _JSON_STOP.search(text, at)
        if found is None:
            break
        at = found.end()
        if found.group() == "\\":
            at += 1
            continue
        yield begin, found.start()
        begin = at
    yield begin, len(text)


def _json_value(text, start, closers=_JSON_CLOSER):
    """``(start, end)`` of the JSON value at ``start``: of a string, what is between its quotes. One that
    is never closed runs to the end of the text. A list or an object (what begins one is in ``closers``)
    may hold strings in single quotes, as Python writes them."""
    first = text[start:start + 1]
    if first != '"' and first not in closers:
        return start, _JSON_SCALAR.match(text, start).end()
    # ``quoted``: the quote of the string being read.
    depth, quoted, at = 0, "", start
    while True:
        found = _JSON_PART.search(text, at)
        if found is None:
            return start + (first == '"'), len(text)
        mark, at = found.group(), found.end()
        if mark == "\\":
            at += 1
        elif mark in "\"'":
            if mark == quoted:
                # An apostrophe before a letter is that of a word, and ends no string.
                if mark == "'" and text[at:at + 1].isalnum():
                    continue
                quoted = ""
                if mark == first:
                    return start + 1, at - 1
            elif not quoted and (mark == '"' or _STRING_OPEN.match(text, at - 1)):
                quoted = mark
        elif not quoted and mark == first:
            depth += 1
        elif not quoted and mark == closers.get(first):
            depth -= 1
            if not depth:
                return start, at


def _unescaped(written):
    """What ``written`` stands for as the text of a JSON string, also when it is none: an escape JSON does
    not have (``\\d``) or that is cut off (``\\u00``) is read as the character behind its backslash, one
    character as ``_as_written`` counts it."""
    def character(escape):
        # Without the JSON parser for the short ones: a long text can be nearly all escapes.
        code = escape.group()
        return _JSON_SHORT.get(code[1], code[1]) if len(code) == 2 else json.loads('"%s"' % code)
    try:
        return json.loads('"%s"' % written, strict=False)
    except ValueError:
        return _JSON_ESCAPE.sub(character, written)


def _as_written(spans, written):
    """``spans``, in order, of the string that ``written`` stands for between its quotes, as they stand
    in ``written``."""
    escapes = _JSON_ESCAPE.finditer(written)
    escape = next(escapes, None)
    longer = 0  # how much longer the escapes read so far are than the characters they stand for
    places = []
    for position in (place for span in spans for place in span):
        # One at a time, not a list of them: a long string can be nearly all escapes.
        while escape and escape.start() - longer < position:
            longer += len(escape.group()) - 1
            escape = next(escapes, None)
        places.append(position + longer)
    return zip(places[::2], places[1::2])


def _json_string_spans(text, deep=0):
    """What to hide of the JSON in a text, which need not be valid: the value behind each sensitive name
    in quotes, and in every stretch between two quotes what ``_string_spans`` finds (``deep``: how many
    strings the text is inside)."""
    # A string without an escape has had its XML read as it is (_string_spans).
    if "<" in text and (not deep or "\\" in text):
        plain = _unescaped(text)
        yield from _as_written(_joined(_element_spans(plain, False) + _attribute_spans(plain)), text)
    hidden = 0
    for begin, end in _json_strings(text):
        # One that only starts inside a hidden value goes on behind it, and is read.
        if end <= hidden:
            continue
        written = text[begin:end]
        # Without one of the words, or an escape that could spell one, no name here is sensitive: passed
        # over for speed, a long text can have very many of these stretches.
        escaped = "\\" in written
        if not (escaped or "%" in written or _SENSITIVE_WORD.search(written)):
            continue
        colon = _JSON_COLON.match(text, end + 1)
        if colon and sensitive(_unescaped(written) if escaped else written):
            start, hidden = _json_value(text, colon.end())
            if hidden > start or text[start - 1:start] == '"':
                yield start, hidden
        # A text with no quote and no escape has been read as it is by the caller's own rules.
        if not _JSON_HOLDS.search(written) or (len(written) == len(text) and not escaped):
            continue
        if deep >= MAX_STRINGS_DEEP and escaped:
            yield begin, end
            continue
        found = _string_spans(_unescaped(written) if escaped else written, deep + 1)
        for start, stop in _as_written(found, written) if escaped else found:
            start, stop = start + begin, stop + begin
            if stop == end:
                if text[start:stop].isspace():
                    continue  # ``password: "abc"``: the value is what the quote opens
                # ``password: abc, "user": "x"``: the quote opens the next field's name.
                comma = len(text[start:stop].rstrip()) + start - 1
                if _STOPS[":"].match(text, comma):
                    stop = comma
            yield start, stop


def _mask_structured(text, redactor, content_type):
    first = text.lstrip()[:1]
    if first in ("{", "["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            try:
                shown = json.dumps(_mask_json(parsed, redactor), ensure_ascii=False)
            except (ValueError, TypeError):
                shown = None
            if shown is not None:
                return redact_text(shown, redactor)
        # Not valid JSON (a template can build a near miss): the same rule on its text.
        text = redact_text(text, redactor)
        spans = _also(_also(_loose_spans(text), _whole_spans(text)), _json_string_spans(text))
        return redact_text(_replaced(text, spans), redactor)
    text = redact_text(text, redactor)
    if "x-www-form-urlencoded" in (content_type or "").lower():
        return redact_text(_mask_links(_mask_pairs(text)), redactor)
    # Only a guess, so the rules for loose text apply as well: ``token:YWJj==`` looks like a form too.
    # XML without a space does once it holds a ``=``, and is never one: its elements would be read as
    # part of a name and shown. A tag that nothing closes is no XML: ``<token>=abc`` is a pair. An empty
    # one is: ``<token/>a=5``. Nor is a link in brackets (``<https://h/x?token=abc>;rel="next"``) a form:
    # it would lose its ``>``.
    form = False
    stripped = text.strip()
    opening = _ELEMENT_TAG.match(stripped)
    pairs = first != "<" or ("</" not in text and opening and not opening.group().endswith("/>"))
    if pairs and not re.search(r"\s", stripped):
        # Either way round: a quoted value may hold the text's only ``=``, or a ``&`` with none after it.
        quoted = _mask_quoted(text)
        if _FORM.fullmatch(stripped) or _FORM.fullmatch(quoted.strip()):
            text, form = _mask_pairs(quoted), True
    # One JSON string alone is read as what it holds: its line breaks are escapes here, and would end no value.
    alone = _is_document(text, '"')
    spans = _loose_spans(text, form, not alone)
    if not alone:
        spans = _also(spans, _whole_spans(text))
    # The XML rule of that would take the rest of the form behind ``<token>=abc&page=2``.
    if not form or '"' in text:
        spans = _also(spans, _json_string_spans(text))
    return redact_text(_replaced(text, spans), redactor)


def mask_text(text, redactor, content_type=""):
    """A request body or a sample record, ready to show (not yet cut): secrets replaced; the value
    of every JSON or form field, of every parameter of a link, of every "name: value" pair and XML
    attribute, and what an XML element holds, with a sensitive name replaced, in JSON strings too.
    Text nested too deeply to be walked is not shown at all."""
    try:
        return _mask_structured(_clean(text), redactor, content_type)
    except RecursionError:
        return HIDDEN_DEPTH


def mask_body(body, content_type, redactor):
    """The request body (bytes) as shown, or None for a request with none."""
    if body is None:
        return None
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8")
        except UnicodeDecodeError:
            return "(%d bytes that are not text)" % len(body)
    return mask_text(body, redactor, content_type)


def mask_url(url, redactor):
    """The URL as sent, with the secrets replaced and the value of every sensitive parameter
    replaced: of the query, the fragment, and a link held in another parameter."""
    text = redact_text(url, redactor)
    base, mark, query = text.partition("?")
    if mark:
        query, hash_mark, fragment = query.partition("#")
        text = base + "?" + _mask_pairs(query) + hash_mark + fragment
    return redact_text(_mask_links(text), redactor)


# --------------------------------------------------------------- the answer

class Exchange(object):
    """One request and what came of it, as the run saw them: **unredacted**, kept in memory
    only. ``public_exchange`` is the only way out."""

    def __init__(self, setting, item, page, retry, method, url, headers, body):
        self.setting = setting
        self.item = item
        self.page = page
        self.retry = retry
        self.method = method
        self.url = url
        self.headers = list(headers)
        self.body = body
        self.status = None
        self.elapsed_ms = None
        self.response_headers = []
        self.error = None


def public_exchange(exchange, allowed, redactor):
    """The exchange as the answer shows it."""
    truncated = []
    url, cut = truncate(mask_url(exchange.url, redactor))
    if cut:
        truncated.append("url")
    content_type = ""
    for name, value in exchange.headers:
        if str(name).lower() == "content-type":
            content_type = str(value)
    body = mask_body(exchange.body, content_type, redactor)
    if body is not None:
        body, cut = truncate(body)
        if cut:
            truncated.append("body")
    headers, cut = mask_headers(exchange.headers, allowed, redactor)
    if cut:
        truncated.append("headers")
    response = None
    if exchange.status is not None:
        shown, response_cut = mask_headers(exchange.response_headers, allowed, redactor)
        response = {"status": exchange.status, "elapsed_ms": exchange.elapsed_ms, "headers": shown,
                    "truncated": ["headers"] if response_cut else []}
    error = _line(exchange.error, redactor) if exchange.error else None
    return {
        "stage": stage_of(exchange.setting),
        "setting": exchange.setting,
        "item": _line(exchange.item, redactor) if exchange.item else None,
        "page": exchange.page,
        "retry": exchange.retry,
        "request": {"method": _printable(exchange.method, 16), "url": url, "headers": headers,
                    "body": body, "truncated": truncated},
        "response": response,
        "error": error,
    }


def _line(text, redactor):
    """A sentence of the answer. It can name a discovered item, and that can be a link."""
    return truncate(_mask_links(redact_text(text, redactor)))[0]


def public_result(exchanges, records, total, notes, messages, ok, message, earliest, latest,
                  redactor, allowed, cut_short=()):
    """The answer of a test, every string of it through the rules above. ``cut_short`` is the
    notes that say a cap or the time limit ended the run early: they stay in ``notes`` too, and the
    page shows them apart so that it never has to recognise a sentence."""
    notes = list(notes)
    if len(exchanges) > MAX_EXCHANGES:
        notes.append("%d more requests were made and are not shown." % (len(exchanges) - MAX_EXCHANGES))
    sample = []
    for text in records[:MAX_RECORDS]:
        shown, cut = truncate(mask_text(text, redactor))
        sample.append({"text": shown, "truncated": cut})
    return {
        "ok": bool(ok),
        "message": _line(message, redactor),
        "range": {"earliest": earliest, "latest": latest} if earliest is not None else None,
        "exchanges": [public_exchange(e, allowed, redactor) for e in exchanges[:MAX_EXCHANGES]],
        "records": sample,
        "records_total": int(total),
        "notes": [_line(note, redactor) for note in notes],
        "cut_short": [_line(text, redactor) for text in cut_short],
        "messages": [_line(text, redactor) for text in messages[:MAX_MESSAGES]],
    }


# ------------------------------------------------------------- the endpoint

def _store_failure(error, audit):
    """``(status, payload)`` for splunkd refusing or failing a call of the caller's."""
    if getattr(error, "ambiguous", False):
        return 409, error_payload("More than one app holds a collector with this name, so it "
                                  "cannot be told apart here. Change it under Settings > Data "
                                  "inputs, or rename one of them.")
    if error.status == 403:
        audit("was refused: splunkd answered HTTP 403")
        return 403, error_payload(FORBIDDEN)
    audit("failed: splunkd answered HTTP %d" % error.status)
    return 503, error_payload("The collector could not be read%s; check that Splunk is running "
                              "and try again." % (" (HTTP %d)" % error.status if error.status else ""))


def handle_request(method, body, gateway, run, user="unknown", log=None):
    """``(status, payload)`` for one request; never raises for a request the caller got wrong.

    ``gateway`` is ``restcollector_collectors.Collectors`` (the caller's own session);
    ``run(name, settings, earliest, latest)`` runs the test and returns the answer (``name`` is
    None for one that is not saved); ``log(text)`` receives the audit line (names and counts,
    never a value).

    The caller is checked before anything else is read or sent: a caller who may not change the
    collector is refused before a secret is read or a request leaves, whatever the settings say.
    """
    def audit(text):
        if log is not None:
            log("testrun endpoint: %s %s" % (_printable(user), text))

    try:
        if method != "POST":
            return 405, error_payload("Use POST to test a collector.")
        name, given, earliest, latest = parse_request(body)
        privileged = collectorscore._privileged(gateway)
        if privileged is None:
            raise collectorscore.CollectorStoreError(0)
        if not privileged:
            audit("was refused a test: the caller holds neither admin nor sc_admin")
            return 403, error_payload(FORBIDDEN)
        entry = gateway.read(name) if name is not None else None
        if name is not None and entry is None:
            raise collectorscore._missing(name)
        # The settings shown in the form (given), or the saved ones: the same check as a save.
        source = given if given is not None else collectorscore.form_settings(entry)
        values = collectorscore.check_settings(source, create=True)
        try:
            validation.check_collector(values, gateway.account_reader())
        except core.SettingError as exc:
            audit("refused to test %s: %s" % (name or "an unsaved collector", exc.setting))
            raise RequestError(400, str(exc))
        result = run(name, values, earliest, latest)
        audit("tested %s: %s, %d request%s, %d record%s" % (
            name or "an unsaved collector", "ok" if result.get("ok") else "failed",
            len(result.get("exchanges", ())), "" if len(result.get("exchanges", ())) == 1 else "s",
            result.get("records_total", 0), "" if result.get("records_total", 0) == 1 else "s"))
        return 200, result
    except RequestError as error:
        return error.status, error_payload(error.message)
    except collectorscore.CollectorStoreError as error:
        return _store_failure(error, audit)
