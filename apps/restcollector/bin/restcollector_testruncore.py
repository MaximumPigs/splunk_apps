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
account does not store.

Must remain valid on Python 3.9 as well as 3.13.
"""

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
# JSON or a query string (a near miss a template built, a plain-text or XML answer). The value is a
# quoted string; or, after ``:``, the rest of the line up to the next separator, so ``Authorization:
# Bearer abc`` hides both words; or, after ``=``, the run of characters up to the next space or
# separator. Each quoted form stops at its own closing quote and a bare key cannot start inside a
# word, so the scan stays linear on hostile text.
_PAIR = re.compile(r'(?P<head>(?:"(?P<dkey>(?:[^"\\]|\\.){1,200})"'
                   r"|'(?P<skey>(?:[^'\\]|\\.){1,200})'"
                   r'|(?<![\w.-])(?P<bkey>[A-Za-z_][\w.-]{0,199}))'
                   r'\s*(?:(?P<colon>:)|=)[ \t]*)'
                   r'(?P<value>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\''
                   r'|(?(colon)[^,;&}\]<>\r\n]+|[^\s,;&}\]<>]+))')
# ``<password>value</password>`` (any namespace prefix, any attributes) of an XML or HTML text; what
# may stand between the two tags is in ``_mask_elements``.
_ELEMENT_CLOSE = re.compile(r"</(?P<closes>[A-Za-z_][\w.:-]{0,199})\s*>")
_ELEMENT_TAG = re.compile(r"<(?P<tag>[A-Za-z_][\w.:-]{0,199})(?:\s[^<>]{0,2000})?>|" + _ELEMENT_CLOSE.pattern)
# An opening tag as the other rules leave it: ``<token:Value a="1">`` reads as a pair, and is
# ``<token:********>`` by the time ``_mask_unended`` sees it.
_ELEMENT_OPEN = re.compile(r"<(?:(?P<tag>[A-Za-z_][\w.:-]{0,199})(?:\s[^<>]{0,2000})?"
                           r"|[A-Za-z_][\w.-]{0,199}:" + re.escape(MASK) + r"[^<>]{0,2000})>")
_CDATA = "<![CDATA["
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


def _mask_links(text):
    """``text`` with the value of every parameter of a sensitive name replaced, wherever in the
    text a link holds one; the rest of each link stays readable."""
    parts = []
    done = at = 0
    while True:
        head = _LINK_HEAD.search(text, at)
        if head is None:
            break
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
            parts.extend((text[done:start], MASK))
            done = at = end
    parts.append(text[done:])
    return "".join(parts)


def _sections_end(text, at):
    """Where the run of CDATA sections, and plain text between and after them, that begins at
    ``at`` stops: at the next tag. A section that is never closed runs to the end of the text."""
    while text.startswith(_CDATA, at):
        closed = text.find("]]>", at + len(_CDATA))
        at = text.find("<", closed + 3) if closed >= 0 else -1
        if at < 0:
            return len(text)
    return at


def _mask_elements(text):
    """``text`` with the value of every XML element of a sensitive name replaced: plain text, CDATA
    sections (which may hold a ``<``) or any mix of them. The text need not be well formed: a section
    that is still open at the element's own closing tag ends there."""
    parts = []
    done = 0
    # Where the last run of sections stopped, and the closing tag there. An element that begins
    # inside a run ends with it, so no run is read twice, however many elements hostile text opens.
    run, run_close = 0, None
    # The last element whose sections did not lead to its own closing tag, as a missing or mistyped
    # ``]]>`` does. Only one is kept, and it is looked at once, so the scan stays linear.
    broken = None
    for opened in _ELEMENT_TAG.finditer(text):
        tag = opened.group("tag")
        if opened.start() < done:
            continue
        if tag is None:
            if broken is not None and opened.group("closes") == broken.group("tag"):
                start, end = broken.end(), opened.start()
                # Sections that are all closed are no fault: the element holds other elements.
                if text.rfind(_CDATA, start, end) > text.rfind("]]>", start, end):
                    parts.extend((text[done:start], MASK))
                    done = end
                broken = None
            continue
        if not sensitive(tag.rpartition(":")[2]):
            continue
        end = text.find("<", opened.end())
        if end < 0:
            break
        sections = text.startswith(_CDATA, end)
        if sections:
            if end >= run:
                run = _sections_end(text, end)
                run_close = _ELEMENT_CLOSE.match(text, run)
            end, close = run, run_close
        else:
            close = _ELEMENT_CLOSE.match(text, end)
        if close is not None and close.group("closes") == tag and end > opened.end():
            parts.extend((text[done:opened.end()], MASK))
            done = end
            broken = None
        elif sections:
            broken = opened
    parts.append(text[done:])
    return "".join(parts)


def _mask_unended(text):
    """``text`` with everything after the opening tag of a sensitive XML element replaced when the
    text stops before the element's value does, as an answer that was cut off: in its plain text, in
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
            return text[:start] + MASK
    return text


def _mask_loose(text):
    """Text that is neither JSON nor a form: the value of every ``key: value`` / ``key=value`` pair
    and of every XML element whose name is sensitive replaced, and of every such parameter of a
    link; and everything after the opening tag of such an element that the text stops in."""
    def pair(match):
        key = match.group("dkey") or match.group("skey") or match.group("bkey")
        if not sensitive(key):
            return match.group(0)
        quote = match.group("value")[:1]
        return match.group("head") + (quote + MASK + quote if quote in ("\"", "'") else MASK)
    # Links last: before the pairs, ``token='a b'`` would lose its opening quote and show ``b'``.
    # An element that is cut off after those: hidden first, it would take the closing quote of a
    # value it stands in, and the start of that value would show.
    return _mask_unended(_mask_links(_PAIR.sub(pair, _mask_elements(text))))


def _mask_string(text, redactor):
    """A string of a JSON document with the sensitive parameters of its links hidden."""
    # The secrets first: a link's value is cut at a space or a ``&``, and a secret that holds one
    # would no longer be found whole, so the rest of it would show.
    return _mask_links(redact_text(text, redactor))


def _mask_json(value, redactor):
    """A parsed JSON value with the value of every sensitive field replaced, and the parameters of
    every link in a string or a field's name."""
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
        return redact_text(_mask_loose(redact_text(text, redactor)), redactor)
    text = redact_text(text, redactor)
    if "x-www-form-urlencoded" in (content_type or "").lower():
        return redact_text(_mask_links(_mask_pairs(text)), redactor)
    # Only a guess, so the rules for loose text apply as well: ``token:YWJj==`` looks like a form too.
    # XML without a space does once it holds a ``=``, and is never one: its elements would be read as
    # part of a name and shown. A tag that nothing closes is no XML: ``<token>=abc`` is a pair. Nor is
    # a link in brackets (``<https://h/x?token=abc>;rel="next"``) a form: it would lose its ``>``.
    stripped = text.strip()
    pairs = first != "<" or ("</" not in text and _ELEMENT_TAG.match(stripped))
    if pairs and not re.search(r"\s", stripped):
        # Either way round: a quoted value may hold the text's only ``=``, or a ``&`` with none after it.
        quoted = _mask_quoted(text)
        if _FORM.fullmatch(stripped) or _FORM.fullmatch(quoted.strip()):
            text = _mask_pairs(quoted)
    return redact_text(_mask_loose(text), redactor)


def mask_text(text, redactor, content_type=""):
    """A request body or a sample record, ready to show (not yet cut): secrets replaced; the value
    of every JSON or form field, and of every parameter of a link held in one, with a sensitive
    name replaced. Text nested too deeply to be walked is not shown at all."""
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
