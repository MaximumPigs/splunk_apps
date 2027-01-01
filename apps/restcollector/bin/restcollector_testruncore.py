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
and attributes, and a name given in one field, attribute or element with its value in another, and a private key
block is replaced whatever name it stands under (``_key_block_spans``). A
string of a JSON text is read for all of these, and for the JSON and the "name: value" pairs in it,
up to ``MAX_STRINGS_DEEP`` strings deep. In all but a header value, JSON percent-encoded in full or in part is read by
the same rules, each encoding counting as one of those levels, and only the sensitive values are
replaced, the rest staying encoded as it was; so is JSON written out in a URL or a form.

A test asked to hide values (``hide_values``) replaces the account's secrets first and cuts last in the same way,
but goes by no field's name in between: ``hide_text`` and ``hide_url`` keep the names in a body, a record and a URL
and hide the values, and ``safe_headers`` shows nothing more.

Must remain valid on Python 3.9 as well as 3.13.
"""

import bisect
import collections
import contextvars
import html
import json
import re
import urllib.parse

import restcollector_accountscore as accountscore
import restcollector_auth_core as auth_core
import restcollector_collectorscore as collectorscore
import restcollector_core as core
import restcollector_resultscore as resultscore
import restcollector_template_core as template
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
ENDPOINT_KEYS = ("name", "settings", "earliest", "latest", "hide_values")

# A field (of a body, a query string, a link held in a value, or a sample record) whose name holds
# one of these, ignoring case and treating - as _, is hidden: a secret the account does not store is
# still a secret. So is the value of a name and value pair whose name holds one. Spaces and tabs
# where one of these has its _ read as that _ ("API key"), in an API's display names.
SENSITIVE_PARTS = ("password", "passwd", "secret", "token", "api_key", "apikey", "authorization", "private_key",
                   "privatekey")
# The list without the names added to it since. A value a new name hides can take in the start of another pair, whose
# end the rules that come after would then show: so a text that may hold a new name is read without it as well.
_FIRST_PARTS = tuple(part for part in SENSITIVE_PARTS if part not in ("private_key", "privatekey"))
_SPACES = r"[ \t]+"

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
    """``(name, settings, earliest, latest, hide_values)`` from a POST body, or ``RequestError``. ``name``
    and ``settings`` are each None when absent; at least one is there. ``hide_values`` is False when absent."""
    if body is None or body == "":
        raise RequestError(400, "Send a JSON object with the collector's name, its settings, or both.")
    data = accountscore.parse_body(body, collectorscore.MAX_SAVE_BYTES)
    for key in data:
        if not isinstance(key, str) or key not in ENDPOINT_KEYS:
            # The key is the caller's own text: print only what is safe to show.
            shown = key if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key) else "A key"
            raise RequestError(400, "%s is not accepted: send only name, settings, earliest, latest and "
                               "hide_values." % shown)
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
    hide_values = data.get("hide_values", False)
    # Never read as "no": a caller who asked for hidden values in a form not known here must not see them.
    if not isinstance(hide_values, bool):
        raise RequestError(400, "hide_values must be true or false.")
    return name, settings, earliest, latest, hide_values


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
# Here each quoted form stops at its own closing quote (_quoted_stop says whether the value goes on behind it) and a
# bare key cannot start inside a word, so the scan stays linear on hostile text.
def _pair_head(more):
    """A name and its separator; ``more`` is what a name in no quotes may go on with."""
    return (r'(?P<head>(?:"(?P<dkey>(?:[^"\\]|\\.){1,200})"'
            r"|'(?P<skey>(?:[^'\\]|\\.){1,200})'"
            r'|(?<![\w.-])(?P<bkey>[A-Za-z_][\w.-]{0,199}' + more + r'))'
            r'\s*(?:(?P<colon>:)|=)[ \t]*)')


# A whole string in quotes is written here, and below, as runs of ordinary characters between escapes: a pattern
# that takes one character at a time needs some 300 bytes for each, gigabytes for the longest answer.
_PAIR_VALUE = (r'(?P<quoted>"[^"\\]*(?:\\.[^"\\]*)*"|\'[^\'\\]*(?:\\.[^\'\\]*)*\')'
               r'|(?(colon)[^,;&}\]<>\r\n]+|[^\s,;&}\]<>]+)')
# A value in quotes that ends.
_QUOTED = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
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
_WHOLE_QUOTED = re.compile(r""""[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*'""", re.DOTALL)
# ``name:`` or ``name=``, the name in quotes or bare: after a separator it says that another field
# begins. The name is at most 200 characters. One in no quotes holds no space, also not a listed one:
# ``password: abc, API key: def`` stays one value.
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
# What stands behind the closing quote of a value that ends there, the brackets and quotes that close around it read
# first: white space or the end, what may follow a closed bracket, a string or a field behind a separator, or a field in
# quotes with none before it. Anything else there is read as the rest of the value: ``"ab"cd``.
_AFTER_QUOTE = re.compile(r"""(?=(?P<run>[}\])>"'`]*))(?P=run)(?:(?<=\]\]>)|(?<=[}\]])[{\[]|[.:]?(?:\s|\Z)|"""
                          + _AFTER_BRACKET.pattern + r"""|&(?:\s|\Z)|[,;&]["']|\|""" + _NEXT_FIELD + r""")"""
                          + r"""|"(?:[^"\\]|\\.){1,200}"\s*[:=]|'(?:[^'\\]|\\.){1,200}'\s*[:=]"""
                          + r"""|[A-Za-z_][\w.-]{0,199}\s*=\s*["']""")
# The brackets counted before a name. A ``<`` counts only where a tag can begin.
_BRACKET = re.compile(r"[{}\[\]>]|<(?=[/?A-Za-z_])")
_OPENER = {"}": "{", "]": "[", ">": "<"}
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
# How what follows a string of a JSON text begins, up to the next one.
_BETWEEN = re.compile(r"\s*[:,}\]]")
# One character of a JSON string that is written as several.
_JSON_ESCAPE = re.compile(r"\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|\\u[0-9a-fA-F]{4}|\\.")
# The escapes of two characters that do not stand for the second of them.
_JSON_SHORT = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
# A bracket or a quote, the marks of a JSON text, percent-encoded however often. ``[25]*`` is a set, not a group of
# "25", for which the regex engine would keep state each time.
_ENCODED_MARK = re.compile(r"%[25]*(?:7[Bb]|5[Bb]|22)")
_PERCENT = re.compile(r"%[0-9A-Fa-f]{2}")
# A mark of JSON that was left as it is, and an escape or a "+" that may stand for another part of the same JSON. A quote
# between two letters is none: it stands in a value.
_WRITTEN_MARK = re.compile(r"""[{\[]|(?<![\w.-])["']|(?<=%[0-9A-Fa-f]{2})["']|["'](?![\w.-])""")
_WRITTEN_ESCAPE = re.compile(r"\+|" + _PERCENT.pattern)
# A stretch of text that one encoded value can stand in: white space, a quote and a tag end it.
_ENCODED_RUN = re.compile(r"""[^\s"<>]+""")
# A parameter of a form or a query, and what ends such a stretch, or begins JSON written out, inside one.
_PARAMETER = re.compile(r"[^&]+")
_SPLITS_PARAMETER = re.compile(r"""[\s"<>{\[]""")
# What stands behind the value of a parameter: ``&``, or straight behind a closing bracket, plain or encoded, the
# ``?`` or ``#`` that ends a URL's path or query. Elsewhere those two may stand in a string of the JSON.
_PARAMETER_END = re.compile(r"&|(?<=[}\]])[?#]|(?<=[57][Dd])[?#]")
# Where JSON written out begins: ``{``, a field with no bracket before it, or a ``[`` with what a list holds behind
# it that does not stand behind a name, as the one of ``a["b"]=1`` does. A name can hold up to 200 escapes: each quote
# of a text that is nearly all ``\\"`` is read as the start of one.
_DOCUMENT = re.compile(r"""\{|(?<![\w\]])\[(?=\s*(?:[\[{"'0-9-]|true|false|null))|"""
                       r'"(?!")[^"\\]*(?:\\.[^"\\]*){0,200}"\s*:')
# The same in a sentence of the app's own, which can name a ``${token}``: only a bracket with a quote, plain or
# encoded, or another bracket behind it.
_DOCUMENT_IN_LINE = re.compile(r"""\{(?=\s*(?:["']|%22))|\[(?=\s*(?:[\[{"']|%22))""")
# A quote behind a backslash does not end a value, as in a pair.
_ATTRIBUTE_END = {'"': re.compile(r'(?<!\\)"'), "'": re.compile(r"(?<!\\)'")}
_FORM = re.compile(r"[^=&\s]+=[^&\s]*(?:&[^=&\s]+=[^&\s]*)*")
# The start of a field of such a text whose value is in quotes, whatever its name is made of
# (``a[token]``, ``pass%77ord``: no key of a pair). The value is only looked at, so that a
# harmless one does not take the next field with it.
_FORM_QUOTED = re.compile(r"(?<![^&;])(?P<key>[^=&;]*=|[^=:&;]*:)"
                          r"""(?=(?P<value>"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*'))""")
_FORM_END = re.compile(r"[&;]|\Z")

# The parameters of a link inside any text: a URL in a JSON value, an XML attribute, plain text, or
# encoded inside another parameter. The link itself is not parsed: it may be relative, a fragment,
# or part of a text that is no URL at all. A parameter starts at ``?``, ``&``, ``;`` or ``#``, as
# the character itself, percent-encoded (``%3F``, ``%253F``: up to nine times over, a bound that
# keeps the regex engine's memory small), or written as a JSON ``\u00xx`` escape.
_SEPARATOR = r"(?:[?&;#]|%(?:25){0,8}(?:3[Ff]|26|23|3[Bb])|\\u00(?:3[Ff]|26|23|3[Bb]))"
# ``name=``. A name cannot hold a separator, so each one is read once and the scan stays linear. It
# is at most 200 characters (a run of spaces in a listed name counts as one): the regex engine keeps state for each,
# hundreds of megabytes for a response that is one long run with no ``=``.
# ``level`` says how often the ``=`` was percent-encoded (None: not at all). Some HTML escapers write
# ``=`` as a character reference.
def _link_head(character):
    """``name=`` of a parameter; ``character`` is what the name is made of."""
    return re.compile(
        # A value can also be a bare query string, "access_token=abc&page=2".
        r"(?:" + _SEPARATOR + r"|\A(?=[\w.\[\]%+-]+=))"
        r"(?P<name>(?:(?!" + _SEPARATOR + r"|%(?:25){0,8}3[Dd]|\\u003[Dd])" + character + r"){1,200})"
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
# The same for what stands behind that quote, and with single quotes or nothing in them: ``/x?token='abc'def``. The rule
# for links can have hidden a closing single quote with the value: then the mask stands for both.
_LINK_VALUE = re.compile(r"""'""" + re.escape(MASK) + r"""(?!')|(?P<open>\\?["'])(?:(?!\s|["',:;&)}\]\\<]|[/?]?>)[^\r\n]*?)?(?P=open)""")
# The end of a tag straight behind a value in quotes, also of one that stands in an attribute's own quotes.
_TAG_CLOSES = re.compile(r"""["']?[/?]?>""")


# A name and its value in two fields of one object, attributes of one tag or elements side by side:
# ``{"name": "password", "value": "abc"}``. What the field that holds the name may be called, and the other.
_PAIR_WORD = (r"(?:parameter|param|property|prop|attribute|attr|setting|option|config|header|field|variable|var|env"
              r"|item|tag|entry|cookie)")
_NAME_FIELD = re.compile(r"@?(?:" + _PAIR_WORD + r"?[ _.-]?(?:name|key)|" + _PAIR_WORD + r"|id|label|k)", re.IGNORECASE)
_VALUE_FIELD = re.compile(r"@?(?:[^\r\n]{0,200}values?|val|v|content|default|#text)", re.IGNORECASE)
# These name an element rather than a setting (``<div id="token-list">``): the name of a pair may still follow.
_ID_FIELD = re.compile(r"@?(?:id|label)", re.IGNORECASE)
# No pair stands in tags without one of these: hostile text is long, and passed over for speed.
_TAGGED_WORD = re.compile(r"name|key|\bk\b|v|content|default|" + _PAIR_WORD, re.IGNORECASE)
# No object names a value without one of these, or an escape that may spell one: passed over for speed as well.
# Every name ``_VALUE_FIELD`` matches holds one: a name added there needs its word here, or it is never read.
_VALUE_WORD = re.compile(r"v|content|default|#text|\\", re.IGNORECASE)
_OBJECT_PART = re.compile(r"""["{}\[\]]""")
_OBJECT_COLON = re.compile(r"\s*:\s*")
_OBJECT_NEXT = re.compile(r"\s*(?:[:,}\]]|\Z)")
# A name in no double quotes, as a template without them writes it: ``{"name": password, "value": "abc"}``.
_PLAIN_NAME = re.compile(r"""[^"{}\[\],\r\n]{0,1300}""")
_SINGLE_STOP = re.compile(r"['\\]")
# A field's name with a quote of either kind, or none, on each side: ``{name: "password", 'value": "abc"}``. A name of
# two words is read whole, so that a quote missing from it does not make it the start of a string.
_LOOSE_FIELD = re.compile(r"""(?<![\w.$@#-])(?P<open>["']?)(?P<key>[@#]?[\w.$-]{1,200}(?: (?:name|key|values?))?)"""
                          r"""(?P<close>["']?)(?=\s*:)""", re.IGNORECASE)
# What is read one after the other to find those: such a name, and a mark with the string that begins behind it, if one
# does, and the prefix Python prints before that.
_LOOSE_PART = re.compile(r"""(?P<mark>[{}\[\](),:])\s*(?:(?P<prefix>""" + _PREFIX + r"""?)(?P<quote>["']))?|"""
                         + _LOOSE_FIELD.pattern, re.IGNORECASE)
# What follows the closing quote of a string there: as ``_OBJECT_NEXT``, or the next field of a pair with no comma before it.
_LOOSE_NEXT = re.compile(r"""\s*(?:[:,}\])]|\Z)|\s+["']?(?:""" + _NAME_FIELD.pattern
                         + r"""|(?:[\w.$-]{0,200}values?|val|v|content|default))["']?\s*:""", re.IGNORECASE)
# What such a name can hold behind a ":" of its own.
_LOOSE_REST = re.compile(r"""[^"',\r\n]*""")
_QUOTES_SWAPPED = {ord("'"): '"', ord('"'): "'"}
# A single quote that can end a string: no backslash before it, and behind it what can follow one.
_SINGLE_END = re.compile(r"(?<!\\)'(?=\s*(?:[:,}\]]|\Z))")
# A tag in what an element holds: a comment or a CDATA section is none.
_TAG_IN = re.compile(r"<(?!!)")
_NON_SPACE = re.compile(r"\S")
# A tag as XML allows it, whose attributes may hold a ``>``; the count keeps the regex engine's memory small.
_WELL_FORMED_TAG = re.compile("<" + _ELEMENT_NAME + r"""(?:\s+[^\s=<>"'/]+\s*=\s*(?:"[^"<]*"|'[^'<]*')){0,200}\s*/?>""")
# The same with a ``<`` in the quotes, as HTML allows it.
_WIDE_TAG = re.compile(_WELL_FORMED_TAG.pattern.replace("<]*", "]*"))
# Elements HTML never closes: what follows one of them is not inside it.
_VOID = frozenset(("area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                   "track", "wbr"))


# The patterns that find a name, built once with a name as one word and once with a space in a listed one read too.
# ``word``: a word that makes a name sensitive, wherever ``sensitive`` would see one. ``pair_or_none``: also a pair
# with nothing before the separator, ``password=&abc``. ``name``: the name alone. ``whole_name``: the name before a
# list, an object or a string; one whose quote is escaped is read where its string is, by _json_string_spans.
_Names = collections.namedtuple("_Names", "parts spaced word pair pair_or_none name whole_name link_head")


def _two_words(parts):
    """The two words of each listed name that has a _: built from the list, so a name added there is read alike."""
    return [part.split("_") for part in parts if "_" in part]


def _names_for(parts, spaced):
    between = "(?:[_-]|%s)" % _SPACES if spaced else "[_-]"
    # The space between two such words, for a name in no quotes: it takes in no other words.
    gap = "|".join(r"(?<=(?i:%s))%s(?=(?i:%s))" % (first, _SPACES, second) for first, second in _two_words(parts))
    head = _pair_head(r"(?:(?:" + gap + r")[\w.-]{1,200})?" if spaced else "")
    character = r"""[^\s"<>=]"""
    return _Names(
        parts,
        spaced,
        re.compile("(?=%s)" % "|".join(part.replace("_", between) for part in parts), re.IGNORECASE),
        re.compile(head + "(?P<value>" + _PAIR_VALUE + ")"),
        re.compile(head + "(?P<value>" + _PAIR_VALUE + r"|(?=[,;&}\]<>]))"),
        re.compile(head),
        re.compile(r"""(?!(?<=\\)["'])""" + head),
        _link_head("(?:%s|%s)" % (character, gap) if spaced else character))


# Where a listed name may stand with a space in it, as it is or in the usual encodings: only such a text is read a
# second time. A way missed here leaves that name unread, and never shows what reading it as one word finds.
_SPACE_WRITTEN = (r"(?:\+|%(?:25){0,8}(?:20|09|2[Bb])"
                  r"|(?:\\|%(?:25){0,8}5[Cc]){1,300}(?:[ \tt]|u00(?:20|09|2[Bb]))"
                  r"|&(?:#0{0,8}(?:32|9|43)|#[xX]0{0,8}(?:20|9|2[Bb])|Tab|plus);?)")

# What a list of names reads a text by: its names as one word, the same with a space in a listed one read too, and
# where such a name may stand with a space in it.
_Reading = collections.namedtuple("_Reading", "one_word spaced_too spaced_name")


def _reading(parts):
    spaced_name = "|".join(r"%s(?![_-]?%s)[ \t]*(?:%s[ \t]*){0,300}%s" % (first, second, _SPACE_WRITTEN, second)
                           for first, second in _two_words(parts))
    return _Reading(_names_for(parts, False), _names_for(parts, True), re.compile(spaced_name, re.IGNORECASE))


_FIRST_READING = _reading(_FIRST_PARTS)
_FULL_READING = _reading(SENSITIVE_PARTS)
# Which names the rules below read by. A context variable: the REST handler's process serves several requests.
# Text is read by ``_read_each_way``, which sets it; a parsed JSON field's name is read by every name (``sensitive``).
_NAMES = contextvars.ContextVar("restcollector_names", default=_FULL_READING.spaced_too)


# What joins the two words of a name: ``_``, ``-`` and backslashes (Markdown writes ``private\_key``, and a JSON reader
# drops the one of ``private\key``), and with ``space`` a space too, each as it is or in the usual encodings, a tab also
# as the ``\t`` of a string: all that ``_SPACE_WRITTEN`` knows. Every part is read in one way only, so that a long run of
# them stays linear; the count keeps the regex engine's memory small, and plain spaces and tabs are not counted.
def _added_name(space):
    """Where a name added to the list may stand; ``space``: also one written with a space."""
    plain, percent, decimal, hexadecimal, named, tab, blanks = (
        (r"\\_+-", "5[CF]|2[DB]|20|09", "9[25]|4[53]|32|9", "5[CF]|2[DB]|20|9", "bsol|lowbar|UnderBar|plus|Tab",
         r"|(?:(?<=\\)|(?<=5C))t", r"[ \t]*")
        if space else (r"\\_-", "5[CF]|2D", "9[25]|45", "5[CF]|2D", "bsol|lowbar|UnderBar", "", ""))
    return re.compile(r"private%s(?:(?:[%s]|(?:%%(?:25){0,8}|u00)(?:%s)|&(?:#0{0,8}(?:%s)|#X0{0,8}(?:%s)|%s);?%s)%s)"
                      r"{0,5000}key" % (blanks, plain, percent, decimal, hexadecimal, named, tab, blanks), re.IGNORECASE)


# Encoders leave letters as they are: only a text with such a name is read with the names added to the list. A way
# missed here leaves them unread, and never shows what is hidden without them.
_ADDED_NAME = _added_name(True)
# The same with no space in it. Where there is none, reading the names as one word again finds what it did without them.
_ADDED_AS_ONE_WORD = _added_name(False)


def _read_each_way(text, spans_of):
    """What to hide of ``text``: all that ``spans_of`` finds with every name read as one word, and, where a listed
    name may stand with a space in it, all it finds reading that too; first by the names the list began with, then,
    where a name added since may stand, by all of them. Every reading adds to the others, never stands alone: a value
    one newly hides can take in the start of another pair, and the rules that come after would show its end."""
    def read(names):
        token = _NAMES.set(names)
        try:
            return spans_of(text)
        finally:
            _NAMES.reset(token)

    spans = read(_FIRST_READING.one_word)
    if _FIRST_READING.spaced_name.search(text):
        spans = _also(spans, read(_FIRST_READING.spaced_too))
    if _ADDED_NAME.search(text):
        if _ADDED_AS_ONE_WORD.search(text):
            spans = _also(spans, read(_FULL_READING.one_word))
        if _FULL_READING.spaced_name.search(text):
            spans = _also(spans, read(_FULL_READING.spaced_too))
    return spans


# A "_" or "-" in a name as Markdown writes it, ``private\_key``: the rules for pairs see only ``_key``, behind the
# backslash.
_MARKDOWN_MARK = re.compile(r"(?<=\w)\\+[_-](?=\w)")


def _read_text(text, spans_of):
    """What to hide of a body, a record or a string in one that is no form: what ``_read_each_way`` finds in it, and
    in the same text without the backslashes Markdown puts in a name. That adds to the rest as well, and is left out
    where it cannot find anything."""
    spans = _read_each_way(text, spans_of)
    if not _MARKDOWN_MARK.search(text):
        return spans
    plain = _MARKDOWN_MARK.sub(lambda mark: mark.group()[-1], text)
    if not _FULL_READING.spaced_too.word.search(plain):
        return spans
    return _also(spans, _as_written(_read_each_way(plain, spans_of), text, _MARKDOWN_MARK))


def sensitive(name):
    """True when a field's name says it holds a secret."""
    if not isinstance(name, str):
        return False
    names = _NAMES.get()
    text = name.lower().replace("-", "_")
    if names.spaced:
        text = re.sub(_SPACES, "_", text)
    return any(part in text for part in names.parts)


def _query_spans(text):
    """``(start, end)`` of the value of every sensitive name of ``a=1&token=2`` (or ``a=1;token=2``, the older
    separator a server may still read), in order."""
    spans = []
    at = 0
    for part in re.split(r"([&;])", text):
        key, sep, _value = part.partition("=")
        if sep and sensitive(urllib.parse.unquote_plus(key)):
            spans.append((at + len(key) + 1, at + len(part)))
        at += len(part)
    return spans


def _mask_query(text, start=0, end=None):
    """A form, or a URL whose query stands between ``start`` and ``end``: the values of its sensitive names,
    those of the parameters of the links in it, and what is sensitive in the JSON it holds, written out or
    percent-encoded."""
    end = len(text) if end is None else end
    return _replaced(text, _read_each_way(text, lambda given: _query_text_spans(given, start, end)))


def _query_text_spans(text, start, end):
    """``(start, end)`` of what ``_mask_query`` hides."""
    pairs = [(first + start, last + start) for first, last in _query_spans(text[start:end])]
    # The links are looked for with the pairs already masked: a pair's value is no link to read.
    spans = _joined(pairs + _carried(_link_spans(_replaced(text, pairs)), pairs))
    # A URL's "?" and "#" separate as "&" does: JSON in the path or the query ends there.
    marked = list(text.replace("&", "\0"))
    for place in (start - 1, end):
        if 0 <= place < len(marked) and marked[place] in "?#":
            marked[place] = "\0"
    marked = "".join(marked)
    found = list(_packed_spans(text, 0, _DOCUMENT, marked))
    found.extend(_half_encoded_spans(text, 0, _DOCUMENT, marked))
    path = start - 1 if text[start - 1:start] == "?" else start
    for first, last in ((0, path), (start, end), (end, len(text))):
        found.extend(_split_spans(text, first, last))
    return _also(spans, found)


def _split_spans(text, start, end):
    """What to hide of the percent-encoded JSON in each parameter of a form, or of a URL's path, query or fragment,
    that has something in it left unencoded. A server reads a parameter whole, so it is read whole here too: the
    rest of a password would show behind a space or a "<"."""
    for part in _PARAMETER.finditer(text, start, end):
        if _SPLITS_PARAMETER.search(part.group()):
            for first, last in _encoded_spans(part.group(), runs=_PARAMETER):
                yield first + part.start(), last + part.start()


def _quoted_spans(text):
    """Of a text that may be a form, ``(start, end)`` of every field of a sensitive name with a quoted value: a
    secret in quotes may hold a ``&``, where ``_query_spans`` would cut it and show its end."""
    spans = []
    done = 0
    for field in _FORM_QUOTED.finditer(text):
        if field.start() >= done and sensitive(urllib.parse.unquote_plus(field.group("key"))):
            # What follows the closing quote is part of the field, as it is to ``_query_spans``.
            done = _FORM_END.search(text, field.end("value")).start()
            spans.append((field.end(), done))
    return spans


def _decoded(name):
    """A parameter's name as a server would read it, however often it was percent-encoded."""
    for _round in range(5):
        plain = urllib.parse.unquote_plus(name)
        if plain == name:
            break
        name = plain
    return name


def _value_end(text, start, level):
    """Where the parameter value that begins at ``start`` stops; ``level`` as in ``_link_head``."""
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
    link_head = _NAMES.get().link_head
    while True:
        head = link_head.search(text, at)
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
    pairs = _NAMES.get().pair
    pair = pairs.search(text)
    for start, end in _element_spans(text, form):
        begin = start
        # A quoted value the element stands in, and whose closing quote it takes, is hidden with it:
        # without that quote the pair rule would show the value up to the element.
        while pair is not None and pair.start() < start and pair.end() <= end:
            if pair.end() > start and sensitive(_pair_key(pair)):
                begin = min(begin, pair.start("value") + 1)
            pair = pairs.search(text, pair.end())
        if pair is not None and start <= pair.start() < end:
            pair = pairs.search(text, end)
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
    for match in _NAMES.get().pair.finditer(text):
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


def _quoted_stop(text, end, colon, opened, reached, link=False):
    """Where the value in quotes whose closing quote stands before ``end`` ends: there, or, when text that is not
    clearly something else stands straight behind it, where a value that is not in quotes does. ``reached``: for each
    kind of pair the furthest such end, so that hostile text is read once. ``link``: the value is a parameter of a
    link, which its fragment ends too, and which goes at least as far as the rule for links says."""
    if _AFTER_QUOTE.match(text, end):
        return end
    kind = "link" if link else colon
    if end >= reached.get(kind, 0):
        # Of a link kept as well: its value can end long before this, at a "#", and there may be many such links.
        stop = reached["far"] if link and end < reached.get("far", 0) else _value_stop(text, end, colon, opened)
        if link:
            reached["far"] = stop
            stop = next((mark.start() for mark in _LINK_END.finditer(text, end, stop) if mark.group() == "#"), stop)
            stop = max(stop, _value_end(text, end, None))
        # A quote, a bracket or the end of a tag behind the value is none of it.
        reached[kind] = stop if text[end:stop].strip("\"'`)]}/?") else end
    return reached[kind]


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
    past the separators it holds or begins with, at which ``_pair_spans`` stops."""
    spans = []
    opened = {"{": 0, "[": 0, "<": 0}
    at = 0  # up to here the brackets are counted, and the search for the next pair goes on
    counted = 0
    # Behind the last sensitive word there is no such pair, and hostile text full of quotes is slow to search.
    names = _NAMES.get()
    last = max((found.start() for found in names.word.finditer(text)), default=-1)
    while at <= last:
        match = names.pair_or_none.search(text, at)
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
    another (``Error: password: abc``), which the rules for pairs above step over, and of a value in quotes that
    goes on behind its closing quote, a parameter of a link among them."""
    opened = {"{": 0, "[": 0, "<": 0}
    reached = {}
    tag_ends = None  # where the tags end, and where the first that ends there began: read when it is first needed

    def closes_tag(begin, end):
        # Also where a ">" in an attribute before this one closed the tag as the brackets are counted:
        # ``<r a="1>2" ...``. Only a tag that began before the name, at ``begin``: one within the quotes is part of
        # the password, ``password="ab<b x="">cd"``.
        nonlocal tag_ends
        closes = _TAG_CLOSES.match(text, end)
        if closes and tag_ends is None:
            # Of two that end at one place the one read past its quotes comes last, began first, and stays.
            tag_ends = {place - past: start for start, place in _tag_areas(text) for past in (0, 1)}
        return closes and tag_ends.get(closes.end() - 1, len(text)) <= begin

    at = counted = 0
    hidden = 0  # the end of what is hidden behind the closing quote of a link's value
    names = _NAMES.get()
    last = max((found.start() for found in names.word.finditer(text)), default=-1)
    while at <= last:
        name = names.name.search(text, at)
        if name is None:
            break
        begin, at = name.start(), name.end()
        if not sensitive(_pair_key(name)):
            # What is in double quotes is read as a text of its own (_json_string_spans).
            quoted = _QUOTED.match(text, at)
            if quoted:
                at = quoted.end()
            continue
        # With "=", the parameter of a link ends where the rule for links says, unless text stands behind its closing
        # quote, and ``xmlns:token="urn:x"`` names a namespace.
        if begin and not name.group("colon") and (text[begin - 1] in "?&#" or text.endswith("xmlns:", 0, begin)):
            quoted = _LINK_VALUE.match(text, at) if text[begin - 1] != ":" else None
            # One that ends within what is hidden behind an earlier link adds nothing: hostile text has very many.
            if quoted and quoted.end() >= hidden and not closes_tag(begin, quoted.end()):
                _count_brackets(text, counted, begin + 1, opened)
                counted = begin + 1
                stop = _quoted_stop(text, quoted.end(), None, opened, reached, link=True)
                if stop > quoted.end():
                    # Only when more belongs to it: else the closing quote stays, as that rule leaves it.
                    start = max(quoted.end("open"), at + 1)
                    kept = text[stop - 1] == text[start - 1]
                    hidden = hidden if kept else stop
                    yield start, stop - kept
            continue
        _count_brackets(text, counted, begin + 1, opened)
        match = names.pair_or_none.match(text, begin)
        if match is None:
            counted = begin + 1
            continue
        start, end = match.span("value")
        if match.group("quoted") is not None:
            # The search goes on behind the quote: a name in what is hidden behind it may have a longer value.
            quote, at = text[start], end
            if not closes_tag(begin, end):
                end = _quoted_stop(text, end, match.group("colon"), opened, reached)
            start, end = start + 1, end - (text[end - 1] == quote)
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
    every value behind such a name and ``=>``; one in quotes there ends where ``_quoted_stop`` says. The rules for
    pairs stop inside these, and show what follows behind a mask."""
    if not _WHOLE.search(text):
        return
    yield from _php_spans(text)
    at = 0
    reached = {}
    printed = 0  # the end of the last of ``_printed_end``: names in it are read, but no such value again
    names = _NAMES.get()
    last = max((found.start() for found in names.word.finditer(text)), default=-1)
    while at <= last:
        name = names.whole_name.search(text, at)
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
                at = end
                if prefix:
                    at = end = max(end, _value_stop(text, value, ":", {}))
                else:
                    # In quotes, it may go on behind the closing one; one never closed ends with the text, and
                    # stays there.
                    end = _quoted_stop(text, end, ":", {}, reached)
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
    """What to hide of text that is neither JSON nor a form, and of a form with its fields hidden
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


def _object_spans(text, deep=0, cut=True):
    """``(start, end)`` of the value of every object that names it in another field, in either order: of JSON, and of
    text like it whose field names are in single quotes or none, or lack one of their quotes. ``deep`` as in
    ``_string_spans``. ``cut``: such a text may stop where it does because it was cut off."""
    if not _VALUE_WORD.search(text):
        return []
    spans = _pair_object_spans(text) if '"' in text else []
    if ":" in text:
        # As well, never instead: reading the text in another way must not show what this one hides.
        spans += _loose_object_spans(text, deep, cut)
    return spans


def _loose_object_spans(text, deep, cut):
    """``_object_spans`` of what ``_pair_object_spans`` cannot read: it is given the text with these names, and the
    strings in single quotes, in double quotes."""
    written, added, strings, unended = _double_quoted(text)
    if written is None:
        return []
    # The caller has read a text that nothing was changed in.
    found = _pair_object_spans(written, cut) if written != text else []
    for place in unended if cut else ():
        # A bracket behind a quote that is never closed may stand in the string: the text is read as cut off in it, too.
        found.extend((start, len(written)) for start, end in _pair_object_spans(written[:place + 1] + "x")
                     if end == place + 2)
    spans = [(start - bisect.bisect_left(added, start), end - bisect.bisect_left(added, end)) for start, end in found]
    for begin, end in strings:
        # Another object in a string in single quotes, where ``_json_string_spans`` finds none.
        if deep >= MAX_STRINGS_DEEP:
            spans.append((begin, end))
            continue
        held = text[begin:end]
        spans.extend((begin + start, begin + stop) for start, stop in _as_written(
            _joined(_object_spans(_unescaped(held), deep + 1, cut)), held))
    return spans


def _double_quoted(text):
    """``(written, added, strings, unended)``. ``written``: the text with each string in single quotes, and each name of
    a pair's field, in double quotes; None when the text has nothing of the kind. ``added``: where in ``written`` a quote
    stands that takes the place of none. ``strings``: where in ``text`` the strings in single quotes stand that may
    hold an object. ``unended``: where in ``written`` the first quote of each kind that is never closed stands."""
    parts, added, strings = [], [], []
    done = at = 0
    opened = []  # the brackets that stand open
    unclosed = {}  # where in ``written`` the first quote of each kind that ends nowhere is: hostile text has very many
    while True:
        found = _LOOSE_PART.search(text, at)
        if found is None:
            break
        at = found.end()
        name, mark, quote = found, found.group("mark"), found.group("quote")
        if mark:
            if mark in "{[":
                opened.append(mark)
            elif mark in "}]":
                del opened[-1:]
            if not quote:
                continue
            begin = at - 1
            # A list holds strings, and so does what stands behind a ":", whatever they look like.
            name = _LOOSE_FIELD.match(text, begin) if mark not in ":[(" and opened[-1:] != ["["] else None
            # ``"http://x": 5``: the name goes on behind that ":", to the quote that has another behind it.
            if name and _OBJECT_COLON.match(text, _LOOSE_REST.match(text, name.end()).end() + 1):
                name = None
        if name:
            at = name.end()
            key, quotes = name.group("key"), name.group("open") + name.group("close")
            # With no quote at all it is a field's name only in an object: ``name: value`` is a line of text, or YAML.
            # One that lacks a quote is written with both whatever it is: the other would seem to begin a string.
            if len(quotes) == 1 or (quotes != '""' and (quotes or opened[-1:] == ["{"])
                                    and (_NAME_FIELD.fullmatch(key) or _VALUE_FIELD.fullmatch(key))):
                parts.extend((text[done:name.start()], '"', key, '"'))
                if not name.group("open"):
                    added.append(name.start() + len(added))
                if not name.group("close"):
                    added.append(at + len(added))
                done = at
            continue
        if found.group("prefix"):
            start = found.start("prefix")
            parts.extend((text[done:start], " " * (begin - start)))
            done = begin
        if quote in unclosed:
            continue
        _inner, end = _quoted_end(text, at, _JSON_STOP if quote == '"' else _SINGLE_STOP, _LOOSE_NEXT)
        if end >= len(text):
            # Never closed: the names behind it are read all the same.
            unclosed[quote] = begin + len(added)
            continue
        if quote == "'":
            # The quotes in it change places with those around it, so that none of them ends it now.
            parts.extend((text[done:begin], text[begin:end + 1].translate(_QUOTES_SWAPPED)))
            done = end + 1
            if text.find("{", at, end) >= 0:
                strings.append((at, end))
        at = end + 1
    parts.append(text[done:])
    return "".join(parts) if done or unclosed else None, added, strings, tuple(unclosed.values())


def _pair_object_spans(text, cut=True):
    """``(start, end)`` of the value of every JSON object that names it in another field, in either order. The
    text need not be valid: what is outside every object is read as one, and a quote ends a string only before
    what can follow one. ``cut`` as in ``_object_spans``."""
    spans = []
    # The brackets open, innermost last, the first standing for what is outside every one. Each is None until a
    # name or a value is read in it (hostile text opens very many), else [whether the name read is sensitive
    # (None: none was read), where its values stand, where the value that it is itself began (None: it is none)].
    scopes = [None]
    at = 0
    last_single = None  # where the last single quote that can end a string stands
    plain_end = 0  # where the value in no quotes that was read last ends

    def scope():
        if scopes[-1] is None:
            scopes[-1] = [None, [], None]
        return scopes[-1]

    def close(end, cut=False):
        closed = scopes.pop()
        if not scopes:
            scopes.append(None)
        if closed is None:
            return
        named, values, began = closed
        # Behind a value the text stops in, or stops before the name of, a sensitive name may have stood.
        if named or (cut and named is None):
            spans.extend(values)
        if began is not None:
            scope()[1].append((began, end))

    while True:
        found = _OBJECT_PART.search(text, at)
        if found is None:
            break
        mark, at = found.group(), found.end()
        if mark in "{[":
            scopes.append(None)
        elif mark in "}]":
            close(at)
        else:
            inner, end = _quoted_end(text, at)
            colon = _OBJECT_COLON.match(text, end + 1)
            if not colon:
                at = end + 1
                continue
            # After a stray quote, the name is what stands behind the last one.
            key = _field_name(text, inner, end)
            at = colon.end()
            if _VALUE_FIELD.fullmatch(key):
                if text[at:at + 1] in ("{", "["):
                    scopes.append([None, [], at])
                    at += 1
                    continue
                if text[at:at + 1] == "'":
                    if last_single is None:
                        last_single = max((quote.start() for quote in _SINGLE_END.finditer(text)), default=-1)
                    if at >= last_single:
                        # Never closed: all behind it may be the value. The names in it are read all the same.
                        scope()[1].append((at + 1, len(text)))
                        at += 1
                        continue
                plain = text[at:at + 1] not in ('"', "'")
                start, end, at = _string_or_scalar(text, at)
                if plain:
                    # It may hold a space, a comma or a bracket. The names in it are read all the same, and one
                    # that begins inside another ends where that does: hostile text has very many.
                    if start >= plain_end:
                        plain_end = max(end, _value_stop(text, start, ":", {"{": 1, "[": 1, "<": 0}))
                    end = plain_end
                scope()[1].append((start, end))
            elif text[at:at + 1] != '"' and _NAME_FIELD.fullmatch(key):
                # Only a sensitive one counts: ``"key": 5`` does not say which setting this is.
                if sensitive(_unescaped(_PLAIN_NAME.match(text, at).group())):
                    scope()[0] = True
            elif _NAME_FIELD.fullmatch(key):
                start, end, at = _string_or_scalar(text, at)
                if sensitive(_unescaped(text[start:end])):
                    scope()[0] = True
                # An id or a label does not say which setting this is: its name may be still to come.
                elif end < len(text) and not _ID_FIELD.fullmatch(key) and scope()[0] is None:
                    scope()[0] = False
    while len(scopes) > 1:
        close(len(text), cut)
    close(len(text))
    return [(first, last) for first, last in spans if last > first]


def _quoted_end(text, at, parts=_JSON_STOP, behind=_OBJECT_NEXT):
    """``(inner, end)`` of the string that goes on at ``at``: ``end`` is where the quote that ends it stands, the
    first before only what can follow a string (the end of the text when none does), and ``inner`` what follows
    the last quote before it that does not (``at`` when there is none). ``parts``: the quote and the backslash;
    ``behind``: what can follow a string."""
    inner = at
    while True:
        found = parts.search(text, at)
        if found is None:
            return inner, len(text)
        at = found.end()
        if found.group() == "\\":
            at += 1
        elif behind.match(text, at):
            return inner, at - 1
        else:
            inner = at


def _field_name(text, start, end):
    """The name of a field that is written between ``start`` and ``end``; the end of one longer than any is."""
    return _unescaped(text[max(start, end - 1300):end])


def _string_or_scalar(text, at):
    """``(start, end, behind)`` of the string (what is between its quotes) or the number or word at ``at``, and
    where to read on."""
    quote = text[at:at + 1]
    if quote not in ('"', "'"):
        end = _JSON_SCALAR.match(text, at).end()
        return at, end, end
    start = at + 1
    inner, end = _quoted_end(text, start, _JSON_STOP if quote == '"' else _SINGLE_STOP)
    if quote == '"' and inner > start and _OBJECT_COLON.match(text, end + 1):
        # No string of a field's value has a ":" behind it: a comma or a quote is missing before the next field.
        key = _field_name(text, inner, end)
        if _NAME_FIELD.fullmatch(key) or _VALUE_FIELD.fullmatch(key):
            held = text[start:inner - 1].rstrip()
            return start, start + len(held) - held.endswith('"'), inner - 1
    return start, end, end + 1


def _tag_pair(text, at, stop):
    """``(named, holds, values)`` of the attributes between ``at`` and ``stop``: whether one of them holds a
    sensitive name (None: none holds a name), whether it names what the element holds too, and where the values
    beside it stand."""
    named, holds, values = None, False, []
    while True:
        found = _ATTRIBUTE.search(text, at, stop)
        if found is None:
            return named, holds, values
        at = found.end()
        prefix, _colon, name = found.group("name").rpartition(":")
        start, end = found.span("bare")
        if found.group("quote"):
            closed = _ATTRIBUTE_END[found.group("quote")].search(text, at)
            start, end = at, closed.start() if closed else len(text)
            at = end + 1 if end < stop else at
        # ``xmlns:key="urn:x"`` names a namespace.
        if prefix == "xmlns":
            continue
        if _VALUE_FIELD.fullmatch(name):
            values.append((start, end))
        elif _NAME_FIELD.fullmatch(name):
            if end - start <= 1300 and sensitive(html.unescape(text[start:end])):
                named = True
                holds = holds or not _ID_FIELD.fullmatch(name)
            elif named is None and end < len(text) and not _ID_FIELD.fullmatch(name):
                named = False


def _element_text(text, start, end):
    """The text of an element that names a field, a comment or a CDATA section in it included; an empty one when
    it holds an element, or more than a name would."""
    if end - start > 1300:
        return ""
    held = text[start:end].strip()
    return "" if _TAG_IN.search(held) else html.unescape(held)


def _tagged_spans(text):
    """``(start, end)`` of the value of every name and value pair in tags: ``<p name="password" value="abc"/>``,
    ``<p name="password">abc</p>`` and ``<p><name>password</name><value>abc</value></p>``. In no order."""
    if "<" not in text or not _TAGGED_WORD.search(text):
        return []
    spans = []
    names = {}  # one copy of each element's name: hostile text opens very many
    closed_voids = None  # the elements of _VOID that the text closes somewhere: those are XML's
    # The text, then each CDATA section, comment and instruction as a text of its own; with each, the closing
    # marks that do not come in it, which are not searched for again: hostile text opens very many.
    parts = [(0, len(text), frozenset())]
    while parts:
        at, last, missing = parts.pop()
        # The elements open, innermost last, the first standing for the text itself: the name of each in
        # ``tags``, and in ``kept``, for those that need it, [where what it holds begins (None: not needed),
        # whether an attribute names that, whether a name in it is sensitive (None: none was read), the values
        # in it].
        tags = [""]
        kept = {0: [None, False, False, []]}
        count = {}

        def close(end, cut=False):
            tag = tags.pop()
            count[tag] = count.get(tag, 0) - 1
            record = kept.pop(len(tags), None)
            if record is None:
                return
            start, holds, named, values = record
            if holds:
                spans.append((start, end))
            if named or (cut and named is None):
                spans.extend(values)
            if start is None:
                return
            local = tag.rpartition(":")[2]
            if _VALUE_FIELD.fullmatch(local):
                kept.setdefault(len(tags) - 1, [None, False, None, []])[3].append((start, end))
            elif _NAME_FIELD.fullmatch(local):
                held = _element_text(text, start, end)
                parent = kept.setdefault(len(tags) - 1, [None, False, None, []])
                if sensitive(held):
                    parent[2] = True
                elif held and not cut and parent[2] is None and not _ID_FIELD.fullmatch(local):
                    parent[2] = False

        while True:
            found = _ELEMENT_INNER.search(text, at, last)
            if found is None:
                break
            at = found.end()
            if found.group("skip"):
                closing = _SKIPPED[found.group("skip")]
                end = -1 if closing in missing else text.find(closing, at, last)
                if end < 0:
                    end, missing = last, missing | {closing}
                parts.append((at, end, missing))
                at = end
                continue
            tag = found.group("tag")
            if tag is None:
                tag = found.group("closes")
                if count.get(tag):
                    while tags[-1] != tag:
                        close(found.start())
                    close(found.start())
                continue
            whole = _WELL_FORMED_TAG.match(text, found.start(), last)
            stop = whole.end() - 1 if whole else _TAG_END.search(text, at, last).start()
            holds = False
            if stop > at:
                named, holds, values = _tag_pair(text, at, stop)
                if named or (named is None and stop == len(text)):
                    spans.extend(values)
            if not whole:
                # Read on past a "<" in quotes too: the name may stand behind it.
                wide = _WIDE_TAG.match(text, found.start(), last)
                if wide:
                    named, names_itself, values = _tag_pair(text, at, wide.end() - 1)
                    if named:
                        spans.extend(values)
                    # What it holds is hidden from here on; ``<e a="<" key="password"/>`` holds nothing.
                    holds = holds or (names_itself and not wide.group().endswith("/>"))
            ended = text[stop:stop + 1] == ">"
            at = stop + ended
            if text[stop - 1:stop] == "/" and ended:
                continue
            if tag.lower() in _VOID:
                if closed_voids is None:
                    closed_voids = {closes.group("closes") for closes in _ELEMENT_CLOSE.finditer(text)
                                    if closes.group("closes").lower() in _VOID}
                if tag not in closed_voids:
                    if holds:
                        end = text.find("<", at, last)
                        end = last if end < 0 else _sections_end(text, end)
                        spans.append((at, end))
                    continue
            local = tag.rpartition(":")[2]
            if holds or _VALUE_FIELD.fullmatch(local) or _NAME_FIELD.fullmatch(local):
                kept[len(tags)] = [at, holds, None, []]
            tags.append(names.setdefault(tag, tag))
            count[tag] = count.get(tag, 0) + 1
        while tags:
            close(last, cut=last == len(text))
    # White space alone is no value.
    return [(first, last) for first, last in spans if _NON_SPACE.search(text, first, last)]


def _string_spans(text, deep=1, cut=True, encoded=True):
    """What to hide of a string of a JSON document, the ``deep``-th string inside another: the
    sensitive parameters of its links, what sensitive XML elements and attributes hold, the values of
    its "name: value" and name and value pairs, and the same of the JSON in it, percent-encoded JSON included
    (``encoded``: False when the caller reads that itself). ``cut`` as in ``_object_spans``."""
    spans = _link_spans(text)
    if "<" in text:
        spans += _element_spans(text, False) + _attribute_spans(text) + _tagged_spans(text)
    # Joined as they come: a long text can have very many, and each rule finds much the same ones.
    spans = _joined(spans)
    if not _is_document(text):
        spans = _also(_also(spans, _named_spans(text)), _whole_spans(text))
    spans = _also(spans, _object_spans(text, deep, cut))
    if encoded:
        spans = _also(spans, _half_encoded_spans(text, deep))
    # Without a quote there is no string to read, so the encoded values are looked for here; with one, in each
    # stretch between two. Both would double the work at every level.
    if '"' in text:
        return _also(spans, _json_string_spans(text, deep, encoded))
    return _also(spans, _encoded_spans(text, deep)) if encoded else spans


# A private key block, as PEM, OpenSSH, PGP and ssh.com write one, is found by its marker lines, whatever name it stands
# under. A dash or a space of such a line may reach us percent-encoded (more than once), as a JSON escape or as a
# character reference, and a space as a form's "+". Every count in a marker line is fixed or bounded: an open one is
# quadratic on a long run of dashes or backslashes.
_DASH = r"(?:-|\\-|%(?:25){0,8}2[Dd]|\\{1,300}u002[Dd]|&#(?:0{0,8}45|[xX]0{0,8}2[Dd]);)"
_GAP = r"(?:[ \t+]|%(?:25){0,8}(?:20|2[Bb])|\\{1,300}u0020|&#(?:0{0,8}32|[xX]0{0,8}20);)"
# Five dashes (RFC 7468), or ssh.com's four and a space.
_KEY_LINE = re.compile(r"(?:%(d)s{5}|%(d)s{4}%(g)s)(?:(?P<begin>BEGIN)|END)%(g)s(?:[A-Z0-9]{1,20}%(g)s){0,4}"
                       r"PRIVATE%(g)sKEY(?:%(g)sBLOCK)?(?:%(d)s{5}|%(g)s%(d)s{4})" % {"d": _DASH, "g": _GAP})
# Where the value that carries a block can end: a string's quote, an element's closing tag, the next parameter of a
# form ("&" that begins no character reference). The base64 of a key holds none of them, its header lines can.
_KEY_VALUE_STOP = re.compile(r'(?P<quote>")|(?P<tag></|\]\]>)|(?P<amp>&)(?!#?\w{1,40};)')
# What stands before a quote that opens a value.
_KEY_OPENS = re.compile(r"(?:\A|[:,\[{(=])\s*\Z")
# A line break or white space, however it is written. Taken out one at a time: a pattern that repeats a group over the
# whole of a long text holds a hundred times its size in memory.
_KEY_BREAK = re.compile(r"\s+|\++|\\[rn]?|%(?:25){0,8}(?:0[AaDd]|20)|&#(?:0{0,8}1[03]|[xX]0{0,8}[AaDd]);")
# The header lines of a block ("Comment: ...", as PGP and ssh.com write them) hold any text. They are read by the line
# feed that ends the BEGIN line, as it is written there; a backslash at the end of one carries it on to the next line.
_KEY_NEWLINE = re.compile(r"[ \t]{0,100}(?:\r|\\{1,15}r|%(?:25){0,8}0[Dd]|&#(?:0{0,8}13|[xX]0{0,8}[Dd]);)?"
                          r"(?P<feed>\n|\\{1,15}n|%(?:25){0,8}0[Aa]|&#(?:0{0,8}10|[xX]0{0,8}[Aa]);)")
_KEY_HEADER = re.compile(r"[ \t+]{0,100}[A-Za-z][A-Za-z0-9-]{0,63}(?::|%(?:25){0,8}3[Aa])")
_KEY_CONTINUES = re.compile(r"(?:\\|%(?:25){0,8}5[Cc])(?:\r|%(?:25){0,8}0[Dd])?\Z")
# The next parameter of a form, where white space has shown that the text may be none.
_KEY_NEXT_FIELD = re.compile(r"&[^\s&=]{1,200}=")
_KEY_TAG = re.compile("<(?P<name>" + _ELEMENT_NAME + r")(?=[\s/>])")
_KEY_SPACE = re.compile(r"\s")


def _key_carrier(text, since, start):
    """What is seen to open before the BEGIN line at ``start``, so that its close can end a block with no END line:
    ``(quote, closer, pair)``, the backslashes before an opening quote (None: no quote), the closing tag of an
    element or the end of a CDATA section (None: neither), and True behind a form's ``name=``. Only ``text`` from
    ``since`` is looked through; what opened before it is not known, which hides more."""
    quote = closer = None
    found = text.rfind('"', since, start)
    if found >= 0:
        window = text[max(since, found - 300):found]
        slashes = len(window) - len(window.rstrip("\\"))
        before = text[max(0, found - slashes - 20):found - slashes]
        quote = slashes if _KEY_OPENS.search(before) else None
    left = text.rfind("<", since, start)
    if left >= 0:
        opening = _KEY_TAG.match(text, left)
        right = text.find(">", left, start)
        if text.startswith(_CDATA, left):
            closer = _SKIPPED[_CDATA]
        elif opening and right >= 0 and text[right - 1] != "/":
            closer = "</" + opening.group("name")
    equals, amp = text.rfind("=", since, start), text.rfind("&", since, start)
    pair = equals > amp and not _KEY_SPACE.search(text, equals + 1, start)
    return quote, closer, pair


def _key_headers_end(text, behind, limit):
    """Where the header lines of a block end whose BEGIN line ends at ``behind``. One that no line feed ends is not
    passed: the value may end in it."""
    newline = _KEY_NEWLINE.match(text, behind)
    if newline is None:
        return behind
    feed, at, continued = newline.group("feed"), newline.end(), False
    while continued or _KEY_HEADER.match(text, at):
        end = text.find(feed, at, limit)
        if end < 0:
            break
        continued = _KEY_CONTINUES.search(text, max(at, end - 50), end) is not None
        at = end + len(feed)
    return at


def _key_value_end(text, behind, limit, carrier, doubt):
    """Where a block with no END line stops: at the first close of what ``carrier`` (see ``_key_carrier``) says was
    opened around it, else at ``limit``. ``behind``: where its BEGIN line ends. With ``doubt``, a mark that may be text
    of the block is no close: one in a header line, and in a text with white space an "&" before no "name="."""
    quote, closer, pair = carrier
    spaced, looked = False, behind
    for stop in _KEY_VALUE_STOP.finditer(text, _key_headers_end(text, behind, limit) if doubt else behind, limit):
        at = stop.start()
        if stop.group("tag"):
            after = text[at + len(closer or ""):at + len(closer or "") + 1]
            hit = closer is not None and text.startswith(closer, at) and (
                closer[-1] == ">" or after in ("", ">") or after.isspace())
        elif stop.group("amp"):
            # A form as it is sent has no white space: in a text with some, only "&name=" is surely a parameter.
            spaced, looked = spaced or _KEY_SPACE.search(text, looked, at) is not None, at
            hit = pair and (not doubt or not spaced or _KEY_NEXT_FIELD.match(text, at) is not None)
        else:
            # A quote with more backslashes than the opening one stands inside the string.
            hit = quote is not None and not text.endswith("\\" * (quote + 1), behind, at)
        if not hit:
            continue
        # A value that ends straight behind the BEGIN line: the key is sent line by line, and all of it follows.
        if not _KEY_BREAK.sub("", text[behind:at]):
            return limit
        while stop.group("quote") and text[at - 1] == "\\":
            at -= 1
        return at
    return limit


def _key_block_spans(text):
    """``(start, end)`` of every private key block in ``text``, in order, from its BEGIN line to the next END line.
    With no END line, or another BEGIN before it, the block stops where the value that carries it is seen to end,
    and otherwise at that END line or the end of the text: an end that is not certain hides more, never less. So the
    text is read twice, with and without ``doubt`` (see ``_key_value_end``), and what either reading hides is hidden:
    a block that goes on past a mark can take in the BEGIN line of another one, which by itself hides more."""
    # Labels are in capitals (RFC 7468): most texts need no look at all.
    if "PRIVATE" not in text:
        return []
    begins, ends = [], []
    for line in _KEY_LINE.finditer(text):
        if line.group("begin"):
            begins.append(line.span())
        else:
            ends.append(line.end())
    return _joined(_key_spans_read(text, begins, ends, False) + _key_spans_read(text, begins, ends, True))


def _key_spans_read(text, begins, ends, doubt):
    """One reading for ``_key_block_spans``, of the ``(start, end)`` of the BEGIN lines and the ends of the END lines."""
    spans = []
    done = since = at_end = 0
    for index, (start, behind) in enumerate(begins):
        if start < done:
            continue
        while at_end < len(ends) and ends[at_end] <= start:
            at_end += 1
        done = ends[at_end] if at_end < len(ends) else len(text)
        if at_end == len(ends) or (index + 1 < len(begins) and begins[index + 1][0] < done):
            # The search backwards goes on from the last one, and the one forwards never passes the next END
            # line, so each reading walks a text of very many BEGIN lines once.
            carrier = _key_carrier(text, since, start)
            since = start
            done = _key_value_end(text, behind, done, carrier, doubt)
        spans.append((start, done))
    return spans


def _mask_string(text, redactor):
    """A string of a JSON document, a field's name included, ready to show."""
    # The secrets first: a link's value is cut at a space or a ``&``, and a secret that holds one
    # would no longer be found whole, so the rest of it would show.
    text = redact_text(text, redactor)
    # Not _mask_query: a string is no form or URL of its own. _string_spans reads its links, the encoded
    # values in it and the JSON written out in it.
    return _replaced(text, _also(_read_text(text, _string_spans), _key_block_spans(text)))


def _shown_names(value, redactor):
    """The names of a JSON object's fields as they are shown, in order and each only once."""
    shown = {}
    numbers = {}  # the next number for a name, so many equal names stay linear
    for key in value:
        name = base = _mask_string(key, redactor)
        # Two links can differ in the token alone; both fields are still shown.
        while name in shown:
            number = numbers.get(base, 2)
            numbers[base] = number + 1
            name = "%s (%d)" % (base, number)
        shown[name] = True
    return list(shown)


def _key_lines(items):
    """The places in a JSON list to hide whole because they are lines of a private key: those behind a BEGIN line in
    an earlier item, up to the item with its END line. With no END line, the text items that follow a BEGIN line
    which was the end of its item."""
    held = set()
    opened = alone = None  # the item of the first BEGIN with no END yet, and of the first BEGIN that ends its item
    for place, item in enumerate(items):
        if not isinstance(item, str):
            if alone is not None:
                held.update(range(alone + 1, place))
            opened = alone = None
            continue
        last = None
        for last in _KEY_LINE.finditer(item) if "PRIVATE" in item else ():
            if opened is not None and not last.group("begin"):
                held.update(range(opened + 1, place + 1))
                opened = alone = None
        if last is not None and last.group("begin"):
            opened = place if opened is None else opened
            if alone is None and not _KEY_BREAK.sub("", item[last.end():]):
                alone = place
    if alone is not None:
        held.update(range(alone + 1, len(items)))
    return held


def _mask_json(value, redactor):
    """A parsed JSON value with the value of every sensitive field replaced, the value fields of an object
    that names a sensitive setting, in every string and field's name what ``_string_spans`` and
    ``_key_block_spans`` find, and in a list the lines of a private key (``_key_lines``)."""
    if isinstance(value, dict):
        named = any(isinstance(item, str) and sensitive(item) and _NAME_FIELD.fullmatch(key)
                    for key, item in value.items())
        return {name: MASK if sensitive(key) or (named and _VALUE_FIELD.fullmatch(key)) else _mask_json(item, redactor)
                for name, (key, item) in zip(_shown_names(value, redactor), value.items())}
    if isinstance(value, list):
        held = _key_lines(value)
        return [MASK if place in held else _mask_json(item, redactor) for place, item in enumerate(value)]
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


def _as_written(spans, written, escapes=_JSON_ESCAPE):
    """``spans``, in order, of the string that ``written`` stands for between its quotes, as they stand
    in ``written``."""
    escapes = escapes.finditer(written)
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


def _json_string_spans(text, deep=0, encoded=True):
    """What to hide of the JSON in a text, which need not be valid: the value behind each sensitive name
    in quotes, and in every stretch between two quotes what ``_string_spans`` finds (``deep``: how many
    strings the text is inside; ``encoded`` as in ``_string_spans``)."""
    # A string without an escape has had its XML read as it is (_string_spans).
    if "<" in text and (not deep or "\\" in text):
        plain = _unescaped(text)
        # Without an escape this is the caller's own text, whose name and value pairs in tags it reads itself:
        # hostile text with a spaced name, which is read twice, took longest there.
        tagged = _tagged_spans(plain) if "\\" in text else []
        yield from _as_written(_joined(_element_spans(plain, False) + _attribute_spans(plain) + tagged), text)
    hidden = 0
    word = _NAMES.get().word
    for begin, end in _json_strings(text):
        # One that only starts inside a hidden value goes on behind it, and is read.
        if end <= hidden:
            continue
        written = text[begin:end]
        # Without one of the words, or an escape that could spell one, no name here is sensitive: passed
        # over for speed, a long text can have very many of these stretches. In an object that is cut off
        # the name can be missing.
        escaped = "\\" in written
        if not (escaped or "%" in written or "{" in written or word.search(written)):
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
        # What stands between two strings (``{value: 5, token: "abc"}``) is no text that was cut off at its end.
        between = not begin or _BETWEEN.match(written)
        found = _string_spans(_unescaped(written) if escaped else written, deep + 1, not between, encoded)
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


def _percent_decoded(text):
    """``text`` with one level of percent-encoding taken off, ``+`` a space, one character for each escape so
    that ``_as_written`` can find the places again."""
    def character(escape):
        code = int(escape.group()[1:], 16)
        # A byte of a letter outside ASCII is not read as a character of its own: %A0 and %85 would be white
        # space, and end a value in the middle of the letter.
        return chr(code) if code < 128 else "\ufffd"
    return _PERCENT.sub(character, text.replace("+", " "))


def _read_on(text, marked, begins, found, stop):
    """Where the parameter ends whose first JSON text is ``found``: at ``stop``, its first separator, unless that
    stands in a value of this text or of one behind it (``"id":5,"password":"a&b"``); then at the first separator
    behind that value, and so on. ``marked`` and ``begins`` as in ``_packed_spans``."""
    while found and found.start() < stop:
        end = found.start()
        if text[end] not in "{[":
            # Of a field with no bracket before it, the value: behind the colon that was matched last, since the name
            # can hold one too (``"wsse:Password"``). A number there ends at the separator.
            end = _JSON_COLON.match(text, found.end() - 1).end()
        if text[end:end + 1] == "'":
            closes = _ATTRIBUTE_END["'"].search(text, end + 1)
            end = closes.end() if closes else len(text)
        elif text[end:end + 1] in ("{", "[", '"'):
            end = _json_value(text, end)[1]
        if end > stop:
            stop = marked.find("\0", end)
            stop = len(text) if stop < 0 else stop
        found = begins.search(text, max(end, found.end()))
    return stop


def _half_encoded_spans(text, deep, begins=_DOCUMENT, marked=None):
    """What to hide of the JSON in a text that was encoded in part, its quotes or brackets left as they are:
    ``{"password"%3A"abc"}``, ``"password":+"abc"``; in no order. A server decodes a parameter before it reads the
    JSON, so the text is read decoded here as well. ``deep``, ``begins`` and ``marked`` as in ``_packed_spans``."""
    if not _WRITTEN_MARK.search(text) or not _WRITTEN_ESCAPE.search(text):
        return ()
    marked = _percent_decoded(text.replace("&", "\0") if marked is None else marked)
    # What is encoded in full is read by the callers: again here, it would double the work at each level.
    found = _joined(_packed_spans(_percent_decoded(text), deep, begins, marked, encoded=False))
    return _as_written(found, text, _PERCENT)


def _packed_spans(text, deep, begins, marked=None, encoded=True):
    """What to hide of the JSON texts that stand written out in a parameter's value, and of the encoded values
    between them; in no order. ``begins`` finds where one begins. ``marked``: ``text`` with NUL for each ``&``
    that separates parameters (all of them unless given: an ``&`` that was encoded separates none).
    ``encoded`` as in ``_string_spans``."""
    marked = text.replace("&", "\0") if marked is None else marked
    at = 0
    read = 0  # how far a text that goes past an ``&`` has been read
    while True:
        found = begins.search(text, at)
        gap = found.start() if found else len(text)
        for start, stop in _encoded_spans(text[at:gap], deep) if encoded else ():
            yield start + at, stop + at
        if found is None:
            return
        # Read as the parameter a server gets, which ends at the next ``&``: one that was cut off must not take
        # the next parameter's closing marks as its own.
        at = marked.find("\0", gap)
        at = len(text) if at < 0 else at
        for start, stop in _string_spans(text[gap:at], deep, encoded=encoded):
            yield start + gap, stop + gap
        # And as far as its quotes and brackets say, where that is further: an ``&`` may stand in one of its strings.
        # Each part of the text is walked once for this, however many texts begin in it.
        if gap < read:
            continue
        read = _read_on(text, marked, begins, found, at)
        if read == at:
            continue
        # A value hidden up to the ``&`` because its name may have been cut off is hidden to its end: the brackets
        # can be those of the next parameter, which say nothing of this one's name.
        held = text[gap:read]
        cut = [start for start, stop in _object_spans(text[gap:at], deep) if stop == at - gap]
        if cut:
            start = min(cut)
            opens = start - (held[start - 1:start] == '"')
            stop = _json_value(held, opens)[1] if held[opens] in '"{[' else len(held)
            yield start + gap, stop + gap
        # The encoded values behind the first ``&`` are read by the turns of this loop that follow. Reading them
        # here too would double the work at each level, so only the first level, which happens once, does.
        for start, stop in _string_spans(held, deep, encoded=encoded and not deep):
            yield start + gap, stop + gap


def _encoded_spans(text, deep=0, runs=_ENCODED_RUN):
    """What to hide of the percent-encoded JSON in a text; in no order. Only the sensitive values are given,
    as they stand in ``text``. ``deep``: how many strings and encodings the text is inside. ``runs``: what one
    encoded value can be."""
    if "%" not in text or not _ENCODED_MARK.search(text):
        return
    for run in runs.finditer(text):
        written, begin = run.group(), run.start()
        mark = _ENCODED_MARK.search(written)
        if mark is None:
            continue
        if deep >= MAX_STRINGS_DEEP:
            # Not read any further, so each parameter that may hold JSON is hidden whole.
            at = 0
            while mark:
                start = max(written.rfind(sign, at, mark.start()) for sign in "=&?#") + 1
                start = max(start, at)
                ended = _PARAMETER_END.search(written, mark.end())
                at = ended.start() if ended else len(written)
                yield begin + start, begin + at
                mark = _ENCODED_MARK.search(written, at)
            continue
        plain = _percent_decoded(written)
        # One copy serves where no parameter ends: a long text is held once for each level it is encoded.
        marked = _PARAMETER_END.sub("\0", written)
        marked = plain if marked == written else _percent_decoded(marked)
        found = list(_packed_spans(plain, deep + 1, _DOCUMENT, marked))
        found.extend(_half_encoded_spans(plain, deep + 1, _DOCUMENT, marked))
        found = _joined(found)
        for start, stop in _as_written(found, written, _PERCENT):
            yield begin + start, begin + stop


def _near_json_spans(text):
    """``(start, end)`` of what to hide of a text that begins as JSON does and is none."""
    spans = _also(_also(_loose_spans(text), _whole_spans(text)), _json_string_spans(text))
    spans = _also(_also(spans, _object_spans(text)), _tagged_spans(text))
    return _also(_also(spans, _encoded_spans(text)), _half_encoded_spans(text, 0))


def _plain_spans(text, first):
    """``(start, end)`` of what to hide of a text that is not JSON and was not sent as a form. ``first``: its first
    character other than white space, as it was before the secrets were replaced."""
    # Only a guess, so the rules for loose text apply as well: ``token:YWJj==`` looks like a form too.
    # XML without a space does once it holds a ``=``, and is never one: its elements would be read as
    # part of a name and shown. A tag that nothing closes is no XML: ``<token>=abc`` is a pair. An empty
    # one is: ``<token/>a=5``. Nor is a link in brackets (``<https://h/x?token=abc>;rel="next"``) a form:
    # it would lose its ``>``.
    form, hidden = False, []
    stripped = text.strip()
    opening = _ELEMENT_TAG.match(stripped)
    pairs = first != "<" or ("</" not in text and opening and not opening.group().endswith("/>"))
    if pairs and not re.search(r"\s", stripped):
        # Either way round: a quoted value may hold the text's only ``=``, or a ``&`` with none after it.
        fields = _quoted_spans(text)
        quoted = _replaced(text, fields)
        if _FORM.fullmatch(stripped) or _FORM.fullmatch(quoted.strip()):
            form = True
            hidden = _joined(fields + _carried(_query_spans(quoted), fields))
            text = _replaced(text, hidden)
    # One JSON string alone is read as what it holds: its line breaks are escapes here, and would end no value.
    alone = _is_document(text, '"')
    spans = _loose_spans(text, form, not alone)
    if not alone:
        spans = _also(spans, _whole_spans(text))
    # The XML rule of that would take the rest of the form behind ``<token>=abc&page=2``.
    if not form or '"' in text:
        spans = _also(spans, _json_string_spans(text))
    if not alone:
        spans = _also(spans, _object_spans(text))
    # With an escape in it, one string alone has these read by _json_string_spans, as what it stands for.
    if not alone or "\\" not in text:
        spans = _also(spans, _tagged_spans(text))
    spans = _also(_also(spans, _encoded_spans(text)), _half_encoded_spans(text, 0))
    if form:
        spans = _also(spans, _split_spans(text, 0, len(text)))
    return _joined(hidden + _carried(spans, hidden))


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
        return redact_text(_replaced(text, _also(_read_text(text, _near_json_spans), _key_block_spans(text))), redactor)
    text = redact_text(text, redactor)
    if "x-www-form-urlencoded" in (content_type or "").lower():
        spans = _read_each_way(text, lambda given: _query_text_spans(given, 0, len(given)))
        return redact_text(_replaced(text, _also(spans, _key_block_spans(text))), redactor)
    spans = _read_text(text, lambda given: _plain_spans(given, first))
    return redact_text(_replaced(text, _also(spans, _key_block_spans(text))), redactor)


def mask_text(text, redactor, content_type=""):
    """A request body or a sample record, ready to show (not yet cut): secrets replaced; the value
    of every JSON or form field, of every parameter of a link, of every "name: value" pair and XML
    attribute, and what an XML element holds, with a sensitive name replaced, and the value of every
    JSON or XML name and value pair with such a name, in JSON strings and percent-encoded JSON too;
    and every private key block, under any name or none.
    Text nested too deeply to be walked is not shown at all."""
    try:
        return _mask_structured(_clean(text), redactor, content_type)
    except RecursionError:
        return HIDDEN_DEPTH


def mask_body(body, content_type, redactor, mask=None):
    """The request body (bytes) as shown (by ``mask``: ``mask_text`` or ``hide_text``), or None for a request
    with none."""
    if body is None:
        return None
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8")
        except UnicodeDecodeError:
            return "(%d bytes that are not text)" % len(body)
    return (mask or mask_text)(body, redactor, content_type)


def mask_url(url, redactor):
    """The URL as sent, with the secrets replaced and the value of every sensitive parameter
    replaced: of the query, the fragment, and a link held in another parameter; and every sensitive value
    of the JSON in it, percent-encoded or written out."""
    text = redact_text(url, redactor)
    base, _mark, query = text.partition("?")
    start = len(text) - len(query)
    return redact_text(_mask_query(text, start, start + len(query.partition("#")[0])), redactor)


# ------------------------------------------------- a test with every value hidden

# What a form body may hold as it is written: a form encoder leaves none of the others, so a text with one is
# no form (JSON sent with the form content type), and what stands before its first "=" is no name.
_FORM_BODY = re.compile(r"""[^\s"'<>\\`{}|^\x00-\x1f\x7f]+""")
# What no parameter's name holds once it is decoded: with one of these it carries a link, JSON or XML itself.
_NO_NAME = re.compile(r"""["'<>\\{}=&?#\x00-\x1f\x7f]""")
# A part that is a token padded with one "=": whole groups of four, a last character such padding can follow,
# and a digit, so that an empty parameter such as startCursor= keeps its name.
_PADDED = re.compile(r"(?=[^0-9]*[0-9])(?=(?:.{4}){3,}\Z)[A-Za-z0-9+/_-]+[AEIMQUYcgkosw048]=")
# What says where a string of a JSON text begins and ends, and a mask.
_QUOTE_OR_MASK = re.compile(r"""\\.|"|""" + re.escape(MASK), re.S)


def _masks_as_numbers(text):
    """The text with a 0 for each mask that stands outside a string: the run replaces a secret in a record before
    the test sees it, and a secret that is a number leaves no JSON. Read piece by piece, since one pattern for a
    whole string takes a hundred times the memory of a long one, and quadratic time where one never ends."""
    if MASK not in text:
        return text
    pieces = []
    start = 0
    inside = False
    for found in _QUOTE_OR_MASK.finditer(text):
        if found.group() == '"':
            inside = not inside
        elif found.group() == MASK and not inside:
            pieces += [text[start:found.start()], "0"]
            start = found.end()
    return "".join(pieces) + text[start:]


def _hide_parameters(text):
    """``a=********&b=********`` of the parameters of a form or a query. One with no ``=`` is a value with no
    name, and so is padded base64 (``==`` or ``=`` at its end) and a name that is itself a text to read."""
    shown = []
    for part in text.split("&"):
        name, mark, value = part.partition("=")
        plain = urllib.parse.unquote_plus(urllib.parse.unquote_plus(name))
        known = mark and name and value != "=" and not _PADDED.fullmatch(part) and not _NO_NAME.search(plain)
        shown.append(name + "=" + MASK if known else MASK if part else "")
    return "&".join(shown)


def _hide_json(value, redactor):
    """A parsed JSON value with its lists, objects and field names, and the mask for everything else."""
    if isinstance(value, dict):
        names = _shown_names(value, redactor)
        return {name: _hide_json(item, redactor) for name, item in zip(names, value.values())}
    if isinstance(value, list):
        return [_hide_json(item, redactor) for item in value]
    return MASK


def hide_text(text, redactor, content_type=""):
    """A request body or a sample record with every value hidden. Only a text that is whole JSON (a list or an
    object), or a form body sent as one, keeps its field names; the format of any other is not guessed at: it
    is one mask."""
    text = _clean(text)
    if not text:
        return text
    # The secrets first: one that holds a "&" or a quote would leave a part of itself where a name stands.
    redacted = redact_text(text, redactor)
    try:
        # Any number stands for itself: it is hidden whatever it is, and one of thousands of digits is still JSON.
        parsed = json.loads(_masks_as_numbers(redacted), parse_int=str, parse_float=str)
        if isinstance(parsed, (dict, list)):
            return redact_text(json.dumps(_hide_json(parsed, redactor), ensure_ascii=False), redactor)
    except (ValueError, RecursionError):
        pass
    media_type = (content_type or "").partition(";")[0].strip().lower()
    if media_type == "application/x-www-form-urlencoded" and _FORM_BODY.fullmatch(redacted):
        return redact_text(_hide_parameters(redacted), redactor)
    return MASK


def literal_segments(url_template):
    """The path segments a URL setting spells out: those no placeholder has a part in."""
    text = template.parse_template(url_template or "").with_placeholders_as("\0")
    path = re.split("[?#]", text, maxsplit=1)[0].partition("://")[2].partition("/")[2]
    return frozenset(part for part in path.split("/") if part and "\0" not in part)


def hide_url(url, literals, redactor):
    """The URL with its scheme, host and parameter names, the path segments in ``literals``, and the mask for
    every other segment, every parameter's value and the fragment."""
    text = redact_text(url, redactor)
    rest, mark, fragment = text.partition("#")
    rest, question, query = rest.partition("?")
    scheme, slashes, rest = rest.partition("://")
    if not slashes:
        return MASK  # no address to tell apart from a value
    host, slash, path = rest.partition("/")
    path = "/".join(part if not part or part in literals else MASK for part in path.split("/"))
    shown = scheme + slashes + host + slash + path + question + _hide_parameters(query)
    return redact_text(shown + (mark + MASK if fragment else mark), redactor)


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


def public_exchange(exchange, allowed, redactor, url_settings=None):
    """The exchange as the answer shows it. ``url_settings`` (``{setting: the URL as it was typed}``) is given
    for a test that hides every value, and is None for any other."""
    hide = url_settings is not None
    if hide:
        allowed = frozenset()  # safe_headers shows nothing more here
    truncated = []
    url, cut = truncate(hide_url(exchange.url, literal_segments(url_settings.get(exchange.setting)), redactor)
                        if hide else mask_url(exchange.url, redactor))
    if cut:
        truncated.append("url")
    content_type = ""
    for name, value in exchange.headers:
        if str(name).lower() == "content-type":
            content_type = str(value)
    body = mask_body(exchange.body, content_type, redactor, hide_text if hide else mask_text)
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
    """A sentence of the answer. It can name a discovered item, and that can be a link, with JSON in it."""
    # Not _mask_query: a sentence has no query of its own, and its words are no pairs. The parameters of a
    # link in it are read by _link_spans and its JSON by _packed_spans.
    text = redact_text(text, redactor)
    return truncate(_replaced(text, _read_each_way(text, _line_spans)))[0]


def _line_spans(text):
    """``(start, end)`` of what to hide of such a sentence."""
    spans = _also(_link_spans(text), _packed_spans(text, 0, _DOCUMENT_IN_LINE))
    return _also(spans, _half_encoded_spans(text, 0, _DOCUMENT_IN_LINE))


def public_result(exchanges, records, total, notes, messages, ok, message, earliest, latest,
                  redactor, allowed, cut_short=(), url_settings=None):
    """The answer of a test, every string of it through the rules above. ``cut_short`` is the
    notes that say a cap or the time limit ended the run early: they stay in ``notes`` too, and the
    page shows them apart so that it never has to recognise a sentence. ``url_settings`` as in
    ``public_exchange``: given, every value is hidden, and the answer says so in ``values_hidden``."""
    hide = url_settings is not None
    notes = list(notes)
    if len(exchanges) > MAX_EXCHANGES:
        notes.append("%d more requests were made and are not shown." % (len(exchanges) - MAX_EXCHANGES))
    sample = []
    for text in records[:MAX_RECORDS]:
        shown, cut = truncate((hide_text if hide else mask_text)(text, redactor))
        sample.append({"text": shown, "truncated": cut})
    return {
        "ok": bool(ok),
        "message": _line(message, redactor),
        "range": {"earliest": earliest, "latest": latest} if earliest is not None else None,
        "exchanges": [public_exchange(e, allowed, redactor, url_settings) for e in exchanges[:MAX_EXCHANGES]],
        "records": sample,
        "records_total": int(total),
        "notes": [_line(note, redactor) for note in notes],
        "cut_short": [_line(text, redactor) for text in cut_short],
        "messages": [_line(text, redactor) for text in messages[:MAX_MESSAGES]],
        "values_hidden": hide,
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
    ``run(name, settings, earliest, latest, hide_values)`` runs the test and returns the answer (``name`` is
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
        name, given, earliest, latest, hide_values = parse_request(body)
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
        result = run(name, values, earliest, latest, hide_values)
        audit("tested %s: %s, %d request%s, %d record%s" % (
            name or "an unsaved collector", "ok" if result.get("ok") else "failed",
            len(result.get("exchanges", ())), "" if len(result.get("exchanges", ())) == 1 else "s",
            result.get("records_total", 0), "" if result.get("records_total", 0) == 1 else "s"))
        return 200, result
    except RequestError as error:
        return error.status, error_payload(error.message)
    except collectorscore.CollectorStoreError as error:
        return _store_failure(error, audit)
